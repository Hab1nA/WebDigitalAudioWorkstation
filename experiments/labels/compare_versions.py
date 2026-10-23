"""Compare two versions of a hand transcription against each other and against the audio.

    .venv/bin/python experiments/labels/compare_versions.py <song id> <old score> <new score>
"""
import collections, json, sys
from pathlib import Path
import numpy as np, pretty_midi, librosa
from drumscribe.dev.analyze import analyze, load_reference
from drumscribe.dev.evaluate import GM_TO_CLASS
from drumscribe.parts.drums.events import Transcription
from drumscribe.dev.labels import reference_midi, reference_notes

NAME = {35: "kick", 36: "kick", 37: "xstick", 38: "snare", 40: "snare", 42: "hh", 44: "hh-pedal", 46: "hh-open",
        41: "floor", 43: "floor", 45: "tom-mid", 47: "tom-mid", 48: "tom-hi", 50: "tom-hi",
        49: "crash", 57: "crash2", 51: "ride", 59: "ride2", 53: "bell", 52: "china", 55: "splash"}
sid, old, new = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
song = [s for s in json.loads(Path("benchmark/songs.json").read_text()) if s["id"] == sid][0]
work = Path("work") / Path(song["audio"]).stem
tr = Transcription.load(work / "transcription.BS-Roformer-SW.json")

for label, p in (("old", old), ("new", new)):
    pm = pretty_midi.PrettyMIDI(str(reference_midi(p)))
    n = reference_notes(p)
    print(f"{label}: tempo {[round(x, 1) for x in pm.get_tempo_changes()[1][:3]]}  timesig {[(t.numerator, t.denominator) for t in pm.time_signature_changes][:3]}"
          f"  bars {len(pm.get_downbeats())}  notes {len(n)}")
    print("     ", dict(sorted(collections.Counter(NAME.get(q, q) for _, q in n).items())))

# metrics vs the detector, same masks
for label, p in (("old", old), ("new", new)):
    rep = analyze(tr, p, label, song.get("mask"))
    print(f"vs detection [{label}]: " + "  ".join(f"{k} {v['F1']:.2f}" for k, v in rep.scores.items() if k != "_bars") + f"  clean bars {rep.scores['_bars']}")

# ---------------------------------------------------------------- note-level diff + audio evidence
from drumscribe.parts.drums.substems import load_substems, split_drums
SR = 22050
ref_old = load_reference(old, tr, song.get("mask"))
ref_new = load_reference(new, tr, song.get("mask"))
print(f"\nalignment offset: old {ref_old.offset:+.3f}s  new {ref_new.offset:+.3f}s")
off = ref_new.offset
stems = load_substems(split_drums(work / "drums.BS-Roformer-SW.wav", work / "drumsep"), SR)
STEM_OF = {"kick": "kick", "snare": "snare", "xstick": "snare", "hh": "hh", "hh-open": "hh", "hh-pedal": "hh", "floor": "toms",
           "tom-mid": "toms", "tom-hi": "toms", "crash": "crash", "crash2": "crash", "ride": "ride", "ride2": "ride", "bell": "ride",
           "china": "crash", "splash": "crash"}
env = {s: librosa.onset.onset_strength(y=y, sr=SR, hop_length=220) for s, y in stems.items()}
fps = SR / 220
level = {s: 10 * np.log10(librosa.feature.rms(y=y, frame_length=2048, hop_length=220)[0] + 1e-9) for s, y in stems.items()}
def onset(stem, t):
    """onset strength near t relative to the stem's typical onset (median of its peaks), >1 = clear hit"""
    e = env[stem]; f = int(round(t * fps)); seg = e[max(0, f - 3): f + 4]
    return float(seg.max() / (np.percentile(e[e > 0], 90) + 1e-9)) if len(seg) else 0.0
def lvl(stem, t):
    f = int(round(t * fps)); return float(level[stem][max(0, f): f + 6].max() - np.percentile(level[stem], 95))

def notes(p):  # score time (no offset) -> name
    return [(t, NAME.get(q, str(q))) for t, q in reference_notes(p)]
A, B = notes(old), notes(new)
beat = 60 / 205.0
bar = lambda t: int(t / (4 * beat)) + 1
used_b = set(); rel, removed = [], []
for t, n in A:
    j = [k for k, (tb, nb) in enumerate(B) if k not in used_b and abs(tb - t) < 0.03 and nb == n]
    if j: used_b.add(j[0]); continue
    j = [k for k, (tb, nb) in enumerate(B) if k not in used_b and abs(tb - t) < 0.03 and STEM_OF.get(nb) and (nb[:2] == n[:2] or {n, nb} <= {"crash", "ride", "crash2", "ride2", "bell", "china", "splash"})]
    if j: used_b.add(j[0]); rel.append((t, n, B[j[0]][1])); continue
    removed.append((t, n))
added = [(t, n) for k, (t, n) in enumerate(B) if k not in used_b]
print(f"changes: relabelled {len(rel)}, removed {len(removed)}, added {len(added)}")

def runs(ts):
    bs = sorted({bar(t) for t in ts}); out = []
    for b in bs:
        if out and b - out[-1][1] <= 1: out[-1][1] = b
        else: out.append([b, b])
    return " ".join(f"{a}-{c}" if a != c else str(a) for a, c in out)

print("\n-- relabels (old -> new), audio: which sub-stem is louder at the hit")
by = collections.defaultdict(list)
for t, a, b in rel: by[(a, b)].append(t)
for (a, b), ts in sorted(by.items(), key=lambda x: -len(x[1])):
    sa, sb = STEM_OF.get(a), STEM_OF.get(b)
    if sa and sb and sa != sb:
        win = [lvl(sb, t + off) - lvl(sa, t + off) for t in ts]
        verdict = f"{sb}-stem minus {sa}-stem level: median {np.median(win):+.1f} dB ({sum(w > 0 for w in win)}/{len(ts)} favour new)"
    else:
        verdict = "same sub-stem (decay / articulation difference)"
    print(f"   {a:8} -> {b:8} x{len(ts):3}  bars {runs(ts)}   | {verdict}")

print("\n-- added in new: is there a hit in the matching sub-stem? (onset strength vs that stem's 90th pct; >0.5 = likely real)")
by = collections.defaultdict(list)
for t, n in added: by[n].append(t)
for n, ts in sorted(by.items(), key=lambda x: -len(x[1])):
    s = STEM_OF.get(n, "hh"); sc = [onset(s, t + off) for t in ts]
    print(f"   {n:8} x{len(ts):3}  bars {runs(ts)}   | onset median {np.median(sc):.2f}, {sum(x > 0.5 for x in sc)}/{len(ts)} with a clear hit")
print("\n-- removed from old: was there a hit?")
by = collections.defaultdict(list)
for t, n in removed: by[n].append(t)
for n, ts in sorted(by.items(), key=lambda x: -len(x[1])):
    s = STEM_OF.get(n, "hh"); sc = [onset(s, t + off) for t in ts]
    print(f"   {n:8} x{len(ts):3}  bars {runs(ts)}   | onset median {np.median(sc):.2f}, {sum(x > 0.5 for x in sc)}/{len(ts)} with a clear hit")
