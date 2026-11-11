"""Per song: do crash-family strokes and tom strokes fall into groups by themselves, do the groups match the labels,
are they an artefact (song section, a neighbouring cymbal's ring), and would they help someone labelling?

Crash family (crash 1 / crash 2 / china / splash): mean log spectrum 50-500 ms after the stroke, drum stem,
2-16 kHz in 1/24 octave, level removed -> PCA(6).  Toms: pitch from the drumsep toms sub-stem (yin, 0-150 ms;
the best source found in tom_pitch.py), log Hz.

For each song and each of the two:
    n, label counts
    structure   silhouette of the best 2-3 group Gaussian mixture (0 = no grouping, >0.25 = visible groups),
                and the number of groups BIC prefers (1 = no structure)
    agreement   ARI of those groups with the labels (only where >= 2 kinds have >= 4 strokes)
    section     ARI of the groups with the song's quarter (1st..4th part): high = groups follow sections, not sound
    context     share of strokes with another cymbal sounding in the 500 ms before, per group (contamination)
    assisted    k samples per kind, every other stroke takes the label of the nearest group centre:
                accuracy vs "everything is the most common kind" (30 random draws)

GO MY WAY!! has no reference score: its labels are the user's own samples (edit log), plus the current labels.

    python experiments/stage6/insong_groups.py
"""

import json
import sys
from collections import Counter
from pathlib import Path

import librosa
import numpy as np
from sklearn.decomposition import PCA
from sklearn.metrics import adjusted_rand_score, silhouette_score
from sklearn.mixture import GaussianMixture
from sklearn.preprocessing import StandardScaler

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from insong_fingerprints import TOM_ORDER, bands, load  # noqa: E402

SR, NFFT, HOP = 44100, 4096, 441
B = bands(2000, 16000, 24)
CRASHY = ["crash1", "crash2", "china", "splash"]
GMW = "01 GO MY WAY!! ー藤田ことねCOVERー"


def crash_matrix(stem: Path, times: np.ndarray) -> np.ndarray:
    y = librosa.load(stem, sr=SR, mono=True)[0]
    S = np.abs(librosa.stft(y, n_fft=NFFT, hop_length=HOP)) ** 2
    f = librosa.fft_frequencies(sr=SR, n_fft=NFFT)
    P = np.stack([S[(f >= a) & (f < b)].sum(0) for a, b in B])
    fps = SR / HOP
    X = []
    for t in times:
        v = 10 * np.log10(P[:, int((t + 0.05) * fps) : int((t + 0.5) * fps)].mean(1) + 1e-12)
        X.append(v - v.mean())
    return PCA(n_components=6, random_state=0).fit_transform(StandardScaler().fit_transform(np.array(X)))


def tom_matrix(toms_stem: Path, times: np.ndarray) -> np.ndarray:
    y = librosa.load(toms_stem, sr=22050, mono=True)[0]
    out = []
    for t in times:
        seg = y[int(t * 22050) : int((t + 0.15) * 22050)]
        out.append(np.median(librosa.yin(seg, fmin=50, fmax=400, sr=22050, frame_length=2048)) if len(seg) >= 2048 else np.nan)
    p = np.log(np.array(out))
    return p[:, None]


def structure(Z: np.ndarray, max_k: int = 3):
    """(best k by BIC among 1..max_k, silhouette and labels of the best 2..max_k mixture)."""
    fits = {k: GaussianMixture(k, n_init=5, random_state=0).fit(Z) for k in range(1, max_k + 1)}
    bic = {k: g.bic(Z) for k, g in fits.items()}
    best = min(bic, key=bic.get)
    cand = {k: fits[k].predict(Z) for k in range(2, max_k + 1)}
    sil = {k: silhouette_score(Z, lab) if len(set(lab)) > 1 else -1 for k, lab in cand.items()}
    kk = max(sil, key=sil.get)
    return best, sil[kk], cand[kk], kk


def assisted(Z: np.ndarray, y: np.ndarray, k: int, reps: int = 30, seed: int = 0):
    """k samples per kind -> nearest-centre labels for the rest; (accuracy, majority baseline)."""
    rng = np.random.default_rng(seed)
    kinds = [c for c, n in Counter(y).items() if n > k]
    if len(kinds) < 2:
        return None
    accs, base = [], []
    for _ in range(reps):
        picked = {c: rng.choice(np.where(y == c)[0], k, replace=False) for c in kinds}
        cent = {c: Z[i].mean(0) for c, i in picked.items()}
        taken = np.concatenate(list(picked.values()))
        rest = np.array([i for i in range(len(y)) if i not in set(taken) and y[i] in kinds])
        pred = np.array([min(cent, key=lambda c: np.sum((Z[i] - cent[c]) ** 2)) for i in rest])
        accs.append(np.mean(pred == y[rest]))
        base.append(max(Counter(y[rest]).values()) / len(rest))
    return float(np.mean(accs)), float(np.mean(base))


def report(name: str, kind: str, Z: np.ndarray, y: np.ndarray, times: np.ndarray, other_cym: np.ndarray, k_samples: int) -> dict:
    ok = ~np.isnan(Z).any(1)
    Z, y, times = Z[ok], y[ok], times[ok]
    if len(y) < 8:
        print(f"  {name:16s} {kind}: too few ({len(y)})")
        return {}
    best_k, sil, groups, kk = structure(Z)
    c = Counter(y)
    kinds = [l for l, n in c.items() if n >= 4]
    agree = adjusted_rand_score(y[np.isin(y, kinds)], groups[np.isin(y, kinds)]) if len(kinds) >= 2 else None
    quarter = np.digitize(times, np.quantile(times, [0.25, 0.5, 0.75]))
    sect = adjusted_rand_score(quarter, groups)
    ctx = [np.mean([np.any((other_cym > t - 0.5) & (other_cym < t - 0.02)) for t in times[groups == g]]) for g in range(kk)]
    ass = assisted(Z, y, k_samples)
    print(f"  {name:16s} {kind}: n={len(y):3d} {dict(c.most_common())}")
    print(f"      structure: BIC prefers {best_k} group(s); silhouette ({kk} groups) {sil:.2f}"
          + (f" | groups vs labels ARI {agree:.2f}" if agree is not None else " | only one kind labelled")
          + f" | groups vs song quarter ARI {sect:.2f} | another cymbal ringing before: " + ", ".join(f"{v:.0%}" for v in ctx))
    if ass:
        print(f"      assisted ({k_samples} samples per kind): {ass[0]:.0%} vs majority {ass[1]:.0%}")
    return {"n": len(y), "best_k": best_k, "sil": sil, "agree": agree, "sect": sect, "assisted": ass}


def benchmark_song(s: dict) -> None:
    d = load(s["id"])
    work = Path("work") / Path(s["audio"]).stem
    cym_all = d["times"][np.isin(d["labels"], CRASHY + ["ride", "bell", "hh_open"])]
    m = np.isin(d["labels"], CRASHY)
    if m.sum() >= 8:
        report(s["id"], "crash", crash_matrix(work / "drums.BS-Roformer-SW.wav", d["times"][m]), d["labels"][m], d["times"][m], cym_all, 3)
    m = np.isin(d["labels"], TOM_ORDER)
    toms_stem = next((work / "drumsep").glob("*(toms)*.wav"))
    if m.sum() >= 8:
        report(s["id"], "toms", tom_matrix(toms_stem, d["times"][m]), d["labels"][m], d["times"][m], np.array([]), 2)


def gmw() -> None:
    from drumscribe.parts.drums import revision
    from drumscribe.parts.drums.events import Transcription
    from drumscribe.core import song as core_song
    from drumscribe.core import paths as lib_paths

    d = lib_paths.WORK / GMW
    tr, info, _ = revision.apply(d, Transcription.load(core_song.transcription_path(d)))
    lab = np.array([i["label"] for i in info])
    src = np.array([i["source"] for i in info])
    t = np.array([h.time for h in tr.hits])
    name = {"crash": "crash1", "china": "china", "splash": "splash"}
    m = np.isin(lab, list(name))
    y = np.array([name[l] if s == "taught" else "?" for l, s in zip(lab[m], src[m])])
    Z = crash_matrix(next(d.glob("drums*.wav")), t[m])
    print(f"  {'GO MY WAY!!':16s} crash: n={m.sum()} (your samples: {dict(Counter(y[y != '?']))}, the rest unconfirmed)")
    best_k, sil, groups, kk = structure(Z)
    taught = y != "?"
    print(f"      structure: BIC prefers {best_k} group(s); silhouette ({kk} groups) {sil:.2f}; "
          f"your samples vs groups ARI {adjusted_rand_score(y[taught], groups[taught]):.2f}; "
          + "; ".join(f"group {g}: {dict(Counter(y[(groups == g) & taught]))} + {np.sum((groups == g) & ~taught)} unconfirmed" for g in range(kk)))
    ass = assisted(Z[taught], y[taught], 3)
    if ass:
        print(f"      assisted on your samples (3 per kind): {ass[0]:.0%} vs majority {ass[1]:.0%}")
    m = np.char.startswith(lab.astype(str), "tom")
    toms_stem = next((d / "drumsep").glob("*(toms)*.wav"))
    Zt = tom_matrix(toms_stem, t[m])
    ok = ~np.isnan(Zt[:, 0])
    best_k, sil, groups, kk = structure(Zt[ok])
    hz = np.exp(Zt[ok, 0])
    print(f"  {'GO MY WAY!!':16s} toms: n={ok.sum()} current labels {dict(Counter(lab[m]))}; BIC prefers {best_k}; silhouette ({kk}) {sil:.2f}; "
          + "; ".join(f"group {g}: median {np.median(hz[groups == g]):.0f} Hz, n={np.sum(groups == g)}" for g in range(kk)))


def main() -> None:
    for s in json.loads(Path("benchmark/songs.json").read_text()):
        benchmark_song(s)
    gmw()


if __name__ == "__main__" and len(sys.argv) == 1:
    main()


def find_similar() -> None:
    """'Find similar': the user picks one stroke they are sure of; the song's strokes of the same family are ranked by
    distance to it. Precision@5/10 of the top of that list (same label) vs the label's share (what a random pick gets).
    Seeds = every stroke of the rarer kinds; averaged per song and kind."""
    songs = json.loads(Path("benchmark/songs.json").read_text())

    def prec(Z, y, kinds, extra=""):
        for kind in kinds:
            seeds = np.where(y == kind)[0]
            if len(seeds) < 3:
                continue
            p5, p10 = [], []
            for s in seeds:
                dist = np.sum((Z - Z[s]) ** 2, 1)
                dist[s] = np.inf
                order = np.argsort(dist)
                p5.append(np.mean(y[order[:5]] == kind))
                p10.append(np.mean(y[order[:10]] == kind))
            share = (np.sum(y == kind) - 1) / (len(y) - 1)
            print(f"    {extra}{kind:10s} n={len(seeds):3d}  top-5 {np.mean(p5):.0%}  top-10 {np.mean(p10):.0%}  (share {share:.0%}, lift x{np.mean(p10) / max(share, 1e-6):.1f})")

    print("crash family (drum stem spectrum 50-500 ms):")
    for s in songs:
        d = load(s["id"])
        m = np.isin(d["labels"], CRASHY)
        y = d["labels"][m]
        rare = [k for k, n in Counter(y).items() if n >= 3 and k != "crash1"]
        if not rare:
            continue
        work = Path("work") / Path(s["audio"]).stem
        Z = crash_matrix(work / "drums.BS-Roformer-SW.wav", d["times"][m])
        print(f"  {s['id']}")
        prec(Z, y, rare)
    print("toms, floor vs rack (toms sub-stem pitch):")
    for s in songs:
        d = load(s["id"])
        m = np.isin(d["labels"], TOM_ORDER)
        if m.sum() < 8:
            continue
        work = Path("work") / Path(s["audio"]).stem
        Z = tom_matrix(next((work / "drumsep").glob("*(toms)*.wav")), d["times"][m])
        ok = ~np.isnan(Z[:, 0])
        y = np.array(["floor" if l in ("floor_hi", "floor_lo") else "rack" for l in d["labels"][m]])[ok]
        print(f"  {s['id']}")
        prec(Z[ok], y, ["floor", "rack"])


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "similar":
    find_similar()
