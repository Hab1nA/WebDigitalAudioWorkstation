"""In-song spectral fingerprints for cymbals (incl. crash 1 / crash 2) and toms, from the drum stem AND the mix.

Every reference stroke is snapped to the real onset (the nearest detected hit, else the onset-strength peak),
then described by the energy the stroke ADDED: power spectrum just after the onset minus just before it.
Subtracting the "before" part removes what was already sounding (vocals, guitars, an earlier cymbal's ring),
which is what should make the mix usable at all.

    cymbal fingerprint   2-18 kHz in 1/12-octave bands, log added energy, shape only (max band = 0 dB),
                         over 30-200 ms after the onset (cut short at the next onset of any instrument),
                         plus a decay value (added energy 200-400 ms vs 30-200 ms, only when nothing else starts)
    tom fingerprint      50 Hz - 1 kHz in 1/24-octave bands, same "added energy" idea, 20-150 ms

The reference labels may be wrong, so nothing here treats them as truth: clustering is done without them and the
labels are only compared afterwards; strokes whose nearest neighbours (by fingerprint) overwhelmingly carry another
label are listed for listening.

    python experiments/stage6/insong_fingerprints.py build      # per-song caches (slow: STFTs of stem + mix)
    python experiments/stage6/insong_fingerprints.py cymbals    # in-song separability / clustering, stem vs mix
    python experiments/stage6/insong_fingerprints.py toms
    python experiments/stage6/insong_fingerprints.py suspects   # strokes whose label disagrees with the sound
"""

import json
import sys
from collections import Counter
from pathlib import Path

import librosa
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from drumscribe.dev.analyze import load_reference  # noqa: E402
from drumscribe.parts.drums.events import Transcription  # noqa: E402

SR, NFFT, HOP = 44100, 4096, 441  # 10 ms frames, 10.8 Hz bins
CACHE = Path("experiments/stage6/cache_fp")
CYM = {42: "hh_closed", 46: "hh_open", 49: "crash1", 57: "crash2", 52: "china", 55: "splash", 51: "ride", 59: "ride", 53: "bell"}
TOM = {50: "tom_hi", 48: "tom_himid", 47: "tom_lowmid", 45: "tom_low", 43: "floor_hi", 41: "floor_lo"}
TOM_ORDER = ["floor_lo", "floor_hi", "tom_low", "tom_lowmid", "tom_himid", "tom_hi"]  # low -> high pitch


def bands(lo: float, hi: float, per_oct: int) -> list[tuple[float, float]]:
    edges = lo * 2 ** (np.arange(0, np.log2(hi / lo) * per_oct + 1) / per_oct)
    return list(zip(edges[:-1], edges[1:]))


CYM_BANDS = bands(2000, 18000, 12)
TOM_BANDS = bands(50, 1000, 24)


def band_power(path: Path) -> tuple[np.ndarray, np.ndarray]:
    y = librosa.load(path, sr=SR, mono=True)[0]
    S = np.abs(librosa.stft(y, n_fft=NFFT, hop_length=HOP)) ** 2
    f = librosa.fft_frequencies(sr=SR, n_fft=NFFT)
    pick = lambda bs: np.stack([S[(f >= a) & (f < b)].sum(0) for a, b in bs])
    return pick(CYM_BANDS).astype(np.float32), pick(TOM_BANDS).astype(np.float32)


def added(P: np.ndarray, t: float, a: float, b: float, nxt: float) -> np.ndarray:
    """Mean power over [t+a, min(t+b, next onset)] minus mean over [t-60 ms, t-10 ms], floored at a tiny value."""
    fps = SR / HOP
    i0, i1 = int((t + a) * fps), int(min(t + b, nxt - 0.01) * fps)
    i1 = max(i1, i0 + 2)
    pre = P[:, max(0, int((t - 0.06) * fps)) : max(1, int((t - 0.01) * fps))].mean(1)
    return np.maximum(P[:, i0:i1].mean(1) - pre, 1e-12)


def fingerprints(P_cym: np.ndarray, P_tom: np.ndarray, times: np.ndarray, onsets: np.ndarray):
    cym, tom, decay, level = [], [], [], []
    for t in times:
        later = onsets[onsets > t + 0.025]
        nxt = later[0] if len(later) else t + 1
        c = 10 * np.log10(added(P_cym, t, 0.03, 0.2, nxt))
        cym.append(c - c.max())
        level.append(c.max())
        tm = 10 * np.log10(added(P_tom, t, 0.02, 0.15, nxt))
        tom.append(tm - tm.max())
        if nxt > t + 0.4:  # decay only where nothing else starts within 400 ms
            late = 10 * np.log10(added(P_cym, t, 0.2, 0.4, nxt).sum())
            decay.append(late - 10 * np.log10(10 ** (c / 10).sum()))
        else:
            decay.append(np.nan)
    return np.array(cym), np.array(tom), np.array(decay), np.array(level)


def snap(ref_t: float, det: np.ndarray, env: np.ndarray, fps: float) -> float:
    if len(det):
        k = np.argmin(np.abs(det - ref_t))
        if abs(det[k] - ref_t) < 0.04:
            return float(det[k])
    a, b = int((ref_t - 0.03) * fps), int((ref_t + 0.03) * fps) + 1
    return (a + int(np.argmax(env[max(0, a):b]))) / fps if b > a else ref_t


def build() -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    for s in json.loads(Path("benchmark/songs.json").read_text()):
        out = CACHE / f"{s['id']}.npz"
        if out.exists():
            continue
        work = Path("work") / Path(s["audio"]).stem
        tr = Transcription.load(work / "transcription.BS-Roformer-SW.json")
        ref = load_reference(Path(s["reference"]), tr, s.get("mask"))
        stem = work / "drums.BS-Roformer-SW.wav"
        y = librosa.load(stem, sr=22050, mono=True)[0]
        env = librosa.onset.onset_strength(y=y, sr=22050, hop_length=110)
        det = np.array(sorted(h.time for h in tr.hits))
        notes = [(t, p) for t, p in ref.notes if p in CYM or p in TOM]
        times = np.array([snap(t, det, env, 22050 / 110) for t, _ in notes])
        labels = np.array([CYM.get(p) or TOM.get(p) for _, p in notes])
        ref_onsets = np.array(sorted({round(t, 3) for t, _ in ref.notes}))
        onsets = np.array(sorted(set(np.round(det, 3)) | set(np.round(ref_onsets, 3))))
        # other strokes at the same moment (they colour the fingerprint): kick / snare / tom / cymbal in the reference
        with_kick = np.array([any(abs(t2 - t) < 0.03 and p2 in (35, 36) for t2, p2 in ref.notes) for t, _ in notes])
        with_snare = np.array([any(abs(t2 - t) < 0.03 and p2 in (37, 38, 40) for t2, p2 in ref.notes) for t, _ in notes])
        res = {}
        for name, path in (("stem", stem), ("mix", Path(tr.audio))):
            Pc, Pt = band_power(path)
            c, tm, dec, lev = fingerprints(Pc, Pt, times, onsets)
            res.update({f"{name}_cym": c, f"{name}_tom": tm, f"{name}_decay": dec, f"{name}_level": lev})
        np.savez(out, times=times, labels=labels, ref_times=np.array([t for t, _ in notes]), with_kick=with_kick,
                 with_snare=with_snare, **res)
        print(s["id"], len(times), Counter(labels).most_common())


def load(sid: str) -> dict:
    return dict(np.load(CACHE / f"{sid}.npz", allow_pickle=True))


def knn_consistency(X: np.ndarray, y: np.ndarray, k: int = 5) -> tuple[float, np.ndarray]:
    """Leave-one-out k-NN within the song: share of strokes whose neighbours' majority label is their own label."""
    from sklearn.decomposition import PCA
    from sklearn.preprocessing import StandardScaler

    Z = StandardScaler().fit_transform(X)
    Z = PCA(n_components=min(12, Z.shape[1], len(Z) - 1), random_state=0).fit_transform(Z)
    D = ((Z[:, None, :] - Z[None, :, :]) ** 2).sum(-1)
    np.fill_diagonal(D, np.inf)
    nn = np.argsort(D, 1)[:, :k]
    pred = np.array([Counter(y[row]).most_common(1)[0][0] for row in nn])
    return float(np.mean(pred == y)), nn


def cluster_ari(X: np.ndarray, y: np.ndarray) -> float:
    from sklearn.cluster import AgglomerativeClustering
    from sklearn.decomposition import PCA
    from sklearn.metrics import adjusted_rand_score
    from sklearn.preprocessing import StandardScaler

    Z = PCA(n_components=min(12, X.shape[1], len(X) - 1), random_state=0).fit_transform(StandardScaler().fit_transform(X))
    lab = AgglomerativeClustering(n_clusters=len(set(y)), linkage="ward").fit_predict(Z)
    return float(adjusted_rand_score(y, lab))


def _subset(d: dict, keep: set[str], min_n: int = 5):
    c = Counter(d["labels"])
    ok = np.array([l in keep and c[l] >= min_n for l in d["labels"]])
    return ok


def cymbals() -> None:
    songs = [s["id"] for s in json.loads(Path("benchmark/songs.json").read_text())]
    views = {"all cymbals incl. hats": {"hh_closed", "hh_open", "crash1", "crash2", "china", "splash", "ride", "bell"},
             "cymbals without hats": {"crash1", "crash2", "china", "splash", "ride", "bell"}}
    for vname, keep in views.items():
        print(f"\n=== {vname}: in-song agreement of labels with the sound (5-NN leave-one-out) / clustering ARI")
        for sid in songs:
            d = load(sid)
            ok = _subset(d, keep)
            y = d["labels"][ok]
            if len(set(y)) < 2:
                continue
            base = Counter(y).most_common(1)[0][1] / len(y)
            parts = []
            for src in ("stem", "mix"):
                acc, _ = knn_consistency(d[f"{src}_cym"][ok], y)
                parts.append(f"{src} kNN {acc:.0%} ARI {cluster_ari(d[f'{src}_cym'][ok], y):.2f}")
            acc, _ = knn_consistency(np.hstack([d["stem_cym"][ok], d["mix_cym"][ok]]), y)
            print(f"  {sid:15s} n={len(y):4d} majority {base:.0%} | " + " | ".join(parts) + f" | stem+mix kNN {acc:.0%}  "
                  + str(dict(Counter(y).most_common())))
    print("\n=== crash 1 vs crash 2 (songs that use both)")
    for sid in songs:
        d = load(sid)
        ok = np.isin(d["labels"], ["crash1", "crash2"])
        y = d["labels"][ok]
        c = Counter(y)
        if min(c.get("crash1", 0), c.get("crash2", 0)) < 5:
            continue
        for src in ("stem", "mix"):
            acc, _ = knn_consistency(d[f"{src}_cym"][ok], y)
            print(f"  {sid:15s} {src}: 5-NN {acc:.0%} (majority {max(c.values()) / len(y):.0%}), ARI {cluster_ari(d[f'{src}_cym'][ok], y):.2f}  {dict(c)}")


if __name__ == "__main__":
    {"build": build, "cymbals": cymbals}[sys.argv[1]]()
