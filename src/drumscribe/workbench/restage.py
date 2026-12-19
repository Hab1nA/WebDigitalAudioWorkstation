"""Selective pipeline stage re-runs for the AI review agent.

Each stage re-runs one detector/analysis stage against the project's existing stems,
tempo map and sidecars, returning candidate notes and sidecar updates.  Running into a
temporary folder for ``dry_run=True`` guarantees no project mutation; the workbench
mixin applies sidecars + note edits only when the caller asks for it.

Ponytail: these functions mirror the per-part detector sequence in ``pipeline.run``
without regenerating MIDI/scores/Serum patches — ``render`` rebuilds the derived
deliverables from the updated track notes.  If the pipeline part sequence changes,
keep these two in sync (tests cover the shared contracts).
"""
from __future__ import annotations

import copy
import json
import tempfile
from dataclasses import asdict
from pathlib import Path

import numpy as np

from ..parts.drums import quantize as drum_quantize
from ..parts.drums import export as drum_export
from ..parts.drums.events import GM_NOTE, Transcription
from ..transcribe import (
    active,
    articulation,
    btc as btc_mod,
    chords as chords_mod,
    drums_fine,
    evidence,
    game as game_mod,
    key as key_mod,
    pitch,
    tempo as tempo_mod,
)
from ..transcribe.coords import Coords, load_coords
from .rebuild import role_for_track


def _spec(desc: str, role: str | None, params: dict) -> dict:
    return {"description": desc, "role": role,
            "params": {k: {kk: vv for kk, vv in v.items() if kk != "default"}
                       for k, v in params.items()},
            "defaults": {k: v.get("default") for k, v in params.items()}}


STAGES: dict[str, dict] = {
    "drums_fine": _spec(
        "Re-label saved drum hits with DrumSep substems (and optional snare/tom refinement), "
        "re-quantize and re-run the drum active critic; updates the drums track.",
        "drums",
        {
            "use_mvsep": {"type": "boolean", "default": False,
                          "description": "allow MVSEP DrumSep when substems are not cached"},
            "use_onset_model": {"type": "boolean", "default": True,
                                "description": "use the audio multi-label onset model (candidate onsets + substems)"},
            "adtf_threshold": {"type": "number", "default": 0.20, "min": 0.05, "max": 0.9},
            "snare_add_rs": {"type": "number", "default": 16.0, "min": 4.0, "max": 40.0},
            "snare_add_ls": {"type": "number", "default": 2.0, "min": 0.0, "max": 20.0},
            "snare_add_diff": {"type": "number", "default": 10.0, "min": 0.0, "max": 30.0},
            "active": {"type": "boolean", "default": True},
        }),
    "drums": _spec("Re-run drum fine labelling + quantisation + active critic from saved raw hits.",
                   "drums",
                   {
                       "use_mvsep": {"type": "boolean", "default": False},
                       "use_onset_model": {"type": "boolean", "default": True,
                                           "description": "use the audio multi-label onset model"},
                       "adtf_threshold": {"type": "number", "default": 0.20, "min": 0.05, "max": 0.9},
                       "snare_add_rs": {"type": "number", "default": 16.0, "min": 4.0, "max": 40.0},
                       "snare_add_ls": {"type": "number", "default": 2.0, "min": 0.0, "max": 20.0},
                       "snare_add_diff": {"type": "number", "default": 10.0, "min": 0.0, "max": 30.0},
                       "active": {"type": "boolean", "default": True},
                   }),
    "bass": _spec("Re-run bass transcription (SwiftF0 + Basic Pitch onsets, coverage fill, active critic, slides).",
                  "bass",
                  {
                      "confidence": {"type": "number", "default": 0.70, "min": 0.05, "max": 1.0},
                      "hold_ms": {"type": "number", "default": 70.0, "min": 0.0, "max": 500.0},
                      "fmin": {"type": "number", "default": 25.0, "min": 10.0, "max": 200.0},
                      "fmax": {"type": "number", "default": 400.0, "min": 100.0, "max": 1000.0},
                      "split_margin": {"type": "number", "default": 0.06, "min": 0.0, "max": 0.5},
                      "subdiv": {"type": "integer", "default": 4, "min": 1, "max": 16},
                      "legato": {"type": "boolean", "default": True},
                      "fill_active": {"type": "boolean", "default": True},
                      "fill_active_fraction": {"type": "number", "default": 0.35, "min": 0.0, "max": 1.0},
                      "fill_fmin": {"type": "number", "default": 25.0, "min": 10.0, "max": 200.0},
                      "fill_fmax": {"type": "number", "default": 400.0, "min": 50.0, "max": 1000.0},
                      "fill_pitch_window": {"type": "integer", "default": 3, "min": 0, "max": 12},
                      "fill_split_onsets": {"type": "boolean", "default": True},
                      "use_bp_onsets": {"type": "boolean", "default": True},
                      "active": {"type": "boolean", "default": True},
                      "second_check": {"type": "boolean", "default": True},
                      "slides": {"type": "boolean", "default": True},
                  }),
    "vocals": _spec("Re-run vocal melody (GAME or SwiftF0, quantise, active critic).", "vocal",
                    {
                        "backend": {"type": "string", "enum": ["auto", "game", "swiftf0"], "default": "auto"},
                        "fmin": {"type": "number", "default": 65.0, "min": 30.0, "max": 200.0},
                        "fmax": {"type": "number", "default": 1200.0, "min": 300.0, "max": 2000.0},
                        "confidence": {"type": "number", "default": 0.3, "min": 0.0, "max": 1.0},
                        "hold_ms": {"type": "number", "default": 80.0, "min": 0.0, "max": 500.0},
                        "split_margin": {"type": "number", "default": 0.08, "min": 0.0, "max": 0.5},
                        "subdiv": {"type": "integer", "default": 4, "min": 1, "max": 16},
                        "legato": {"type": "boolean", "default": False},
                        "reuse_game": {"type": "boolean", "default": True},
                        "active": {"type": "boolean", "default": True},
                        "second_check": {"type": "boolean", "default": True},
                    }),
    "chords": _spec("Re-run chord detection (BTC + chroma alignment or chroma template fallback).", "chords",
                    {
                        "backend": {"type": "string", "enum": ["auto", "btc", "chroma"], "default": "auto"},
                        "flat": {"type": "boolean", "default": None},
                        "step": {"type": "number", "default": 0.0833333, "min": 0.01, "max": 1.0},
                        "chroma_weight": {"type": "number", "default": 0.8, "min": 0.0, "max": 4.0},
                        "btc_weight": {"type": "number", "default": 0.25, "min": 0.0, "max": 4.0},
                        "change_penalty": {"type": "number", "default": 0.5, "min": 0.0, "max": 4.0},
                        "active": {"type": "boolean", "default": True},
                    }),
    "active": _spec("Re-run the active counterfactual critic on the current project notes of one part "
                    "(bass or vocal).", None,
                    {
                        "part": {"type": "string", "enum": ["bass", "vocal"], "default": "bass"},
                        "second_check": {"type": "boolean", "default": True},
                    }),
    "sections": _spec("Re-detect section markers from the mix/beat grid.", None, {}),
    "key": _spec("Re-detect the song key from the mix stem.", None, {}),
}


def _validate_params(stage: str, params: dict | None) -> dict:
    if stage not in STAGES:
        raise ValueError(f"unknown stage '{stage}' (available: {', '.join(STAGES)})")
    spec = STAGES[stage]["params"]
    defaults = STAGES[stage].get("defaults") or {}
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise ValueError("params must be a JSON object")
    unknown = sorted(set(params) - set(spec))
    if unknown:
        raise ValueError(f"stage '{stage}' does not accept: {', '.join(unknown)}")
    out = {}
    for key, pspec in spec.items():
        val = params.get(key, defaults.get(key))
        typ = pspec.get("type", "string")
        if typ == "boolean":
            if val is None and pspec.get("default") is None:
                out[key] = None
            elif not isinstance(val, bool):
                raise ValueError(f"params.{key} must be a boolean")
            else:
                out[key] = val
        elif typ == "integer":
            if isinstance(val, bool) or not isinstance(val, int):
                raise ValueError(f"params.{key} must be an integer")
            if "min" in pspec and val < pspec["min"] or "max" in pspec and val > pspec["max"]:
                raise ValueError(f"params.{key} must be in {pspec.get('min')}..{pspec.get('max')}")
            out[key] = val
        elif typ == "number":
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not np.isfinite(val):
                raise ValueError(f"params.{key} must be a finite number")
            if "min" in pspec and val < pspec["min"] or "max" in pspec and val > pspec["max"]:
                raise ValueError(f"params.{key} must be in {pspec.get('min')}..{pspec.get('max')}")
            out[key] = float(val)
        else:
            if not isinstance(val, str) or ("enum" in pspec and val not in pspec["enum"]):
                raise ValueError(f"params.{key} must be one of {pspec.get('enum')}")
            out[key] = val
    return out


def _read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _stem(project_dir: Path, names: tuple[str, ...]) -> Path | None:
    d = Path(project_dir) / "audio"
    for n in names:
        if (d / n).is_file():
            return d / n
    return None


def _role_track(model: dict, role: str) -> dict | None:
    for tr in model.get("tracks") or []:
        if role_for_track(tr) == role:
            return tr
    return None


def _clean_notes(notes: list[dict]) -> list[dict]:
    out = []
    for n in notes:
        out.append({"time": round(float(n["time"]), 6), "duration": round(float(n["duration"]), 6),
                    "pitch": int(n["pitch"]), "velocity": round(float(n.get("velocity", 90)), 1),
                    "channel": int(n.get("channel", 0))})
    out.sort(key=lambda n: (n["time"], n["pitch"], n["duration"]))
    return out


def _note_diff(a: list[dict], b: list[dict]) -> int:
    def key(n):
        return (round(float(n["time"]), 4), round(float(n["duration"]), 4), int(n["pitch"]))
    sa, sb = sorted(key(n) for n in a), sorted(key(n) for n in b)
    i = j = common = 0
    while i < len(sa) and j < len(sb):
        if sa[i] == sb[j]:
            common += 1
            i += 1
            j += 1
        elif sa[i] < sb[j]:
            i += 1
        else:
            j += 1
    return max(len(sa), len(sb)) - common


def _pitch_notes_from_project(notes: list[dict], coords: Coords) -> list[pitch.PitchNote]:
    out = []
    for n in notes:
        sb = coords.to_song_beat(float(n["time"]))
        s = coords.song_seconds(sb)
        dur = float(n["duration"])
        e = coords.song_seconds(sb + dur)
        out.append(pitch.PitchNote(start=float(s), end=float(max(e, s + 0.01)), pitch=int(n["pitch"]),
                                   velocity=int(round(float(n.get("velocity", 90)))), confidence=1.0,
                                   start_beat=round(float(sb), 6), duration_beats=round(dur, 6),
                                   source="project"))
    out.sort(key=lambda n: (n.start_beat, n.pitch))
    return out


def _pitch_to_project(notes: list[pitch.PitchNote], coords: Coords) -> list[dict]:
    out = []
    for n in notes:
        if n.start_beat is None or n.duration_beats is None:
            continue
        out.append({"time": round(float(n.start_beat) - coords.shift, 6),
                    "duration": round(float(n.duration_beats), 6), "pitch": int(n.pitch),
                    "velocity": round(float(n.velocity), 1), "channel": 0})
    return _clean_notes(out)


def _score(project_dir: Path, role: str, before: list[dict], after: list[dict]) -> dict | None:
    try:
        return evidence.score_project_edit(project_dir, role, before, after)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


# ---------------------------------------------------------------- stage implementations


def _stage_drums(project_dir: Path, model: dict, coords: Coords, tempo, p: dict, dry_run: bool,
                 stage: str) -> dict:
    drums_wav = _stem(project_dir, ("drums.wav",))
    if drums_wav is None:
        raise ValueError("no drum stem in project audio/")
    raw_path = project_dir / "analysis" / "drums_raw.json"
    if not raw_path.is_file():
        raise ValueError("analysis/drums_raw.json is missing; use full retranscribe")
    raw = Transcription.load(raw_path)
    hits = copy.deepcopy(raw.hits)
    warnings: list[str] = []
    fine_meta: dict = {}
    tmp_ctx = tempfile.TemporaryDirectory(prefix="drumscribe-stage-") if dry_run else None
    try:
        out_dir = Path(tmp_ctx.name) if tmp_ctx else project_dir
        if p.get("label", True) or stage == "drums_fine":
            try:
                fine_meta = drums_fine.label_fine(
                    hits, drums_wav, project_dir, out_dir, use_mvsep=bool(p["use_mvsep"]),
                    use_onset_model=bool(p.get("use_onset_model", True)),
                    adtf_threshold=float(p.get("adtf_threshold", 0.20)),
                    snare_add_rs=float(p.get("snare_add_rs", 16.0)),
                    snare_add_ls=float(p.get("snare_add_ls", 2.0)),
                    snare_add_diff=float(p.get("snare_add_diff", 10.0)))
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"drums fine labelling skipped ({type(exc).__name__}: {exc})")
        tr = Transcription(audio=raw.audio, hits=hits, beats=tempo.beats, downbeats=tempo.downbeats)
        collision_stats: dict = {}
        bars = drum_quantize.quantize(tr, beats_per_bar=tempo.beats_per_bar,
                                      phase=tempo.tempo.phase, stats=collision_stats)
        active_rep: dict = {"enabled": False}
        if bars and p.get("active", True):
            try:
                bars, active_rep = active.adjust_drums(bars, drums_wav, tempo)
            except Exception as exc:  # noqa: BLE001
                active_rep = {"error": f"{type(exc).__name__}: {exc}"}
                warnings.append(f"drums active critic skipped ({type(exc).__name__}: {exc})")
        notes_after = []
        for pos, key, vel, dur in drum_export.drum_hits(bars):
            if key in GM_NOTE:
                notes_after.append({"time": round(float(pos) - coords.shift, 6),
                                    "duration": round(float(dur), 6), "pitch": int(GM_NOTE[key]),
                                    "velocity": int(vel), "channel": 9})
        notes_after = _clean_notes(notes_after)
    finally:
        if tmp_ctx:
            tmp_ctx.cleanup()
    existing = _read_json(project_dir / "analysis" / "drums.json", {}) or {}
    drums_summary = dict(existing)
    drums_summary.update({"hits": len(hits), "bars": len(bars), "notes": len(notes_after),
                          "collision_stats": collision_stats, "fine_labels": fine_meta or existing.get("fine_labels", {}),
                          "active": active_rep})
    sidecar: dict = {"analysis/drums.json": drums_summary}
    if fine_meta.get("labeled"):
        sidecar["analysis/drums_raw.json"] = asdict(tr)
    return {"role": "drums", "notes_after": notes_after, "sidecar_writes": sidecar,
            "summary": {"hits": len(hits), "bars": len(bars), "notes": len(notes_after),
                        "fine_labels": fine_meta, "active": active_rep, "collision_stats": collision_stats},
            "warnings": warnings}


def _stage_bass(project_dir: Path, model: dict, coords: Coords, tempo, p: dict, dry_run: bool,
                stage: str) -> dict:
    bass_wav = _stem(project_dir, ("bass.wav",))
    if bass_wav is None:
        raise ValueError("no bass stem in project audio/")
    warnings: list[str] = []
    bp = pitch.basic_pitch_onsets(bass_wav) if p["use_bp_onsets"] else []
    if bp:
        bp = pitch.filter_onset_candidates(bp, bass_wav)
    env = None
    try:
        env = pitch.onset_envelope(bass_wav, fmax=1000)
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"onset refinement unavailable ({type(exc).__name__}: {exc})")

    def prep(ns):
        if env is not None:
            ns = pitch.refine_onsets(ns, bass_wav, envelope=env, fmax=1000)
        delta = pitch.calibrate_phase(ns, tempo, subdiv=4)
        return pitch.shift_notes(ns, delta), delta

    pr = pitch.transcribe(bass_wav, fmin=p["fmin"], fmax=p["fmax"], confidence=p["confidence"],
                          hold_ms=p["hold_ms"])
    if bp:
        pr.notes = pitch.split_at_candidates(pr.notes, bp, margin=p["split_margin"])
    else:
        pr.notes = pitch.split_at_onsets(pr.notes, bass_wav, margin=p["split_margin"])
    pr.notes, phase = prep(pr.notes)
    warnings += list(pr.warnings)
    q = pitch.quantize(pr.notes, tempo, monophonic=True, subdiv=p["subdiv"], legato=p["legato"],
                       rest_min_beats=0.5)
    raw_quantized = len(q)
    fill_stats = {"filled_notes": 0, "extended_notes": 0, "filled_beats": 0.0, "needed_slots": 0}
    if p["fill_active"]:
        q, fill_stats = pitch.fill_active_gaps(
            q, bass_wav, tempo, onset_candidates=bp or None, subdiv=p["subdiv"],
            active_fraction=p["fill_active_fraction"], fmin=p["fill_fmin"], fmax=p["fill_fmax"],
            pitch_window=p["fill_pitch_window"], split_onsets=p["fill_split_onsets"])
    active_rep: dict = {"enabled": False}
    if p["active"] and q:
        try:
            second_raw = None
            if not p["second_check"]:
                second_raw = []
            else:
                cache = project_dir / "analysis" / "bass_bp_notes.json"
                data = _read_json(cache, None)
                if isinstance(data, list):
                    second_raw = data
            q, active_rep = active.adjust_bass(q, bass_wav, tempo, second_raw=second_raw,
                                               out_dir=project_dir)
        except Exception as exc:  # noqa: BLE001
            active_rep = {"error": f"{type(exc).__name__}: {exc}"}
            warnings.append(f"bass active critic skipped ({type(exc).__name__}: {exc})")
    slide_rep: dict = {"glides": 0, "slides": 0, "details": []}
    if p["slides"] and q:
        try:
            q, slide_rep = articulation.detect_bass_slides(q, bass_wav, tempo)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"bass slide detection skipped ({type(exc).__name__}: {exc})")
    pitch.assign_tab(q)
    notes_after = _pitch_to_project(q, coords)
    existing = _read_json(project_dir / "analysis" / "bass.json", {}) or {}
    payload = pitch.to_json(pr, tempo)
    payload["quantized"] = [n.to_dict() for n in q]
    payload["coverage_fill"] = fill_stats
    payload["active"] = active_rep
    payload["slides"] = slide_rep
    payload["shift"] = round(float(coords.shift), 6)
    payload["raw_quantized_notes"] = raw_quantized
    payload["raw_dropped"] = max(0, len(pr.notes) - raw_quantized)
    payload["timbre"] = existing.get("timbre") or {}
    sidecar: dict = {"analysis/bass.json": payload}
    if bp:
        sidecar["analysis/bass_bp_onsets.json"] = bp
    return {"role": "bass", "notes_after": notes_after, "sidecar_writes": sidecar,
            "summary": {"backend": pr.backend, "raw_notes": len(pr.notes), "quantized_notes": len(q),
                        "coverage_fill": fill_stats, "active": active_rep, "slides": slide_rep.get("slides", 0),
                        "phase_shift_ms": round(phase * 1000, 1),
                        "basic_pitch_onsets": len(bp) if bp else 0},
            "warnings": warnings}


def _stage_vocals(project_dir: Path, model: dict, coords: Coords, tempo, p: dict, dry_run: bool,
                  stage: str) -> dict:
    voc_wav = _stem(project_dir, ("lead_vocal.wav", "vocals.wav", "vocal.wav"))
    if voc_wav is None:
        raise ValueError("no vocal stem in project audio/")
    warnings: list[str] = []
    notes = None
    backend = "swift-f0+onsets"
    raw_game = None
    if p["backend"] in ("auto", "game"):
        cache = project_dir / "analysis" / "vocals_game.json"
        if p["reuse_game"] and cache.is_file():
            try:
                data = _read_json(cache, []) or []
                notes = [pitch.PitchNote(start=float(a), end=float(b), pitch=int(round(pp)), velocity=90,
                                         confidence=1.0) for a, b, pp in data if b > a]
                backend = "GAME-1.0.3-large-onnx (raw reused)"
            except Exception:
                notes = None
        if notes is None:
            try:
                notes = game_mod.transcribe(voc_wav)
            except Exception as exc:  # noqa: BLE001
                notes = None
                warnings.append(f"vocal: GAME failed ({type(exc).__name__}: {exc})")
            if notes:
                backend = "GAME-1.0.3-large-onnx"
                raw_game = [[round(float(n.start), 4), round(float(n.end), 4), int(n.pitch)] for n in notes]
            elif p["backend"] == "game":
                warnings.append("vocal: GAME unavailable; falling back to SwiftF0")
    if notes is None:
        pr = pitch.transcribe(voc_wav, fmin=p["fmin"], fmax=p["fmax"], confidence=p["confidence"],
                              hold_ms=p["hold_ms"])
        phase = pitch.calibrate_phase(pr.notes, tempo, subdiv=4)
        pr.notes = pitch.shift_notes(pr.notes, phase)
        pr.notes = pitch.split_at_onsets(pr.notes, voc_wav, margin=p["split_margin"])
    else:
        pr = pitch.PitchResult(notes=notes, backend=backend)
        phase = pitch.calibrate_phase(pr.notes, tempo, subdiv=4)
        pr.notes = pitch.shift_notes(pr.notes, phase)
    warnings += list(pr.warnings)
    pr.notes, dropped = pitch.filter_vocal_range(pr.notes)
    vocal_raw = len(pr.notes)
    q = pitch.quantize(pr.notes, tempo, monophonic=True, subdiv=p["subdiv"], legato=p["legato"])
    active_rep: dict = {"enabled": False}
    if p["active"] and q:
        try:
            second_raw = None if p["second_check"] else []
            q, active_rep = active.adjust_vocal(q, voc_wav, tempo, second_raw=second_raw)
        except Exception as exc:  # noqa: BLE001
            active_rep = {"error": f"{type(exc).__name__}: {exc}"}
            warnings.append(f"vocal active critic skipped ({type(exc).__name__}: {exc})")
    notes_after = _pitch_to_project(q, coords)
    sidecar: dict = {"analysis/vocals.json": {
        "backend": pr.backend, "range": pr.range, "notes": [n.to_dict() for n in q], "active": active_rep}}
    if raw_game:
        sidecar["analysis/vocals_game.json"] = raw_game
    return {"role": "vocal", "notes_after": notes_after, "sidecar_writes": sidecar,
            "summary": {"backend": pr.backend, "raw_notes": len(pr.notes), "quantized_notes": len(q),
                        "dropped_low_artifacts": dropped, "raw_dropped": max(0, vocal_raw - len(q)),
                        "phase_shift_ms": round(phase * 1000, 1), "active": active_rep},
            "warnings": warnings}


def _stage_chords(project_dir: Path, model: dict, coords: Coords, tempo, p: dict, dry_run: bool,
                  stage: str) -> dict:
    audio_dir = project_dir / "audio"
    mix_wav = _stem(project_dir, ("mix.wav",)) or _stem(project_dir, ("drums.wav", "bass.wav"))
    if mix_wav is None:
        raise ValueError("no mix/stem audio in project audio/")
    harmonic_paths = [audio_dir / n for n in ("guitar.wav", "piano.wav", "other.wav")
                      if (audio_dir / n).is_file()]
    key_doc = _read_json(project_dir / "analysis" / "key.json", {}) or {}
    flat = bool(p["flat"]) if p["flat"] is not None else int(key_doc.get("fifths") or 0) < 0
    warnings: list[str] = []
    ch = None
    backend = "chroma"
    if p["backend"] in ("auto", "btc") and btc_mod.available():
        try:
            raw_ch = btc_mod.detect(mix_wav, tempo, flat=flat)
            if raw_ch:
                ch = chords_mod.align_btc(raw_ch, tempo, harmonic_paths, flat=flat, step=p["step"],
                                          chroma_weight=p["chroma_weight"], btc_weight=p["btc_weight"],
                                          change_penalty=p["change_penalty"])
                backend = "BTC + chroma grid alignment" if harmonic_paths else "BTC"
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"chords: BTC failed ({type(exc).__name__}: {exc}); chroma fallback")
    if ch is None:
        ch = chords_mod.detect(mix_wav, tempo, None, flat=flat)
        ch = chords_mod.snap(ch, tempo, grid=0.5)
        backend = "chroma"
    active_rep: dict = {"enabled": False}
    if p["active"] and ch:
        try:
            ch, active_rep = active.adjust_chords(ch, tempo, mix_wav, harmonic_paths, flat=flat)
        except Exception as exc:  # noqa: BLE001
            active_rep = {"error": f"{type(exc).__name__}: {exc}"}
            warnings.append(f"chords active critic skipped ({type(exc).__name__}: {exc})")
    raw = chords_mod.to_midi_notes(ch)
    notes_after = _clean_notes([{"time": round(float(n.start_beat) - coords.shift, 6),
                                 "duration": round(float(n.duration_beats), 6), "pitch": int(n.pitch),
                                 "velocity": float(n.velocity), "channel": 0} for n in raw])
    sidecar: dict = {
        "analysis/chords.json": [c.to_dict() for c in ch],
        "analysis/chords.md": chords_mod.chart(ch, tempo.bars),
    }
    return {"role": "chords", "notes_after": notes_after, "sidecar_writes": sidecar,
            "summary": {"backend": backend, "segments": len(ch), "active": active_rep},
            "warnings": warnings}


def _stage_active(project_dir: Path, model: dict, coords: Coords, tempo, p: dict, dry_run: bool,
                  stage: str) -> dict:
    part = p["part"]
    tr = _role_track(model, part)
    if tr is None:
        raise ValueError(f"no {part} note track in project")
    wav = _stem(project_dir, ("bass.wav",)) if part == "bass" else \
        _stem(project_dir, ("lead_vocal.wav", "vocals.wav", "vocal.wav"))
    if wav is None:
        raise ValueError(f"no {part} stem in project audio/")
    current = _clean_notes([{k: n[k] for k in ("time", "duration", "pitch", "velocity", "channel") if k in n}
                            for n in (tr.get("notes") or [])])
    notes = _pitch_notes_from_project(current, coords)
    warnings: list[str] = []
    second_raw = None
    if not p["second_check"]:
        second_raw = []
    elif part == "bass":
        cache = _read_json(project_dir / "analysis" / "bass_bp_notes.json", None)
        if isinstance(cache, list):
            second_raw = cache
    if part == "bass":
        q, rep = active.adjust_bass(notes, wav, tempo, second_raw=second_raw, out_dir=project_dir)
    else:
        q, rep = active.adjust_vocal(notes, wav, tempo, second_raw=second_raw)
    notes_after = _pitch_to_project(q, coords)
    return {"role": part, "notes_after": notes_after, "sidecar_writes": {},
            "summary": {"part": part, "active": rep}, "warnings": warnings}


def _stage_sections(project_dir: Path, model: dict, coords: Coords, tempo, p: dict, dry_run: bool,
                    stage: str) -> dict:
    mix = _stem(project_dir, ("mix.wav", "drums.wav", "bass.wav"))
    if mix is None:
        raise ValueError("no audio stem for section detection")
    sections = tempo_mod.detect_sections(project_dir, mix, tempo)
    return {"role": None, "notes_after": None, "sidecar_writes": {"analysis/sections.json": sections},
            "summary": {"sections": len(sections)}, "warnings": []}


def _stage_key(project_dir: Path, model: dict, coords: Coords, tempo, p: dict, dry_run: bool,
               stage: str) -> dict:
    mix = _stem(project_dir, ("mix.wav", "drums.wav", "bass.wav"))
    if mix is None:
        raise ValueError("no audio stem for key detection")
    name, fifths = key_mod.detect_key(mix)
    return {"role": None, "notes_after": None,
            "sidecar_writes": {"analysis/key.json": {"name": name, "fifths": int(fifths)}},
            "summary": {"name": name, "fifths": int(fifths)}, "warnings": []}


_IMPL = {
    "drums_fine": _stage_drums, "drums": _stage_drums, "bass": _stage_bass,
    "vocals": _stage_vocals, "chords": _stage_chords, "active": _stage_active,
    "sections": _stage_sections, "key": _stage_key,
}


def run_stage(project_dir: Path, model: dict, stage: str, params: dict | None = None, *,
              dry_run: bool = False) -> dict:
    """Run one stage without mutating the project; returns notes_after + sidecar_writes."""
    pd = Path(project_dir)
    clean_params = _validate_params(stage, params)
    coords = load_coords(pd)
    tempo = tempo_mod.load_result(pd / "analysis")
    spec = STAGES[stage]
    role = spec["role"]
    if stage == "active":
        role = clean_params["part"]
    track = _role_track(model, role) if role else None
    before = _clean_notes([{k: n[k] for k in ("time", "duration", "pitch", "velocity", "channel") if k in n}
                           for n in (track.get("notes") or [])]) if track else []
    res = _IMPL[stage](pd, model, coords, tempo, clean_params, dry_run, stage)
    after = res.get("notes_after")
    changed = _note_diff(before, after) if after is not None else 0
    out = {
        "stage": stage, "params": clean_params, "dry_run": bool(dry_run),
        "role": role, "track_id": track.get("id") if track else None,
        "changed_notes": changed, "summary": res.get("summary") or {},
        "warnings": res.get("warnings") or [],
    }
    if track is not None and after is not None:
        out["notes_before"] = before
        out["notes_after"] = after
        if role in ("bass", "vocal", "drums"):
            out["evidence"] = _score(pd, role, before, after)
    if not dry_run and res.get("sidecar_writes"):
        out["sidecar_writes"] = res["sidecar_writes"]
    return out
