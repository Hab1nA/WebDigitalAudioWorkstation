"""Automatic section boundaries on bars, scored against the imported scores' rehearsal marks.

Per bar features (features.py) -> self-similarity per feature -> checkerboard novelty -> boundaries picked by a
dynamic programme over bars that rewards novelty and prefers section lengths that are multiples of 4 bars.
The song's first mark (the start) is not scored. Hit = predicted boundary within `tol` bars of a mark.
Optional steps: merge_repeats (join A A' halves into one section), snap_pickups (a section entered early by a
pickup goes on the first full bar, as the scores write it).

Results 2026-10-25, 8 songs (Call your name left out: its beat grid is at half the score's tempo):
  every 8 bars                          exact F 0.15   ±1 P 0.20 R 0.38 F 0.26
  crash on beat 1 + fill before          exact F 0.42   ±1 P 0.32 R 0.65 F 0.43
  all features, cost 0.4                exact F 0.50   ±1 P 0.46 R 0.91 F 0.61
    + snap every boundary               exact F 0.51   ±1 P 0.49 R 0.96 F 0.65
  all + crash/fill + merge, cost 1.0    exact F 0.58   ±1 P 0.67 R 0.79 F 0.72
    + snap when >= 40% of the song's boundaries look like pickups
                                        exact F 0.65   ±1 P 0.67 R 0.79 F 0.72
Takeaways: where the music changes is found (96% of marks within a bar); the misses in precision are mostly real
8-bar phrase lines the score chose not to mark, which no rule here can guess. Good enough to suggest marks for
the user to accept or delete. Not tried: naming sections (verse / chorus, or repeated letters A / B / C1 / C2)
- the higher-level structure is a separate, harder problem.

    uv run python experiments/sections/features.py   # once, caches per-bar features in cache/
    uv run python experiments/sections/detect.py
"""

import glob
from pathlib import Path

import numpy as np

CACHE = Path(__file__).parent / "cache"


def z(x: np.ndarray) -> np.ndarray:
    x = x.reshape(len(x), -1).astype(float)
    return (x - x.mean(0)) / (x.std(0) + 1e-6)


def ssm(x: np.ndarray) -> np.ndarray:
    x = x / (np.linalg.norm(x, axis=1, keepdims=True) + 1e-9)
    return x @ x.T


def novelty(s: np.ndarray, half: int = 4) -> np.ndarray:
    """Foote checkerboard novelty at each bar line i (between bar i-1 and bar i)."""
    n = len(s)
    k = np.ones((2 * half, 2 * half))
    k[:half, half:] = k[half:, :half] = -1
    g = np.exp(-0.5 * ((np.arange(2 * half) - half + 0.5) / half) ** 2)
    k *= np.outer(g, g)
    p = np.pad(s, half, mode="edge")
    nov = np.array([(p[i:i + 2 * half, i:i + 2 * half] * k).sum() for i in range(n)])
    nov = np.maximum(nov, 0)
    return nov / (nov.max() + 1e-9)


def features(d) -> dict[str, np.ndarray]:
    ch = d["chroma"]
    ch = ch / (ch.max(-1, keepdims=True) + 1e-9)
    drums = np.log1p(d["drums"])
    return {"chroma": z(ch), "mfcc": z(d["mfcc"]), "energy": z(d["energy"]), "drums": z(drums)}


def drum_cue(d) -> np.ndarray:
    """A crash on the downbeat of bar i, and a fill (toms / snare density) at the end of bar i-1."""
    dr = d["drums"]
    crash = (dr[:, 4, 0] > 0).astype(float)
    fill = dr[:, 1:3, 8:].sum((1, 2))
    fill = (fill - np.median(fill)) / (fill.std() + 1e-6)
    cue = crash + 0.5 * np.clip(np.r_[0, fill[:-1]], 0, 2) / 2
    return cue / (cue.max() + 1e-9)


def length_prior(L: int) -> float:
    return {4: 0.3, 8: 1.0, 12: 0.4, 16: 1.0, 24: 0.3, 32: 0.5}.get(L, 0.0)


def pick(score: np.ndarray, start: int, end: int, cost: float = 1.0, w_len: float = 0.5,
         min_len: int = 4, max_len: int = 40) -> list[int]:
    """Boundaries in (start, end): maximise sum(score[b]) - cost per section + w_len * length prior."""
    best = np.full(end + 1, -np.inf)
    prev = np.zeros(end + 1, int)
    best[start] = 0
    for j in range(start + min_len, end + 1):
        for L in range(min_len, min(max_len, j - start) + 1):
            i = j - L
            if best[i] == -np.inf:
                continue
            gain = (score[j] if j < end else 0) - cost + w_len * length_prior(L)
            if best[i] + gain > best[j]:
                best[j], prev[j] = best[i] + gain, i
    if best[end] == -np.inf:  # end not reachable with min_len: allow the last section shorter
        return []
    out, j = [], end
    while j != start:
        j = prev[j]
        if j != start:
            out.append(j)
    return sorted(out)


def evaluate(pred: list[int], truth: list[int], tol: int) -> tuple[int, int, int]:
    truth, used, hit = list(truth), set(), 0
    for p in pred:
        c = [t for t in truth if abs(t - p) <= tol and t not in used]
        if c:
            used.add(min(c, key=lambda t: abs(t - p)))
            hit += 1
    return hit, len(pred), len(truth)


def run(method, verbose=False):
    tot = {0: np.zeros(3), 1: np.zeros(3)}
    for f in sorted(glob.glob(str(CACHE / "*.npz"))):
        d = np.load(f)
        marks = d["mark_bars"].tolist()
        start, end = marks[0], len(d["starts"]) - 1  # songs here start at their first mark
        pred = method(d, start, end)
        truth = marks[1:]
        for tol in (0, 1):
            tot[tol] += evaluate(pred, truth, tol)
        if verbose:
            print(f"  {Path(f).stem[:22]:24s} truth {truth}\n  {'':24s} pred  {pred}")
    out = []
    for tol, (h, p, t) in tot.items():
        pr, rc = h / max(p, 1), h / max(t, 1)
        out.append(f"±{tol}: P {pr:.2f} R {rc:.2f} F {2 * pr * rc / max(pr + rc, 1e-9):.2f}")
    return "  ".join(out)


def combined(d, weights, half=4, cue_w=0.0):
    feats = features(d)
    nov = sum(w * novelty(ssm(feats[k]), half) for k, w in weights.items())
    nov = nov / (nov.max() + 1e-9)
    if cue_w:
        nov = nov + cue_w * drum_cue(d)
    return nov


def main():
    print("baselines")
    print(" every 8 bars    ", run(lambda d, s, e: list(range(s + 8, e, 8))))
    print(" every 16 bars   ", run(lambda d, s, e: list(range(s + 16, e, 16))))
    print(" crash+fill only ", run(lambda d, s, e: pick(drum_cue(d), s, e, cost=0.6)))
    print("single features (novelty + DP)")
    for k in ("chroma", "mfcc", "energy", "drums"):
        print(f" {k:15s} ", run(lambda d, s, e, k=k: pick(combined(d, {k: 1}), s, e, cost=0.5)))
    print("combined")
    allw = {"chroma": 1, "mfcc": 1, "energy": 1, "drums": 1}
    for cue_w in (0, 0.5, 1.0):
        for cost in (0.4, 0.6, 0.8):
            print(f" all cue={cue_w} cost={cost}",
                  run(lambda d, s, e: pick(combined(d, allw, cue_w=cue_w), s, e, cost=cost)))



def merge_repeats(d, bounds: list[int], start: int, end: int, thr: float, max_len: int = 16) -> list[int]:
    """Join neighbouring segments that are the same material played twice (A A' -> one section): the bar-wise
    similarity of the second to the first (aligned from their starts) above `thr`, merged length <= max_len."""
    f = features(d)
    s = sum(ssm(f[k]) for k in f) / len(f)
    b = [start, *bounds, end]
    changed = True
    while changed:
        changed = False
        best, at = thr, None
        for i in range(1, len(b) - 1):
            a0, a1, b1 = b[i - 1], b[i], b[i + 1]
            L = min(a1 - a0, b1 - a1)
            if b1 - a0 > max_len:
                continue
            sim = np.mean([s[a0 + k, a1 + k] for k in range(L)])
            if sim > best:
                best, at = sim, i
        if at is not None:
            del b[at]
            changed = True
    return b[1:-1]


def half_features(d) -> np.ndarray:
    """One row per half bar (2 * n_bars): chroma, MFCC, stem energy, drum pattern, each block z-scored and
    scaled to equal weight."""
    n = len(d["starts"])
    ch = d["chroma"] / (d["chroma"].max(-1, keepdims=True) + 1e-9)
    blocks = [ch.reshape(n, 2, 2, 12).mean(2), d["mfcc_half"], d["energy_half"],
              np.log1p(d["drums"]).reshape(n, 5, 2, 8).transpose(0, 2, 1, 3)]
    out = []
    for b in blocks:
        b = z(b.reshape(2 * n, -1))
        out.append(b / np.sqrt(b.shape[1]))
    return np.concatenate(out, 1)


def snap_pickups(d, bounds: list[int], margin: float = 0.0, ctx: int = 4) -> list[int]:
    """A section entered early (a pickup / anticipation in the last beats of the bar before): the boundary landed
    on that bar because its second half already sounds like the new section. If the bar's first half is still
    closer to the old section than to the new one, the mark goes on the next bar line (the first full bar)."""
    h = half_features(d)
    h = h / (np.linalg.norm(h, axis=1, keepdims=True) + 1e-9)
    n = len(d["starts"])
    out = []
    for p in bounds:
        if p - ctx < 0 or p + 1 + ctx > n:
            out.append(p)
            continue
        first = h[2 * p]
        old = h[2 * (p - ctx):2 * p].mean(0)
        new = h[2 * (p + 1):2 * (p + 1 + ctx)].mean(0)
        out.append(p + 1 if first @ old > first @ new + margin else p)
    return out


if __name__ == "__main__":
    main()
