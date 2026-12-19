"""Public counterfactual scoring API for agent tools.

`active.py` keeps its search internals private and always scans whole songs.  This module
exposes the same audio-evidence objectives (monophonic pitch salience, drum band flux,
chord chroma templates) as small functions that score arbitrary before/after project-note
sets over an optional bar range.  Expensive audio features are cached per process so an
agent loop can evaluate many candidates without recomputing the STFT each time.
"""
from __future__ import annotations

import collections
import json
from pathlib import Path

import numpy as np

from . import active
from .coords import Coords, load_coords

DRUM_STRONG_EXPECT = 0.85
DRUM_REF_EVIDENCE = 1.5
DRUM_REF_WEIGHT = 0.5
DRUM_SWAP_MIN_GAIN = 0.12
DRUM_SUPPORTED_EDIT_PENALTY = 0.05
DRUM_LOW_EVIDENCE_REMOVE = 0.10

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


# notation key -> DrumSep substem (six isolated kit pieces when the project has them)
_DRUM_KEY_STEM = {
    "kick": "kick",
    "snare": "snare", "snare_ghost": "snare", "cross_stick": "snare",
    "tom": "toms", "tom_high": "toms", "tom_mid": "toms", "tom_low": "toms",
    "hh_closed": "hh", "hh_open": "hh", "hh_pedal": "hh",
    "ride": "ride", "ride_bell": "ride",
    "crash": "crash", "crash2": "crash", "china": "crash", "splash": "crash",
}
ALL_DRUM_KEYS = ("kick", "snare", "snare_ghost", "cross_stick", "tom_high", "tom_mid", "tom_low",
                 "hh_closed", "hh_open", "hh_pedal", "ride", "ride_bell", "crash", "crash2",
                 "china", "splash")
_GM_PITCH_FOR_KEY = {
    "kick": 36, "snare": 38, "snare_ghost": 38, "cross_stick": 37,
    "tom_high": 48, "tom_mid": 47, "tom_low": 43,
    "hh_closed": 42, "hh_open": 46, "hh_pedal": 44,
    "ride": 51, "ride_bell": 53, "crash": 49, "crash2": 57, "china": 52, "splash": 55,
}


def _substem_paths(substem_dir: Path | None) -> dict[str, Path]:
    if substem_dir is None:
        return {}
    try:
        from . import drums_fine

        d = Path(substem_dir)
        paths = drums_fine.substem_paths(d, d, include_all=True)
        return {k: Path(v) for k, v in paths.items() if k in ("kick", "snare", "toms", "hh", "ride", "crash")
                and Path(v).is_file()}
    except Exception:
        return {}


class SubstemDrumEvidence:
    """Drum evidence that uses DrumSep isolated kit substems when available.

    The coarse DrumEvidence has only four band families (hh/ride/crash are all "high", all
    toms are one family), so label swaps score as exact ties.  When `project/drumsep/` has
    kick/snare/toms/hh/ride/crash substems we compute onset-flux evidence per substem, plus
    a hi-hat decay feature (open hats ring longer than closed hats), so label fit becomes
    measurable.  Falls back to coarse band evidence for anything without a substem.
    """

    def __init__(self, audio_path: Path, substem_dir: Path | None = None):
        self.base = active.DrumEvidence(Path(audio_path))
        self.times = self.base.times
        self.peak_times = self.base.peak_times
        self.peak_strength = self.base.peak_strength
        self.sub: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        self._hh_y: np.ndarray | None = None
        self.substem_names: list[str] = []
        paths = _substem_paths(substem_dir)
        if paths:
            import librosa

            hop = 128
            sr = active.SAMPLE_RATE
            for name in ("kick", "snare", "toms", "hh", "ride", "crash"):
                if name not in paths:
                    continue
                try:
                    y, _ = librosa.load(str(paths[name]), sr=sr, mono=True)
                except Exception:
                    continue
                if len(y) == 0:
                    continue
                S = np.abs(librosa.stft(y, n_fft=1024, hop_length=hop))
                d = np.maximum(0.0, np.diff(S, axis=1)).sum(axis=0)
                d = np.concatenate([[0.0], d])
                env = (d / (float(np.percentile(d, 95)) + 1e-9)).astype(np.float32)
                times = librosa.frames_to_time(np.arange(len(env)), sr=sr, hop_length=hop)
                self.sub[name] = (np.asarray(times, float), env)
                self.substem_names.append(name)
                if name == "hh":
                    self._hh_y = y

    @staticmethod
    def family(key: str) -> str:
        return active.DrumEvidence.family(key)

    @staticmethod
    def _window_evidence(times: np.ndarray, env: np.ndarray, t: float) -> float:
        if len(times) == 0:
            return 0.0
        i0 = int(np.searchsorted(times, t - 0.035))
        i1 = int(np.searchsorted(times, t + 0.035))
        if i1 <= i0:
            return 0.0
        peak = float(env[i0:i1].max())
        b0 = int(np.searchsorted(times, t - 0.15))
        b1 = int(np.searchsorted(times, t + 0.15))
        bg = np.concatenate([env[b0:max(b0 + 1, i0)], env[i1:max(i1 + 1, b1)]])
        med = float(np.median(bg)) if len(bg) else 0.0
        return max(0.0, peak - 0.5 * med)

    def _hh_open_prob(self, t: float) -> float:
        if self._hh_y is None:
            return 0.5
        y = self._hh_y
        sr = active.SAMPLE_RATE

        def level(a: float, b: float) -> float:
            seg = y[max(0, int((t + a) * sr)):max(0, int((t + b) * sr))]
            return float(10.0 * np.log10(np.mean(seg * seg) + 1e-12)) if len(seg) else -120.0

        decay_db = level(0.06, 0.15) - level(-0.005, 0.03)
        return float(1.0 / (1.0 + np.exp(-(decay_db + 8.0) / 4.0)))

    def evidence(self, key: str, t: float) -> float:
        name = _DRUM_KEY_STEM.get(key)
        if name and name in self.sub:
            times, env = self.sub[name]
            val = self._window_evidence(times, env, t)
            if key in ("hh_open", "hh_closed", "hh_pedal"):
                p_open = self._hh_open_prob(t)
                aff = p_open if key == "hh_open" else (1.0 - p_open)
                val *= 0.35 + 0.65 * aff
            return max(0.0, float(val))
        return self.base.evidence(key, t)

    def peak_near(self, t: float, tol: float = 0.05) -> float:
        return self.base.peak_near(t, tol)

    def attribute_peak(self, t: float, max_keys: int = 5) -> list[dict]:
        """Rank kit-piece keys for an onset peak by substem evidence (for missing-hit attribution)."""
        scored = [(key, self.evidence(key, t)) for key in ALL_DRUM_KEYS]
        scored.sort(key=lambda kv: -kv[1])
        return [{"key": key, "family": self.family(key), "pitch": gm_pitch_for_drum_key(key),
                 "substem": _DRUM_KEY_STEM.get(key), "evidence": round(float(ev), 3)}
                for key, ev in scored[:max_keys] if ev > 0.0]


class ModelDrumEvidence:
    """Drum evidence from the trained audio multi-label onset model (ET) when available.

    Same `evidence(key, t)` / `peak_near` / `attribute_peak` interface as
    SubstemDrumEvidence, but the score is the model's calibrated probability for the exact
    class at the queried onset (with the same physical onset gate as the production
    detector).  This keeps `score_edit`, `diagnose` pattern groups and coverage checks
    consistent with the new onset model instead of preferring old labels just because a
    coarse band-flux peak exists there.
    """

    def __init__(self, audio_path: Path, substem_dir: Path | None = None):
        from .drum_features import load_track_features
        from .drum_models import DrumOnsetModel

        paths = _substem_paths(substem_dir)
        if len(paths) < 6:
            raise ValueError("six DrumSep substems required")
        model = DrumOnsetModel.load()
        if model is None:
            raise RuntimeError("onset model missing")
        self.model = model
        self.audio_path = Path(audio_path)
        self.ctx = load_track_features(self.audio_path, paths)
        exp = tuple(model.feature_names or ())
        audio_names = tuple(self.ctx.feature_names)
        self.use_act = len(exp) == len(audio_names) + 5 and exp[:len(audio_names)] == audio_names
        if exp and not (exp == audio_names or self.use_act):
            raise ValueError("feature version mismatch")
        self.act = None
        if self.use_act:
            from ..parts.drums.transcribe import activations

            self.act = activations(self.audio_path)
        self.substem_names = list(paths)
        self._cache: dict[int, dict[str, float]] = {}
        self.base = active.DrumEvidence(self.audio_path)
        self.times = self.base.times
        self.peak_times = self.base.peak_times
        self.peak_strength = self.base.peak_strength

    @staticmethod
    def family(key: str) -> str:
        return SubstemDrumEvidence.family(key)

    def _probs(self, t: float) -> dict[str, float]:
        k = int(round(float(t) * 1000))
        if k not in self._cache:
            self.prepare([float(t)])
        return self._cache[k]

    def prepare(self, times: list[float]) -> None:
        """Batch-compute probabilities for many query times (fast path for score_drums/diagnose)."""
        from .drum_features import adtof_activation_features

        uniq: dict[int, float] = {}
        for t in times:
            k = int(round(float(t) * 1000))
            if k not in self._cache and k not in uniq:
                uniq[k] = float(t)
        if not uniq:
            return
        keys = list(uniq)
        ts = [uniq[k] for k in keys]
        X = self.ctx.features(ts)
        if self.use_act:
            X = np.hstack([X, adtof_activation_features(self.act, ts)])
        names = self.ctx.feature_names
        sub_r = [i for i, n in enumerate(names) if n.startswith("sub_") and n.endswith("_w0_rise")]
        band_r = [i for i, n in enumerate(names) if n.startswith("band_") and n.endswith("_w0_rise")]
        if sub_r and band_r:
            gate_ok = ~((X[:, sub_r].max(axis=1) < 0.0) & (X[:, band_r].max(axis=1) < 0.0))
        else:
            gate_ok = np.ones(len(X), dtype=bool)
        P = self.model.predict_proba(X)
        for i, k in enumerate(keys):
            if not gate_ok[i]:
                self._cache[k] = {c: 0.0 for c in self.model.classes}
            else:
                self._cache[k] = {c: float(P[i, j]) for j, c in enumerate(self.model.classes)}

    def evidence(self, key: str, t: float) -> float:
        p = self._probs(t)
        if key in p:
            return p[key]
        if key == "snare":
            return max(p.get("snare", 0.0), p.get("snare_ghost", 0.0), p.get("cross_stick", 0.0))
        if key == "hihat":
            return max(p.get("hh_closed", 0.0), p.get("hh_open", 0.0), p.get("hh_pedal", 0.0))
        if key == "cymbal":
            return max(p.get("ride", 0.0), p.get("crash", 0.0))
        if key == "tom":
            return max(p.get("tom_high", 0.0), p.get("tom_mid", 0.0), p.get("tom_low", 0.0))
        if key == "ride_bell":
            return p.get("ride", 0.0)
        if key in ("crash2", "china", "splash"):
            return p.get("crash", 0.0)
        return 0.0

    def peak_near(self, t: float, tol: float = 0.05) -> float:
        return max(self._probs(t).values(), default=0.0)

    def attribute_peak(self, t: float, max_keys: int = 5) -> list[dict]:
        scored = [(key, self.evidence(key, t)) for key in ALL_DRUM_KEYS]
        scored.sort(key=lambda kv: -kv[1])
        return [{"key": key, "family": self.family(key), "pitch": gm_pitch_for_drum_key(key),
                 "substem": _DRUM_KEY_STEM.get(key), "evidence": round(float(ev), 3)}
                for key, ev in scored[:max_keys] if ev > 0.0]


def drum_evidence(audio_path: Path, substem_dir: Path | None = None, *, use_model: bool = False):
    paths = _substem_paths(substem_dir)
    sub_key = tuple(sorted((k, _file_key(v)) for k, v in paths.items())) if paths else ()
    key = ("drum3" if use_model else "drum2",) + _file_key(audio_path) + sub_key
    if key not in _EV_CACHE:
        if len(_EV_CACHE) > 12:
            _EV_CACHE.clear()
        ev = None
        if paths and use_model:
            try:
                ev = ModelDrumEvidence(Path(audio_path), substem_dir)
            except Exception:
                ev = None
        if ev is None:
            ev = SubstemDrumEvidence(Path(audio_path), substem_dir) if paths else active.DrumEvidence(
                Path(audio_path))
        _EV_CACHE[key] = ev
    return _EV_CACHE[key]


def gm_drum_key(pitch: int) -> str:
    """GM drum note number -> active.py notation key (fallback: snare)."""
    return _GM_DRUM_KEY.get(int(pitch), "snare")


def gm_pitch_for_drum_key(key: str) -> int:
    """Canonical GM drum note number for a notation key (fallback: snare 38)."""
    return _GM_PITCH_FOR_KEY.get(str(key), 38)


def project_drum_evidence(project_dir: Path):
    """Substem-aware drum evidence for a project folder (raises if the drum stem is missing)."""
    pd = Path(project_dir)
    wav = pd / "audio" / "drums.wav"
    if not wav.is_file():
        raise FileNotFoundError(f"missing drum stem in {pd / 'audio'}")
    return drum_evidence(wav, pd, use_model=True)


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


def _drum_note_key(n: dict) -> tuple:
    return (round(float(n["time"]), 4), round(float(n["duration"]), 4), int(n["pitch"]))


def _drum_edit_penalty(ev, coords: Coords, current: list[dict], cand: list[dict]) -> tuple[float, dict]:
    """Evidence-calibrated edit penalty.

    A change supported by strong substem/peak evidence is cheap (0.25); an unsupported or
    ambiguous change keeps the conservative 0.8.  This lets a clearly-attributed missing hit
    or a clear hi-hat/tom/cymbal label correction pass, while still rejecting speculative edits.
    """
    cur = [_drum_note_key(n) for n in current]
    aft = [_drum_note_key(n) for n in cand]
    removed = list((collections.Counter(cur) - collections.Counter(aft)).elements())
    added = list((collections.Counter(aft) - collections.Counter(cur)).elements())
    by_time: dict[float, list[tuple]] = {}
    for a in added:
        by_time.setdefault(a[0], []).append(a)
    used: set[tuple] = set()
    supported = unsupported = 0

    def ev_at(item: tuple) -> float:
        time, _dur, pitch = item
        key = _GM_DRUM_KEY.get(int(pitch), "snare")
        return ev.evidence(key, coords.to_seconds(float(time)))

    # Label/pitch/duration swaps at the same start time (even when the note length changed).
    for r in removed:
        matches = [a for a in by_time.get(r[0], []) if a not in used]
        if matches:
            a = matches[0]
            used.add(a)
            e_old, e_new = ev_at(r), ev_at(a)
            ok = (e_new >= active.DRUM_HIT_EXPECT
                  and (e_old < active.DRUM_HIT_EXPECT or e_new >= e_old + DRUM_SWAP_MIN_GAIN))
        else:
            ok = ev_at(r) <= DRUM_LOW_EVIDENCE_REMOVE
        if ok:
            supported += 1
        else:
            unsupported += 1
    for a in added:
        if a in used:
            continue
        e_new = ev_at(a)
        peak = ev.peak_near(coords.to_seconds(a[0]), 0.06)
        if e_new >= active.DRUM_HIT_EXPECT or (peak >= 0.9 and e_new >= 0.35):
            supported += 1
        else:
            unsupported += 1
    penalty = (DRUM_SUPPORTED_EDIT_PENALTY * supported + active.DRUM_EDIT_PENALTY * unsupported)
    return penalty, {"supported_changes": supported, "unsupported_changes": unsupported,
                     "supported_penalty": DRUM_SUPPORTED_EDIT_PENALTY,
                     "unsupported_penalty": active.DRUM_EDIT_PENALTY}


def score_drums(current: list[dict], candidate: list[dict] | None, *,
                audio_path: Path, tempo_beats: list[float], coords: Coords,
                bar_start: int | None = None, bar_end: int | None = None,
                beat_start: float | None = None, beat_end: float | None = None,
                substem_dir: Path | None = None, use_model: bool = False) -> dict:
    """Score current vs candidate drum notes using substem-aware evidence + unexplained peaks."""
    ev = drum_evidence(Path(audio_path), substem_dir, use_model=use_model)
    if hasattr(ev, "prepare"):
        try:
            all_notes = list(current) + list(candidate or [])
            ev.prepare([coords.to_seconds(float(n["time"])) for n in all_notes])
        except Exception:
            pass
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
        hit_cost = 0.0
        weak = 0
        weak_label = 0
        for n in hits:
            key = _GM_DRUM_KEY.get(int(n["pitch"]), "snare")
            t = coords.to_seconds(float(n["time"]))
            e = ev.evidence(key, t)
            hit_cost += (max(0.0, active.DRUM_HIT_EXPECT - e)
                         + DRUM_REF_WEIGHT * max(0.0, DRUM_REF_EVIDENCE - min(e, DRUM_REF_EVIDENCE)))
            if e < active.DRUM_HIT_EXPECT:
                weak += 1
            if e < DRUM_STRONG_EXPECT:
                weak_label += 1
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
        return hit_cost + unexplained, {"hits": len(hits), "weak_hits": weak,
                                        "weak_label_hits": weak_label,
                                        "unexplained_peaks": peaks}

    before_cost, before_detail = bar_cost(current)
    cand = candidate if candidate is not None else current
    after_cost, after_detail = bar_cost(cand)
    rng_cur = _range_filter(current, coords, bar_start, bar_end, beat_start, beat_end)
    rng_aft = _range_filter(cand, coords, bar_start, bar_end, beat_start, beat_end)
    changed = _diff_count(rng_cur, rng_aft)
    penalty, penalty_detail = _drum_edit_penalty(ev, coords, rng_cur, rng_aft)
    return {
        "part": "drums", "metric": "drum_evidence_cost",
        "cost_before": round(float(before_cost), 4),
        "cost_after": round(float(after_cost), 4),
        "delta": round(float(after_cost - before_cost), 4),
        "changed_notes": int(changed),
        "edit_penalty": round(float(penalty), 4),
        "penalty_detail": penalty_detail,
        "delta_with_edit_penalty": round(float(after_cost - before_cost + penalty), 4),
        "improvement": bool(after_cost - before_cost + penalty < -1e-6),
        "before": before_detail, "after": after_detail,
        "substem_evidence": bool(getattr(ev, "substem_names", [])),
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
                           coords=coords, bar_start=bar_start, bar_end=bar_end, substem_dir=pd,
                           use_model=True)
    raise ValueError(f"score_edit does not support role '{role}' (bass, vocal, drums only)")


def out_of_range_note_issues(notes: list[dict], *, bpb: int = 4) -> list[dict]:
    """Small helper used by tests/diagnosis: notes starting before project bar 1."""
    return [n for n in notes if float(n.get("time", 0)) < -1e-6]
