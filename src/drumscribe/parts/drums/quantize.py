"""Snap hits onto the beat grid, choosing a subdivision per beat.

A beat is split into `subdiv` equal slots. Straight 16ths (4) are preferred; triplets
(3, 6) and 32nds (8) are used only when they explain the hit times clearly better.
"""

from dataclasses import dataclass, field

import numpy as np

from .events import Transcription
from ...core.grid import bar_phase, fit_constant_grid

# Cost added per subdivision choice; lower = preferred.
SUBDIV_PENALTY = {1: 0.0, 2: 0.001, 4: 0.003, 3: 0.006, 8: 0.012, 6: 0.012}
# Shortest allowed slot (seconds): at fast tempos 32nds / sextuplets are almost always detection jitter.
MIN_SLOT = 0.06


@dataclass
class Beat:
    start: float
    end: float
    subdiv: int = 1
    # slot index -> {inst: velocity}
    slots: dict[int, dict[str, int]] = field(default_factory=dict)


@dataclass
class Bar:
    beats: list[Beat]


def smooth_grid(beats: list[float], half_window: int = 8) -> list[float]:
    """Denoise tracker beats (quantized to its 20 ms frames) with a local linear fit.

    Beats are first indexed against the median period so a missed beat leaves a gap in the
    index rather than bending the fit; the gap is then filled by the fit itself.
    """
    t = np.asarray(beats)
    period = float(np.median(np.diff(t)))
    k = np.concatenate([[0], np.cumsum(np.maximum(1, np.round(np.diff(t) / period)))]).astype(int)
    out = []
    for kk in range(k[-1] + 1):
        # Nearest beats by index (not a fixed index range: tracker gaps can exceed the window).
        m = np.argsort(np.abs(k - kk), kind="stable")[: 2 * half_window + 1]
        slope, icpt = np.polyfit(k[m], t[m], 1)
        out.append(float(slope * kk + icpt))
    return out


def _extend_grid(beats: list[float], t_min: float, t_max: float) -> list[float]:
    """Extrapolate the beat grid so it covers [t_min, t_max]."""
    beats = list(beats)
    period = float(np.median(np.diff(beats)))
    while beats[0] > t_min + 1e-6:
        beats.insert(0, beats[0] - period)
    while beats[-1] <= t_max:
        beats.append(beats[-1] + period)
    return beats


def _best_subdiv(fracs: list[float], beat_len: float) -> int:
    if not fracs:
        return 1
    f = np.asarray(fracs)
    allowed = [s for s in SUBDIV_PENALTY if beat_len / s >= MIN_SLOT]

    def cost(s: int) -> float:
        err = np.abs(f * s - np.round(f * s)) / s
        return float(np.sum(err**2)) + SUBDIV_PENALTY[s]

    return min(allowed, key=cost)


def quantize(tr: Transcription, beats_per_bar: int = 4, *, grid_mode: str = "auto", phase: int | None = None) -> list[Bar]:
    """Bars of drum notes. `phase` (the first bar line's beat index) comes from the song's tempo map when given, so
    the drum bars line up with the map's bars (tempo.py); otherwise it is voted on this grid."""
    if not tr.hits:
        return []
    if grid_mode not in ("auto", "tracked", "constant"):
        raise ValueError("grid_mode must be auto, tracked, or constant")
    if beats_per_bar < 1:
        raise ValueError("beats_per_bar must be positive")
    if len(tr.beats) < 2 or not np.all(np.isfinite(tr.beats)) or np.any(np.diff(tr.beats) <= 0):
        raise ValueError("at least two finite, strictly increasing beat times are required")
    fit = fit_constant_grid(tr) if grid_mode != "tracked" else None
    if grid_mode == "constant" and fit is None:
        raise ValueError("not enough kick/snare evidence to fit a constant grid")
    end = max(h.time for h in tr.hits)
    if fit is not None and (fit.accepted or grid_mode == "constant"):
        first = int(np.floor((min(0.0, min(h.time for h in tr.hits)) - fit.offset) / fit.period))
        last = int(np.floor((end - fit.offset) / fit.period)) + 2
        grid = (fit.offset + np.arange(first, last + 1) * fit.period).tolist()
    else:
        grid = _extend_grid(smooth_grid(tr.beats), min(0.0, min(h.time for h in tr.hits)), end)
    # A final extra beat lets a late onset round forward without moving it back.
    if grid[-1] - end < (grid[-1] - grid[-2]) / 2:
        grid.append(grid[-1] + grid[-1] - grid[-2])
    n = len(grid) - 1
    beats = [Beat(grid[i], grid[i + 1]) for i in range(n)]

    # Assign hits to beats; a hit just before a beat (e.g. 0.97) may round into the next one,
    # so pick the subdivision on fractional positions first, then place.
    per_beat: list[list[tuple[float, str, int]]] = [[] for _ in range(n)]
    idx = np.searchsorted(grid, [h.time for h in tr.hits], side="right") - 1
    for h, i in zip(tr.hits, idx):
        i = int(np.clip(i, 0, n - 1))
        b = beats[i]
        per_beat[i].append(((h.time - b.start) / (b.end - b.start), h.key, h.velocity))

    for i, b in enumerate(beats):
        b.subdiv = _best_subdiv([f for f, _, _ in per_beat[i]], b.end - b.start)
    for i, b in enumerate(beats):
        for frac, inst, vel in per_beat[i]:
            k = int(round(frac * b.subdiv))
            if k < b.subdiv:
                target, slot = b, k
            elif i + 1 < n:
                target, slot = beats[i + 1], 0  # rounds onto the next downbeat-of-beat
            else:
                target, slot = b, b.subdiv - 1
            cell = target.slots.setdefault(slot, {})
            cell[inst] = max(cell.get(inst, 0), vel)

    # Keep fixed meter, but count beats on the repaired absolute grid.
    if phase is None:
        phase = bar_phase(grid[:-1], tr.downbeats, beats_per_bar)
    starts = ([0] if phase else []) + list(range(phase, n, beats_per_bar)) + [n]
    return [Bar(beats[a:b]) for a, b in zip(starts, starts[1:]) if b > a]
