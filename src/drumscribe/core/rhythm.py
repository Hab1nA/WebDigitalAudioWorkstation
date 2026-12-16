"""Adaptive rhythmic subdivision selection shared by drum and pitched-part quantisation.

A beat can be split on straight grids (quarter / 8th / 16th / 32nd) or ternary grids
(triplet / sextuplet). Each beat is scored against these subdivisions by onset-time
residual, then a Viterbi pass picks one subdivision per beat while smoothing isolated
jitter flips. The pitched-part helper treats empty beats as weak evidence so a sparse
bass/vocal line keeps the subdivision of its neighbours instead of collapsing to 1.
"""

from __future__ import annotations

import numpy as np

# Cost added per subdivision choice; lower = preferred. Sextuplets get a slightly lower cost than
# 32nds: they are the notation for 16th-note swing and sextuplet fills, and are commonly confused with
# 32nd grids under detector jitter if penalised equally.
SUBDIV_PENALTY = {1: 0.0, 2: 0.001, 4: 0.003, 3: 0.006, 8: 0.012, 6: 0.009}
# Shortest allowed slot (seconds): at fast tempos 32nds / sextuplets are almost always detection jitter.
MIN_SLOT = 0.03
BINARY_SUBDIVS = {1, 2, 4, 8}
TERNARY_SUBDIVS = {3, 6}


def beat_costs(fracs: list[float], beat_len: float, *,
               allowed: tuple[int, ...] | None = None,
               min_slot: float = MIN_SLOT) -> dict[int, float]:
    """Emission cost of each subdivision for one beat (sum of squared residual in beats + prior)."""
    uniq = sorted({round(float(f), 6) for f in fracs})
    if not uniq:
        return {}
    f = np.asarray(uniq, float)
    out: dict[int, float] = {}
    for s, penalty in SUBDIV_PENALTY.items():
        if allowed is not None and s not in allowed:
            continue
        if beat_len / s < min_slot:
            continue
        err = np.abs(f * s - np.round(f * s)) / s
        out[s] = float(np.sum(err ** 2)) + penalty
    return out


def decode_subdivs(costs: list[dict[int, float]], *, cross: float = 0.002,
                   same_family: float = 0.0005) -> list[int]:
    """Viterbi over beats: choose a subdivision per beat, smoothing isolated jitter flips while still
    allowing a local triplet / sextuplet fill to switch the grid family for a beat or two."""
    if not costs:
        return []
    states = [sorted(c.keys()) if c else [1] for c in costs]
    dp: list[list[float]] = []
    back: list[list[int]] = []
    for i, st in enumerate(states):
        row: list[float] = []
        bk: list[int] = []
        for s in st:
            em = costs[i].get(s, 0.0) if costs[i] else (0.0 if s == 1 else 1e6)
            if i == 0:
                row.append(em)
                bk.append(-1)
                continue
            best, bj = 1e9, 0
            for j, prev in enumerate(states[i - 1]):
                if not costs[i] or not costs[i - 1]:
                    tr = 0.0
                elif prev == s:
                    tr = 0.0
                elif ((prev in BINARY_SUBDIVS and s in BINARY_SUBDIVS)
                      or (prev in TERNARY_SUBDIVS and s in TERNARY_SUBDIVS)):
                    tr = same_family
                else:
                    tr = cross
                v = dp[i - 1][j] + em + tr
                if v < best:
                    best, bj = v, j
            row.append(best)
            bk.append(bj)
        dp.append(row)
        back.append(bk)
    idx = [0] * len(states)
    idx[-1] = int(np.argmin(dp[-1]))
    for i in range(len(states) - 1, 0, -1):
        idx[i - 1] = back[i][idx[i]]
    return [states[i][idx[i]] for i in range(len(states))]


def assign_subdivs(fracs_by_beat: list[list[float]], beat_lens: list[float], *,
                   allowed: tuple[int, ...] = (4, 3, 6, 8),
                   empty_weight: float = 0.5,
                   min_slot: float = MIN_SLOT) -> list[int]:
    """Per-beat subdivision for a pitched part (bass / vocal).

    `allowed` contains the grids that refine a 16th grid: 4 (16th), 8 (32nd), 3 (triplet 8th),
    6 (sextuplet 16th). A beat with only one onset cannot distinguish a finer grid from a
    performance/tracker phase offset, so 3 requires >=2 onsets in the beat and 6/8 require >=3.
    A single-onset beat next to a ternary beat adopts the neighbour's ternary grid when that grid
    explains the onset clearly better (covers quarter-note triplets spanning beats). Empty beats
    inherit the previous subdivision so rests inside a passage keep a coherent grid.
    """
    n = len(fracs_by_beat)
    states: list[int | None] = [None] * n
    uniqs: list[list[float]] = []
    avail_all: list[tuple[int, ...]] = []
    for i, (fracs, blen) in enumerate(zip(fracs_by_beat, beat_lens)):
        uniq = sorted({round(float(f), 6) for f in fracs})
        uniqs.append(uniq)
        avail = tuple(s for s in allowed if blen / s >= min_slot) or (
            max(1, min(allowed)),)
        avail_all.append(avail)
        if not uniq:
            continue
        elig = tuple(s for s in avail
                     if (s == 4)
                     or (s == 3 and len(uniq) >= 2)
                     or (s in (6, 8) and len(uniq) >= 3))
        if 4 not in elig:
            elig = tuple(sorted(set(elig) | {4}))
        c = beat_costs(uniq, blen, allowed=elig, min_slot=min_slot)
        if not c:
            states[i] = 4
            continue
        states[i] = min(elig, key=lambda s: (c.get(s, 1e9), 0 if s == 4 else 1, s))

    # Extend a ternary grid to an adjacent single-onset beat when the onset fits it clearly better.
    for i in range(n):
        if states[i] != 4 or len(uniqs[i]) != 1:
            continue
        neigh = [states[j] for j in (i - 1, i + 1) if 0 <= j < n and states[j] in (3, 6)]
        if not neigh:
            continue
        s = neigh[0]
        c = beat_costs(uniqs[i], beat_lens[i], allowed=(4, s), min_slot=min_slot)
        if s in c and 4 in c and c[s] < c[4] - 0.0005:
            states[i] = s

    # Empty beats default to the 16th grid. A one-beat empty gap inside a ternary run stays ternary.
    out: list[int] = [states[i] if states[i] is not None else 4 for i in range(n)]
    marked = [i for i in range(n) if states[i] is not None]
    for a, b in zip(marked, marked[1:]):
        if b - a == 2 and states[a] == states[b] and states[a] in (3, 6):
            out[a + 1] = states[a]
    return out
