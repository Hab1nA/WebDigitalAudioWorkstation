"""Which hit should the user label next? Simulated with the reference labels on the 9 benchmark songs.

The user answers QUERIES questions "what is this hit?" (oracle = reference fine label); every answer is a taught
sample for the song model (samples.classify, the production model). After every STEP answers the hats / cymbals
and toms of the song are scored: accuracy of the fine label on the hits not asked about (only hits whose reference
label is known: one reference note of that family within 50 ms).

    random       a random hit of the family group
    spread       k-means over the group's hit features (the song model's features), one hit per cluster nearest its
                 centre, biggest cluster first (cold start: no model needed)
    unsure       the hit the song model is least sure about (lowest max probability); until a family has a trained
                 model, spread
    wrong        the hits the model currently labels wrong first (upper bound: what an oracle would pick)
    spread+unsure  SPREAD_FIRST spread picks, then unsure
    balanced     round-robin over the hits' current labels (the detector's / first-pass guess), within a label the
                 hit nearest that label's feature centre not asked yet: every label gets samples early, instead of
                 the first answers being mostly the commonest label
    balanced+unsure  balanced until every current label with >= 5 hits has MIN_SAMPLES answers, then unsure

    python experiments/recommend/active.py
"""

import collections
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from drumscribe.parts.drums import samples as S# noqa: E402
from drumscribe.dev.analyze import load_reference, unmasked  # noqa: E402
from drumscribe.parts.drums.events import Transcription  # noqa: E402

GM = {42: "hh_closed", 44: "hh_pedal", 46: "hh_open", 49: "crash", 57: "crash2", 52: "china", 55: "splash",
      51: "ride", 59: "ride", 53: "ride_bell", 48: "tom_high", 50: "tom_high", 45: "tom_mid", 47: "tom_mid",
      41: "tom_low", 43: "tom_low"}
GROUP = {"hihat": "metal", "cymbal": "metal", "tom": "tom"}
QUERIES, STEP = 30, 5
SPREAD_FIRST = 8
STRATEGIES = ("random", "spread", "unsure", "spread+unsure", "balanced", "balanced+unsure", "wrong")
REPS = 3


def truth_labels(tr: Transcription, ref) -> list[str | None]:
    rt = np.array([t for t, _ in ref.notes])
    out = []
    for h in tr.hits:
        g = GROUP.get(S.family_of(h))
        idx = np.where(np.abs(rt - h.time) < 0.05)[0]
        labs = {GM[ref.notes[k][1]] for k in idx if ref.notes[k][1] in GM and GROUP[S.family_of_label(GM[ref.notes[k][1]])] == g}
        out.append(labs.pop() if g and len(labs) == 1 else None)
    return out


def spread_order(F: np.ndarray, idx: np.ndarray, n: int, seed: int) -> list[int]:
    from sklearn.cluster import KMeans
    from sklearn.decomposition import PCA
    from sklearn.preprocessing import StandardScaler

    X = StandardScaler().fit_transform(F[idx])
    X = PCA(n_components=min(10, len(idx) - 1), random_state=0).fit_transform(X)
    k = min(n, len(idx))
    km = KMeans(n_clusters=k, n_init=3, random_state=seed).fit(X)
    sizes = np.bincount(km.labels_, minlength=k)
    out = []
    for c in np.argsort(-sizes):
        members = np.where(km.labels_ == c)[0]
        j = members[np.argmin(((X[members] - km.cluster_centers_[c]) ** 2).sum(1))]
        out.append(int(idx[j]))
    return out


def balanced_queues(F: np.ndarray, labels: list[str], idx: np.ndarray) -> dict[str, list[int]]:
    """Per current label, its hits nearest the label's feature centre first (standardised features)."""
    from sklearn.preprocessing import StandardScaler

    X = StandardScaler().fit_transform(F[idx])
    out = {}
    for lab in sorted({labels[i] for i in idx}, key=lambda l: -sum(labels[i] == l for i in idx)):
        m = np.array([labels[i] == lab for i in idx])
        c = X[m].mean(0)
        order = np.argsort(((X[m] - c) ** 2).sum(1))
        out[lab] = [int(i) for i in idx[m][order]]
    return out


def score(info: list[dict], truth: list, asked: set, idx: np.ndarray) -> tuple[float, float]:
    ok = [(info[i]["label"] == truth[i], truth[i]) for i in idx if i not in asked]
    if not ok:
        return np.nan, np.nan
    by = collections.defaultdict(list)
    for o, t in ok:
        by[t].append(o)
    return float(np.mean([o for o, _ in ok])), float(np.mean([np.mean(v) for v in by.values()]))


def run(strategy: str, labels, truth, F, idx, rng, seed) -> list[tuple[float, float]]:
    asked: list[int] = []
    taught: dict[int, str] = {}
    spread = spread_order(F, idx, QUERIES, seed)
    curve = [score(S.classify(labels, F, {}), truth, set(), idx)]
    by_label = balanced_queues(F, labels, idx)
    turn = 0
    info = S.classify(labels, F, taught)
    for q in range(QUERIES):
        pool = [i for i in idx if i not in taught]
        if strategy == "random":
            pick = int(rng.choice(pool))
        elif strategy == "spread" or (strategy == "spread+unsure" and q < SPREAD_FIRST):
            pick = next((i for i in spread if i not in taught), int(rng.choice(pool)))
        elif strategy in ("unsure", "spread+unsure"):
            confs = [(info[i]["conf"], i) for i in pool if info[i]["conf"] is not None]
            pick = min(confs)[1] if confs else next((i for i in spread if i not in taught), int(rng.choice(pool)))
        elif strategy == "balanced" or (strategy == "balanced+unsure" and any(
                sum(1 for i in taught if labels[i] == lab) < S.MIN_SAMPLES and len(qu) >= 5 for lab, qu in by_label.items())):
            pick = None
            for _ in range(len(by_label)):
                lab = list(by_label)[turn % len(by_label)]
                turn += 1
                pick = next((i for i in by_label[lab] if i not in taught), None)
                if pick is not None:
                    break
            pick = pick if pick is not None else int(rng.choice(pool))
        elif strategy == "balanced+unsure":
            confs = [(info[i]["conf"], i) for i in pool if info[i]["conf"] is not None]
            pick = min(confs)[1] if confs else int(rng.choice(pool))
        elif strategy == "wrong":
            wrong = [i for i in pool if info[i]["label"] != truth[i]]
            pick = int(rng.choice(wrong)) if wrong else int(rng.choice(pool))
        taught[pick] = truth[pick]
        info = S.classify(labels, F, taught)
        if (q + 1) % STEP == 0:
            curve.append(score(info, truth, set(taught), idx))
    return curve


def main() -> None:
    results = collections.defaultdict(lambda: collections.defaultdict(list))  # group -> strategy -> [curves]
    per_song = collections.defaultdict(dict)
    for song in json.loads(Path("benchmark/songs.json").read_text()):
        d = Path("work") / Path(song["audio"]).stem
        tr = Transcription.load(d / "transcription.BS-Roformer-SW.json")
        ref = load_reference(Path(song["reference"]), tr, song.get("mask"))
        tr = unmasked(tr, ref)
        truth = truth_labels(tr, ref)
        F = S.hit_feature_matrix(d, tr)
        labels = [S.current_label(h) for h in tr.hits]
        for g in ("metal", "tom"):
            idx = np.array([i for i, h in enumerate(tr.hits) if GROUP.get(S.family_of(h)) == g and truth[i]])
            if len(idx) < 40 or len(set(truth[i] for i in idx)) < 2:
                continue
            for st in STRATEGIES:
                reps = 1 if st == "spread" else REPS
                curves = [run(st, labels, truth, F, idx, np.random.default_rng(r), r) for r in range(reps)]
                c = np.nanmean(np.array(curves), 0)
                results[g][st].append(c)
                per_song[(song["id"], g)][st] = c
        print(song["id"], "done", file=sys.stderr)
    steps = list(range(0, QUERIES + 1, STEP))
    for g, by in results.items():
        print(f"\n{g}: accuracy (macro recall) on the hits not asked, after n answers; mean of {len(by['random'])} songs")
        print(f"{'strategy':14s} " + " ".join(f"{n:>11d}" for n in steps))
        for st in STRATEGIES:
            m = np.nanmean(np.array(by[st]), 0)
            print(f"{st:14s} " + " ".join(f"{a:5.0%} ({b:3.0%})" for a, b in m))
    print("\nper song, accuracy after 10 / 30 answers:")
    for (sid, g), by in per_song.items():
        print(f"  {g:5s} {sid:15s} start {by['random'][0][0]:.0%}  " + "  ".join(
            f"{st} {by[st][2][0]:.0%}/{by[st][-1][0]:.0%}" for st in STRATEGIES))


if __name__ == "__main__":
    main()
