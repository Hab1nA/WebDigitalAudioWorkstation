"""The song's tempo map: beat times and bar lines over the whole song, shared by every part.

Practice features (bar ruler, loop snapping, metronome, the follow-along score) and the drum transcription all read
the same map, and it does not need drums:

    tracker beats (Beat This!, beats.json)  ->  tempo x2 / half, bar-line shift (the song's edit log, "grid" ops)
      -> a constant-tempo fit: from kick / snare onsets when the song has a drum transcription (grid.py, unchanged),
         else from the tracker beats themselves (fit_from_beats)
      -> or, when the tempo is not constant, the smoothed tracker beats
      -> bar lines every 4 beats, phase voted by the tracker's downbeats (grid.bar_phase)

With drums the beat grid is exactly the one quantize() builds for the drum notes, extended to the end of the audio;
the drum bars are a prefix of the map's bars.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ..parts.drums.events import Hit, Transcription
from .grid import GridFit, bar_phase, fit_constant_grid

BEATS_JSON = "beats.json"
BEATS_PER_BAR = 4  # default meter
METERS = (3, 4, 5, 7)  # auto-detected beats per bar; 2 is left out (a 4/4 song tracked in half bars would win it),
# 6 too (as likely the 3-beat pattern twice); any 2-7 can be set by hand
# Beat This! beats sit ~17 ms after the kick / snare grid (14 songs: 9-28 ms, median 17); without drums to fit the
# phase on, the tracker's grid is moved earlier by this much
TRACKER_LAG = 0.017


@dataclass
class TempoMap:
    beats: list[float] = field(default_factory=list)  # beat times, first at or before 0 (pickup), last after the end
    phase: int = 0  # index of the first bar line in beats (earlier beats form a pickup bar)
    beats_per_bar: int = BEATS_PER_BAR
    mode: str = "none"  # constant (drums) | constant-beats (tracker beats) | tracked | none
    reason: str = ""

    @property
    def bpm(self) -> float | None:
        return round(60 / float(np.median(np.diff(self.beats))), 1) if len(self.beats) > 1 else None

    def bar_bounds(self) -> list[tuple[int, int]]:
        """(first beat, one past the last beat) per bar; a pickup bar (beats before the first bar line) comes first."""
        n = len(self.beats) - 1
        if n < 1:
            return []
        starts = ([0] if self.phase else []) + list(range(self.phase, n, self.beats_per_bar)) + [n]
        return [(a, b) for a, b in zip(starts, starts[1:]) if b > a]

    def bar_list(self) -> list[dict]:
        """The viewer's bars: start, end and beat times."""
        return [{"start": self.beats[a], "end": self.beats[b], "beats": self.beats[a:b]} for a, b in self.bar_bounds()]


def save_beats(path: Path, beats: list[float], downbeats: list[float]) -> None:
    path.write_text(json.dumps({"beats": [round(b, 4) for b in beats], "downbeats": [round(d, 4) for d in downbeats]}), encoding="utf-8")


def load_beats(song_dir: Path, tr: Transcription | None = None) -> tuple[list[float], list[float]] | None:
    """Tracker beats of a song: beats.json (written right after beat tracking), else the drum transcription's copy
    (songs processed before beats.json existed)."""
    p = song_dir / BEATS_JSON
    if p.exists():
        d = json.loads(p.read_text(encoding="utf-8"))
        return d["beats"], d["downbeats"]
    if tr is not None:
        return tr.beats, tr.downbeats
    trs = sorted(p for p in song_dir.glob("transcription.*.json") if not p.name.startswith("transcription.revised"))
    if trs:
        d = json.loads(trs[0].read_text(encoding="utf-8"))
        return d["beats"], d["downbeats"]
    return None


def fit_from_beats(beats: list[float]) -> GridFit | None:
    """Constant tempo from the tracker beats alone (songs without drums). Same idea as grid.fit_constant_grid on
    quarter notes: scan the periodicity near the tracker's median tempo, refine with a robust linear fit, and accept
    only if most beats and every 15 s window sit on the grid.

    Checked on the 14 songs with drums: the tempo matches the drum fit within 0.01 % on all of them and all are
    accepted (coverage >= 0.76, worst window >= 0.33); with a linear tempo drift of 0.5-3 % added to the same beats,
    all 56 are rejected (coverage <= 0.71, worst window <= 0.08)."""
    t = np.asarray(beats, float)
    if len(t) < 16 or not np.all(np.isfinite(t)) or np.any(np.diff(t) <= 0) or t[-1] - t[0] < 16:
        return None
    period = float(np.median(np.diff(t)))
    freqs = np.arange(0.92 / period, 1.08 / period, 1 / ((t[-1] - t[0]) * 8))
    scores = np.array([abs(np.exp(2j * np.pi * f * t).mean()) for f in freqs])
    f = float(freqs[int(np.argmax(scores))])
    offset = 0.0
    for _ in range(5):
        offset = float(np.angle(np.exp(2j * np.pi * f * t).sum()) / (2 * np.pi * f))
        idx = np.round((t - offset) * f)
        keep = np.abs(t - (offset + idx / f)) < 0.04  # tracker beats are on 20 ms frames
        if keep.sum() < 8:
            return None
        step, offset = np.polyfit(idx[keep], t[keep], 1)
        f = 1 / step
    residual = t - (offset + np.round((t - offset) * f) / f)
    coherence = float(abs(np.exp(2j * np.pi * f * t).mean()))
    coverage = float(np.mean(np.abs(residual) < 0.035))
    windows = []
    for start in np.arange(t[0], t[-1], 15):
        r = residual[(t >= start) & (t < start + 15)]
        if len(r) >= 8:
            windows.append(float(np.mean(np.abs(r) < 0.035)) >= 0.25 and abs(float(np.median(r))) < 0.035)
    accepted = coherence >= 0.74 and coverage >= 0.74 and len(windows) >= 2 and all(windows)
    reason = "constant tempo from the beat tracker" if accepted else "tempo not constant; using tracker beats"
    return GridFit(float(1 / f), float(offset) - TRACKER_LAG, accepted, coherence, coverage, reason)


def meter_consistency(grid: list[float], downbeats: list[float], meters=METERS) -> dict[int, float]:
    """For each m: the largest share of downbeats whose beat index on the grid has the same remainder mod m."""
    g = np.asarray(grid)
    idx = np.asarray([int(np.argmin(np.abs(g - d))) for d in downbeats if len(g) and g[0] <= d <= g[-1]], int)
    if len(idx) < 8:
        return {}
    return {m: float(np.bincount(idx % m, minlength=m).max() / len(idx)) for m in meters}


def detect_meter(grid: list[float], downbeats: list[float]) -> int:
    """Beats per bar from the tracker's downbeats on the beat grid: the largest m in METERS that at least 70 % of the
    downbeats follow ("a downbeat every m beats"); if none does, 3 or 4, whichever beats chance by more; else 4.

    On the 14 songs (all 4/4): 4-beat consistency 0.81-1.00, 3 / 5 / 7 at chance (<= 0.36), all detected as 4.
    Synthetic downbeats every 3 or 4 beats of their grids, 20 % / 50 % moved to random beats: all detected right
    (experiments/tempo/meter.py). No real 3/4 song has been checked yet."""
    c = meter_consistency(grid, downbeats)
    if not c:
        return BEATS_PER_BAR
    for m in sorted(c, reverse=True):
        if c[m] >= 0.7:
            return m
    above = {m: (c[m] - 1 / m) / (1 - 1 / m) for m in (3, 4)}
    best = max(above, key=above.get)
    return best if above[best] > 0.2 else BEATS_PER_BAR


def build(beats: list[float], downbeats: list[float], hits: list[Hit], end: float, grid_mode: str = "auto",
          beats_per_bar: int | None = None) -> TempoMap:
    """The tempo map from (already x2 / half-adjusted) tracker beats, covering [min(0, first hit), end].
    beats_per_bar: the meter set by hand; None detects it (detect_meter)."""
    from .grid import _extend_grid, smooth_grid

    if len(beats) < 2 or not np.all(np.isfinite(beats)) or np.any(np.diff(beats) <= 0):
        return TempoMap(reason="no beats")
    drums = Transcription("", hits, beats, downbeats)
    start = min([0.0] + [h.time for h in hits])
    end = max([end] + [h.time for h in hits])
    fit = fit_constant_grid(drums) if hits and grid_mode != "tracked" else None
    mode = "constant"
    if fit is None and grid_mode != "tracked":
        fit, mode = fit_from_beats(beats), "constant-beats"
    if fit is not None and (fit.accepted or grid_mode == "constant"):
        # the same grid quantize() builds for the drums (first beat at or before `start`), carried on to `end`
        first = int(np.floor((start - fit.offset) / fit.period))
        last = int(np.floor((end - fit.offset) / fit.period)) + 2
        grid = (fit.offset + np.arange(first, last + 1) * fit.period).tolist()
        reason = fit.reason
    else:
        smoothed = smooth_grid(beats)
        if not hits:
            smoothed = [b - TRACKER_LAG for b in smoothed]
        grid = _extend_grid(smoothed, start, end)
        mode, reason = "tracked", fit.reason if fit else "tracker beats"
    bpb = beats_per_bar or detect_meter(grid, downbeats)
    return TempoMap(beats=grid, phase=bar_phase(grid[:-1], downbeats, bpb), mode=mode, reason=reason, beats_per_bar=bpb)
