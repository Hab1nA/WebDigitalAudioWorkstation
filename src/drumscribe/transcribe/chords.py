"""Transcription: a beat-synchronous chord chart (chroma templates + Viterbi).

The default backend is BTC (via ``btc.py``) followed by ``align_btc()``: BTC's 170-class labels are aligned to
the beat grid using harmonic-stem chroma evidence and metrical change penalties. The dependency-free chroma
template + Viterbi ``detect()`` remains the fallback, and ``snap()`` provides a plain grid snap.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, asdict
from pathlib import Path

import librosa
import numpy as np

from .notation import MidiNote
from .tempo import TempoResult

ROOTS = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
ROOTS_FLAT = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
QUALITIES = [
    ("maj", [0, 4, 7], ""),
    ("min", [0, 3, 7], "m"),
    ("7", [0, 4, 7, 10], "7"),
    ("maj7", [0, 4, 7, 11], "maj7"),
    ("min7", [0, 3, 7, 10], "m7"),
    ("dim", [0, 3, 6], "dim"),
    ("sus4", [0, 5, 7], "sus4"),
]
N_STATE = len(ROOTS) * len(QUALITIES) + 1  # last state: no chord


@dataclass
class Chord:
    start_beat: float
    end_beat: float
    start: float
    end: float
    symbol: str
    root: int | None
    quality: str | None
    confidence: float

    def to_dict(self) -> dict:
        return asdict(self)


def _templates(flat: bool = False) -> tuple[np.ndarray, list[str], list[tuple[int, str] | None]]:
    rows, names, meta = [], [], []
    for root in range(12):
        for quality, intervals, suffix in QUALITIES:
            v = np.zeros(12, np.float32)
            for i in intervals:
                v[(root + i) % 12] = 1.0
            v /= np.linalg.norm(v)
            rows.append(v)
            names.append((ROOTS_FLAT if flat else ROOTS)[root] + suffix)
            meta.append((root, quality))
    rows.append(np.full(12, 1 / np.sqrt(12), np.float32))
    names.append("N")
    meta.append(None)
    return np.stack(rows), names, meta


def _beat_chroma(path: Path, tempo: TempoResult) -> np.ndarray:
    """(12, n_beats) chroma, one column per beat interval in `tempo.beats` coordinates.

    Column i belongs to [tempo.beats[i], tempo.beats[i+1]] clipped to the audio. Building columns
    directly (instead of librosa.util.sync on a filtered beat list) keeps column i aligned with beat
    index i when the tempo grid starts with a negative-time pickup beat.
    """
    y, sr = librosa.load(path, sr=22050, mono=True)
    chroma = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=512)
    beats = np.asarray(tempo.beats, float)
    n = max(1, len(beats) - 1)
    if len(beats) < 2 or chroma.shape[1] == 0:
        return np.zeros((12, n), np.float32)
    times = librosa.times_like(chroma, sr=sr, hop_length=512)
    audio_end = float(times[-1])
    out = np.zeros((12, n), np.float32)
    for i in range(min(n, len(beats) - 1)):
        if beats[i] >= audio_end or beats[i + 1] <= 0:
            continue
        t0 = max(0.0, float(beats[i]))
        t1 = min(audio_end, float(beats[i + 1]))
        a = int(np.searchsorted(times, t0))
        b = int(np.searchsorted(times, t1))
        if b <= a:
            a = min(len(times) - 1, max(0, a))
            out[:, i] = chroma[:, a]
        else:
            out[:, i] = np.median(chroma[:, a:b], axis=1)
    norm = np.linalg.norm(out, axis=0, keepdims=True)
    return (out / np.maximum(norm, 1e-6)).astype(np.float32)


def _bass_prior(chroma: np.ndarray, notes: list) -> np.ndarray:
    """Boost the root (and a little the fifth) where the bass plays; notes carry start_beat/duration_beats."""
    out = chroma.copy()
    for i in range(out.shape[1]):
        roots = []
        for n in notes:
            s = getattr(n, "start_beat", None)
            d = getattr(n, "duration_beats", None)
            if s is None or d is None:
                continue
            if s - 1e-6 <= i < s + d - 1e-6:
                roots.append(int(getattr(n, "pitch", 60)) % 12)
        for r in roots:
            out[r, i] += 0.18
            out[(r + 7) % 12, i] += 0.05
    return out


def _viterbi(scores: np.ndarray) -> list[int]:
    n, m = scores.shape
    log_emit = np.log(np.clip(scores, 1e-4, None))
    log_trans = np.full((m, m), -0.35, np.float32)
    np.fill_diagonal(log_trans, 0.0)
    log_trans[-1, :] = -0.30
    log_trans[:, -1] = -0.30
    # root distance (pitch-class, not circle of fifths) for chord-to-chord moves
    for a in range(m - 1):
        ra = a // len(QUALITIES)
        for b in range(m - 1):
            rb = b // len(QUALITIES)
            d = abs(ra - rb)
            d = min(d, 12 - d)
            log_trans[a, b] -= 0.02 * d
    dp = np.full((n, m), -1e9, np.float32)
    back = np.zeros((n, m), np.int32)
    dp[0] = log_emit[0] - 0.05
    dp[0, -1] -= 0.15
    for i in range(1, n):
        for s in range(m):
            prev = dp[i - 1] + log_trans[:, s]
            k = int(np.argmax(prev))
            dp[i, s] = prev[k] + log_emit[i, s]
            back[i, s] = k
    states = [0] * n
    states[-1] = int(np.argmax(dp[-1]))
    for i in range(n - 1, 0, -1):
        states[i - 1] = int(back[i, states[i]])
    return states


def detect(mix_wav: Path, tempo: TempoResult, bass_notes: list | None = None, *, flat: bool = False) -> list[Chord]:
    chroma = _beat_chroma(mix_wav, tempo)
    if bass_notes:
        chroma = _bass_prior(chroma, bass_notes)
    templates, names, meta = _templates(flat)
    scores = chroma.T @ templates.T
    scores[:, -1] = 0.22  # no-chord state: a weak floor, not a default
    states = _viterbi(scores)
    chords: list[Chord] = []
    i = 0
    while i < len(states):
        j = i + 1
        while j < len(states) and states[j] == states[i]:
            j += 1
        s = states[i]
        t0, t1 = tempo.beats[i], tempo.beats[min(j, len(tempo.beats) - 1)]
        info = meta[s]
        conf = float(np.mean(scores[i:j, s])) if j > i else float(scores[i, s])
        if info is None:
            symbol, root, quality = "N", None, None
        else:
            symbol, (root, quality) = names[s], info
        chords.append(Chord(start_beat=float(i), end_beat=float(j), start=float(t0), end=float(t1),
                            symbol=symbol, root=root, quality=quality, confidence=round(conf, 3)))
        i = j
    return chords


def snap(chords: list[Chord], tempo: TempoResult, grid: float = 0.5) -> list[Chord]:
    """Snap chord boundaries to a musical grid (half-beat by default) and merge equal neighbours."""
    if not chords:
        return chords
    end_limit = max(0.0, float(len(tempo.beats) - 1))
    def bt(x: float) -> float:
        i = int(max(0, min(len(tempo.beats) - 2, int(x))))
        return float(tempo.beats[i] + (x - i) * (tempo.beats[i + 1] - tempo.beats[i]))
    out: list[Chord] = []
    for c in chords:
        s = round(c.start_beat / grid) * grid
        e = round(c.end_beat / grid) * grid
        s = max(0.0, min(s, end_limit))
        e = min(end_limit, max(s + min(grid, max(0.0, end_limit - s)), e))
        if out and out[-1].symbol == c.symbol and s <= out[-1].end_beat + 1e-6:
            out[-1].end_beat = max(out[-1].end_beat, e)
            out[-1].end = bt(out[-1].end_beat)
            continue
        out.append(Chord(start_beat=float(s), end_beat=float(e), start=bt(s), end=bt(e),
                         symbol=c.symbol, root=c.root, quality=c.quality, confidence=c.confidence))
    return out


QUALITY_INDEX = {q: i for i, (q, _, _) in enumerate(QUALITIES)}


def align_btc(chords: list[Chord], tempo: TempoResult, harmonic_paths: list[Path] | None = None, *,
              flat: bool = False, step: float = 1 / 12, chroma_weight: float = 0.8,
              btc_weight: float = 0.25, change_penalty: float = 0.5) -> list[Chord]:
    """Re-time a raw BTC chord sequence on the song's beat grid with harmonic-chroma evidence.

    BTC emits one label per 92.6 ms frame, so a chord change on a beat can land a frame or two late;
    rounding raw frame times then puts many changes off the beat. Here the raw BTC sequence is a
    strong label prior, while chroma from the harmonic stems (guitar + piano + other, no bass pedal)
    supplies the boundary evidence. A Viterbi pass uses a 1/12-beat grid (covers 16th = 3/12,
    triplet 8th = 4/12, 8th = 6/12, sextuplet = 2/12) with metrical change penalties (bar line < beat
    < half beat < 16th/triplet < other); an off-grid/triplet change therefore happens only when both
    BTC and chroma clearly support it. N is energy-gated so sparse quiet passages do not invent chords.
    """
    if not chords:
        return chords
    beats = np.asarray(tempo.beats, float)
    if len(beats) < 2:
        return chords
    step = max(1 / 12, float(step))
    end_limit = max(0.0, float(len(beats) - 1))

    def beat2sec(x: float) -> float:
        if x < 0:
            return float(beats[0] + x * (beats[1] - beats[0]))
        if x >= len(beats) - 1:
            return float(beats[-1] + (x - (len(beats) - 1)) * (beats[-1] - beats[-2]))
        j = int(np.floor(x))
        return float(beats[j] + (x - j) * (beats[j + 1] - beats[j]))

    bar_starts: set[float] = set()
    acc = 0.0
    for bar in tempo.bars:
        bar_starts.add(round(acc, 4))
        acc += len(bar.get("beats", []))

    # Harmonic accompaniment chroma. Bass is deliberately excluded: it often pedals across a chord
    # change and makes the chroma look like the old chord for several beats.
    paths = [Path(x) for x in (harmonic_paths or []) if x and Path(x).exists()]
    if not paths:
        return snap(chords, tempo, grid=step)
    harm = None
    for path in paths:
        try:
            y, sr = librosa.load(path, sr=22050, mono=True)
        except Exception:
            continue
        harm = y if harm is None else harm[:min(len(harm), len(y))] + y[:min(len(harm), len(y))]
    if harm is None or len(harm) == 0:
        return snap(chords, tempo, grid=step)
    hop = 512
    chroma = librosa.feature.chroma_cqt(y=harm, sr=22050, hop_length=hop,
                                        fmin=librosa.note_to_hz("C2"), bins_per_octave=36)
    times = librosa.times_like(chroma, sr=22050, hop_length=hop)
    chroma = chroma / (np.linalg.norm(chroma, axis=0, keepdims=True) + 1e-9)
    rms = librosa.feature.rms(y=harm, frame_length=1024, hop_length=hop)[0]

    templates, names, meta = _templates(False)
    n_states = len(names)
    nst = n_states - 1
    n_cells = max(1, int(np.ceil((len(beats) - 1) / step)))

    def state_of(c: Chord) -> int:
        if c.root is None or c.quality is None:
            return nst
        qi = QUALITY_INDEX.get(c.quality)
        if qi is None:
            return nst
        return int(c.root) * len(QUALITIES) + qi

    rows: list[tuple[float, float, int]] = []
    for c in chords:
        s0, s1 = float(c.start_beat), float(c.end_beat)
        if s1 <= s0:
            continue
        rows.append((s0, s1, state_of(c)))
    if not rows:
        return snap(chords, tempo, grid=step)

    btc_state = np.full(n_cells, nst, np.int32)
    for k in range(n_cells):
        b0, b1 = k * step, (k + 1) * step
        best, best_ov = None, 0.0
        for a, b, idx in rows:
            ov = min(b, b1) - max(a, b0)
            if ov > best_ov:
                best_ov, best = ov, idx
        if best is not None:
            btc_state[k] = best

    em = np.zeros((n_cells, n_states), np.float32)
    energy = np.zeros(n_cells, np.float32)
    sims = np.zeros((n_cells, n_states), np.float32)
    for k in range(n_cells):
        b0, b1 = k * step, (k + 1) * step
        if b1 <= 0 or b0 >= len(beats) - 1:
            continue
        t0 = max(0.0, beat2sec(max(0.0, b0)))
        t1 = min(float(times[-1]), beat2sec(min(b1, float(len(beats) - 1))))
        i0 = int(np.searchsorted(times, t0))
        i1 = int(np.searchsorted(times, t1))
        if i1 <= i0:
            i1 = min(len(times), i0 + 1)
        i0 = max(0, min(i0, len(times) - 1))
        i1 = max(i0 + 1, min(i1, len(times)))
        c = np.median(chroma[:, i0:i1], axis=1)
        n = np.linalg.norm(c)
        if n > 1e-6:
            sim = templates @ (c / n)
            em[k] = sim
            sims[k] = sim
        energy[k] = float(np.median(rms[i0:i1])) if i1 > i0 else 0.0
    em[:, nst] = 0.0
    active = energy[energy > 0]
    e_hi = float(np.percentile(active, 75)) if len(active) else 1.0

    score = chroma_weight * em
    for k in range(n_cells):
        score[k, btc_state[k]] += btc_weight
        # N gets a real floor in music, and wins in silence / near-silent cells.
        score[k, nst] = 0.45 if energy[k] <= 0.20 * e_hi else 0.12
        if btc_state[k] == nst:
            score[k, nst] += btc_weight

    def penalty(k: int) -> float:
        b = k * step
        frac = b - np.floor(b + 1e-9)
        if frac < 1e-6 or frac > 1 - 1e-6:
            return change_penalty * (0.5 if int(round(b)) in bar_starts else 0.85)
        if abs(frac - 0.5) < 1e-6:
            return change_penalty * 1.5
        if abs(frac * 4 - round(frac * 4)) < 1e-6 or abs(frac * 3 - round(frac * 3)) < 1e-6:
            return change_penalty * 2.2
        return change_penalty * 3.0

    dp = np.zeros((n_cells, n_states), np.float32)
    back = np.zeros((n_cells, n_states), np.int32)
    dp[0] = score[0]
    for k in range(1, n_cells):
        prev = dp[k - 1]
        bp = int(np.argmax(prev))
        bv = float(prev[bp])
        pen = penalty(k)
        stay = prev >= bv - pen
        dp[k] = np.where(stay, prev, bv - pen) + score[k]
        back[k] = np.where(stay, np.arange(n_states), bp)
    states = np.zeros(n_cells, np.int32)
    states[-1] = int(np.argmax(dp[-1]))
    for k in range(n_cells - 1, 0, -1):
        states[k - 1] = back[k, states[k]]

    out: list[Chord] = []
    k = 0
    while k < n_cells:
        j = k + 1
        while j < n_cells and states[j] == states[k]:
            j += 1
        a = max(0.0, k * step)
        b = min(end_limit, j * step)
        if b > a + 1e-9:
            st = int(states[k])
            info = meta[st]
            if info is None:
                symbol, root, quality = "N", None, None
                conf = 0.0
            else:
                root, quality = info
                suffix = next((suf for q, _, suf in QUALITIES if q == quality), "")
                symbol = (ROOTS_FLAT if flat else ROOTS)[root] + suffix
                conf = float(np.mean(sims[k:j, st])) if j > k else 0.0
            if out and out[-1].symbol == symbol and abs(out[-1].end_beat - a) < 1e-6:
                out[-1].end_beat = b
                out[-1].end = beat2sec(b)
            else:
                out.append(Chord(start_beat=float(a), end_beat=float(b), start=beat2sec(a), end=beat2sec(b),
                                 symbol=symbol, root=root, quality=quality,
                                 confidence=round(conf, 3)))
        k = j
    return out or snap(chords, tempo, grid=step)


def to_midi_notes(chords: list[Chord]) -> list[MidiNote]:
    """Block triads/sevenths at the chord track's octave (C3 = 48)."""
    out: list[MidiNote] = []
    for c in chords:
        if c.root is None or c.end_beat <= c.start_beat:
            continue
        intervals = next((iv for q, iv, _ in QUALITIES if q == c.quality), [0, 4, 7])
        dur = max(1 / 12, c.end_beat - c.start_beat)
        for k, iv in enumerate(intervals):
            out.append(MidiNote(start_beat=c.start_beat, duration_beats=dur, pitch=48 + c.root + iv,
                                velocity=64 if k == 0 else 56, channel=0))
    return out


def chart(chords: list[Chord], bars: list[dict]) -> str:
    lines = ["| 小节 | 拍 | 时间 | 和弦 |", "|---:|---:|---:|---|"]
    cum = [0]
    for b in bars:
        cum.append(cum[-1] + len(b.get("beats", [])))
    for c in chords:
        bar = 0
        for k in range(len(bars)):
            if cum[k] - 1e-6 <= c.start_beat < cum[k + 1] - 1e-6:
                bar = k
                break
        else:
            bar = max(0, len(bars) - 1)
        beat = c.start_beat - cum[bar]
        lines.append(f"| {bar + 1} | {beat + 1:.2f} | {c.start:.2f}s | {c.symbol} |")
    return "\n".join(lines)


def write_json(chords: list[Chord], path: Path) -> None:
    path.write_text(json.dumps([c.to_dict() for c in chords], ensure_ascii=False, indent=1), encoding="utf-8")
