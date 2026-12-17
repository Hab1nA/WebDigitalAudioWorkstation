"""Active transcription critic for Transcription: audio-evidence counterfactuals, multi-model disagreement
and local search.

The detectors produce a first transcription; this module compares it with the stem audio itself and
searches local alternatives bar by bar.  For bass / vocal (monophonic), every suspicious note/beat gets
candidate edits (delete, move start, change pitch, change duration, split, merge).  The candidates are
scored with one explicit objective:

    objective = audio fit (harmonic pitch salience / rest / onset envelope)
              + rhythm/onset prior (weak starts and unexplained strong attacks)
              + change penalty * number of edits

A modification is accepted only when it lowers the objective.  The same idea is used for chords
(chroma template residual on harmonic stems, weak/ambiguous segments) and drums (band onset-flux
evidence per kit piece, unplayable combinations, and bar-pattern consistency for repeated bars where
the audio is ambiguous).  For drums, a candidate must also beat the pattern-consistency prior and an
edit penalty.

Places where models disagree (SwiftF0 vs Basic Pitch, GAME vs SwiftF0, BTC vs chroma, ADTOF vs stem
onset envelope) or where the audio evidence is ambiguous are collected into a human review queue
(``analysis/review_queue.json`` / ``.md``) with bar/beat/time, current value, alternatives, reason and
evidence.  Accepted edits are written to ``analysis/active_adjustments.json``.

This is a consistency / plausibility layer, not ground truth: it can fix notes the audio clearly
contradicts and flag the rest, but it cannot invent a composer's intent when the audio is ambiguous.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import librosa
import numpy as np

from . import chords as chords_mod
from . import pitch as pitch_mod

CELLS_PER_BEAT = 24
SAMPLE_RATE = 22050
HOP = 256
N_FFT = 4096

# Operation switches (also useful for ablations / unit tests).
ALLOW_SPLIT = True
ALLOW_MERGE = False  # reference evaluation: auto-merge loses real repeated notes; kept as review candidate
ALLOW_PITCH = True
ALLOW_DELETE = True
ALLOW_MOVE = True
ALLOW_DURATION = True
PITCH_MAX_DELTA = 12
PITCH_MIN_PITCH = 24
PITCH_MIN_GAIN = 0.25
SPLIT_MIN_PEAK = 0.90
SPLIT_REQUIRE_MODEL = True

# Monophonic objective (cost units are 1/24-beat cells).
REST_COST = 0.65
NOTE_FIT = 0.9
ACT_GATE = 0.12
EDIT_PENALTY = 0.9
ONSET_WEAK = 0.35
WEAK_ONSET_WEIGHT = 3.5
ONSET_STRONG = 0.55
ONSET_WEIGHT = 2.0

# Drum evidence / pattern objective.
DRUM_HIT_EXPECT = 0.55
DRUM_HIT_WEAK_WEIGHT = 1.0
DRUM_PATTERN_WEIGHT = 0.5
DRUM_EDIT_PENALTY = 0.8
DRUM_REMOVE_MAX_EVIDENCE = 0.10
DRUM_ADD_MIN_EVIDENCE = 0.35
DRUM_ADD_MIN_PEAK = 0.80
DRUM_ONSET_STRONG = 0.55
DRUM_ONSET_WEIGHT = 1.0
DRUM_PATTERN_MIN_GROUP = 3
DRUM_PATTERN_MAX_DIFF = 2

# Chord relabeling.
CHORD_MARGIN = 0.10
CHORD_MIN_SIM = 0.42
CHORD_ACTIVE_FRACTION = 0.25
CHORD_RELABEL_MAX_CONF = 0.55  # only weak segments are auto-relabelled
CHORD_AUTO_RELABEL = False  # reference proxies did not improve on balance; review-only by default

# Review queue cap per part (keeps the markdown usable on long songs).
MAX_REVIEW_PER_PART = 220


# ---------------------------------------------------------------- time helpers


def _beats_to_sec(beats: np.ndarray | list[float], x: float) -> float:
    """Beat coordinate -> audio seconds (linear inside a beat, extrapolated at the ends)."""
    b = np.asarray(beats, float)
    if len(b) < 2:
        return float(x)
    if x <= 0:
        return float(b[0] + x * (b[1] - b[0]))
    if x >= len(b) - 1:
        return float(b[-1] + (x - (len(b) - 1)) * (b[-1] - b[-2]))
    j = int(np.floor(x))
    return float(b[j] + (x - j) * (b[j + 1] - b[j]))


def _beats_to_sec_array(beats: np.ndarray | list[float], xs: np.ndarray) -> np.ndarray:
    b = np.asarray(beats, float)
    xs = np.asarray(xs, float)
    if len(b) < 2:
        return xs.copy()
    out = np.empty_like(xs)
    idx = xs <= 0
    out[idx] = b[0] + xs[idx] * (b[1] - b[0])
    idx = xs >= len(b) - 1
    out[idx] = b[-1] + (xs[idx] - (len(b) - 1)) * (b[-1] - b[-2])
    mid = ~(idx | (xs <= 0))
    if mid.any():
        out[mid] = np.interp(xs[mid], np.arange(len(b)), b)
    return out


def _sec_to_beat(beats: np.ndarray | list[float], t: float) -> float:
    b = np.asarray(beats, float)
    if len(b) < 2:
        return float(t)
    if t <= b[0]:
        return float((t - b[0]) / max(1e-9, b[1] - b[0]))
    if t >= b[-1]:
        return float((len(b) - 1) + (t - b[-1]) / max(1e-9, b[-1] - b[-2]))
    i = int(np.clip(np.searchsorted(b, t, side="right") - 1, 0, len(b) - 2))
    return float(i + (t - b[i]) / max(1e-9, b[i + 1] - b[i]))


# ---------------------------------------------------------------- review / edit records


@dataclass
class ReviewItem:
    part: str
    kind: str
    beat: float
    current: str
    candidates: list[str] = field(default_factory=list)
    pitch: int | None = None
    reason: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)
    severity: str = "medium"


class Session:
    """Collects accepted edits and unresolved review items across the four parts."""

    def __init__(self, tempo, *, shift: float = 0.0, bpb: int | None = None, start_bar: int = 5):
        self.tempo = tempo
        self.beats = np.asarray(tempo.beats, float)
        self.shift = float(shift)
        self.bpb = int(bpb or tempo.beats_per_bar)
        self.start_bar = int(start_bar)
        self.adjustments: list[dict] = []
        self.review: list[dict] = []
        self.reports: dict[str, dict] = {}

    def project_position(self, beat: float) -> tuple[int, float]:
        pb = float(beat) - self.shift
        bar = int(math.floor(pb / self.bpb + 1e-9)) + 1
        if bar < 1:
            bar = 1
        beat_in_bar = pb - (bar - 1) * self.bpb + 1.0
        return bar, round(beat_in_bar, 2)

    def add_edit(self, part: str, op: str, beat: float, before: Any, after: Any, delta: float,
                 reason: str, evidence: dict | None = None) -> None:
        bar, bib = self.project_position(beat)
        self.adjustments.append({
            "part": part, "op": op, "bar": bar, "beat_in_bar": bib,
            "beat": round(float(beat), 4),
            "time_s": round(_beats_to_sec(self.beats, beat), 3),
            "before": before, "after": after, "objective_delta": round(float(delta), 4),
            "reason": reason, "evidence": _plain(evidence or {}),
        })

    def add_review(self, part: str, kind: str, beat: float, *, pitch: int | None = None,
                   current: str = "", candidates: list[str] | None = None, reason: str = "",
                   evidence: dict | None = None, severity: str = "medium") -> None:
        bar, bib = self.project_position(beat)
        self.review.append({
            "part": part, "kind": kind, "bar": bar, "beat_in_bar": bib,
            "beat": round(float(beat), 4),
            "time_s": round(_beats_to_sec(self.beats, beat), 3),
            "pitch": pitch, "current": str(current), "candidates": [str(c) for c in (candidates or [])],
            "reason": reason, "evidence": _plain(evidence or {}), "severity": severity,
        })

    def set_report(self, part: str, report: dict) -> None:
        self.reports[part] = _plain(report)

    def summary(self) -> dict:
        edits_by_part: dict[str, dict[str, int]] = {}
        for e in self.adjustments:
            d = edits_by_part.setdefault(e["part"], {})
            d[e["op"]] = d.get(e["op"], 0) + 1
        review_by_part: dict[str, int] = {}
        for r in self.review:
            review_by_part[r["part"]] = review_by_part.get(r["part"], 0) + 1
        return {
            "edits": len(self.adjustments),
            "edits_by_part": edits_by_part,
            "review_items": len(self.review),
            "review_by_part": review_by_part,
            "parts": self.reports,
        }

    def write(self, analysis_dir: Path) -> dict:
        analysis_dir.mkdir(parents=True, exist_ok=True)
        # Cap the review queue per part, keeping higher severity and stronger evidence first.
        order = {"high": 0, "medium": 1, "low": 2}
        per_part: dict[str, list[dict]] = {}
        for r in self.review:
            per_part.setdefault(r["part"], []).append(r)
        kept: list[dict] = []
        dropped = 0
        for part, items in per_part.items():
            items = sorted(items, key=lambda x: (order.get(x["severity"], 2),
                                                 -float(x.get("evidence", {}).get("score", 0.0)),
                                                 x["beat"]))
            if len(items) > MAX_REVIEW_PER_PART:
                dropped += len(items) - MAX_REVIEW_PER_PART
                items = items[:MAX_REVIEW_PER_PART]
            kept.extend(items)
        kept.sort(key=lambda x: (x["part"], x["beat"], x["kind"]))
        summary = self.summary()
        summary["review_written"] = len(kept)
        summary["review_dropped_over_cap"] = dropped
        edits_payload = {"summary": summary, "edits": self.adjustments}
        (analysis_dir / "active_adjustments.json").write_text(
            json.dumps(edits_payload, ensure_ascii=False, indent=1), encoding="utf-8")
        (analysis_dir / "review_queue.json").write_text(
            json.dumps({"summary": summary, "items": kept}, ensure_ascii=False, indent=1), encoding="utf-8")
        lines = ["# Active review queue", "",
                 f"Accepted edits: **{summary['edits']}** {summary['edits_by_part']}",
                 f"Review items: **{len(kept)}** {summary['review_by_part']}"
                 + (f" (+{dropped} beyond the per-part cap)" if dropped else ""), "",
                 "| part | project bar | beat | time (s) | type | pitch | current | candidates | reason | severity |",
                 "|---|---:|---:|---:|---|---:|---|---|---|---|"]
        for r in kept:
            cands = ", ".join(r["candidates"][:4])
            lines.append(f"| {r['part']} | {r['bar']} | {r['beat_in_bar']:.2f} | {r['time_s']:.2f} | "
                         f"{r['kind']} | {'' if r['pitch'] is None else r['pitch']} | {r['current']} | "
                         f"{cands} | {r['reason']} | {r['severity']} |")
        lines += ["", "Accepted edits are listed in `active_adjustments.json` with before/after and objective delta.", ""]
        (analysis_dir / "review_queue.md").write_text("\n".join(lines), encoding="utf-8")
        return summary


def _plain(x: Any) -> Any:
    if isinstance(x, dict):
        return {str(k): _plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_plain(v) for v in x]
    if isinstance(x, (np.floating, float)):
        v = float(x)
        return round(v, 4) if math.isfinite(v) else None
    if isinstance(x, (np.integer, int)):
        return int(x)
    if isinstance(x, (np.bool_, bool)):
        return bool(x)
    if isinstance(x, np.ndarray):
        return _plain(x.tolist())
    return x


# ---------------------------------------------------------------- pitch salience evidence


class PitchSalience:
    """Frame/cell harmonic-sum pitch salience and onset envelope for one monophonic stem."""

    def __init__(self, wav: Path, beats: list[float], *, pmin: int, pmax: int, n_harm: int = 8,
                 sr: int = SAMPLE_RATE, hop: int = HOP, n_fft: int = N_FFT,
                 energy_band: tuple[float, float] = (30.0, 500.0),
                 onset_band: tuple[float, float] | None = None):
        y, sr = librosa.load(str(wav), sr=sr, mono=True)
        self.beats = np.asarray(beats, float)
        self.pmin, self.pmax = int(pmin), int(pmax)
        S = np.abs(librosa.stft(y, n_fft=n_fft, hop_length=hop))
        self.times = librosa.frames_to_time(np.arange(S.shape[1]), sr=sr, hop_length=hop)
        freqs = librosa.fft_frequencies(sr=sr, n_fft=n_fft)
        df = float(sr) / float(n_fft)
        max_f = float(freqs[-1])
        pitches = np.arange(self.pmin, self.pmax + 1)
        sal = np.zeros((len(pitches), S.shape[1]), np.float32)
        for i, p in enumerate(pitches):
            f0 = 440.0 * 2.0 ** ((p - 69) / 12.0)
            acc = np.zeros(S.shape[1], np.float32)
            for h in range(1, n_harm + 1):
                fh = f0 * h
                if fh >= max_f * 0.98:
                    break
                tol = fh * (2.0 ** (0.35 / 12.0) - 1.0)
                c = int(round(fh / df))
                half = max(1, int(round(tol / df)))
                a = max(0, c - half)
                b = min(S.shape[0], c + half + 1)
                if b > a:
                    acc += (1.0 / math.sqrt(h)) * S[a:b].max(axis=0)
            sal[i] = acc
        self.pitches = pitches
        self.sal = sal
        frame_max = sal.max(axis=0) + 1e-9
        self.p95 = float(np.percentile(frame_max, 95)) + 1e-9
        self.sn_frames = np.clip(sal / frame_max, 0.0, 1.0)

        # Activity gate from a short-window band-energy STFT: the pitch salience needs a long window
        # for low-frequency resolution, but a long window smears note endings.  The gate restores
        # ~20 ms timing precision for note on/off decisions.
        Ss = np.abs(librosa.stft(y, n_fft=1024, hop_length=hop))
        fr_s = librosa.fft_frequencies(sr=sr, n_fft=1024)
        sel_band = (fr_s >= energy_band[0]) & (fr_s <= energy_band[1])
        if not sel_band.any():
            sel_band = np.ones(len(fr_s), bool)
        e = np.sqrt(np.mean(Ss[sel_band] ** 2, axis=0))
        times_s = librosa.frames_to_time(np.arange(len(e)), sr=sr, hop_length=hop)
        self.e95 = float(np.percentile(e, 95)) + 1e-9 if len(e) else 1.0
        en = e / self.e95

        # 1/24-beat cells aligned with the tempo map (beat 0 = tempo.beats[0]).
        self.n_cells = max(1, int(round((len(self.beats) - 1) * CELLS_PER_BEAT)))
        centers = (np.arange(self.n_cells) + 0.5) / CELLS_PER_BEAT
        cell_t = _beats_to_sec_array(self.beats, centers)
        idx = np.clip(np.searchsorted(self.times, cell_t), 0, len(self.times) - 1)
        idx_s = np.clip(np.searchsorted(times_s, cell_t), 0, max(0, len(times_s) - 1))
        self.cell_act = en[idx_s].astype(np.float32) if len(e) else np.zeros(self.n_cells, np.float32)
        self.gate = np.clip((self.cell_act - 0.05) / 0.16, 0.0, 1.0).astype(np.float32)
        self.sn_eff = (self.sn_frames[:, idx] * self.gate[None, :]).astype(np.float32)

        # Onset envelope in the same cells: band-limited spectral flux from the short-window STFT
        # (vocal sibilants/consonant noise and sustained-note vibrato should not count as pitched
        # note attacks).  The same rise test as pitch._strong_onsets (post-onset energy >= 1.5x
        # pre-onset minimum) gates vibrato/tremolo flux peaks out.
        ob = onset_band or energy_band
        onset_sel = (fr_s >= ob[0]) & (fr_s <= ob[1])
        if not onset_sel.any():
            onset_sel = sel_band
        flux = np.maximum(0.0, np.diff(Ss[onset_sel], axis=1)).sum(axis=0)
        flux = np.concatenate([[0.0], flux]).astype(float)
        on_times = times_s
        on_scale = float(np.percentile(flux, 95)) + 1e-9 if len(flux) else 1.0
        on = flux / on_scale
        if len(e) > 1 and len(on):
            hop_s = hop / float(sr)
            pre_n = max(1, int(round(0.07 / hop_s)))
            pre_gap = max(1, int(round(0.005 / hop_s)))
            post_n = max(1, int(round(0.09 / hop_s)))
            n_e = len(e)
            rise = np.zeros(n_e, np.float32)
            for i in range(n_e):
                a = max(0, i - pre_n)
                b = max(a + 1, i - pre_gap)
                d = min(n_e, i + post_n)
                if d <= i:
                    continue
                pre_min = float(e[a:b].min()) if b > a else 0.0
                post_max = float(e[i:d].max())
                if post_max >= 1.5 * (pre_min + 1e-9):
                    rise[i] = 1.0
            m = min(len(on), len(rise))
            on[:m] = on[:m] * rise[:m]
        if len(on):
            oi = np.clip(np.searchsorted(on_times, cell_t), 0, len(on) - 1)
            lo = np.clip(oi - 1, 0, len(on) - 1)
            hi = np.clip(oi + 1, 0, len(on) - 1)
            self.cell_on = np.clip(np.maximum.reduce([on[lo], on[oi], on[hi]]), 0.0, 2.5).astype(np.float32)
        else:
            self.cell_on = np.zeros(self.n_cells, np.float32)

    def mean_sn(self, pitch: int, c0: int, c1: int) -> float:
        if pitch < self.pmin or pitch > self.pmax or c1 <= c0:
            return 0.0
        c0 = max(0, min(self.n_cells, int(c0)))
        c1 = max(0, min(self.n_cells, int(c1)))
        if c1 <= c0:
            return 0.0
        return float(self.sn_eff[pitch - self.pmin, c0:c1].mean())


# ---------------------------------------------------------------- monophonic local search


@dataclass
class _Mono:
    start: float
    dur: float
    pitch: int
    velocity: int = 90
    confidence: float = 1.0
    source: str = "detector"
    string: int | None = None
    fret: int | None = None
    orig: Any = None
    edited: bool = False


def _to_mono(notes) -> list[_Mono]:
    out = []
    for n in notes:
        if getattr(n, "start_beat", None) is None or getattr(n, "duration_beats", None) is None:
            continue
        out.append(_Mono(start=float(n.start_beat), dur=float(n.duration_beats), pitch=int(n.pitch),
                         velocity=int(getattr(n, "velocity", 90)), confidence=float(getattr(n, "confidence", 1.0)),
                         source=str(getattr(n, "source", "") or ""),
                         string=getattr(n, "string", None), fret=getattr(n, "fret", None), orig=n))
    out.sort(key=lambda n: (n.start, n.pitch))
    return out


def _from_mono(states: list[_Mono], beats: np.ndarray) -> list[pitch_mod.PitchNote]:
    out: list[pitch_mod.PitchNote] = []
    for s in states:
        if s.dur <= 1e-6:
            continue
        if not s.edited and s.orig is not None:
            n = s.orig
            out.append(pitch_mod.PitchNote(
                start=n.start, end=n.end, pitch=int(s.pitch), velocity=int(s.velocity),
                confidence=float(s.confidence), start_beat=round(float(s.start), 6),
                duration_beats=round(float(s.dur), 6), string=s.string, fret=s.fret, source=s.source))
        else:
            t0 = _beats_to_sec(beats, s.start)
            t1 = _beats_to_sec(beats, s.start + s.dur)
            out.append(pitch_mod.PitchNote(
                start=float(t0), end=float(max(t1, t0 + 0.01)), pitch=int(s.pitch), velocity=int(s.velocity),
                confidence=float(s.confidence), start_beat=round(float(s.start), 6),
                duration_beats=round(float(s.dur), 6), string=s.string, fret=s.fret, source=s.source or "active"))
    out.sort(key=lambda n: (n.start_beat, n.pitch))
    for i in range(len(out) - 1):
        if out[i].start_beat is None or out[i].duration_beats is None:
            continue
        limit = round(float(out[i + 1].start_beat) - float(out[i].start_beat), 6)
        if out[i].duration_beats > limit + 1e-9:
            out[i].duration_beats = round(max(1e-6, limit), 6)
    return out


def _event_overlap(e_start: float, e_end: float, start: float, end: float) -> bool:
    ov = min(end, e_end) - max(start, e_start)
    if ov > 0.25 * max(1e-6, min(end - start, e_end - e_start)):
        return True
    return abs(e_start - start) <= 0.16


def _local_slot_cells(subdivs: list[int] | None, beat: float) -> int:
    if not subdivs:
        return 6
    i = int(np.clip(math.floor(beat + 1e-6), 0, len(subdivs) - 1))
    s = max(1, int(subdivs[i]))
    return max(3, int(round(CELLS_PER_BEAT / s)))


def _claims(notes: list[_Mono], c0: int, c1: int) -> tuple[np.ndarray, list[int]]:
    L = c1 - c0
    claims = np.full(L, -9999, dtype=np.int32)
    starts: list[int] = []
    for n in notes:
        if n.dur <= 1e-9:
            continue
        cs = int(round(n.start * CELLS_PER_BEAT))
        ce = int(round((n.start + n.dur) * CELLS_PER_BEAT))
        a = max(cs, c0)
        b = min(ce, c1)
        if b > a:
            claims[a - c0:b - c0] = int(n.pitch)
        if c0 <= cs < c1:
            starts.append(cs - c0)
    return claims, starts


def _objective(notes: list[_Mono], c0: int, c1: int, ev: PitchSalience, edit_count: int,
               rest_cost: float = REST_COST) -> float:
    claims, start_cells = _claims(notes, c0, c1)
    g = ev.gate[c0:c1]
    rest = claims < -1000
    cost_vec = np.where(rest, rest_cost * g, 1.0).astype(np.float64)
    valid = (~rest) & (claims >= ev.pmin) & (claims <= ev.pmax)
    if valid.any():
        idxs = np.where(valid)[0]
        rows = claims[idxs] - ev.pmin
        cost_vec[idxs] = 1.0 - NOTE_FIT * ev.sn_eff[rows, c0 + idxs]
    cost = float(cost_vec.sum())
    on = ev.cell_on
    explained = set()
    for sc in start_cells:
        explained.update((sc - 1, sc, sc + 1))
        lo = max(0, c0 + sc - 1)
        hi = min(len(on), c0 + sc + 2)
        local_on = float(on[lo:hi].max()) if hi > lo else 0.0
        if local_on < ONSET_WEAK:
            cost += WEAK_ONSET_WEIGHT * (ONSET_WEAK - local_on)
    seg = on[c0:c1]
    # Count each strong attack once (non-maximum suppression on the cell onset envelope); the
    # envelope is smoothed over neighbouring frames, so counting every cell above the threshold
    # would multiply one peak several times and depend on window smearing.
    strong_idx = [int(i) for i in np.where(seg > ONSET_STRONG)[0]]
    strong_idx.sort(key=lambda i: -float(seg[i]))
    peaks: list[int] = []
    for i in strong_idx:
        if any(abs(i - q) <= 2 for q in peaks):
            continue
        peaks.append(i)
        if i not in explained:
            cost += ONSET_WEIGHT * (float(seg[i]) - ONSET_STRONG)
    return cost + EDIT_PENALTY * edit_count


def _apply_preview(notes: list[_Mono], cand: dict) -> list[_Mono] | None:
    t = cand["target"]
    kind = cand["kind"]
    out = list(notes)
    if kind == "delete":
        return [n for n in out if n is not t]
    if kind in ("pitch", "duration", "move"):
        new = _Mono(t.start, t.dur, t.pitch, t.velocity, t.confidence, t.source, t.string, t.fret, t.orig, True)
        if kind == "pitch":
            new.pitch = int(cand["pitch"])
        elif kind == "duration":
            new.dur = float(cand["dur"])
        elif kind == "move":
            new.start = float(cand["start"])
            new.dur = float(cand["dur"])
        out[out.index(t)] = new
        return out
    if kind == "split":
        cut = float(cand["cut"])
        if cut <= t.start + 1e-6 or cut >= t.start + t.dur - 1e-6:
            return None
        a = _Mono(t.start, round(cut - t.start, 6), t.pitch, t.velocity, t.confidence, t.source,
                  t.string, t.fret, t.orig, True)
        b = _Mono(round(cut, 6), round(t.start + t.dur - cut, 6), t.pitch, t.velocity, t.confidence,
                  t.source, t.string, t.fret, None, True)
        i = out.index(t)
        out[i:i + 1] = [a, b]
        return out
    if kind == "merge":
        nxt = cand["next"]
        if nxt not in out:
            return None
        end = max(t.start + t.dur, nxt.start + nxt.dur)
        new = _Mono(t.start, round(end - t.start, 6), t.pitch, t.velocity, max(t.confidence, nxt.confidence),
                    t.source, t.string, t.fret, t.orig, True)
        i = out.index(t)
        j = out.index(nxt)
        lo, hi = min(i, j), max(i, j)
        out[lo:hi + 1] = [new]
        return out
    return None


def _mono_candidates(notes: list[_Mono], idx: int, second: list[tuple[float, float, int]],
                     ev: PitchSalience, tempo, subdivs: list[int], delete_max_sn: float = 0.35) -> list[dict]:
    n = notes[idx]
    c_s = int(round(n.start * CELLS_PER_BEAT))
    c_e = int(round((n.start + n.dur) * CELLS_PER_BEAT))
    if c_e <= c_s:
        return []
    row_ok = ev.pmin <= n.pitch <= ev.pmax
    mean_sn = ev.mean_sn(n.pitch, c_s, c_e)
    matches = [e for e in second if _event_overlap(e[0], e[1], n.start, n.start + n.dur)]
    sec_pitches = sorted({int(e[2]) for e in matches})
    sec_onset_cells = [int(round(e[0] * CELLS_PER_BEAT)) for e in matches]
    cands: list[dict] = []

    # 1. delete (only for suspicious, low-salience notes; the objective still has to accept it).
    if ALLOW_DELETE and mean_sn < delete_max_sn and (
            n.source == "fill" or n.confidence < 0.45 or not matches or mean_sn < 0.25):
        cands.append({"kind": "delete", "target": n})

    # 2. pitch changes (competing model + octave/semitone neighbours for fill / weak notes).
    pitches: list[int] = []
    for q in sec_pitches:
        if (abs(q - n.pitch) >= 1 and abs(q - n.pitch) <= PITCH_MAX_DELTA
                and max(PITCH_MIN_PITCH, ev.pmin) <= q <= ev.pmax
                and ev.mean_sn(q, c_s, c_e) - mean_sn >= 0.12):
            pitches.append(q)
    if n.source == "fill" or mean_sn < 0.4 or not matches:
        scored = []
        for q in (n.pitch - 12, n.pitch + 12, n.pitch - 1, n.pitch + 1, n.pitch - 2, n.pitch + 2):
            if (q == n.pitch or abs(q - n.pitch) > PITCH_MAX_DELTA
                    or not (max(PITCH_MIN_PITCH, ev.pmin) <= q <= ev.pmax)):
                continue
            gain = ev.mean_sn(q, c_s, c_e) - mean_sn
            if gain >= PITCH_MIN_GAIN:
                scored.append((gain, q))
        # best salience pitch in the whole search range (catches larger pitch errors / fills whose
        # smoothed frame F0 landed several semitones away)
        lo_c = max(0, c_s)
        hi_c = min(ev.n_cells, c_e)
        if hi_c > lo_c:
            prof = ev.sn_eff[:, lo_c:hi_c].mean(axis=1)
            q_best = ev.pmin + int(np.argmax(prof))
            if (q_best != n.pitch and PITCH_MIN_PITCH <= q_best <= ev.pmax
                    and abs(q_best - n.pitch) <= PITCH_MAX_DELTA
                    and float(prof[q_best - ev.pmin]) - mean_sn >= PITCH_MIN_GAIN):
                scored.append((float(prof[q_best - ev.pmin]) - mean_sn, q_best))
        scored.sort(reverse=True)
        pitches.extend(q for _, q in scored[:4])
    seen_p: set[int] = set()
    for q in pitches:
        if not ALLOW_PITCH or q in seen_p or q == n.pitch:
            continue
        seen_p.add(q)
        cands.append({"kind": "pitch", "target": n, "pitch": q})

    # 3. duration: audio-supported end (salience run) or legato up to the next note.
    next_notes = [m for m in notes if m is not n and m.start >= n.start + 1e-6]
    next_notes.sort(key=lambda m: m.start)
    nxt = next_notes[0] if next_notes else None
    limit = min(ev.n_cells, int(round(nxt.start * CELLS_PER_BEAT)) if nxt is not None else ev.n_cells)
    if row_ok:
        row = ev.sn_eff[n.pitch - ev.pmin]
        k = max(c_s, 0)
        end_lim = max(c_s + 3, limit)
        last_good = c_s
        run_bad = 0
        while k < min(end_lim, ev.n_cells):
            if float(row[k]) >= 0.24 or float(ev.gate[k]) < 0.25:
                last_good = k + 1
                run_bad = 0
            else:
                run_bad += 1
                if run_bad >= 3:
                    break
            k += 1
        if ALLOW_DURATION:
            for target_end in {max(c_s + 3, last_good), end_lim}:
                target_end = min(target_end, limit)
                if target_end >= c_s + 3 and target_end != c_e:
                    cands.append({"kind": "duration", "target": n, "dur": round((target_end - c_s) / CELLS_PER_BEAT, 6)})
    elif ALLOW_DURATION and limit > c_s + 3 and limit != c_e:
        cands.append({"kind": "duration", "target": n, "dur": round((limit - c_s) / CELLS_PER_BEAT, 6)})

    # 4. move start: competing model onset or a clearly stronger nearby onset on the local grid.
    slot = _local_slot_cells(subdivs, n.start)
    prev_notes = [m for m in notes if m is not n and m.start + m.dur <= n.start + 1e-6]
    prev_end = max((int(round((m.start + m.dur) * CELLS_PER_BEAT)) for m in prev_notes), default=0)
    move_cells: set[int] = set()
    for oc in sec_onset_cells:
        near = int(round(oc / slot)) * slot
        if abs(near - c_s) >= 1 and abs(near - c_s) <= max(2 * slot, 12):
            move_cells.add(near)
    lo = max(prev_end, c_s - max(2 * slot, 12), 0)
    hi = min(c_e - 3, c_s + max(2 * slot, 12))
    if hi > lo:
        peak_off = int(np.argmax(ev.cell_on[lo:hi + 1]))
        peak_cell = lo + peak_off
        if peak_cell != c_s:
            near = int(round((peak_cell - int(math.floor(peak_cell / CELLS_PER_BEAT)) * CELLS_PER_BEAT) / slot)) * slot
            near += int(math.floor(peak_cell / CELLS_PER_BEAT)) * CELLS_PER_BEAT
            if near != c_s:
                move_cells.add(near)
    for nc in sorted(move_cells):
        if not ALLOW_MOVE or nc < prev_end or nc + 3 > c_e:
            continue
        cur_on = float(ev.cell_on[max(0, c_s - 1):min(ev.n_cells, c_s + 2)].max())
        new_on = float(ev.cell_on[max(0, nc - 1):min(ev.n_cells, nc + 2)].max())
        if new_on > cur_on + 0.08:
            cands.append({"kind": "move", "target": n, "start": round(nc / CELLS_PER_BEAT, 6),
                          "dur": round((c_e - nc) / CELLS_PER_BEAT, 6)})

    # 5. split at a strong internal onset (up to two strongest peaks).
    if ALLOW_SPLIT and c_e - c_s >= 2 * max(3, slot):
        min_part = max(3, slot)
        lo_i = c_s + min_part
        hi_i = c_e - min_part
        seg = ev.cell_on[lo_i:hi_i + 1] if hi_i >= lo_i else np.zeros(0, np.float32)
        order = np.argsort(seg)[::-1] if len(seg) else []
        taken = 0
        used_cuts: list[int] = []
        for j in order:
            if seg[j] < SPLIT_MIN_PEAK:
                break
            cut = lo_i + int(j)
            if any(abs(cut - u) < min_part for u in used_cuts):
                continue
            if cut < c_s + min_part or cut > c_e - min_part:
                continue
            # A split must be justified by pitch energy continuing after the cut (a release click /
            # onset-envelope blip at a note's ending must not create a phantom restarted note).
            if ev.mean_sn(n.pitch, cut, min(c_e, cut + 3)) < 0.24 or ev.mean_sn(n.pitch, cut, c_e) < 0.30:
                continue
            if float(ev.gate[cut:min(ev.n_cells, c_e)].mean()) < 0.45:
                continue
            if float(ev.gate[cut:min(ev.n_cells, c_e)].min()) < 0.15:
                continue
            if row_ok and float(ev.sn_eff[n.pitch - ev.pmin, cut:min(ev.n_cells, c_e)].min()) < 0.15:
                continue
            has_model_cut = any(abs(cut - oc) <= 2 for oc in sec_onset_cells if oc > c_s + 2)
            used_cuts.append(cut)
            if (has_model_cut or not SPLIT_REQUIRE_MODEL):
                cands.append({"kind": "split", "target": n, "cut": round(cut / CELLS_PER_BEAT, 6)})
            taken += 1
            if taken >= 2:
                break

    # 6. merge with the next same-pitch note when the gap is tiny.
    if ALLOW_MERGE and nxt is not None and int(nxt.pitch) == int(n.pitch):
        gap = nxt.start - (n.start + n.dur)
        if -1e-6 <= gap <= 0.26 and (nxt.start + nxt.dur) > n.start:
            cands.append({"kind": "merge", "target": n, "next": nxt})
    return cands


def _second_from_raw(raw_notes, tempo) -> list[tuple[float, float, int]]:
    beats = np.asarray(tempo.beats, float)
    out = []
    for e in raw_notes or []:
        if isinstance(e, (tuple, list)) and len(e) >= 3:
            if isinstance(e[0], (int, float)) and len(e) == 3:
                # tuple already in beats if floats are small? callers pass raw seconds via helper below.
                out.append((float(e[0]), float(max(e[1], e[0] + 0.02)), int(e[2])))
                continue
        start = float(getattr(e, "start", 0.0))
        end = float(getattr(e, "end", start + 0.02))
        out.append((_sec_to_beat(beats, start), _sec_to_beat(beats, max(end, start + 0.02)),
                    int(getattr(e, "pitch", 0))))
    return out


def _raw_seconds_events(raw_notes, tempo) -> list[tuple[float, float, int]]:
    beats = np.asarray(tempo.beats, float)
    out = []
    for e in raw_notes or []:
        if isinstance(e, (tuple, list)):
            start, end, p = float(e[0]), float(e[1]), int(e[2])
        else:
            start = float(getattr(e, "start", 0.0))
            end = float(getattr(e, "end", start + 0.02))
            p = int(getattr(e, "pitch", 0))
        out.append((_sec_to_beat(beats, start), _sec_to_beat(beats, max(end, start + 0.02)), p))
    return out


def _bar_windows(tempo) -> list[tuple[int, int]]:
    try:
        return [(int(a), int(b)) for a, b in tempo.tempo.bar_bounds()]
    except Exception:
        n = max(1, len(tempo.beats) - 1)
        bpb = int(tempo.beats_per_bar)
        return [(a, min(n, a + bpb)) for a in range(0, n, bpb)]


def _run_mono_search(notes: list[_Mono], second: list[tuple[float, float, int]],
                     ev: PitchSalience, tempo, *, part: str, session: Session | None,
                     subdivs: list[int] | None, review_kinds: bool = True,
                     max_passes: int = 4, delete_max_sn: float = 0.35,
                     rest_cost: float = REST_COST) -> tuple[list[_Mono], dict]:
    stats = {"candidates": 0, "accepted": 0, "rejected": 0, "ops": {}, "bars_touched": 0,
             "objective_start": 0.0, "objective_end": 0.0}
    windows = _bar_windows(tempo)
    if subdivs is None:
        subdivs = pitch_mod.assign_beat_subdivs(
            [pitch_mod.PitchNote(start=0, end=0, pitch=0, start_beat=n.start, duration_beats=n.dur)
             for n in notes], tempo, subdiv=4)
    edits_total = 0
    before_global = 0.0
    after_global = 0.0
    for bi, (b0, b1) in enumerate(windows):
        c0 = max(0, int(round(b0 * CELLS_PER_BEAT)))
        c1 = min(ev.n_cells, int(round(b1 * CELLS_PER_BEAT)))
        if c1 <= c0:
            continue
        # notes that belong to this bar (by start); plus any overlapping for the baseline cost
        start_idx = [i for i, n in enumerate(notes) if b0 - 1e-6 <= n.start < b1 - 1e-6]
        if not start_idx:
            continue
        bar_cost_before = _objective(notes, c0, c1, ev, edits_total, rest_cost)
        touched = False
        for _pass in range(max_passes):
            cand_best: tuple[float, dict] | None = None
            cands: list[dict] = []
            for i in range(len(notes)):
                n = notes[i]
                if not (b0 - 1e-6 <= n.start < b1 - 1e-6):
                    continue
                cands.extend(_mono_candidates(notes, i, second, ev, tempo, subdivs, delete_max_sn))
            stats["candidates"] += len(cands)
            if not cands:
                break
            for cand in cands:
                target = cand["target"]
                if target not in notes:
                    continue
                nxt_notes = _apply_preview(notes, cand)
                if nxt_notes is None:
                    continue
                # evaluation window: bar plus the candidate's affected region
                lo_c, hi_c = c0, c1
                for m in (target, cand.get("next")):
                    if m is None:
                        continue
                    cs = int(round(m.start * CELLS_PER_BEAT))
                    ce = int(round((m.start + m.dur) * CELLS_PER_BEAT))
                    lo_c = min(lo_c, max(0, cs - 1))
                    hi_c = max(hi_c, min(ev.n_cells, ce + 1))
                if cand["kind"] == "split":
                    ce = int(round((target.start + target.dur) * CELLS_PER_BEAT))
                    hi_c = max(hi_c, min(ev.n_cells, ce + 1))
                if cand["kind"] == "move":
                    cs = int(round(cand["start"] * CELLS_PER_BEAT))
                    lo_c = min(lo_c, max(0, cs - 1))
                before = _objective(notes, lo_c, hi_c, ev, edits_total, rest_cost)
                after = _objective(nxt_notes, lo_c, hi_c, ev, edits_total + 1, rest_cost)
                delta = after - before
                if cand_best is None or delta < cand_best[0]:
                    cand_best = (delta, cand)
            if cand_best is None or cand_best[0] >= -1e-6:
                stats["rejected"] += len(cands)
                break
            delta, cand = cand_best
            nxt_notes = _apply_preview(notes, cand)
            if nxt_notes is None:
                break
            t = cand["target"]
            kind = cand["kind"]
            before_desc = {"start": round(t.start, 4), "dur": round(t.dur, 4), "pitch": t.pitch}
            after_desc: dict = {}
            if kind == "delete":
                after_desc = None
            elif kind == "pitch":
                after_desc = {**before_desc, "pitch": int(cand["pitch"])}
            elif kind == "duration":
                after_desc = {**before_desc, "dur": float(cand["dur"])}
            elif kind == "move":
                after_desc = {"start": float(cand["start"]), "dur": float(cand["dur"]), "pitch": t.pitch}
            elif kind == "split":
                cut = float(cand["cut"])
                after_desc = {"split_at": cut, "parts": [[round(t.start, 4), round(cut - t.start, 4)],
                                                           [round(cut, 4), round(t.start + t.dur - cut, 4)]]}
            elif kind == "merge":
                nxt = cand["next"]
                after_desc = {"merge_with": [round(nxt.start, 4), round(nxt.dur, 4)],
                              "dur": round(max(t.start + t.dur, nxt.start + nxt.dur) - t.start, 4)}
            notes = nxt_notes
            edits_total += 1
            stats["accepted"] += 1
            stats["ops"][kind] = stats["ops"].get(kind, 0) + 1
            touched = True
            if session is not None:
                session.add_edit(part, kind, t.start, before_desc, after_desc, delta,
                                 reason=f"counterfactual {kind} lowered objective by {-delta:.3f}",
                                 evidence={"target_mean_salience": round(ev.mean_sn(t.pitch, int(round(t.start * CELLS_PER_BEAT)), int(round((t.start + t.dur) * CELLS_PER_BEAT))), 3)})
        if touched:
            stats["bars_touched"] += 1
        bar_cost_after = _objective(notes, c0, c1, ev, edits_total, rest_cost)
        before_global += bar_cost_before
        after_global += bar_cost_after
    stats["objective_start"] = round(before_global, 3)
    stats["objective_end"] = round(after_global, 3)

    if review_kinds and session is not None:
        _collect_mono_review(notes, second, ev, tempo, part, session)
    return notes, stats


def _collect_mono_review(notes: list[_Mono], second: list[tuple[float, float, int]],
                         ev: PitchSalience, tempo, part: str, session: Session) -> None:
    for n in notes:
        c_s = int(round(n.start * CELLS_PER_BEAT))
        c_e = int(round((n.start + n.dur) * CELLS_PER_BEAT))
        mean_sn = ev.mean_sn(n.pitch, c_s, c_e)
        matches = [e for e in second if _event_overlap(e[0], e[1], n.start, n.start + n.dur)]
        sec_pitches = sorted({int(e[2]) for e in matches})
        agree = any(abs(q - n.pitch) <= 1 for q in sec_pitches)
        if matches and not agree:
            sec_sn = max((ev.mean_sn(q, c_s, c_e) for q in sec_pitches), default=0.0)
            if mean_sn < 0.55 or sec_sn >= mean_sn - 0.05:
                cands = [f"pitch {q}" for q in sec_pitches] + [f"keep {n.pitch}"]
                session.add_review(
                    part, "pitch-disagreement", n.start, pitch=n.pitch, current=f"pitch {n.pitch}",
                    candidates=cands,
                    reason="second model proposes a different pitch and audio salience is not decisive",
                    evidence={"mean_salience": round(mean_sn, 3), "second_salience": round(sec_sn, 3),
                              "second_pitches": sec_pitches, "score": round(max(0.0, 0.5 - mean_sn), 3)},
                    severity="high" if mean_sn < 0.25 else "medium")
        elif not matches and mean_sn < 0.45 and (n.source == "fill" or n.confidence < 0.5 or mean_sn < 0.35):
            session.add_review(
                part, "model-absent", n.start, pitch=n.pitch, current=f"pitch {n.pitch} dur {n.dur}",
                candidates=["keep", "delete"] + (["replace by second model"] if second else []),
                reason="second model has no matching note; weak/ambiguous audio evidence",
                evidence={"mean_salience": round(mean_sn, 3), "confidence": n.confidence,
                          "source": n.source, "score": round(max(0.0, 0.55 - mean_sn), 3)},
                severity="high" if mean_sn < 0.18 else "medium")
    # strong onsets with no note start nearby
    windows = _bar_windows(tempo)
    starts_cells = {int(round(n.start * CELLS_PER_BEAT)) for n in notes}
    for b0, b1 in windows:
        c0 = max(0, int(round(b0 * CELLS_PER_BEAT)))
        c1 = min(ev.n_cells, int(round(b1 * CELLS_PER_BEAT)))
        if c1 <= c0:
            continue
        seg = ev.cell_on[c0:c1]
        order = np.argsort(seg)[::-1]
        taken = 0
        for j in order:
            if seg[j] < ONSET_STRONG + 0.25:
                break
            cell = c0 + int(j)
            # Vocal consonants sit tens of ms before the vowel onset; widen the "explained" window
            # to +-4 cells (1/6 beat) so a consonant attack is not queued as a missing note.
            if any(abs(cell - sc) <= 4 for sc in starts_cells):
                continue
            if float(ev.gate[min(ev.n_cells - 1, cell)]) < 0.25:
                continue
            beat = cell / CELLS_PER_BEAT
            sec = [int(p) for sb, eb_, p in second if abs(sb - beat) <= 0.15]
            session.add_review(
                part, "unexplained-onset", beat, current="no note start",
                candidates=[f"add/split note at beat {beat:.3f}"] + ([f"pitch {q}" for q in sorted(set(sec))] if sec else []),
                reason="strong stem attack with no nearby note start",
                evidence={"onset_strength": round(float(seg[j]), 3), "score": round(float(seg[j]), 3)},
                severity="high" if float(seg[j]) > 1.6 else "medium")
            taken += 1
            if taken >= 1:
                break


def _density_review(notes: list[_Mono], tempo, part: str, session: Session) -> None:
    """Flag bars whose note count jumps far above both neighbours (sudden dense transcription)."""
    windows = _bar_windows(tempo)
    counts = []
    for b0, b1 in windows:
        counts.append(sum(1 for n in notes if b0 - 1e-6 <= n.start < b1 - 1e-6))
    for i, cnt in enumerate(counts):
        nb = [counts[j] for j in (i - 1, i + 1) if 0 <= j < len(counts)]
        if not nb or not any(nb):
            continue
        if cnt >= 4 and cnt >= 2 * max(nb) + 1:
            b0 = windows[i][0]
            session.add_review(
                part, "density-spike", b0, current=f"{cnt} notes in bar",
                candidates=["inspect short/weak notes in this bar"],
                reason=f"bar note count {cnt} vs neighbours {nb}",
                evidence={"bar_notes": cnt, "neighbour_notes": nb, "score": cnt / max(1, max(nb))},
                severity="medium")


def adjust_bass(notes, audio_path: Path, tempo, *, session: Session | None = None,
                second_raw=None, out_dir: Path | None = None, enabled: bool = True):
    """Audio-evidence local search for bass notes (monophonic).

    The second model is Basic Pitch (full note events); it runs in the isolated venv-bp environment.
    Returns (notes, report).  Without an accepted counterfactual improvement, notes are untouched.
    """
    if not enabled or not notes:
        return notes, {"enabled": False}
    if second_raw is None:
        cache = (out_dir / "analysis" / "bass_bp_notes.json") if out_dir is not None else None
        if cache is not None and cache.exists():
            try:
                second_raw = json.loads(cache.read_text(encoding="utf-8"))
            except Exception:
                second_raw = None
        if second_raw is None:
            try:
                from . import transcribe as tr_mod
                bp = tr_mod.basic_pitch_notes(Path(audio_path), onset=0.6, frame=0.35, min_ms=60,
                                              melodia=False, fmin=28, fmax=400)
                second_raw = [[round(float(n.start), 5), round(float(n.end), 5), int(n.pitch), round(float(n.velocity) / 127.0, 3)]
                              for n in bp]
                if cache is not None:
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    cache.write_text(json.dumps(second_raw), encoding="utf-8")
            except Exception:
                second_raw = []
    second = _raw_seconds_events(second_raw, tempo)
    ev = PitchSalience(Path(audio_path), list(tempo.beats), pmin=21, pmax=67, n_harm=8, n_fft=4096,
                       energy_band=(30.0, 500.0))
    states = _to_mono(notes)
    subdivs = pitch_mod.assign_beat_subdivs(notes, tempo, subdiv=4)
    states, stats = _run_mono_search(states, second, ev, tempo, part="bass", session=session,
                                     subdivs=subdivs, review_kinds=session is not None, delete_max_sn=0.35,
                                     rest_cost=2.5)
    stats.update({"second_model": "Basic Pitch", "second_events": len(second)})
    if session is not None:
        session.set_report("bass", stats)
    return _from_mono(states, np.asarray(tempo.beats, float)), stats


def adjust_vocal(notes, audio_path: Path, tempo, *, session: Session | None = None,
                 second_raw=None, enabled: bool = True):
    """Audio-evidence local search for the lead vocal (GAME primary, SwiftF0 second opinion)."""
    if not enabled or not notes:
        return notes, {"enabled": False}
    if second_raw is None:
        try:
            pr = pitch_mod.transcribe(Path(audio_path), fmin=65, fmax=1200, confidence=0.3, hold_ms=80)
            phase = pitch_mod.calibrate_phase(pr.notes, tempo, subdiv=4)
            sec = pitch_mod.shift_notes(pr.notes, phase)
            sec, _dropped = pitch_mod.filter_vocal_range(sec)
            second_raw = [[round(float(n.start), 5), round(float(n.end), 5), int(n.pitch)] for n in sec]
        except Exception:
            second_raw = []
    second = _raw_seconds_events(second_raw, tempo)
    ev = PitchSalience(Path(audio_path), list(tempo.beats), pmin=36, pmax=86, n_harm=6, n_fft=4096,
                       energy_band=(65.0, 4000.0), onset_band=(80.0, 1200.0))
    states = _to_mono(notes)
    subdivs = pitch_mod.assign_beat_subdivs(notes, tempo, subdiv=4)
    states, stats = _run_mono_search(states, second, ev, tempo, part="vocal", session=session,
                                     subdivs=subdivs, review_kinds=session is not None, delete_max_sn=0.22,
                                     rest_cost=0.85)
    if session is not None:
        _density_review(states, tempo, "vocal", session)
    stats.update({"second_model": "SwiftF0", "second_events": len(second)})
    if session is not None:
        session.set_report("vocal", stats)
    return _from_mono(states, np.asarray(tempo.beats, float)), stats


# ---------------------------------------------------------------- chords


def _chord_score_map(flat: bool):
    templates, names, meta = chords_mod._templates(flat)
    return templates.astype(np.float32), names, meta


def adjust_chords(chords: list[chords_mod.Chord], tempo, mix_wav: Path,
                  harmonic_paths: list[Path] | None = None, *, flat: bool = False,
                  session: Session | None = None, enabled: bool = True):
    """Counterfactual chord relabeling on harmonic-stem chroma.

    Only segments whose saved label disagrees with the best chroma template (or are weak) are
    candidates; a relabel is accepted when its chroma cosine similarity improves by a clear margin.
    """
    if not enabled or not chords:
        return chords, {"enabled": False}
    beats = np.asarray(tempo.beats, float)
    paths = [Path(p) for p in (harmonic_paths or []) if p and Path(p).exists()]
    harm = None
    for path in paths:
        try:
            y, sr = librosa.load(str(path), sr=22050, mono=True)
        except Exception:
            continue
        harm = y if harm is None else harm[:min(len(harm), len(y))] + y[:min(len(y), len(harm))]
    if harm is None or len(harm) == 0:
        try:
            harm, sr = librosa.load(str(mix_wav), sr=22050, mono=True)
        except Exception:
            return chords, {"enabled": False, "error": "audio unreadable"}
    hop = 512
    chroma = librosa.feature.chroma_cqt(y=harm, sr=22050, hop_length=hop,
                                        fmin=librosa.note_to_hz("C2"), bins_per_octave=36)
    times = librosa.times_like(chroma, sr=22050, hop_length=hop)
    chroma = chroma / (np.linalg.norm(chroma, axis=0, keepdims=True) + 1e-9)
    rms = librosa.feature.rms(y=harm, frame_length=1024, hop_length=hop)[0]
    e_hi = float(np.percentile(rms, 75)) + 1e-9 if len(rms) else 1.0
    templates, names, meta = _chord_score_map(flat)
    nst = len(templates) - 1

    def state_of(c: chords_mod.Chord) -> int:
        if c.root is None or c.quality is None:
            return nst
        qi = chords_mod.QUALITY_INDEX.get(c.quality)
        if qi is None:
            return nst
        return int(c.root) * len(chords_mod.QUALITIES) + qi

    stats = {"segments": len(chords), "relabeled": 0, "review": 0, "ops": {}}
    out: list[chords_mod.Chord] = []
    edits: list[dict] = []
    for c in chords:
        c0, c1 = float(c.start_beat), float(c.end_beat)
        t0 = max(0.0, _beats_to_sec(beats, c0))
        t1 = min(float(times[-1]), _beats_to_sec(beats, c1))
        a = int(np.searchsorted(times, t0))
        b = int(np.searchsorted(times, t1))
        if b <= a:
            out.append(c)
            continue
        a = max(0, min(a, len(times) - 1))
        b = max(a + 1, min(b, len(times)))
        cc = np.median(chroma[:, a:b], axis=1)
        n = float(np.linalg.norm(cc))
        if n < 1e-6:
            out.append(c)
            continue
        sims = templates @ (cc / n)
        st = state_of(c)
        sim_cur = float(sims[st])
        chord_best = int(np.argmax(sims[:nst]))
        sim_best = float(sims[chord_best])
        energy = float(np.median(rms[a:b]))
        active = energy > CHORD_ACTIVE_FRACTION * e_hi
        new = c
        accepted = False
        if active and chord_best != st:
            if st == nst:
                ok = sim_best >= 0.58
            else:
                ok = (sim_best - sim_cur >= CHORD_MARGIN) and (sim_best >= CHORD_MIN_SIM)
            if (CHORD_AUTO_RELABEL and c.confidence <= CHORD_RELABEL_MAX_CONF and ok and meta[chord_best] is not None):
                root, quality = meta[chord_best]
                suffix = next((suf for q, _, suf in chords_mod.QUALITIES if q == quality), "")
                base = (chords_mod.ROOTS_FLAT if flat else chords_mod.ROOTS)[root]
                symbol = base + suffix
                new = chords_mod.Chord(start_beat=c.start_beat, end_beat=c.end_beat, start=c.start, end=c.end,
                                       symbol=symbol, root=root, quality=quality,
                                       confidence=round(sim_best, 3))
                accepted = True
                if session is not None:
                    session.add_edit("chords", "relabel", c.start_beat,
                                     {"symbol": c.symbol, "confidence": c.confidence},
                                     {"symbol": symbol, "confidence": round(sim_best, 3)},
                                     -(sim_best - sim_cur),
                                     reason=f"chroma template fit improved {sim_cur:.3f} -> {sim_best:.3f}",
                                     evidence={"sim_current": round(sim_cur, 3), "sim_best": round(sim_best, 3),
                                               "energy_rel": round(energy / e_hi, 3)})
            elif session is not None and (c.confidence < 0.45 or sim_best - sim_cur > 0.12):
                cands = [names[chord_best]] + ([names[q] for q in np.argsort(sims[:nst])[::-1][1:3] if q != st])
                session.add_review(
                    "chords", "chord-ambiguity", c.start_beat,
                    current=c.symbol, candidates=cands + [f"keep {c.symbol}"],
                    reason="BTC label vs chroma template disagree; reference proxies do not justify auto-relabel",
                    evidence={"sim_current": round(sim_cur, 3), "sim_best": round(sim_best, 3),
                              "confidence": c.confidence, "score": round(max(0.0, sim_best - sim_cur), 3)},
                    severity="high" if (c.confidence < 0.35 or sim_best - sim_cur > 0.18) else "medium")
                stats["review"] += 1
        if accepted:
            stats["relabeled"] += 1
            edits.append((c.symbol, new.symbol))
        # merge with previous equal chord after relabel
        if out and out[-1].symbol == new.symbol and abs(out[-1].end_beat - new.start_beat) < 1e-6:
            prev = out[-1]
            out[-1] = chords_mod.Chord(start_beat=prev.start_beat, end_beat=new.end_beat,
                                       start=prev.start, end=new.end, symbol=new.symbol,
                                       root=new.root, quality=new.quality,
                                       confidence=round(max(prev.confidence, new.confidence), 3))
        else:
            out.append(new)
    stats["segments_after"] = len(out)
    if session is not None:
        session.set_report("chords", stats)
    return out, stats


# ---------------------------------------------------------------- drums


class DrumEvidence:
    """Band-limited spectral-flux onset evidence for drum hits."""

    BANDS = {"kick": (30.0, 150.0), "snare": (150.0, 2500.0), "tom": (70.0, 500.0), "high": (4000.0, 11000.0)}

    def __init__(self, audio_path: Path, *, sr: int = SAMPLE_RATE, hop: int = 128, n_fft: int = 1024):
        y, sr = librosa.load(str(audio_path), sr=sr, mono=True)
        self.sr = sr
        self.hop = hop
        S = np.abs(librosa.stft(y, n_fft=n_fft, hop_length=hop))
        self.times = librosa.frames_to_time(np.arange(S.shape[1]), sr=sr, hop_length=hop)
        freqs = librosa.fft_frequencies(sr=sr, n_fft=n_fft)
        self.flux: dict[str, np.ndarray] = {}
        for name, (lo, hi) in self.BANDS.items():
            sel = (freqs >= lo) & (freqs <= hi)
            if not sel.any():
                sel = np.ones(len(freqs), bool)
            d = np.maximum(0.0, np.diff(S[sel], axis=1)).sum(axis=0)
            d = np.concatenate([[0.0], d])
            self.flux[name] = (d / (float(np.percentile(d, 95)) + 1e-9)).astype(np.float32)
        on = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
        on_t = librosa.times_like(on, sr=sr, hop_length=hop)
        scale = float(np.percentile(on, 95)) + 1e-9 if len(on) else 1.0
        self.on_times = np.asarray(on_t, float)
        self.full_on = (np.asarray(on, float) / scale).astype(np.float32)
        self.peak_times: list[float] = []
        self.peak_strength: list[float] = []
        try:
            from scipy.signal import find_peaks
            pk, _ = find_peaks(self.full_on, height=DRUM_ONSET_STRONG + 0.05,
                               distance=max(1, int(round(0.04 * sr / hop))))
            self.peak_times = [float(self.on_times[i]) for i in pk]
            self.peak_strength = [float(self.full_on[i]) for i in pk]
        except Exception:
            pass

    @staticmethod
    def family(key: str) -> str:
        if key == "kick":
            return "kick"
        if key in ("snare", "cross_stick", "snare_ghost"):
            return "snare"
        if key.startswith("tom"):
            return "tom"
        return "high"

    def evidence(self, key: str, t: float) -> float:
        fam = self.family(key)
        arr = self.flux[fam]
        if len(self.times) == 0:
            return 0.0
        i0 = int(np.searchsorted(self.times, t - 0.035))
        i1 = int(np.searchsorted(self.times, t + 0.035))
        if i1 <= i0:
            return 0.0
        peak = float(arr[i0:i1].max())
        b0 = int(np.searchsorted(self.times, t - 0.15))
        b1 = int(np.searchsorted(self.times, t + 0.15))
        bg_parts = [arr[b0:max(b0 + 1, i0)], arr[i1:max(i1 + 1, b1)]]
        bg = np.concatenate(bg_parts) if bg_parts else np.zeros(1)
        med = float(np.median(bg)) if len(bg) else 0.0
        return max(0.0, peak - 0.5 * med)

    def peak_near(self, t: float, tol: float = 0.05) -> float:
        best = 0.0
        for pt, ps in zip(self.peak_times, self.peak_strength):
            if abs(pt - t) <= tol and ps > best:
                best = ps
        return best


HAND_KEYS = {"snare", "snare_ghost", "cross_stick", "hh_closed", "hh_open", "tom_high", "tom_mid",
             "tom_low", "ride", "ride_bell", "crash", "crash2", "china", "splash"}
HH_KEYS = ("hh_closed", "hh_open", "hh_pedal")


def _slot_times(bar):
    for bei, beat in enumerate(bar.beats):
        for slot in sorted(beat.slots):
            t = beat.start + (slot / max(1, beat.subdiv)) * (beat.end - beat.start)
            yield bei, beat, slot, t


def _bar_start_beat(bars, bi: int) -> float:
    return float(sum(len(b.beats) for b in bars[:bi]))


def _pattern_of_bar(bar) -> dict[tuple[int, str], int]:
    """{(1/48-beat position, key): velocity} for a full bar."""
    out: dict[tuple[int, str], int] = {}
    for bei, beat in enumerate(bar.beats):
        for slot, cell in beat.slots.items():
            pos = int(round((bei + slot / max(1, beat.subdiv)) * 48))
            for key, vel in cell.items():
                out[(pos, key)] = int(vel)
    return out


def _slot_for_pos(bar, pos48: int) -> tuple[int, int, float] | None:
    bei = pos48 // 48
    frac = (pos48 % 48) / 48.0
    if not (0 <= bei < len(bar.beats)):
        return None
    beat = bar.beats[bei]
    k = frac * beat.subdiv
    kr = int(round(k))
    if abs(k - kr) > 0.06 or kr < 0 or kr >= beat.subdiv:
        return None
    return bei, kr, frac


def _slot_time_in_bar(bar, pos48: int) -> float | None:
    bei = pos48 // 48
    frac = (pos48 % 48) / 48.0
    if not (0 <= bei < len(bar.beats)):
        return None
    beat = bar.beats[bei]
    return beat.start + frac * (beat.end - beat.start)


def _drum_bar_pattern_cost(bar, majority: set[tuple[int, str]] | None, ev: DrumEvidence,
                           edit_count: int, bar_time0: float, bar_time1: float) -> float:
    cost = 0.0
    hit_times: list[float] = []
    for _bei, _beat, _slot, t in _slot_times(bar):
        hit_times.append(t)
        for key in bar.beats[_bei].slots[_slot]:
            e = ev.evidence(key, t)
            cost += DRUM_HIT_WEAK_WEIGHT * max(0.0, DRUM_HIT_EXPECT - e)
    # missed strong onsets (only peaks not explained by any hit in this bar)
    if hit_times:
        ht = np.asarray(sorted(hit_times), float)
        for pt, ps in zip(ev.peak_times, ev.peak_strength):
            if pt < bar_time0 - 0.05 or pt >= bar_time1 + 0.05:
                continue
            near = np.min(np.abs(ht - pt))
            if near > 0.06:
                cost += DRUM_ONSET_WEIGHT * max(0.0, ps - DRUM_ONSET_STRONG)
    if majority is not None:
        # Pattern prior is on rhythmic occupancy (positions with any hit), not on instrument
        # labels: swapping hh_open/crash at a slot with strong audio support is not a rhythm fix.
        pat_pos = {pos for pos, _key in _pattern_of_bar(bar).keys()}
        cost += DRUM_PATTERN_WEIGHT * len(pat_pos ^ majority)
    return cost + DRUM_EDIT_PENALTY * edit_count


def _bar_pattern_set(bar) -> set[tuple[int, str]]:
    return set(_pattern_of_bar(bar).keys())


def _remove_key(bar, bei: int, slot: int, key: str) -> None:
    beat = bar.beats[bei]
    cell = beat.slots.get(slot)
    if cell and key in cell:
        del cell[key]
        if not cell:
            beat.slots.pop(slot, None)


def _add_key(bar, bei: int, slot: int, key: str, vel: int) -> None:
    beat = bar.beats[bei]
    beat.slots.setdefault(slot, {})[key] = int(vel)


def adjust_drums(bars, audio_path: Path, tempo, *, session: Session | None = None,
                 enabled: bool = True):
    """Counterfactual drum cleanup: unplayable combinations, weakly-supported hits and repeated-bar
    consistency.  Bars are quantize.Bar objects (mutated copies are returned)."""
    if not enabled or not bars:
        return bars, {"enabled": False}
    import copy

    bars = copy.deepcopy(bars)
    ev = DrumEvidence(Path(audio_path))
    bpb = int(tempo.beats_per_bar)
    stats = {"enabled": True, "playability_fixed": 0, "hits_removed": 0, "hits_added": 0,
             "pattern_bars_aligned": 0, "ops": {}, "pattern_groups": 0, "pattern_candidates": 0,
             "evidence_removed": 0}
    beats_arr = np.asarray(tempo.beats, float)

    def _pos_beat(bi: int, pos48: int | None = None, bei: int | None = None, slot: int = 0,
                  subdiv: int = 1) -> float:
        base = _bar_start_beat(bars, bi)
        if pos48 is not None:
            return base + pos48 / 48.0
        return base + (bei or 0) + slot / max(1, subdiv)

    def _review(kind: str, beat: float, *, current: str, candidates: list[str], reason: str,
                evidence: dict | None = None, severity: str = "medium") -> None:
        if session is not None:
            session.add_review("drums", kind, beat, current=current, candidates=candidates,
                               reason=reason, evidence=evidence, severity=severity)

    # --- 1. playability: one hi-hat state per slot and at most two hand strikes -------------
    for bi, bar in enumerate(bars):
        for bei, beat in enumerate(bar.beats):
            for slot in list(beat.slots):
                cell = beat.slots.get(slot)
                if not cell:
                    continue
                t = beat.start + (slot / max(1, beat.subdiv)) * (beat.end - beat.start)
                beat_pos = _pos_beat(bi, bei=bei, slot=slot, subdiv=beat.subdiv)
                # hi-hat conflict
                present_hh = [k for k in cell if k in HH_KEYS]
                if len(present_hh) > 1:
                    cell_before = dict(cell)
                    ranked = sorted(present_hh, key=lambda k: (ev.evidence(k, t), cell[k], k), reverse=True)
                    for k in ranked[1:]:
                        _remove_key(bar, bei, slot, k)
                        stats["hits_removed"] += 1
                        stats["playability_fixed"] += 1
                        if session is not None:
                            session.add_edit("drums", "playability-remove", beat_pos,
                                             {"slot": rest_plain(cell_before), "key": k}, None, 0.0,
                                             reason="impossible simultaneous hi-hat states",
                                             evidence={"kept": ranked[0], "evidence": round(ev.evidence(k, t), 3)})
                cell = beat.slots.get(slot)
                if not cell:
                    continue
                hand = [k for k in cell if k in HAND_KEYS]
                if len(hand) > 2:
                    cell_before = dict(cell)
                    ranked = sorted(hand, key=lambda k: (ev.evidence(k, t), cell[k], k), reverse=True)
                    for k in ranked[2:]:
                        _remove_key(bar, bei, slot, k)
                        stats["hits_removed"] += 1
                        stats["playability_fixed"] += 1
                        if session is not None:
                            session.add_edit("drums", "playability-remove", beat_pos,
                                             {"slot": rest_plain(cell_before), "key": k}, None, 0.0,
                                             reason="more than two simultaneous hand strikes (humanly unplayable)",
                                             evidence={"kept": ranked[:2], "evidence": round(ev.evidence(k, t), 3)})
                    _review("unplayable-combination", beat_pos, current=" + ".join(sorted(hand)),
                            candidates=[f"keep {k}" for k in ranked[:2]],
                            reason="slot had >2 hand strikes; kept the two with strongest audio evidence",
                            evidence={"kept": ranked[:2], "removed": ranked[2:]}, severity="medium")

    # --- 2. repeated-bar pattern consistency (occupancy skeleton, audio-gated) ------------
    # Near-identical bars are common in drum notation (a repeated groove with small accidental
    # differences).  We cluster bars by their occupancy skeleton (positions with hits) and unify an
    # outlier only where the audio does not contradict the majority:
    # - extra position: remove a hit only when its band evidence is weak (keep genuine fills/ghosts);
    # - missing position: add the majority kit piece only when a strong stem onset + band evidence
    #   exist there (a silent slot stays a rest);
    # instrument-label swaps at the same occupied position are never pattern-edited.
    full_idx = [i for i, b in enumerate(bars) if len(b.beats) == bpb and b.beats]
    pos_patterns: dict[int, set[int]] = {}
    for i in full_idx:
        p = _pattern_of_bar(bars[i])
        pos_patterns[i] = {pos for pos, _k in p}
    groups: dict[frozenset, list[int]] = {}
    for i in full_idx:
        key = frozenset(pos_patterns[i])
        if key:
            groups.setdefault(key, []).append(i)
    majority_groups = [(k, v) for k, v in groups.items() if len(v) >= DRUM_PATTERN_MIN_GROUP]
    majority_groups.sort(key=lambda kv: -len(kv[1]))
    stats["pattern_groups"] = len(majority_groups)
    processed: set[int] = set()
    for group_key, group_bars in majority_groups:
        majority_pos = set(group_key)
        if not majority_pos:
            continue
        # majority kit pieces + median velocity per occupied position
        pos_keys: dict[int, list[tuple[str, int]]] = {}
        for pos in majority_pos:
            key_vels: dict[str, list[int]] = {}
            for bi in group_bars:
                p = _pattern_of_bar(bars[bi])
                for (pp, key), vel in p.items():
                    if pp == pos:
                        key_vels.setdefault(key, []).append(vel)
            pos_keys[pos] = [(k, int(np.median(v))) for k, v in sorted(key_vels.items(), key=lambda kv: (-len(kv[1]), kv[0]))]
        for bi in full_idx:
            if bi in processed or bi in group_bars:
                continue
            bar_pos = pos_patterns[bi]
            diff_pos = bar_pos ^ majority_pos
            if len(diff_pos) > DRUM_PATTERN_MAX_DIFF:
                continue
            if len(bar_pos | majority_pos) and len(bar_pos & majority_pos) / len(bar_pos | majority_pos) < 0.80:
                continue
            bar = bars[bi]
            base_beat = _bar_start_beat(bars, bi)
            t0 = bar.beats[0].start
            t1 = bar.beats[-1].end
            edits_here = 0
            changed = False
            for pos in sorted(diff_pos):
                slot_info = _slot_for_pos(bar, pos)
                t = _slot_time_in_bar(bar, pos)
                if t is None or slot_info is None:
                    continue
                bei, slot, _frac = slot_info
                if pos in bar_pos:
                    # extra occupancy in this bar: only remove hits the audio does not support
                    cell = dict(bar.beats[bei].slots.get(slot, {}))
                    for key in sorted(cell):
                        probe = ev.evidence(key, t)
                        if probe >= DRUM_REMOVE_MAX_EVIDENCE:
                            if probe >= DRUM_HIT_EXPECT + 0.55:
                                _review("pattern-deviation", base_beat + pos / 48.0,
                                        current=f"extra {key}", candidates=[f"keep {key}", "remove"],
                                        reason="bar deviates from repeated rhythm pattern but audio supports the hit",
                                        evidence={"evidence": round(probe, 3), "score": round(probe, 3)},
                                        severity="low")
                            continue
                        cur_cost = _drum_bar_pattern_cost(bar, majority_pos, ev, edits_here, t0, t1)
                        preview = copy.deepcopy(bar)
                        _remove_key(preview, bei, slot, key)
                        new_cost = _drum_bar_pattern_cost(preview, majority_pos, ev, edits_here + 1, t0, t1)
                        delta = new_cost - cur_cost
                        stats["pattern_candidates"] += 1
                        if delta < -1e-6:
                            bars[bi] = preview
                            bar = preview
                            pos_patterns[bi] = {p for p, _k in _pattern_of_bar(bar)}
                            edits_here += 1
                            changed = True
                            stats["hits_removed"] += 1
                            stats["evidence_removed"] += 1
                            stats["ops"]["pattern-remove"] = stats["ops"].get("pattern-remove", 0) + 1
                            if session is not None:
                                session.add_edit(
                                    "drums", "pattern-remove", base_beat + pos / 48.0,
                                    {"key": key, "bar_pattern_size": len(bar_pos)},
                                    None, delta,
                                    reason="extra hit unsupported by audio; aligned to repeated-bar rhythm",
                                    evidence={"evidence": round(probe, 3), "majority_size": len(group_bars),
                                              "diff": len(diff_pos)})
                else:
                    # missing occupancy: add majority kit piece only when audio supports an onset here
                    for key, vel in pos_keys.get(pos, []):
                        probe = ev.evidence(key, t)
                        peak = ev.peak_near(t, tol=0.06)
                        if probe < DRUM_ADD_MIN_EVIDENCE or peak < DRUM_ADD_MIN_PEAK:
                            continue
                        cell = bar.beats[bei].slots.get(slot, {})
                        if key in cell:
                            continue
                        hh_conflict = key in HH_KEYS and any(k in HH_KEYS for k in cell)
                        if hh_conflict or (key in HAND_KEYS and len([k for k in cell if k in HAND_KEYS]) >= 2):
                            _review("pattern-add-blocked", base_beat + pos / 48.0,
                                    current=" + ".join(sorted(cell)), candidates=[f"add {key}", "keep"],
                                    reason=("repeated-bar majority would add a conflicting hi-hat state"
                                            if hh_conflict else
                                            "repeated-bar majority has a hit here but adding it would be unplayable"),
                                    evidence={"evidence": round(probe, 3)}, severity="low")
                            continue
                        cur_cost = _drum_bar_pattern_cost(bar, majority_pos, ev, edits_here, t0, t1)
                        preview = copy.deepcopy(bar)
                        _add_key(preview, bei, slot, key, vel)
                        new_cost = _drum_bar_pattern_cost(preview, majority_pos, ev, edits_here + 1, t0, t1)
                        delta = new_cost - cur_cost
                        stats["pattern_candidates"] += 1
                        if delta < -1e-6:
                            bars[bi] = preview
                            bar = preview
                            pos_patterns[bi] = {p for p, _k in _pattern_of_bar(bar)}
                            edits_here += 1
                            changed = True
                            stats["hits_added"] += 1
                            stats["ops"]["pattern-add"] = stats["ops"].get("pattern-add", 0) + 1
                            if session is not None:
                                session.add_edit(
                                    "drums", "pattern-add", base_beat + pos / 48.0,
                                    {"missing": key}, {"added": key, "velocity": vel}, delta,
                                    reason="repeated-bar majority hit; stem onset + band evidence support it",
                                    evidence={"evidence": round(probe, 3), "onset_peak": round(peak, 3),
                                              "majority_size": len(group_bars), "diff": len(diff_pos)})
            if changed:
                processed.add(bi)
                stats["pattern_bars_aligned"] += 1

    # --- 3. standalone weakly-supported hits (objective decides on the bar) ----------------
    for bi, bar in enumerate(bars):
        if len(bar.beats) != bpb or not bar.beats:
            continue
        t0 = bar.beats[0].start
        t1 = bar.beats[-1].end
        majority = None
        for _pass in range(4):
            # find the weakest hit candidate; try removal if objective improves
            best = None
            edits_here = 0
            cur = _drum_bar_pattern_cost(bar, majority, ev, edits_here, t0, t1)
            for bei, beat in enumerate(bar.beats):
                for slot in list(beat.slots):
                    cell = beat.slots.get(slot)
                    if not cell:
                        continue
                    t = beat.start + (slot / max(1, beat.subdiv)) * (beat.end - beat.start)
                    for key in list(cell):
                        if ev.evidence(key, t) >= DRUM_HIT_EXPECT * 0.55:
                            continue
                        preview = copy.deepcopy(bar)
                        _remove_key(preview, bei, slot, key)
                        nxt = _drum_bar_pattern_cost(preview, majority, ev, 1, t0, t1)
                        delta = nxt - cur
                        if best is None or delta < best[0]:
                            best = (delta, preview, bei, slot, key, t, ev.evidence(key, t))
            if best is None or best[0] >= -1e-6:
                break
            delta, preview, bei, slot, key, t, probe = best
            bars[bi] = preview
            bar = preview
            stats["hits_removed"] += 1
            stats["evidence_removed"] += 1
            stats["ops"]["weak-remove"] = stats["ops"].get("weak-remove", 0) + 1
            if session is not None:
                session.add_edit("drums", "weak-remove", _pos_beat(bi, bei=bei, slot=slot, subdiv=bar.beats[bei].subdiv),
                                 {"key": key}, None, delta,
                                 reason=f"hit lacks audio onset support (band flux {probe:.2f})",
                                 evidence={"evidence": round(probe, 3)})

    # --- 4. multi-model disagreement: ADTOF hits vs stem onset peaks -> review queue -------
    if session is not None:
        # strong stem peaks with no hit nearby
        hit_times = []
        for bi, bar in enumerate(bars):
            for bei, beat in enumerate(bar.beats):
                for slot in beat.slots:
                    hit_times.append((beat.start + (slot / max(1, beat.subdiv)) * (beat.end - beat.start), bi))
        hit_times.sort()
        ht = np.asarray([t for t, _ in hit_times], float)
        seen_bars: set[tuple[int, float]] = set()
        for pt, ps in zip(ev.peak_times, ev.peak_strength):
            if ps < DRUM_ONSET_STRONG + 0.35:
                continue
            if len(ht) and float(np.min(np.abs(ht - pt))) <= 0.06:
                continue
            # locate nearest bar by beat coordinate
            beat = _sec_to_beat(beats_arr, pt)
            # find bar containing beat
            bi = 0
            acc = 0.0
            for j, b in enumerate(bars):
                nb = len(b.beats)
                if acc <= beat < acc + nb:
                    bi = j
                    break
                acc += nb
            key_dup = (bi, round(pt / 0.25))
            if key_dup in seen_bars:
                continue
            seen_bars.add(key_dup)
            session.add_review(
                "drums", "onset-missing-hit", beat, current="no hit",
                candidates=["inspect stem attack (kick/snare/hi-hat family from band flux)"],
                reason=f"strong drum-stem onset (strength {ps:.2f}) with no transcribed hit within 60 ms",
                evidence={"onset_strength": round(ps, 3), "score": round(ps, 3)},
                severity="medium" if ps < 1.5 else "high")
        # weak hits still present
        for bi, bar in enumerate(bars):
            base = _bar_start_beat(bars, bi)
            for bei, beat in enumerate(bar.beats):
                for slot in beat.slots:
                    t = beat.start + (slot / max(1, beat.subdiv)) * (beat.end - beat.start)
                    for key, vel in beat.slots[slot].items():
                        e = ev.evidence(key, t)
                        if e < 0.18:
                            session.add_review(
                                "drums", "weak-hit", base + bei + slot / max(1, beat.subdiv), current=key,
                                candidates=["keep", "delete"],
                                reason=f"hit has very weak band onset evidence ({e:.2f})",
                                evidence={"evidence": round(e, 3), "velocity": vel, "score": round(0.18 - e, 3)},
                                severity="medium")

    if session is not None:
        session.set_report("drums", stats)
    return bars, stats


def rest_plain(cell: dict) -> dict:
    return {str(k): int(v) for k, v in cell.items()}
