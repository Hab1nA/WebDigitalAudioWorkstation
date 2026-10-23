"""Seed search for missed strokes, second version: candidates on the beat grid, a bar-position prior, and rounds.

seed_search.py showed that one added stroke ranks the song's other misses of its kind well above chance, but only
~55% of the misses produce an onset peak on the sub-stem at all. Here:

    candidates   every 16th-note grid position (reference beat grid; the pipeline's constant grid is within a few
                 ms of it on 8 of 9 songs) with no detected hit of the seed's coarse class within 50 ms; the time is
                 snapped to the sub-stem onset-strength maximum within +-25 ms
    sim          cosine similarity of the sub-stem log-mel patch to the mean patch of the confirmed seeds
    pos          + POS_BONUS when the candidate's 16th position in the bar is one where a confirmed seed sits
                 (grooves repeat: a missed hat on the "and" of 2 is usually missed on every "and")

Each trial plays ROUNDS rounds: show the top PER_ROUND unheard candidates, the user confirms the true ones, every
confirmed stroke becomes another seed. Reported: strokes found after 10 / 20 / 30 auditions, and the share of the
song's misses of that kind that is (found / misses).

    python experiments/misses/grid_search.py
"""

import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from drumscribe.dev.analyze import FINE, load_reference  # noqa: E402
from drumscribe.dev.evaluate import GM_TO_CLASS  # noqa: E402
from drumscribe.parts.drums.events import Transcription  # noqa: E402
from seed_search import CACHE, COARSE, FPS, KIND, MATCH, SUBSTEM, WIN, features, patch  # noqa: E402

SNAP = 0.025
POS_BONUS = 0.15
ROUNDS, PER_ROUND = 3, 10
SEEDS = 10
VARIANTS = ("peaks:sim", "grid:sim", "grid:sim+pos", "grid:sim+pos+lvl", "grid:det", "grid:det+seed", "grid:lr+pos")


def grid16(beats: np.ndarray, downbeats: np.ndarray, end: float) -> tuple[np.ndarray, np.ndarray]:
    """(times, 16th index within the bar) for every 16th-note grid position."""
    t, pos = [], []
    for i in range(len(beats) - 1):
        bar = int(np.searchsorted(downbeats, beats[i] + 1e-3, side="right")) - 1
        beat_in_bar = int(np.sum((beats > downbeats[max(bar, 0)] - 1e-3) & (beats < beats[i] - 1e-3))) if bar >= 0 else i
        for k in range(4):
            x = beats[i] + k * (beats[i + 1] - beats[i]) / 4
            if x < end:
                t.append(x)
                pos.append(beat_in_bar * 4 + k)
    return np.array(t), np.array(pos)


def run_rounds(score_fn, n: int, hit: np.ndarray, seed_i: int) -> list[int]:
    """Cumulative strokes found after each audition, over ROUNDS x PER_ROUND auditions."""
    heard = {seed_i}
    seeds = [seed_i]
    found = []
    total = 0
    for _ in range(ROUNDS):
        score = score_fn(seeds)
        order = [i for i in np.argsort(-score, kind="stable") if i not in heard][:PER_ROUND]
        for i in order:
            heard.add(i)
            if hit[i]:
                total += 1
                seeds.append(i)
            found.append(total)
    return found


def song_trials(s: dict, rng: np.random.Generator) -> list[dict]:
    work = Path("work") / Path(s["audio"]).stem
    tr = Transcription.load(work / "transcription.BS-Roformer-SW.json")
    ref = load_reference(Path(s["reference"]), tr, s.get("mask"))
    det = defaultdict(list)
    for h in tr.hits:
        det[h.inst].append(h.time)
    det = {k: np.array(sorted(v)) for k, v in det.items()}
    near = lambda arr, t, w: len(arr) > 0 and float(np.min(np.abs(arr - t))) <= w
    targets = defaultdict(list)
    for t, p in ref.notes:
        kind = KIND.get(FINE.get(p, ""))
        if kind and not near(det.get(GM_TO_CLASS[p], np.array([])), t, WIN):
            targets[kind].append(t)
    end = max(t for t, _ in ref.notes) + 1
    gt, gpos = grid16(ref.beats, ref.downbeats, end)
    out = []
    for kind, tt in targets.items():
        if len(tt) < 5:
            continue
        tt = np.array(sorted(tt))
        sub = next((work / "drumsep").glob(f"*({SUBSTEM[kind]})*.wav"))
        L, env = features(sub, CACHE / s["id"] / f"{SUBSTEM[kind]}.npz")
        dets = det.get(COARSE[kind], np.array([]))
        # grid candidates, snapped to the onset-strength maximum nearby
        frames, pos = [], []
        for t, p in zip(gt, gpos):
            if ref.masked(t) or near(dets, t, WIN):
                continue
            a, b = int((t - SNAP) * FPS), int((t + SNAP) * FPS) + 1
            if a < 0 or b >= len(env):
                continue
            frames.append(a + int(np.argmax(env[a:b])))
            pos.append(p)
        frames, pos = np.array(frames), np.array(pos)
        ct = frames / FPS
        hit = np.array([near(tt, t, MATCH) for t in ct])
        P = np.stack([patch(L, f) for f in frames])
        lvl = np.array([float(L[:, f : f + 3].max()) for f in frames])
        covered = np.array([t for t in tt if near(ct, t, MATCH)])
        # the detector's own hits of this coarse class: free in-song examples of the sound
        D = np.stack([patch(L, int(round(t * FPS))) for t in dets if not ref.masked(t) and int(round(t * FPS)) + 12 < L.shape[1]])
        dcen = D.mean(0)
        from sklearn.decomposition import PCA
        from sklearn.linear_model import LogisticRegression
        pca = PCA(n_components=24, random_state=0).fit(np.vstack([P, D]))
        ZP, ZD = pca.transform(P), pca.transform(D)
        # onset-peak candidates (seed_search.py) for comparison, same rounds
        from seed_search import peaks
        pk = np.array([f for f in peaks(env) if not ref.masked(f / FPS) and not near(dets, f / FPS, WIN)])
        pt = pk / FPS
        phit = np.array([near(tt, t, MATCH) for t in pt])
        PP = np.stack([patch(L, f) for f in pk])

        for st in rng.permutation(covered)[:SEEDS]:
            si = int(np.argmin(np.abs(ct - st)))
            res = {"song": s["id"], "kind": kind, "n_miss": len(tt), "cover_grid": len(covered) / len(tt),
                   "cover_peaks": float(np.mean([near(pt, t, MATCH) for t in tt])), "n_cand": len(frames)}

            def sim(seeds, P=P):
                c = P[seeds].mean(0)
                return P @ (c / (np.linalg.norm(c) + 1e-9))

            def with_pos(seeds, lvl_gate=False):
                sc = sim(seeds) + POS_BONUS * np.isin(pos, pos[seeds])
                if lvl_gate:
                    sc = sc - 0.3 * (lvl < np.min(lvl[seeds]) - 12)
                return sc

            def det_sim(seeds):
                c = dcen + (P[seeds[1:]].sum(0) if len(seeds) > 1 else 0)  # confirmed finds pull the prototype
                return P @ (c / (np.linalg.norm(c) + 1e-9)) + POS_BONUS * np.isin(pos, pos[seeds[1:]])

            def det_seed(seeds):
                c = dcen / np.linalg.norm(dcen) + P[seeds].mean(0) / (np.linalg.norm(P[seeds].mean(0)) + 1e-9)
                return P @ (c / np.linalg.norm(c)) + POS_BONUS * np.isin(pos, pos[seeds])

            def lr(seeds):
                neg = np.setdiff1d(np.arange(len(P)), seeds)
                X = np.vstack([ZD, ZP[seeds], ZP[neg]])
                y = np.r_[np.ones(len(ZD) + len(seeds)), np.zeros(len(neg))]
                w = np.r_[np.ones(len(ZD)), np.full(len(seeds), 20.0), np.ones(len(neg))]
                m = LogisticRegression(C=0.1, max_iter=500).fit(X, y, sample_weight=w)
                d = m.decision_function(ZP)
                return (d - d.mean()) / (d.std() + 1e-9) + 1.0 * np.isin(pos, pos[seeds])

            curves = {
                "grid:det": run_rounds(det_sim, len(frames), hit, si),
                "grid:det+seed": run_rounds(det_seed, len(frames), hit, si),
                "grid:lr+pos": run_rounds(lr, len(frames), hit, si),
                "grid:sim": run_rounds(sim, len(frames), hit, si),
                "grid:sim+pos": run_rounds(with_pos, len(frames), hit, si),
                "grid:sim+pos+lvl": run_rounds(lambda sd: with_pos(sd, True), len(frames), hit, si),
            }
            pi = int(np.argmin(np.abs(pt - st)))
            if abs(pt[pi] - st) <= MATCH:
                curves["peaks:sim"] = run_rounds(lambda sd: sim(sd, PP), len(pk), phit, pi)
            for name, c in curves.items():
                for k in (10, 20, 30):
                    res[f"{name}@{k}"] = c[k - 1]
            out.append(res)
    return out


def main() -> None:
    rng = np.random.default_rng(0)
    trials = []
    for s in json.loads(Path("benchmark/songs.json").read_text()):
        trials += song_trials(s, rng)
        print(s["id"], "done", file=sys.stderr)
    Path("experiments/misses/grid_search.json").write_text(json.dumps(trials, ensure_ascii=False, indent=0))
    cells = defaultdict(list)
    for r in trials:
        cells[(r["song"], r["kind"])].append(r)
    cols = [f"{v}@{k}" for v in VARIANTS for k in (10, 20, 30)]
    by_kind = defaultdict(list)
    for (song, kind), rs in cells.items():
        row = {"song": song, "n_miss": rs[0]["n_miss"], "cover_grid": rs[0]["cover_grid"], "cover_peaks": rs[0]["cover_peaks"]}
        for c in cols:
            vals = [r[c] for r in rs if c in r]
            row[c] = np.mean(vals) if vals else np.nan
        by_kind[kind].append(row)
    print("\nstrokes found after 10 / 20 / 30 auditions (mean over seeds, then over songs); cover = misses reachable")
    print(f"{'kind':10s} {'songs':>5s} {'miss':>5s} {'cov:pk':>7s} {'cov:grid':>8s}  " + "  ".join(f"{v:>18s}" for v in VARIANTS))
    for kind, cs in sorted(by_kind.items()):
        miss = sum(c["n_miss"] for c in cs)
        cp = sum(c["cover_peaks"] * c["n_miss"] for c in cs) / miss
        cg = sum(c["cover_grid"] * c["n_miss"] for c in cs) / miss
        cells_txt = []
        for v in VARIANTS:
            m = [np.nanmean([c[f"{v}@{k}"] for c in cs]) for k in (10, 20, 30)]
            cells_txt.append(f"{m[0]:5.1f} {m[1]:5.1f} {m[2]:5.1f}")
        print(f"{kind:10s} {len(cs):5d} {miss:5d} {cp:7.0%} {cg:8.0%}  " + "  ".join(f"{t:>18s}" for t in cells_txt))
    print("\nper song, grid:sim+pos found after 30 auditions / misses of that kind:")
    for kind, cs in sorted(by_kind.items()):
        print(f"  {kind:10s} " + ", ".join(f"{c['song']} {c['grid:sim+pos@30']:.1f}/{c['n_miss']}" for c in cs))


if __name__ == "__main__":
    main()
