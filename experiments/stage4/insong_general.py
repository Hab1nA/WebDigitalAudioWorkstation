"""Does "label a few sounds in this song" generalise beyond open/closed hi-hat?

Same recipe as insong_hh.py, per instrument family:
  cymbal  ride vs crash          (prior: cross-song cymbal model, leave-one-song-out)
  tom     high / mid / floor     (prior: in-song pitch ranking used by the pipeline)
  snare   snare vs cross stick   (prior: everything is snare)

Strategies: prior only; random-k (k labels per class); active-n (program asks n hits: n/2 timbre medoids +
n/2 hits where the prior is least sure or disagrees most with the song's majority); combo-n (active-n labels,
classifier also sees the prior). Scored against the reference, excluding the labelled hits.
"""

import collections
import contextlib
import io
import json
import sys
from pathlib import Path

import librosa
import numpy as np
from sklearn.cluster import KMeans
from sklearn.decomposition import PCA
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import balanced_accuracy_score
from sklearn.preprocessing import StandardScaler

sys.path.insert(0, str(Path(__file__).parents[1] / "stage2"))
with contextlib.redirect_stdout(io.StringIO()):
    from substem_diag import load_stems
from drumscribe.dev.analyze import load_reference, unmasked
from drumscribe.parts.drums.events import Transcription
from drumscribe.parts.drums.substems import load_substems, split_drums
from drumscribe.dev import fine_train
from drumscribe.parts.drums.timbre import fine
from drumscribe.parts.drums.timbre.features import SR, hit_features, snippet

FAMILIES = {
    "cymbal": {"coarse": ("cymbal", "hihat"), "fine": ("ride", "crash"),
               "gm": {49: "crash", 57: "crash", 52: "crash", 55: "crash", 51: "ride", 59: "ride", 53: "ride"}},
    "tom": {"coarse": ("tom",), "fine": ("tom_high", "tom_mid", "tom_low"),
            "gm": {48: "tom_high", 50: "tom_high", 45: "tom_mid", 47: "tom_mid", 41: "tom_low", 43: "tom_low"}},
    "snare": {"coarse": ("snare",), "fine": ("snare", "sidestick"), "gm": {38: "snare", 40: "snare", 37: "sidestick"}},
}


def ref_label(ref, rt, t, gm):
    idx = np.where(np.abs(rt - t) < 0.05)[0]
    labs = {gm[ref.notes[k][1]] for k in idx if ref.notes[k][1] in gm}
    return labs.pop() if len(labs) == 1 else None


def family_data(song, fam, cymbal_rows):
    F = FAMILIES[fam]
    work = Path("work") / Path(song["audio"]).stem
    tr = Transcription.load(work / "transcription.BS-Roformer-SW.json")
    ref = load_reference(Path(song["reference"]), tr, song.get("mask"))
    tr = unmasked(tr, ref)
    rt = np.array([t for t, _ in ref.notes])
    if fam == "cymbal":  # cymbal family = what the pipeline calls ride / crash, or ADTOF cymbal without fine label
        ev = [h for h in tr.hits if h.fine in F["fine"] or (h.fine is None and h.inst == "cymbal")]
    else:
        ev = [h for h in tr.hits if h.inst in F["coarse"]]
    y = np.array([ref_label(ref, rt, h.time, F["gm"]) for h in ev], dtype=object)
    if len(ev) < 12 or len(set(y[y != None])) < 2:
        return None
    with contextlib.redirect_stdout(io.StringIO()):
        st = load_stems(work)
    src = {"cymbal": sum(st.values()), "tom": st["toms"], "snare": st["snare"]}[fam]
    X = np.stack([hit_features(snippet(src, h.time)) for h in ev])
    extra = None
    if fam == "cymbal":
        paths = split_drums(work / "drums.BS-Roformer-SW.wav", work / "drumsep")
        Fc = fine.cymbal_features(ev, load_substems(paths, fine.SR))
        others = [r for t, r in cymbal_rows.items() if t != song["title"]]
        gm = fine.make_cymbal_model().fit(np.vstack([o[0] for o in others]), np.concatenate([o[1] for o in others]))
        P = gm.predict_proba(Fc)
        cls = list(gm.classes_)
        prior_logit = np.log(P[:, cls.index("ride")] + 1e-3) - np.log(P[:, cls.index("crash")] + 1e-3)
        prior = np.where(prior_logit > 0, "ride", "crash")
        extra = prior_logit[:, None]
        X = np.hstack([X, Fc])
    elif fam == "tom":
        prior = np.array(fine.tom_labels(ev, st["toms"]))
        f0 = []
        for h in ev:
            seg = st["toms"][int(h.time * SR): int((h.time + 0.15) * SR)]
            f0.append(np.median(librosa.yin(seg, fmin=50, fmax=400, sr=SR, frame_length=2048)) if len(seg) >= 2048 else 120.0)
        X = np.hstack([X, np.log(np.array(f0))[:, None] * np.ones((1, 5))])  # pitch, weighted up
        extra = np.stack([prior == c for c in F["fine"]], 1).astype(float)
    else:
        prior = np.array(["snare"] * len(ev))
        extra = np.zeros((len(ev), 1))
    X = PCA(n_components=min(20, len(ev) - 1), random_state=0).fit_transform(StandardScaler().fit_transform(X))
    return dict(X=X, y=y, prior=prior, extra=extra)


def lr():
    return LogisticRegression(C=0.3, max_iter=3000, class_weight="balanced")


def fit_predict(X, idx, y):
    yl = y[idx].astype(str)
    if len(set(yl)) < 2:
        return np.array([yl[0]] * len(X)) if len(yl) else None
    return lr().fit(X[idx], yl).predict(X)


def score(pred, y, exclude=()):
    m = np.array([v is not None for v in y])
    m[list(exclude)] = False
    yt, p = y[m].astype(str), np.asarray(pred)[m].astype(str)
    return np.mean(p == yt), balanced_accuracy_score(yt, p) if len(set(yt)) > 1 else np.nan


def active(d, n):
    """n/2 timbre medoids + n/2 hits whose prior label is the song's minority (most informative)."""
    X, k = d["X"], max(1, n // 2)
    km = KMeans(min(k, len(X)), n_init=4, random_state=0).fit(X)
    idx = []
    for c in range(km.n_clusters):
        mem = np.where(km.labels_ == c)[0]
        idx.append(int(mem[np.argmin(((X[mem] - km.cluster_centers_[c]) ** 2).sum(1))]))
    counts = collections.Counter(d["prior"])
    # rarest prior classes first, then hits far from their own cluster centre (atypical)
    far = np.argsort(-((X - km.cluster_centers_[km.labels_]) ** 2).sum(1))
    order = sorted(range(len(X)), key=lambda i: (counts[d["prior"][i]], list(far).index(i)))
    for i in order:
        if len(idx) >= n:
            break
        if i not in idx:
            idx.append(i)
    return np.array([i for i in idx if d["y"][i] is not None], int)


def main():
    rng = np.random.default_rng(0)
    songs = json.loads(Path("benchmark/songs.json").read_text())
    cymbal_rows = {}
    for s in songs:
        work = Path("work") / Path(s["audio"]).stem
        tr = Transcription.load(work / "transcription.BS-Roformer-SW.json")
        X, y, _, _ = fine_train._training_rows(s, tr, split_drums(work / "drums.BS-Roformer-SW.wav", work / "drumsep"))
        cymbal_rows[s["title"]] = (X, y)
    cols = ["prior", "random-5", "random-10", "active-10", "active-20", "combo-10", "combo-20"]
    for fam in FAMILIES:
        print(f"\n===== {fam}: {' / '.join(FAMILIES[fam]['fine'])}")
        print(f"{'song':18} {'counts':>16}  " + " ".join(f"{c:>12}" for c in cols))
        agg = collections.defaultdict(list)
        for s in songs:
            d = family_data(s, fam, cymbal_rows)
            if d is None:
                continue
            y = d["y"]
            counts = "/".join(str(int(np.sum(y == c))) for c in FAMILIES[fam]["fine"])
            res = {"prior": score(d["prior"], y)}
            for k in (5, 10):
                accs = []
                for _ in range(5):
                    lab = np.where(y != None)[0]
                    idx = np.array([i for c in FAMILIES[fam]["fine"] for i in rng.permutation(lab[y[lab] == c])[:k]], int)
                    p = fit_predict(d["X"], idx, y)
                    if p is not None:
                        accs.append(score(p, y, idx))
                res[f"random-{k}"] = tuple(np.nanmean(np.array(accs), 0)) if accs else (np.nan, np.nan)
            for n in (10, 20):
                idx = active(d, n)
                p = fit_predict(d["X"], idx, y)
                res[f"active-{n}"] = score(p, y, idx) if p is not None else score(d["prior"], y, idx)
                pc = fit_predict(np.hstack([d["X"], 3 * d["extra"]]), idx, y)
                res[f"combo-{n}"] = score(pc, y, idx) if pc is not None else score(d["prior"], y, idx)
            for c in cols:
                agg[c].append(res[c])
            print(f"{s['title'][:18]:18} {counts:>16}  " + " ".join(f"{a:5.0%}/{b:4.0%} " if not np.isnan(b) else f"{a:5.0%}/  -  " for a, b in (res[c] for c in cols)))
        print("mean (acc / balanced acc): " + "  ".join(f"{c} {np.nanmean([v[0] for v in agg[c]]):.0%}/{np.nanmean([v[1] for v in agg[c]]):.0%}" for c in cols))


if __name__ == "__main__":
    main()
