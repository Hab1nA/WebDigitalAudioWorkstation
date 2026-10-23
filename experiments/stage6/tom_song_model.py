"""Does the long-window toms-sub-stem spectrum help the production song model (samples.classify) on toms?

The time-frequency audit (time_frequency_audit.py) found, on reference positions with 6 reference tom names and a
standalone classifier, that a 4096-pt 45 Hz-4 kHz time-ordered spectrum of the toms sub-stem beat single YIN pitch
(59% vs 44% balanced accuracy). This re-asks it where it matters: the production model, on the pipeline's detected
hits whose current family is tom, with the production labels tom_high / tom_mid / tom_low (reference GM notes
mapped as in experiments/recommend/active.py) and the production prior (current label one-hot).

Same split as the audit: per song, 4 equal-duration contiguous blocks over the tom hits' times, 1 s embargo; up to
8 taught hits per class drawn from outside the test block (3 fixed seeds); classes = truth labels with >= 8 hits in
the song; a fold is skipped if a class has < 3 hits outside it. Scored on the test block's hits with a truth label
in the classes (macro recall = balanced accuracy, song-equal mean).

Variants (features of the tom family; everything else is production code):
    none        no samples: the pipeline's current labels
    F           current production (hit_features, drum stem)
    spec        sub-stem long-window temporal spectrum instead of F
    F+spec      both, concatenated before the model's standardise + PCA
    F+pitch     F plus log YIN pitch of the sub-stem appended after PCA (the LEVEL_FAMILIES path, weight 2)
    spec+pitch, F+spec+pitch

    OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 .venv/bin/python experiments/stage6/tom_song_model.py

--audit-merged: the audit itself (reference positions, standalone classifier, its cache) with the 6 reference tom
names merged into the 3 production labels (floor lo/hi -> tom_low, tom low/low-mid -> tom_mid, high-mid/high ->
tom_high), to separate "fewer classes" from "production model" in the difference to the audit.
"""

import collections
import json
import sys
from pathlib import Path

import librosa
import numpy as np
from threadpoolctl import threadpool_limits

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments/stage6"))
sys.path.insert(0, str(ROOT / "experiments/recommend"))
from drumscribe.parts.drums import samples as S# noqa: E402
from drumscribe.dev.analyze import load_reference, unmasked  # noqa: E402
from drumscribe.parts.drums.events import Transcription  # noqa: E402
from active import truth_labels  # noqa: E402
from time_frequency_audit import clip, patches  # noqa: E402

CACHE = ROOT / "work/_tom_song_model"
OUT = ROOT / "docs/tom-song-model-results.json"
VARIANTS = ("none", "F", "spec", "F+spec", "F+pitch", "spec+pitch", "F+spec+pitch")
PER_CLASS, MIN_CLASS, SEEDS = 8, 8, 3


def tom_extras(work: Path, times: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    cache = CACHE / f"{work.name}.npz"
    if cache.exists():
        z = np.load(cache)
        if len(z["times"]) == len(times) and np.allclose(z["times"], times):
            return z["spec"], z["pitch"]
    y = librosa.load(next((work / "drumsep").glob("*(toms)*.wav")), sr=22050, mono=True)[0]
    spec = patches(y, 22050, times, times + 1, tom=True, hires=True)["temporal"]
    pitch = np.log([np.median(librosa.yin(clip(y, 22050, t, .15), fmin=50, fmax=400, sr=22050, frame_length=2048))
                    for t in times])
    CACHE.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(cache, times=times, spec=spec, pitch=pitch)
    return spec, pitch


def run_variant(v, labels, F, spec, pitch, taught):
    X = {"F": F, "spec": spec}
    parts = [X[k] for k in ("F", "spec") if k in v.split("+")] or [F]
    feats = np.hstack(parts)
    if "pitch" in v:
        S.LEVEL_FAMILIES = {"tom"}
        try:
            return S.classify(labels, feats, taught, levels=pitch)
        finally:
            S.LEVEL_FAMILIES = {"snare"}
    return S.classify(labels, feats, taught)


def song_eval(song):
    work = ROOT / "work" / Path(song["audio"]).stem
    tr = Transcription.load(work / "transcription.BS-Roformer-SW.json")
    ref = load_reference(ROOT / song["reference"], tr, song.get("mask"))
    tr = unmasked(tr, ref)
    truth_all = truth_labels(tr, ref)
    idx = np.array([i for i, h in enumerate(tr.hits) if S.family_of(h) == "tom"], int)
    if len(idx) < 3:
        return None
    times = np.array([tr.hits[i].time for i in idx])
    labels = [S.current_label(tr.hits[i]) for i in idx]
    truth = [truth_all[i] for i in idx]
    F = S.features_at(work, times)
    spec, pitch = tom_extras(work, times)
    counts = collections.Counter(t for t in truth if t)
    classes = sorted(c for c, n in counts.items() if n >= MIN_CLASS)
    if len(classes) < 2:
        return None
    known = np.array([t in classes for t in truth])
    edges = np.linspace(times.min() - .001, times.max() + .001, 5)
    res = {v: {"truth": [], "pred": []} for v in VARIANTS}
    folds = 0
    for fold, (a, b) in enumerate(zip(edges[:-1], edges[1:])):
        test = np.where(known & (times >= a) & (times < b))[0]
        pool = np.where(known & ((times < a - 1) | (times >= b + 1)))[0]
        pool_y = np.array([truth[j] for j in pool])
        if not len(test) or any(np.sum(pool_y == c) < 3 for c in classes):
            continue
        folds += 1
        for seed in range(SEEDS):
            rng = np.random.default_rng(20261019 + fold * 100 + seed)
            pick = np.concatenate([rng.choice(pool[pool_y == c], min(PER_CLASS, np.sum(pool_y == c)), replace=False)
                                   for c in classes])
            taught = {int(j): truth[j] for j in pick}
            for v in VARIANTS:
                info = run_variant(v, labels, F, spec, pitch, taught if v != "none" else {})
                res[v]["truth"] += [truth[j] for j in test]
                res[v]["pred"] += [info[j]["label"] for j in test]
    if not folds:
        return None
    out = {"song": song["id"], "classes": classes, "counts": dict(counts), "tom_hits": len(idx), "folds": folds,
           "metrics": {}}
    for v, r in res.items():
        t, p = np.array(r["truth"]), np.array(r["pred"])
        rec = {c: float(np.mean(p[t == c] == c)) for c in classes if np.any(t == c)}
        out["metrics"][v] = {"balanced_accuracy": float(np.mean(list(rec.values()))), "accuracy": float(np.mean(t == p)),
                             "recall": rec, "n": len(t)}
    return out


def audit_merged(songs):
    import time_frequency_audit as A
    sys.argv.append("--hires")
    merge = {"floor_lo": "tom_low", "floor_hi": "tom_low", "tom_low": "tom_mid", "tom_lowmid": "tom_mid",
             "tom_himid": "tom_high", "tom_hi": "tom_high"}
    A.TOM = set(merge.values())
    keys = ("majority", "existing_logmel", "pitch", "sub_temporal", "sub_hires_temporal", "sub_hires_pooled")
    scores = collections.defaultdict(list)
    for song in songs:
        d = dict(A.build(song))
        d["labels"] = np.array([merge.get(lab, lab) for lab in d["labels"]])
        r = A.evaluate(song, d, "toms")
        if not r:
            print(song["id"], "skipped", flush=True)
            continue
        print(f"{song['id']:15s} " + " ".join(f"{k}={r['metrics'][k]['balanced_accuracy']:.3f}" for k in keys))
        for k in keys:
            scores[k].append(r["metrics"][k]["balanced_accuracy"])
    print(f"\nmean of {len(scores['pitch'])} songs (balanced accuracy)")
    for k in keys:
        print(f"  {k:20s} {np.mean(scores[k]):.3f}")


def main():
    songs = json.loads((ROOT / "benchmark/songs.json").read_text())
    if "--audit-merged" in sys.argv:
        with threadpool_limits(limits=1):
            return audit_merged(songs)
    results = []
    with threadpool_limits(limits=1):
        for song in songs:
            r = song_eval(song)
            if r is None:
                print(song["id"], "skipped", flush=True)
                continue
            results.append(r)
            print(f"{song['id']:15s} {r['classes']} " + " ".join(
                f"{v}={m['balanced_accuracy']:.3f}" for v, m in r["metrics"].items()), flush=True)
    print(f"\nmean of {len(results)} songs (balanced accuracy / accuracy)")
    for v in VARIANTS:
        print(f"  {v:14s} {np.mean([r['metrics'][v]['balanced_accuracy'] for r in results]):.3f} / "
              f"{np.mean([r['metrics'][v]['accuracy'] for r in results]):.3f}")
    OUT.write_text(json.dumps({"results": results}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
