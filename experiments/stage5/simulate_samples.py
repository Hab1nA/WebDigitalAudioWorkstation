"""Simulate the sample workflow with reference labels: k random 'user samples' per class, revise, score."""
import collections, json, sys
import numpy as np
from pathlib import Path
from drumscribe.parts.drums import samples as S
from drumscribe.dev.analyze import load_reference, unmasked
from drumscribe.parts.drums.events import Transcription
GM = {42: "hh_closed", 44: "hh_closed", 46: "hh_open", 49: "crash", 57: "crash", 52: "crash", 55: "crash",
      51: "ride", 59: "ride", 53: "ride", 48: "tom_high", 50: "tom_high", 45: "tom_mid", 47: "tom_mid", 41: "tom_low", 43: "tom_low"}
COARSE = {"hh_closed": "metal", "hh_open": "metal", "crash": "metal", "ride": "metal", "tom_high": "tom", "tom_mid": "tom", "tom_low": "tom"}
FAMILY_GROUP = {"hihat": "metal", "cymbal": "metal", "tom": "tom", "kick": "kick", "snare": "snare"}
SIMPLE = {"hh_pedal": "hh_closed", "ride_bell": "ride", "china": "crash", "splash": "crash"}
rng = np.random.default_rng(0)
tot = {k: collections.defaultdict(lambda: [0, 0]) for k in (0, 3, 5, 10)}
for song in json.loads(Path("benchmark/songs.json").read_text()):
    d = Path("work") / Path(song["audio"]).stem
    tr = Transcription.load(d / "transcription.BS-Roformer-SW.json")
    ref = load_reference(Path(song["reference"]), tr, song.get("mask")); tr = unmasked(tr, ref)
    rt = np.array([t for t, _ in ref.notes])
    truth = []
    for h in tr.hits:
        idx = np.where(np.abs(rt - h.time) < 0.05)[0]
        labs = {GM[ref.notes[k][1]] for k in idx if ref.notes[k][1] in GM and COARSE[GM[ref.notes[k][1]]] == FAMILY_GROUP[S.family_of(h)]}
        truth.append(labs.pop() if len(labs) == 1 else None)
    F = S.hit_feature_matrix(d, tr)
    row = []
    for k in (0, 3, 5, 10):
        accs = []
        for rep in range(3 if k else 1):
            samples = []
            for lab in set(t for t in truth if t):
                cand = [i for i, t in enumerate(truth) if t == lab]
                for i in rng.permutation(cand)[:k]:
                    samples.append({"t": tr.hits[i].time, "label": lab, "family": S.family_of_label(lab)})
            _, info = S.revise(d, tr, samples, F)
            st = {round(s["t"], 3) for s in samples}
            per = collections.defaultdict(lambda: [0, 0])
            for h, inf, t in zip(tr.hits, info, truth):
                if t is None or round(h.time, 3) in st: continue
                fam = COARSE[t]
                per[fam][0] += SIMPLE.get(inf["label"], inf["label"]) == t
                per[fam][1] += 1
            accs.append(per)
        for fam in ("metal", "tom"):
            c = sum(a[fam][0] for a in accs); n = sum(a[fam][1] for a in accs)
            tot[k][fam][0] += c; tot[k][fam][1] += n
            row.append(f"{fam} k={k}: {c / max(n, 1):.0%}")
    print(f"{song['title'][:16]:16} " + "  ".join(row))
print()
for k in (0, 3, 5, 10):
    print(f"k={k:2} per class: " + "  ".join(f"{fam} {v[0] / v[1]:.0%}" for fam, v in tot[k].items()))
