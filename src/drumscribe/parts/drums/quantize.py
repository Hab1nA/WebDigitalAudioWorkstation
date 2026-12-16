"""Snap hits onto the beat grid, choosing a subdivision per beat.

A beat is split into `subdiv` equal slots. Straight 16ths (4) are preferred; triplets
(3, 6) and 32nds (8) are used only when they explain the hit times clearly better.
"""

from dataclasses import dataclass, field

import numpy as np

from .events import Transcription
from ...core.grid import _extend_grid, bar_phase, fit_constant_grid, smooth_grid  # noqa: F401
from ...core.rhythm import (  # noqa: F401 - re-exported for experiments and tests
    BINARY_SUBDIVS, MIN_SLOT, SUBDIV_PENALTY, TERNARY_SUBDIVS, beat_costs, decode_subdivs,
)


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
    costs = _beat_costs(fracs, beat_len)
    return min(costs, key=costs.get) if costs else 1


def _beat_costs(fracs: list[float], beat_len: float) -> dict[int, float]:
    """Emission cost of each subdivision for one beat (sum of squared residual in beats + prior)."""
    return beat_costs(fracs, beat_len)


def _decode_subdivs(costs: list[dict[int, float]], *, cross: float = 0.002,
                    same_family: float = 0.0005) -> list[int]:
    return decode_subdivs(costs, cross=cross, same_family=same_family)


def quantize(tr: Transcription, beats_per_bar: int = 4, *, grid_mode: str = "auto", phase: int | None = None,
             grid_hits: list | None = None, stats: dict | None = None) -> list[Bar]:
    """Bars of drum notes. `phase` (the first bar line's beat index) comes from the song's tempo map when given, so
    the drum bars line up with the map's bars (tempo.py); otherwise it is voted on this grid. `grid_hits`: the hits
    the constant grid is fitted on (default: the transcription's own; the viewer passes the detector's, so every
    version of a song gets the same grid).

    Rhythm handling: each beat is scored against quarter / 8th / 16th / 32nd and triplet / sextuplet
    grids, then decoded with a Viterbi pass so a shuffle or triplet passage keeps one subdivision while
    dotted straight rhythms do not flip to triplets because of one jittery onset. A hit within 8% of a
    beat from the beat boundary is assigned to the beat line (slot 0) before scoring, which is what
    detector frames jittering across a beat boundary actually mean; without this the previous beat
    gets a phantom near-1.0 onset and can pick the wrong grid.
    """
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

    # Assign every hit to (beat, fractional position). Normalise hits that sit within a small tolerance
    # of a beat boundary onto slot 0 of the nearest beat instead of leaving a near-1.0 ghost in the
    # previous beat; this is the main fix for jittery triplets / sextuplets / shuffle.
    per_beat: list[list[tuple[float, str, int]]] = [[] for _ in range(n)]
    for h in tr.hits:
        i = int(np.clip(np.searchsorted(grid, h.time, side="right") - 1, 0, n - 1))
        frac = (h.time - beats[i].start) / (beats[i].end - beats[i].start)
        if frac >= 1.0 - 0.08 and i + 1 < n:
            target_i, target_frac = i + 1, 0.0
        else:
            target_i, target_frac = i, max(0.0, frac)
        per_beat[target_i].append((target_frac, h.key, h.velocity))

    costs = [_beat_costs([f for f, _, _ in per_beat[i]], beats[i].end - beats[i].start) for i in range(n)]
    subdivs = _decode_subdivs(costs)
    for i, b in enumerate(beats):
        b.subdiv = max(1, int(subdivs[i]))
    if stats is not None:
        stats.setdefault("resolved_collisions", 0)
        stats.setdefault("dropped_hits", 0)

    def _slots(entries, sd):
        out = []
        for frac, inst, _vel in entries:
            k = int(round(frac * sd))
            out.append((k, inst, frac))
        return out

    def _colliding(entries, sd):
        seen = {}
        for k, inst, frac in _slots(entries, sd):
            if k < 0 or k >= sd:
                continue
            key = (k, inst)
            if key in seen and abs(frac - seen[key]) >= MIN_SLOT:
                return True
            seen.setdefault(key, frac)
        return False

    # Two real close hits of the same drum (e.g. a flam/roll 50-60 ms apart) can round to the same
    # slot of a coarse 3- or 4-subdivision beat and one was silently dropped. If a finer allowed
    # subdivision (6 or 8) separates them, use it for that beat instead of losing the hit.
    for i, b in enumerate(beats):
        entries = per_beat[i]
        if len(entries) < 2 or not _colliding(entries, b.subdiv):
            continue
        for sd in (6, 8):
            if sd > b.subdiv and not _colliding(entries, sd):
                if stats is not None:
                    stats["resolved_collisions"] += 1
                b.subdiv = sd
                break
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
            if inst in cell and stats is not None:
                stats["dropped_hits"] += 1
            cell[inst] = max(cell.get(inst, 0), vel)

    # Keep fixed meter, but count beats on the repaired absolute grid.
    if phase is None:
        phase = bar_phase(grid[:-1], tr.downbeats, beats_per_bar)
    starts = ([0] if phase else []) + list(range(phase, n, beats_per_bar)) + [n]
    return [Bar(beats[a:b]) for a, b in zip(starts, starts[1:]) if b > a]
