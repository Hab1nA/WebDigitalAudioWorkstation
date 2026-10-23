"""Round 2 / P3: separate the hat's sound state from its notation class (hi-hat only; docs/oneshots-joint.md "P3").

Every song's hats with a reference class (fewshot.truth_labels: closed / open, pedal counts as closed) are split once
into a fixed evaluation half and a label pool (stratified, seed 0). The "user" labels k hats per class from the pool,
nested (k grows by adding labels; the evaluation set never changes), REPS random orders. Every method gets the same
labels and is scored on the evaluation half only:
  base       the revised transcription
  clf        the song classifier (samples.classify) - what the viewer does
  anchor     one template per class from the labelled hats, relabel by local reconstruction (fewshot.py)
  bank       the fixed unlabelled multi-timbre bank (oneshots.hat_bank, built once from all hats, no labels, never
             rebuilt from predictions); every hat is in a cluster (bank: by its features, as playback assigns;
             bank_rec: the cluster whose sample best explains the sub-stem around it). Cluster -> class from the labels:
             p(open | cluster) = (labelled open + 1) / (labelled + 2), combined with the transcription's label as a
             prior of BASE_ACC (log-odds added): clusters are not open / closed, unlabelled clusters keep the label
  clf+rec    the song classifier with reconstruction features appended: per hat, the local log-mel loss of each bank
             cluster's sample (relative to the best) and of the picked closed / open samples (their difference)
Reported per song and k: accuracy, macro-F1, recall of closed / open.

    .venv/bin/python experiments/oneshots/hatbank.py [song ...]
    .venv/bin/python experiments/oneshots/hatbank.py --eval
"""

import json
import sys
from pathlib import Path

import numpy as np
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fewshot as fs  # noqa: E402
import joint  # noqa: E402
from drumscribe.parts.drums import oneshots as osh# noqa: E402
from drumscribe.parts.drums import samples as smp# noqa: E402
from drumscribe.ui import data# noqa: E402

SR = osh.SR
OUT = joint.OUT / "p3"
KS = (0, 1, 2, 3, 5, 10, 20)
REPS = 5
CLASSES = ("hh_closed", "hh_open")
BASE_ACC = 0.75  # prior trust in the transcription's label (its hat accuracy on these songs, docs above)
REC_SCALE = 1.0  # weight of the (standardised) reconstruction features among the classifier's features
METHODS = ("base", "clf", "anchor", "bank", "bank_rec", "clf+rec")


def recon_features(audio, cands_by_i, hat_idx, labels0, bank):
    """(n_hats, K + 1): local log-mel loss of each bank cluster's sample at the hat (minus the best one) and the
    picked open-minus-closed loss; everything else rendered with the picked kit at the transcription's labels."""
    n = audio.drums.shape[1]
    y = audio.source("resid", "hh")[:, :n].mean(0)
    hits = [(cands_by_i[i].t, labels0[i]) for i in cands_by_i]
    kit, lev = fs.stem_kit(audio, hits, "hh")
    pos = lambda i: int(round((cands_by_i[i].t - osh.PRE) * SR))
    g = lambda i, l: 10 ** ((cands_by_i[i].level - lev[l]) / 20)
    ren = np.zeros(n + 3 * SR, np.float32)
    on_stem = [i for i in cands_by_i if osh.STEM_OF.get(labels0[i]) == "hh" and labels0[i] in kit]
    for i in on_stem:
        h = g(i, labels0[i]) * kit[labels0[i]]
        ren[pos(i): pos(i) + len(h)] += h
    a_, b_ = int(joint.LOO_WIN[0] * SR), int(joint.LOO_WIN[1] * SR)
    ypad, rpad = np.pad(y, (SR, 3 * SR)), np.pad(ren[:n], (SR, 3 * SR))
    floor = joint.stem_floor(y)
    cl = [(L.audio.mean(0).astype(np.float32), L.level) for L in bank.layers]
    out = np.zeros((len(hat_idx), len(cl) + 1), np.float32)
    for r, i in enumerate(hat_idx):
        w0 = pos(i) + SR + a_
        base = rpad[w0: w0 + b_ - a_].copy()
        if i in on_stem:
            h = g(i, labels0[i]) * kit[labels0[i]]
            base[-a_: -a_ + min(len(h), b_)] -= h[:b_]
        X = []
        for smp_, lv in cl + [(kit.get(l), lev.get(l)) for l in CLASSES]:
            x = base.copy()
            if smp_ is not None:
                h = 10 ** ((cands_by_i[i].level - lv) / 20) * smp_
                x[-a_: -a_ + min(len(h), b_)] += h[:b_]
            X.append(x)
        with torch.no_grad():
            Y = torch.tensor(ypad[w0: w0 + b_ - a_])[None].expand(len(X), -1)
            L = joint.logmel_items(torch.tensor(np.stack(X)), Y, floor).numpy()
        out[r, :-1] = L[:-2] - L[:-2].min()
        out[r, -1] = L[-1] - L[-2]  # > 0: the closed sample explains it better
    return out


def scores(pred, truth) -> dict:
    pred, truth = np.asarray(pred), np.asarray(truth)
    rec = {c: float(np.mean(pred[truth == c] == c)) if np.any(truth == c) else None for c in CLASSES}
    f1 = []
    for c in CLASSES:
        tp = np.sum((pred == c) & (truth == c))
        p_, r_ = tp / max(1, np.sum(pred == c)), tp / max(1, np.sum(truth == c))
        f1.append(2 * p_ * r_ / (p_ + r_) if p_ + r_ else 0.0)
    return {"acc": float(np.mean(pred == truth)), "f1": float(np.mean(f1)), "rec_closed": rec["hh_closed"], "rec_open": rec["hh_open"]}


def run(song: str) -> dict:
    d = joint.WORK / song
    pay = data.song_payload(d)
    audio = osh.Audio.load(d)
    truth_all = fs.truth_labels(pay)
    labels0 = [h["label"] for h in pay["hits"]]
    times = [h["t"] for h in pay["hits"]]
    hits0 = list(zip(times, labels0))
    cands = osh.candidates(audio, hits0)
    cands_by_i = {c.i: c for cs in cands.values() for c in cs}
    hb = osh.hat_bank(audio, cands)
    if hb is None:
        return {"song": song, "skipped": "no bank"}
    bank, hats, km = hb
    clu = {c.i: int(k) for c, k in zip(hats, km)}
    hat_idx = [i for i, h in enumerate(pay["hits"]) if h["family"] == "hihat" and truth_all[i] in CLASSES and i in clu]
    truth = {i: truth_all[i] for i in hat_idx}
    rng = np.random.default_rng(0)
    ev, pool = [], {c: [] for c in CLASSES}
    for c in CLASSES:
        ids = [i for i in hat_idx if truth[i] == c]
        ids = list(rng.permutation(ids))
        ev += ids[: len(ids) // 2]
        pool[c] = ids[len(ids) // 2:]
    ev = sorted(int(i) for i in ev)
    R = recon_features(audio, cands_by_i, hat_idx, labels0, bank)
    rec_row = {i: r for i, r in zip(hat_idx, R)}
    clu_rec = {i: int(np.argmin(rec_row[i][:-1])) for i in hat_idx}
    F = smp.features_at(d, times)
    Rz = np.zeros((len(times), R.shape[1]), np.float32)
    Rs = (R - R.mean(0)) / (R.std(0) + 1e-6) * REC_SCALE
    for i, r in zip(hat_idx, Rs):
        Rz[i] = r
    F_rec = np.hstack([F, Rz])
    base_kit = fs.stem_kit(audio, hits0, "hh")
    simple = lambda l: fs.SIMPLE.get(l, l)
    lo = lambda p: np.log(p / (1 - p))

    def bank_pred(taught, cluster_of):
        n_open, n_all = {}, {}
        for i, l in taught.items():
            k = cluster_of[i]
            n_all[k] = n_all.get(k, 0) + 1
            n_open[k] = n_open.get(k, 0) + (l == "hh_open")
        out = {}
        for i in ev:
            k = cluster_of[i]
            p = (n_open.get(k, 0) + 1) / (n_all.get(k, 0) + 2)
            s = lo(p) + lo(BASE_ACC) * (1 if simple(labels0[i]) == "hh_open" else -1)
            out[i] = "hh_open" if s > 0 else "hh_closed"
        return out

    rows = []
    for rep in range(REPS):
        order = {c: list(np.random.default_rng(100 + rep).permutation(pool[c])) for c in CLASSES}
        for k in KS:
            if rep and not k:
                continue
            taught = {int(i): c for c in CLASSES for i in order[c][:k]}
            pred = {"base": {i: simple(labels0[i]) for i in ev}}
            info = smp.classify(labels0, F, taught) if taught else [{"label": l} for l in labels0]
            pred["clf"] = {i: simple(info[i]["label"]) for i in ev}
            info = smp.classify(labels0, F_rec, taught) if taught else [{"label": l} for l in labels0]
            pred["clf+rec"] = {i: simple(info[i]["label"]) for i in ev}
            pred["bank"] = bank_pred(taught, clu)
            pred["bank_rec"] = bank_pred(taught, clu_rec)
            kit, lev = fs.anchor_kit(audio, cands_by_i, taught, "hh", *base_kit)
            labs = list(labels0)
            for i, l in taught.items():
                labs[i] = l
            labs = fs.relabel(audio, cands_by_i, labs, "hh", kit, lev, set(taught))
            pred["anchor"] = {i: simple(labs[i]) for i in ev}
            row = {"k": k, "rep": rep, **{m: scores([pred[m][i] for i in ev], [truth[i] for i in ev]) for m in METHODS}}
            rows.append(row)
            print(song[:12], k, rep, " ".join(f"{m}:{row[m]['f1']:.2f}" for m in METHODS), flush=True)
    res = {"song": song, "n_eval": len(ev), "eval_open": sum(truth[i] == "hh_open" for i in ev), "K": len(bank.layers),
           "cluster_purity": float(np.mean([max(np.mean([truth[i] == c for i in hat_idx if clu[i] == k]) for c in CLASSES)
                                            for k in set(clu[i] for i in hat_idx)])),
           "rows": rows}
    (OUT / song).mkdir(parents=True, exist_ok=True)
    (OUT / song / "p3.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    return res


def evaluate(songs) -> None:
    allr = [json.loads((OUT / s / "p3.json").read_text()) for s in songs if (OUT / s / "p3.json").exists()]
    allr = [r for r in allr if "rows" in r]
    mean = lambda rs, m, key: float(np.mean([x[m][key] for x in rs if x[m][key] is not None])) if rs else float("nan")
    print("per song: macro-F1 x100 (" + " / ".join(METHODS) + ")")
    for r in allr:
        print(f"{r['song'][:12]:12} n_eval {r['n_eval']} (open {r['eval_open']}) K {r['K']} purity {r['cluster_purity']:.2f}")
        for k in KS:
            rs = [x for x in r["rows"] if x["k"] == k]
            print(f"   k={k:2} " + " / ".join(f"{100 * mean(rs, m, 'f1'):.0f}" for m in METHODS))
    for key in ("f1", "acc", "rec_closed", "rec_open"):
        print(f"\nmean over songs: {key} x100 (" + " / ".join(METHODS) + ")")
        for k in KS:
            vals = {m: np.mean([mean([x for x in r["rows"] if x["k"] == k], m, key) for r in allr]) for m in METHODS}
            print(f"   k={k:2} " + " / ".join(f"{100 * vals[m]:.1f}" for m in METHODS))


if __name__ == "__main__":
    torch.set_num_threads(2)
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if "--eval" not in sys.argv:
        for s in args or joint.REF_SONGS:
            run(s)
    evaluate(args or joint.REF_SONGS)
