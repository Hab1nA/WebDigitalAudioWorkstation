"""Ring fingerprint: what keeps sounding after a stroke.

For each bin (10.8 Hz, 2-16 kHz) take the 20th percentile of the power over 50-350 ms after the onset (short
strokes in between - snare, hats, kick clicks - drop out; a cymbal's ring stays), minus the same statistic over the
250 ms before (what was already ringing: pads, vocals, an earlier cymbal). Light smoothing, shape only.

    python experiments/stage6/ring.py build
    python experiments/stage6/ring.py plot <song id> <out.png>     # mean ring spectrum per label, stem vs mix
    python experiments/stage6/ring.py eval                          # in-song separability, as in insong_fingerprints
"""

import json
import sys
from collections import Counter
from pathlib import Path

import librosa
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from insong_fingerprints import CACHE as FP_CACHE, cluster_ari, knn_consistency, load  # noqa: E402

SR, NFFT, HOP = 44100, 4096, 441
LO, HI = 2000, 16000
CACHE = Path("experiments/stage6/cache_ring")
RINGING = ("crash1", "crash2", "china", "splash", "ride", "bell", "hh_open")


def ring_fp(S: np.ndarray, t: float, fps: float) -> np.ndarray:
    a, b = int((t + 0.05) * fps), int((t + 0.35) * fps)
    p0, p1 = max(0, int((t - 0.25) * fps)), max(1, int((t - 0.02) * fps))
    post = np.percentile(S[:, a:b], 20, axis=1)
    pre = np.percentile(S[:, p0:p1], 20, axis=1)
    r = np.maximum(post - pre, 1e-12)
    r = np.convolve(10 * np.log10(r), np.ones(5) / 5, mode="same")
    return r - r.max()


def build() -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    for s in json.loads(Path("benchmark/songs.json").read_text()):
        out = CACHE / f"{s['id']}.npz"
        if out.exists():
            continue
        d = load(s["id"])
        ok = np.isin(d["labels"], RINGING)
        times = d["times"][ok]
        work = Path("work") / Path(s["audio"]).stem
        res = {}
        for name, path in (("stem", work / "drums.BS-Roformer-SW.wav"),
                           ("mix", Path(json.loads((work / "transcription.BS-Roformer-SW.json").read_text())["audio"]))):
            y = librosa.load(path, sr=SR, mono=True)[0]
            S = np.abs(librosa.stft(y, n_fft=NFFT, hop_length=HOP)) ** 2
            f = librosa.fft_frequencies(sr=SR, n_fft=NFFT)
            S = S[(f >= LO) & (f < HI)]
            res[name] = np.array([ring_fp(S, t, SR / HOP) for t in times], np.float32)
        f = librosa.fft_frequencies(sr=SR, n_fft=NFFT)
        np.savez(out, times=times, labels=d["labels"][ok], freqs=f[(f >= LO) & (f < HI)], **res)
        print(s["id"], Counter(d["labels"][ok]).most_common())


def plot(sid: str, out: str) -> None:
    from PIL import Image, ImageDraw, ImageFont

    z = np.load(CACHE / f"{sid}.npz")
    labels, freqs = z["labels"], z["freqs"]
    font = ImageFont.truetype("/System/Library/Fonts/Hiragino Sans GB.ttc", 14)
    colors = {"crash1": (255, 216, 74), "crash2": (255, 120, 80), "china": (255, 154, 60), "splash": (255, 240, 170),
              "ride": (120, 200, 255), "bell": (180, 140, 255), "hh_open": (127, 209, 255)}
    W, H, M = 1400, 360, 60
    img = Image.new("RGB", (W, 2 * H + 60), (20, 21, 26))
    dr = ImageDraw.Draw(img)
    lx = lambda f: M + (np.log(f / LO) / np.log(HI / LO)) * (W - 2 * M)
    for k, src in enumerate(("stem", "mix")):
        y0 = 30 + k * (H + 20)
        dr.text((M, y0 - 22), f"{sid} · {'鼓轨' if src == 'stem' else '原曲'} · 平均余音频谱（每种标签，阴影 = 25–75%）", fill=(230, 230, 230), font=font)
        dr.rectangle([M, y0, W - M, y0 + H], outline=(70, 70, 80))
        for f in (2000, 3000, 4000, 6000, 8000, 12000, 16000):
            x = lx(f)
            dr.line([(x, y0), (x, y0 + H)], fill=(45, 45, 55))
            dr.text((x - 12, y0 + H + 2), f"{f // 1000}k", fill=(150, 150, 150), font=font)
        yy = lambda v: y0 + H * (-v / 40)  # 0 .. -40 dB
        for lab in [l for l in colors if np.sum(labels == l) >= 3]:
            X = z[src][labels == lab]
            med, q1, q3 = np.median(X, 0), np.percentile(X, 25, 0), np.percentile(X, 75, 0)
            step = max(1, len(freqs) // 600)
            pts = [(lx(f), yy(max(-40, v))) for f, v in zip(freqs[::step], med[::step])]
            band = [(lx(f), yy(max(-40, v))) for f, v in zip(freqs[::step], q3[::step])] + \
                   [(lx(f), yy(max(-40, v))) for f, v in zip(freqs[::step][::-1], q1[::step][::-1])]
            c = colors[lab]
            overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
            ImageDraw.Draw(overlay).polygon(band, fill=c + (40,))
            img.paste(Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB"))
            dr = ImageDraw.Draw(img)
            dr.line(pts, fill=c, width=2)
        lx0 = W - M - 220
        for i, lab in enumerate([l for l in colors if np.sum(labels == l) >= 3]):
            dr.text((lx0, y0 + 8 + 18 * i), f"— {lab} (n={np.sum(labels == lab)})", fill=colors[lab], font=font)
    img.save(out)
    print(out)


def evaluate() -> None:
    for s in json.loads(Path("benchmark/songs.json").read_text()):
        z = np.load(CACHE / f"{s['id']}.npz")
        c = Counter(z["labels"])
        ok = np.array([c[l] >= 5 for l in z["labels"]])
        y = z["labels"][ok]
        if len(set(y)) < 2:
            continue
        base = max(Counter(y).values()) / len(y)
        parts = []
        for src in ("stem", "mix"):
            X = z[src][ok][:, ::4]  # 43 Hz steps for the distance computation
            acc, _ = knn_consistency(X, y)
            parts.append(f"{src} kNN {acc:.0%} ARI {cluster_ari(X, y):.2f}")
        cc = np.isin(y, ["crash1", "crash2"])
        extra = ""
        if min(Counter(y[cc]).get("crash1", 0), Counter(y[cc]).get("crash2", 0)) >= 5:
            for src in ("stem", "mix"):
                acc, _ = knn_consistency(z[src][ok][cc][:, ::4], y[cc])
                extra += f" | crash1/2 {src} {acc:.0%} (maj {max(Counter(y[cc]).values()) / cc.sum():.0%})"
        print(f"{s['id']:15s} n={len(y):4d} majority {base:.0%} | " + " | ".join(parts) + extra + "  " + str(dict(Counter(y))))


if __name__ == "__main__":
    {"build": build, "plot": lambda: plot(sys.argv[2], sys.argv[3]), "eval": evaluate}[sys.argv[1]]()
