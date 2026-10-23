"""Benchmark analysis: compare a Transcription with a hand-made reference MIDI.

Beyond per-class onset F1 this looks at score-level quality: is the beat grid / bar phase
right, how fragmented is the rhythm compared to the reference, which bars are worst, and
what the reference actually has where we are wrong.
"""

import collections
import dataclasses
from dataclasses import dataclass, field
from pathlib import Path

import mir_eval
import numpy as np
import pretty_midi

from .evaluate import GM_TO_CLASS, best_offset
from .labels import reference_midi, reference_notes
from ..parts.drums.events import INSTRUMENTS, Transcription, coarse_of
from ..parts.drums.quantize import quantize

FINE = {
    35: "kick", 36: "kick", 37: "sidestick", 38: "snare", 40: "snare",
    42: "hh-closed", 44: "hh-pedal", 46: "hh-open",
    41: "tom-floor", 43: "tom-floor", 45: "tom-low", 47: "tom-mid", 48: "tom-high", 50: "tom-high",
    49: "crash", 57: "crash", 52: "china", 55: "splash", 51: "ride", 59: "ride", 53: "ride-bell",
}
WINDOW = 0.05


@dataclass
class Reference:
    notes: list[tuple[float, int]]  # (time, GM pitch), already shifted onto the audio timeline
    beats: np.ndarray
    downbeats: np.ndarray
    offset: float
    masks: list[tuple[float, float]] = field(default_factory=list)  # excluded time ranges (audio timeline)

    def masked(self, t: float) -> bool:
        return any(a <= t < b for a, b in self.masks)

    def masked_bars(self) -> set[int]:
        return {self.bar_of(d) for d in self.downbeats if self.masked(d + 1e-3)}

    def times(self, inst: str) -> np.ndarray:
        return np.array(sorted(t for t, p in self.notes if GM_TO_CLASS.get(p) == inst))

    def bar_of(self, t: float) -> int:
        """1-based bar number in the reference score."""
        return int(np.searchsorted(self.downbeats, t + 1e-3, side="right"))


def load_reference(midi: Path, tr: Transcription, mask: list[dict] | None = None) -> Reference:
    """`midi` may also be a MuseScore score (.mscz/.mscx); see labels.py.

    `mask` (from benchmark/songs.json) lists reference bar ranges to exclude, e.g. [{"bars": [5, 10]}].
    Alignment uses every note; masked notes are dropped afterwards."""
    pm = pretty_midi.PrettyMIDI(str(reference_midi(midi)))
    notes = reference_notes(midi)
    est = np.array([h.time for h in tr.hits])
    off = best_offset(np.array([t for t, _ in notes]), est)
    end = max(t for t, _ in notes) + 4
    beats, downbeats = pm.get_beats(), pm.get_downbeats()
    # Extend the reference grid past its last tempo event to cover the whole piece.
    period = beats[-1] - beats[-2]
    beats = np.concatenate([beats, np.arange(beats[-1] + period, end, period)])
    bar = downbeats[-1] - downbeats[-2] if len(downbeats) > 1 else 4 * period
    downbeats = np.concatenate([downbeats, np.arange(downbeats[-1] + bar, end, bar)])
    downbeats = downbeats + off
    ranges = []
    for m in mask or []:
        a, b = m["bars"]
        ranges.append((float(downbeats[a - 1]), float(downbeats[b]) if b < len(downbeats) else np.inf))
    ref = Reference([(t + off, p) for t, p in notes], beats + off, downbeats, off, ranges)
    ref.notes = [(t, p) for t, p in ref.notes if not ref.masked(t)]
    return ref


def unmasked(tr: Transcription, ref: Reference) -> Transcription:
    """The transcription without hits inside the reference's masked ranges."""
    return dataclasses.replace(tr, hits=[h for h in tr.hits if not ref.masked(h.time)])


@dataclass
class Report:
    name: str
    lines: list[str] = field(default_factory=list)
    scores: dict[str, dict[str, float]] = field(default_factory=dict)

    def add(self, s: str = "") -> None:
        self.lines.append(s)

    def text(self) -> str:
        return "\n".join(self.lines)


def _quantized(tr: Transcription):
    """Quantized notes as (time, inst, position-in-beat as fraction)."""
    out = []
    for bar in quantize(tr):
        for b in bar.beats:
            for s, cell in b.slots.items():
                for key in cell:
                    out.append((b.start + s / b.subdiv * (b.end - b.start), coarse_of(key), s / b.subdiv))
    return out


def _position_class(frac: float) -> str:
    """Name the metric position of a fraction-of-beat."""
    for name, grid in (("beat", 1), ("8th", 2), ("16th", 4), ("triplet", 3), ("32nd", 8), ("sextuplet", 6)):
        if abs(frac * grid - round(frac * grid)) < 0.08 * grid / 4:
            return name
    return "other"


def _ref_positions(ref: Reference) -> list[tuple[str, str]]:
    out = []
    for t, p in ref.notes:
        i = int(np.clip(np.searchsorted(ref.beats, t + 0.02) - 1, 0, len(ref.beats) - 2))
        frac = (t - ref.beats[i]) / (ref.beats[i + 1] - ref.beats[i])
        out.append((GM_TO_CLASS.get(p, "?"), _position_class(frac % 1)))
    return out


def analyze(tr: Transcription, midi: Path, name: str = "", mask: list[dict] | None = None) -> Report:
    ref = load_reference(midi, tr, mask)
    tr = unmasked(tr, ref)
    rep = Report(name)
    est = {i: np.array([h.time for h in tr.hits if h.inst == i]) for i in INSTRUMENTS}
    q = _quantized(tr)
    qest = {i: np.array(sorted(t for t, inst, _ in q if inst == i)) for i in INSTRUMENTS}
    conf = {(h.inst, round(h.time, 3)): h.confidence for h in tr.hits}

    # ---- beat grid
    ref_period = float(np.median(np.diff(ref.beats)))
    bars = quantize(tr)
    grid = np.array([b.start for bar in bars for b in bar.beats])
    est_period = float(np.median(np.diff(grid)))
    in_song = ref.beats[(ref.beats > grid[0]) & (ref.beats < grid[-1])]
    beat_err = np.array([np.min(np.abs(grid - b)) for b in in_song]) * 1000
    bar_starts = np.array([bar.beats[0].start for bar in bars if len(bar.beats) == 4])
    # Reference beats count from bar 1 beat 1, so a correct bar start sits on a beat index ≡ 0 (mod 4).
    phase = collections.Counter(int(np.argmin(np.abs(ref.beats - t))) % 4 for t in bar_starts)
    rep.add(f"### {name}")
    rep.add(f"- tempo: est {60 / est_period:.1f} BPM vs ref {60 / ref_period:.1f} BPM; reference shifted {ref.offset:+.3f}s")
    rep.add(f"- beat grid error vs ref beats: median {np.median(beat_err):.1f} ms, p95 {np.percentile(beat_err, 95):.1f} ms")
    rep.add(f"- bar phase (est bar start offset from ref bar line, in beats): {dict(sorted(phase.items()))}")

    # ---- per-class F1
    rep.add("")
    rep.add("| inst | ref | est | P | R | F1 | F1 quantized (±30ms) |")
    rep.add("|---|---|---|---|---|---|---|")
    for i in INSTRUMENTS:
        r = ref.times(i)
        f, p, rc = mir_eval.onset.f_measure(r, est[i], window=WINDOW)
        fq = mir_eval.onset.f_measure(r, qest[i], window=0.03)[0]
        rep.scores[i] = {"P": p, "R": rc, "F1": f, "F1q": fq, "n_ref": len(r), "n_est": len(est[i])}
        rep.add(f"| {i} | {len(r)} | {len(est[i])} | {p:.2f} | {rc:.2f} | {f:.2f} | {fq:.2f} |")

    # ---- confusion: what we detect at each fine-grained reference note
    all_est = sorted((h.time, h.inst) for h in tr.hits)
    et = np.array([t for t, _ in all_est])
    confusion: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for t, p in ref.notes:
        idx = np.where(np.abs(et - t) < WINDOW)[0]
        got = ",".join(sorted({all_est[k][1] for k in idx})) or "MISS"
        confusion[FINE.get(p, str(p))][got] += 1
    rep.add("")
    rep.add("Detected classes at each reference note (fine-grained):")
    rep.add("")
    for k, c in sorted(confusion.items(), key=lambda x: -sum(x[1].values())):
        n = sum(c.values())
        rep.add(f"- **{k}** (n={n}): " + ", ".join(f"{a} {b / n:.0%}" for a, b in c.most_common(4)))

    # ---- false positives: what the reference has there; is a kick coinciding; confidence
    rt = np.array([t for t, _ in ref.notes])
    rep.add("")
    rep.add("False positives (what the reference has within ±50 ms):")
    rep.add("")
    kicks = est["kick"]
    for inst in INSTRUMENTS:
        fps: collections.Counter = collections.Counter()
        fp_conf, tp_conf, with_kick = [], [], 0
        r = ref.times(inst)
        for t in est[inst]:
            c = conf.get((inst, round(float(t), 3)), np.nan)
            if len(r) and np.min(np.abs(r - t)) < WINDOW:
                tp_conf.append(c)
                continue
            fp_conf.append(c)
            idx = np.where(np.abs(rt - t) < WINDOW)[0]
            fps[",".join(sorted({FINE.get(ref.notes[k][1], "?") for k in idx})) or "nothing"] += 1
            if inst != "kick" and len(kicks) and np.min(np.abs(kicks - t)) < 0.03:
                with_kick += 1
        n = sum(fps.values())
        if not n:
            continue
        extra = f"; {with_kick} coincide with a detected kick" if inst != "kick" else ""
        rep.add(
            f"- **{inst}** FP={n} (conf median {np.nanmedian(fp_conf):.2f} vs TP {np.nanmedian(tp_conf):.2f}{extra}): "
            + ", ".join(f"{a} {b}" for a, b in fps.most_common(4))
        )

    # ---- rhythmic vocabulary: position-in-beat distribution, ref vs quantized estimate
    rep.add("")
    rep.add("Metric position of notes (share of all notes), ref vs quantized estimate:")
    rep.add("")
    cats = ["beat", "8th", "16th", "triplet", "32nd", "sextuplet", "other"]
    rp = collections.Counter(pos for _, pos in _ref_positions(ref))
    ep = collections.Counter(_position_class(f) for _, _, f in q)
    rep.add("| | " + " | ".join(cats) + " |")
    rep.add("|---|" + "---|" * len(cats))
    for label, c in (("ref", rp), ("est", ep)):
        n = sum(c.values())
        rep.add(f"| {label} | " + " | ".join(f"{c[k] / n:.1%}" for k in cats) + " |")

    # ---- worst bars (reference numbering)
    errs: collections.Counter = collections.Counter()
    detail: dict[int, collections.Counter] = collections.defaultdict(collections.Counter)
    for inst in INSTRUMENTS:
        r = ref.times(inst)
        matched = mir_eval.util.match_events(r, qest[inst], 0.03)
        mr, me = {a for a, _ in matched}, {b for _, b in matched}
        for k, t in enumerate(r):
            if k not in mr:
                errs[ref.bar_of(t)] += 1
                detail[ref.bar_of(t)][f"-{inst}"] += 1
        for k, t in enumerate(qest[inst]):
            if k not in me:
                errs[ref.bar_of(t)] += 1
                detail[ref.bar_of(t)][f"+{inst}"] += 1
    masked_bars = ref.masked_bars()
    n_bars = len(ref.downbeats) - len(masked_bars)
    rep.add("")
    clean = sum(1 for b in range(1, len(ref.downbeats) + 1) if errs[b] == 0 and b not in masked_bars)
    rep.add(f"Bars with zero errors (quantized, ±30 ms): {clean}/{n_bars}. Worst bars (ref numbering; -missed +extra):")
    rep.add("")
    for b, n in errs.most_common(8):
        rep.add(f"- bar {b}: {n} — " + ", ".join(f"{k}×{v}" for k, v in detail[b].most_common(4)))
    rep.scores["_bars"] = {"clean": clean, "total": n_bars}
    return rep
