"""Beats per bar: which "a downbeat every m beats" pattern the tracker's downbeats follow on the song's beat grid.

    .venv/bin/python experiments/tempo/meter.py

c(m) = the largest share of downbeats whose grid-beat index has the same remainder mod m. A divisor always scores at
least as high (every 4-beat pattern is also a 2-beat pattern), so the largest m whose score is close to the best wins.
All 14 songs are 4/4 (the user's scores); the synthetic rows put downbeats every 3 (or 4) beats of a real song's grid
with a share of them moved to random beats, like the tracker's mistakes.
"""
import numpy as np

from drumscribe.core import tempo
from drumscribe.parts.drums.events import Transcription
from drumscribe.ui import data
from drumscribe.core import song as core_song
from drumscribe.parts.drums import view as drum_view

M = (2, 3, 4, 5, 6, 7)  # shown; tempo.METERS are the ones detected


def consistency(grid, downbeats):
    g = np.asarray(grid)
    idx = [int(np.argmin(np.abs(g - d))) for d in downbeats if g[0] <= d <= g[-1]]
    return {m: max(np.bincount(np.asarray(idx) % m, minlength=m)) / len(idx) for m in M}


rng = np.random.default_rng(0)
for d in core_song.song_dirs():
    tr = drum_view.base_transcription(d)
    beats, downbeats = tempo.load_beats(d)
    grid = tempo.build(beats, downbeats, tr.hits, data._audio_seconds(d, tr)).beats
    c = consistency(grid, downbeats)
    row = "  ".join(f"{m}:{c[m]:.2f}" for m in M)
    syn = []
    for true in (3, 4):
        for noise in (0.2, 0.5):
            idx = np.arange(5, len(grid) - 5, true)
            wrong = rng.random(len(idx)) < noise
            idx = np.where(wrong, rng.integers(0, len(grid), len(idx)), idx)
            syn.append(f"{true}/{noise:.0%}->{tempo.detect_meter(grid, [grid[i] + rng.normal(0, 0.01) for i in idx])}")
    pick = tempo.detect_meter(grid, downbeats)
    print(f"{d.name[:24]:26} {row}  -> {pick}   synthetic {' '.join(syn)}")
