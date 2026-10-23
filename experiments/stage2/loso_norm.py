"""Leave-one-song-out with per-song feature standardization (relative-within-song features)."""
import collections, json, sys, io, contextlib
import numpy as np
from pathlib import Path
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
sys.path.insert(0, str(Path(__file__).parent))
with contextlib.redirect_stdout(io.StringIO()):
    from substem_diag import load_stems, energy, ref_fine
from drumscribe.dev.analyze import load_reference
from drumscribe.parts.drums.events import Transcription
VALID = {"hh_closed", "hh_open", "crash", "ride", "china", "splash", "ride_bell", "hh_pedal"}
MERGE = {"china": "crash", "splash": "crash", "ride_bell": "ride", "hh_pedal": "hh_closed"}
def robust_z(X):
    med = np.median(X, 0); iqr = np.subtract(*np.percentile(X, [75, 25], 0)) + 1e-6
    return (X - med) / iqr
data = {}
for song in json.loads(Path("benchmark/songs.json").read_text()):
    work = Path("work") / Path(song["audio"]).stem
    tr = Transcription.load(work / "transcription.BS-Roformer-SW.json")
    ref = load_reference(Path(song["reference"]), tr); rt = np.array([t for t, _ in ref.notes])
    with contextlib.redirect_stdout(io.StringIO()):
        st = load_stems(work)
    hs = [h for h in tr.hits if h.inst in ("hihat", "cymbal")]
    L = np.array([MERGE.get(r, r) if (r := ref_fine(ref, rt, h.time, VALID)) else None for h in hs], dtype=object)
    E = np.array([[energy(st[s], h.time) for s in ("hh", "ride", "crash")] for h in hs])
    D = np.array([[energy(st[s], h.time, 0.06, 0.15) - energy(st[s], h.time, -0.005, 0.03) for s in ("hh", "ride", "crash")] for h in hs])
    adt = np.array([[h.inst == "cymbal", h.confidence] for h in hs], dtype=float)
    data[song["title"]] = dict(L=L, p90=np.hstack([E - np.percentile(E, 90, 0), D, adt]), rz=np.hstack([robust_z(E), robust_z(D), adt]),
                               both=np.hstack([E - np.percentile(E, 90, 0), D, robust_z(E), robust_z(D), adt]))
for feat in ("p90", "rz", "both"):
    row = []; tot = collections.defaultdict(collections.Counter)
    for test in data:
        X = np.vstack([data[s][feat][data[s]["L"] != None] for s in data if s != test])
        y = np.concatenate([data[s]["L"][data[s]["L"] != None] for s in data if s != test]).astype(str)
        m = data[test]["L"] != None
        p = make_pipeline(StandardScaler(), LogisticRegression(max_iter=3000, class_weight="balanced")).fit(X, y).predict(data[test][feat][m])
        yt = data[test]["L"][m].astype(str); row.append(f"{test}: {np.mean(p == yt):.0%}")
        for a, b in zip(yt, p): tot[a][b] += 1
    print(f"{feat:5}: " + "  ".join(row) + "   | " + "  ".join(f"{r} {c[r]/sum(c.values()):.0%}" for r, c in sorted(tot.items())))
