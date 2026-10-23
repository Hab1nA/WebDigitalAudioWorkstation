"""After the user fixes something in one bar, should the same fix be offered in similar bars?

Bars on the reference grid (4 beats, 12 positions per beat: 16ths and triplets). A bar's pattern = set of
(position, label) of the detected hits, labels kept coarse plus open / closed hat and ride / crash.
For every difference between a detected bar and the reference bar (one "fix" the user would make):

    add       reference has (p, L), detection does not
    delete    detection has (p, L), reference does not
    relabel   detection has (p, A), reference has (p, B) instead

the other bars where the same fix is possible (add: no L at p; delete / relabel: A at p) are candidates. Grouped by
how much their detected pattern looks like the edited bar's (Jaccard of the two patterns, the fixed note excluded),
precision = share of candidates where the reference agrees the same fix is right.

Then a whole-song simulation: the user goes bar by bar and makes every fix still needed; after each fix the same
fix is offered in the bars whose pattern is at least THETA similar; offers the reference agrees with are accepted
(fixed without editing), the others rejected (one wasted audition each).

    python experiments/recommend/similar_bars.py
"""

import collections
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from drumscribe.dev.analyze import load_reference, unmasked  # noqa: E402
from drumscribe.parts.drums.events import Transcription  # noqa: E402

REF = {35: "kick", 36: "kick", 37: "xstick", 38: "snare", 40: "snare", 42: "hh_c", 44: "hh_c", 46: "hh_o",
       41: "tom", 43: "tom", 45: "tom", 47: "tom", 48: "tom", 50: "tom",
       49: "crash", 57: "crash", 52: "crash", 55: "crash", 51: "ride", 59: "ride", 53: "ride"}
DET = {"kick": "kick", "snare": "snare", "cross_stick": "xstick", "hh_closed": "hh_c", "hh_pedal": "hh_c",
       "hh_open": "hh_o", "hihat": "hh_c", "tom": "tom", "tom_high": "tom", "tom_mid": "tom", "tom_low": "tom",
       "crash": "crash", "crash2": "crash", "china": "crash", "splash": "crash", "cymbal": "crash",
       "ride": "ride", "ride_bell": "ride"}
PER_BEAT = 12
BUCKETS = [(1.0, 1.01, "identical"), (0.85, 1.0, "0.85-1"), (0.7, 0.85, "0.70-0.85"), (0.5, 0.7, "0.50-0.70"), (0, 0.5, "<0.50")]


def bar_patterns(times_labels, downbeats: np.ndarray, beats: np.ndarray) -> dict[int, set]:
    out = collections.defaultdict(set)
    for t, lab in times_labels:
        b = int(np.searchsorted(downbeats, t + 0.03, side="right")) - 1
        if b < 0 or b + 1 >= len(downbeats):
            continue
        i = int(np.clip(np.searchsorted(beats, t + 0.03, side="right") - 1, 0, len(beats) - 2))
        beat_in_bar = int(np.sum((beats >= downbeats[b] - 0.03) & (beats < beats[i] - 0.03)))
        if beat_in_bar > 3:
            continue
        p = beat_in_bar * PER_BEAT + int(round((t - beats[i]) / (beats[i + 1] - beats[i]) * PER_BEAT))
        if p >= 4 * PER_BEAT:  # rounds onto the next bar's downbeat
            if b + 2 >= len(downbeats):
                continue
            b, p = b + 1, 0
        out[b].add((p, lab))
    return out


def fixes(det: set, ref: set) -> list[tuple]:
    out = []
    dpos = collections.defaultdict(set)
    rpos = collections.defaultdict(set)
    for p, l in det:
        dpos[p].add(l)
    for p, l in ref:
        rpos[p].add(l)
    for p in set(dpos) | set(rpos):
        extra, missing = dpos[p] - rpos[p], rpos[p] - dpos[p]
        # pair same-family confusions as relabels (hat open/closed, ride/crash, hat<->cymbal, snare<->tom)
        for a in sorted(extra):
            b = next((b for b in sorted(missing) if {a, b} <= {"hh_c", "hh_o", "ride", "crash"} or {a, b} <= {"snare", "tom", "xstick"}), None)
            if b:
                out.append(("relabel", p, a, b))
                missing.discard(b)
            else:
                out.append(("delete", p, a, None))
        for b in sorted(missing):
            out.append(("add", p, None, b))
    return out


def applies(fix: tuple, det: set) -> bool:
    kind, p, a, b = fix
    return (p, b) not in det if kind == "add" else (p, a) in det


def correct(fix: tuple, ref: set) -> bool:
    kind, p, a, b = fix
    if kind == "add":
        return (p, b) in ref
    if kind == "delete":
        return (p, a) not in ref
    return (p, a) not in ref and (p, b) in ref


def simulate(D: dict, R: dict, bars: list[int], theta: float) -> tuple[int, int, int]:
    """(manual fixes, fixes done by accepting an offer, rejected offers)."""
    done = set()  # (bar, fix)
    manual = accepted = rejected = 0
    for x in bars:
        for fx in fixes(D[x], R[x]):
            if (x, fx) in done:
                continue
            manual += 1
            done.add((x, fx))
            note = {(fx[1], fx[2])} if fx[2] else set()
            px = D[x] - note
            for y in bars:
                if y == x or (y, fx) in done or not applies(fx, D[y]):
                    continue
                py = D[y] - note
                if len(px & py) / max(1, len(px | py)) < theta:
                    continue
                if correct(fx, R[y]):
                    accepted += 1
                    done.add((y, fx))
                else:
                    rejected += 1
    return manual, accepted, rejected


def main() -> None:
    sim = collections.defaultdict(lambda: np.zeros(3, int))
    stats = collections.defaultdict(lambda: [0, 0])  # (kind, bucket) -> [candidates, correct]
    per_fix_identical = []  # per fix: (candidates in identical bars, correct ones)
    song_stats = collections.defaultdict(lambda: [0, 0])
    for song in json.loads(Path("benchmark/songs.json").read_text()):
        d = Path("work") / Path(song["audio"]).stem
        tr = Transcription.load(d / "transcription.BS-Roformer-SW.json")
        ref = load_reference(Path(song["reference"]), tr, song.get("mask"))
        tr = unmasked(tr, ref)
        downbeats, beats = np.asarray(ref.downbeats), np.asarray(ref.beats)
        D = bar_patterns([(h.time, DET[h.key]) for h in tr.hits], downbeats, beats)
        R = bar_patterns([(t, REF[p]) for t, p in ref.notes if p in REF], downbeats, beats)
        bars = sorted(b for b in set(D) | set(R) if not ref.masked(downbeats[b] + 0.01))
        for x in bars:
            for fx in fixes(D[x], R[x]):
                note = {(fx[1], fx[2])} if fx[2] else set()
                px = D[x] - note
                ident = [0, 0]
                for y in bars:
                    if y == x or not applies(fx, D[y]):
                        continue
                    py = D[y] - note
                    j = len(px & py) / max(1, len(px | py))
                    name = next(n for lo, hi, n in BUCKETS if lo <= j < hi)
                    ok = correct(fx, R[y])
                    stats[(fx[0], name)][0] += 1
                    stats[(fx[0], name)][1] += ok
                    if name == "identical":
                        ident[0] += 1
                        ident[1] += ok
                        song_stats[song["id"]][0] += 1
                        song_stats[song["id"]][1] += ok
                per_fix_identical.append((fx[0], *ident))
        for theta in (0.85, 0.7, 0.6):
            r = np.array(simulate(D, R, bars, theta))
            sim[theta] += r
            sim[(song["id"], theta)] += r
        print(song["id"], "done", file=sys.stderr)
    print("precision of offering the same fix in other bars, by pattern similarity to the edited bar")
    print(f"{'fix':8s} " + " ".join(f"{n:>18s}" for _, _, n in BUCKETS))
    for kind in ("add", "delete", "relabel"):
        cells = []
        for _, _, n in BUCKETS:
            c, ok = stats[(kind, n)]
            cells.append(f"{ok / c:6.0%} of {c:6d}" if c else f"{'—':>18s}")
        print(f"{kind:8s} " + " ".join(f"{s:>18s}" for s in cells))
    print("\nfixes with at least one identical bar: how many such bars, and how often the fix is right there")
    for kind in ("add", "delete", "relabel"):
        rows = [(c, ok) for k, c, ok in per_fix_identical if k == kind]
        with_any = [(c, ok) for c, ok in rows if c]
        if not with_any:
            continue
        frac = [ok / c for c, ok in with_any]
        print(f"  {kind:8s} fixes {len(rows):5d}, with identical bars {len(with_any):5d} ({len(with_any) / len(rows):.0%}); "
              f"bars per fix median {np.median([c for c, _ in with_any]):.0f}; right in all of them {np.mean([f == 1 for f in frac]):.0%}, "
              f"in most {np.mean([f > 0.5 for f in frac]):.0%}, in none {np.mean([f == 0 for f in frac]):.0%}")
    print("\nwhole-song simulation: manual fixes / accepted offers (share of all fixes) / rejected offers")
    for theta in (0.85, 0.7, 0.6):
        m, a, r = sim[theta]
        print(f"  similarity >= {theta}: manual {m}, accepted {a} ({a / (m + a):.0%} of fixes), rejected {r} (precision {a / max(1, a + r):.0%})")
    print("  per song at 0.7: " + ", ".join(f"{k[0]} {v[1] / (v[0] + v[1]):.0%} saved, {v[1]}/{v[1] + v[2]} offers right"
                                           for k, v in sim.items() if isinstance(k, tuple) and k[1] == 0.7))
    print("\nidentical-bar precision per song: " + ", ".join(f"{s} {ok / c:.0%} ({c})" for s, (c, ok) in song_stats.items() if c))


if __name__ == "__main__":
    main()
