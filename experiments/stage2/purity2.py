import collections, json, sys, io, contextlib
import numpy as np
from pathlib import Path
from sklearn.cluster import KMeans
from sklearn.preprocessing import StandardScaler
sys.path.insert(0, str(Path(__file__).parent))
with contextlib.redirect_stdout(io.StringIO()):
    from substem_diag import load_stems, energy, ref_fine
from drumscribe.dev.analyze import load_reference
from drumscribe.parts.drums.events import Transcription
from drumscribe.parts.drums.timbre.features import hit_features, snippet
VALID = {"hh_closed", "hh_open", "crash", "ride"}
MERGE = {"china": "crash", "splash": "crash", "ride_bell": "ride", "hh_pedal": "hh_closed"}
def purity(lab, cl):
    return sum(collections.Counter(lab[cl == c]).most_common(1)[0][1] for c in set(cl)) / len(lab)
for song in json.loads(Path("benchmark/songs.json").read_text()):
    work = Path("work") / Path(song["audio"]).stem
    tr = Transcription.load(work / "transcription.BS-Roformer-SW.json")
    ref = load_reference(Path(song["reference"]), tr); rt = np.array([t for t, _ in ref.notes])
    with contextlib.redirect_stdout(io.StringIO()):
        st = load_stems(work)
    hs = [h for h in tr.hits if h.inst in ("hihat", "cymbal")]
    L = []
    for h in hs:
        r = ref_fine(ref, rt, h.time, VALID | set(MERGE)); L.append(MERGE.get(r, r) if r else None)
    L = np.array(L, dtype=object); m = L != None
    E = np.array([[energy(st[s], h.time) for s in ("hh", "ride", "crash")] for h in hs]); En = E - np.percentile(E, 90, axis=0)
    F_hh = np.stack([hit_features(snippet(st["hh"], h.time)) for h in hs])
    F_cy = np.stack([np.concatenate([hit_features(snippet(st[s], h.time)) for s in ("hh", "ride", "crash")]) for h in hs])
    F_mix = np.stack([hit_features(snippet(sum(st[s] for s in st), h.time)) for h in hs])
    out = []
    for name, F in [("drum-stem feats", F_mix), ("hh-stem feats", F_hh), ("hh+ride+crash feats", F_cy), ("hh+ride+crash feats + energies", np.hstack([F_cy, En * 3]))]:
        X = StandardScaler().fit_transform(F)
        r = []
        for k in (4, 8, 12):
            cl = KMeans(k, n_init=5, random_state=0).fit_predict(X)
            r.append(f"k={k}:{purity(L[m], cl[m]):.0%}")
        out.append(f"{name}: " + " ".join(r))
    base = collections.Counter(L[m]).most_common(1)[0][1] / m.sum()
    print(f"{song['title']:12} n={m.sum()} majority {base:.0%}\n    " + "\n    ".join(out))
