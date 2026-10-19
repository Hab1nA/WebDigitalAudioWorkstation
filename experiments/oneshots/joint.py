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
           read the activations as add / delete / relabel suggestions, score them against data._mark_status, against
           the base rates, and against "stem much louder than render" (excess_abs) / per-hit |dB| distance at the same
           candidates. --mel: log-mel loss.
  --loo:   no fitting: per candidate, the loss change of deleting / adding / relabelling it with everything else fixed
           (run_loo), with picked / oracle (from reference-correct hits only) / self-cleaned samples.

    .venv/bin/python experiments/oneshots/joint.py --hits [song ...]
    .venv/bin/python experiments/oneshots/joint.py --score [--mel] [song ...]
    .venv/bin/python experiments/oneshots/joint.py --loo [song ...]
"""

import json
import sys
import time
from pathlib import Path

import numpy as np
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from drumscribe import oneshots as osh  # noqa: E402
from drumscribe.gaps import grid_positions  # noqa: E402
from drumscribe.ui import data  # noqa: E402
from optimize import (BLOCK, HOLDOUT, MASK_BANDS, MASK_HOP, MASK_LR, MASK_NFFT, MASK_SMOOTH,  # noqa: E402
                      _band_matrix, mrstft_dev)

SR = osh.SR
WORK = Path("work")
OUT = WORK / "_oneshots"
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


def regions_of(n: int, which: str) -> list[tuple[int, int]]:
    """Sample intervals of the training (which=train) / held-out (test) blocks, or the whole song (all)."""
    if which == "all":
        return [(0, n)]
    nb = int(n / SR // BLOCK)
    keep = [b for b in range(nb) if (b % HOLDOUT == HOLDOUT - 1) == (which == "test")]
    return [(int(b * BLOCK * SR), int((b + 1) * BLOCK * SR)) for b in keep]


TILE = 4.0  # s
SUB = 12  # tiles per forward/backward (gradients accumulated over the whole pass)


def tiles_of(regions, rng=None) -> list[tuple[int, int]]:
    """Contiguous tiles over the regions, with a random phase (tile borders move between passes)."""
    nT = int(TILE * SR)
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


def fit_full(model: StemModel, regions, steps: int, groups: list[dict], penalty=None, seed: int = 0, log=None):
    """Full-coverage steps: every step renders every tile of the regions (gradients accumulated), so every per-hit
    parameter gets its gradient each step. penalty(model) is added once per step (not per tile)."""
    rng = np.random.default_rng(seed)
    opt = torch.optim.Adam(groups)
    hist = []
    for step in range(steps):
        tl = tiles_of(regions, rng)
        tot_secs = sum(e - a for a, e in tl) / SR
        opt.zero_grad()
        H = model.waves()
        Hd = H.detach().requires_grad_(H.requires_grad)
        lsum = 0.0
        by_len = {}
        for a, e in tl:
            by_len.setdefault(e - a, []).append(a)
        for C, starts in by_len.items():
            for k in range(0, len(starts), SUB):
                c0s = starts[k: k + SUB]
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

def song_setup(song: str, oracle: bool = False, exclude: set | None = None):
    """oracle: samples (and reference levels) only from hits the reference score marks ok - the best case of
    cleaning the score before / while building the samples. exclude: hit indices left out of the samples (the
    model's own delete / relabel suggestions: one round of alternating samples and score)."""
    d = WORK / song
    audio = osh.Audio.load(d)
    pay = data.song_payload(d)
    hits = [(h["t"], h["label"]) for h in pay["hits"]]
    cands = osh.candidates(audio, hits)
    src = cands
    if oracle or exclude:
        ok = ({h["i"] for h in pay["hits"] if h.get("status") == "ok"} if oracle
              else {h["i"] for h in pay["hits"]} - exclude)
        src = {l: ([c for c in cs if c.i in ok] if sum(c.i in ok for c in cs) >= 4 else cs) for l, cs in cands.items()}
        for cs in src.values():
            osh._score(cs)
    picked = osh.build_kit(audio, src, *osh.KIT_METHOD)
    lref = {l: float(np.median([c.level for c in cs])) for l, cs in src.items()}
    mono = {}
    for l, ls in picked.items():
        L = ls[len(ls) // 2]
        mono[l] = (L.audio.mean(0) * 10 ** ((lref[l] - L.level) / 20)).astype(np.float32)
    n = min(audio.drums.shape[1], *(y.shape[1] for y in audio.stems.values()))
    return audio, pay, cands, mono, lref, n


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
GAIN_PRIOR = 0.02  # x mean s^2


def gain_prior(m):
    return GAIN_PRIOR * torch.mean(m.s ** 2)


def run_hits(song: str) -> dict:
    """Held-out check of per-hit timing / gain (see module doc). Variants per sub-stem:
      picked / picked+hit@test   the picked kit; + per-hit params fitted on the held-out blocks
      mask / mask+hit@test       learned mask (per-hit fixed during training)
      joint / joint+hit@test     mask and per-hit params fitted together on training blocks"""
    t0 = time.time()
    audio, pay, cands, mono, lref, n = song_setup(song)
    train, test = regions_of(n, "train"), regions_of(n, "test")
    res = {"song": song, "per_stem": {}}
    for s in osh.STEMS:
        labs = sorted(l for l in cands if osh.STEM_OF[l] == s)
        if not labs:
            continue
        cs, onset, init = stem_hits(cands, lref, labs)
        y = audio.source("resid", s)[:, :n].mean(0)
        dmax = np.full(len(cs), HIT_DMAX)
        is_test = torch.tensor([any(a <= c.t * SR < b for a, b in test) for c in cs])
        row = {}

        def model(learn_mask=True):
            return StemModel(y, {l: mono[l] for l in labs}, onset, init, dmax, "hits", learn_mask)

        def test_fit(m):
            """Freeze the samples, fit the per-hit params of held-out hits on the held-out blocks."""
            for b in m.B:
                b.requires_grad_(False)
            with torch.no_grad():
                m.u[is_test] = 0
                m.s[is_test] = 0
            keep_u, keep_s = m.u.detach().clone(), m.s.detach().clone()
            fit_full(m, test, TEST_STEPS, [{"params": [m.u, m.s], "lr": HIT_LR}], gain_prior, seed=1)
            with torch.no_grad():  # training hits keep their fitted params (only gain_prior moved them)
                m.u[~is_test] = keep_u[~is_test]
                m.s[~is_test] = keep_s[~is_test]
            return eval_blocks(m, test)

        tt = time.time()
        m = model(False)
        row["picked"] = eval_blocks(m, test)
        row["picked+hit@test"] = test_fit(m)
        m = model()
        m.u.requires_grad_(False)
        m.s.requires_grad_(False)
        fit_full(m, train, HIT_STEPS, [{"params": list(m.B), "lr": MASK_LR}])
        m.u.requires_grad_(True)
        m.s.requires_grad_(True)
        row["mask"] = eval_blocks(m, test)
        row["mask+hit@test"] = test_fit(m)
        m = model()
        fit_full(m, train, HIT_STEPS, [{"params": list(m.B), "lr": MASK_LR}, {"params": [m.u, m.s], "lr": HIT_LR}], gain_prior)
        with torch.no_grad():
            d_ms = (m.delta().numpy() * 1000 / SR)[~is_test.numpy()]
            g_db = (m.s.numpy() * 8.686)[~is_test.numpy()]
        row["joint"] = eval_blocks(m, test)  # held-out hits at their initial params
        row["joint+hit@test"] = test_fit(m)
        row = {k: round(v, 4) for k, v in row.items()}
        row["train_offset_ms"] = [round(float(np.percentile(d_ms, q)), 1) for q in (10, 50, 90)]
        row["train_gain_db"] = [round(float(np.percentile(g_db, q)), 1) for q in (10, 50, 90)]
        row["seconds"] = round(time.time() - tt, 1)
        res["per_stem"][s] = row
        print(song, s, row, flush=True)
    res["seconds"] = round(time.time() - t0, 1)
    (OUT / song).mkdir(parents=True, exist_ok=True)
    (OUT / song / "joint_hits.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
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
        if t < 0.05 or t > len(env) / 1000 - 3:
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
    audio, pay, cands, mono, lref, n = song_setup(song)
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
    pay = data.song_payload(WORK / song)
    status = {h["i"]: h.get("status") for h in pay["hits"]}
    ref = pay["reference"] or []
    masks = pay["masks"]
    miss = [(r["t"], data.COARSE[r["row"]], r["row"]) for r in ref if r["status"] == "miss"]
    rows_all = [r for r in res["rows"] if not any(a <= r["t"] < b for a, b in masks)]

    def is_miss(r):
        fam = FAMILY_OF_STEM[r["stem"]]
        return any(abs(t - r["t"]) < data.MATCH and f in fam for t, f, _ in miss)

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


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if "--hits" in sys.argv:
        for s in args or HIT_SONGS:
            run_hits(s)
    if "--mel" in sys.argv:
        FIT_LOSS = "mel"
    if "--score" in sys.argv:
        for s in args or REF_SONGS:
            run_score(s, variants=("act",))
            evaluate(s, variants=("act",))
    if "--loo" in sys.argv:
        for s in args or REF_SONGS:
            for v in ("picked", "oracle", "self"):
                run_loo(s, v, tag="_mel", loss="mel")
                evaluate_loo(s, v, tag="_mel")
    if "--eval" in sys.argv:
        rows = [evaluate(s) for s in args or REF_SONGS]
        (OUT / "joint_eval.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))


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
    audio, pay, cands, mono, lref, n = song_setup(song, oracle=(samples == "oracle"), exclude=exclude)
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
            cand_rows.append({"stem": s, "t": float(c.t), "existing": True, "i": c.i, "label": c.label, "labels": labs})
            p, h = contrib[j]
            jobs.append((len(rows) + j, "del", p, -h))
            for l in labs:
                if l != c.label:
                    p2 = p
                    h2 = level(c.t, l) * hs[l]
                    d = np.zeros(max(len(h), len(h2)), np.float32)
                    d[: len(h)] -= h
                    d[: len(h2)] += h2
                    jobs.append((len(rows) + j, f"to:{l}", p, d))
        for k, t in enumerate(sl):
            cand_rows.append({"stem": s, "t": float(t), "existing": False, "labels": labs})
            p = int(round((t - osh.PRE) * SR))
            for l in labs:
                jobs.append((len(rows) + len(cs) + k, f"add:{l}", p, level(t, l) * hs[l]))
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
    res = {"song": song, "rows": rows, "samples": samples, "loss": loss}
    (OUT / song).mkdir(parents=True, exist_ok=True)
    (OUT / song / f"joint_loo_{samples}{tag}.json").write_text(json.dumps(res, ensure_ascii=False))
    return res


def evaluate_loo(song: str, samples: str = "picked", top: int = 20, tag: str = "") -> dict:
    """Suggestion precision of the leave-one-out gains vs the baselines stored by run_score (same candidates)."""
    from sklearn.metrics import roc_auc_score

    res = json.loads((OUT / song / f"joint_loo_{samples}{tag}.json").read_text())
    pay = data.song_payload(WORK / song)
    status = {h["i"]: h.get("status") for h in pay["hits"]}
    ref = pay["reference"] or []
    miss = [(r["t"], data.COARSE[r["row"]]) for r in ref if r["status"] == "miss"]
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
    y = [any(abs(t - r["t"]) < data.MATCH and f in FAMILY_OF_STEM[r["stem"]] for t, f in miss) for r in sl]
    out["add"] = block(y, {"loo": [max(r[f"add:{l}"] for l in r["labels"]) for r in sl],
                           "excess": [np.nan_to_num(r["excess"]) for r in sl]}, sl)
    ex = [r for r in rows if r["existing"] and status.get(r["i"]) in ("ok", "fp", "wrong")]
    yfp = [status[r["i"]] == "fp" for r in ex]
    out["delete"] = block(yfp, {"loo": [r["del"] for r in ex], "dist": [np.nan_to_num(r["dist"]) for r in ex]}, ex)
    multi = [r for r in ex if len(r["labels"]) > 1]
    yw = [status[r["i"]] == "wrong" for r in multi]
    out["relabel"] = block(yw, {"loo": [max(r[f"to:{l}"] for l in r["labels"] if l != r["label"]) for r in multi]}, multi)
    print(json.dumps(out, ensure_ascii=False), flush=True)
    return out
