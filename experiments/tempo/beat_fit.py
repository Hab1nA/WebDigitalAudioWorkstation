"""Constant tempo from the tracker beats alone (tempo.fit_from_beats), checked against the kick / snare fit.

    .venv/bin/python experiments/tempo/beat_fit.py

Part 1, the 14 songs with drums: tempo of the beat-only fit vs the drum fit, and the phase difference of the two
grids (tracker beats sit ~17 ms late; onset_align, aligning to the mix's onset envelope, made it worse and is not
used). Part 2: the same beats with a linear tempo drift of 0.5-3 % added must be rejected. Results in
docs/tempo-map.md.
"""
import numpy as np, librosa, sys
from drumscribe.core import song as core_song
from drumscribe.parts.drums.events import Transcription
from drumscribe.core.grid import fit_constant_grid

def fit_beats(beats):
    t = np.asarray(beats, float)
    period = float(np.median(np.diff(t)))
    dur = t[-1] - t[0]
    freqs = np.arange(0.92 / period, 1.08 / period, 1 / (dur * 8))
    sc = np.array([abs(np.exp(2j * np.pi * f * t).mean()) for f in freqs])
    f = float(freqs[int(np.argmax(sc))])
    for _ in range(5):
        off = float(np.angle(np.exp(2j * np.pi * f * t).sum()) / (2 * np.pi * f))
        idx = np.round((t - off) * f); res = t - (off + idx / f); keep = np.abs(res) < 0.04
        step, off = np.polyfit(idx[keep], t[keep], 1); f = 1 / step
    res = t - (off + np.round((t - off) * f) / f)
    coh = abs(np.exp(2j * np.pi * f * t).mean()); cov = float(np.mean(np.abs(res) < 0.035))
    wins = []
    for s in np.arange(t[0], t[-1], 15):
        r = res[(t >= s) & (t < s + 15)]
        if len(r) >= 8: wins.append((float(np.mean(np.abs(r) < 0.035)), abs(float(np.median(r)))))
    ok = coh >= 0.8 and cov >= 0.8 and len(wins) >= 2 and all(c >= 0.6 and m < 0.035 for c, m in wins)
    return 1 / f, off, coh, cov, min(c for c, _ in wins), ok

def onset_align(audio, period, off, sr=22050, hop=128):
    y, _ = librosa.load(audio, sr=sr, mono=True)
    env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    fps = sr / hop
    n = int((len(y) / sr - off) / period)
    best = (0, -1)
    for d in np.arange(-0.06, 0.0601, 0.002):
        g = off + d + np.arange(0, n) * period
        g = g[(g > 0) & (g * fps < len(env) - 1)]
        s = env[np.round(g * fps).astype(int)].mean()
        if s > best[1]: best = (d, s)
    return best[0]

for d in core_song.song_dirs():
    tr = Transcription.load(core_song.transcription_path(d))
    fit = fit_constant_grid(tr)
    p, o, coh, cov, wmin, ok = fit_beats(tr.beats)
    def dph(off):
        mid = np.median(tr.beats); g1 = fit.offset + np.round((mid - fit.offset) / fit.period) * fit.period
        g2 = off + np.round((g1 - off) / p) * p; return (g1 - g2) * 1000
    shift = 0
    print(f"{d.name[:24]:26} drum {60/fit.period:8.3f} | beats {60/p:8.3f} {'ACC' if ok else 'rej'} coh {coh:.2f} cov {cov:.2f} wmin {wmin:.2f} | Δtempo {abs(p/fit.period-1)*100:.3f}% Δphase raw {dph(o):6.1f}ms aligned {dph(o+shift):6.1f}ms")

print("---- drift negatives (tempo changes linearly by ±x% over the song)")
for d in core_song.song_dirs():
    tr = Transcription.load(core_song.transcription_path(d))
    t = np.asarray(tr.beats); T = t[-1]
    row = []
    for drift in (0.005, 0.01, 0.02, 0.03):
        # instantaneous tempo goes from 1 to 1+drift: time warp t' = t + drift * t^2 / (2T)
        w = t + drift * t ** 2 / (2 * T)
        p, o, coh, cov, wmin, ok = fit_beats(w)
        row.append(f"{drift*100:.1f}%:{'ACC' if ok else 'rej'}(coh {coh:.2f} cov {cov:.2f} w {wmin:.2f})")
    print(f"{d.name[:20]:22}", " ".join(row))
