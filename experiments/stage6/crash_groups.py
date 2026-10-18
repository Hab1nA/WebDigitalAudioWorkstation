"""Do a song's crashes fall into groups by themselves, regardless of the crash 1 / crash 2 labels?
Mean log spectrum 50-500 ms after each crash (2-16 kHz, 1/24 octave, level removed) -> PCA -> Gaussian mixtures with
1-3 components (BIC picks), then compare the 2-group split with the labels.

    python experiments/stage6/crash_groups.py <song id> [<song id> ...]
"""

import json
import sys
from collections import Counter
from pathlib import Path

import librosa
import numpy as np
from sklearn.decomposition import PCA
from sklearn.metrics import adjusted_rand_score
from sklearn.mixture import GaussianMixture
from sklearn.preprocessing import StandardScaler

sys.path.insert(0, str(Path(__file__).resolve().parent))
from insong_fingerprints import bands, load  # noqa: E402

SR, NFFT, HOP = 44100, 4096, 441
B = bands(2000, 16000, 24)


def crash_spectra(sid: str, src: str):
    d = load(sid)
    keep = np.isin(d["labels"], ["crash1", "crash2", "china", "splash"])
    song = next(s for s in json.loads(Path("benchmark/songs.json").read_text()) if s["id"] == sid)
    work = Path("work") / Path(song["audio"]).stem
    path = work / "drums.BS-Roformer-SW.wav" if src == "stem" else Path(json.loads((work / "transcription.BS-Roformer-SW.json").read_text())["audio"])
    y = librosa.load(path, sr=SR, mono=True)[0]
    S = np.abs(librosa.stft(y, n_fft=NFFT, hop_length=HOP)) ** 2
    f = librosa.fft_frequencies(sr=SR, n_fft=NFFT)
    P = np.stack([S[(f >= a) & (f < b)].sum(0) for a, b in B])
    fps = SR / HOP
    X = []
    for t in d["times"][keep]:
        v = 10 * np.log10(P[:, int((t + 0.05) * fps) : int((t + 0.5) * fps)].mean(1) + 1e-12)
        X.append(v - v.mean())
    return np.array(X), d["labels"][keep], d["times"][keep]


def main(sids: list[str]) -> None:
    for sid in sids:
        for src in ("stem", "mix"):
            X, y, t = crash_spectra(sid, src)
            Z = PCA(n_components=6, random_state=0).fit_transform(StandardScaler().fit_transform(X))
            bic = {k: GaussianMixture(k, n_init=5, random_state=0).fit(Z).bic(Z) for k in (1, 2, 3)}
            g = GaussianMixture(2, n_init=5, random_state=0).fit(Z)
            lab = g.predict(Z)
            comp = {c: dict(Counter(y[lab == c])) for c in (0, 1)}
            only12 = np.isin(y, ["crash1", "crash2"])
            print(f"{sid:9s} {src}: BIC best k={min(bic, key=bic.get)} ({', '.join(f'{k}:{v:.0f}' for k, v in bic.items())})"
                  f"  2 groups vs labels ARI {adjusted_rand_score(y[only12], lab[only12]):.2f}  groups: {comp}")


if __name__ == "__main__":
    main(sys.argv[1:])
