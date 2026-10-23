import collections, json, sys, io, contextlib
import numpy as np
from pathlib import Path
from sklearn.linear_model import LogisticRegression
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
sys.path.insert(0, str(Path(__file__).parent))
with contextlib.redirect_stdout(io.StringIO()):
    from substem_diag import load_stems, energy, ref_fine
from drumscribe.dev.analyze import load_reference
from drumscribe.parts.drums.events import Transcription
from drumscribe.parts.drums.timbre.features import hit_features, snippet
VALID = {"hh_closed", "hh_open", "crash", "ride", "china", "splash", "ride_bell", "hh_pedal"}
MERGE = {"china": "crash", "splash": "crash", "ride_bell": "ride", "hh_pedal": "hh_closed"}
data = {}
for song in json.loads(Path("benchmark/songs.json").read_text()):
    work = Path("work") / Path(song["audio"]).stem
    tr = Transcription.load(work / "transcription.BS-Roformer-SW.json")
    ref = load_reference(Path(song["reference"]), tr); rt = np.array([t for t, _ in ref.notes])
    with contextlib.redirect_stdout(io.StringIO()):
        st = load_stems(work)
    hs = [h for h in tr.hits if h.inst in ("hihat", "cymbal")]
    L = np.array([MERGE.get(r, r) if (r := ref_fine(ref, rt, h.time, VALID)) else None for h in hs], dtype=object)
    E = np.array([[energy(st[s], h.time) for s in ("hh", "ride", "crash")] for h in hs]); En = E - np.percentile(E, 90, axis=0)
    D = np.array([[energy(st[s], h.time, 0.06, 0.15) - energy(st[s], h.time, -0.005, 0.03) for s in ("hh", "ride", "crash")] for h in hs])
    Fc = np.stack([np.concatenate([hit_features(snippet(st[s], h.time)) for s in ("hh", "ride", "crash")]) for h in hs])
    adt = np.array([[h.inst == "cymbal", h.confidence] for h in hs], dtype=float)
    data[song["title"]] = dict(L=L, small=np.hstack([En, D, adt]), full=np.hstack([Fc, En, D, adt]))
    print(song["title"], dict(collections.Counter(L[L != None])))
models = {
    "LR small (energies+decays)": lambda: make_pipeline(StandardScaler(), LogisticRegression(max_iter=3000, class_weight="balanced")),
    "LR full": lambda: make_pipeline(StandardScaler(), LogisticRegression(C=0.05, max_iter=5000, class_weight="balanced")),
    "HGB full": lambda: HistGradientBoostingClassifier(max_iter=300, learning_rate=0.05, class_weight="balanced"),
}
for feat in ("small", "full"):
    for mname, mk in models.items():
        if (feat == "small") != ("small" in mname): continue
        row = []; tot = collections.defaultdict(collections.Counter)
        for test in data:
            tr_ = [s for s in data if s != test]
            X = np.vstack([data[s][feat][data[s]["L"] != None] for s in tr_]); y = np.concatenate([data[s]["L"][data[s]["L"] != None] for s in tr_]).astype(str)
            m = data[test]["L"] != None
            p = mk().fit(X, y).predict(data[test][feat][m]); yt = data[test]["L"][m].astype(str)
            row.append(f"{test}: {np.mean(p == yt):.0%}")
            for a, b in zip(yt, p): tot[a][b] += 1
        print(f"\n{mname}: " + "  ".join(row))
        print("   per class (all held-out): " + "  ".join(f"{r} {c[r]/sum(c.values()):.0%}" for r, c in sorted(tot.items())))
