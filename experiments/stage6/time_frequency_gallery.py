"""Render measured STFT tiles with Pillow, matching the repository's gallery workflow.

Illustrations only, not extra test evidence. For each reference class, choose the
20/50/80-percentile hits in chronological order; no selection for visual separation.
Each tile has its own peak-relative dB scale, so brightness is NOT loudness.
White = target onset; cyan = next detected onset. These tiles retain overlap.
Run with the project Python from repository root.
"""
import json
from pathlib import Path

import librosa
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from time_frequency_audit import ROOT, clip

RAMP = np.array([[7, 10, 24], [49, 31, 92], [113, 42, 111], [189, 68, 89],
                 [236, 117, 62], [252, 190, 88], [252, 248, 186]])
LUT = np.stack([np.interp(np.linspace(0, 1, 256), np.linspace(0, 1, len(RAMP)), RAMP[:, c])
                for c in range(3)], 1).astype(np.uint8)
OUT = ROOT / "docs/img/time-frequency-audit"


def gallery(sid, labels, tom=False):
    song = next(s for s in json.loads((ROOT / "benchmark/songs.json").read_text()) if s["id"] == sid)
    work = ROOT / "work" / Path(song["audio"]).stem
    path = next((work / "drumsep").glob("*(toms)*.wav")) if tom else work / "drums.BS-Roformer-SW.wav"
    sr, fft, dur = (22050, 4096, .3) if tom else (44100, 2048, .5)
    lo, hi = (50, 1500) if tom else (2000, 18000)
    y = librosa.load(path, sr=sr, mono=True)[0]
    d = np.load(ROOT / f"experiments/stage6/cache_fp/{sid}.npz")
    det = np.sort([h["time"] for h in json.loads((work / "transcription.BS-Roformer-SW.json").read_text())["hits"]])
    fontpath = "/System/Library/Fonts/Hiragino Sans GB.ttc"
    title = ImageFont.truetype(fontpath, 24)
    font = ImageFont.truetype(fontpath, 15)
    small = ImageFont.truetype(fontpath, 12)
    w, h, xpad, top, gap = 280, 190, 145, 100, 18
    img = Image.new("RGB", (xpad + 3 * (w + gap) + 12, top + len(labels) * (h + 58) + 48), "#101522")
    draw = ImageDraw.Draw(img)
    draw.text((20, 15), f"{sid} — {'toms sub-stem' if tom else 'drum stem'}", font=title, fill="white")
    draw.text((20, 51), "Chronological 20 / 50 / 80% samples per reference class; NOT chosen for separation.", font=font, fill="#bdc7dc")
    draw.text((20, 75), "White: target onset   Cyan: next detected onset   Color: peak-relative -60 to 0 dB per tile", font=small, fill="#bdc7dc")
    selection = []
    for row, label in enumerate(labels):
        ids = np.where(d["labels"] == label)[0]
        ids = ids[np.argsort(d["times"][ids])]
        ids = ids[np.round(np.array([.2, .5, .8]) * (len(ids) - 1)).astype(int)]
        y0 = top + row * (h + 58)
        draw.text((10, y0 + h // 2), label, font=font, fill="white")
        for col, i in enumerate(ids):
            t = float(d["times"][i]); start = -.05
            centers = np.linspace(start, dur, w)
            fq = np.geomspace(hi, lo, h)
            freqs = np.fft.rfftfreq(fft, 1 / sr)
            spec = np.array([np.abs(np.fft.rfft(clip(y, sr, t + c - fft / sr / 2, fft / sr)
                                              * np.hanning(fft))) ** 2 for c in centers])
            power = np.stack([np.interp(fq, freqs, s) for s in spec], axis=1)
            db = 10 * np.log10(power + 1e-12); db -= db.max()
            tile = LUT[(np.clip((db + 60) / 60, 0, 1) * 255).astype(np.uint8)]
            x0 = xpad + col * (w + gap)
            img.paste(Image.fromarray(tile), (x0, y0))
            ox = x0 + int(-start / (dur - start) * (w - 1))
            draw.line((ox, y0, ox, y0 + h), fill="white", width=1)
            j = np.searchsorted(det, t + .03)
            nxt = float(det[j] - t) if j < len(det) else 99
            if nxt < dur:
                nx = x0 + int((nxt - start) / (dur - start) * (w - 1))
                draw.line((nx, y0, nx, y0 + h), fill="#65e8ef", width=2)
            tag = (" K" if d["with_kick"][i] else "") + (" S" if d["with_snare"][i] else "")
            draw.text((x0, y0 + h + 5), f"{t:.3f} s{tag} | next {nxt * 1000:.0f} ms", font=small, fill="#d3dbee")
            draw.text((x0, y0 + h + 24), "-50", font=small, fill="#8697b6")
            draw.text((ox, y0 + h + 24), "0", font=small, fill="#8697b6")
            endlabel = f"{dur * 1000:.0f} ms"
            draw.text((x0 + w - draw.textlength(endlabel, font=small), y0 + h + 24),
                      endlabel, font=small, fill="#8697b6")
            selection.append({"label": label, "t": t, "next_gap": nxt, "source": str(path)})
        for f in ([100, 250, 500, 1000] if tom else [2000, 4000, 8000, 16000]):
            yy = y0 + (np.log(hi) - np.log(f)) / (np.log(hi) - np.log(lo)) * (h - 1)
            draw.text((xpad - 43, yy - 7), str(f) if f < 1000 else f"{f / 1000:g}k", font=small, fill="#99a8c4")
    draw.text((20, img.height - 35), "Log frequency axis. K / S: simultaneous reference kick / snare. Reference labels may be wrong.", font=small, fill="#bdc7dc")
    OUT.mkdir(parents=True, exist_ok=True)
    name = f"{sid}-{'toms' if tom else 'cymbals'}"
    img.save(OUT / f"{name}.png")
    (OUT / f"{name}.json").write_text(json.dumps(selection, ensure_ascii=False, indent=2))
    print(OUT / f"{name}.png")


if __name__ == "__main__":
    gallery("endroll", ["crash1", "crash2", "ride"])
    gallery("itsudatte", ["tom_himid", "tom_lowmid", "floor_hi"], tom=True)
    gallery("ittai", ["tom_himid", "tom_lowmid", "floor_hi"], tom=True)
