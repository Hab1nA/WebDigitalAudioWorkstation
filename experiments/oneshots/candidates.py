"""Round 2 / P1: are misses not found because no candidate is there (coverage), or because the candidates are ranked
badly? (docs/oneshots-joint.md "P1")

Candidate sets per sub-stem (the reference score is never used to make candidates, only to score them):
  grid     joint.slots: empty 16th / triplet grid slots, snapped to the sub-stem onset within SNAP, none within
           SLOT_NEAR of a hit on the sub-stem (round 1)
  union    grid + sub-stem onset peaks (librosa onset detection on the sub-stem, refined on its envelope) + low-confidence
           peaks of the transcription model (ADTOF activations of the drum stem peak-picked at LOW_THRESH instead of the
           per-class thresholds, for the sub-stem's class); same exclusions, merged within SLOT_NEAR (grid first)
Both sets are ranked by the same scores (joint.run_loo with the picked samples, log-mel): excess (sub-stem louder than
the render, fixed floor), the leave-one-out add gain, and the transcription model's own activation near the candidate. A candidate is positive when a reference miss of its family
(joint.FAMILY_OF_STEM) is within reference.MATCH. Reported per family and song: coverage of the misses, candidates per
minute, PR-AUC / precision@10 / @20 among the candidates, and recoveries after one-to-one matching of the top 20
(several candidates near one miss count once). Structural limits per miss: off the grid, close to a hit already on
its sub-stem, its class never transcribed in the song, its sub-stem without any hit (no samples: never scored).

    .venv/bin/python experiments/oneshots/candidates.py [song ...]        # build + score (about 2 x run_loo per song)
    .venv/bin/python experiments/oneshots/candidates.py --eval [song ...]
    .venv/bin/python experiments/oneshots/candidates.py --combo [song ...]   # P1b: combined rankers, leave-one-song-out
"""

import json
import sys
from pathlib import Path

import librosa
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import joint  # noqa: E402
from drumscribe.parts.drums import oneshots as osh# noqa: E402
from drumscribe.parts.drums.gaps import grid_positions  # noqa: E402
from drumscribe.dev import reference  # noqa: E402
from drumscribe.parts.drums import view as drum_view# noqa: E402

SR = osh.SR
OUT = joint.OUT / "p1"
LOW_THRESH = 0.05  # ADTOF peak threshold for the low-confidence candidates (per-class thresholds are 0.22-0.32)
MODEL_CLASS = {"kick": 0, "snare": 1, "toms": 2, "hh": 3, "ride": 4, "crash": 4}  # transcribe INSTRUMENTS order
STEMS_OF_FAMILY = {"kick": ["kick"], "snare": ["snare"], "tom": ["toms"], "hihat": ["hh"], "cymbal": ["ride", "crash"]}
OFF_GRID = 0.03  # s: a miss farther than this from every grid position is off the grid
NEAR_HIT = joint.SLOT_NEAR + joint.SNAP  # s: a miss this close to a hit on its sub-stem has its slot suppressed
TOP = 20


def model_act(song: str) -> np.ndarray:
    p = OUT / song / "adtof_act.npy"
    if not p.exists():
        from drumscribe.parts.drums.transcribe import activations
        p.parent.mkdir(parents=True, exist_ok=True)
        np.save(p, activations(osh.drum_stem_path(joint.WORK / song)))
    return np.load(p)


def build(song: str) -> dict:
    """{stem: {"grid": [t], "union": [t], "src": [source of each union candidate]}}."""
    from adtof_pytorch.post_processing import NotePeakPickingProcessor

    audio, pay, cands, mono, lref, n, _ = joint.song_setup(song)
    act = model_act(song)
    out = {}
    for s in osh.STEMS:
        labs = sorted(l for l in cands if osh.STEM_OF[l] == s)
        cs = sorted((c for l in labs for c in cands[l]), key=lambda c: c.t)
        have = np.array([c.t for c in cs])
        env = audio.env[s]
        end = len(env) / 1000 - 3
        grid = [float(t) for t in joint.slots(pay, audio, s, cs)] if labs else []
        on = librosa.onset.onset_detect(y=audio.mono[s], sr=SR, hop_length=441, units="time", backtrack=False)
        on = [osh.refine_onset(env, t, joint.SNAP, joint.SNAP) for t in on]
        peaks = NotePeakPickingProcessor(threshold=LOW_THRESH, fps=100).process(act[:, MODEL_CLASS[s]])
        mod = [osh.refine_onset(env, float(t), joint.SNAP, joint.SNAP) for t, _ in peaks]
        union, src = [], []
        for name, ts in (("grid", grid), ("onset", on), ("model", mod)):
            for t in ts:
                if t < 0.05 or t > end or (len(have) and np.min(np.abs(have - t)) < joint.SLOT_NEAR):
                    continue
                k = int(np.argmin(np.abs(np.array(union) - t))) if union else -1
                if k >= 0 and abs(union[k] - t) < joint.SLOT_NEAR:
                    if name not in src[k]:
                        src[k] += "+" + name
                    continue
                union.append(float(t))
                src.append(name)
        o = np.argsort(union)
        out[s] = {"grid": grid, "union": [union[k] for k in o], "src": [src[k] for k in o], "has_hits": bool(labs)}
        print(song, s, len(grid), len(union), {k: sum(k in x for x in src) for k in ("grid", "onset", "model")}, flush=True)
    (OUT / song).mkdir(parents=True, exist_ok=True)
    (OUT / song / "candidates.json").write_text(json.dumps(out))
    return out


def score(song: str) -> None:
    """joint.run_loo (picked samples, log-mel) on each candidate set, by swapping joint.slots for the set."""
    cand = json.loads((OUT / song / "candidates.json").read_text())
    keep_slots, keep_out = joint.slots, joint.OUT
    joint.OUT = OUT
    try:
        for name in ("grid", "union"):
            def slots(pay, audio, stem, cs, _name=name):
                return np.array(cand[stem][_name])
            joint.slots = slots
            joint.run_loo(song, "picked", tag=f"_{name}", loss="mel")
    finally:
        joint.slots, joint.OUT = keep_slots, keep_out


def _pct(scores: np.ndarray, stems: list[str]) -> np.ndarray:
    """Within-sub-stem percentile (cymbal = ride + crash, different scales)."""
    out = np.zeros(len(scores))
    for st in set(stems):
        k = np.array([i for i, x in enumerate(stems) if x == st])
        out[k] = (np.argsort(np.argsort(scores[k], kind="stable")) + 1) / len(k)
    return out + scores * 1e-9


def act_at(act: np.ndarray, stem: str, t: float, win: float = 0.03) -> float:
    """The transcription model's largest activation for the sub-stem's class within win of t (a ranker that uses no
    reference)."""
    a, b = max(0, int((t - win) * 100)), int((t + win) * 100) + 1
    seg = act[a:b, MODEL_CLASS[stem]]
    return float(seg.max()) if len(seg) else 0.0


def matched(times, order, miss_t, k) -> int:
    """Misses recovered by the top-k candidates, one-to-one (greedy in rank order, nearest free miss within MATCH)."""
    free = list(miss_t)
    got = 0
    for i in order[:k]:
        if not free:
            break
        d = np.abs(np.array(free) - times[i])
        j = int(np.argmin(d))
        if d[j] < reference.MATCH:
            free.pop(j)
            got += 1
    return got


def evaluate(song: str) -> dict:
    from sklearn.metrics import average_precision_score

    pay = reference.song_payload(joint.WORK / song)
    masks = pay["masks"]
    inmask = lambda t: any(a <= t < b for a, b in masks)
    cand = json.loads((OUT / song / "candidates.json").read_text())
    ref = pay["reference"] or []
    misses = [r for r in ref if r["status"] == "miss" and not inmask(r["t"])]
    grid_t = np.array([t for t, _ in grid_positions(pay["bars"])])
    labels_in_song = {h["label"] for h in pay["hits"]}
    secs = max(pay["hits"][-1]["t"], 1.0) - sum(b - a for a, b in masks)
    act = model_act(song)
    loo = {name: json.loads((OUT / song / f"joint_loo_picked_{name}.json").read_text())["rows"] for name in ("grid", "union")}
    hits_by_stem = {}
    for h in pay["hits"]:
        st = osh.STEM_OF.get(h["label"])
        if st:
            hits_by_stem.setdefault(st, []).append(h["t"])
    res = {"song": song, "minutes": round(secs / 60, 2), "families": {}}
    for fam, stems in STEMS_OF_FAMILY.items():
        mt = np.array(sorted(r["t"] for r in misses if drum_view.COARSE[r["row"]] == fam))
        fr = {"misses": len(mt)}
        # structural limits of each miss
        st_hits = np.array(sorted(t for s in stems for t in hits_by_stem.get(s, [])))
        fam_misses = [r for r in misses if drum_view.COARSE[r["row"]] == fam]
        lim = {"off_grid": [], "near_hit": [], "class_never": [], "stem_no_hits": []}
        for r in fam_misses:
            lim["off_grid"].append(not len(grid_t) or np.min(np.abs(grid_t - r["t"])) > OFF_GRID)
            lim["near_hit"].append(bool(len(st_hits)) and np.min(np.abs(st_hits - r["t"])) < NEAR_HIT)
            lim["class_never"].append(r["row"] not in labels_in_song)
            lim["stem_no_hits"].append(not any(cand[s]["has_hits"] for s in stems))
        for name in ("grid", "union"):
            rows = [r for r in loo[name] if not r["existing"] and r["stem"] in stems and not inmask(r["t"])]
            ct = np.array([r["t"] for r in rows])
            cov = np.array([bool(len(ct)) and np.min(np.abs(ct - t)) < reference.MATCH for t in mt], bool)
            y = np.array([bool(len(mt)) and np.min(np.abs(mt - r["t"])) < reference.MATCH for r in rows], bool)
            o = {"n": len(rows), "per_min": round(len(rows) / (secs / 60), 1), "pos": int(y.sum()),
                 "coverage": round(float(cov.mean()), 3) if len(mt) else None,
                 "uncovered_by_limit": {k: int(sum(v[i] for i in range(len(mt)) if not cov[i])) for k, v in lim.items()}}
            stem_of = [r["stem"] for r in rows]
            for sc_name, sc in (("excess", [np.nan_to_num(r["excess"]) for r in rows]),
                                ("loo", [max(r[f"add:{l}"] for l in r["labels"]) for r in rows]),
                                ("model", [act_at(act, r["stem"], r["t"]) for r in rows])):
                sc = _pct(np.asarray(sc, float), stem_of) if rows else np.array([])
                order = np.argsort(-sc, kind="stable")
                o[sc_name] = {"ap": round(float(average_precision_score(y, sc)), 3) if 0 < y.sum() < len(y) else None,
                              "p10": int(y[order[:10]].sum()), "p20": int(y[order[:TOP]].sum()),
                              "recovered20": matched(ct, order, mt, TOP)}
            if name == "union":
                src = {}
                for s in stems:
                    for t, x in zip(cand[s]["union"], cand[s]["src"]):
                        if not inmask(t):
                            src[round(t, 4)] = x
                for part in ("grid", "onset", "model"):
                    pt = np.array([t for t, x in src.items() if part in x])
                    yp = [bool(len(mt)) and np.min(np.abs(mt - t)) < reference.MATCH for t in pt]
                    o[f"n_{part}"], o[f"posrate_{part}"] = len(pt), round(float(np.mean(yp)), 4) if len(pt) else None
                    o[f"coverage_{part}"] = (round(float(np.mean([bool(len(pt)) and np.min(np.abs(pt - t)) < reference.MATCH for t in mt])), 3)
                                             if len(mt) else None)
            fr[name] = o
        fr["limits"] = {k: int(sum(v)) for k, v in lim.items()}
        res["families"][fam] = fr
    (OUT / song / "p1_eval.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    return res


def table(rows) -> None:
    print("song | family | misses | grid: cov / per min / AP ex,loo,model / P@20 ex,loo,model / rec@20 ex,loo,model || union: same | union cov grid,onset,model | limits off-grid,near,class-never,no-hits")
    for r in rows:
        for fam, f in r["families"].items():
            if not f["misses"]:
                continue
            g, u = f["grid"], f["union"]
            fmt = lambda o: (f"{o['coverage']} / {o['per_min']} / {o['excess']['ap']},{o['loo']['ap']},{o['model']['ap']} / "
                             f"{o['excess']['p20']},{o['loo']['p20']},{o['model']['p20']} / "
                             f"{o['excess']['recovered20']},{o['loo']['recovered20']},{o['model']['recovered20']}")
            lim = f["limits"]
            print(f"{r['song'][:12]} | {fam} | {f['misses']} | {fmt(g)} || {fmt(u)} | {u['coverage_grid']},{u['coverage_onset']},{u['coverage_model']}"
                  f" | {lim['off_grid']},{lim['near_hit']},{lim['class_never']},{lim['stem_no_hits']}")


SINGLE = ("excess", "loo", "model")
FEATS = {"lr3": ["p_excess", "p_loo", "p_model"],
         "lr6": ["p_excess", "p_loo", "p_model", "act", "loo_slog", "ex_slog"]}


def combo_rows(song: str) -> dict:
    """{family: {"t", "y", "misses", features...}} for the grid candidates of the "possible miss" hint."""
    pay = reference.song_payload(joint.WORK / song)
    masks = pay["masks"]
    inmask = lambda t: any(a <= t < b for a, b in masks)
    misses = [r for r in pay["reference"] or [] if r["status"] == "miss" and not inmask(r["t"])]
    act = model_act(song)
    loo = json.loads((OUT / song / "joint_loo_picked_grid.json").read_text())["rows"]
    out = {}
    for fam, stems in STEMS_OF_FAMILY.items():
        mt = np.array(sorted(r["t"] for r in misses if drum_view.COARSE[r["row"]] == fam))
        rows = [r for r in loo if not r["existing"] and r["stem"] in stems and not inmask(r["t"])]
        stem_of = [r["stem"] for r in rows]
        raw = {"excess": np.array([np.nan_to_num(r["excess"]) for r in rows], float),
               "loo": np.array([max(r[f"add:{l}"] for l in r["labels"]) for r in rows], float),
               "model": np.array([act_at(act, r["stem"], r["t"]) for r in rows], float)}
        f = {"t": np.array([r["t"] for r in rows]), "misses": mt,
             "y": np.array([bool(len(mt)) and np.min(np.abs(mt - r["t"])) < reference.MATCH for r in rows], bool)}
        for k, v in raw.items():
            f[f"p_{k}"] = _pct(v, stem_of) if rows else v
        f["act"] = raw["model"]
        f["loo_slog"] = np.sign(raw["loo"]) * np.log1p(np.abs(raw["loo"]))
        f["ex_slog"] = np.sign(raw["excess"]) * np.log1p(np.abs(raw["excess"]))
        out[fam] = f
    return out


def _metrics(f: dict, sc: np.ndarray) -> dict:
    from sklearn.metrics import average_precision_score

    y = f["y"]
    order = np.argsort(-sc, kind="stable")
    return {"ap": float(average_precision_score(y, sc)) if 0 < y.sum() < len(y) else None,
            "p10": int(y[order[:10]].sum()), "p20": int(y[order[:TOP]].sum()),
            "recovered20": matched(f["t"], order, f["misses"], TOP)}


def combo(songs: list[str]) -> dict:
    """Combined rankers vs each single score, grid candidates. Percentile averages need no training; the logistic
    models are fitted leave-one-song-out (per family, and one pooled over families with a family one-hot)."""
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler

    R = {s: combo_rows(s) for s in songs}
    fams = list(STEMS_OF_FAMILY)
    scores = {s: {fam: {} for fam in fams} for s in songs}
    for s in songs:
        for fam in fams:
            f, sc = R[s][fam], scores[s][fam]
            for k in SINGLE:
                sc[k] = f[f"p_{k}"]
            sc["avg3"] = (f["p_excess"] + f["p_loo"] + f["p_model"]) / 3
            sc["avg_loo_model"] = (f["p_loo"] + f["p_model"]) / 2
            sc["avg_ex_model"] = (f["p_excess"] + f["p_model"]) / 2
            sc["max_loo_model"] = np.maximum(f["p_loo"], f["p_model"])

    def X(f, feats, fam=None):
        x = np.column_stack([f[k] for k in feats]) if len(f["y"]) else np.zeros((0, len(feats)))
        if fam is not None:
            x = np.column_stack([x] + [np.full(len(x), float(fam == g)) for g in fams])
        return x

    coefs = {}
    for name, feats in FEATS.items():
        for held in songs:
            train = [s for s in songs if s != held]
            for fam in fams:  # per family
                x = np.vstack([X(R[s][fam], feats) for s in train])
                y = np.concatenate([R[s][fam]["y"] for s in train])
                sca = StandardScaler().fit(x)
                m = LogisticRegression(C=1.0, max_iter=2000).fit(sca.transform(x), y)
                coefs.setdefault(f"{name}/{fam}", []).append(m.coef_[0].round(2).tolist())
                f = R[held][fam]
                scores[held][fam][name] = (m.decision_function(sca.transform(X(f, feats))) if len(f["y"]) else f["act"])
            # pooled over families (family one-hot), one model per held-out song
            x = np.vstack([X(R[s][fam], feats, fam) for s in train for fam in fams])
            y = np.concatenate([R[s][fam]["y"] for s in train for fam in fams])
            sca = StandardScaler().fit(x)
            m = LogisticRegression(C=1.0, max_iter=2000).fit(sca.transform(x), y)
            for fam in fams:
                f = R[held][fam]
                scores[held][fam][f"{name}_pooled"] = (m.decision_function(sca.transform(X(f, feats, fam)))
                                                       if len(f["y"]) else f["act"])
    res = {"songs": songs, "per_song": {}, "coefs": {k: np.mean(v, 0).round(2).tolist() for k, v in coefs.items()}}
    for s in songs:
        res["per_song"][s] = {fam: {"misses": len(R[s][fam]["misses"]), "n": len(R[s][fam]["y"]),
                                    **{k: _metrics(R[s][fam], v) for k, v in scores[s][fam].items()}}
                              for fam in fams}
    (OUT / "combo.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    return res


def combo_table(res: dict) -> None:
    songs = res["songs"]
    names = [k for k in res["per_song"][songs[0]]["kick"] if k not in ("misses", "n")]
    print("pooled over songs: family | ranker | mean AP | P@10 | P@20 | rec@20")
    for fam in STEMS_OF_FAMILY:
        for k in names:
            ms = [res["per_song"][s][fam][k] for s in songs if res["per_song"][s][fam]["misses"]]
            aps = [m["ap"] for m in ms if m["ap"] is not None]
            print(f"{fam} | {k} | {np.mean(aps):.3f} | {sum(m['p10'] for m in ms)} | {sum(m['p20'] for m in ms)} | "
                  f"{sum(m['recovered20'] for m in ms)}")
    print("\nper song: song | family | misses | ranker AP / P@10 / P@20 / rec@20 ...")
    for s in songs:
        for fam in STEMS_OF_FAMILY:
            r = res["per_song"][s][fam]
            if not r["misses"]:
                continue
            cells = " | ".join(f"{k} {r[k]['ap'] if r[k]['ap'] is None else round(r[k]['ap'], 3)}/{r[k]['p10']}/"
                               f"{r[k]['p20']}/{r[k]['recovered20']}" for k in names)
            print(f"{s[:12]} | {fam} | {r['misses']} | {cells}")
    print("\nmean LR coefficients (standardised):", json.dumps(res["coefs"]))


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    songs = args or joint.REF_SONGS
    if "--combo" in sys.argv:  # combined rankers on the grid candidates (needs the scored sets above)
        combo_table(combo(songs))
    elif "--eval" in sys.argv:
        rows = [evaluate(s) for s in songs]
        table(rows)
    else:
        for s in songs:
            build(s)
            score(s)
            table([evaluate(s)])
