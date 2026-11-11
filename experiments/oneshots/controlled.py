"""Round 2 / P2: controlled perturbations on confirmed short segments - where does "render vs sub-stem" fail?
(docs/oneshots-joint.md "P2")

Confirmed items: a hit (or empty grid slot) whose family has only reference-correct hits and no miss within CONF of it,
not masked; up to MAX_ITEMS hits per sub-stem and as many slots. Sample bank: per label, the oneshots median
kit of reference-correct hits whose sample window does not touch any tested window (fixed: never rebuilt from the tests).

Tests, each a pair (correct version, wrong version) of the score around one hit or slot of a segment:
  delete   correct = the hit is there; wrong = it is deleted
  add      correct = the empty grid slot stays empty; wrong = a hit (random label of the sub-stem) is added there
  relabel  correct = the hit's label; wrong = another label of its sub-stem (hh, toms)
  shift    correct = the hit at its onset; wrong = SHIFT_MS earlier or later
Every hit present in a version gets the same local search: gain GAINS_DB around its level gain x time TIMES_MS; the
version's loss is its best. Losses on the window LOO_WIN around the hit (as joint.run_loo), three scores:
  logmel     joint.logmel_items (floored log-mel |dB|)
  transient  |dB| of the positive time-difference of the same floored log-mel (onset flux): attacks, not tails
  combo      logmel + transient
add / delete compare versions with different hit counts: a complexity cost LAMBDA per hit (per score) is fitted on the
dev songs (balanced accuracy of add + delete) and reported on the other songs (two folds).
Layers: synth = the target is the bank render of the confirmed score with per-hit jitter (gain +-JIT_DB, time
+-JIT_MS, unknown to the scorer) and noise at NOISE_DB under the sub-stem's peak; real = the sub-stem + separation residual.
Items are isolated when no other hit of the sub-stem is within the window, else overlapped.

    .venv/bin/python experiments/oneshots/controlled.py [song ...]     # tests -> work/_oneshots/joint/p2/<song>/p2.json
    .venv/bin/python experiments/oneshots/controlled.py --eval
"""

import json
import sys
from pathlib import Path

import numpy as np
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import joint  # noqa: E402
from drumscribe.parts.drums import oneshots as osh# noqa: E402
from drumscribe.parts.drums import view as drum_view# noqa: E402

SR = osh.SR
OUT = joint.OUT / "p2"
CONF = (0.5, 0.75)  # s before / after: a hit or slot is confirmed when its family has only ok hits and no miss here
MAX_ITEMS = 80  # tested hits per sub-stem (spread over the song); as many empty slots
GAINS_DB = (-4, -2, 0, 2, 4)
TIMES_MS = (-2, -1, 0, 1, 2)
SHIFT_MS = 15
JIT_DB, JIT_MS, NOISE_DB = 2.0, 1.0, 60.0
SCORES = ("logmel", "transient", "combo")
DEV = joint.REF_SONGS[:3]


def bank(audio, pay, cands, segs):
    """{label: mono sample}, {label: level ref}: ok hits whose window does not touch a segment (>= 2 per label)."""
    status = {h["i"]: h.get("status") for h in pay["hits"]}
    touch = lambda c: any(c.t - osh.PRE < b and c.t + osh.TAIL[c.label] > a for a, b in segs)
    src = {}
    for l, cs in cands.items():
        good = [c for c in cs if status.get(c.i) == "ok" and not touch(c)]
        if len(good) >= 2:
            osh._score(good)
            src[l] = good
    kit = osh.build_kit(audio, src, *osh.KIT_METHOD)
    lref = {l: float(np.median([c.level for c in cs])) for l, cs in src.items()}
    mono = {}
    for l, ls in kit.items():
        L = ls[len(ls) // 2]
        mono[l] = (L.audio.mean(0) * 10 ** ((lref[l] - L.level) / 20)).astype(np.float32)
    return mono, lref


_LM = None


def scores(x: torch.Tensor, y: torch.Tensor, floor: float) -> dict[str, np.ndarray]:
    global _LM
    if _LM is None:
        import librosa
        _LM = torch.tensor(librosa.filters.mel(sr=SR, n_fft=1024, n_mels=64, fmin=30, fmax=16000))
    win = torch.hann_window(1024)
    f = lambda z: torch.clamp(10 * torch.log10(_LM @ torch.stft(z, 1024, 256, window=win, return_complex=True).abs() ** 2 + 1e-10), min=floor)
    X, Y = f(x), f(y)
    lm = torch.mean(torch.abs(X - Y).flatten(1), dim=1)
    flux = lambda F: torch.relu(torch.diff(F, dim=-1))
    tr = torch.mean(torch.abs(flux(X) - flux(Y)).flatten(1), dim=1)
    return {"logmel": lm.numpy(), "transient": tr.numpy(), "combo": (lm + tr).numpy()}


def run(song: str, seed: int = 0) -> dict:
    rng = np.random.default_rng(seed)
    audio, pay, cands, _, _, n, _ = joint.song_setup(song)
    status = {h["i"]: h.get("status") for h in pay["hits"]}
    a_, b_ = int(joint.LOO_WIN[0] * SR), int(joint.LOO_WIN[1] * SR)
    W = b_ - a_
    pad = 2 * SR
    items, n_bank = [], {}
    for s in osh.STEMS:
        fam = joint.FAMILY_OF_STEM[s]
        fam_hits = [h for h in pay["hits"] if h["family"] in fam]
        ft = np.array([h["t"] for h in fam_hits])
        fbad = np.array(sorted([h["t"] for h in fam_hits if h.get("status") != "ok"] +
                               [r["t"] for r in (pay["reference"] or []) if r["status"] == "miss" and drum_view.COARSE[r["row"]] in fam]))
        confirmed = lambda t: (not (len(fbad) and np.any((fbad > t - CONF[0]) & (fbad < t + CONF[1])))
                               and not any(a - CONF[1] < t < b + CONF[0] for a, b in pay["masks"]))
        stem_cands = {l: cs for l, cs in cands.items() if osh.STEM_OF[l] == s}
        all_cs = sorted((c for cs in stem_cands.values() for c in cs), key=lambda c: c.t)
        test_hits = [c for c in all_cs if status.get(c.i) == "ok" and confirmed(c.t)]
        if len(test_hits) > MAX_ITEMS:
            test_hits = [test_hits[int(k)] for k in np.linspace(0, len(test_hits) - 1, MAX_ITEMS)]
        test_slots = [float(t) for t in joint.slots(pay, audio, s, all_cs) if confirmed(t)] if all_cs else []
        rng.shuffle(test_slots)
        test_slots = test_slots[: len(test_hits)]
        segs = [(t - CONF[0], t + CONF[1]) for t in [c.t for c in test_hits] + test_slots]
        mono, lref = bank(audio, pay, stem_cands, segs)
        n_bank[s] = {l: len(v) for l, v in mono.items()}
        labs = sorted(mono)
        if not labs or not test_hits:
            continue
        test_hits = [c for c in test_hits if c.label in mono]
        cs = [c for c in all_cs if c.label in mono]
        ct = np.array([c.t for c in cs])
        gain = lambda t, l, env: 10 ** ((float(osh._db(osh._window(env, t, t + osh.LEVEL_WIN).max())) - lref[l]) / 20)
        g0 = {c.i: 10 ** ((c.level - lref[c.label]) / 20) for c in cs}
        pos = lambda t: int(round((t - osh.PRE) * SR)) + pad
        # model render (bank, level gains) and the synthetic target (bank, jittered gains / times, noise)
        ren = np.zeros(n + 2 * pad + 3 * SR, np.float32)
        syn = np.zeros_like(ren)
        for c in cs:
            h = g0[c.i] * mono[c.label]
            ren[pos(c.t): pos(c.t) + len(h)] += h
            p = pos(c.t) + int(round(rng.uniform(-JIT_MS, JIT_MS) * SR / 1000))
            hj = h * 10 ** (rng.uniform(-JIT_DB, JIT_DB) / 20)
            syn[p: p + len(hj)] += hj
        y = np.zeros_like(ren)
        y[pad: pad + n] = audio.source("resid", s)[:, :n].mean(0)
        peak = float(np.max(np.abs(y)))
        syn += (rng.standard_normal(len(syn)) * peak * 10 ** (-NOISE_DB / 20)).astype(np.float32)
        floor = joint.stem_floor(y[pad: pad + n])
        targets = {"synth": syn, "real": y}
        envs = {"synth": osh._envelope(syn[pad: pad + n]), "real": audio.env[s]}  # level of an added / relabelled hit

        def versions(t_win, base, present):
            """All search variants of one version: base (window-sized array) + each present hit (t, label, gain)
            at every gain x time of the search grid (one hit searched; the others at their own values)."""
            w0 = pos(t_win) + a_ + int(osh.PRE * SR)
            out = []
            if not present:
                return w0, [base]
            t, l, g = present[0]
            h = mono[l]
            for gd in GAINS_DB:
                for dt in TIMES_MS:
                    x = base.copy()
                    p = pos(t) + int(round(dt * SR / 1000)) - w0
                    lo, hi = max(0, p), min(W, p + len(h))
                    if hi > lo:
                        x[lo:hi] += g * 10 ** (gd / 20) * h[lo - p: hi - p]
                    out.append(x)
            return w0, out

        def window(arr, w0):
            return arr[w0: w0 + W].copy()

        def scored(it):
            """Both layers, every score: each version's best loss over its search grid. A hit given as (t, label, None)
            takes its level gain from the layer's own envelope."""
            t_win, base = it.pop("t_win"), it.pop("base")
            for layer, tgt in targets.items():
                yw = torch.tensor(window(tgt, it["w0"]))
                for v in ("C", "W"):
                    pres = [(t, l, g if g is not None else gain(t, l, envs[layer])) for t, l, g in it[v]]
                    X = torch.tensor(np.stack(versions(t_win, base, pres)[1]))
                    sc = scores(X, yw[None].expand(len(X), -1), floor)
                    for k in SCORES:
                        it[f"{layer}_{k}_{v}"] = float(sc[k].min())
            del it["C"], it["W"]
            return it

        def minus(w0, c):
            x = window(ren, w0)
            p = pos(c.t) - w0
            h = g0[c.i] * mono[c.label]
            lo, hi = max(0, p), min(W, p + len(h))
            x[lo:hi] -= h[lo - p: hi - p]
            return x

        for c in test_hits:
            near = np.sum(np.abs(ct - c.t) < joint.LOO_WIN[1]) - 1
            iso = bool(near == 0)
            w0 = pos(c.t) + a_ + int(osh.PRE * SR)
            bm = minus(w0, c)
            own = (c.t, c.label, g0[c.i])
            tests = [("delete", [own], [])]
            others = [l for l in labs if l != c.label]
            if others:
                l2 = others[rng.integers(len(others))]
                tests.append(("relabel", [own], [(c.t, l2, None)]))
            sh = SHIFT_MS / 1000 * (1 if rng.random() < 0.5 else -1)
            tests.append(("shift", [own], [(c.t + sh, c.label, g0[c.i])]))
            for kind, cv, wv in tests:
                items.append(scored({"stem": s, "t": c.t, "kind": kind, "iso": iso, "w0": w0,
                                     "t_win": c.t, "base": bm, "C": cv, "W": wv, "nC": len(cv), "nW": len(wv)}))
        for t in test_slots:
            near = np.sum(np.abs(ct - t) < joint.LOO_WIN[1])
            w0 = pos(t) + a_ + int(osh.PRE * SR)
            base = window(ren, w0)
            l = labs[rng.integers(len(labs))]
            items.append(scored({"stem": s, "t": float(t), "kind": "add", "iso": bool(near == 0), "w0": w0,
                                 "t_win": t, "base": base, "C": [], "W": [(t, l, None)], "nC": 0, "nW": 1}))
        print(song, s, len(test_hits), "hits", len(test_slots), "slots", flush=True)
    res = {"song": song, "items": items}
    (OUT / song).mkdir(parents=True, exist_ok=True)
    (OUT / song / "p2.json").write_text(json.dumps(res, ensure_ascii=False))
    return res


def margin(it, layer, k, lam=0.0) -> float:
    """> 0: the correct version wins (lower loss + complexity)."""
    return (it[f"{layer}_{k}_W"] + lam * it["nW"]) - (it[f"{layer}_{k}_C"] + lam * it["nC"])


def win(m: float) -> float:
    return 1.0 if m > 1e-9 else 0.5 if m > -1e-9 else 0.0


def fit_lambda(items, layer, k) -> float:
    """Complexity cost per hit maximising the balanced accuracy of add + delete."""
    ad = [it for it in items if it["kind"] in ("add", "delete")]
    best = (-1, 0.0)
    for lam in np.linspace(-1, 3, 81):
        acc = [np.mean([win(margin(it, layer, k, lam)) for it in ad if it["kind"] == kind]) for kind in ("add", "delete")
               if any(it["kind"] == kind for it in ad)]
        if np.mean(acc) > best[0]:
            best = (float(np.mean(acc)), float(lam))
    return best[1]


def evaluate(songs) -> None:
    allr = {s: json.loads((OUT / s / "p2.json").read_text()) for s in songs if (OUT / s / "p2.json").exists()}
    dev = [s for s in DEV if s in allr]
    folds = [(dev, [s for s in allr if s not in dev]), ([s for s in allr if s not in dev], dev)]
    for layer in ("synth", "real"):
        print(f"\n== {layer}: correct beats wrong, % (n); add / delete with the dev-fitted cost (lambda per fold)")
        for k in SCORES:
            lams = [round(fit_lambda([it for s in d for it in allr[s]["items"] if s in allr], layer, k), 2) for d, _ in folds]
            line = []
            for kind in ("delete", "add", "relabel", "shift"):
                for iso in (True, False):
                    wins, tot = 0, 0
                    for (d, test), lam in zip(folds, lams):
                        its = [it for s in test if s in allr for it in allr[s]["items"] if it["kind"] == kind and it["iso"] == iso]
                        lam_ = lam if kind in ("add", "delete") else 0.0
                        wins += sum(win(margin(it, layer, k, lam_)) for it in its)
                        tot += len(its)
                    line.append(f"{kind}{'-iso' if iso else '-ovl'} {100 * wins / max(1, tot):.0f} ({tot})")
            print(f"{k:9} lambda {lams} | " + " | ".join(line))
    print("\n== per song, combo score, real layer, all items (lambda 0 for add / delete):")
    for s, r in allr.items():
        its = r["items"]
        print(s[:12], " ".join(f"{kind}:{100 * np.mean([win(margin(it, 'real', 'combo')) for it in its if it['kind'] == kind]):.0f}"
                               for kind in ("delete", "add", "relabel", "shift") if any(it["kind"] == kind for it in its)))


if __name__ == "__main__":
    torch.set_num_threads(2)
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if "--eval" in sys.argv:
        evaluate(args or joint.REF_SONGS)
    else:
        for s in args or joint.REF_SONGS:
            run(s)
        evaluate(args or joint.REF_SONGS)
