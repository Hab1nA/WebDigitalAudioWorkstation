"""Census of missed strokes on the 9 benchmark songs: which fine labels, where in the beat, alone or in unison.

A reference note is "missed" when no detected hit of its coarse class lies within 50 ms (same rule as the benchmark);
a hat / cymbal heard as the other metal class is not counted (that is a labelling problem). "blank" = no detected hit of any class
within 50 ms (a gap the user would fill by adding a note); "other-class" lists
what was detected at the missed stroke instead.

    python experiments/misses/census.py
"""

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from drumscribe.dev.analyze import FINE, load_reference  # noqa: E402
from drumscribe.dev.evaluate import GM_TO_CLASS  # noqa: E402
from drumscribe.parts.drums.events import Transcription  # noqa: E402

WIN = 0.05


def pos(beats: np.ndarray, t: float) -> str:
    i = int(np.clip(np.searchsorted(beats, t, side="right") - 1, 0, len(beats) - 2))
    f = (t - beats[i]) / (beats[i + 1] - beats[i])
    k = round(f * 12) % 12  # 16ths = 0,3,6,9 ; triplets = 4,8
    return {0: "beat", 6: "8th", 3: "16th", 9: "16th", 4: "trip", 8: "trip"}.get(k, "other")


def main() -> None:
    total = Counter()
    miss = Counter()
    mpos = defaultdict(Counter)
    alone = Counter()
    as_other = defaultdict(Counter)
    blank = Counter()
    per_song = {}
    for s in json.loads(Path("benchmark/songs.json").read_text()):
        work = Path("work") / Path(s["audio"]).stem
        tr = Transcription.load(work / "transcription.BS-Roformer-SW.json")
        ref = load_reference(Path(s["reference"]), tr, s.get("mask"))
        det = defaultdict(list)
        for h in tr.hits:
            if not ref.masked(h.time):
                det[h.inst].append(h.time)
        det = {k: np.array(sorted(v)) for k, v in det.items()}
        alltimes = np.array(sorted(t for t, _ in ref.notes))
        sm = Counter()
        for t, p in ref.notes:
            fine = FINE.get(p, str(p))
            c = GM_TO_CLASS.get(p)
            if c is None:
                continue
            total[fine] += 1
            d = det.get(c, np.array([]))
            if len(d) and np.min(np.abs(d - t)) <= WIN:
                continue
            other = [k for k, v in det.items() if k != c and len(v) and np.min(np.abs(v - t)) <= WIN]
            if other:
                as_other[fine][other[0] if len(other) == 1 else "+".join(sorted(other))] += 1
                if c in ("hihat", "cymbal") and set(other) & {"hihat", "cymbal"}:
                    continue  # metal heard, only the hat / cymbal split is wrong: a labelling problem, not a miss
            miss[fine] += 1
            sm[fine] += 1
            if not other:
                blank[fine] += 1
            mpos[fine][pos(ref.beats, t)] += 1
            if np.sum(np.abs(alltimes - t) < 0.03) == 1:
                alone[fine] += 1
        per_song[s["id"]] = sm
    print(f"{'label':12s} {'ref':>6s} {'missed':>7s} {'rate':>6s} {'alone':>6s} {'blank':>6s}  positions")
    for f, n in total.most_common():
        m = miss[f]
        print(f"{f:12s} {n:6d} {m:7d} {m / n:6.0%} {alone[f]:6d} {blank[f]:6d}  {dict(mpos[f].most_common())}  other-class: {dict(as_other[f].most_common(3))}")
    print()
    for sid, sm in per_song.items():
        print(sid, sum(sm.values()), dict(sm.most_common(6)))


if __name__ == "__main__":
    main()
