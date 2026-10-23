"""Exemplar-template NMFD: learn per-song timbre templates from isolated hits, then decompose the drum stem.

For each coarse class, take hits that ADTOF detected with no other hit nearby (an "isolated" exemplar),
average their spectrogram patches into a template, and run NMF deconvolution with these templates fixed
(plus a few free components to absorb everything else). Peaks of each class's activation are hits.

    .venv/bin/python experiments/stage3/exemplar_nmfd.py
"""

import collections
import json
from pathlib import Path

import librosa
import mir_eval
import numpy as np

from drumscribe.dev.analyze import load_reference
from drumscribe.dev.evaluate import GM_TO_CLASS
from drumscribe.parts.drums.events import INSTRUMENTS, Transcription

SR, HOP, NFFT, NMELS = 22050, 256, 2048, 128
FPS = SR / HOP
T = 16          # template length in frames (~186 ms)
N_FREE = 4      # free components absorbing un-modelled sounds
ISO_BEFORE, ISO_AFTER = 0.06, 0.18  # no other hit within this window -> isolated exemplar


def spectrogram(path: Path) -> np.ndarray:
    y, _ = librosa.load(path, sr=SR, mono=True)
    return librosa.feature.melspectrogram(y=y, sr=SR, n_fft=NFFT, hop_length=HOP, n_mels=NMELS, power=1.0) + 1e-9


def exemplars(tr: Transcription, V: np.ndarray, max_n: int = 30) -> tuple[dict[str, np.ndarray], dict[str, int]]:
    times = np.array([h.time for h in tr.hits])
    templates, counts = {}, {}
    for c in INSTRUMENTS:
        iso = []
        for h in tr.hits:
            if h.inst != c:
                continue
            others = times[(times > h.time - ISO_BEFORE) & (times < h.time + ISO_AFTER)]
            if len(others) == 1:  # only itself
                iso.append(h)
        iso.sort(key=lambda h: -h.confidence)
        patches = []
        for h in iso[:max_n]:
            a = int(round(h.time * FPS)) - 1
            if a >= 0 and a + T <= V.shape[1]:
                p = V[:, a : a + T]
                patches.append(p / p.sum())
        counts[c] = len(patches)
        if patches:
            templates[c] = np.median(np.stack(patches), 0)
    return templates, counts


def nmfd(V: np.ndarray, W_fixed: list[np.ndarray], n_free: int, iters: int = 40, seed: int = 0) -> np.ndarray:
    """KL NMF deconvolution. W_fixed: list of (F, T) templates kept fixed; free templates are learned.
    Returns activations H, shape (K, N)."""
    rng = np.random.default_rng(seed)
    F, N = V.shape
    W = [w.copy() for w in W_fixed] + [rng.random((F, T)) + 0.1 for _ in range(n_free)]
    W = [w / w.sum() for w in W]
    K = len(W)
    H = rng.random((K, N)) * V.mean() + 1e-6

    def recon():
        L = np.full_like(V, 1e-9)
        for k in range(K):
            for t in range(T):
                L[:, t:] += np.outer(W[k][:, t], H[k, : N - t])
        return L

    ones = np.ones_like(V)
    for it in range(iters):
        R = V / recon()
        for k in range(K):
            num = np.zeros(N)
            den = np.zeros(N)
            for t in range(T):
                num[: N - t] += W[k][:, t] @ R[:, t:]
                den[: N - t] += W[k][:, t].sum()
            H[k] *= num / np.maximum(den, 1e-9)
        if n_free:
            R = V / recon()
            for k in range(len(W_fixed), K):
                for t in range(T):
                    Hs = np.zeros(N)
                    Hs[t:] = H[k, : N - t]
                    W[k][:, t] *= (R @ Hs) / max(Hs.sum(), 1e-9)
                W[k] /= W[k].sum()
    return H


def peaks(act: np.ndarray, thr: float) -> np.ndarray:
    a = act / (np.percentile(act, 99.5) + 1e-9)
    loc = (a[1:-1] > a[:-2]) & (a[1:-1] >= a[2:]) & (a[1:-1] > thr)
    idx = np.where(loc)[0] + 1
    # suppress peaks closer than 40 ms, keep the larger
    keep = []
    for i in idx:
        if keep and (i - keep[-1]) / FPS < 0.04:
            if a[i] > a[keep[-1]]:
                keep[-1] = i
        else:
            keep.append(i)
    return np.array(keep) / FPS


def main() -> None:
    total = collections.defaultdict(list)
    for song in json.loads(Path("benchmark/songs.json").read_text()):
        work = Path("work") / Path(song["audio"]).stem
        tr = Transcription.load(work / "transcription.BS-Roformer-SW.json")
        ref = load_reference(Path(song["reference"]), tr)
        ref_t = {c: np.array(sorted(t for t, p in ref.notes if GM_TO_CLASS.get(p) == c)) for c in INSTRUMENTS}
        V = spectrogram(work / "drums.BS-Roformer-SW.wav")
        templ, counts = exemplars(tr, V)
        classes = [c for c in INSTRUMENTS if c in templ]
        H = nmfd(V, [templ[c] for c in classes], N_FREE)
        print(f"\n== {song['title']}  exemplars per class: {counts}")
        print(f"   {'class':7} {'ADTOF F1':>9} {'NMFD F1 (best thr)':>19} {'thr':>5} {'NMFD F1 @0.15':>14}")
        for k, c in enumerate(classes):
            adt = mir_eval.onset.f_measure(ref_t[c], np.array([h.time for h in tr.hits if h.inst == c]), window=0.05)[0]
            # NMFD onsets: activation peaks; onset ~ frame of the template start (+1 frame lead used when cutting)
            scores = {thr: mir_eval.onset.f_measure(ref_t[c], peaks(H[k], thr) + 1 / FPS, window=0.05)[0] for thr in (0.05, 0.1, 0.15, 0.2, 0.3, 0.4)}
            best = max(scores, key=scores.get)
            total[c].append((adt, scores[best], scores[0.15]))
            print(f"   {c:7} {adt:9.2f} {scores[best]:19.2f} {best:5.2f} {scores[0.15]:14.2f}")
    print("\n== mean over songs")
    for c, rows in total.items():
        r = np.array(rows)
        print(f"   {c:7} ADTOF {r[:, 0].mean():.2f}   NMFD best-thr {r[:, 1].mean():.2f}   NMFD @0.15 {r[:, 2].mean():.2f}")


if __name__ == "__main__":
    main()
