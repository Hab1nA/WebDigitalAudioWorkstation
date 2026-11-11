"""Beat This! checkpoints (final0 / final1 / final2 / small0) on the 14 songs, against the kick / snare grid.

    .venv/bin/python experiments/tempo/checkpoints.py

Per song and checkpoint: beat F-measure (+-70 ms) against the drum-fitted grid, the tempo of the beat-only constant
fit (tempo.fit_from_beats) relative to the drum fit, whether that fit is accepted, the detected meter, and run time.
The checkpoints come from the authors' mirror (https://github.com/CPJKU/beat_this/issues/20).
"""
import time

import mir_eval
import numpy as np
from beat_this.inference import File2Beats

from drumscribe.core import tempo
from drumscribe.core.grid import fit_constant_grid
from drumscribe.parts.drums.quantize import smooth_grid
from drumscribe.ui import data
from drumscribe.core import song as core_song
from drumscribe.parts.drums import view as drum_view

CKPTS = ["final0", "final1", "final2", "small0"]
models = {c: File2Beats(checkpoint_path=c, device="cpu", dbn=False) for c in CKPTS}
rows = {c: [] for c in CKPTS}
for d in core_song.song_dirs():
    tr = drum_view.base_transcription(d)
    fit = fit_constant_grid(tr)
    ref = fit.offset + np.arange(int(np.ceil((0 - fit.offset) / fit.period)), int((max(h.time for h in tr.hits) - fit.offset) / fit.period)) * fit.period
    audio = str(data.mix_path(d))
    line = f"{d.name[:22]:24}"
    for c in CKPTS:
        t0 = time.time()
        beats, downbeats = models[c](audio)
        dt = time.time() - t0
        f = mir_eval.beat.f_measure(mir_eval.beat.trim_beats(ref), mir_eval.beat.trim_beats(np.asarray(beats)), f_measure_threshold=0.07)
        bf = tempo.fit_from_beats(list(beats))
        dtempo = abs(bf.period / fit.period - 1) * 100 if bf else float("nan")
        meter = tempo.detect_meter(smooth_grid(list(beats)), list(downbeats))
        rows[c].append((f, dtempo, bool(bf and bf.accepted), meter, dt))
        line += f" | {c} F {f:.3f} Δt {dtempo:.3f}% {'acc' if bf and bf.accepted else 'rej'} {meter}/4 {dt:4.1f}s"
    print(line, flush=True)
print()
for c in CKPTS:
    r = np.array(rows[c], dtype=float)
    print(f"{c:7} mean F {r[:, 0].mean():.3f}  min F {r[:, 0].min():.3f}  tempo err max {np.nanmax(r[:, 1]):.3f}%  "
          f"accepted {int(r[:, 2].sum())}/{len(r)}  meter=4 {int((r[:, 3] == 4).sum())}/{len(r)}  mean time {r[:, 4].mean():.1f}s")
