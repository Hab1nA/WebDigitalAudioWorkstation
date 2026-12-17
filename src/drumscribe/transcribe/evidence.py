"""Public counterfactual scoring API for agent tools.

`active.py` keeps its search internals private and always scans whole songs.  This module
exposes the same audio-evidence objectives (monophonic pitch salience, drum band flux,
chord chroma templates) as small functions that score arbitrary before/after project-note
sets over an optional bar range.  Expensive audio features are cached per process so an
agent loop can evaluate many candidates without recomputing the STFT each time.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from . import active
from .coords import Coords, load_coords

# (part, audio path, mtime_ns, size, params) -> evidence object
_EV_CACHE: dict[tuple, object] = {}

BASS_PARAMS = {"pmin": 21, "pmax": 67, "n_harm": 8, "n_fft": 4096,
               "energy_band": (30.0, 500.0), "rest_cost": 2.5}
VOCAL_PARAMS = {"pmin": 36, "pmax": 86, "n_harm": 6, "n_fft": 4096,
                "energy_band": (65.0, 4000.0), "onset_band": (80.0, 1200.0), "rest_cost": 0.85}

# GM drum note -> active.py notation key (canonical choice where GM numbers collide).
_GM_DRUM_KEY = {
    36: "kick", 38: "snare", 40: "snare", 37: "cross_stick", 42: "hh_closed", 44: "hh_pedal",
    46: "hh_open", 48: "tom_high", 47: "tom_mid", 45: "tom_low", 43: "tom_low",
    51: "ride", 53: "ride_bell", 49: "crash", 57: "crash2", 52: "china", 55: "splash",
}


def clear_evidence_cache() -> None:
    _EV_CACHE.clear()


def _file_key(path: Path) -> tuple[str, int, int]:
    p = Path(path)
    try:
        st = p.stat()
        return str(p), int(st.st_mtime_ns), int(st.st_size)
    except OSError:
        return str(p), 0, 0


def mono_evidence(part: str, audio_path: Path, tempo_beats: list[float]):
    cfg = BASS_PARAMS if part == "bass" else VOCAL_PARAMS
    params = {k: v for k, v in cfg.items() if k != "rest_cost"}
    key = ("mono", _file_key(audio_path), tuple(sorted((k, str(v)) for k, v in params.items())))
    if key not in _EV_CACHE:
        if len(_EV_CACHE) > 12:
            _EV_CACHE.clear()
        _EV_CACHE[key] = active.PitchSalience(Path(audio_path), list(tempo_beats), **params)
    return _EV_CACHE[key]


def drum_evidence(audio_path: Path):
    key = ("drum",) + _file_key(audio_path)
    if key not in _EV_CACHE:
        if len(_EV_CACHE) > 12:
            _EV_CACHE.clear()
        _EV_CACHE[key] = active.DrumEvidence(Path(audio_path))
    return _EV_CACHE[key]


def _mono_state(notes: list[dict], coords: Coords) -> list[active._Mono]:
    out = []
    for n in notes:
        start = coords.to_song_beat(float(n["time"]))
        out.append(active._Mono(start=start, dur=float(n["duration"]), pitch=int(n["pitch"]),
                                velocity=int(n.get("velocity", 90)), confidence=1.0,
                                source=str(n.get("source") or "project")))
    out.sort(key=lambda x: (x.start, x.pitch))
    return out


def _cell_range(coords: Coords, ev, bar_start: int | None, bar_end: int | None,
                beat_start: float | None = None, beat_end: float | None = None) -> tuple[int, int]:
    if bar_start is not None or bar_end is not None:
        b0 = max(1, int(bar_start or 1))
        b1 = int(bar_end) if bar_end else coords.total_bars() or b0
        pb0, pb1 = (b0 - 1) * coords.bpb, b1 * coords.bpb
    else:
        pb0 = 0.0 if beat_start is None else float(beat_start)
        pb1 = coords.to_project_beat(len(coords.beats) - 1) if beat_end is None else float(beat_end)
    sb0, sb1 = coords.to_song_beat(pb0), coords.to_song_beat(pb1)
    c0 = int(np.clip(round(sb0 * active.CELLS_PER_BEAT), 0, ev.n_cells))
    c1 = int(np.clip(round(sb1 * active.CELLS_PER_BEAT), 0, ev.n_cells))
    return c0, max(c0, c1)


def _diff_count(before: list[dict], after: list[dict]) -> int:
    def key(n):
        return (round(float(n["time"]), 4), round(float(n["duration"]), 4), int(n["pitch"]))
    a = sorted(key(n) for n in before)
    b = sorted(key(n) for n in after)
    common = 0
    i = j = 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            common += 1
            i += 1
            j += 1
        elif a[i] < b[j]:
            i += 1
        else:
            j += 1
    return max(len(a), len(b)) - common


def _range_filter(notes: list[dict], coords: Coords, bar_start: int | None, bar_end: int | None,
                  beat_start: float | None, beat_end: float | None) -> list[dict]:
    lo, hi = 0.0, 1e18
    if bar_start is not None or bar_end is not None:
        lo = (max(1, int(bar_start or 1)) - 1) * coords.bpb
        hi = int(bar_end) * coords.bpb if bar_end else 1e18
    if beat_start is not None:
        lo = max(lo, float(beat_start))
    if beat_end is not None:
        hi = min(hi, float(beat_end))
    return [n for n in notes if lo - 1e-9 <= float(n["time"]) < hi - 1e-9]


def score_mono(part: str, current: list[dict], candidate: list[dict] | None, *,
               audio_path: Path, tempo_beats: list[float], coords: Coords,
               bar_start: int | None = None, bar_end: int | None = None,
               beat_start: float | None = None, beat_end: float | None = None,
               include_edit_penalty: bool = True) -> dict:
    """Score current vs candidate bass/vocal notes on the active.py objective (lower is better)."""
    if part not in ("bass", "vocal"):
        raise ValueError("score_mono supports part 'bass' or 'vocal'")
    cfg = BASS_PARAMS if part == "bass" else VOCAL_PARAMS
    ev = mono_evidence(part, Path(audio_path), tempo_beats)
    c0, c1 = _cell_range(coords, ev, bar_start, bar_end, beat_start, beat_end)
    if c1 <= c0:
        raise ValueError("empty scoring range")
    before_states = _mono_state(current, coords)
    after_states = _mono_state(candidate if candidate is not None else current, coords)
    before_cost = active._objective(before_states, c0, c1, ev, 0, cfg["rest_cost"])
    after_cost = active._objective(after_states, c0, c1, ev, 0, cfg["rest_cost"])
    changed = _diff_count(_range_filter(current, coords, bar_start, bar_end, beat_start, beat_end),
                          _range_filter(candidate if candidate is not None else current, coords,
                                        bar_start, bar_end, beat_start, beat_end))
    penalty = active.EDIT_PENALTY * changed if include_edit_penalty else 0.0
    return {
        "part": part, "metric": "active_mono_objective",
        "cells": [c0, c1],
        "cost_before": round(float(before_cost), 4),
        "cost_after": round(float(after_cost), 4),
        "delta": round(float(after_cost - before_cost), 4),
        "changed_notes": int(changed),
        "edit_penalty": round(float(penalty), 4),
        "delta_with_edit_penalty": round(float(after_cost - before_cost + penalty), 4),
        "improvement": bool(after_cost - before_cost + penalty < -1e-6),
        "rest_cost": cfg["rest_cost"],
    }


def score_drums(current: list[dict], candidate: list[dict] | None, *,
                audio_path: Path, tempo_beats: list[float], coords: Coords,
                bar_start: int | None = None, bar_end: int | None = None,
                beat_start: float | None = None, beat_end: float | None = None) -> dict:
    """Score current vs candidate drum notes with DrumEvidence (band flux + unexplained peaks)."""
    ev = drum_evidence(Path(audio_path))
    lo, hi = 0.0, 1e18
    if bar_start is not None or bar_end is not None:
        lo = (max(1, int(bar_start or 1)) - 1) * coords.bpb
        hi = int(bar_end) * coords.bpb if bar_end else 1e18
    if beat_start is not None:
        lo = max(lo, float(beat_start))
    if beat_end is not None:
        hi = min(hi, float(beat_end))

    def bar_cost(notes: list[dict]) -> tuple[float, dict]:
        hits = [n for n in notes if lo - 1e-9 <= float(n["time"]) < hi - 1e-9]
        shortfall = 0.0
        weak = 0
        for n in hits:
            key = _GM_DRUM_KEY.get(int(n["pitch"]), "snare")
            t = coords.to_seconds(float(n["time"]))
            e = ev.evidence(key, t)
            if e < active.DRUM_HIT_EXPECT:
                shortfall += active.DRUM_HIT_EXPECT - e
                weak += 1
        t_lo = coords.to_seconds(lo)
        t_hi = coords.to_seconds(hi) if hi < 1e17 else float(ev.times[-1]) if len(ev.times) else 0.0
        hits_t = [coords.to_seconds(float(n["time"])) for n in hits]
        unexplained = 0.0
        peaks = 0
        for pt, ps in zip(ev.peak_times, ev.peak_strength):
            if not (t_lo - 0.06 <= pt < t_hi + 0.06):
                continue
            if any(abs(pt - ht) <= 0.06 for ht in hits_t):
                continue
            if ps > active.DRUM_ONSET_STRONG:
                unexplained += float(ps) - active.DRUM_ONSET_STRONG
                peaks += 1
        return shortfall + unexplained, {"hits": len(hits), "weak_hits": weak,
                                        "unexplained_peaks": peaks}

    before_cost, before_detail = bar_cost(current)
    cand = candidate if candidate is not None else current
    after_cost, after_detail = bar_cost(cand)
    rng_cur = _range_filter(current, coords, bar_start, bar_end, beat_start, beat_end)
    rng_aft = _range_filter(cand, coords, bar_start, bar_end, beat_start, beat_end)
    changed = _diff_count(rng_cur, rng_aft)
    penalty = active.DRUM_EDIT_PENALTY * changed
    return {
        "part": "drums", "metric": "drum_evidence_cost",
        "cost_before": round(float(before_cost), 4),
        "cost_after": round(float(after_cost), 4),
        "delta": round(float(after_cost - before_cost), 4),
        "changed_notes": int(changed),
        "edit_penalty": round(float(penalty), 4),
        "delta_with_edit_penalty": round(float(after_cost - before_cost + penalty), 4),
        "improvement": bool(after_cost - before_cost + penalty < -1e-6),
        "before": before_detail, "after": after_detail,
    }


def chord_features(tempo_beats: list[float], mix_wav: Path,
                   harmonic_paths: list[Path] | None = None, *, flat: bool = False) -> dict:
    """Chroma/template features used by adjust_chords; cached per audio files."""
    import librosa
    paths = [Path(p) for p in (harmonic_paths or []) if p and Path(p).exists()]
    sig = tuple(_file_key(p) for p in paths) + _file_key(mix_wav) + (bool(flat),)
    key = ("chords",) + sig
    if key in _EV_CACHE:
        return _EV_CACHE[key]  # type: ignore[return-value]
    harm = None
    for path in paths:
        try:
            y, _sr = librosa.load(str(path), sr=22050, mono=True)
        except Exception:
            continue
        harm = y if harm is None else harm[:min(len(harm), len(y))] + y[:min(len(y), len(harm))]
    if harm is None or len(harm) == 0:
        harm, _sr = librosa.load(str(mix_wav), sr=22050, mono=True)
    hop = 512
    chroma = librosa.feature.chroma_cqt(y=harm, sr=22050, hop_length=hop,
                                        fmin=librosa.note_to_hz("C2"), bins_per_octave=36)
    times = librosa.times_like(chroma, sr=22050, hop_length=hop)
    chroma = chroma / (np.linalg.norm(chroma, axis=0, keepdims=True) + 1e-9)
    rms = librosa.feature.rms(y=harm, frame_length=1024, hop_length=hop)[0]
    e_hi = float(np.percentile(rms, 75)) + 1e-9 if len(rms) else 1.0
    templates, names, meta = active._chord_score_map(flat)
    feat = {"chroma": chroma, "times": np.asarray(times, float), "rms": rms, "e_hi": e_hi,
            "templates": templates, "names": names, "meta": meta, "beats": np.asarray(tempo_beats, float)}
    if len(_EV_CACHE) > 12:
        _EV_CACHE.clear()
    _EV_CACHE[key] = feat
    return feat


def score_chord_segments(current: list[dict], candidate: list[dict] | None, *,
                         tempo_beats: list[float], mix_wav: Path,
                         harmonic_paths: list[Path] | None = None,
                         flat: bool = False) -> dict:
    """Score chord-segment lists (raw song beats) by mean chroma-template cosine similarity."""
    feat = chord_features(tempo_beats, mix_wav, harmonic_paths, flat=flat)
    chroma, times, templates = feat["chroma"], feat["times"], feat["templates"]
    names = feat["names"]

    def cost(segments: list[dict]) -> tuple[float, int]:
        total = 0.0
        n = 0
        for seg in segments:
            t0 = active._beats_to_sec(feat["beats"], float(seg["start_beat"]))
            t1 = active._beats_to_sec(feat["beats"], float(seg["end_beat"]))
            a = int(np.searchsorted(times, max(0.0, t0)))
            b = int(np.searchsorted(times, t1))
            if b <= a:
                continue
            cc = np.median(chroma[:, a:b], axis=1)
            norm = float(np.linalg.norm(cc))
            if norm < 1e-6:
                continue
            sims = templates @ (cc / norm)
            sym = str(seg.get("symbol") or "N")
            si = names.index(sym) if sym in names else len(names) - 1
            total += 1.0 - float(sims[si])
            n += 1
        return total, n

    before_cost, before_n = cost(current)
    cand = candidate if candidate is not None else current
    after_cost, after_n = cost(cand)
    return {
        "part": "chords", "metric": "chord_chroma_residual",
        "cost_before": round(float(before_cost), 4), "cost_after": round(float(after_cost), 4),
        "delta": round(float(after_cost - before_cost), 4),
        "segments_before": before_n, "segments_after": after_n,
        "improvement": bool(after_cost - before_cost < -1e-6),
    }


def score_project_edit(project_dir: Path, role: str, current_notes: list[dict],
                       candidate_notes: list[dict], *, bar_start: int | None = None,
                       bar_end: int | None = None) -> dict:
    """Convenience wrapper: pick the audio stem + params for a track role in a project folder."""
    pd = Path(project_dir)
    coords = load_coords(pd)
    tempo = {}
    try:
        tempo = json.loads((pd / "analysis" / "tempo.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        tempo = {}
    beats = [float(x) for x in (tempo.get("beats") or [])]
    audio_dir = pd / "audio"
    if role in ("bass", "vocal"):
        names = ("bass.wav",) if role == "bass" else ("lead_vocal.wav", "vocals.wav", "vocal.wav")
        wav = next((audio_dir / n for n in names if (audio_dir / n).is_file()), None)
        if wav is None:
            raise FileNotFoundError(f"missing {role} stem in {audio_dir}")
        return score_mono(role, current_notes, candidate_notes, audio_path=wav, tempo_beats=beats,
                          coords=coords, bar_start=bar_start, bar_end=bar_end)
    if role == "drums":
        wav = audio_dir / "drums.wav"
        if not wav.is_file():
            raise FileNotFoundError(f"missing drum stem in {audio_dir}")
        return score_drums(current_notes, candidate_notes, audio_path=wav, tempo_beats=beats,
                           coords=coords, bar_start=bar_start, bar_end=bar_end)
    raise ValueError(f"score_edit does not support role '{role}' (bass, vocal, drums only)")


def out_of_range_note_issues(notes: list[dict], *, bpb: int = 4) -> list[dict]:
    """Small helper used by tests/diagnosis: notes starting before project bar 1."""
    return [n for n in notes if float(n.get("time", 0)) < -1e-6]
