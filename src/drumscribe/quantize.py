"""Snap hits onto the beat grid, choosing a subdivision per beat.

A beat is split into `subdiv` equal slots. Straight 16ths (4) are preferred; triplets
(3, 6) and 32nds (8) are used only when they explain the hit times clearly better.
"""

from dataclasses import dataclass, field

import numpy as np

from .events import Transcription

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
    while beats[0] - period >= t_min - 1e-6:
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


def quantize(tr: Transcription, beats_per_bar: int = 4) -> list[Bar]:
    if not tr.hits:
        return []
    # Grid starts at t=0 so bar numbers match the song (silent intro bars included).
    grid = _extend_grid(smooth_grid(tr.beats), 0.0, tr.hits[-1].time)
    n = len(grid) - 1
    beats = [Beat(grid[i], grid[i + 1]) for i in range(n)]

    # Assign hits to beats; a hit just before a beat (e.g. 0.97) may round into the next one,
    # so pick the subdivision on fractional positions first, then place.
    per_beat: list[list[tuple[float, str, int]]] = [[] for _ in range(n)]
    idx = np.searchsorted(grid, [h.time for h in tr.hits], side="right") - 1
    for h, i in zip(tr.hits, idx):
        i = int(np.clip(i, 0, n - 1))
        b = beats[i]
        per_beat[i].append(((h.time - b.start) / (b.end - b.start), h.inst, h.velocity))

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

    # Fixed meter; the bar phase is a majority vote over detected downbeats, since per-bar
    # downbeat detections are too noisy to trust individually.
    db_idx = [int(np.argmin(np.abs(np.asarray(grid[:-1]) - d))) for d in tr.downbeats]
    phase = int(np.bincount(np.asarray(db_idx) % beats_per_bar, minlength=beats_per_bar).argmax()) if db_idx else 0
    starts = ([0] if phase else []) + list(range(phase, n, beats_per_bar)) + [n]
    return [Bar(beats[a:b]) for a, b in zip(starts, starts[1:]) if b > a]
