"""Transcription accuracy benchmark: controlled synthetic ground truth + real-song fidelity checks.

The four reference-song folders only cover bass, and they cannot validate triplets, sextuplets or
timbre labels (reference scores are straight-grid). This module adds measurable, repeatable
ground truth that does not depend on a hand-made score:

* synthetic audio rendered with FluidSynth GM instruments (exact known notes/classes):
  bass line (repeated low notes, octave jumps, triplets, dotted, syncopation, rests),
  drum kit groove (8th hats, open/closed hats, ride, crash, toms, simultaneous hits, triplet fill),
  chord progression (piano chord labels + boundary timing) and a vocal-like monophonic melody;
* direct quantizer checks (pitched adaptive grid + drum Viterbi) with controlled jitter;
* reference-free fidelity for a finished Transcription folder (audio-MIDI agreement per part), which is the
  only usable score for a new song that has no reference score.

Run:

    UV_OFFLINE=1 uv run python -m drumscribe.transcribe.benchmark --out projects/benchmark
    UV_OFFLINE=1 uv run python -m drumscribe.transcribe.benchmark --outputs work/projects

Writes `results.json` and `report.md` under `--out`.
"""
from __future__ import annotations

import argparse
import json
import math
import tempfile
import time
from pathlib import Path

import numpy as np

from ..core.tempo import TempoMap
from ..parts.drums import quantize as drum_quantize
from ..parts.drums.events import FINE, GM_NOTE, Hit, Transcription
from . import chords as chords_mod
from . import notation, pitch, preview
from .tempo import TempoResult


# ---------------------------------------------------------------- metrics


def _match_detail(truth: list[tuple[float, float, int]], det: list[tuple[float, float, int]], *,
                  onset_tol: float = 1e-3) -> dict:
    used: set[int] = set()
    pairs: list[tuple[tuple[float, float, int], int, float]] = []
    for t in sorted(truth):
        s, _d, p = t
        best, bd = None, 1e9
        for i, (ds, _dd, dp) in enumerate(det):
            if i in used or dp != p:
                continue
            dist = abs(ds - s)
            if dist <= onset_tol and dist < bd:
                best, bd = i, dist
        if best is not None:
            used.add(best)
            pairs.append((t, best, bd))
    tp = len(pairs)
    prec = tp / max(1, len(det))
    rec = tp / max(1, len(truth))
    dur_ok = sum(1 for t, i, _ in pairs if abs(det[i][1] - t[1]) <= max(onset_tol, 1e-3))
    dur_ok_loose = sum(1 for t, i, _ in pairs if abs(det[i][1] - t[1]) <= 0.25 + 1e-9)
    dur_mae = float(np.mean([abs(det[i][1] - t[1]) for t, i, _ in pairs])) if pairs else None
    return {
        "truth": len(truth), "det": len(det), "tp": tp,
        "precision": round(prec, 3), "recall": round(rec, 3),
        "f1": round(2 * prec * rec / max(1e-9, prec + rec), 3),
        "onset_mae_beat": round(float(np.mean([d for _, _, d in pairs])), 4) if pairs else None,
        "duration_exact_fraction": round(dur_ok / tp, 3) if tp else None,
        "duration_within_quarter_fraction": round(dur_ok_loose / tp, 3) if tp else None,
        "duration_mae_beat": round(dur_mae, 4) if dur_mae is not None else None,
    }


def _tempo(bpm: float, n_beats: int, duration: float | None = None) -> TempoResult:
    beat = 60.0 / bpm
    beats = [i * beat for i in range(n_beats + 1)]
    tm = TempoMap(beats=beats, phase=0, beats_per_bar=4, mode="constant", reason="synthetic")
    return TempoResult(beats=beats, downbeats=beats[::4], tempo=tm, bars=tm.bar_list(), hits=[],
                       duration=float(duration if duration is not None else beats[-1]))


def _render(notes: list[notation.MidiNote], bpm: float, seconds: float, *,
            program: int | None, channel: int = 0, name: str = "part") -> tuple[Path | None, Path]:
    """Write a MIDI with our own writer and render it through FluidSynth (preview.render)."""
    tmp = Path(tempfile.mkdtemp(prefix="transcribe_bench_"))
    midi = tmp / f"{name}.mid"
    notation.write_midi(notes, midi, [(0, bpm)], name=name, program=program, channel=channel)
    wav = tmp / f"{name}.wav"
    preview.render(midi, wav, seconds)
    return (wav if wav.exists() else None), tmp


# ---------------------------------------------------------------- quantizer checks


def bench_quant_pitched() -> dict:
    """Adaptive pitched grid on exact and jittered note lists (no audio models involved)."""
    bpm = 160.0
    cases = {
        "straight_16ths": ([i * 0.25 for i in range(16)], 4, 0.25),
        "triplets": ([i / 3 for i in range(12)], 4, 1 / 3),
        "sextuplets": ([i / 6 for i in range(12)], 2, 1 / 6),
        "dotted_8th_16th": ([b + f for b in range(4) for f in (0.0, 0.75)], 4, None),
        "shuffle_2_1": ([b + f for b in range(4) for f in (0.0, 2 / 3)], 4, None),
    }
    rng = np.random.default_rng(7)
    out = {}
    for jitter_ms in (0.0, 12.0):
        for name, (starts, nbeats, dur) in cases.items():
            tempo = _tempo(bpm, nbeats + 1, (nbeats + 1) * 60 / bpm)
            raw_notes = []
            truth = []
            for k, sb in enumerate(starts):
                if dur:
                    d = dur
                elif name == "dotted_8th_16th":
                    d = 0.25 if abs((sb * 4) % 4 - 3) < 1e-6 else 0.75
                else:  # shuffle: 2/3 then 1/3
                    d = 2 / 3 if (sb - math.floor(sb + 1e-9)) < 0.5 else 1 / 3
                t = sb * 60 / bpm + (rng.normal(0, jitter_ms / 1000.0))
                t = max(0.0, t)
                raw_notes.append(pitch.PitchNote(start=float(t), end=float(t + d * 60 / bpm),
                                                 pitch=40 + k % 5, velocity=90, confidence=0.9))
                truth.append((round(sb, 6), round(d, 6), 40 + k % 5))
            q = pitch.quantize(raw_notes, tempo, monophonic=True, legato=True, rest_min_beats=0.5)
            det = [(round(n.start_beat, 6), round(n.duration_beats, 6), n.pitch) for n in q]
            subdivs = pitch.assign_beat_subdivs(raw_notes, tempo)
            out[f"{name}@jitter{jitter_ms:g}ms"] = {
                **_match_detail(truth, det, onset_tol=1e-3),
                "subdivs": subdivs[:nbeats],
            }
    return out


def bench_quant_drums() -> dict:
    """Drum Viterbi subdivision quantisation on synthetic hit patterns with simultaneous pieces."""
    bpm = 160.0
    beat = 60.0 / bpm
    cases: dict[str, list[tuple[float, str]]] = {
        # beat index explicitly encoded by frac list per beat
        "straight_8th": [(b + f, k) for b in range(4) for f, k in
                         [(0.0, "kick"), (0.0, "hh_closed"), (0.5, "snare"), (0.5, "hh_closed")]],
        "straight_16th": [(b + k / 4, "hh_closed") for b in range(4) for k in range(4)]
                         + [(b, "kick") for b in range(4)] + [(b + 0.5, "snare") for b in range(4)],
        "triplet_fill": [(0.0, "kick"), (1.0, "snare"), (2.0, "kick")] +
                        [(3 + k / 3, ["tom_high", "tom_mid", "tom_low"][k]) for k in range(3)] +
                        [(b, "ride") for b in range(4)],
        "sextuplet_hat": [(b + k / 6, "hh_closed") for b in range(4) for k in range(6)] +
                         [(b, "kick") for b in range(4)] + [(b + 0.5, "snare") for b in range(4)],
        "shuffle_2_1": [(b, "kick") for b in range(4)] + [(b + 2 / 3, "hh_closed") for b in range(4)] +
                        [(b + 0.5, "snare") for b in range(4)],
        "dotted_8th_16th": [(b, "kick") for b in range(4)] +
                           [(b + f, "hh_closed") for b in range(4) for f in (0.0, 0.75)],
    }
    rng = np.random.default_rng(11)
    out = {}
    for jitter_ms in (0.0, 8.0):
        for name, pat in cases.items():
            nbeats = 4
            hits = []
            truth = []
            for sb, key in pat:
                t = sb * beat + (rng.normal(0, jitter_ms / 1000.0) if jitter_ms else 0.0)
                t = max(0.0, t)
                hits.append(Hit(time=float(t), inst=FINE.get(key, key), velocity=100, confidence=0.9, fine=key))
                truth.append((round(sb, 6), key))
            tempo = _tempo(bpm, nbeats + 1, (nbeats + 1) * beat)
            tr = Transcription(audio="", hits=hits, beats=tempo.beats, downbeats=tempo.downbeats)
            bars = drum_quantize.quantize(tr, beats_per_bar=4, phase=0)
            got: list[tuple[float, str]] = []
            beat_pos = 0
            for bar in bars:
                for b in bar.beats:
                    for slot, cell in b.slots.items():
                        frac = slot / max(1, b.subdiv)
                        for key in cell:
                            got.append((round(beat_pos + frac, 6), key))
                    beat_pos += 1
            truth_set = sorted(truth)
            got_set = sorted(got)
            # exact slot match: same beat fraction and same key
            used = set()
            tp = 0
            for sb, key in truth_set:
                for i, (gs, gk) in enumerate(got_set):
                    if i in used or gk != key:
                        continue
                    if abs(gs - sb) <= 1e-3:
                        used.add(i)
                        tp += 1
                        break
            # coarse match (ignore fine class differences)
            used_c = set()
            tpc = 0
            for sb, key in truth_set:
                ck = FINE.get(key, key)
                ck = {"hh_closed": "hihat", "hh_open": "hihat", "ride": "cymbal", "crash": "cymbal",
                      "tom_high": "tom", "tom_mid": "tom", "tom_low": "tom"}.get(ck, ck)
                for i, (gs, gk) in enumerate(got_set):
                    if i in used_c:
                        continue
                    gc = FINE.get(gk, gk)
                    gc = {"hh_closed": "hihat", "hh_open": "hihat", "ride": "cymbal", "crash": "cymbal",
                          "tom_high": "tom", "tom_mid": "tom", "tom_low": "tom"}.get(gc, gc)
                    if gc == ck and abs(gs - sb) <= 1e-3:
                        used_c.add(i)
                        tpc += 1
                        break
            p_ex = tp / max(1, len(got_set))
            r_ex = tp / max(1, len(truth_set))
            out[f"{name}@jitter{jitter_ms:g}ms"] = {
                "truth_hits": len(truth_set), "out_hits": len(got_set),
                "slot_hit_f1": round(2 * p_ex * r_ex / max(1e-9, p_ex + r_ex), 3),
                "slot_hit_recall": round(r_ex, 3),
                "slot_coarse_recall": round(tpc / max(1, len(truth_set)), 3),
                "subdivs": [b.subdiv for bar in bars for b in bar.beats][:nbeats],
            }
    return out


# ---------------------------------------------------------------- synthetic audio


def _bass_truth() -> tuple[list[tuple[float, float, int]], float]:
    """Bass line at 120 BPM: repeated E1 quarters, octave 8ths, triplets, dotted, syncopation, rests."""
    notes: list[tuple[float, float, int]] = []
    for b in range(8):  # bars 1-2: repeated E1 quarter pulse
        notes.append((float(b), 1.0, 28))
    pat = [33, 33, 40, 33, 45, 33, 40, 33, 33, 33, 40, 33, 43, 40, 38, 36]
    for k, p in enumerate(pat):  # bars 3-4: 8th-note octave/jump line
        notes.append((10.0 + k * 0.5, 0.5, p))
    tri = [28, 33, 35, 40]
    for k in range(12):  # bar 6: triplets
        notes.append((20.0 + k / 3, 1 / 3, tri[k // 3]))
    for b in range(4):  # bar 7: dotted 8th + 16th
        notes.append((24.0 + b, 0.75, 28 if b % 2 == 0 else 33))
        notes.append((24.0 + b + 0.75, 0.25, 31 if b % 2 == 0 else 35))
    pat2 = [(0, 0.5, 28), (0.5, 0.25, 28), (0.75, 0.25, 33), (1.0, 0.5, 35), (1.5, 0.5, 38),
            (2.0, 0.25, 40), (2.25, 0.25, 40), (2.5, 1.5, 33),
            (4.0, 0.5, 33), (4.5, 0.5, 33), (5.0, 0.75, 36), (5.75, 0.25, 35), (6.0, 1.0, 33),
            (7.0, 1.0, 31)]
    for off, d, p in pat2:  # bars 8-9: syncopated 8th/16th mix
        notes.append((28.0 + off, d, p))
    notes += [(36.0, 1.5, 28), (38.0, 1.5, 33), (40.0, 2.0, 28)]  # bar 10: long tones with 1/2-beat rests
    notes.sort()
    return notes, 42.0


def bench_bass_synth(programs: tuple[int, ...] = (33,)) -> dict:
    """Full Transcription bass chain on FluidSynth GM bass renders with known ground truth."""
    bpm = 120.0
    truth_spec, _last = _bass_truth()
    truth = [(round(s, 6), round(d, 6), p) for s, d, p in truth_spec]
    seconds = (max(s + d for s, d, _ in truth) + 1.5) * 60 / bpm
    tempo = _tempo(bpm, int(math.ceil(seconds / (60 / bpm))) + 2, seconds)
    out = {}
    for program in programs:
        mn = [notation.MidiNote(s, d, p, 95) for s, d, p in truth_spec]
        wav, tmp = _render(mn, bpm, seconds, program=program, channel=0, name=f"bass_{program}")
        if wav is None:
            out[str(program)] = {"error": "FluidSynth render failed"}
            continue
        pr = pitch.transcribe(wav, fmin=25, fmax=400, confidence=0.7, hold_ms=80)
        raw_n = len(pr.notes)
        bp = pitch.basic_pitch_onsets(wav)
        bp_raw = len(bp) if bp else 0
        if bp:
            bp = pitch.filter_onset_candidates(bp, wav)
        if bp:
            pr.notes = pitch.split_at_candidates(pr.notes, bp, margin=0.06)
            splitter = "basic-pitch"
        else:
            pr.notes = pitch.split_at_onsets(pr.notes, wav, margin=0.08)
            splitter = "librosa"
        env = pitch.onset_envelope(wav, fmax=1000)
        pr.notes = pitch.refine_onsets(pr.notes, wav, envelope=env, fmax=1000)
        delta = pitch.calibrate_phase(pr.notes, tempo, subdiv=4)
        pr.notes = pitch.shift_notes(pr.notes, delta)
        q = pitch.quantize(pr.notes, tempo, monophonic=True, subdiv=4, legato=True, rest_min_beats=0.5)
        q, stats = pitch.fill_active_gaps(q, wav, tempo, onset_candidates=bp)
        det = [(round(n.start_beat, 6), round(n.duration_beats, 6), n.pitch) for n in q]
        out[str(program)] = {
            "raw_swift_notes": raw_n, "after_split": len(pr.notes),
            "splitter": splitter, "bp_onsets": len(bp) if bp else 0, "bp_onsets_raw": bp_raw,
            "phase_ms": round(delta * 1000, 1), "coverage_fill": stats,
            **_match_detail(truth, det, onset_tol=1 / 12),
            "grid_exact": _match_detail(truth, det, onset_tol=1e-3),
            "det_notes": len(det),
        }
    return out


def _drum_pattern() -> list[tuple[float, str, int]]:
    """8-bar drum groove at 120 BPM: 8th hats, open hat, ride section, crash, triplet tom fill."""
    hits: list[tuple[float, str, int]] = []
    for bar in range(8):
        base = bar * 4.0
        if bar < 4:
            for k in range(8):
                hits.append((base + k * 0.5, "hh_open" if (bar % 2 == 1 and k == 7) else "hh_closed", 90))
        else:
            for k in range(6):
                hits.append((base + k * 0.5, "ride", 85))
        hits.append((base, "kick", 110))
        hits.append((base + 2.0, "kick", 110))
        if bar % 4 == 1:
            hits.append((base + 2.5, "kick", 95))
        if bar == 4:
            hits.append((base, "crash", 110))
        if bar == 7:
            for k, key in enumerate(("tom_high", "tom_mid", "tom_low")):
                hits.append((base + 3.0 + k / 3, key, 100))
        else:
            hits.append((base + 1.0, "snare", 105))
            hits.append((base + 3.0, "snare", 105))
    return hits


_COARSE = {"hh_closed": "hihat", "hh_open": "hihat", "hh_pedal": "hihat", "ride": "cymbal",
           "ride_bell": "cymbal", "crash": "cymbal", "crash2": "cymbal", "china": "cymbal",
           "splash": "cymbal", "tom_high": "tom", "tom_mid": "tom", "tom_low": "tom"}


def bench_drums_synth(quick: bool = False) -> dict:
    """ADTOF + drum quantisation on a rendered GM Standard Kit groove with known ground truth."""
    from ..parts.drums import transcribe as drum_tr

    bpm = 120.0
    beat = 60.0 / bpm
    pat = _drum_pattern()
    seconds = 34.0 * beat
    mn = [notation.MidiNote(s, 0.25, GM_NOTE[k], v, channel=9) for s, k, v in pat]
    wav, tmp = _render(mn, bpm, seconds, program=None, channel=9, name="drums")
    if wav is None:
        return {"error": "FluidSynth render failed"}
    truth_t = sorted((s * beat, _COARSE.get(k, k), k) for s, k, _ in pat)
    act = drum_tr.activations(wav)
    hits = drum_tr.pick_hits(act)
    det_t = [(h.time, h.inst) for h in hits]
    # raw detection: per class onset P/R/F1 at +-50 ms
    per_class = {}
    for cls in ("kick", "snare", "tom", "hihat", "cymbal"):
        tr_ = [t for t, c, _ in truth_t if c == cls]
        de_ = [t for t, c in det_t if c == cls]
        used = set()
        tp = 0
        for t in tr_:
            for i, dt in enumerate(de_):
                if i in used:
                    continue
                if abs(dt - t) <= 0.05:
                    used.add(i)
                    tp += 1
                    break
        p = tp / max(1, len(de_))
        r = tp / max(1, len(tr_))
        per_class[cls] = {"truth": len(tr_), "det": len(de_), "recall": round(r, 3),
                          "precision": round(p, 3),
                          "f1": round(2 * p * r / max(1e-9, p + r), 3)}
    # simultaneous hits: truth times with >1 instrument
    by_t: dict[float, set[str]] = {}
    for t, c, _ in truth_t:
        by_t.setdefault(round(t, 4), set()).add(c)
    simul = [t for t, cs in by_t.items() if len(cs) > 1]
    simul_hit = sum(1 for t in simul
                    if all(any(abs(dt - t) <= 0.05 and c == cls for dt, c in det_t) for cls in by_t[t]))
    # after quantisation: compare slot-level coarse events against quantised ground-truth slots
    beats = [i * beat for i in range(int(seconds / beat) + 2)]
    tempo = _tempo(bpm, len(beats) - 1, len(beats) * beat)
    qtr = Transcription(audio=str(wav), hits=hits, beats=tempo.beats, downbeats=tempo.downbeats)
    bars = drum_quantize.quantize(qtr, beats_per_bar=4, phase=0)

    def _bar_events(bs, coarse_only: bool = True) -> list[tuple[float, str]]:
        out = []
        pos = 0.0
        for bar in bs:
            for b in bar.beats:
                for slot, cell in b.slots.items():
                    for key in cell:
                        k = _COARSE.get(key, key) if coarse_only else key
                        out.append((round(pos + slot / max(1, b.subdiv), 4), k))
                pos += 1.0
        return sorted(out)

    qdet = _bar_events(bars)
    # ground-truth slots: quantise truth pattern fractions on the same adaptive idea: find exact slot
    # by snapping each truth frac to nearest 1/24 beat (truth is on 8th/16th/triplet grid)
    qtruth = sorted((round(s * 24) / 24, _COARSE.get(k, k)) for s, k, _ in pat)
    # coarse onset P/R/F1 at +-1/12 beat
    used = set()
    tp = 0
    for s, k in qtruth:
        for i, (ds, dk) in enumerate(qdet):
            if i in used or dk != k:
                continue
            if abs(ds - s) <= 1 / 12 + 1e-6:
                used.add(i)
                tp += 1
                break
    p = tp / max(1, len(qdet))
    r = tp / max(1, len(qtruth))
    return {
        "truth_hits": len(pat), "adtof_hits": len(hits),
        "raw_per_class": per_class,
        "raw_macro_f1": round(float(np.mean([v["f1"] for v in per_class.values()])), 3),
        "simultaneous_truth": len(simul),
        "simultaneous_all_classes_recalled": simul_hit,
        "quant_coarse_f1": round(2 * p * r / max(1e-9, p + r), 3),
        "quant_coarse_precision": round(p, 3), "quant_coarse_recall": round(r, 3),
        "quant_events": len(qdet),
    }


def _chord_progression() -> list[tuple[str, list[int]]]:
    return [("C", [60, 64, 67]), ("G", [55, 59, 62]), ("Am", [57, 60, 64]), ("F", [53, 57, 60]),
            ("C", [60, 64, 67]), ("Am", [57, 60, 64]), ("F", [53, 57, 60]), ("G", [55, 59, 62])]


def bench_chords_synth() -> dict:
    """Piano chord progression rendered with GM 0; label + boundary accuracy."""
    from . import btc as btc_mod

    bpm = 100.0
    prog = _chord_progression()
    beat = 60.0 / bpm
    notes = []
    truth_bars = []
    for i, (sym, ps) in enumerate(prog):
        for p in ps:
            notes.append(notation.MidiNote(4.0 * i, 3.9, p, 82))
        truth_bars.append((sym, 4.0 * i, 4.0 * (i + 1)))
    seconds = 4.0 * len(prog) * beat + 1.5
    wav, tmp = _render(notes, bpm, seconds, program=0, channel=0, name="chords")
    if wav is None:
        return {"error": "FluidSynth render failed"}
    tempo = _tempo(bpm, int(math.ceil(seconds / beat)) + 2, seconds)
    backend = "chroma"
    ch = None
    if btc_mod.available():
        raw = btc_mod.detect(wav, tempo, flat=False)
        if raw:
            ch = chords_mod.align_btc(raw, tempo, [wav], flat=False)
            backend = "btc+chroma"
    if ch is None:
        ch = chords_mod.snap(chords_mod.detect(wav, tempo, [], flat=False), tempo, grid=0.5)

    def at(beat_pos: float) -> chords_mod.Chord | None:
        for c in ch:
            if c.start_beat - 1e-6 <= beat_pos < c.end_beat - 1e-6:
                return c
        return ch[-1] if ch else None

    def parse(sym: str) -> tuple[int | None, str | None]:
        c = next((c for c in ch if c.symbol == sym), None)
        if c is not None and c.root is not None:
            return c.root, c.quality
        for i, (q, _iv, suf) in enumerate(chords_mod.QUALITIES):
            if sym.endswith(suf) and sym[:len(sym) - len(suf)] in chords_mod.ROOTS:
                return chords_mod.ROOTS.index(sym[:len(sym) - len(suf)]), q
        return None, None

    total = root_ok = label_ok = 0
    for sym, s0, s1 in truth_bars:
        tr_root, tr_q = parse(sym)
        for frac in (0.25, 0.5, 0.75):
            c = at(s0 + frac * (s1 - s0))
            total += 1
            if c is not None and c.root == tr_root:
                root_ok += 1
                if c.quality == tr_q:
                    label_ok += 1
    # boundary timing: nearest detected change to each truth bar line (excluding start)
    changes = sorted({round(c.start_beat, 4) for c in ch if c.start_beat > 1e-6})
    errs = []
    for _sym, s0, _s1 in truth_bars[1:]:
        if changes:
            errs.append(min(abs(b - s0) for b in changes))
    return {
        "backend": backend, "segments": len(ch),
        "label_samples": total,
        "root_accuracy": round(root_ok / max(1, total), 3),
        "full_chord_accuracy": round(label_ok / max(1, total), 3),
        "boundary_mae_beat": round(float(np.mean(errs)), 3) if errs else None,
        "boundary_within_half_beat": round(float(np.mean([e <= 0.5 for e in errs])), 3) if errs else None,
        "detected": [(c.symbol, round(c.start_beat, 2), round(c.end_beat, 2)) for c in ch[:12]],
    }


def _vocal_melody() -> list[tuple[float, float, int]]:
    """8-bar vocal-like melody at 120 BPM with 16ths, triplets, dotted values and a rest."""
    notes = [
        (0, 1.5, 60), (1.5, 0.5, 62), (2, 1, 64), (3, 1, 65),
        (4, 0.75, 67), (4.75, 0.25, 69), (5, 1.5, 67), (6.5, 0.5, 65), (7, 1, 64),
        (8, 1 / 3, 64), (8 + 1 / 3, 1 / 3, 67), (8 + 2 / 3, 1 / 3, 69),
        (9, 1 / 3, 72), (9 + 1 / 3, 1 / 3, 69), (9 + 2 / 3, 1 / 3, 67),
        (10, 1, 65), (11, 1, 64),
        (12, 2, 60), (14, 1, 62), (15, 1, 64),  # note: 13..14 rest inside a phrase
        (16, 1, 65), (17, 1, 67), (18, 2, 69),
        (20, 0.5, 72), (20.5, 0.5, 71), (21, 0.5, 69), (21.5, 0.5, 67),
        (22, 1, 65), (23, 1, 64),
        (24, 0.25, 64), (24.25, 0.25, 65), (24.5, 0.25, 67), (24.75, 0.25, 65),
        (25, 1, 64), (26, 2, 62),
        (28, 4, 60),
    ]
    return notes


def bench_vocal_synth() -> dict:
    """SwiftF0 fallback vocal chain (GAME is too slow for a repeatable fast benchmark)."""
    bpm = 120.0
    beat = 60.0 / bpm
    spec = _vocal_melody()
    seconds = (max(s + d for s, d, _ in spec) + 1.0) * beat
    mn = [notation.MidiNote(s, d, p, 90) for s, d, p in spec]
    wav, tmp = _render(mn, bpm, seconds, program=53, channel=0, name="vocal")
    if wav is None:
        return {"error": "FluidSynth render failed"}
    tempo = _tempo(bpm, int(math.ceil(seconds / beat)) + 2, seconds)
    pr = pitch.transcribe(wav, fmin=65, fmax=1200, confidence=0.3, hold_ms=80)
    # Latency calibration uses raw SwiftF0 starts; then audio-time onsets split re-articulations.
    phase = pitch.calibrate_phase(pr.notes, tempo, subdiv=4)
    pr.notes = pitch.shift_notes(pr.notes, phase)
    pr.notes = pitch.split_at_onsets(pr.notes, wav, margin=0.08)
    q = pitch.quantize(pr.notes, tempo, monophonic=True, subdiv=4, legato=False)
    det = [(round(n.start_beat, 6), round(n.duration_beats, 6), n.pitch) for n in q]
    truth = [(round(s, 6), round(d, 6), p) for s, d, p in spec]
    return {
        "raw_notes": len(pr.notes), "phase_ms": round(phase * 1000, 1),
        **_match_detail(truth, det, onset_tol=1 / 12),
        "grid_exact": _match_detail(truth, det, onset_tol=1e-3),
    }


# ---------------------------------------------------------------- real-song fidelity


def fidelity_folder(out_dir: Path) -> dict:
    """Reference-free audio/MIDI agreement for one finished Transcription output folder.

    For bass and vocal: fraction of quantized MIDI note onsets that coincide with a spectral-flux
    attack peak in the real stem (independent attack evidence, band-limited to the instrument).
    For chords: mean cosine similarity between each chord's pitch-class template and the full-mix
    chroma at its midpoint. Audit's active-audio coverage / phantom / early-end figures are included
    when audit.json is present.
    """
    import librosa

    res: dict = {"song": out_dir.name}
    audit_path = out_dir / "analysis" / "audit.json"
    if audit_path.exists():
        try:
            au = json.loads(audit_path.read_text(encoding="utf-8"))
            for part in ("bass", "vocal"):
                if isinstance(au.get(part), dict):
                    res.setdefault(part, {}).update({
                        k: au[part].get(k) for k in
                        ("notes", "grid_on_fraction", "active_audio_covered", "phantom_notes",
                         "possible_early_ends") if k in au[part]})
            if isinstance(au.get("chords"), dict):
                res.setdefault("chords", {}).update({
                    k: au["chords"].get(k) for k in ("segments", "on_beat_fraction") if k in au["chords"]})
        except Exception:
            pass

    beats = None
    try:
        tinfo = json.loads((out_dir / "analysis" / "tempo.json").read_text(encoding="utf-8"))
        beats = np.asarray(tinfo.get("beats", []), float)
    except Exception:
        tinfo = {}
    if beats is None or len(beats) < 2:
        return res

    def beat_sec(beat: float) -> float:
        idx = np.arange(len(beats), dtype=float)
        return float(np.interp(float(beat), idx, beats))

    def onset_support(wav: Path, starts_sec: list[float], *, f_lo: float, f_hi: float) -> dict | None:
        if not wav.exists() or not starts_sec:
            return None
        try:
            y, sr = librosa.load(str(wav), sr=22050, mono=True)
            # Band-limited log-flux is sensitive to real attacks; the pre/post averaged log-mel
            # spectral change is the stationarity gate: a stationary sine has identical averaged
            # spectra (change 0) at any frequency/amplitude, while a note attack changes content.
            S = np.abs(librosa.stft(y, n_fft=1024, hop_length=128))
            freqs = librosa.fft_frequencies(sr=sr, n_fft=1024)
            sel = (freqs >= f_lo) & (freqs <= f_hi)
            if sel.any():
                S = S[sel]
            flux = np.sum(np.maximum(0.0, np.diff(np.log1p(20.0 * S), axis=1)), axis=0)
            times = librosa.frames_to_time(np.arange(len(flux)) + 1, sr=sr, hop_length=128)
            L = np.log1p(20.0 * librosa.feature.melspectrogram(
                y=y, sr=sr, n_fft=1024, hop_length=128, n_mels=64, fmin=30, fmax=8000))
            mel_times = librosa.frames_to_time(np.arange(L.shape[1]), sr=sr, hop_length=128)
        except Exception:
            return None
        if len(flux) == 0 or L.shape[1] == 0:
            return None

        def measure(t: float) -> tuple[float, float, float] | None:
            i0 = int(np.searchsorted(times, t - 0.04))
            i1 = int(np.searchsorted(times, t + 0.04))
            j0 = int(np.searchsorted(times, t - 0.25))
            j1 = int(np.searchsorted(times, t + 0.25))
            if i1 <= i0 or i1 > len(flux):
                return None
            peak = float(flux[i0:i1].max())
            bg_parts = []
            if i0 > j0:
                bg_parts.append(flux[j0:i0])
            if j1 > i1:
                bg_parts.append(flux[i1:j1])
            if not bg_parts:
                return None
            bg = float(np.median(np.concatenate(bg_parts)))
            a = int(np.searchsorted(mel_times, t - 0.10))
            b = int(np.searchsorted(mel_times, t - 0.01))
            c = int(np.searchsorted(mel_times, t))
            d = int(np.searchsorted(mel_times, t + 0.10))
            if a >= b or c >= d:
                return None
            spectral_change = float(np.mean(np.abs(L[:, c:d].mean(axis=1) - L[:, a:b].mean(axis=1))))
            return peak / (bg + 1e-9), peak, spectral_change

        abs_floor = 0.05
        spec_floor = 0.01

        def supported(m: tuple[float, float, float]) -> bool:
            v, p, ch = m
            return v >= 2.0 and p >= abs_floor and ch >= spec_floor

        measured = [m for m in (measure(float(t)) for t in starts_sec) if m is not None]
        if not measured:
            return None
        ratios = [v for v, _, _ in measured]
        rng = np.random.default_rng(0)
        dur = float(times[-1]) if len(times) else 0.0
        base = [m for m in (measure(float(x)) for x in rng.uniform(0.0, dur, len(ratios))) if m is not None]
        base_frac = round(float(np.mean([supported(m) for m in base])), 3) if base else None
        hits = [supported(m) for m in measured]
        return {"onsets": len(measured),
                "attack_supported_fraction": round(float(np.mean(hits)), 3),
                "median_prominence": round(float(np.median(ratios)), 2),
                "random_times_supported_fraction": base_frac}

    # bass: quantized notes (raw beat coordinates) vs real bass stem
    try:
        bj = json.loads((out_dir / "analysis" / "bass.json").read_text(encoding="utf-8"))
        q = bj.get("quantized") or []
        starts = [beat_sec(float(n["start_beat"])) for n in q if "start_beat" in n]
        sup = onset_support(out_dir / "audio" / "bass.wav", starts, f_lo=30, f_hi=500)
        if sup:
            res.setdefault("bass", {})["stem_onset_support"] = sup
    except Exception:
        pass
    # vocal: GAME/SwiftF0 notes vs real vocal stem
    try:
        vj = json.loads((out_dir / "analysis" / "vocals.json").read_text(encoding="utf-8"))
        vn = vj.get("notes") or []
        starts = [beat_sec(float(n["start_beat"])) for n in vn if "start_beat" in n]
        voc_wav = out_dir / "audio" / "lead_vocal.wav"
        if not voc_wav.exists():
            voc_wav = out_dir / "audio" / "vocals.wav"
        sup = onset_support(voc_wav, starts, f_lo=80, f_hi=1200)
        if sup:
            res.setdefault("vocal", {})["stem_onset_support"] = sup
    except Exception:
        pass
    # chords: chord-tone template vs full-mix chroma at each segment midpoint
    try:
        ch = json.loads((out_dir / "analysis" / "chords.json").read_text(encoding="utf-8"))
        y, sr = librosa.load(str(out_dir / "audio" / "mix.wav"), sr=22050, mono=True)
        chroma = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=512)
        ctimes = librosa.times_like(chroma, sr=sr, hop_length=512)
        from .chords import QUALITIES
        sims = []
        for c in ch:
            if c.get("root") is None or c.get("quality") is None or c.get("end_beat", 0) <= c.get("start_beat", 0):
                continue
            mid_beats = 0.5 * (float(c["start_beat"]) + float(c["end_beat"]))
            t = beat_sec(mid_beats)
            i = int(np.searchsorted(ctimes, t))
            if i >= chroma.shape[1]:
                continue
            iv = next((iv for q, iv, _ in QUALITIES if q == c["quality"]), [0, 4, 7])
            tmpl = np.zeros(12, np.float32)
            for k in iv:
                tmpl[(int(c["root"]) + k) % 12] = 1.0
            col = chroma[:, i].astype(np.float32)
            n1, n2 = float(np.linalg.norm(tmpl)), float(np.linalg.norm(col))
            if n1 > 0 and n2 > 0:
                sims.append(float(np.dot(tmpl, col) / (n1 * n2)))
        if sims:
            res.setdefault("chords", {})["mix_chroma_cosine"] = round(float(np.mean(sims)), 3)
    except Exception:
        pass
    return res


# ---------------------------------------------------------------- report


def run(do_audio: bool = True, quick: bool = False) -> dict:
    res: dict = {"timestamp": time.strftime("%Y-%m-%d %H:%M:%S")}
    res["quant_pitched"] = bench_quant_pitched()
    res["quant_drums"] = bench_quant_drums()
    if do_audio:
        res["bass_synth"] = bench_bass_synth()
        res["drums_synth"] = bench_drums_synth(quick=quick)
        res["chords_synth"] = bench_chords_synth()
        res["vocal_synth"] = bench_vocal_synth()
    return res


def report_md(res: dict) -> str:
    lines = ["# Transcription synthetic accuracy benchmark", "", f"- run: {res.get('timestamp', '')}", ""]
    lines += ["## Pitched adaptive quantizer", "",
              "| case | P | R | F1 | dur exact | dur ≤1/4 | subdivs |", "|---|---:|---:|---:|---:|---:|---|"]
    for k, v in res.get("quant_pitched", {}).items():
        lines.append(f"| {k} | {v['precision']} | {v['recall']} | {v['f1']} | "
                     f"{v.get('duration_exact_fraction')} | {v.get('duration_within_quarter_fraction')} | "
                     f"{v.get('subdivs')} |")
    lines += ["", "## Drum quantizer", "",
              "| case | truth | out | slot F1 | slot recall | coarse recall | subdivs |",
              "|---|---:|---:|---:|---:|---:|---|"]
    for k, v in res.get("quant_drums", {}).items():
        lines.append(f"| {k} | {v['truth_hits']} | {v['out_hits']} | {v['slot_hit_f1']} | "
                     f"{v['slot_hit_recall']} | {v['slot_coarse_recall']} | {v['subdivs']} |")
    if "bass_synth" in res:
        lines += ["", "## Bass on rendered GM audio (ground truth = 10-bar line)", "",
                  "| GM program | notes | P | R | F1 (±1/12 beat) | grid exact F1 | dur exact | dur ≤1/4 | phase ms | fill |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
        for k, v in res["bass_synth"].items():
            if "error" in v:
                lines.append(f"| {k} | {v['error']} |")
                continue
            lines.append(f"| {k} | {v['det_notes']} | {v['precision']} | {v['recall']} | {v['f1']} | "
                         f"{v['grid_exact']['f1']} | {v['duration_exact_fraction']} | "
                         f"{v['duration_within_quarter_fraction']} | {v['phase_ms']} | "
                         f"+{v['coverage_fill']['filled_notes']} notes / {v['coverage_fill']['extended_notes']} ext |")
        lines += ["", "## Drums on rendered GM kit audio", ""]
        d = res.get("drums_synth", {})
        if "error" in d:
            lines.append(d["error"])
        else:
            lines.append(f"- truth hits: {d['truth_hits']} | ADTOF hits: {d['adtof_hits']} | "
                         f"raw macro F1: {d['raw_macro_f1']}")
            lines.append(f"- simultaneous truth hits: {d['simultaneous_truth']}, all classes recalled: "
                         f"{d['simultaneous_all_classes_recalled']}")
            lines.append(f"- after quantisation: coarse F1 {d['quant_coarse_f1']} "
                         f"(P {d['quant_coarse_precision']} / R {d['quant_coarse_recall']}), events {d['quant_events']}")
            lines += ["", "| class | truth | det | recall | precision | F1 |", "|---|---:|---:|---:|---:|---:|"]
            for cls, v in d["raw_per_class"].items():
                lines.append(f"| {cls} | {v['truth']} | {v['det']} | {v['recall']} | {v['precision']} | {v['f1']} |")
        lines += ["", "## Chords on rendered piano progression", ""]
        c = res.get("chords_synth", {})
        if "error" in c:
            lines.append(c["error"])
        else:
            lines.append(f"- backend: {c['backend']}, segments {c['segments']}")
            lines.append(f"- root accuracy {c['root_accuracy']} | full chord accuracy {c['full_chord_accuracy']} "
                         f"| boundary MAE {c['boundary_mae_beat']} beat | within 1/2 beat {c['boundary_within_half_beat']}")
            lines.append(f"- detected: {c['detected']}")
        lines += ["", "## Vocal (SwiftF0 fallback) on rendered Voice Oohs melody", ""]
        v = res.get("vocal_synth", {})
        if "error" in v:
            lines.append(v["error"])
        else:
            lines.append(f"- raw notes {v['raw_notes']} | phase {v['phase_ms']} ms")
            lines.append(f"- P {v['precision']} / R {v['recall']} / F1 {v['f1']} (±1/12 beat) | "
                         f"grid exact F1 {v['grid_exact']['f1']} | dur exact {v['duration_exact_fraction']}")
    if "fidelity" in res:
        lines += ["", "## Real-song fidelity (reference-free)", ""]
        for song, f in res["fidelity"].items():
            lines.append(f"### {song}")
            for part in ("bass", "vocal", "chords"):
                if part in f:
                    lines.append(f"- {part}: `{f[part]}`")
            lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m drumscribe.transcribe.benchmark")
    ap.add_argument("--out", type=Path, default=Path("projects/benchmark"))
    ap.add_argument("--no-audio", action="store_true", help="quantizer-only fast run")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--outputs", type=Path, nargs="*", default=None,
                    help="also score finished Transcription output folders (reference-free fidelity)")
    args = ap.parse_args(argv)
    res = run(do_audio=not args.no_audio, quick=args.quick)
    if args.outputs:
        folders = []
        for p in args.outputs:
            if p.is_dir() and (p / "analysis").is_dir():
                folders.append(p)
            elif p.is_dir():
                folders += [d for d in sorted(p.iterdir()) if (d / "analysis").is_dir()]
        res["fidelity"] = {d.name: fidelity_folder(d) for d in folders}
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    md = report_md(res)
    (out / "report.md").write_text(md, encoding="utf-8")
    print(md)
    print(f"\nwrote {out / 'results.json'} and {out / 'report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
