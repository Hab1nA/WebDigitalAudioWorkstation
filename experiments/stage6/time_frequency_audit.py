"""Controlled, within-song audit of spectral information (no production changes).

Run from repository root:
  OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 .venv/bin/python experiments/stage6/time_frequency_audit.py

Reuses stage6/cache_fp reference positions/labels. These positions are an oracle:
this measures fine classification conditional on an event, NOT detection quality.
Four contiguous time folds, 1 s embargo, 3 fixed seeds, up to 8 teaching examples
per class outside the test block. Scaling/PCA/classifier fit ONLY teaching data.
No predicted labels, beat positions, or reference labels enter audio features.
Full-song label counts select classes with >=8 examples; fold requires >=3 train
examples for every selected class. Reports balanced accuracy and accuracy, with
song-equal averages. No hyperparameter selection from test folds.
"""
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

import librosa
import numpy as np
from sklearn.decomposition import PCA
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import confusion_matrix
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from drumscribe.parts.drums.timbre.features import hit_features, snippet

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / "work/_time_frequency_audit"
OUT = ROOT / "experiments/stage6/results/time-frequency-audit-results.json"
VERSION = "tf-audit-v1"
CYM = {"crash1", "crash2", "ride", "bell", "china", "splash"}
TOM = {"floor_lo", "floor_hi", "tom_low", "tom_lowmid", "tom_himid", "tom_hi"}


def clip(y, sr, start, length):
    a, n = int(round(start * sr)), int(round(length * sr))
    out = np.zeros(n, np.float32)
    lo, hi = max(0, a), min(len(y), a + n)
    if hi > lo:
        out[lo - a:hi - a] = y[lo:hi]
    return out


def patches(y, sr, times, next_times, tom=False, hires=False):
    # Band integration at >= FFT-bin resolution; do not create empty low bands.
    nfft = 4096 if hires else 2048
    f = np.fft.rfftfreq(nfft, 1 / sr)
    edges = np.geomspace(45 if tom else 1800, (4000 if hires else 1400) if tom else 18000, 97 if hires else 49)
    masks = [(f >= a) & (f < b) for a, b in zip(edges[:-1], edges[1:])]
    masks = [m for m in masks if m.any()]
    centers = np.array([.05, .08, .11, .14]) if tom else np.array([.025, .055, .095, .145, .225, .345])
    if hires:
        centers = np.array([.095, .145, .195])
    window = np.hanning(nfft)
    pooled, temporal, gated, contrast = [], [], [], []
    for t, nxt in zip(times, next_times):
        powers = []
        for c in np.r_[-.07, centers]:
            z = clip(y, sr, t + c - nfft / sr / 2, nfft / sr)
            s = np.abs(np.fft.rfft(z * window)) ** 2
            powers.append([s[m].sum() for m in masks])
        power = np.asarray(powers)
        db = 10 * np.log10(power[1:] + 1e-10)
        db = np.maximum(db - db.max(), -60)
        pooled.append(db.mean(0))
        temporal.append(db.ravel())
        # Gate frames whose entire analysis window precedes next detected onset.
        # Missing late frames repeat last clean frame, no explicit gap feature.
        valid = centers + nfft / sr / 2 < nxt - t - .01
        valid[0] = True  # shortest frame is retained even in very dense passages
        gd = db.copy()
        gd[~valid] = db[np.where(valid)[0][-1]]
        gated.append(gd.ravel())
        # Local positive energy increase, tested separately, not assumed correct.
        cd = 10 * np.log10(np.maximum(power[1:] - power[0], 1e-10))
        cd = np.maximum(cd - cd.max(), -60)
        cd[~valid] = cd[np.where(valid)[0][-1]]
        contrast.append(cd.ravel())
    return {"pooled": np.array(pooled), "temporal": np.array(temporal),
            "gated": np.array(gated), "contrast": np.array(contrast)}


def build(song):
    oldpath = ROOT / f"experiments/stage6/cache_fp/{song['id']}.npz"
    old = dict(np.load(oldpath))
    work = ROOT / "work" / Path(song["audio"]).stem
    stem = work / "drums.BS-Roformer-SW.wav"
    tomstem = next((work / "drumsep").glob("*(toms)*.wav"))
    trpath = work / "transcription.BS-Roformer-SW.json"
    fingerprint = hashlib.sha256((VERSION + str([(str(p), p.stat().st_size, p.stat().st_mtime_ns)
                                               for p in [oldpath, stem, tomstem, trpath]])).encode()).hexdigest()
    cache = CACHE / f"{song['id']}-{fingerprint[:12]}.npz"
    if cache.exists():
        out = dict(np.load(cache))
        if "--hires" in sys.argv and "tom_sub_hires_temporal" not in out:
            mask = np.isin(out["labels"], list(TOM))
            for src, path in [("drum", stem), ("sub", tomstem)]:
                y = librosa.load(path, sr=22050, mono=True)[0]
                for k, v in patches(y, 22050, out["times"][mask],
                                    (out["times"] + out["next_gap"])[mask], tom=True, hires=True).items():
                    arr = np.zeros((len(mask), v.shape[1])); arr[mask] = v
                    out[f"tom_{src}_hires_{k}"] = arr
            np.savez_compressed(cache, **out)
        return out
    times, labels = old["times"], old["labels"]
    tr = json.loads(trpath.read_text())
    det = np.sort([h["time"] for h in tr["hits"]])
    nxt = np.array([det[j] if j < len(det) else t + 1 for t, j in
                    zip(times, np.searchsorted(det, times + .03))])
    out = {"times": times, "labels": labels, "next_gap": nxt - times,
           "with_kick": old["with_kick"], "with_snare": old["with_snare"],
           "old_cym": old["stem_cym"], "old_tom": old["stem_tom"]}
    y44 = librosa.load(stem, sr=44100, mono=True)[0]
    y22 = librosa.resample(y44, orig_sr=44100, target_sr=22050)
    out["existing"] = np.stack([hit_features(snippet(y22, t)) for t in times])
    out.update({"cym_" + k: v for k, v in patches(y44, 44100, times, nxt).items()})
    del y44
    mask = np.isin(labels, list(TOM))
    ti = times[mask]
    for name, y in [("drum", y22), ("sub", librosa.load(tomstem, sr=22050, mono=True)[0])]:
        for k, v in patches(y, 22050, ti, nxt[mask], tom=True).items():
            arr = np.zeros((len(times), v.shape[1]))
            arr[mask] = v
            out[f"tom_{name}_{k}"] = arr
        pitch = np.array([np.median(librosa.yin(clip(y, 22050, t, .15),
                          fmin=50, fmax=400, sr=22050, frame_length=2048)) for t in ti])
        arr = np.zeros((len(times), 1)); arr[mask, 0] = np.log(pitch)
        out[f"pitch_{name}"] = arr
    CACHE.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(cache, **out)
    if "--hires" in sys.argv:
        return build(song)  # enrich a freshly built cache, too
    return out


def metrics(y, pred, classes):
    cm = confusion_matrix(y, pred, labels=classes)
    n = cm.sum(1)
    return {"balanced_accuracy": float(np.mean(np.diag(cm)[n > 0] / n[n > 0])),
            "accuracy": float(np.mean(y == pred)), "n": len(y), "confusion": cm.tolist()}


def fit_predict(X, y, train, test):
    scaler = StandardScaler().fit(X[train])
    a, b = scaler.transform(X[train]), scaler.transform(X[test])
    if X.shape[1] > 1:
        pca = PCA(n_components=min(12, len(train) - 1, X.shape[1]), svd_solver="full").fit(a)
        a, b = pca.transform(a), pca.transform(b)
    clf = LogisticRegression(C=.3, max_iter=2000, class_weight="balanced").fit(a, y[train])
    return clf.predict(b), clf.predict_proba(b), clf.classes_


def evaluate(song, d, task):
    if task == "cymbals":
        keep = CYM
    elif task == "hats":
        keep = {"hh_closed", "hh_open"}
    elif task == "crashes":
        keep = {"crash1", "crash2", "china", "splash"}
    else:
        keep = TOM
    counts = Counter(d["labels"])
    classes = sorted(l for l in keep if counts[l] >= 8)
    if len(classes) < 2:
        return None
    mask = np.isin(d["labels"], classes)
    y, times = d["labels"][mask], d["times"][mask]
    Xs = {"existing_logmel": d["existing"][mask]}
    if task == "toms":
        Xs.update({"old_mean_spectrum": d["old_tom"][mask], "pitch": d["pitch_sub"][mask]})
        for src in ["drum", "sub"]:
            for rep in ["pooled", "temporal", "gated", "contrast"]:
                Xs[f"{src}_{rep}"] = d[f"tom_{src}_{rep}"][mask]
        Xs["pitch_plus_sub_temporal"] = np.hstack([d["pitch_sub"][mask], d["tom_sub_temporal"][mask]])
        if "--hires" in sys.argv:
            for src in ["drum", "sub"]:
                for rep in ["pooled", "temporal"]:
                    key = f"tom_{src}_hires_{rep}"
                    if key in d:
                        Xs[f"{src}_hires_{rep}"] = d[key][mask]
    else:
        Xs["old_mean_spectrum"] = d["old_cym"][mask]
        Xs.update({rep: d["cym_" + rep][mask] for rep in ["pooled", "temporal", "gated", "contrast"]})
    # Equal-duration contiguous blocks; only time defines holdout, not labels.
    edges = np.linspace(float(d["times"].min()) - .001, float(d["times"].max()) + .001, 5)
    result = {k: {"truth": [], "pred": [], "dense": [], "kick": []} for k in ["majority", *Xs]}
    retrieval = {k: {c: [] for c in classes} for k in Xs}
    fold_info = []
    for fold, (a, b) in enumerate(zip(edges[:-1], edges[1:])):
        test = np.where((times >= a) & (times < b))[0]
        train_pool = np.where((times < a - 1) | (times >= b + 1))[0]
        if len(test) == 0 or any(np.sum(y[train_pool] == c) < 3 for c in classes):
            continue
        fold_info.append({"fold": fold, "start": a, "end": b, "test_n": len(test),
                          "train_counts": dict(Counter(y[train_pool]))})
        for seed in range(3):
            rng = np.random.default_rng(20261019 + fold * 100 + seed)
            train = np.concatenate([rng.choice(train_pool[y[train_pool] == c],
                                   min(8, np.sum(y[train_pool] == c)), replace=False) for c in classes])
            preds = {"majority": np.repeat(Counter(y[train_pool]).most_common(1)[0][0], len(test))}
            for k, X in Xs.items():
                pred, proba, cls = fit_predict(X, y, train, test)
                preds[k] = pred
                for j, c in enumerate(cls):
                    order = np.argsort(-proba[:, j])[:min(5, len(test))]
                    retrieval[k][c].append({"fold": fold, "seed": seed,
                        "p5": float(np.mean(y[test[order]] == c)),
                        "prevalence": float(np.mean(y[test] == c)),
                        "test_n": len(test), "positives": int(np.sum(y[test] == c))})
            for k, pred in preds.items():
                result[k]["truth"].extend(y[test]); result[k]["pred"].extend(pred)
                result[k]["dense"].extend((d["next_gap"][mask][test] < .15).tolist())
                result[k]["kick"].extend(d["with_kick"][mask][test].tolist())
    if not fold_info:
        return None
    measured = {}
    for k, r in result.items():
        yy, pp = np.array(r["truth"]), np.array(r["pred"])
        measured[k] = metrics(yy, pp, classes)
        for attr in ["dense", "kick"]:
            for val in [False, True]:
                m = np.array(r[attr]) == val
                if m.sum():
                    measured[k][f"{attr}_{val}"] = metrics(yy[m], pp[m], classes)
    return {"song": song["id"], "task": task, "classes": classes, "counts": dict(Counter(y)),
            "folds": fold_info, "metrics": measured, "retrieval": retrieval}


def main():
    songs = json.loads((ROOT / "benchmark/songs.json").read_text())
    results = []
    with threadpool_limits(limits=1):
        for song in songs:
            print("BUILD", song["id"], flush=True)
            d = build(song)
            for task in (["toms"] if "--hires" in sys.argv else ["cymbals", "crashes", "hats", "toms"]):
                r = evaluate(song, d, task)
                if r:
                    results.append(r)
                    print(task, song["id"], " ".join(f"{k}={v['balanced_accuracy']:.3f}"
                          for k, v in r["metrics"].items()), flush=True)
            outpath = OUT.with_name("time-frequency-audit-hires-results.json") if "--hires" in sys.argv else OUT
            outpath.write_text(json.dumps({"version": VERSION, "results": results}, ensure_ascii=False, indent=2))
    print("WROTE", outpath, flush=True)


if __name__ == "__main__":
    main()
