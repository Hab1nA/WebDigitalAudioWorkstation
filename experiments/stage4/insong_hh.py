"""Song-specific open/closed hi-hat classification.

Every strategy sees only one song at a time and the same features: spectral hit features (drum stem),
standardised and PCA-reduced within the song. Labels for training come from:

  global     the cross-song cymbal model trained on the other songs only (leave-one-song-out)
  bootstrap  no user input: hats followed by a long gap (decay measurable) are split open/closed by their
             decay within the song; a classifier trained on them labels the rest
  random-k   k reference labels per class drawn at random (a user labelling arbitrary hits)
  combo-k    active-k labels, but the classifier also gets the cross-song model's P(open) as a feature,
             so songs where the global model is already right keep that prior
  active-k   the program asks about 2k hits: k cluster medoids (coverage) + the k hats most likely to be
             open (longest decay among hats followed by a gap), labelled from the reference

Scored on the song's reference-labelled hats, excluding the hits used as labels.
"""

import collections
import contextlib
import io
import json
import sys
from pathlib import Path

import numpy as np
from sklearn.cluster import KMeans
from sklearn.decomposition import PCA
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import balanced_accuracy_score
from sklearn.preprocessing import StandardScaler

sys.path.insert(0, str(Path(__file__).parents[1] / "stage2"))
with contextlib.redirect_stdout(io.StringIO()):
    from substem_diag import energy, load_stems, ref_fine
from drumscribe.dev.analyze import load_reference, unmasked
from drumscribe.parts.drums.events import Transcription
from drumscribe.parts.drums.substems import load_substems, split_drums
from drumscribe.dev import fine_train
from drumscribe.parts.drums.timbre import fine
from drumscribe.parts.drums.timbre.features import hit_features, snippet

HH = {"hh_closed", "hh_open"}
LONG_GAP = 0.15


def song_data(song):
    work = Path("work") / Path(song["audio"]).stem
    tr = Transcription.load(work / "transcription.BS-Roformer-SW.json")
    ref = load_reference(Path(song["reference"]), tr, song.get("mask"))
    tr = unmasked(tr, ref)
    rt = np.array([t for t, _ in ref.notes])
    with contextlib.redirect_stdout(io.StringIO()):
        st = load_stems(work)
    cym = sorted([h for h in tr.hits if h.inst in ("hihat", "cymbal")], key=lambda h: h.time)
    times = np.array([h.time for h in cym])
    gap = np.append(np.diff(times), 1.0)
    # hi-hat family = what the pipeline currently calls a hi-hat
    sel = [i for i, h in enumerate(cym) if (h.fine in HH) or (h.fine is None and h.inst == "hihat")]
    ev = [cym[i] for i in sel]
    drums = sum(st.values())
    X = np.stack([hit_features(snippet(drums, h.time)) for h in ev])
    X = PCA(n_components=min(20, len(ev) - 1), random_state=0).fit_transform(StandardScaler().fit_transform(X))
    decay = np.array([energy(st["hh"], h.time, 0.06, 0.15) - energy(st["hh"], h.time, -0.005, 0.03) for h in ev])
    y = np.array([ref_fine(ref, rt, h.time, HH) for h in ev], dtype=object)
    paths = split_drums(work / "drums.BS-Roformer-SW.wav", work / "drumsep")
    Fc = fine.cymbal_features(ev, load_substems(paths, fine.SR))
    Xtr, ytr, _, _ = fine_train._training_rows(song, Transcription.load(work / "transcription.BS-Roformer-SW.json"), paths)
    return dict(X=X, y=y, decay=decay, gap=gap[sel], Fc=Fc, train=(Xtr, ytr))


def lr():
    return LogisticRegression(C=0.3, max_iter=3000, class_weight="balanced")


def score(pred, y, exclude=()):
    m = np.array([v is not None for v in y])
    m[list(exclude)] = False
    yt, p = y[m].astype(str), np.asarray(pred)[m].astype(str)
    return np.mean(p == yt), balanced_accuracy_score(yt, p) if len(set(yt)) > 1 else np.nan


def bootstrap(d):
    """Split well-separated hats (long gap after) by decay with a 2-means in 1-D, train, predict all."""
    seeds = np.where(d["gap"] >= LONG_GAP)[0]
    if len(seeds) < 8:
        return d["glob"]
    x = d["decay"][seeds]
    km = KMeans(2, n_init=10, random_state=0).fit(x[:, None])
    hi = int(np.argmax(km.cluster_centers_[:, 0]))
    # keep only seeds clearly on one side: distance to own centre < distance to the other / 2
    dist = np.abs(x[:, None] - km.cluster_centers_[:, 0][None])
    own = dist[np.arange(len(x)), km.labels_]
    other = dist[np.arange(len(x)), 1 - km.labels_]
    keep = own < other / 2
    lab = np.where(km.labels_ == hi, "hh_open", "hh_closed")[keep]
    if len(set(lab)) < 2 or abs(km.cluster_centers_[0, 0] - km.cluster_centers_[1, 0]) < 6:  # not bimodal: all closed
        return np.array(["hh_closed"] * len(d["X"]))
    return lr().fit(d["X"][seeds[keep]], lab).predict(d["X"])


def with_labels(d, idx, X=None):
    X = d["X"] if X is None else X
    y = d["y"][idx].astype(str)
    if len(set(y)) < 2:
        return np.array([y[0]] * len(X))
    return lr().fit(X[idx], y).predict(X)


def combo(d, idx):
    """In-song features + the global model's open-vs-closed log-odds (scaled up so it is a strong prior)."""
    return with_labels(d, idx, np.hstack([d["X"], 3 * d["glogit"][:, None]]))


def random_k(d, k, rng):
    lab = np.where(d["y"] != None)[0]
    idx = []
    for c in HH:
        ci = lab[d["y"][lab] == c]
        idx += list(rng.choice(ci, min(k, len(ci)), replace=False))
    return np.array(idx, int)


def active_k(d, k):
    """k cluster medoids + k likely-open hats; only those with a reference label get 'answered'."""
    n = min(k, len(d["X"]))
    km = KMeans(n, n_init=4, random_state=0).fit(d["X"])
    idx = []
    for c in range(n):
        members = np.where(km.labels_ == c)[0]
        idx.append(members[np.argmin(((d["X"][members] - km.cluster_centers_[c]) ** 2).sum(1))])
    spaced = np.where(d["gap"] >= 0.12)[0]
    cand = spaced[np.argsort(-d["decay"][spaced])] if len(spaced) else np.argsort(-d["decay"])
    for i in cand:
        if len(idx) >= 2 * k:
            break
        if i not in idx:
            idx.append(i)
    return np.array([i for i in idx if d["y"][i] is not None], int)


def main():
    rng = np.random.default_rng(0)
    songs = json.loads(Path("benchmark/songs.json").read_text())
    rows = collections.defaultdict(list)
    data = {s["title"]: song_data(s) for s in songs}
    cols = ["global", "bootstrap"] + [f"{m}-{k}" for k in (3, 5, 10) for m in ("random", "active", "combo")]
    print(f"{'song':18} {'closed/open':>11}  " + " ".join(f"{c:>12}" for c in cols))
    for song in songs:
        d = data[song["title"]]
        y = d["y"]
        others = [data[t]["train"] for t in data if t != song["title"]]
        gm = fine.make_cymbal_model().fit(np.vstack([o[0] for o in others]), np.concatenate([o[1] for o in others]))
        gp = gm.predict(d["Fc"])
        d["glob"] = np.where(np.isin(gp, list(HH)), gp, "hh_closed")  # a hat called ride/crash counts as wrong family -> closed
        P = gm.predict_proba(d["Fc"])
        cls = list(gm.classes_)
        po, pc = P[:, cls.index("hh_open")], P[:, cls.index("hh_closed")]
        d["glogit"] = np.log(po + 1e-3) - np.log(pc + 1e-3)
        nc, no = int(np.sum(y == "hh_closed")), int(np.sum(y == "hh_open"))
        res = {"global": score(d["glob"], y), "bootstrap": score(bootstrap(d), y)}
        for k in (3, 5, 10):
            accs = []
            for _ in range(5):
                idx = random_k(d, k, rng)
                accs.append(score(with_labels(d, idx), y, idx))
            res[f"random-{k}"] = tuple(np.nanmean(np.array(accs), 0))
            idx = active_k(d, k)
            res[f"active-{k}"] = score(with_labels(d, idx), y, idx) if len(idx) else (np.nan, np.nan)
            res[f"combo-{k}"] = score(combo(d, idx), y, idx) if len(idx) else (np.nan, np.nan)
        for k, v in res.items():
            rows[k].append(v)
        print(f"{song['title'][:18]:18} {nc:4}/{no:<4}    " + " ".join(f"{a:5.0%}/{b:4.0%} " if not np.isnan(b) else f"{a:5.0%}/  -  " for a, b in res.values()))
    print("\nmean (accuracy / balanced accuracy over songs):")
    for k, v in rows.items():
        a = np.array(v, float)
        print(f"   {k:10} {np.nanmean(a[:, 0]):5.0%} / {np.nanmean(a[:, 1]):4.0%}")


if __name__ == "__main__":
    main()
