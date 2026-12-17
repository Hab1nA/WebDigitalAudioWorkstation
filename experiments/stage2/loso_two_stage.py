"""Two-stage cymbal labelling: (1) hh / ride / crash on absolute-ish features, (2) open vs closed on
features relative to the song's own hi-hat hits (user: open/closed is judged within a song)."""
import collections, json, sys, io, contextlib
import numpy as np
from pathlib import Path
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
sys.path.insert(0, str(Path(__file__).parent))
with contextlib.redirect_stdout(io.StringIO()):
    from substem_diag import load_stems, energy, ref_fine
from drumscribe.dev.analyze import load_reference, unmasked
from drumscribe.parts.drums.events import Transcription
VALID = {"hh_closed", "hh_open", "crash", "ride", "china", "splash", "ride_bell", "hh_pedal"}
MERGE = {"china": "crash", "splash": "crash", "ride_bell": "ride", "hh_pedal": "hh_closed"}
FAMILY = {"hh_closed": "hh", "hh_open": "hh", "ride": "ride", "crash": "crash"}
def rz(X):
    med = np.median(X, 0); iqr = np.subtract(*np.percentile(X, [75, 25], 0)) + 1e-6
    return (X - med) / iqr
def lr(): return make_pipeline(StandardScaler(), LogisticRegression(max_iter=3000, class_weight="balanced"))
data = {}
for song in json.loads(Path("benchmark/songs.json").read_text()):
    work = Path("work") / Path(song["audio"]).stem
    tr = Transcription.load(work / "transcription.BS-Roformer-SW.json")
    ref = load_reference(Path(song["reference"]), tr, song.get("mask")); tr = unmasked(tr, ref); rt = np.array([t for t, _ in ref.notes])
    with contextlib.redirect_stdout(io.StringIO()):
        st = load_stems(work)
    hs = [h for h in tr.hits if h.inst in ("hihat", "cymbal")]
    L = np.array([MERGE.get(r, r) if (r := ref_fine(ref, rt, h.time, VALID)) else None for h in hs], dtype=object)
    E = np.array([[energy(st[s], h.time) for s in ("hh", "ride", "crash")] for h in hs])
    D = np.array([[energy(st[s], h.time, a, b) - energy(st[s], h.time, -0.005, 0.03) for s in ("hh", "ride", "crash") for a, b in ((0.03, 0.06), (0.06, 0.15))] for h in hs])
    adt = np.array([[h.inst == "cymbal", h.confidence] for h in hs], dtype=float)
    data[song["title"]] = dict(L=L, A=np.hstack([E - np.percentile(E, 90, 0), D[:, [1, 3, 5]], adt]), D=D, E=E)
tot = collections.defaultdict(collections.Counter); row = []
for test in data:
    tr_ = [s for s in data if s != test]
    # stage one: family
    X1 = np.vstack([data[s]["A"][data[s]["L"] != None] for s in tr_]); y1 = np.array([FAMILY[l] for s in tr_ for l in data[s]["L"] if l is not None])
    m1 = lr().fit(X1, y1)
    # stage 2: open/closed on hi-hat-family hits, features relative to the song's own hh-family hits
    def hh_feats(s, fam_mask):
        D, E = data[s]["D"], data[s]["E"]
        rel = np.zeros((len(D), 6))
        if fam_mask.sum() >= 4:
            rel[fam_mask] = rz(np.hstack([D[fam_mask][:, :2], E[fam_mask][:, :1]]).copy()).repeat(2, axis=1)[:, :6] * 0 + np.hstack([rz(D[fam_mask][:, :2]), rz(E[fam_mask][:, :1]), D[fam_mask][:, :2], E[fam_mask][:, :1] - np.percentile(E[fam_mask][:, :1], 90)])
        return rel
    X2, y2 = [], []
    for s in tr_:
        fam = np.array([FAMILY.get(l) == "hh" if l is not None else False for l in data[s]["L"]])
        pred_fam = m1.predict(data[s]["A"]) == "hh"  # relative stats over what the model calls hh (as at test time)
        F = hh_feats(s, pred_fam | fam)
        X2.append(F[fam]); y2 += [l for l in data[s]["L"][fam]]
    m2 = lr().fit(np.vstack(X2), np.array(y2))
    pf = m1.predict(data[test]["A"]); hh = pf == "hh"
    F = hh_feats(test, hh)
    pred = np.where(hh, m2.predict(F), pf).astype(object)
    m = data[test]["L"] != None
    yt = data[test]["L"][m].astype(str); p = pred[m].astype(str)
    row.append(f"{test}: {np.mean(p == yt):.0%}")
    for a, b in zip(yt, p): tot[a][b] += 1
print("two-stage: " + "  ".join(row))
print("   " + "  ".join(f"{r} {c[r]/sum(c.values()):.0%}" for r, c in sorted(tot.items())))
