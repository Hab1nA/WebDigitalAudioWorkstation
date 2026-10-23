import collections, json, sys
import numpy as np, librosa
from pathlib import Path
from sklearn.mixture import GaussianMixture
sys.path.insert(0, str(Path(__file__).parent))
from substem_diag import load_stems, energy, ref_fine, CYM
from drumscribe.dev.analyze import load_reference
from drumscribe.parts.drums.events import Transcription
MERGE = {"china": "crash", "splash": "crash", "ride_bell": "ride", "hh_pedal": "hh_closed"}
tot = collections.defaultdict(collections.Counter)
for song in json.loads(Path("benchmark/songs.json").read_text()):
    work = Path("work") / Path(song["audio"]).stem
    tr = Transcription.load(work / "transcription.BS-Roformer-SW.json")
    ref = load_reference(Path(song["reference"]), tr); rt = np.array([t for t, _ in ref.notes])
    st = load_stems(work)
    hs = [h for h in tr.hits if h.inst in ("hihat", "cymbal")]
    E = np.array([[energy(st[s], h.time) for s in ("hh", "ride", "crash")] for h in hs])
    D = np.array([energy(st["hh"], h.time, 0.06, 0.15) - energy(st["hh"], h.time, -0.005, 0.03) for h in hs])
    variants = {}
    # raw argmax
    variants["argmax raw"] = E.argmax(1)
    # per-song normalisation: each stem relative to its own loud events (90th pct) -> scale-free
    En = E - np.percentile(E, 90, axis=0)
    variants["argmax normalized"] = En.argmax(1)
    # ADTOF coarse prior: hihat events can't be crash unless clearly louder
    for name, typ in list(variants.items()):
        lab = np.array(["hh", "ride", "crash"])[typ]
        # open/closed: 2-component GMM on hh decay among hh-typed events (per song)
        m = lab == "hh"
        g = GaussianMixture(2, random_state=0).fit(D[m, None])
        open_c = int(np.argmax(g.means_[:, 0]))
        pred = lab.astype(object)
        pred[m] = np.where(g.predict(D[m, None]) == open_c, "hh_open", "hh_closed")
        conf = collections.defaultdict(collections.Counter)
        for h, p in zip(hs, pred):
            r = ref_fine(ref, rt, h.time, CYM)
            if r is None: continue
            r = MERGE.get(r, r); conf[r][p] += 1
            if name == "argmax normalized": tot[r][p] += 1
        acc = sum(c[r] for r, c in conf.items()) / sum(sum(c.values()) for c in conf.values())
        print(f"{song['title']:12} {name:18} overall {acc:.0%}  " + "  ".join(f"{r}:{c[r]/sum(c.values()):.0%}" for r, c in sorted(conf.items())))
print("\nall songs (argmax normalized + per-song GMM open/closed):")
for r, c in sorted(tot.items()):
    n = sum(c.values()); print(f"   {r:10} n={n:4} acc {c[r]/n:4.0%}   " + ", ".join(f"{k} {v/n:.0%}" for k, v in c.most_common(4)))
