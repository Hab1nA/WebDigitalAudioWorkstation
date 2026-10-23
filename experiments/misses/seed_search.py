"""Can one user-added stroke find the song's other missed strokes of that kind?

Simulates "空白处取样找漏检": the user adds one missed stroke (the seed); the song's onsets with no detection of that
class are ranked by how much they sound like the seed, and the top of the list is auditioned.

    candidates   onset peaks of the drumsep sub-stem of the seed's kind (kick / snare / toms / hh / ride / crash) with no
                 detected hit of that coarse class within 50 ms. Sub-stems also expose strokes hidden under a
                 simultaneous kick or snare (half of all misses, census.py).
    targets      reference notes of the seed's kind with no detected hit of their coarse class within 50 ms
    seeds        up to SEEDS target misses per song and kind (fixed random order), each one a separate trial

Rankings compared (P@k = share of the top k candidates that are a target miss of the seed's kind, within 40 ms):
    random       the share of target misses among all candidates
    strength     sub-stem onset strength, no seed (what a "list the strongest undetected onsets" button would do)
    seed:sub     cosine distance to the seed's log-mel patch (-20..+120 ms, level removed), on the sub-stem
    seed:drums   same patch on the drum stem
    seed+str     seed:sub among the candidates at least as strong as the seed's onset minus 10 dB

    python experiments/misses/seed_search.py          # caches sub-stem features in work/_misses/
"""

import json
import sys
from collections import defaultdict
from pathlib import Path

import librosa
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from drumscribe.dev.analyze import FINE, load_reference  # noqa: E402
from drumscribe.dev.evaluate import GM_TO_CLASS  # noqa: E402
from drumscribe.parts.drums.events import Transcription  # noqa: E402

SR, HOP, NMELS = 22050, 220, 64
FPS = SR / HOP
WIN, MATCH = 0.05, 0.04
PATCH = (-2, 12)  # frames around the onset
SEEDS = 10
KS = (5, 10, 20)
CACHE = Path("work/_misses")
KIND = {"kick": "kick", "snare": "snare", "sidestick": "sidestick", "hh-closed": "hh-closed", "hh-open": "hh-open",
        "hh-pedal": "hh-pedal", "tom-floor": "tom", "tom-low": "tom", "tom-mid": "tom", "tom-high": "tom",
        "ride": "ride", "ride-bell": "ride", "crash": "crash", "china": "crash", "splash": "crash"}
SUBSTEM = {"kick": "kick", "snare": "snare", "sidestick": "snare", "hh-closed": "hh", "hh-open": "hh", "hh-pedal": "hh",
           "tom": "toms", "ride": "ride", "crash": "crash"}
COARSE = {"kick": "kick", "snare": "snare", "sidestick": "snare", "hh-closed": "hihat", "hh-open": "hihat",
          "hh-pedal": "hihat", "tom": "tom", "ride": "cymbal", "crash": "cymbal"}


def features(path: Path, out: Path) -> tuple[np.ndarray, np.ndarray]:
    """(log-mel (NMELS, frames), onset strength (frames)), cached."""
    if out.exists():
        d = np.load(out)
        return d["L"], d["env"]
    y = librosa.load(path, sr=SR, mono=True)[0]
    M = librosa.feature.melspectrogram(y=y, sr=SR, n_fft=1024, hop_length=HOP, n_mels=NMELS, fmin=30, fmax=11000)
    L = librosa.power_to_db(M, ref=1.0, top_db=None).astype(np.float32)
    env = librosa.onset.onset_strength(S=L, sr=SR, hop_length=HOP).astype(np.float32)
    out.parent.mkdir(parents=True, exist_ok=True)
    np.savez(out, L=L, env=env)
    return L, env


def peaks(env: np.ndarray) -> np.ndarray:
    """Local maxima of the onset envelope above a low floor, >= 40 ms apart (frames)."""
    floor = np.median(env) + 0.5 * np.std(env)
    idx = np.where((env[1:-1] > env[:-2]) & (env[1:-1] >= env[2:]) & (env[1:-1] > floor))[0] + 1
    keep: list[int] = []
    for i in idx:
        if keep and i - keep[-1] < 0.04 * FPS:
            if env[i] > env[keep[-1]]:
                keep[-1] = int(i)
        else:
            keep.append(int(i))
    return np.array(keep)


def patch(L: np.ndarray, f: int) -> np.ndarray:
    a, b = f + PATCH[0], f + PATCH[1]
    p = L[:, max(0, a) : b]
    if p.shape[1] < b - a:
        p = np.pad(p, ((0, 0), (0, b - a - p.shape[1])), mode="edge")
    v = p.ravel() - p.mean()
    return v / (np.linalg.norm(v) + 1e-9)


def level(L: np.ndarray, f: int) -> float:
    return float(L[:, f : f + 3].max())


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
    drums = features(work / "drums.BS-Roformer-SW.wav", CACHE / s["id"] / "drums.npz")
    out = []
    for kind, tt in targets.items():
        if len(tt) < 5:
            continue
        sub = next((work / "drumsep").glob(f"*({SUBSTEM[kind]})*.wav"))
        L, env = features(sub, CACHE / s["id"] / f"{SUBSTEM[kind]}.npz")
        cand = np.array([f for f in peaks(env) if not ref.masked(f / FPS) and not near(det.get(COARSE[kind], np.array([])), f / FPS, WIN)])
        ct = cand / FPS
        tt = np.array(sorted(tt))
        hit = np.array([near(tt, t, MATCH) for t in ct])
        covered = [t for t in tt if near(ct, t, MATCH)]
        P_sub = np.stack([patch(L, f) for f in cand])
        P_dr = np.stack([patch(drums[0], f) for f in cand])
        strength = env[cand]
        lev = np.array([level(L, f) for f in cand])
        seeds = rng.permutation(covered)[:SEEDS]
        for st in seeds:
            si = int(np.argmin(np.abs(ct - st)))
            others = np.arange(len(cand)) != si
            res = {"song": s["id"], "kind": kind, "n_cand": int(others.sum()), "n_target": int(hit[others].sum()),
                   "n_miss": len(tt), "n_covered": len(covered)}
            rankings = {
                "strength": -strength,
                "seed:sub": -(P_sub @ P_sub[si]),
                "seed:drums": -(P_dr @ P_dr[si]),
            }
            weak = lev < lev[si] - 10
            rankings["seed+str"] = rankings["seed:sub"] + weak * 10
            for name, score in rankings.items():
                order = [i for i in np.argsort(score, kind="stable") if others[i]]
                for k in KS:
                    res[f"{name}@{k}"] = float(hit[order[:k]].mean())
            res["random"] = float(hit[others].mean())
            out.append(res)
    return out


def main() -> None:
    rng = np.random.default_rng(0)
    trials = []
    for s in json.loads(Path("benchmark/songs.json").read_text()):
        trials += song_trials(s, rng)
        print(s["id"], "done", file=sys.stderr)
    Path("experiments/misses/seed_search.json").write_text(json.dumps(trials, ensure_ascii=False, indent=0))
    names = ["random"] + [f"{n}@{k}" for n in ("strength", "seed:sub", "seed:drums", "seed+str") for k in KS]
    # average over trials within a song+kind, then over song+kind cells
    cells = defaultdict(list)
    for r in trials:
        cells[(r["song"], r["kind"])].append(r)
    by_kind = defaultdict(list)
    for (song, kind), rs in cells.items():
        by_kind[kind].append({n: np.mean([r[n] for r in rs]) for n in names} | {k: rs[0][k] for k in ("n_cand", "n_miss", "n_covered")} | {"song": song})
    print(f"\n{'kind':10s} {'cells':>5s} {'miss':>5s} {'cover':>6s} {'cand':>6s} " + " ".join(f"{n:>13s}" for n in names))
    for kind, cs in sorted(by_kind.items()):
        m = {n: np.mean([c[n] for c in cs]) for n in names}
        miss = sum(c["n_miss"] for c in cs)
        cov = sum(c["n_covered"] for c in cs) / miss
        cand = sum(c["n_cand"] for c in cs)
        print(f"{kind:10s} {len(cs):5d} {miss:5d} {cov:6.0%} {cand:6d} " + " ".join(f"{m[n]:13.0%}" for n in names))
    print("\nper song (P@10):")
    for kind, cs in sorted(by_kind.items()):
        for c in cs:
            print(f"  {kind:10s} {c['song']:15s} miss {c['n_miss']:4d} cand {c['n_cand']:5d} random {c['random']:.0%}  strength {c['strength@10']:.0%}  seed:sub {c['seed:sub@10']:.0%}  seed:drums {c['seed:drums@10']:.0%}  seed+str {c['seed+str@10']:.0%}")


if __name__ == "__main__":
    main()
