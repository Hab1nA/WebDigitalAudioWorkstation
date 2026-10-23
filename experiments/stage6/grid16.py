"""Constant-tempo acceptance for busy 16th-note grooves.

grid.fit_constant_grid judges a fitted tempo on the 8th-note grid (coherence = periodicity at the 8th rate,
coverage = kick/snare within ~30 ms of an 8th). A groove full of 16th notes scores low there even when the tempo is
dead constant (「ねえ、言っちゃうよ。」: every 30 s window's own tempo is 137.0 +-0.15, coherence 0.436 < 0.45).
This measures the same numbers on the 16th grid with a tighter tolerance, on all songs (positives) and on the same
songs with a slow tempo drift added to the hit times (negatives: a live band without a click must be rejected).

    python experiments/stage6/grid16.py
"""

import copy
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from drumscribe.parts.drums.events import Transcription  # noqa: E402
from drumscribe.core.grid import fit_constant_grid  # noqa: E402

SONGS = sorted(p.parent for p in Path("work").glob("*/transcription.BS-Roformer-SW.json") if not p.parent.name.startswith("_"))


def stats(tr: Transcription, period: float, offset: float) -> dict:
    hits = [h for h in tr.hits if h.inst in ("kick", "snare") and h.confidence >= 0.5]
    t = np.array([h.time for h in hits]); w = np.array([h.confidence for h in hits])
    out = {}
    for name, div in (("8th", 2), ("16th", 4)):
        step = period / div
        coh = abs(np.sum(w * np.exp(2j * np.pi * (t - offset) / step))) / w.sum()
        r = (t - offset + step / 2) % step - step / 2
        tol = min(0.03, period * 0.10) if div == 2 else min(0.02, step * 0.2)
        cov = float(np.mean(np.abs(r) < tol))
        wins = []
        for s in np.arange(t.min(), t.max(), 15):
            rr = r[(t >= s) & (t < s + 15)]
            if len(rr) >= 8:
                wins.append((np.mean(np.abs(rr) < tol), abs(float(np.median(rr))) <= tol))
        out[name] = (coh, cov, min(c for c, _ in wins) if wins else 0, all(ok for _, ok in wins), len(wins))
    return out


def drifted(tr: Transcription, depth: float, cycle: float = 60.0) -> Transcription:
    """Slow sinusoidal tempo drift of +-depth (e.g. 0.02 = +-2%) with the given cycle, applied to hits and beats."""
    tr = copy.deepcopy(tr)
    warp = lambda x: x + depth * cycle / (2 * np.pi) * np.sin(2 * np.pi * np.asarray(x) / cycle)
    for h in tr.hits:
        h.time = float(warp(h.time))
    tr.beats = list(warp(tr.beats)); tr.downbeats = list(warp(tr.downbeats))
    return tr


def row(name: str, tr: Transcription) -> None:
    fit = fit_constant_grid(tr)
    if fit is None:
        print(f"{name:34s} no fit"); return
    s = stats(tr, fit.period, fit.offset)
    f = lambda v: f"coh {v[0]:.2f} cov {v[1]:.0%} worst-window {v[2]:.0%} med-ok {'Y' if v[3] else 'n'}"
    print(f"{name:34s} {60 / fit.period:7.2f} BPM acc={'Y' if fit.accepted else 'n'} | 8th {f(s['8th'])} | 16th {f(s['16th'])}")


def main() -> None:
    print("--- real songs")
    for d in SONGS:
        row(d.name[:34], Transcription.load(d / "transcription.BS-Roformer-SW.json"))
    print("--- negatives: same songs with a slow tempo drift")
    for depth in (0.01, 0.02, 0.03):
        for d in SONGS:
            row(f"{d.name[:24]} drift {depth:.0%}", drifted(Transcription.load(d / "transcription.BS-Roformer-SW.json"), depth))


if __name__ == "__main__":
    main()
