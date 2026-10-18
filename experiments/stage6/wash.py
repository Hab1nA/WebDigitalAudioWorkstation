"""Cues seen in the gallery, measured: from the mean spectrum 50-500 ms after a stroke (2-16 kHz, 10.8 Hz bins)
    top      log energy 12-16 kHz minus 4-8 kHz (is the top dark?)
    low      log energy 2-4 kHz minus 4-8 kHz
    rolloff  85 % energy roll-off frequency (log)
    peaky    how far the spectrum stands above its own smoothed envelope (stable partials = horizontal lines)
Per-feature AUC between two labels within a song: 0.5 = no separation, ~1 or ~0 = clean separation.

    python experiments/stage6/wash.py
"""

import json
import sys
from pathlib import Path

import librosa
import numpy as np
from scipy.ndimage import median_filter

sys.path.insert(0, str(Path(__file__).resolve().parent))
from insong_fingerprints import load  # noqa: E402

SR, NFFT, HOP = 44100, 4096, 441
PAIRS = [("crash1", "crash2"), ("crash1", "ride"), ("crash1", "china"), ("ride", "bell"), ("crash1", "hh_open"), ("ride", "hh_open")]
FEATS = ["top", "low", "rolloff", "peaky"]


def auc(a: np.ndarray, b: np.ndarray) -> float:
    a, b = a[~np.isnan(a)], b[~np.isnan(b)]
    return float(np.mean(a[:, None] > b[None, :]) + 0.5 * np.mean(a[:, None] == b[None, :]))


def features(S: np.ndarray, f: np.ndarray, times: np.ndarray) -> np.ndarray:
    fps = SR / HOP
    band = lambda P, lo, hi: P[(f >= lo) & (f < hi)].sum()
    rows = []
    sel = (f >= 2000) & (f < 16000)
    for t in times:
        P = S[:, int((t + 0.05) * fps) : int((t + 0.5) * fps)].mean(1)
        mid = band(P, 4000, 8000) + 1e-12
        L = 10 * np.log10(P[sel] + 1e-12)
        env = median_filter(L, size=61)  # ~650 Hz smoothing
        c = np.cumsum(P[sel]); ro = f[sel][np.searchsorted(c, 0.85 * c[-1])]
        rows.append([10 * np.log10(band(P, 12000, 16000) / mid + 1e-12), 10 * np.log10(band(P, 2000, 4000) / mid + 1e-12),
                     np.log(ro), np.mean(np.maximum(L - env, 0))])
    return np.array(rows)


def main() -> None:
    for s in json.loads(Path("benchmark/songs.json").read_text()):
        d = load(s["id"])
        keep = np.isin(d["labels"], ["crash1", "crash2", "china", "ride", "bell", "hh_open"])
        work = Path("work") / Path(s["audio"]).stem
        out = []
        for src, path in (("stem", work / "drums.BS-Roformer-SW.wav"),
                          ("mix", Path(json.loads((work / "transcription.BS-Roformer-SW.json").read_text())["audio"]))):
            y = librosa.load(path, sr=SR, mono=True)[0]
            S = np.abs(librosa.stft(y, n_fft=NFFT, hop_length=HOP)) ** 2
            f = librosa.fft_frequencies(sr=SR, n_fft=NFFT)
            X = features(S, f, d["times"][keep])
            lab = d["labels"][keep]
            for a, b in PAIRS:
                na, nb = np.sum(lab == a), np.sum(lab == b)
                if min(na, nb) < 4:
                    continue
                aucs = [auc(X[lab == a, k], X[lab == b, k]) for k in range(len(FEATS))]
                out.append(f"   {src} {a}({na}) vs {b}({nb}): " + "  ".join(f"{n} {v:.2f}" for n, v in zip(FEATS, aucs)))
        print(s["id"]); print("\n".join(out))


if __name__ == "__main__":
    main()
