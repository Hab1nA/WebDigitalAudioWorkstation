"""LOSO on 9 songs: current 9-dim cymbal features vs. + gap-aware hi-hat decay (measured only until the
next cymbal-family onset, which matters for fast 16th-note hats)."""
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
def rz(x):
    return (x - np.median(x)) / (np.subtract(*np.percentile(x, [75, 25])) + 1e-6)
data = {}
for song in json.loads(Path("benchmark/songs.json").read_text()):
    work = Path("work") / Path(song["audio"]).stem
    tr = Transcription.load(work / "transcription.BS-Roformer-SW.json")
    ref = load_reference(Path(song["reference"]), tr, song.get("mask")); tr = unmasked(tr, ref); rt = np.array([t for t, _ in ref.notes])
    with contextlib.redirect_stdout(io.StringIO()):
        st = load_stems(work)
    hs = sorted([h for h in tr.hits if h.inst in ("hihat", "cymbal")], key=lambda h: h.time)
    times = np.array([h.time for h in hs])
    L = np.array([MERGE.get(r, r) if (r := ref_fine(ref, rt, h.time, VALID)) else None for h in hs], dtype=object)
    E = np.array([[energy(st[s], h.time) for s in ("hh", "ride", "crash")] for h in hs])
    D = np.array([[energy(st[s], h.time, 0.06, 0.15) - energy(st[s], h.time, -0.005, 0.03) for s in ("hh", "ride", "crash")] for h in hs])
    adt = np.array([[h.inst == "cymbal", h.confidence] for h in hs], dtype=float)
    gap = np.maximum(np.append(np.diff(times), 1.0), 0.01)
    end = np.clip(gap - 0.008, 0.03, 0.15)
    # hh-stem level just before the next onset, relative to the onset: open hats keep ringing, closed ones die
    G = np.array([energy(st["hh"], h.time, max(0.02, e - 0.02), e) - energy(st["hh"], h.time, -0.005, 0.02) for h, e in zip(hs, end)])
    base = np.hstack([E - np.percentile(E, 90, 0), D, adt])
    gapf = np.column_stack([G, rz(G), np.log(gap)])
    data[song["title"]] = dict(L=L, base=base, gap=np.hstack([base, gapf]))
def lr(): return make_pipeline(StandardScaler(), LogisticRegression(max_iter=3000, class_weight="balanced"))
for feat in ("base", "gap"):
    row = []; tot = collections.defaultdict(collections.Counter)
    for test in data:
        X = np.vstack([data[s][feat][data[s]["L"] != None] for s in data if s != test])
        y = np.concatenate([data[s]["L"][data[s]["L"] != None] for s in data if s != test]).astype(str)
        m = data[test]["L"] != None
        p = lr().fit(X, y).predict(data[test][feat][m]); yt = data[test]["L"][m].astype(str)
        row.append(f"{test[:10]}: {np.mean(p == yt):.0%}")
        for a, b in zip(yt, p): tot[a][b] += 1
    print(f"{feat:4}: " + "  ".join(row))
    print("      " + "  ".join(f"{r} {c[r]/sum(c.values()):.0%}" for r, c in sorted(tot.items())))

# few-shot in-song: a handful of user-labelled hits from the test song itself, weighted up
print("\nfew-shot in-song (k labelled hits per class from the held-out song, weight 20; scored on the rest):")
rng = np.random.default_rng(0)
for k in (0, 3, 8):
    row = []; tot = collections.defaultdict(collections.Counter)
    for test in data:
        X = np.vstack([data[s]["base"][data[s]["L"] != None] for s in data if s != test])
        y = np.concatenate([data[s]["L"][data[s]["L"] != None] for s in data if s != test]).astype(str)
        Lt = data[test]["L"]; idx = np.where(Lt != None)[0]
        shot = []
        for c in set(Lt[idx]):
            ci = idx[Lt[idx] == c]
            shot += list(rng.choice(ci, min(k, len(ci) // 2), replace=False)) if k else []
        shot = np.array(shot, dtype=int)
        w = np.ones(len(y))
        if len(shot):
            X = np.vstack([X, data[test]["base"][shot]]); y = np.concatenate([y, Lt[shot].astype(str)]); w = np.concatenate([w, np.full(len(shot), 20.0)])
        model = lr(); model.fit(X, y, logisticregression__sample_weight=w)
        rest = np.setdiff1d(idx, shot)
        p = model.predict(data[test]["base"][rest]); yt = Lt[rest].astype(str)
        row.append(f"{test[:10]}: {np.mean(p == yt):.0%}")
        for a, b in zip(yt, p): tot[a][b] += 1
    print(f"  k={k}: " + "  ".join(row))
    print("        " + "  ".join(f"{r} {c[r]/sum(c.values()):.0%}" for r, c in sorted(tot.items())))
