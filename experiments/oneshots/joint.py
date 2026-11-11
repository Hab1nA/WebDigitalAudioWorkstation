"""Joint fit of the song's one-shots and the transcription against the drumsep sub-stems, so that a wrong score is not
absorbed into the samples (write-up: docs/oneshots-joint.md).

Model, per sub-stem (mono, sub-stem + separation residual as in optimize.py):
    stem(t) ~= sum_j sum_l a_jl * h_l(t - tau_j - delta_j)
  h_l      sample of label l: the picked kit (middle layer, rescaled to the label's median level) x a learned smooth
           time-frequency mask (optimize.refine_mask's parameterisation)
  tau_j    candidate onset: an existing hit's refined onset, or an empty 16th / triplet grid slot snapped to the
           sub-stem envelope; delta_j = D tanh(u_j) a fractional delay (windowed sinc, 16 taps)
  a_jl     activation: per-hit gain a0 exp(s_j) of its own label only ("hits" mode), or nonnegative over every label of
           the sub-stem with an L1 penalty ("score" mode; existing hits start one-hot at their level gain, empty slots
           at 0)
Rendering: per tile, impulse trains (sinc kernels at the fractional positions, weighted by the activations) FFT-
convolved with the samples. Fits are full-coverage (every step renders every 4 s tile of the regions, gradients
accumulated): stochastic crops with Adam let the sparse per-hit parameters random-walk to their bounds. Loss:
multi-resolution STFT (optimize.mrstft_dev) or, with FIT_LOSS = "mel", floored log-mel |dB| (logmel_items) - the
log-magnitude MR-STFT rewards explaining quiet bleed, which ruined the add / delete read-out.

  --hits:  step 1, held-out check. Every 4th 8 s block is held out; masks (and per-hit params) are fitted on training
           blocks; on held-out blocks the per-hit params of held-out hits are fitted at test time with the samples
           frozen (they are inferred from the audio, like the level gains are). Compares picked / mask / mask + per-hit.
  --score: steps 2-3 on songs with a reference score: alternate mask fits and activation fits over the whole song,
           read the activations as add / delete / relabel suggestions, score them against reference.mark_status, against
           the base rates, and against "stem much louder than render" (excess_abs) / per-hit |dB| distance at the same
           candidates. --mel: log-mel loss.
  --loo:   no fitting: per candidate, the loss change of deleting / adding / relabelling it with everything else fixed
           (run_loo), with picked / oracle (from reference-correct hits only) / self-cleaned samples.

Round 2 / P0 (docs/oneshots-joint.md "P0"): --hits builds the kit from training-block hits only, fits and evaluates
the held-out per-hit params on the same objective, and freezes non-target params; --loo reports the oracle's
per-class sample sources and relabel accuracy / net corrections; --diag runs the numeric checks.

    .venv/bin/python experiments/oneshots/joint.py --hits [--stems kick,snare] [song ...]       # table 1
    .venv/bin/python experiments/oneshots/joint.py --score --mel [--variants act,joint] [--stems snare,hh] [--l1 0.02] [song ...]  # 2a
    .venv/bin/python experiments/oneshots/joint.py --loo [--samples picked,oracle,self] [--loss mel|mr] [song ...]  # 2b, contamination
    .venv/bin/python experiments/oneshots/joint.py --summary [--loss mel]                       # 2b / contamination tables
    .venv/bin/python experiments/oneshots/joint.py --diag [song ...]                            # P0 numeric checks
    .venv/bin/python experiments/oneshots/joint.py --smoke [song]                               # every path on a 24 s clip
Options: --out DIR (default work/_oneshots/joint), --clip T0:T1 (seconds; regions, slots and candidates inside it).
"""

import json
import sys
import time
from pathlib import Path

import numpy as np
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from drumscribe.parts.drums import oneshots as osh# noqa: E402
from drumscribe.parts.drums.gaps import grid_positions  # noqa: E402
from drumscribe.dev import reference  # noqa: E402
from drumscribe.parts.drums import view as drum_view# noqa: E402
from optimize import (BLOCK, HOLDOUT, MASK_BANDS, MASK_HOP, MASK_LR, MASK_NFFT, MASK_SMOOTH,  # noqa: E402
                      _band_matrix, mrstft_dev)

SR = osh.SR
WORK = Path("work")
OUT = WORK / "_oneshots" / "joint"
CLIP = None  # (t0, t1) s: restrict regions / candidates to this clip (smoke runs, diagnostics)
POS_LOCAL = True  # render: subtract the tile start in float64 before float32 (False: round-1 behaviour)
HIT_SONGS = ["01 GO MY WAY!! ー藤田ことねCOVERー", "07. 「ねえ、言っちゃうよ。」", "04. いつだって僕らは", "Butter-Fly", "02. SUNFADED", "future"]
REF_SONGS = ["04. いつだって僕らは", "Butter-Fly", "02. SUNFADED", "future", "01. Star-mine", "ENDROLL feat. SennaRin, Hiroyuki SAWANO"]
TAPS = 16
FAMILY_OF_STEM = {"kick": {"kick"}, "snare": {"snare"}, "toms": {"tom"}, "hh": {"hihat"}, "ride": {"cymbal"}, "crash": {"cymbal"}}
SLOT_NEAR = 0.04  # s: an empty grid slot closer than this to an existing hit on the sub-stem is not a candidate
SNAP = 0.03  # s: an empty slot moves to the sub-stem onset within this
torch.set_num_threads(2)


def frac_kernel(frac: torch.Tensor) -> torch.Tensor:
    """(N,) fractions in [0, 1) -> (N, TAPS) Hann-windowed sinc taps at offsets -7..8 from floor(position)."""
    k = torch.arange(-TAPS // 2 + 1, TAPS // 2 + 1, dtype=torch.float32)
    x = k[None] - frac[:, None]
    return torch.sinc(x) * (0.5 + 0.5 * torch.cos(np.pi * x / (TAPS // 2 + 1)))


class StemModel(torch.nn.Module):
    def __init__(self, y: np.ndarray, samples: dict[str, np.ndarray], onset: np.ndarray, init: np.ndarray,
                 dmax: np.ndarray, mode: str, learn_mask: bool = True):
        """y: mono target; samples: label -> mono sample (starts PRE before the onset); onset: (N,) s; init: (N, K)
        activations; dmax: (N,) s bound of the timing offset; mode: hits | score."""
        super().__init__()
        self.labels = sorted(samples)
        self.K = len(self.labels)
        self.Y = torch.tensor(y, dtype=torch.float32)
        self.L = {l: len(samples[l]) for l in self.labels}
        self.maxL = max(self.L.values())
        self.win = torch.hann_window(MASK_NFFT)
        self.Z = [torch.stft(torch.tensor(samples[l]), MASK_NFFT, MASK_HOP, window=self.win, return_complex=True) for l in self.labels]
        self.Wb = _band_matrix(MASK_BANDS, MASK_NFFT // 2 + 1)
        self.B = torch.nn.ParameterList([torch.nn.Parameter(torch.zeros(MASK_BANDS, z.shape[-1]), requires_grad=learn_mask) for z in self.Z])
        self.pos0 = torch.tensor((onset - osh.PRE) * SR, dtype=torch.float64)
        self.dmax = torch.tensor(dmax * SR, dtype=torch.float32)
        self.u = torch.nn.Parameter(torch.zeros(len(onset)))
        self.mode = mode
        self.a0 = torch.tensor(init, dtype=torch.float32)
        if mode == "hits":
            self.s = torch.nn.Parameter(torch.zeros(len(onset)))
        else:
            self.a = torch.nn.Parameter(torch.tensor(init, dtype=torch.float32))
        self._order = np.argsort(onset)
        self._sorted = np.asarray(onset - osh.PRE)[self._order] * SR

    def act(self) -> torch.Tensor:
        return self.a0 * torch.exp(self.s)[:, None] if self.mode == "hits" else self.a

    def delta(self) -> torch.Tensor:
        return self.dmax * torch.tanh(self.u)

    def waves(self) -> torch.Tensor:
        out = []
        for k, l in enumerate(self.labels):
            G = torch.exp(self.Wb @ self.B[k])
            h = torch.istft(self.Z[k] * G, MASK_NFFT, MASK_HOP, window=self.win, length=self.L[l])
            out.append(torch.nn.functional.pad(h, (0, self.maxL - self.L[l])))
        return torch.stack(out)  # (K, maxL)

    def sel(self, c0: int, C: int) -> np.ndarray:
        lo = np.searchsorted(self._sorted, c0 - self.maxL - TAPS - 2000)
        hi = np.searchsorted(self._sorted, c0 + C + TAPS + 2000)
        return self._order[lo:hi]

    def render(self, c0s: list[int], C: int, H: torch.Tensor | None = None, only: np.ndarray | None = None) -> torch.Tensor:
        """(B, C) render of chunks [c0, c0 + C). only: bool (N,) - render just these candidates."""
        H = self.waves() if H is None else H
        T = C + self.maxL
        nfft = 1 << int(np.ceil(np.log2(T + self.maxL)))
        A, D = self.act(), self.delta()
        trains = []
        for c0 in c0s:
            j = self.sel(c0, C)
            if only is not None:
                j = j[only[j]]
            tr = torch.zeros(self.K * T)
            if len(j):
                jt = torch.tensor(j)
                if POS_LOCAL:  # float32 has 1-sample spacing above 190 s of song: make the position local first
                    p = (self.pos0[jt] - float(c0 - self.maxL)).float() + D[jt]
                else:
                    p = self.pos0[jt].float() + D[jt] - (c0 - self.maxL)
                fl = torch.floor(p.detach())
                kern = frac_kernel(p - fl)  # (n, TAPS)
                idx = fl.long()[:, None] + torch.arange(-TAPS // 2 + 1, TAPS // 2 + 1)[None]
                ok = (idx >= 0) & (idx < T)
                vals = A[jt][:, :, None] * (kern * ok)[:, None, :]  # (n, K, TAPS)
                flat = (torch.arange(self.K)[None, :, None] * T + idx.clamp(0, T - 1)[:, None, :])
                tr = tr.index_add(0, flat.reshape(-1), vals.reshape(-1))
            trains.append(tr.view(self.K, T))
        Tr = torch.stack(trains)  # (B, K, T)
        out = torch.fft.irfft((torch.fft.rfft(Tr, n=nfft) * torch.fft.rfft(H, n=nfft)[None]).sum(1), n=nfft)
        return out[:, self.maxL: self.maxL + C]

    def target(self, c0s: list[int], C: int) -> torch.Tensor:
        return torch.stack([self.Y[c0: c0 + C] for c0 in c0s])


def in_clip(t: float) -> bool:
    return CLIP is None or CLIP[0] <= t < CLIP[1]


def regions_of(n: int, which: str) -> list[tuple[int, int]]:
    """Sample intervals of the training (which=train) / held-out (test) blocks, or the whole song (all); inside CLIP."""
    lo, hi = (0, n) if CLIP is None else (int(CLIP[0] * SR), min(n, int(CLIP[1] * SR)))
    if which == "all":
        return [(lo, hi)]
    nb = int(n / SR // BLOCK)
    keep = [b for b in range(nb) if (b % HOLDOUT == HOLDOUT - 1) == (which == "test")]
    out = [(int(b * BLOCK * SR), int((b + 1) * BLOCK * SR)) for b in keep]
    return [(a, b) for a, b in out if a >= lo and b <= hi]


TILE = 4.0  # s
SUB = 12  # tiles per forward/backward (gradients accumulated over the whole pass)


def tiles_of(regions, rng=None, tile: float = TILE) -> list[tuple[int, int]]:
    """Contiguous tiles over the regions, with a random phase (tile borders move between passes) when rng is given."""
    nT = int(tile * SR)
    out = []
    for a, b in regions:
        off = int(rng.integers(nT)) if rng is not None else 0
        starts = [a] + list(range(a + off, b, nT)) if off else list(range(a, b, nT))
        starts = sorted(set(starts))
        out += [(s, min(e, b)) for s, e in zip(starts, starts[1:] + [b]) if min(e, b) - s > SR // 4]
    return out


FIT_LOSS = "mr"  # mr: optimize.mrstft_dev | mel: logmel_items with the sub-stem's fixed floor (model.floor)


def fit_loss(model, x, y):
    if FIT_LOSS == "mel":
        return logmel_items(x, y, model.floor).mean() / 10  # dB / 10: about the scale of the MR-STFT loss
    return mrstft_dev(x, y)


def fit_full(model: StemModel, regions, steps: int, groups: list[dict], penalty=None, seed: int = 0, log=None,
             tile: float = TILE, phase: bool = True, sub: int = SUB, frozen=None):
    """Full-coverage steps: every step renders every tile of the regions (gradients accumulated), so every per-hit
    parameter gets its gradient each step. penalty(model) is added once per step (not per tile). tile / phase / sub:
    tiling (phase=False, sub=1, tile=BLOCK: exactly eval_obj on whole blocks). frozen: [(param, bool rows)] whose
    gradients are zeroed every step (Adam then never moves them)."""
    rng = np.random.default_rng(seed) if phase else None
    opt = torch.optim.Adam(groups)
    hist = []
    for step in range(steps):
        tl = tiles_of(regions, rng, tile)
        tot_secs = sum(e - a for a, e in tl) / SR
        opt.zero_grad()
        H = model.waves()
        Hd = H.detach().requires_grad_(H.requires_grad)
        lsum = 0.0
        by_len = {}
        for a, e in tl:
            by_len.setdefault(e - a, []).append(a)
        for C, starts in by_len.items():
            for k in range(0, len(starts), sub):
                c0s = starts[k: k + sub]
                w = len(c0s) * C / SR / tot_secs
                loss = fit_loss(model, model.render(c0s, C, Hd), model.target(c0s, C)) * w
                if loss.requires_grad:
                    loss.backward()
                lsum += float(loss.detach())
        if H.requires_grad and Hd.grad is not None:
            sm = MASK_SMOOTH * sum(torch.mean(torch.diff(b, dim=0) ** 2) + torch.mean(torch.diff(b, dim=1) ** 2)
                                   for b in model.B if b.requires_grad)
            torch.autograd.backward([H, sm], [Hd.grad, None])
        if penalty is not None:
            penalty(model).backward()
        for prm, rows in frozen or []:
            if prm.grad is not None:
                prm.grad[torch.as_tensor(rows)] = 0
        opt.step()
        if model.mode == "score":
            with torch.no_grad():
                model.a.clamp_(min=0)
        hist.append(lsum)
        if log and (step % 20 == 0 or step == steps - 1):
            print(log, step, round(lsum, 4), flush=True)
    return hist


@torch.no_grad()
def eval_blocks(model: StemModel, regions) -> float:
    """MR-STFT over whole held-out blocks (mean over blocks)."""
    vals = []
    H = model.waves()
    for a, b in regions:
        vals.append(float(mrstft_dev(model.render([a], b - a, H), model.target([a], b - a))))
    return float(np.mean(vals))


# ------------------------------------------------------------------ data

def song_setup(song: str, oracle: bool = False, exclude: set | None = None, train_only: bool = False):
    """oracle: samples (and reference levels) only from hits the reference score marks ok - the best case of
    cleaning the score before / while building the samples; a class with < 4 ok hits falls back to all its hits
    (info marks it: not a clean oracle). exclude: hit indices left out of the samples (the model's own delete /
    relabel suggestions: one round of alternating samples and score). train_only: samples and levels only from hits
    whose sample window [t - PRE, t + TAIL] lies inside one training block (strict, no fallback; a class without
    such hits gets no sample). Returns audio, pay, cands, mono, lref, n, info (per class: what the sample is made of)."""
    d = WORK / song
    audio = osh.Audio.load(d)
    pay = reference.song_payload(d)
    hits = [(h["t"], h["label"]) for h in pay["hits"]]
    cands = osh.candidates(audio, hits)
    n = min(audio.drums.shape[1], *(y.shape[1] for y in audio.stems.values()))
    status = {h["i"]: h.get("status") for h in pay["hits"]}
    src = cands
    info = {}
    if oracle or exclude:
        ok = ({h["i"] for h in pay["hits"] if h.get("status") == "ok"} if oracle
              else {h["i"] for h in pay["hits"]} - exclude)
        src = {}
        for l, cs in cands.items():
            good = [c for c in cs if c.i in ok]
            src[l] = good if len(good) >= 4 else cs
            info[l] = {"n": len(cs), "n_ok" if oracle else "n_kept": len(good), "fallback": len(good) < 4}
        for cs in src.values():
            osh._score(cs)
    if train_only:
        train = regions_of(n, "train")
        inside = lambda c: any(a <= (c.t - osh.PRE) * SR and (c.t + osh.TAIL[c.label]) * SR <= b for a, b in train)
        src = {}
        for l, cs in cands.items():
            good = [c for c in cs if inside(c)]
            info[l] = {"n": len(cs), "n_train": len(good)}
            if good:
                src[l] = good
                osh._score(good)
    picked = osh.build_kit(audio, src, *osh.KIT_METHOD)
    lref = {l: float(np.median([c.level for c in cs])) for l, cs in src.items()}
    mono = {}
    for l, ls in picked.items():
        L = ls[len(ls) // 2]
        mono[l] = (L.audio.mean(0) * 10 ** ((lref[l] - L.level) / 20)).astype(np.float32)
        used = L.src["i"] if L.src["kind"] == "median" else [L.src["i"]]
        st = [status.get(i) for i in used]
        info.setdefault(l, {"n": len(cands[l])})
        info[l].update({"layer": L.src["kind"], "used": used,
                        "used_status": {k: st.count(k) for k in dict.fromkeys(st)}})
    for l in cands:
        if l not in lref:  # no sample: rendered at the median level of its own hits (never happens without train_only)
            lref[l] = float(np.median([c.level for c in cands[l]]))
    return audio, pay, cands, mono, lref, n, info


def stem_hits(cands, lref, labs):
    cs = sorted((c for l in labs for c in cands.get(l, [])), key=lambda c: c.t)
    onset = np.array([c.t for c in cs])
    init = np.zeros((len(cs), len(labs)), np.float32)
    for j, c in enumerate(cs):
        init[j, labs.index(c.label)] = 10 ** ((c.level - lref[c.label]) / 20)
    return cs, onset, init


# ------------------------------------------------------------------ step 1: per-hit timing and gain

HIT_DMAX = 0.010
HIT_STEPS = 80  # full-coverage steps (each renders every training tile)
TEST_STEPS = 60
HIT_LR = 0.01
GAIN_PRIOR = 0.02  # x mean s^2 over the hits being fitted


def gain_prior_on(rows: torch.Tensor):
    """The gain prior over the hits being fitted only (the frozen ones would dilute it by N / N_fitted)."""
    return lambda m: GAIN_PRIOR * torch.mean(m.s[rows] ** 2)


def eval_obj(m: StemModel, regions, rows: torch.Tensor) -> dict:
    """The held-out objective the test-time fit minimises: whole-block MR-STFT (mean over blocks, as eval_blocks)
    + the gain prior over the held-out hits."""
    data_ = eval_blocks(m, regions)
    with torch.no_grad():
        prior = float(gain_prior_on(rows)(m)) if rows.any() else 0.0
    return {"data": data_, "prior": prior}


def run_hits(song: str, stems=None, tag: str = "") -> dict:
    """Held-out check of per-hit timing / gain (see module doc). The kit (samples and level references) comes from
    training-block hits only (song_setup train_only). Variants per sub-stem:
      picked / picked+hit@test   the picked kit; + per-hit params of held-out hits fitted on the held-out blocks
      mask / mask+hit@test       learned mask (per-hit fixed during training)
      joint / joint+hit@test     mask and per-hit params of training hits fitted together on training blocks
    Training never moves held-out hits' params; the test-time fit moves only held-out hits' params, on exactly the
    objective that is reported (whole held-out blocks, no random phase, gain prior over the held-out hits)."""
    t0 = time.time()
    audio, pay, cands, mono, lref, n, info = song_setup(song, train_only=True)
    train, test = regions_of(n, "train"), regions_of(n, "test")
    res = {"song": song, "per_stem": {}, "kit": info}
    for s in stems or osh.STEMS:
        labs = sorted(l for l in mono if osh.STEM_OF[l] == s)
        if not labs:
            continue
        cs, onset, init = stem_hits(cands, lref, labs)
        y = audio.source("resid", s)[:, :n].mean(0)
        dmax = np.full(len(cs), HIT_DMAX)
        is_test = torch.tensor([any(a <= c.t * SR < b for a, b in test) for c in cs])
        row = {"n_hits": len(cs), "n_test_hits": int(is_test.sum()),
               "no_sample": sum(len(v) for l, v in cands.items() if osh.STEM_OF[l] == s and l not in mono)}

        def model(learn_mask=True):
            return StemModel(y, {l: mono[l] for l in labs}, onset, init, dmax, "hits", learn_mask)

        def test_fit(m, name):
            """Freeze the samples and every training hit; fit the per-hit params of held-out hits on the held-out blocks."""
            for b in m.B:
                b.requires_grad_(False)
            with torch.no_grad():
                m.u[is_test] = 0
                m.s[is_test] = 0
            row[name] = eval_obj(m, test, is_test)
            hist = fit_full(m, test, TEST_STEPS, [{"params": [m.u, m.s], "lr": HIT_LR}], gain_prior_on(is_test), seed=1,
                            tile=BLOCK, phase=False, sub=1, frozen=[(m.u, ~is_test), (m.s, ~is_test)])
            row[name + "+hit@test"] = eval_obj(m, test, is_test)
            row[name + "+hit@test"]["hist"] = [round(hist[0], 4), round(min(hist), 4), round(hist[-1], 4)]

        tt = time.time()
        test_fit(model(False), "picked")
        m = model()
        m.u.requires_grad_(False)
        m.s.requires_grad_(False)
        fit_full(m, train, HIT_STEPS, [{"params": list(m.B), "lr": MASK_LR}])
        m.u.requires_grad_(True)
        m.s.requires_grad_(True)
        test_fit(m, "mask")
        m = model()
        fit_full(m, train, HIT_STEPS, [{"params": list(m.B), "lr": MASK_LR}, {"params": [m.u, m.s], "lr": HIT_LR}],
                 gain_prior_on(~is_test), frozen=[(m.u, is_test), (m.s, is_test)])
        with torch.no_grad():
            d_ms = (m.delta().numpy() * 1000 / SR)[~is_test.numpy()]
            g_db = (m.s.numpy() * 8.686)[~is_test.numpy()]
            assert float(m.u[is_test].abs().max()) == 0 and float(m.s[is_test].abs().max()) == 0
        test_fit(m, "joint")
        for k, v in row.items():
            if isinstance(v, dict):
                row[k] = {a: (round(b, 4) if isinstance(b, float) else b) for a, b in v.items()}
        row["train_offset_ms"] = [round(float(np.percentile(d_ms, q)), 1) for q in (10, 50, 90)]
        row["train_gain_db"] = [round(float(np.percentile(g_db, q)), 1) for q in (10, 50, 90)]
        row["seconds"] = round(time.time() - tt, 1)
        res["per_stem"][s] = row
        print(song, s, json.dumps(row, ensure_ascii=False), flush=True)
    res["seconds"] = round(time.time() - t0, 1)
    (OUT / song).mkdir(parents=True, exist_ok=True)
    (OUT / song / f"joint_hits{tag}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    return res


# ------------------------------------------------------------------ steps 2-3: the score as a soft variable

SCORE_DMAX_HIT = 0.010
SCORE_DMAX_SLOT = 0.010
L1 = 0.02  # x sum of all activations / song seconds
MASK_STEPS_S = 40  # full-coverage steps
ACT_STEPS = 80
ACT_LR = 0.02
ROUNDS = 2
_SECS = {}


def l1_penalty(m):
    return L1 * m.a.sum() / _SECS[id(m)]


def slots(pay, audio, stem: str, cs) -> np.ndarray:
    """Empty grid slots on this sub-stem, snapped to its onsets."""
    have = np.array(sorted(c.t for c in cs))
    env = audio.env[stem]
    out = []
    for t, _ in grid_positions(pay["bars"]):
        if t < 0.05 or t > len(env) / 1000 - 3 or not in_clip(t):
            continue
        rt = osh.refine_onset(env, t, SNAP, SNAP)
        if len(have) and np.min(np.abs(have - rt)) < SLOT_NEAR:
            continue
        if out and abs(out[-1] - rt) < SLOT_NEAR:
            continue
        out.append(rt)
    return np.array(out)


def stem_floor(y: np.ndarray) -> float:
    """logmel_items floor for a sub-stem: EXCESS_RANGE under its loud frames (as run_loo)."""
    return float(np.percentile(osh.logmel(y).max(0), 99.5)) - EXCESS_RANGE - 10 * np.log10(4)


def run_score(song: str, variants=("act", "joint"), stems=None, tag: str = "") -> dict:
    t0 = time.time()
    audio, pay, cands, mono, lref, n, _ = song_setup(song)
    allreg = regions_of(n, "all")
    rows = []  # one per candidate
    for s in stems or osh.STEMS:
        labs = sorted(l for l in cands if osh.STEM_OF[l] == s)
        if not labs:
            continue
        cs, onset_h, init_h = stem_hits(cands, lref, labs)
        sl = slots(pay, audio, s, cs)
        onset = np.concatenate([onset_h, sl])
        init = np.concatenate([init_h, np.zeros((len(sl), len(labs)), np.float32)])
        dmax = np.concatenate([np.full(len(cs), SCORE_DMAX_HIT), np.full(len(sl), SCORE_DMAX_SLOT)])
        y = audio.source("resid", s)[:, :n].mean(0)
        out = {}
        for v in variants:
            tt = time.time()
            m = StemModel(y, {l: mono[l] for l in labs}, onset, init, dmax, "score", learn_mask=(v == "joint"))
            m.floor = stem_floor(y)
            _SECS[id(m)] = n / SR
            for r in range(ROUNDS if v == "joint" else 1):
                if v == "joint":
                    m.a.requires_grad_(False)
                    m.u.requires_grad_(False)
                    fit_full(m, allreg, MASK_STEPS_S, [{"params": list(m.B), "lr": MASK_LR}], seed=10 + r)
                    m.a.requires_grad_(True)
                    m.u.requires_grad_(True)
                    for b in m.B:
                        b.requires_grad_(False)
                fit_full(m, allreg, ACT_STEPS, [{"params": [m.a], "lr": ACT_LR}, {"params": [m.u], "lr": HIT_LR}], l1_penalty,
                         seed=20 + r)
                for b in m.B:
                    b.requires_grad_(v == "joint")
            out[v] = m.a.detach().numpy().copy()
            print(song, s, v, f"{time.time() - tt:.0f}s", flush=True)
        # baseline: sub-stem excess over the picked render of the existing hits, at every candidate
        base = StemModel(y, {l: mono[l] for l in labs}, onset, init, dmax, "score", learn_mask=False)
        with torch.no_grad():
            ren = np.concatenate([base.render([a], min(b, n) - a).numpy()[0] for a, b in
                                  [(k, k + int(30 * SR)) for k in range(0, n, int(30 * SR))]])[:n]
        R, X = osh.logmel(y), osh.logmel(ren.astype(np.float32))
        ex = np.array([excess_abs(R, X, t, float(np.percentile(R.max(0), 99.5)) - EXCESS_RANGE) for t in onset])
        D = osh.compare(R, X, list(onset))
        for j in range(len(onset)):
            r = {"stem": s, "t": float(onset[j]), "existing": j < len(cs), "a0": init[j].tolist(),
                 "excess": float(ex[j]), "dist": float(D[j, 0]), "bias": float(D[j, 1])}
            if j < len(cs):
                r.update({"i": cs[j].i, "label": cs[j].label})
            for v in variants:
                r[v] = out[v][j].tolist()
            r["labels"] = labs
            rows.append(r)
    res = {"song": song, "rows": rows, "seconds": round(time.time() - t0, 1)}
    (OUT / song).mkdir(parents=True, exist_ok=True)
    (OUT / song / f"joint_score{tag}.json").write_text(json.dumps(res, ensure_ascii=False))
    return res


EXCESS_RANGE = 50  # dB under the sub-stem's loud frames: the floor of the excess baseline


def excess_abs(R, X, t, floor, win=0.06):
    """errors.excess with a fixed floor for the whole sub-stem: the floor relative to the window's own loudest band
    made every slot where the render is silent score the window's dynamic range (empty sub-stems scored highest)."""
    a = int(round(t * SR / 512))
    r, x = R[:, a: a + max(1, int(win * SR / 512))], X[:, a: a + max(1, int(win * SR / 512))]
    if not r.size:
        return np.nan
    return float(np.mean(np.maximum(0, np.maximum(r, floor) - np.maximum(x, floor))))


# ------------------------------------------------------------------ evaluation of the suggestions

def evaluate(song: str, variants=("act", "joint"), top: int = 20, tag: str = "") -> dict:
    from sklearn.metrics import roc_auc_score

    res = json.loads((OUT / song / f"joint_score{tag}.json").read_text())
    pay = reference.song_payload(WORK / song)
    status = {h["i"]: h.get("status") for h in pay["hits"]}
    ref = pay["reference"] or []
    masks = pay["masks"]
    miss = [(r["t"], drum_view.COARSE[r["row"]], r["row"]) for r in ref if r["status"] == "miss"]
    rows_all = [r for r in res["rows"] if not any(a <= r["t"] < b for a, b in masks)]

    def is_miss(r):
        fam = FAMILY_OF_STEM[r["stem"]]
        return any(abs(t - r["t"]) < reference.MATCH and f in fam for t, f, _ in miss)

    def auc(y, s):
        y, s = np.asarray(y, bool), np.asarray(s, float)
        return round(float(roc_auc_score(y, s)), 3) if 0 < y.sum() < len(y) else None

    def prec(y, s, k=top):
        o = np.argsort(-np.asarray(s, float), kind="stable")[:k]
        return int(np.asarray(y)[o].sum())

    out = {"song": song}
    # add: empty slots
    sl = [r for r in rows_all if not r["existing"]]
    y = [is_miss(r) for r in sl]
    out["add"] = {"n": len(sl), "true": int(sum(y)), "base": round(float(np.mean(y)), 3),
                  "excess": {"auc": auc(y, [r["excess"] for r in sl]), "top": prec(y, [r["excess"] for r in sl])}}
    for v in variants:
        sc = [sum(r[v]) for r in sl]
        out["add"][v] = {"auc": auc(y, sc), "top": prec(y, sc), "n_active": int(sum(x > 0.05 for x in sc))}
    out["add_per_stem"] = {}
    for st in dict.fromkeys(r["stem"] for r in sl):
        k = [i for i, r in enumerate(sl) if r["stem"] == st]
        yk = [y[i] for i in k]
        out["add_per_stem"][st] = {"n": len(k), "true": int(sum(yk)), "top10_excess": prec(yk, [sl[i]["excess"] for i in k], 10),
                                   **{f"top10_{v}": prec(yk, [sum(sl[i][v]) for i in k], 10) for v in variants}}
    # delete / relabel: existing hits
    ex = [r for r in rows_all if r["existing"] and status.get(r["i"]) in ("ok", "fp", "wrong")]
    yfp = [status[r["i"]] == "fp" for r in ex]
    ywr = [status[r["i"]] == "wrong" for r in ex]
    out["delete"] = {"n": len(ex), "true": int(sum(yfp)), "base": round(float(np.mean(yfp)), 3),
                     "dist": {"auc": auc(yfp, [r["dist"] for r in ex]), "top": prec(yfp, [r["dist"] for r in ex])},
                     "bias": {"auc": auc(yfp, [r["bias"] for r in ex]), "top": prec(yfp, [r["bias"] for r in ex])}}
    multi = [k for k, r in enumerate(ex) if len(r["labels"]) > 1]
    out["relabel"] = {"n": len(multi), "true": int(sum(ywr[k] for k in multi)),
                      "base": round(float(np.mean([ywr[k] for k in multi])), 3) if multi else None}
    for v in variants:
        a0 = np.array([sum(r["a0"]) for r in ex])
        a1 = np.array([sum(r[v]) for r in ex])
        sc = -np.log((a1 + 1e-3) / (a0 + 1e-3))
        out["delete"][v] = {"auc": auc(yfp, sc), "top": prec(yfp, sc), "n_dropped": int(np.sum(a1 < 0.2 * a0))}
        if multi:
            rl = []
            for k in multi:
                r = ex[k]
                own = r["labels"].index(r["label"])
                act = np.array(r[v])
                rl.append(float(np.max(np.delete(act, own)) / (act.sum() + 1e-6)))
            yw = [ywr[k] for k in multi]
            out["relabel"][v] = {"auc": auc(yw, rl), "top": prec(yw, rl), "n_flipped": int(sum(x > 0.5 for x in rl))}
    print(json.dumps(out, ensure_ascii=False), flush=True)
    return out


# ------------------------------------------------------------------ local leave-one-out: does a change explain the stem better?

LOO_WIN = (-0.03, 0.25)  # s around the candidate onset
LOO_FFTS = (256, 1024)


def mrstft_items(x: torch.Tensor, y: torch.Tensor) -> torch.Tensor:
    """Per-item MR-STFT (B,) for short windows."""
    out = 0.0
    for nfft in LOO_FFTS:
        win = torch.hann_window(nfft)
        X = torch.stft(x, nfft, nfft // 4, window=win, return_complex=True).abs()
        Y = torch.stft(y, nfft, nfft // 4, window=win, return_complex=True).abs()
        sc = torch.linalg.norm((Y - X).flatten(1), dim=1) / (torch.linalg.norm(Y.flatten(1), dim=1) + 1e-7)
        lm = torch.mean(torch.abs(torch.log(X + 1e-5) - torch.log(Y + 1e-5)).flatten(1), dim=1)
        out = out + sc + lm
    return out / len(LOO_FFTS)


_LM = None


def logmel_items(x: torch.Tensor, y: torch.Tensor, floor: float) -> torch.Tensor:
    """Per-item mean |dB| difference of 64-band log-mel (nfft 1024, hop 256), both floored at floor dB (fixed per
    sub-stem): the space of the excess baseline, but overshoot counts too."""
    global _LM
    if _LM is None:
        import librosa
        _LM = torch.tensor(librosa.filters.mel(sr=SR, n_fft=1024, n_mels=64, fmin=30, fmax=16000))
    win = torch.hann_window(1024)
    f = lambda z: torch.clamp(10 * torch.log10(_LM @ torch.stft(z, 1024, 256, window=win, return_complex=True).abs() ** 2 + 1e-10), min=floor)
    return torch.mean(torch.abs(f(x) - f(y)).flatten(1), dim=1)


SELF_DROP = 0.0  # a hit leaves the samples when deleting or relabelling it lowers the loss at all


def run_loo(song: str, samples: str = "picked", tag: str = "", loss: str = "mr") -> dict:
    """Per candidate on its sub-stem (existing hits and empty grid slots, as run_score), with every other hit fixed at
    its level gain: loss change of deleting the hit, of adding a slot (each label, level gain from the sub-stem
    envelope), of relabelling the hit (each other label). samples: picked | mask (mask fitted on the whole song)."""
    t0 = time.time()
    exclude = None
    if samples == "self":  # one alternation: drop the hits the picked-sample pass would delete or relabel
        prev = json.loads((OUT / song / f"joint_loo_picked{tag}.json").read_text())["rows"]
        exclude = {r["i"] for r in prev if r["existing"] and
                   max([r["del"]] + [r[f"to:{l}"] for l in r["labels"] if l != r["label"]]) > SELF_DROP}
        print(song, "self: excluded", len(exclude), flush=True)
    audio, pay, cands, mono, lref, n, info = song_setup(song, oracle=(samples == "oracle"), exclude=exclude)
    if samples in ("oracle", "self"):
        for l, v in sorted(info.items()):
            print(song, samples, l, {k: v.get(k) for k in ("n", "n_ok", "n_kept", "fallback", "layer", "used_status")}, flush=True)
    rows = []
    a_, b_ = int(LOO_WIN[0] * SR), int(LOO_WIN[1] * SR)
    for s in osh.STEMS:
        labs = sorted(l for l in cands if osh.STEM_OF[l] == s)
        if not labs:
            continue
        cs, onset_h, init_h = stem_hits(cands, lref, labs)
        sl = slots(pay, audio, s, cs)
        y = audio.source("resid", s)[:, :n].mean(0)
        hs = {l: mono[l] for l in labs}
        if samples == "mask":
            m = StemModel(y, hs, onset_h, init_h, np.full(len(cs), 0.0), "hits")
            m.u.requires_grad_(False)
            m.s.requires_grad_(False)
            fit_full(m, regions_of(n, "all"), HIT_STEPS, [{"params": list(m.B), "lr": MASK_LR}])
            with torch.no_grad():
                W = m.waves().numpy()
            hs = {l: W[k, : len(mono[l])] for k, l in enumerate(m.labels)}
        ren = np.zeros(n + SR * 3, np.float32)
        contrib = []
        for j, c in enumerate(cs):
            p = int(round((c.t - osh.PRE) * SR))
            h = init_h[j].max() * hs[c.label]
            ren[p: p + len(h)] += h
            contrib.append((p, h))
        ren = ren[:n]
        ypad, rpad = np.pad(y, (SR, SR)), np.pad(ren, (SR, SR))
        level = lambda t, l: 10 ** ((float(osh._db(osh._window(audio.env[s], t, t + osh.LEVEL_WIN).max())) - lref[l]) / 20)
        jobs = []  # (row index, variant name, window start, signal delta)
        cand_rows = []
        for j, c in enumerate(cs):
            if not in_clip(c.t):
                continue
            cand_rows.append({"stem": s, "t": float(c.t), "existing": True, "i": c.i, "label": c.label, "labels": labs})
            p, h = contrib[j]
            ri = len(rows) + len(cand_rows) - 1
            jobs.append((ri, "del", p, -h))
            for l in labs:
                if l != c.label:
                    p2 = p
                    h2 = level(c.t, l) * hs[l]
                    d = np.zeros(max(len(h), len(h2)), np.float32)
                    d[: len(h)] -= h
                    d[: len(h2)] += h2
                    jobs.append((ri, f"to:{l}", p, d))
        for k, t in enumerate(sl):
            cand_rows.append({"stem": s, "t": float(t), "existing": False, "labels": labs})
            p = int(round((t - osh.PRE) * SR))
            for l in labs:
                jobs.append((len(rows) + len(cand_rows) - 1, f"add:{l}", p, level(t, l) * hs[l]))
        # baselines at the same candidates: sub-stem louder than the render (excess, fixed floor) and the per-hit
        # |dB| distance render vs sub-stem (compare)
        R, X = osh.logmel(y), osh.logmel(ren)
        floor = float(np.percentile(R.max(0), 99.5)) - EXCESS_RANGE
        mel_floor = floor - 10 * np.log10(4)  # logmel_items has a 4x shorter hop / FFT: ~same floor in power per band
        D = osh.compare(R, X, [r["t"] for r in cand_rows])
        for r, d in zip(cand_rows, D):
            r["excess"] = excess_abs(R, X, r["t"], floor)
            r["dist"] = float(d[0])
        rows += cand_rows
        # evaluate: base and changed window per job
        B = 256
        for k0 in range(0, len(jobs), B):
            js = jobs[k0: k0 + B]
            X0, X1, Y = [], [], []
            for _, _, p, d in js:
                w0 = p + SR + a_
                base = rpad[w0: w0 + b_ - a_]
                ch = base.copy()
                seg = d[:b_]  # the change starts at p = window start - a_
                ch[-a_: -a_ + len(seg)] += seg
                X0.append(base)
                X1.append(ch)
                Y.append(ypad[w0: w0 + b_ - a_])
            with torch.no_grad():
                if loss == "mel":
                    l0 = logmel_items(torch.tensor(np.stack(X0)), torch.tensor(np.stack(Y)), mel_floor).numpy()
                    l1 = logmel_items(torch.tensor(np.stack(X1)), torch.tensor(np.stack(Y)), mel_floor).numpy()
                else:
                    l0 = mrstft_items(torch.tensor(np.stack(X0)), torch.tensor(np.stack(Y))).numpy()
                    l1 = mrstft_items(torch.tensor(np.stack(X1)), torch.tensor(np.stack(Y))).numpy()
            for (ri, name, _, _), x0, x1 in zip(js, l0, l1):
                rows[ri][name] = float(x0 - x1)  # > 0: the change explains the stem better
        print(song, s, samples, f"{time.time() - t0:.0f}s", flush=True)
    res = {"song": song, "rows": rows, "samples": samples, "loss": loss, "kit": info}
    (OUT / song).mkdir(parents=True, exist_ok=True)
    (OUT / song / f"joint_loo_{samples}{tag}.json").write_text(json.dumps(res, ensure_ascii=False))
    return res


def evaluate_loo(song: str, samples: str = "picked", top: int = 20, tag: str = "") -> dict:
    """Suggestion precision of the leave-one-out gains vs the baselines stored by run_score (same candidates)."""
    from sklearn.metrics import roc_auc_score

    res = json.loads((OUT / song / f"joint_loo_{samples}{tag}.json").read_text())
    pay = reference.song_payload(WORK / song)
    status = {h["i"]: h.get("status") for h in pay["hits"]}
    ref = pay["reference"] or []
    miss = [(r["t"], drum_view.COARSE[r["row"]]) for r in ref if r["status"] == "miss"]
    rows = [r for r in res["rows"] if not any(a <= r["t"] < b for a, b in pay["masks"])]

    def auc(y, s):
        y, s = np.asarray(y, bool), np.asarray(s, float)
        return round(float(roc_auc_score(y, s)), 3) if 0 < y.sum() < len(y) else None

    def prec(y, s, k=top):
        return int(np.asarray(y)[np.argsort(-np.asarray(s, float), kind="stable")[:k]].sum())

    def ranks(rs, sc):
        """Scores -> within-stem percentile (sub-stems differ in scale: bleed-heavy toms / cymbals dominate raw values)."""
        sc = np.asarray(sc, float)
        out_ = np.zeros(len(sc))
        for st in set(r["stem"] for r in rs):
            k = np.array([i for i, r in enumerate(rs) if r["stem"] == st])
            out_[k] = (np.argsort(np.argsort(sc[k])) + 1) / len(k)
        return out_

    def block(y, scores, rs):
        o = {"n": len(y), "true": int(sum(y)), "base": round(float(np.mean(y)), 3) if len(y) else None}
        for name, sc in scores.items():
            o[name] = {"auc": auc(y, sc), "top": prec(y, ranks(rs, sc) + np.asarray(sc, float) * 1e-9),
                       "top10_per_stem": {st: prec([y[i] for i, r in enumerate(rs) if r["stem"] == st],
                                                   [sc[i] for i, r in enumerate(rs) if r["stem"] == st], 10)
                                          for st in dict.fromkeys(r["stem"] for r in rs)}}
        return o

    out = {"song": song, "samples": samples}
    sl = [r for r in rows if not r["existing"]]
    y = [any(abs(t - r["t"]) < reference.MATCH and f in FAMILY_OF_STEM[r["stem"]] for t, f in miss) for r in sl]
    out["add"] = block(y, {"loo": [max(r[f"add:{l}"] for l in r["labels"]) for r in sl],
                           "excess": [np.nan_to_num(r["excess"]) for r in sl]}, sl)
    ex = [r for r in rows if r["existing"] and status.get(r["i"]) in ("ok", "fp", "wrong")]
    yfp = [status[r["i"]] == "fp" for r in ex]
    out["delete"] = block(yfp, {"loo": [r["del"] for r in ex], "dist": [np.nan_to_num(r["dist"]) for r in ex]}, ex)
    multi = [r for r in ex if len(r["labels"]) > 1]
    yw = [status[r["i"]] == "wrong" for r in multi]
    out["relabel"] = block(yw, {"loo": [max(r[f"to:{l}"] for l in r["labels"] if l != r["label"]) for r in multi]}, multi)
    truth = ref_class(pay)
    out["relabel"].update(relabel_outcome(multi, truth, status, top))
    out["relabel"]["by_stem"] = {}  # class_acc is trivial with two labels (open / closed): read it on toms
    for st in dict.fromkeys(r["stem"] for r in multi):
        rs = [r for r in multi if r["stem"] == st]
        o = relabel_outcome(rs, truth, status, top)
        out["relabel"]["by_stem"][st] = {"labels": rs[0]["labels"], "class_acc": o["class_acc"], "apply_gain>0": o["apply_gain>0"]}
    out["kit"] = {l: {k: v.get(k) for k in ("n", "n_ok", "n_kept", "fallback", "used_status")} for l, v in res.get("kit", {}).items()}
    print(json.dumps(out, ensure_ascii=False), flush=True)
    return out


def ref_class(pay) -> dict[int, str]:
    """Hit index -> its reference row within its family (the unique one within MATCH; ok hits: their own label)."""
    ref = pay["reference"] or []
    rt = np.array([r["t"] for r in ref])
    out = {}
    for h in pay["hits"]:
        if h.get("status") == "ok":
            out[h["i"]] = h["label"]
        elif h.get("status") == "wrong" and len(rt):
            k = np.flatnonzero(np.abs(rt - h["t"]) < reference.MATCH)
            labs = {ref[j]["row"] for j in k if drum_view.COARSE[ref[j]["row"]] == h["family"]}
            if len(labs) == 1:
                out[h["i"]] = labs.pop()
    return out


def relabel_outcome(multi, truth, status, top) -> dict:
    """Is the suggested class right, and what does applying the suggestions do? Suggestion = the other label with the
    largest loss gain. class_acc: suggestion == reference class, over wrong hits with a known reference class (all /
    the ones whose gain is > 0). Applying (gain > 0, or only the top-k by gain): fixed = wrong -> its reference class,
    broken = ok -> anything, still_wrong = wrong -> another wrong class; net = fixed - broken."""
    sug = []
    for r in multi:
        g = {l: r[f"to:{l}"] for l in r["labels"] if l != r["label"]}
        l = max(g, key=g.get)
        sug.append((l, g[l]))
    wr = [k for k, r in enumerate(multi) if status[r["i"]] == "wrong" and r["i"] in truth]
    pos = [k for k in wr if sug[k][1] > 0]
    out = {"class_acc": {"n": len(wr), "right": sum(sug[k][0] == truth[multi[k]["i"]] for k in wr),
                         "n_gain>0": len(pos), "right_gain>0": sum(sug[k][0] == truth[multi[k]["i"]] for k in pos)}}
    order = np.argsort([-g for _, g in sug], kind="stable")

    def apply(ks):
        o = {"n": len(ks), "fixed": 0, "broken": 0, "still_wrong": 0, "unknown": 0}
        for k in ks:
            st, i = status[multi[k]["i"]], multi[k]["i"]
            if st == "ok":
                o["broken"] += 1
            elif i not in truth:
                o["unknown"] += 1
            elif sug[k][0] == truth[i]:
                o["fixed"] += 1
            else:
                o["still_wrong"] += 1
        o["net"] = o["fixed"] - o["broken"]
        return o

    out["apply_gain>0"] = apply([k for k in order if sug[k][1] > 0])
    for kk in (top, 50):
        out[f"apply_top{kk}"] = apply([k for k in order[:kk] if sug[k][1] > 0])
    return out


# ------------------------------------------------------------------ P0 numeric diagnostics

def _rank_top(rs, y, sc, k=20) -> int:
    """top-k after within-stem percentile ranking (as evaluate_loo)."""
    sc = np.asarray(sc, float)
    rk = np.zeros(len(sc))
    for st in set(r["stem"] for r in rs):
        ii = np.array([i for i, r in enumerate(rs) if r["stem"] == st])
        rk[ii] = (np.argsort(np.argsort(sc[ii])) + 1) / len(ii)
    return int(np.asarray(y)[np.argsort(-(rk + sc * 1e-9), kind="stable")[:k]].sum())


def diag_grad(song: str, small: float = 0.05) -> dict:
    """Numeric check 1: the gradient an empty slot's activation gets at init, which is all a gradient fit has to wake
    it up. At a = 0 the slot renders nothing; where the rest of the render is silent too, the floored log-mel clamps
    (zero gradient) and |STFT| sits at 0 (torch's |z| has zero / noise gradient there). Per slot: -dL/da (max over
    labels) at a = 0 and at a = small x level gain, for both losses, split by whether the existing render is active
    (above the excess floor) in the 60 ms after the slot; read as add scores vs the explicit add search (run_loo
    picked, same slots) and the excess baseline."""
    from sklearn.metrics import roc_auc_score

    global FIT_LOSS
    audio, pay, cands, mono, lref, n, _ = song_setup(song)
    ref = pay["reference"] or []
    miss = [(r["t"], drum_view.COARSE[r["row"]]) for r in ref if r["status"] == "miss"]
    loo_p = OUT / song / "joint_loo_picked_mel.json"
    loo = {(r["stem"], round(r["t"], 4)): r for r in json.loads(loo_p.read_text())["rows"]} if loo_p.exists() else {}
    rows = []
    keep_loss = FIT_LOSS
    for s in osh.STEMS:
        labs = sorted(l for l in cands if osh.STEM_OF[l] == s)
        if not labs:
            continue
        cs, onset_h, init_h = stem_hits(cands, lref, labs)
        sl = slots(pay, audio, s, cs)
        if not len(sl):
            continue
        onset = np.concatenate([onset_h, sl])
        y = audio.source("resid", s)[:, :n].mean(0)
        dmax = np.zeros(len(onset))
        base = StemModel(y, {l: mono[l] for l in labs}, onset, np.concatenate([init_h, np.zeros((len(sl), len(labs)), np.float32)]),
                         dmax, "score", learn_mask=False)
        with torch.no_grad():
            ren = np.concatenate([base.render([a], min(a + 30 * SR, n) - a).numpy()[0] for a in range(0, n, 30 * SR)])[:n]
        R, X = osh.logmel(y), osh.logmel(ren.astype(np.float32))
        floor = float(np.percentile(R.max(0), 99.5)) - EXCESS_RANGE
        lev = np.array([[10 ** ((float(osh._db(osh._window(audio.env[s], t, t + osh.LEVEL_WIN).max())) - lref[l]) / 20)
                         for l in labs] for t in sl], np.float32)
        g = {}
        for init_name, a_sl in (("zero", np.zeros_like(lev)), ("small", small * lev)):
            for loss in ("mel", "mr"):
                FIT_LOSS = loss
                m = StemModel(y, {l: mono[l] for l in labs}, onset, np.concatenate([init_h, a_sl]), dmax, "score", learn_mask=False)
                m.floor = stem_floor(y)
                m.u.requires_grad_(False)
                for b in m.B:
                    b.requires_grad_(False)
                tl = tiles_of(regions_of(n, "all"))
                tot = sum(e - a for a, e in tl) / SR
                H = m.waves()
                by_len = {}
                for a, e in tl:
                    by_len.setdefault(e - a, []).append(a)
                for C, starts in by_len.items():
                    for k in range(0, len(starts), SUB):
                        c0s = starts[k: k + SUB]
                        lt = fit_loss(m, m.render(c0s, C, H), m.target(c0s, C)) * len(c0s) * C / SR / tot
                        if lt.requires_grad:
                            lt.backward()
                gr = m.a.grad if m.a.grad is not None else torch.zeros_like(m.a)
                g[(init_name, loss)] = -gr[len(cs):].numpy()  # > 0: adding lowers the loss
        FIT_LOSS = keep_loss
        for k, t in enumerate(sl):
            a = int(round(t * SR / 512))
            r = {"stem": s, "t": float(t), "active": bool(X[:, a: a + 5].size and X[:, a: a + 5].max() > floor),
                 "miss": any(abs(mt - t) < reference.MATCH and f in FAMILY_OF_STEM[s] for mt, f in miss),
                 "excess": float(np.nan_to_num(excess_abs(R, X, t, floor)))}
            for (i_, l_), G in g.items():
                r[f"g_{i_}_{l_}"] = float(G[k].max())
            lr = loo.get((s, round(float(t), 4)))
            r["loo"] = max(lr[f"add:{l}"] for l in labs) if lr else np.nan
            rows.append(r)
    rows = [r for r in rows if not any(a <= r["t"] < b for a, b in pay["masks"])]
    out = {"song": song, "n": len(rows), "true": int(sum(r["miss"] for r in rows))}
    for cat, sel in (("active", lambda r: r["active"]), ("silent", lambda r: not r["active"])):
        rs = [r for r in rows if sel(r)]
        out[cat] = {"n": len(rs), "true": int(sum(r["miss"] for r in rs))}
        for key in [k for k in rows[0] if k.startswith("g_")]:
            v = np.abs([r[key] for r in rs])
            out[cat][key] = {"zero_frac": round(float(np.mean(v < 1e-9)), 3) if len(v) else None,
                             "median_abs": float(f"{np.median(v):.3g}") if len(v) else None}
    y = [r["miss"] for r in rows]
    have_loo = not any(np.isnan(r["loo"]) for r in rows)
    for key in [k for k in rows[0] if k.startswith("g_")] + ["excess"] + (["loo"] if have_loo else []):
        sc = [r[key] for r in rows]
        out[f"auc_{key}"] = round(float(roc_auc_score(y, sc)), 3) if 0 < sum(y) < len(y) else None
        out[f"top20_{key}"] = _rank_top(rows, y, sc)
    print(json.dumps(out, ensure_ascii=False), flush=True)
    (OUT / song).mkdir(parents=True, exist_ok=True)
    (OUT / song / "diag_grad.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return out


def diag_pos(song: str, stem: str = "snare", span: float = 16.0) -> dict:
    """Numeric check 2: float32 fractional positions. pos0 is in whole-song samples; above 2^23 samples (190 s) float32
    spacing is 1 sample, so the round-1 render snapped every hit (and every timing offset) to whole / half samples late
    in a song. Compares the old and local-first conversions on an early and a late clip: position error, render
    difference, losses, whether a 0.3-sample offset changes the render at all, and a test-time per-hit fit."""
    global POS_LOCAL, CLIP
    audio, pay, cands, mono, lref, n, _ = song_setup(song)
    labs = sorted(l for l in mono if osh.STEM_OF[l] == stem)
    cs, onset, init = stem_hits(cands, lref, labs)
    y = audio.source("resid", stem)[:, :n].mean(0)
    p64 = (onset - osh.PRE) * SR
    err32 = np.abs(p64.astype(np.float32).astype(np.float64) - p64)
    out = {"song": song, "stem": stem, "seconds": round(n / SR, 1),
           "pos_err_samples": {"max": round(float(err32.max()), 3),
                               "late_median": round(float(np.median(err32[onset > 190])), 3) if (onset > 190).any() else None}}
    keep_clip, keep_pos = CLIP, POS_LOCAL
    for name, a in (("early", 16.0), ("late", (n / SR - span - 2) // BLOCK * BLOCK)):
        c0, C = int(a * SR), int(span * SR)
        r = {"t0": a}
        ren = {}
        for local in (False, True):
            POS_LOCAL = local
            m = StemModel(y, {l: mono[l] for l in labs}, onset, init, np.full(len(cs), HIT_DMAX), "hits", learn_mask=False)
            with torch.no_grad():
                x = m.render([c0], C)
                tgt = m.target([c0], C)
                m.u[:] = float(np.arctanh(0.3 / (HIT_DMAX * SR)))  # +0.3 sample on every hit
                x3 = m.render([c0], C)
                m.u[:] = 0
            ren[local] = x
            k = "local" if local else "round1"
            r[k] = {"mrstft": round(float(mrstft_dev(x, tgt)), 5),
                    "mel": round(float(logmel_items(x, tgt, stem_floor(y))[0]), 4),
                    "shift0.3_rel_change": float(f"{float(torch.linalg.norm(x3 - x) / torch.linalg.norm(x)):.3g}")}
            CLIP = (a, a + span)
            is_hit = torch.tensor([a <= c.t < a + span for c in cs])
            reg = [(c0, c0 + C)]
            before = eval_blocks(m, reg)
            fit_full(m, reg, TEST_STEPS, [{"params": [m.u, m.s], "lr": HIT_LR}], gain_prior_on(is_hit), seed=1,
                     tile=span, phase=False, sub=1, frozen=[(m.u, ~is_hit), (m.s, ~is_hit)])
            r[k]["hit_fit"] = [round(before, 4), round(eval_blocks(m, reg), 4)]
            CLIP = keep_clip
        r["render_rel_diff"] = float(f"{float(torch.linalg.norm(ren[True] - ren[False]) / torch.linalg.norm(ren[False])):.3g}")
        out[name] = r
    POS_LOCAL = keep_pos
    print(json.dumps(out, ensure_ascii=False), flush=True)
    (OUT / song).mkdir(parents=True, exist_ok=True)
    (OUT / song / f"diag_pos_{stem}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return out


# ------------------------------------------------------------------ tables

def summary(songs, loss: str = "mel") -> None:
    """The 2b table and the sample-contamination table (with the P0 relabel columns) from the run_loo outputs."""
    def ev(song, smp):
        p_ = OUT / song / f"joint_loo_{smp}_{loss}.json"
        return evaluate_loo_quiet(song, smp, f"_{loss}") if p_.exists() else None

    f = lambda b: f"{b['auc']}/{b['top']}" if b else "-"
    print(f"song | add excess | add loo | del dist | del loo | relabel loo  ({loss})")
    rows = {s: {smp: ev(s, smp) for smp in ("picked", "oracle", "self")} for s in songs}
    for s, r in rows.items():
        a = r["picked"]
        if a:
            print(s[:14], "|", f(a["add"]["excess"]), "|", f(a["add"]["loo"]), "|", f(a["delete"]["dist"]), "|",
                  f(a["delete"]["loo"]), "|", f(a["relabel"].get("loo")))
    print("\nrelabel: AUC/top20 | class acc (right/n wrong hits; gain>0) | apply gain>0: fixed/broken/net | top20: fixed/broken/net | non-clean classes")
    for s, r in rows.items():
        for smp, o in r.items():
            if not o:
                continue
            rl = o["relabel"]
            ca, ap, at = rl["class_acc"], rl["apply_gain>0"], rl["apply_top20"]
            fb = [l for l, v in o.get("kit", {}).items() if v.get("fallback")]
            print(f"{s[:14]:14} {smp:6} | {f(rl.get('loo'))} | {ca['right']}/{ca['n']}; {ca['right_gain>0']}/{ca['n_gain>0']}"
                  f" | {ap['fixed']}/{ap['broken']}/{ap['net']} (n {ap['n']}) | {at['fixed']}/{at['broken']}/{at['net']} | {','.join(fb) or '-'}")
            for st, v in rl["by_stem"].items():
                c, g = v["class_acc"], v["apply_gain>0"]
                print(f"{'':21}  {st:5} {len(v['labels'])} labels | class acc {c['right']}/{c['n']}; {c['right_gain>0']}/{c['n_gain>0']}"
                      f" | apply gain>0 {g['fixed']}/{g['broken']}/{g['net']} (n {g['n']})")


def evaluate_loo_quiet(song, samples, tag):
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        return evaluate_loo(song, samples, tag=tag)


# ------------------------------------------------------------------ CLI

def _opt(name, default=None):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


def main() -> None:
    global OUT, CLIP, FIT_LOSS, L1, HIT_STEPS, TEST_STEPS, ACT_STEPS, MASK_STEPS_S
    valued = {"--out", "--clip", "--stems", "--variants", "--l1", "--samples", "--loss"}
    args = [a for k, a in enumerate(sys.argv[1:], 1) if not a.startswith("--") and sys.argv[k - 1] not in valued]
    OUT = Path(_opt("--out", OUT))
    if _opt("--clip"):
        CLIP = tuple(float(x) for x in _opt("--clip").split(":"))
    stems = _opt("--stems").split(",") if _opt("--stems") else None
    loss = _opt("--loss", "mel")
    if "--smoke" in sys.argv:  # every path on a 24 s clip (blocks 2-4: train, test, train), a couple of steps each
        OUT = OUT / "_smoke"
        CLIP = CLIP or (16.0, 40.0)
        HIT_STEPS = TEST_STEPS = ACT_STEPS = MASK_STEPS_S = 2
        song = args[0] if args else "future"
        t0 = time.time()
        run_hits(song, stems=["kick"])
        FIT_LOSS = "mel"
        run_score(song, variants=("act", "joint"), stems=["snare"], tag="_smoke")
        evaluate(song, variants=("act", "joint"), tag="_smoke")
        for smp in ("picked", "oracle", "self"):
            run_loo(song, smp, tag="_mel", loss="mel")
            evaluate_loo(song, smp, tag="_mel")
        print("smoke ok", round(time.time() - t0, 1), "s")
        return
    if "--hits" in sys.argv:
        for s in args or HIT_SONGS:
            run_hits(s, stems=stems, tag="_" + "_".join(stems) if stems else "")  # parallel per-stem runs: own files
    if "--mel" in sys.argv:
        FIT_LOSS = "mel"
    if _opt("--l1"):
        L1 = float(_opt("--l1"))
    if "--score" in sys.argv:
        v = tuple(_opt("--variants", "act").split(","))
        tag = f"_{FIT_LOSS}_" + "_".join(v) + ("_" + "_".join(stems) if stems else "") + (f"_{L1:g}" if _opt("--l1") else "")
        for s in args or REF_SONGS:
            run_score(s, variants=v, stems=stems, tag=tag)
            evaluate(s, variants=v, tag=tag)
    if "--loo" in sys.argv:
        for s in args or REF_SONGS:
            for smp in _opt("--samples", "picked,oracle,self").split(","):
                run_loo(s, smp, tag="_" + loss, loss=loss)
                evaluate_loo(s, smp, tag="_" + loss)
    if "--summary" in sys.argv:
        summary(args or REF_SONGS, loss)
    if "--diag" in sys.argv:
        for s in args or REF_SONGS:
            diag_grad(s)
        for s in args[:1] or ["future"]:
            for st in ("kick", "snare"):
                diag_pos(s, st)


if __name__ == "__main__":
    main()
