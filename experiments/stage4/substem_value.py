"""Do drumsep sub-stems help in-song sound classification? Within-song 5-fold CV (balanced accuracy)
with features from the drum stem, the relevant sub-stem(s), or both."""
import collections, contextlib, io, json, sys
import numpy as np
from pathlib import Path
from sklearn.decomposition import PCA
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import StratifiedKFold, cross_val_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
sys.path.insert(0, str(Path(__file__).parents[1] / "stage2"))
with contextlib.redirect_stdout(io.StringIO()):
    from substem_diag import load_stems, energy
from drumscribe.dev.analyze import load_reference, unmasked
from drumscribe.parts.drums.events import Transcription
from drumscribe.parts.drums.timbre.features import hit_features, snippet
FAM = {
    "hihat open/closed": (("hihat", "cymbal"), {42: "closed", 44: "closed", 46: "open"}, ("hh",)),
    "ride/crash": (("hihat", "cymbal"), {49: "crash", 57: "crash", 52: "crash", 55: "crash", 51: "ride", 59: "ride", 53: "ride"}, ("ride", "crash", "hh")),
    "tom high/mid/floor": (("tom",), {48: "high", 50: "high", 45: "mid", 47: "mid", 41: "floor", 43: "floor"}, ("toms",)),
}
def model():
    return make_pipeline(StandardScaler(), PCA(20, random_state=0), LogisticRegression(C=0.3, max_iter=3000, class_weight="balanced"))
agg = collections.defaultdict(lambda: collections.defaultdict(list))
for song in json.loads(Path("benchmark/songs.json").read_text()):
    work = Path("work") / Path(song["audio"]).stem
    tr = Transcription.load(work / "transcription.BS-Roformer-SW.json")
    ref = load_reference(Path(song["reference"]), tr, song.get("mask")); tr = unmasked(tr, ref); rt = np.array([t for t, _ in ref.notes])
    with contextlib.redirect_stdout(io.StringIO()):
        st = load_stems(work)
    drums = sum(st.values())
    for fam, (coarse, gm, subs) in FAM.items():
        ev, y = [], []
        for h in tr.hits:
            if h.inst not in coarse: continue
            idx = np.where(np.abs(rt - h.time) < 0.05)[0]
            labs = {gm[ref.notes[k][1]] for k in idx if ref.notes[k][1] in gm}
            if len(labs) == 1: ev.append(h); y.append(labs.pop())
        y = np.array(y)
        cnt = collections.Counter(y)
        if len(cnt) < 2 or min(cnt.values()) < 5: continue
        Fd = np.stack([hit_features(snippet(drums, h.time)) for h in ev])
        Fs = np.hstack([np.stack([hit_features(snippet(st[s], h.time)) for h in ev]) for s in subs])
        E = np.array([[energy(st[s], h.time) for s in subs] for h in ev]); E -= np.percentile(E, 90, 0)
        cv = StratifiedKFold(min(5, min(cnt.values())), shuffle=True, random_state=0)
        res = {}
        for name, X in (("drum stem", Fd), ("sub-stem", np.hstack([Fs, E])), ("both", np.hstack([Fd, Fs, E]))):
            res[name] = cross_val_score(model(), X, y, cv=cv, scoring="balanced_accuracy").mean()
            agg[fam][name].append(res[name])
        print(f"{fam:20} {song['title'][:16]:16} {dict(cnt)}  " + "  ".join(f"{k} {v:.0%}" for k, v in res.items()))
print()
for fam, r in agg.items():
    print(f"{fam:20} mean over {len(r['drum stem'])} songs: " + "  ".join(f"{k} {np.mean(v):.0%}" for k, v in r.items()))
