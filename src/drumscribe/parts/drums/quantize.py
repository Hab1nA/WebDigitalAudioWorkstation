"""Snap hits onto the beat grid, choosing a subdivision per beat.

A beat is split into `subdiv` equal slots. Straight 16ths (4) are preferred; triplets
(3, 6) and 32nds (8) are used only when they explain the hit times clearly better.
"""

from dataclasses import dataclass, field

import numpy as np

from .events import Transcription
from ...core.grid import _extend_grid, bar_phase, fit_constant_grid, smooth_grid  # noqa: F401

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


def _best_subdiv(fracs: list[float], beat_len: float) -> int:
    if not fracs:
        return 1
    f = np.asarray(fracs)
    allowed = [s for s in SUBDIV_PENALTY if beat_len / s >= MIN_SLOT]

    def cost(s: int) -> float:
        err = np.abs(f * s - np.round(f * s)) / s
        return float(np.sum(err**2)) + SUBDIV_PENALTY[s]

    return min(allowed, key=cost)


def quantize(tr: Transcription, beats_per_bar: int = 4, *, grid_mode: str = "auto", phase: int | None = None,
             grid_hits: list | None = None) -> list[Bar]:
    """Bars of drum notes. `phase` (the first bar line's beat index) comes from the song's tempo map when given, so
    the drum bars line up with the map's bars (tempo.py); otherwise it is voted on this grid. `grid_hits`: the hits
    the constant grid is fitted on (default: the transcription's own; the viewer passes the detector's, so every
    version of a song gets the same grid)."""
    if not tr.hits:
        return []
    if grid_mode not in ("auto", "tracked", "constant"):
        raise ValueError("grid_mode must be auto, tracked, or constant")
    if beats_per_bar < 1:
        raise ValueError("beats_per_bar must be positive")
    if len(tr.beats) < 2 or not np.all(np.isfinite(tr.beats)) or np.any(np.diff(tr.beats) <= 0):
        raise ValueError("at least two finite, strictly increasing beat times are required")
    fitted = tr if grid_hits is None else Transcription(tr.audio, grid_hits, tr.beats, tr.downbeats)
    fit = fit_constant_grid(fitted) if grid_mode != "tracked" else None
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
