"""A few user labels as anchors for the samples: does fitting samples + labels to the sub-stems from N labelled hits
beat the song classifier (samples.classify) that learns from the same N labels? (docs/oneshots-joint.md)

Protocol as experiments/stage5/simulate_samples.py: on songs with a reference score, every hit gets its reference
label within its family (unique match within 50 ms); k random hits per class are the "user's samples" (taught /
locked); accuracy on the other hits. Families: hi-hat (closed / open; pedal counts as closed) and toms (high / mid /
low) - the ones where labels share a sub-stem.
  base:     the revised transcription as it is
  clf:      samples.classify with the k samples (what the viewer does)
  anchor:   each class's sample = attack-aligned median of its k samples (picked kit for classes without one); every
            other hit takes the label whose sample, at the hit's level gain, best explains its sub-stem (local
            log-mel loss change with all other hits fixed, joint.logmel_items); the samples stay
  anchor+N: N more rounds of the joint alternation: rebuild every class's sample from the hits now carrying its
            label (oneshots median kit), relabel again (taught hits locked)

    .venv/bin/python experiments/oneshots/fewshot.py [song ...]
"""

import json
import sys
from pathlib import Path

import numpy as np
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from drumscribe.parts.drums import oneshots as osh# noqa: E402
from drumscribe.parts.drums import samples as smp# noqa: E402
from drumscribe.dev import reference  # noqa: E402
from drumscribe.parts.drums import view as drum_view# noqa: E402
from joint import EXCESS_RANGE, LOO_WIN, REF_SONGS, logmel_items  # noqa: E402

SR = osh.SR
WORK = Path("work")
OUT = WORK / "_oneshots" / "joint"
KS = (0, 1, 2, 3, 5, 10, 20)
REPS = 5
ROUNDS = 2
MARGIN = 0.0  # dB (mean |log-mel| change over the window) a relabel must gain; the current label is the prior
FAMS = {"hihat": "hh", "tom": "toms"}
SIMPLE = {"hh_pedal": "hh_closed"}


def truth_labels(pay) -> list[str | None]:
    ref = pay["reference"]
    rt = np.array([r["t"] for r in ref])
    out = []
    for h in pay["hits"]:
        if h.get("status") == "masked":
            out.append(None)
            continue
        k = np.flatnonzero(np.abs(rt - h["t"]) < reference.MATCH)
        labs = {SIMPLE.get(ref[j]["row"], ref[j]["row"]) for j in k if drum_view.COARSE[ref[j]["row"]] == h["family"]}
        out.append(labs.pop() if len(labs) == 1 else None)
    return out


def relabel(audio, cands_by_i, labels, stem, samples, lref, locked) -> list[str]:
    """One pass: every unlocked hit on the stem takes the label (among samples') whose sample best explains the
    sub-stem around it, all other hits rendered at their current labels."""
    n = audio.drums.shape[1]
    y = audio.source("resid", stem)[:, :n].mean(0)
    idx = [i for i, l in enumerate(labels) if osh.STEM_OF.get(l) == stem and i in cands_by_i]
    labs = sorted(samples)
    g = lambda i, l: 10 ** ((cands_by_i[i].level - lref[l]) / 20)
    pos = lambda i: int(round((cands_by_i[i].t - osh.PRE) * SR))
    ren = np.zeros(n + 3 * SR, np.float32)
    for i in idx:
        if labels[i] in samples:
            h = g(i, labels[i]) * samples[labels[i]]
            ren[pos(i): pos(i) + len(h)] += h
    a_, b_ = int(LOO_WIN[0] * SR), int(LOO_WIN[1] * SR)
    ypad, rpad = np.pad(y, (SR, 3 * SR)), np.pad(ren[:n], (SR, 3 * SR))
    floor = float(np.percentile(osh.logmel(y).max(0), 99.5)) - EXCESS_RANGE - 10 * np.log10(4)
    jobs = []
    for i in idx:
        if i in locked or labels[i] not in samples:
            continue
        own = g(i, labels[i]) * samples[labels[i]]
        for l in labs:
            if l != labels[i]:
                alt = g(i, l) * samples[l]
                d = np.zeros(max(len(own), len(alt)), np.float32)
                d[: len(own)] -= own
                d[: len(alt)] += alt
                jobs.append((i, l, d))
    best = {}
    for k0 in range(0, len(jobs), 256):
        js = jobs[k0: k0 + 256]
        X0, X1, Y = [], [], []
        for i, _, d in js:
            w0 = pos(i) + SR + a_
            base = rpad[w0: w0 + b_ - a_]
            ch = base.copy()
            seg = d[:b_]
            ch[-a_: -a_ + len(seg)] += seg
            X0.append(base)
            X1.append(ch)
            Y.append(ypad[w0: w0 + b_ - a_])
        with torch.no_grad():
            Yt = torch.tensor(np.stack(Y))
            gain = (logmel_items(torch.tensor(np.stack(X0)), Yt, floor) - logmel_items(torch.tensor(np.stack(X1)), Yt, floor)).numpy()
        for (i, l, _), dg in zip(js, gain):
            if dg > best.get(i, (None, MARGIN))[1]:
                best[i] = (l, float(dg))
    out = list(labels)
    for i, (l, _) in best.items():
        out[i] = l
    return out


def stem_kit(audio, hits, stem):
    """{label: mono sample}, {label: level} from the oneshots median kit of the hits now carrying each label."""
    cands = osh.candidates(audio, hits)
    cands = {l: cs for l, cs in cands.items() if osh.STEM_OF[l] == stem}
    kit = osh.build_kit(audio, cands, *osh.KIT_METHOD)
    out, lev = {}, {}
    for l, ls in kit.items():
        L = ls[len(ls) // 2]
        out[l], lev[l] = L.audio.mean(0).astype(np.float32), L.level
    return out, lev


def anchor_kit(audio, cands_by_i, taught, stem, base_kit, base_lev):
    """Classes with samples: median of their taught hits (the cleanest first); others: base kit."""
    out, lev = dict(base_kit), dict(base_lev)
    y = audio.source("resid", stem)
    for l in set(taught.values()):
        if osh.STEM_OF[l] != stem:
            continue
        cs = [cands_by_i[i] for i, t in taught.items() if t == l and i in cands_by_i]
        if not cs:
            continue
        cs = [osh.Cand(c.i, l, c.t, c.level, c.gap, c.pre, c.bleed, c.reattack, c.clipped, c.spec) for c in cs]
        osh._score(cs)
        cs.sort(key=lambda c: c.iso)
        out[l] = osh.median_sample(y, cs, osh.TAIL[l]).mean(0).astype(np.float32)
        lev[l] = cs[0].level
    return out, lev


def accuracy(labels, truth, fam_idx, taught):
    res = {}
    for fam, idx in fam_idx.items():
        ev = [i for i in idx if i not in taught]
        res[fam] = (sum(SIMPLE.get(labels[i], labels[i]) == truth[i] for i in ev), len(ev))
    return res


def run(song: str) -> dict:
    d = WORK / song
    pay = reference.song_payload(d)
    audio = osh.Audio.load(d)
    truth = truth_labels(pay)
    labels0 = [h["label"] for h in pay["hits"]]
    times = [h["t"] for h in pay["hits"]]
    hits0 = list(zip(times, labels0))
    cands_by_i = {c.i: c for cs in osh.candidates(audio, hits0).values() for c in cs}
    F = smp.features_at(d, times)
    fam_idx = {fam: [i for i, h in enumerate(pay["hits"]) if h["family"] == fam and truth[i]] for fam in FAMS}
    base = {s: stem_kit(audio, hits0, s) for s in FAMS.values()}
    rng = np.random.default_rng(0)
    rows = []
    for k in KS:
        for rep in range(REPS if k else 1):
            taught = {}
            for fam, idx in fam_idx.items():
                for lab in sorted({truth[i] for i in idx}):
                    cand = [i for i in idx if truth[i] == lab]
                    taught.update({int(i): lab for i in rng.permutation(cand)[:k]})
            row = {"k": k, "rep": rep, "n_taught": len(taught)}
            row["base"] = accuracy(labels0, truth, fam_idx, taught)
            info = smp.classify(labels0, F, taught) if taught else [{"label": l} for l in labels0]
            row["clf"] = accuracy([x["label"] for x in info], truth, fam_idx, taught)
            labels = list(labels0)
            for i, l in taught.items():
                labels[i] = l
            for r in range(ROUNDS + 1):
                for fam, s in FAMS.items():
                    if r == 0:
                        kit, lev = anchor_kit(audio, cands_by_i, taught, s, *base[s])
                    else:
                        kit, lev = stem_kit(audio, list(zip(times, labels)), s)
                    labels = relabel(audio, cands_by_i, labels, s, kit, lev, set(taught))
                row["anchor" if r == 0 else f"anchor+{r}"] = accuracy(labels, truth, fam_idx, taught)
            rows.append(row)
            print(song, json.dumps(row), flush=True)
    res = {"song": song, "rows": rows}
    (OUT / song).mkdir(parents=True, exist_ok=True)
    (OUT / song / "fewshot.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    return res


if __name__ == "__main__":
    for s in sys.argv[1:] or REF_SONGS:
        run(s)
