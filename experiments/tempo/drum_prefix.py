"""Do the drum bars equal a prefix of the tempo map's bars, with the phase voted on the full song?

    .venv/bin/python experiments/tempo/drum_prefix.py
"""
import numpy as np
from drumscribe.ui import data
from drumscribe.core import song as core_song
from drumscribe.parts.drums import revision
from drumscribe.core import tempo
from drumscribe.parts.drums.events import Transcription
from drumscribe.parts.drums.quantize import quantize
from drumscribe.core.grid import bar_phase

for d in core_song.song_dirs():
    tr, _, _ = revision.apply(d, Transcription.load(core_song.transcription_path(d)))
    bars = quantize(tr)
    tm = tempo.build(tr.beats, tr.downbeats, tr.hits, data._audio_seconds(d, tr))
    drum_beats = [b.start for bar in bars for b in bar.beats]
    tb = tm.bar_list()
    same_grid = np.allclose(drum_beats, tm.beats[:len(drum_beats)], atol=1e-9)
    drum_starts = [bar.beats[0].start for bar in bars]
    same_bars = np.allclose(drum_starts, [b["start"] for b in tb[:len(drum_starts)]], atol=1e-9)
    print(f"{d.name[:26]:28} mode {tm.mode:14} bpm {tm.bpm} | drum bars {len(bars):3} map bars {len(tb):3} | grid prefix {same_grid} bar prefix {same_bars} | map end {tm.beats[-1]:.1f}s")
