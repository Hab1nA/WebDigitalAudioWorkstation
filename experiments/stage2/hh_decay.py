import collections, json, sys, io, contextlib
import numpy as np
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
with contextlib.redirect_stdout(io.StringIO()):
    from substem_diag import load_stems, energy, ref_fine, CYM
from drumscribe.dev.analyze import load_reference
from drumscribe.parts.drums.events import Transcription
from sklearn.mixture import GaussianMixture
def otsu(x):
    xs = np.sort(x); best=(-1,None)
    for th in np.percentile(x, np.arange(5, 96, 1)):
        a, b = x[x <= th], x[x > th]
        if len(a) < 3 or len(b) < 3: continue
        v = len(a)*len(b)*(a.mean()-b.mean())**2
        if v > best[0]: best=(v,th)
    return best[1]
for song in json.loads(Path("benchmark/songs.json").read_text()):
    work = Path("work") / Path(song["audio"]).stem
    tr = Transcription.load(work / "transcription.BS-Roformer-SW.json")
    ref = load_reference(Path(song["reference"]), tr); rt = np.array([t for t, _ in ref.notes])
    with contextlib.redirect_stdout(io.StringIO()):
        st = load_stems(work)
    hs = sorted([h for h in tr.hits if h.inst in ("hihat", "cymbal")], key=lambda h: h.time)
    times = np.array([h.time for h in hs])
    res = {}
    for name, (a, b) in {"fixed 60-150": (0.06, 0.15), "gap-aware 30-120": (0.03, 0.12), "gap-aware 25-80": (0.025, 0.08)}.items():
        D, L = [], []
        for i, h in enumerate(hs):
            r = ref_fine(ref, rt, h.time, {"hh_closed", "hh_open"})
            nxt = times[i + 1] - h.time if i + 1 < len(hs) else 1.0
            end = b if name.startswith("fixed") else min(b, nxt - 0.008)
            if end - a < 0.015:
                end = a + 0.015
            D.append(energy(st["hh"], h.time, a, end) - energy(st["hh"], h.time, -0.005, 0.02)); L.append(r)
        D = np.array(D); L = np.array(L, dtype=object); m = np.isin(L, ["hh_closed", "hh_open"])
        y = L[m] == "hh_open"; d = D[m]
        oracle = max(np.mean((d > t) == y) for t in np.unique(d))
        th = otsu(D)  # unsupervised over all hh/cymbal events of the song
        res[name] = f"oracle {oracle:.0%} | otsu {np.mean((d > th) == y):.0%} (closed {np.mean(d[~y] <= th):.0%}, open {np.mean(d[y] > th):.0%})"
    print(f"{song['title']:12} " + "  ||  ".join(f"{k}: {v}" for k, v in res.items()))
