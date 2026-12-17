"""Reference-free critic for transcription outputs.

The user asked for the workstation to do more than "tune a tool": evaluate what was transcribed against the
audio itself, point at suspicious notes/bars, and feed corrections back.  This module is the first concrete
audit layer.  It does not pretend to know the score; it checks whether the MIDI/analysis agrees with the
stem audio and with the musical grid, and surfaces the places that need another look.  The pipeline already
uses the same evidence for onset/phase calibration, audio-aware legato durations, drum subdivision Viterbi
and chord chroma alignment; the audit makes the remaining uncertainty visible instead of silently trusting
the detectors.
"""
from __future__ import annotations

import json
from pathlib import Path

import librosa
import numpy as np

from ..core import audio_metrics


def _beat_to_sec(beats: np.ndarray, x: float) -> float:
    if len(beats) < 2:
        return float(x)
    if x < 0:
        return float(beats[0] + x * (beats[1] - beats[0]))
    if x >= len(beats) - 1:
        return float(beats[-1] + (x - (len(beats) - 1)) * (beats[-1] - beats[-2]))
    j = int(np.floor(x))
    return float(beats[j] + (x - j) * (beats[j + 1] - beats[j]))


def _band_envelope(wav: Path, f_lo: float, f_hi: float, sr: int = 22050, hop: int = 128):
    y, sr = librosa.load(str(wav), sr=sr, mono=True)
    S = np.abs(librosa.stft(y, n_fft=1024, hop_length=hop))
    freqs = librosa.fft_frequencies(sr=sr, n_fft=1024)
    sel = (freqs >= f_lo) & (freqs <= f_hi)
    e = np.sqrt(np.mean(S[sel] ** 2, axis=0)) if sel.any() else np.sqrt(np.mean(S ** 2, axis=0))
    t = librosa.frames_to_time(np.arange(len(e)), sr=sr, hop_length=hop)
    return t, e


def audit_monophonic(notes: list[dict], wav: Path, tempo: dict, *, role: str, band: tuple[float, float]) -> dict:
    """Check note grid, durations, phantom notes and audio-continuation (early-end) candidates."""
    out = {"role": role, "notes": len(notes)}
    if not notes:
        return out
    beats = np.asarray(tempo["beats"], float)
    t, e = _band_envelope(wav, *band)
    if len(e) == 0:
        return out
    scale = float(np.percentile(e, 95)) + 1e-9
    active = e >= max(scale * 0.06, float(np.percentile(e, 60)) * 0.12)
    notes = sorted(notes, key=lambda n: n["start_beat"])
    starts = np.array([n["start_beat"] for n in notes], float)
    durs = np.array([n["duration_beats"] for n in notes], float)
    on_grid = np.mean(np.abs(starts * 24 - np.round(starts * 24)) < 5e-5) if len(starts) else 0.0
    out["grid_on_fraction"] = round(float(on_grid), 3)
    out["min_duration_beats"] = round(float(durs.min()), 3) if len(durs) else 0.0
    out["short_below_grid"] = int(np.sum(durs < 1 / 8 - 1e-6))
    out["duplicate_starts"] = int(len(starts) - len(set(np.round(starts, 6))))
    out["overlaps"] = int(sum(1 for i in range(len(notes) - 1)
                              if notes[i]["start_beat"] + notes[i]["duration_beats"] > notes[i + 1]["start_beat"] + 1e-6))
    # Frame coverage and per-note energy / continuation checks.
    covered = np.zeros(len(e), bool)
    phantom = early = 0
    flags = []
    frame_active = active
    total_active = int(frame_active.sum())
    for i, n in enumerate(notes):
        s = _beat_to_sec(beats, float(n["start_beat"]))
        en = _beat_to_sec(beats, float(n["start_beat"] + n["duration_beats"]))
        a = int(np.searchsorted(t, s))
        b = int(np.searchsorted(t, max(s + 0.01, en)))
        a = max(0, min(a, len(e) - 1))
        b = max(a + 1, min(b, len(e)))
        covered[a:b] = True
        body = float(np.median(e[a:b])) if b > a else 0.0
        if body < scale * 0.05:
            phantom += 1
            if len(flags) < 12:
                flags.append({"type": "weak-note", "beat": round(float(n["start_beat"]), 2),
                              "pitch": int(n.get("pitch", 0)), "energy": round(body / scale, 3)})
        nxt = float(notes[i + 1]["start_beat"]) if i + 1 < len(notes) else None
        if nxt is not None:
            nsec = _beat_to_sec(beats, nxt)
            # look up to 180 ms after note end: if the stem is still strongly sounding, the note may
            # have been cut early (unless the scorer deliberately notated a rest, which is reviewed).
            g0 = int(np.searchsorted(t, en + 0.015))
            g1 = int(np.searchsorted(t, min(nsec, en + 0.18)))
            if g1 > g0:
                cont = float(np.median(e[g0:g1]))
                if cont > max(body * 0.35, scale * 0.10):
                    early += 1
                    if len(flags) < 12:
                        flags.append({"type": "possible-early-end", "beat": round(float(n["start_beat"]), 2),
                                      "pitch": int(n.get("pitch", 0)),
                                      "gap_beats": round(float(nxt - (n["start_beat"] + n["duration_beats"])), 2),
                                      "tail_rel": round(cont / max(body, 1e-9), 2)})
    out["phantom_notes"] = int(phantom)
    out["possible_early_ends"] = int(early)
    out["active_audio_covered"] = round(float((frame_active & covered).sum() / max(1, total_active)), 3)
    # Coverage-filled notes carry only a low-confidence frame-F0 estimate; report their share so a
    # high active_audio_covered number (which the fill itself contributes to) is not mistaken for
    # independent evidence of transcription accuracy.
    is_fill = []
    for n in notes:
        src = str(n.get("source") or "")
        if src == "fill":
            is_fill.append(True)
        elif not src and role == "bass" and float(n.get("confidence", 1.0)) <= 0.36:
            is_fill.append(True)
        else:
            is_fill.append(False)
    total_dur = float(np.sum(durs)) if len(durs) else 0.0
    fill_dur = float(np.sum([d for d, f in zip(durs, is_fill) if f])) if len(durs) else 0.0
    out["fill_notes"] = int(sum(is_fill))
    out["fill_note_fraction"] = round(float(sum(is_fill)) / max(1, len(notes)), 3)
    out["fill_beat_fraction"] = round(fill_dur / max(1e-9, total_dur), 3)
    out["flags"] = flags
    return out


def audit_midi_files(out_dir: Path) -> dict:
    """Scan generated MIDI files for zero-length / overlapping same-pitch events."""
    import mido

    res = {}
    for p in sorted((out_dir / "midi").glob("*.mid")):
        mid = mido.MidiFile(p)
        issues = {"zero_length": 0, "same_tick_off_after_on": 0, "notes": 0}
        for tr in mid.tracks:
            abs_tick, stack = 0, {}
            for msg in tr:
                abs_tick += msg.time
                if msg.type == "note_on" and msg.velocity > 0:
                    key = (msg.channel, msg.note)
                    if key in stack:
                        issues["same_tick_off_after_on"] += 1
                    stack[key] = abs_tick
                    issues["notes"] += 1
                elif msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0):
                    key = (msg.channel, msg.note)
                    if key in stack:
                        if abs_tick <= stack[key]:
                            issues["zero_length"] += 1
                        del stack[key]
        res[p.name] = issues
    return res


def audit_drums(out_dir: Path) -> dict:
    from ..parts.drums.events import Transcription
    from ..parts.drums.quantize import quantize

    p = out_dir / "analysis" / "drums_raw.json"
    if not p.exists():
        return {}
    tr = Transcription.load(p)
    tempo = json.loads((out_dir / "analysis" / "tempo.json").read_text(encoding="utf-8"))
    stats: dict = {}
    bars = quantize(tr, beats_per_bar=tempo.get("beats_per_bar", 4), phase=tempo.get("phase"), stats=stats)
    subdivs = [b.subdiv for bar in bars for b in bar.beats]
    counts = {str(k): sum(1 for s in subdivs if s == k) for k in sorted(set(subdivs))}
    return {"hits": len(tr.hits), "bars": len(bars), "beat_subdivisions": counts,
            "beat_count": len(subdivs), **stats}


def audit_chords(out_dir: Path) -> dict:
    p = out_dir / "analysis" / "chords.json"
    if not p.exists():
        return {}
    ch = json.loads(p.read_text(encoding="utf-8"))
    confs = [float(c.get("confidence", 0.0)) for c in ch if c.get("symbol") != "N"]
    weak = [{"beat": c["start_beat"], "symbol": c["symbol"], "confidence": round(float(c.get("confidence", 0)), 2)}
            for c in ch if c.get("symbol") != "N" and float(c.get("confidence", 0)) < 0.5]
    on_beat = sum(1 for c in ch if abs(c["start_beat"] - round(c["start_beat"])) < 1e-6)
    return {"segments": len(ch), "on_beat_fraction": round(on_beat / max(1, len(ch)), 3),
            "mean_confidence": round(float(np.mean(confs)), 3) if confs else 0.0,
            "weak_segments": weak[:12], "weak_count": len(weak)}


def audit_previews(out_dir: Path) -> dict:
    """Objective check of rendered guide previews: silent or clipped files become audit flags."""
    res: dict = {}
    for p in sorted((out_dir / "audio").glob("*_preview.wav")):
        try:
            m = audio_metrics.inspect_audio(p, segment_seconds=0)
        except Exception as exc:
            res[p.name] = {"error": f"{type(exc).__name__}: {exc}"}
            continue
        res[p.name] = {k: m.get(k) for k in
                       ("seconds", "peak_dbfs", "rms_dbfs", "clipped_samples", "active_span_seconds")}
    return res


def audit_project(out_dir: Path) -> dict:
    tempo = json.loads((out_dir / "analysis" / "tempo.json").read_text(encoding="utf-8"))
    out: dict = {"midi": audit_midi_files(out_dir), "drums": audit_drums(out_dir), "chords": audit_chords(out_dir),
                 "previews": audit_previews(out_dir)}
    bass_p = out_dir / "analysis" / "bass.json"
    if bass_p.exists():
        b = json.loads(bass_p.read_text(encoding="utf-8"))
        out["bass"] = audit_monophonic(b.get("quantized", []), out_dir / "audio" / "bass.wav", tempo,
                                       role="bass", band=(30.0, 500.0))
        # Independent cross-check of coverage-fill pitches against the Basic Pitch onsets saved by
        # the pipeline (when present): exact or octave match within 120 ms.
        bp_p = out_dir / "analysis" / "bass_bp_onsets.json"
        if bp_p.exists() and out["bass"].get("fill_notes"):
            try:
                bp = json.loads(bp_p.read_text(encoding="utf-8"))
                cand = np.asarray([[float(t), int(p)] for t, p in bp], float) if bp else np.zeros((0, 2))
                beats = np.asarray(tempo.get("beats", []), float)
                checked = ok = 0
                for n in b.get("quantized", []):
                    src = str(n.get("source") or "")
                    is_fill = src == "fill" or (not src and float(n.get("confidence", 1.0)) <= 0.36)
                    if not is_fill or not len(cand):
                        continue
                    t = _beat_to_sec(beats, float(n["start_beat"]))
                    near = np.abs(cand[:, 0] - t) <= 0.12
                    if not near.any():
                        continue
                    checked += 1
                    p = int(n["pitch"])
                    if any(int(q) == p or (int(q) - p) % 12 == 0 for q in cand[near, 1]):
                        ok += 1
                if checked:
                    out["bass"]["fill_bp_pitch_support"] = round(ok / checked, 3)
                    out["bass"]["fill_bp_checked"] = checked
            except Exception:
                pass
    voc_p = out_dir / "analysis" / "vocals.json"
    if voc_p.exists():
        v = json.loads(voc_p.read_text(encoding="utf-8"))
        wav = out_dir / "audio" / "vocals.wav"
        if not wav.exists():
            wav = out_dir / "audio" / "lead_vocal.wav"
        out["vocal"] = audit_monophonic(v.get("notes", []), wav, tempo,
                                        role="vocal", band=(80.0, 4000.0))
    flags: list[str] = []
    for name, info in out.get("midi", {}).items():
        if info.get("zero_length") or info.get("same_tick_off_after_on"):
            flags.append(f"midi/{name}: {info}")
    for part in ("bass", "vocal"):
        a = out.get(part, {})
        if a.get("short_below_grid") or a.get("overlaps") or a.get("duplicate_starts"):
            flags.append(f"{part}: grid/duration sanity issues")
        if a.get("possible_early_ends", 0) > max(2, 0.05 * max(1, a.get("notes", 0))):
            flags.append(f"{part}: {a['possible_early_ends']} possible early-ended notes need review")
        if part == "bass" and a.get("fill_note_fraction", 0.0) > 0.4:
            flags.append(f"bass: {a['fill_note_fraction']:.0%} of notes are low-confidence coverage fill "
                         "(independent pitch evidence is limited)")
    d = out.get("drums", {})
    if d.get("dropped_hits"):
        flags.append(f"drums: {d['dropped_hits']} hit(s) collided at the same slot and were merged")
    for name, info in out.get("previews", {}).items():
        if info.get("error"):
            flags.append(f"preview {name}: {info['error']}")
        elif info.get("active_span_seconds") is None or info.get("peak_dbfs") is None:
            flags.append(f"preview {name}: silent")
        elif info.get("clipped_samples"):
            flags.append(f"preview {name}: {info['clipped_samples']} clipped samples")
    out["flags"] = flags
    (out_dir / "analysis" / "audit.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out
