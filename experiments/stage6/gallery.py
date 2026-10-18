"""A gallery of spectrogram tiles, one row per label: the cleanest strokes of each kind in a song (no other cymbal in
the 300 ms before, fewest simultaneous strokes), 0-600 ms after the onset, linear 1.5-16 kHz, drum stem or mix.

    python experiments/stage6/gallery.py <song id> <stem|mix> <out.png> label1,label2,...
"""

import json
import sys
from pathlib import Path

import librosa
import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
from insong_fingerprints import load  # noqa: E402

SR, NFFT, HOP = 44100, 2048, 220
F0, F1, DUR, PER_ROW = 1500, 16000, 0.6, 8
RAMP = np.array([[0, 0, 4], [40, 11, 84], [101, 21, 110], [159, 42, 99], [212, 72, 66], [245, 125, 21], [250, 193, 39], [252, 255, 164]], float)
LUT = np.stack([np.interp(np.linspace(0, 1, 256), np.linspace(0, 1, len(RAMP)), RAMP[:, c]) for c in range(3)], 1).astype(np.uint8)


def main(sid: str, src: str, out: str, labels: list[str]) -> None:
    d = load(sid)
    song = next(s for s in json.loads(Path("benchmark/songs.json").read_text()) if s["id"] == sid)
    work = Path("work") / Path(song["audio"]).stem
    path = work / "drums.BS-Roformer-SW.wav" if src == "stem" else Path(json.loads((work / "transcription.BS-Roformer-SW.json").read_text())["audio"])
    y = librosa.load(path, sr=SR, mono=True)[0]
    S = 10 * np.log10(np.abs(librosa.stft(y, n_fft=NFFT, hop_length=HOP)) ** 2 + 1e-10)
    f = librosa.fft_frequencies(sr=SR, n_fft=NFFT)
    S = S[(f >= F0) & (f < F1)][::-1]
    fps = SR / HOP
    cym_t = d["times"][np.isin(d["labels"], ["crash1", "crash2", "china", "splash", "ride", "bell", "hh_open", "hh_closed"])]
    font = ImageFont.truetype("/System/Library/Fonts/Hiragino Sans GB.ttc", 13)
    tw, th = 150, 220
    rows = []
    for lab in labels:
        idx = np.where(d["labels"] == lab)[0]
        # cleanliness: time since the previous other cymbal stroke (longer = cleaner), fewer simultaneous strokes
        score = []
        for i in idx:
            t = d["times"][i]
            prev = cym_t[(cym_t < t - 0.02)]
            score.append((t - prev[-1] if len(prev) else 9) - 0.2 * (d["with_kick"][i] + d["with_snare"][i]))
        pick = idx[np.argsort(score)[::-1][:PER_ROW]]
        rows.append((lab, sorted(pick, key=lambda i: d["times"][i])))
    img = Image.new("RGB", (110 + PER_ROW * (tw + 6), len(rows) * (th + 26) + 10), (20, 21, 26))
    dr = ImageDraw.Draw(img)
    for r, (lab, pick) in enumerate(rows):
        y0 = 10 + r * (th + 26)
        dr.text((6, y0 + th // 2), lab, fill=(230, 230, 230), font=font)
        for c, i in enumerate(pick):
            t = d["times"][i]
            a = int(t * fps) - int(0.05 * fps)
            seg = S[:, a:a + int((DUR + 0.05) * fps)]
            ref = np.percentile(S, 99.5)
            tile = LUT[(np.clip((seg - ref + 70) / 70, 0, 1) * 255).astype(np.uint8)]
            x0 = 110 + c * (tw + 6)
            img.paste(Image.fromarray(tile).resize((tw, th), Image.BILINEAR), (x0, y0))
            dr.line([(x0 + int(0.05 / (DUR + 0.05) * tw), y0), (x0 + int(0.05 / (DUR + 0.05) * tw), y0 + th)], fill=(255, 80, 80))
            tag = ("K" if d["with_kick"][i] else "") + ("S" if d["with_snare"][i] else "")
            dr.text((x0 + 2, y0 + th + 2), f"{t:.2f}s {tag}", fill=(170, 170, 170), font=font)
    for k, fq in enumerate((16000, 12000, 8000, 4000, 2000)):
        yy = 10 + int((1 - (fq - F0) / (F1 - F0)) * th)
        dr.text((70, yy - 7), f"{fq // 1000}k", fill=(140, 140, 140), font=font)
    img.save(out)
    print(out, img.size)


def by_times(sid: str, src: str, out: str, rows_spec: list[str]) -> None:
    """rows_spec: "row name=t1;t2;..." (times in seconds)."""
    song = next(s for s in json.loads(Path("benchmark/songs.json").read_text()) if s["id"] == sid)
    work = Path("work") / Path(song["audio"]).stem
    path = work / "drums.BS-Roformer-SW.wav" if src == "stem" else Path(json.loads((work / "transcription.BS-Roformer-SW.json").read_text())["audio"])
    y = librosa.load(path, sr=SR, mono=True)[0]
    S = 10 * np.log10(np.abs(librosa.stft(y, n_fft=NFFT, hop_length=HOP)) ** 2 + 1e-10)
    f = librosa.fft_frequencies(sr=SR, n_fft=NFFT)
    S = S[(f >= F0) & (f < F1)][::-1]
    fps, ref = SR / HOP, np.percentile(S, 99.5)
    font = ImageFont.truetype("/System/Library/Fonts/Hiragino Sans GB.ttc", 13)
    rows = [(r.split("=")[0], [float(x) for x in r.split("=")[1].split(";")]) for r in rows_spec]
    n = max(len(ts) for _, ts in rows)
    tw, th = 140, 200
    img = Image.new("RGB", (170 + n * (tw + 6), len(rows) * (th + 26) + 10), (20, 21, 26))
    dr = ImageDraw.Draw(img)
    for r, (name, ts) in enumerate(rows):
        y0 = 10 + r * (th + 26)
        dr.text((6, y0 + th // 2 - 10), name, fill=(230, 230, 230), font=font)
        for c, t in enumerate(ts):
            a = int(t * fps) - int(0.05 * fps)
            seg = S[:, a:a + int((DUR + 0.05) * fps)]
            tile = LUT[(np.clip((seg - ref + 70) / 70, 0, 1) * 255).astype(np.uint8)]
            x0 = 170 + c * (tw + 6)
            img.paste(Image.fromarray(tile).resize((tw, th), Image.BILINEAR), (x0, y0))
            dr.text((x0 + 2, y0 + th + 2), f"{t:.2f}s", fill=(170, 170, 170), font=font)
    img.save(out)
    print(out, img.size)


def low_gallery(sid: str, src: str, out: str, labels: list[str]) -> None:
    """Toms: 40-800 Hz, 2.7 Hz bins, 0-400 ms; y axis linear; marks every 100 Hz."""
    global F0, F1, DUR
    sr, nfft, hop = 22050, 8192, 110
    d = load(sid)
    song = next(s for s in json.loads(Path("benchmark/songs.json").read_text()) if s["id"] == sid)
    work = Path("work") / Path(song["audio"]).stem
    path = work / "drums.BS-Roformer-SW.wav" if src == "stem" else Path(json.loads((work / "transcription.BS-Roformer-SW.json").read_text())["audio"])
    y = librosa.load(path, sr=sr, mono=True)[0]
    S = 10 * np.log10(np.abs(librosa.stft(y, n_fft=nfft, hop_length=hop)) ** 2 + 1e-10)
    f = librosa.fft_frequencies(sr=sr, n_fft=nfft)
    sel = (f >= 40) & (f < 800)
    S = S[sel][::-1]
    fps, ref = sr / hop, np.percentile(S, 99.7)
    font = ImageFont.truetype("/System/Library/Fonts/Hiragino Sans GB.ttc", 13)
    tw, th, n = 110, 260, 10
    rows = []
    for lab in labels:
        idx = np.where(d["labels"] == lab)[0]
        rows.append((lab, idx[np.linspace(0, len(idx) - 1, min(n, len(idx))).astype(int)] if len(idx) else []))
    img = Image.new("RGB", (120 + n * (tw + 6), len(rows) * (th + 26) + 10), (20, 21, 26))
    dr = ImageDraw.Draw(img)
    for r, (lab, pick) in enumerate(rows):
        y0 = 10 + r * (th + 26)
        dr.text((6, y0 + th // 2), f"{lab} ({np.sum(d['labels'] == lab)})", fill=(230, 230, 230), font=font)
        for fq in (100, 200, 300, 400, 600):
            yy = y0 + int((1 - (fq - 40) / 760) * th)
            dr.text((80, yy - 7), str(fq), fill=(120, 120, 120), font=font)
        for c, i in enumerate(pick):
            t = d["times"][i]
            a = int(t * fps) - int(0.03 * fps)
            seg = S[:, a:a + int(0.43 * fps)]
            tile = LUT[(np.clip((seg - ref + 50) / 50, 0, 1) * 255).astype(np.uint8)]
            x0 = 120 + c * (tw + 6)
            img.paste(Image.fromarray(tile).resize((tw, th), Image.BILINEAR), (x0, y0))
            for fq in (100, 200, 300, 400, 600):
                yy = y0 + int((1 - (fq - 40) / 760) * th)
                dr.line([(x0, yy), (x0 + 4, yy)], fill=(200, 200, 200))
            tag = ("K" if d["with_kick"][i] else "") + ("S" if d["with_snare"][i] else "")
            dr.text((x0 + 2, y0 + th + 2), f"{t:.1f}s {tag}", fill=(170, 170, 170), font=font)
    img.save(out)
    print(out, img.size)


if __name__ == "__main__":
    if sys.argv[1] == "--low":
        low_gallery(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5].split(","))
    elif sys.argv[1] == "--times":
        by_times(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5:])
    else:
        main(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4].split(","))
