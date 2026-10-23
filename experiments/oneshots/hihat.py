"""Hi-hats: one sample per label (x 3 loudness layers) flattens a sound that varies a lot within a song (how open the
hat is, tip vs shank, foot). Here: how much do hats vary, and does a small bank of hat sounds - each hit plays the
one closest to its own sound - render the hh sub-stem better?

Every hat hit gets a feature vector from its own audio on the hh sub-stem (+ separation residual): level-free log-mel
shape in 0-20 / 20-60 / 60-150 ms, plus the decay between the windows (open hats ring, closed ones do not).
Methods (samples built from training blocks only; every 4th 8 s block is held out, as in optimize.py):
  labels:   the viewer's kit (per label, loudness layers, median of the most typical hits)
  kK:       k-means on the features of all hat hits pooled (labels ignored), K clusters; per cluster the attack-aligned
            median of the 12 hits nearest its centre; a hit plays the cluster nearest to its features
  bank:     what the viewer ships (oneshots.hat_bank on training hits)
  medK:     same clusters, but the sample is the single hit nearest the centre (no median)
Score: per held-out hat hit, log-mel |dB| difference between render and hh sub-stem over 0-150 ms and 0-400 ms.
Gains: each hit's level relative to the sample's level, plus one scalar per method fitted on training hits.

    .venv/bin/python experiments/oneshots/hihat.py [song ...]
"""

import json
import sys
from pathlib import Path

import librosa
import numpy as np
from sklearn.cluster import KMeans
from sklearn.preprocessing import StandardScaler

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from drumscribe.parts.drums import oneshots as osh# noqa: E402
from optimize import blocks_mask  # noqa: E402

SR = osh.SR
WORK = Path("work")
OUT = WORK / "_oneshots"
SONGS = ["01 GO MY WAY!! ー藤田ことねCOVERー", "07. 「ねえ、言っちゃうよ。」", "04. いつだって僕らは", "Butter-Fly", "02. SUNFADED", "future"]
HATS = ("hh_closed", "hh_open", "hh_pedal")
WINS = [(0, 20), (20, 60), (60, 150)]
KS = (1, 2, 4, 8, 16)
MEL = librosa.filters.mel(sr=SR, n_fft=1024, n_mels=32, fmin=300, fmax=18000)


def features(y: np.ndarray, t: float) -> np.ndarray:
    a = int(t * SR)
    seg = y[a: a + int(0.16 * SR)]
    if len(seg) < int(0.16 * SR):
        seg = np.pad(seg, (0, int(0.16 * SR) - len(seg)))
    S = np.abs(librosa.stft(seg, n_fft=1024, hop_length=220, center=False)) ** 2
    M = np.log(MEL @ S + 1e-10)
    parts, lev = [], []
    for w0, w1 in WINS:
        f0, f1 = w0 * SR // 1000 // 220, max(w0 * SR // 1000 // 220 + 1, w1 * SR // 1000 // 220)
        m = M[:, f0:f1].mean(1)
        parts.append(m)
        lev.append(np.log(np.exp(m).sum()))
    ref = parts[0].max()
    return np.concatenate([p - ref for p in parts] + [np.diff(lev) * 4])


def sample_len(cs, gaps):
    return float(np.clip(np.median(gaps), 0.15, 0.7))


def hit_dist(R, X, onsets, win):
    n = max(1, int(win * SR / 512))
    out = []
    for t in onsets:
        a = int(round(t * SR / 512))
        r, x = R[:, a: a + n], X[:, a: a + n]
        floor = r.max() - osh.CMP_FLOOR
        d = np.maximum(x, floor) - np.maximum(r, floor)
        out.append((np.mean(np.abs(d)), np.mean(d)))
    return np.array(out)


def run(song: str) -> dict:
    d = WORK / song
    audio = osh.Audio.load(d)
    cands = osh.candidates(audio, osh.revised_hits(d))
    hats = sorted((c for l in HATS for c in cands.get(l, [])), key=lambda c: c.t)
    y = audio.source("resid", "hh")
    ym = y.mean(0)
    n = y.shape[1]
    mask = blocks_mask(n)
    test = np.array([not mask[min(int(c.t * SR), n - 1)] for c in hats])
    F = np.stack([features(ym, c.t) for c in hats])
    Fz = StandardScaler().fit(F[~test]).transform(F)
    lv = np.array([c.level for c in hats])
    lab = np.array([c.label for c in hats])
    # how much do hats vary: share of feature variance explained by label, by loudness, by neither
    res = {"song": song, "n": len(hats), "labels": {l: int((lab == l).sum()) for l in HATS}}
    tot = Fz.var(0).sum()
    within_label = sum(Fz[lab == l].var(0).sum() * (lab == l).sum() for l in HATS if (lab == l).any()) / len(hats)
    res["var_explained_by_label"] = round(1 - within_label / tot, 3)
    q = np.digitize(lv, np.quantile(lv, [1 / 3, 2 / 3]))
    within_lev = sum(Fz[q == j].var(0).sum() * (q == j).sum() for j in range(3)) / len(hats)
    res["var_explained_by_level_terciles"] = round(1 - within_lev / tot, 3)
    decay = F[:, -1] / 4  # log energy change 60-150 ms vs 20-60 ms
    res["decay_by_label"] = {l: [round(float(x), 2) for x in np.percentile(decay[lab == l], [10, 50, 90])] for l in HATS if (lab == l).any()}
    np.save(OUT / song / "hat_features.npy", np.column_stack([np.array([c.t for c in hats]), lv, F]))

    R = osh.logmel(ym)
    tr_idx = np.flatnonzero(~test)
    stem_times = np.array([c.t for c in hats])
    gaps = np.append(np.diff(stem_times), 1.0)

    def evaluate(kit_for_hit):
        """kit_for_hit: per hat hit (sample audio (2, L), sample level dB)."""
        ren = np.zeros_like(y)
        for c, (smp, slev) in zip(hats, kit_for_hit):
            a = int(round((c.t - osh.PRE) * SR))
            g = 10 ** ((c.level - slev) / 20)
            lo, hi = max(a, 0), min(a + smp.shape[1], n)
            ren[:, lo:hi] += g * smp[:, lo - a: hi - a]
        X = osh.logmel(ren.mean(0))
        out = {}
        for win in (0.15, 0.4):
            D = hit_dist(R, X, stem_times, win)
            off = np.median(D[~test, 1])  # one scalar gain per method, from training hits
            D2 = hit_dist(R, X - off, stem_times, win)
            out[f"{int(win * 1000)}ms"] = round(float(np.median(D2[test, 0])), 3)
        return out

    # labels: the viewer's kit, built from training hits only
    train_cands = {l: [c for c in cands[l] if mask[min(int(c.t * SR), n - 1)]] for l in HATS if l in cands}
    train_cands = {l: cs for l, cs in train_cands.items() if cs}
    kit = osh.build_kit(audio, train_cands, *osh.KIT_METHOD)
    per_hit = []
    for c in hats:
        L = osh.pick_layer(kit[c.label], c.level) if c.label in kit else osh.pick_layer(kit["hh_closed"], c.level)
        per_hit.append((L.audio, L.level))
    res["labels_kit"] = evaluate(per_hit)

    # what the viewer ships (oneshots.hat_bank: K = n // 25, small clusters merged), built from training hits only
    tb = osh.hat_bank(audio, train_cands)
    if tb:
        bank = tb[0]
        assign = bank.assign(np.stack([osh.hat_features(audio.mono["hh"], c.t) for c in hats]))
        res["bank"] = evaluate([(bank.layers[a].audio, bank.layers[a].level) for a in assign])
        res["bank_K"] = len(bank.layers)

    for K in KS:
        km = KMeans(K, n_init=10, random_state=0).fit(Fz[tr_idx])
        assign = km.predict(Fz)
        med, ex = {}, {}
        for k in range(K):
            members = tr_idx[km.labels_[tr_idx] == k] if False else tr_idx[assign[tr_idx] == k]
            dist = np.linalg.norm(Fz[members] - km.cluster_centers_[k], axis=1)
            near = members[np.argsort(dist)][: osh.MEDIAN_K]
            L = sample_len([hats[i] for i in members], gaps[members])
            cs = [hats[i] for i in near]
            med[k] = (osh.median_sample(y, cs, L), cs[0].level)
            ex[k] = (osh.cut_clean(y, osh.Cand(cs[0].i, "hh_open", cs[0].t, cs[0].level, gaps[near[0]], 0, 0, 0, False)) [:, : int(L * SR)],
                     cs[0].level)
        res[f"k{K}"] = evaluate([med[a] for a in assign])
        res[f"med{K}"] = evaluate([ex[a] for a in assign])
        res[f"k{K}_sizes"] = np.bincount(assign, minlength=K).tolist()
    print(json.dumps(res, ensure_ascii=False), flush=True)
    return res


if __name__ == "__main__":
    rows = [run(s) for s in (sys.argv[1:] or SONGS)]
    (OUT / "hihat.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
