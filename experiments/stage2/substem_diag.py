"""Diagnostics: do drumsep sub-stems separate hh / ride / crash, open / closed, tom pitches?"""
import collections, json
import numpy as np, librosa
from pathlib import Path
from sklearn.cluster import KMeans
from drumscribe.dev.analyze import load_reference
from drumscribe.parts.drums.events import Transcription
from drumscribe.dev.timbre.evaluate import GM_FINE

SR = 22050
STEMS = ["kick", "snare", "toms", "hh", "ride", "crash"]


def load_stems(d: Path) -> dict[str, np.ndarray]:
    out = {}
    for s in STEMS:
        (f,) = [p for p in (d / "drumsep").glob("*.wav") if f"({s})" in p.name.lower()]
        out[s], _ = librosa.load(f, sr=SR, mono=True)
    return out


def energy(y, t, a=-0.005, b=0.06):
    seg = y[max(0, int((t + a) * SR)) : int((t + b) * SR)]
    return 10 * np.log10(np.mean(seg**2) + 1e-12)


def ref_fine(ref, rt, t, valid):
    idx = np.where(np.abs(rt - t) < 0.05)[0]
    r = {GM_FINE.get(ref.notes[k][1]) for k in idx} & valid
    return r.pop() if len(r) == 1 else None


CYM = {"hh_closed", "hh_open", "hh_pedal", "crash", "ride", "ride_bell", "china", "splash"}
for song in json.loads(Path("benchmark/songs.json").read_text()):
    work = Path("work") / Path(song["audio"]).stem
    tr = Transcription.load(work / "transcription.BS-Roformer-SW.json")
    ref = load_reference(Path(song["reference"]), tr)
    rt = np.array([t for t, _ in ref.notes])
    st = load_stems(work)
    print(f"\n===== {song['title']}")

    # (a) hh / ride / crash by sub-stem energy
    hs = [h for h in tr.hits if h.inst in ("hihat", "cymbal")]
    conf = collections.defaultdict(collections.Counter)
    rows = []
    for h in hs:
        r = ref_fine(ref, rt, h.time, CYM)
        if r is None:
            continue
        e = {s: energy(st[s], h.time) for s in ("hh", "ride", "crash")}
        win = max(e, key=e.get)
        conf[r][win] += 1
        # hh decay on the hh stem: late (60-150ms) vs early (0-30ms)
        rows.append((r, e, energy(st["hh"], h.time, 0.06, 0.15) - energy(st["hh"], h.time, -0.005, 0.03)))
    print("(a) loudest of hh/ride/crash sub-stems per reference label:")
    for r, c in sorted(conf.items()):
        n = sum(c.values())
        print(f"   {r:10} n={n:4}  " + ", ".join(f"{k} {v / n:.0%}" for k, v in c.most_common()))
    # (b) open vs closed: hh decay distribution for hh-labelled events
    for lab in ("hh_closed", "hh_open"):
        d = [x for r, e, x in rows if r == lab]
        if d:
            print(f"(b) hh-stem decay (late-early dB) {lab:9}: p25 {np.percentile(d, 25):6.1f}  p50 {np.median(d):6.1f}  p75 {np.percentile(d, 75):6.1f}")
    hh = [(r, x) for r, e, x in rows if r in ("hh_closed", "hh_open")]
    if hh:
        best = max(np.unique([x for _, x in hh]), key=lambda th: np.mean([(x > th) == (r == "hh_open") for r, x in hh]))
        acc = np.mean([(x > best) == (r == "hh_open") for r, x in hh])
        print(f"    best single threshold {best:.1f} dB -> open/closed accuracy {acc:.0%} (oracle threshold, per song)")

    # (c) toms: pitch on tom stem, rank within song via 3-cluster KMeans on log-pitch
    ts = [h for h in tr.hits if h.inst == "tom"]
    pitches, labs = [], []
    for h in ts:
        seg = st["toms"][int(h.time * SR) : int((h.time + 0.15) * SR)]
        if len(seg) < 2048:
            continue
        f0 = librosa.yin(seg, fmin=50, fmax=400, sr=SR, frame_length=2048)
        pitches.append(np.median(f0))
        labs.append(ref_fine(ref, rt, h.time, {"tom_high", "tom_mid", "tom_low"}))
    p = np.log(np.array(pitches))[:, None]
    labs = np.array(labs, dtype=object)
    m = labs != None
    if m.sum() > 5:
        km = KMeans(3, n_init=10, random_state=0).fit(p)
        order = np.argsort(km.cluster_centers_[:, 0])  # low -> high
        name = {order[0]: "tom_low", order[1]: "tom_mid", order[2]: "tom_high"}
        pred = np.array([name[c] for c in km.labels_])
        print(f"(c) toms by in-song pitch ranking: accuracy {np.mean(pred[m] == labs[m]):.0%} (n={m.sum()}); "
              + "  ".join(f"{name[c]}≈{np.exp(km.cluster_centers_[c, 0]):.0f}Hz" for c in order))
        for lab in ("tom_low", "tom_mid", "tom_high"):
            sel = m & (labs == lab)
            if sel.any():
                print(f"    ref {lab:8} n={sel.sum():3}: pitch p50 {np.median(np.array(pitches)[sel]):5.0f} Hz -> pred {dict(collections.Counter(pred[sel]))}")
