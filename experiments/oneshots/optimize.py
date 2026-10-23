"""Optimise the song's one-shots against the stems instead of only picking them.

With onsets and per-hit gains fixed, the render of a sub-stem is linear in the sample waveforms:
    stem(t) ~= sum_k g_k * h_{label_k}(t - t_k)
  1. ls:   least squares for every label on that sub-stem jointly (labels sharing a sub-stem, e.g. the hats), conjugate
           gradients on the normal equations, ridge towards the picked sample + a growing penalty towards the tail end
  2. grad: Adam on a multi-resolution STFT loss (log magnitude L1 + spectral convergence) on random crops, starting
           from ls, with the same priors
Gains g_k come from each hit's level on its sub-stem (as in the viewer), relative to the label's median level.
Evaluation: every HOLDOUT-th block of BLOCK seconds is left out of fitting; losses on those blocks compare
picked (oneshots.KIT_METHOD, with its velocity layers) / picked-1 (its middle layer only) / ls / grad.
Also: per-hit residual after fitting as a transcription-error flag (songs with a reference score).

    .venv/bin/python experiments/oneshots/optimize.py [song ...]            ls + grad (free waveform)
    .venv/bin/python experiments/oneshots/optimize.py --mask [song ...]     learned time-frequency mask on the picked kit
"""

import json
import sys
import time
from pathlib import Path

import numpy as np
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from drumscribe.parts.drums import oneshots as osh# noqa: E402

WORK = Path("work")
OUT = WORK / "_oneshots"
SONGS = ["01 GO MY WAY!! ー藤田ことねCOVERー", "07. 「ねえ、言っちゃうよ。」", "04. いつだって僕らは", "Butter-Fly", "02. SUNFADED", "future"]
BLOCK = 8.0
HOLDOUT = 4  # every 4th block is held out (25 %)
CG_ITERS = 60
RIDGE = 0.02  # x sum of squared gains of the label: pull towards the picked sample
DECAY = 0.5  # x sum g^2 x (t / L)^2: pull the tail end towards zero
GRAD_STEPS = 300
CROP = 3.0
BATCH = 6
FFTS = (256, 1024, 4096)
SR = osh.SR


def blocks_mask(n: int) -> np.ndarray:
    """True on training samples."""
    idx = (np.arange(n) / SR // BLOCK).astype(int)
    return (idx % HOLDOUT) != HOLDOUT - 1


# ------------------------------------------------------------------ per sub-stem problem

class Stem:
    def __init__(self, y: np.ndarray, hits: list[tuple[int, str, float]], lengths: dict[str, int], pad: int):
        self.y = np.pad(y, ((0, 0), (pad, pad)))  # (2, n + 2 pad)
        self.pad = pad
        self.hits = [(p + pad, lab, g) for p, lab, g in hits]
        self.L = lengths
        self.labels = sorted(lengths)

    def forward(self, hs: dict[str, np.ndarray], ch: int, n: int) -> np.ndarray:
        out = np.zeros(n, np.float32)
        for p, lab, g in self.hits:
            h = hs[lab][ch] if hs[lab].ndim == 2 else hs[lab]
            out[p: p + len(h)] += g * h
        return out

    def adjoint(self, r: np.ndarray) -> dict[str, np.ndarray]:
        out = {lab: np.zeros(self.L[lab], np.float64) for lab in self.labels}
        for p, lab, g in self.hits:
            out[lab] += g * r[p: p + self.L[lab]]
        return out


def solve_ls(st: Stem, mask: np.ndarray, init: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """Per channel: min ||M (A h - y)||^2 + sum_l lam_l ||h_l - h0_l||^2 + mu_l ||w h_l||^2 by conjugate gradients."""
    n = st.y.shape[1]
    M = np.pad(mask, (st.pad, st.pad)).astype(np.float32)
    g2 = {lab: sum(g * g for _, l, g in st.hits if l == lab) for lab in st.labels}
    lam = {lab: RIDGE * g2[lab] for lab in st.labels}
    wd = {lab: DECAY * g2[lab] * (np.arange(st.L[lab]) / st.L[lab]) ** 2 for lab in st.labels}
    out = {lab: np.zeros((2, st.L[lab]), np.float32) for lab in st.labels}
    for ch in range(2):
        def op(h):
            r = st.forward({l: v.astype(np.float32) for l, v in h.items()}, 0, n) * M
            a = st.adjoint(r)
            return {l: a[l] + lam[l] * h[l] + wd[l] * h[l] for l in st.labels}

        b = st.adjoint(st.y[ch] * M)
        b = {l: b[l] + lam[l] * init[l][ch] for l in st.labels}
        x = {l: init[l][ch].astype(np.float64) for l in st.labels}
        Ax = op(x)
        r = {l: b[l] - Ax[l] for l in st.labels}
        p = {l: r[l].copy() for l in st.labels}
        rr = sum(float(r[l] @ r[l]) for l in st.labels)
        rr0 = rr
        for _ in range(CG_ITERS):
            Ap = op(p)
            alpha = rr / max(sum(float(p[l] @ Ap[l]) for l in st.labels), 1e-20)
            for l in st.labels:
                x[l] += alpha * p[l]
                r[l] -= alpha * Ap[l]
            rr_new = sum(float(r[l] @ r[l]) for l in st.labels)
            if rr_new < 1e-8 * rr0:
                break
            for l in st.labels:
                p[l] = r[l] + (rr_new / rr) * p[l]
            rr = rr_new
        for l in st.labels:
            out[l][ch] = x[l]
    for l in st.labels:
        nf = int(osh.FADE * SR)
        out[l][:, -nf:] *= np.linspace(1, 0, nf, dtype=np.float32)
    return out


# ------------------------------------------------------------------ gradient refinement

def mrstft(x: torch.Tensor, y: torch.Tensor) -> torch.Tensor:
    """x, y: (B, n). Log-magnitude L1 + spectral convergence over FFTS."""
    loss = 0.0
    for nfft in FFTS:
        win = torch.hann_window(nfft)
        X = torch.stft(x, nfft, nfft // 4, window=win, return_complex=True).abs()
        Y = torch.stft(y, nfft, nfft // 4, window=win, return_complex=True).abs()
        sc = torch.linalg.norm(Y - X) / (torch.linalg.norm(Y) + 1e-7)
        lm = torch.mean(torch.abs(torch.log(X + 1e-5) - torch.log(Y + 1e-5)))
        loss = loss + sc + lm
    return loss / len(FFTS)


def refine(st: Stem, mask: np.ndarray, init: dict[str, np.ndarray], anchor: dict[str, np.ndarray], seed: int = 0):
    rng = np.random.default_rng(seed)
    torch.manual_seed(seed)
    H = {l: torch.tensor(init[l], requires_grad=True) for l in st.labels}
    A = {l: torch.tensor(anchor[l]) for l in st.labels}
    W = {l: torch.tensor((np.arange(st.L[l]) / st.L[l]) ** 2, dtype=torch.float32) for l in st.labels}
    opt = torch.optim.Adam(H.values(), lr=3e-4)
    Y = torch.tensor(st.y)
    nC = int(CROP * SR)
    # crops fully inside training blocks
    blocks = [b for b in range(int(len(mask) / SR // BLOCK)) if b % HOLDOUT != HOLDOUT - 1]
    hp = np.array([p for p, _, _ in st.hits])
    maxL = max(st.L.values())
    scale = {l: float(np.mean(anchor[l] ** 2)) + 1e-9 for l in st.labels}
    for step in range(GRAD_STEPS):
        xs, ys = [], []
        for _ in range(BATCH):
            b = blocks[rng.integers(len(blocks))]
            c0 = st.pad + int((b * BLOCK + rng.uniform(0, BLOCK - CROP)) * SR)
            c1 = c0 + nC
            parts = []
            sel = np.flatnonzero((hp > c0 - maxL) & (hp < c1))
            ch = int(rng.integers(2))
            out = torch.zeros(nC)
            for k in sel:
                p, lab, g = st.hits[k]
                h = H[lab][ch]
                a, e = max(p, c0), min(p + st.L[lab], c1)
                if e > a:
                    out = out + torch.nn.functional.pad(g * h[a - p: e - p], (a - c0, c1 - e))
            xs.append(out)
            ys.append(Y[ch, c0:c1])
        loss = mrstft(torch.stack(xs), torch.stack(ys))
        prior = sum(torch.mean((H[l] - A[l]) ** 2) / scale[l] * RIDGE + torch.mean(W[l] * H[l] ** 2) / scale[l] * DECAY * 0.1
                    for l in st.labels)
        opt.zero_grad()
        (loss + prior).backward()
        opt.step()
    out = {}
    for l in st.labels:
        h = H[l].detach().numpy().copy()
        nf = int(osh.FADE * SR)
        h[:, -nf:] *= np.linspace(1, 0, nf, dtype=np.float32)
        out[l] = h
    return out, float(loss)


# ------------------------------------------------------------------ evaluation

def test_mrstft(render: np.ndarray, target: np.ndarray, mask: np.ndarray) -> float:
    """MR-STFT distance on held-out blocks (mean over blocks, both channels)."""
    nb = int(len(mask) / SR // BLOCK)
    xs, ys = [], []
    for b in range(nb):
        if b % HOLDOUT == HOLDOUT - 1:
            a, e = int(b * BLOCK * SR), int((b + 1) * BLOCK * SR)
            for ch in range(2):
                xs.append(render[ch, a:e])
                ys.append(target[ch, a:e])
    with torch.no_grad():
        return float(mrstft(torch.tensor(np.stack(xs)), torch.tensor(np.stack(ys))))


def as_kit(hs: dict[str, np.ndarray], lref: dict[str, float]) -> dict[str, list[osh.Layer]]:
    return {l: [osh.Layer(-np.inf, np.inf, lref[l], h.astype(np.float32), {"kind": "fit"})] for l, h in hs.items()}


def run(song: str, do_grad: bool = True) -> dict:
    t0 = time.time()
    d = WORK / song
    audio = osh.Audio.load(d)
    hits = osh.revised_hits(d)
    cands = osh.candidates(audio, hits)
    allc = sorted((c for cs in cands.values() for c in cs), key=lambda c: c.i)
    n = audio.drums.shape[1]
    mask = blocks_mask(n)
    lref = {l: float(np.median([c.level for c in cs])) for l, cs in cands.items()}
    picked = osh.build_kit(audio, cands, *osh.KIT_METHOD)
    # single-sample version of the picked kit: middle layer, rescaled to the label's median level
    picked1 = {}
    for l, ls in picked.items():
        L = ls[len(ls) // 2]
        picked1[l] = (L.audio * 10 ** ((lref[l] - L.level) / 20)).astype(np.float32)
    ren_hits = [(c.t, c.label, c.level) for c in allc]
    test_hit = np.array([not mask[min(int(c.t * SR), n - 1)] for c in allc])
    train_hits = [h for h, te in zip(ren_hits, test_hit) if not te]
    res = {"song": song, "per_stem": {}, "fit_seconds": {}}
    fits = {"picked": None, "picked1": picked1, "ls": {}, "grad": {}}
    for s in osh.STEMS:
        labs = sorted(l for l in cands if osh.STEM_OF[l] == s)
        if not labs:
            continue
        lengths = {l: picked1[l].shape[1] for l in labs}
        pad = max(lengths.values()) + SR
        sh = [(int(round((c.t - osh.PRE) * SR)), c.label, 10 ** ((c.level - lref[c.label]) / 20)) for c in allc if c.label in labs]
        target = audio.source("resid", s)
        st = Stem(target, sh, lengths, pad)
        tt = time.time()
        ls_h = solve_ls(st, mask, {l: picked1[l] for l in labs})
        fits["ls"].update(ls_h)
        res["fit_seconds"][f"{s}_ls"] = round(time.time() - tt, 1)
        if do_grad:
            tt = time.time()
            g_h, last = refine(st, mask, ls_h, {l: picked1[l] for l in labs})
            fits["grad"].update(g_h)
            res["fit_seconds"][f"{s}_grad"] = round(time.time() - tt, 1)
        # held-out MR-STFT on this sub-stem
        row = {}
        for name in ("picked", "picked1", "ls", "grad"):
            if name == "grad" and not do_grad:
                continue
            kit = {l: picked[l] for l in labs} if name == "picked" else as_kit({l: fits[name][l] for l in labs}, lref)
            ren = osh.render(kit, [(c.t, c.label, c.level) for c in allc if c.label in labs], n)
            row[name] = round(test_mrstft(ren, target[:, :n], mask), 4)
        res["per_stem"][s] = row
        print(s, row, res["fit_seconds"], flush=True)
    # whole drum stem: per-hit log-mel distance on held-out hits, calibrated on training hits only
    R = osh.logmel(audio.drums.mean(0))
    res["heldout_hit_dist"] = {}
    for name in ("picked", "picked1", "ls", "grad"):
        if name == "grad" and not do_grad:
            continue
        kit = {l: [osh.Layer(L.lo, L.hi, L.level, L.audio, L.src) for L in ls] for l, ls in picked.items()} if name == "picked" \
            else as_kit(fits[name], lref)
        osh.calibrate(kit, train_hits, audio.drums, n)
        X = osh.logmel(osh.render(kit, ren_hits, n).mean(0))
        D = osh.compare(R, X, [c.t for c in allc])
        res["heldout_hit_dist"][name] = round(float(np.nanmedian(D[test_hit, 0])), 3)
        if name == ("grad" if do_grad else "ls"):
            # per-hit residual on its own sub-stem after fitting (all hits): flag for transcription errors
            res["resid"] = residuals(audio, allc, kit, n)
    out = OUT / song
    out.mkdir(parents=True, exist_ok=True)
    for name in ("ls", "grad"):
        if fits[name]:
            kd = out / f"kit_{name}"
            kd.mkdir(exist_ok=True)
            for l, h in fits[name].items():
                peak = float(np.max(np.abs(h))) or 1.0
                import soundfile as sf
                sf.write(kd / f"{l}.wav", (h / max(peak, 1.0)).T, SR)
    res["seconds"] = round(time.time() - t0, 1)
    print(json.dumps({k: v for k, v in res.items() if k != "resid"}, ensure_ascii=False), flush=True)
    return res


def residuals(audio, allc, kit, n) -> list[dict]:
    """Per hit: log-mel |dB| difference between the render of its sub-stem and the sub-stem, 100 ms."""
    out = []
    by_stem = {}
    for c in allc:
        by_stem.setdefault(osh.STEM_OF[c.label], []).append(c)
    for s, cs in by_stem.items():
        y = audio.source("resid", s)[:, :n]
        ren = osh.render({l: kit[l] for l in kit if osh.STEM_OF[l] == s}, [(c.t, c.label, c.level) for c in cs], n)
        D = osh.compare(osh.logmel(y.mean(0)), osh.logmel(ren.mean(0)), [c.t for c in cs])
        out += [{"i": c.i, "t": round(c.t, 3), "label": c.label, "d": round(float(x[0]), 2), "bias": round(float(x[1]), 2)}
                for c, x in zip(cs, D)]
    return sorted(out, key=lambda r: r["i"])


# ------------------------------------------------------------------ variant: smooth time-frequency gain mask on the picked sample

MASK_BANDS = 24
MASK_HOP = 512
MASK_NFFT = 2048
MASK_STEPS = 300
MASK_LR = 0.02
MASK_SMOOTH = 0.01  # penalty on squared log-gain differences between neighbouring bands / frames


def _band_matrix(nb: int, nbins: int) -> torch.Tensor:
    """(nbins, nb) triangular interpolation from log-spaced band gains to STFT bins."""
    f = np.linspace(0, SR / 2, nbins)
    centers = np.geomspace(40, SR / 2, nb)
    lf, lc = np.log(np.maximum(f, 20)), np.log(centers)
    W = np.zeros((nbins, nb), np.float32)
    for j in range(nbins):
        k = np.searchsorted(lc, lf[j])
        if k == 0:
            W[j, 0] = 1
        elif k >= nb:
            W[j, -1] = 1
        else:
            a = (lf[j] - lc[k - 1]) / (lc[k] - lc[k - 1])
            W[j, k - 1], W[j, k] = 1 - a, a
    return torch.tensor(W)


def refine_mask(st: Stem, mask: np.ndarray, init: dict[str, np.ndarray], seed: int = 0, group: dict[str, str] | None = None):
    """h_k = istft(exp(B_g) interpolated to bins * STFT(init_k)); B_g (bands x frames) by Adam on the MR-STFT loss.
    group: sample key -> mask key (the velocity layers of a label share one mask)."""
    group = group or {l: l for l in st.labels}
    rng = np.random.default_rng(seed)
    torch.manual_seed(seed)
    win = torch.hann_window(MASK_NFFT)
    Z = {l: torch.stft(torch.tensor(init[l]), MASK_NFFT, MASK_HOP, window=win, return_complex=True) for l in st.labels}
    Wb = _band_matrix(MASK_BANDS, MASK_NFFT // 2 + 1)
    B = {g: torch.zeros(MASK_BANDS, max(Z[l].shape[-1] for l in st.labels if group[l] == g), requires_grad=True)
         for g in set(group.values())}
    opt = torch.optim.Adam(B.values(), lr=MASK_LR)

    def wave(l):
        G = torch.exp(Wb @ B[group[l]][:, : Z[l].shape[-1]])  # (bins, frames)
        return torch.istft(Z[l] * G, MASK_NFFT, MASK_HOP, window=win, length=st.L[l])

    Y = torch.tensor(st.y)
    nC = int(CROP * SR)
    blocks = [b for b in range(int(len(mask) / SR // BLOCK)) if b % HOLDOUT != HOLDOUT - 1]
    hp = np.array([p for p, _, _ in st.hits])
    maxL = max(st.L.values())
    for step in range(MASK_STEPS):
        H = {l: wave(l) for l in st.labels}
        xs, ys = [], []
        for _ in range(BATCH):
            b = blocks[rng.integers(len(blocks))]
            c0 = st.pad + int((b * BLOCK + rng.uniform(0, BLOCK - CROP)) * SR)
            c1 = c0 + nC
            ch = int(rng.integers(2))
            out = torch.zeros(nC)
            for k in np.flatnonzero((hp > c0 - maxL) & (hp < c1)):
                p, lab, g = st.hits[k]
                a, e = max(p, c0), min(p + st.L[lab], c1)
                if e > a:
                    out = out + torch.nn.functional.pad(g * H[lab][ch, a - p: e - p], (a - c0, c1 - e))
            xs.append(out)
            ys.append(Y[ch, c0:c1])
        loss = mrstft(torch.stack(xs), torch.stack(ys))
        smooth = sum(torch.mean(torch.diff(b, dim=0) ** 2) + torch.mean(torch.diff(b, dim=1) ** 2) for b in B.values())
        opt.zero_grad()
        (loss + MASK_SMOOTH * smooth).backward()
        opt.step()
    with torch.no_grad():
        return {l: wave(l).numpy().astype(np.float32) for l in st.labels}, {g: b.detach().numpy() for g, b in B.items()}


def fit_masked_kit(audio, cands, picked: dict, mask: np.ndarray, n: int) -> tuple[dict, dict]:
    """The picked kit with one learned time-frequency mask per label (shared by its layers), fitted per sub-stem on
    the training blocks. Returns (kit, masks)."""
    allc = [c for cs in cands.values() for c in cs]
    kit, masks = {}, {}
    for s in osh.STEMS:
        labs = sorted(l for l in cands if osh.STEM_OF[l] == s)
        if not labs:
            continue
        init, group, lengths = {}, {}, {}
        for l in labs:
            for j, L in enumerate(picked[l]):
                key = f"{l}|{j}"
                init[key], group[key], lengths[key] = L.audio, l, L.audio.shape[1]
        sh = []
        for c in allc:
            if c.label in labs:
                j = next(j for j, L in enumerate(picked[c.label]) if L is osh.pick_layer(picked[c.label], c.level))
                sh.append((int(round((c.t - osh.PRE) * SR)), f"{c.label}|{j}", 10 ** ((c.level - picked[c.label][j].level) / 20)))
        st = Stem(audio.source("resid", s), sh, lengths, max(lengths.values()) + SR)
        hs, B = refine_mask(st, mask, init, group=group)
        masks.update(B)
        for l in labs:
            kit[l] = [osh.Layer(L.lo, L.hi, L.level, hs[f"{l}|{j}"], {**L.src, "masked": True}) for j, L in enumerate(picked[l])]
    return kit, masks


def run_mask(song: str) -> dict:
    """picked (layers) vs picked + learned mask, held-out blocks."""
    t0 = time.time()
    d = WORK / song
    audio = osh.Audio.load(d)
    cands = osh.candidates(audio, osh.revised_hits(d))
    allc = sorted((c for cs in cands.values() for c in cs), key=lambda c: c.i)
    n = audio.drums.shape[1]
    mask = blocks_mask(n)
    picked = osh.build_kit(audio, cands, *osh.KIT_METHOD)
    masked, B = fit_masked_kit(audio, cands, picked, mask, n)
    res = {"song": song, "per_stem": {}}
    for s in osh.STEMS:
        labs = [l for l in cands if osh.STEM_OF[l] == s]
        if not labs:
            continue
        hits = [(c.t, c.label, c.level) for c in allc if c.label in labs]
        tgt = audio.source("resid", s)[:, :n]
        res["per_stem"][s] = {name: round(test_mrstft(osh.render({l: k[l] for l in labs}, hits, n), tgt, mask), 4)
                              for name, k in (("picked", picked), ("masked", masked))}
    ren_hits = [(c.t, c.label, c.level) for c in allc]
    test_hit = np.array([not mask[min(int(c.t * SR), n - 1)] for c in allc])
    train_hits = [h for h, te in zip(ren_hits, test_hit) if not te]
    R = osh.logmel(audio.drums.mean(0))
    res["heldout_hit_dist"] = {}
    for name, k in (("picked", picked), ("masked", masked)):
        k = {l: [osh.Layer(L.lo, L.hi, L.level, L.audio, L.src) for L in ls] for l, ls in k.items()}
        osh.calibrate(k, train_hits, audio.drums, n)
        D = osh.compare(R, osh.logmel(osh.render(k, ren_hits, n).mean(0)), [c.t for c in allc])
        res["heldout_hit_dist"][name] = round(float(np.nanmedian(D[test_hit, 0])), 3)
    out = OUT / song / "kit_masked"
    out.mkdir(parents=True, exist_ok=True)
    import soundfile as sf
    for l, ls in masked.items():
        for j, L in enumerate(ls):
            sf.write(out / f"{l}_{j + 1}.wav", np.clip(L.audio, -1, 1).T, SR)
    res["mask_db_range"] = {g: [round(float(b.min() * 8.686), 1), round(float(b.max() * 8.686), 1)] for g, b in B.items()}
    res["seconds"] = round(time.time() - t0, 1)
    print(json.dumps(res, ensure_ascii=False), flush=True)
    (OUT / song / "optimize_mask.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    return res



# ------------------------------------------------------------------ vectorised mask fit (FFT convolution, CPU or MPS)

def device_default() -> torch.device:
    return torch.device("mps") if torch.backends.mps.is_available() else torch.device("cpu")


def refine_mask_fast(st: Stem, mask: np.ndarray, init: dict[str, np.ndarray], seed: int = 0,
                     group: dict[str, str] | None = None, device: torch.device | None = None):
    """Same model and loss as refine_mask, but each crop is rendered as impulse trains (one per sample key, the hit
    gains at the hit positions) FFT-convolved with the samples: a whole batch is a few tensor ops instead of one
    small add per hit, so it can run on the GPU."""
    dev = device or device_default()
    group = group or {l: l for l in st.labels}
    keys = st.labels
    rng = np.random.default_rng(seed)
    torch.manual_seed(seed)
    win = torch.hann_window(MASK_NFFT, device=dev)
    Z = {k: torch.stft(torch.tensor(init[k], device=dev), MASK_NFFT, MASK_HOP, window=win, return_complex=True) for k in keys}
    Wb = _band_matrix(MASK_BANDS, MASK_NFFT // 2 + 1).to(dev)
    B = {g: torch.zeros(MASK_BANDS, max(Z[k].shape[-1] for k in keys if group[k] == g), device=dev, requires_grad=True)
         for g in set(group.values())}
    opt = torch.optim.Adam(B.values(), lr=MASK_LR)
    maxL = max(st.L.values())

    def waves():
        out = []
        for k in keys:
            G = torch.exp(Wb @ B[group[k]][:, : Z[k].shape[-1]])
            h = torch.istft(Z[k] * G, MASK_NFFT, MASK_HOP, window=win, length=st.L[k])
            out.append(torch.nn.functional.pad(h, (0, maxL - st.L[k])))
        return torch.stack(out)  # (K, 2, maxL)

    nC = int(CROP * SR)
    nExt = nC + maxL
    nfft = 1 << int(np.ceil(np.log2(nExt + maxL)))
    blocks = [b for b in range(int(len(mask) / SR // BLOCK)) if b % HOLDOUT != HOLDOUT - 1]
    kidx = {k: i for i, k in enumerate(keys)}
    hp = np.array([p for p, _, _ in st.hits])
    hk = np.array([kidx[k] for _, k, _ in st.hits])
    hg = np.array([g for _, _, g in st.hits], np.float32)
    Y = torch.tensor(st.y, device=dev)
    for step in range(MASK_STEPS):
        trains = np.zeros((BATCH, len(keys), nExt), np.float32)
        chs = rng.integers(2, size=BATCH)
        ys = []
        for b_ in range(BATCH):
            blk = blocks[rng.integers(len(blocks))]
            c0 = st.pad + int((blk * BLOCK + rng.uniform(0, BLOCK - CROP)) * SR)
            sel = np.flatnonzero((hp >= c0 - maxL) & (hp < c0 + nC))
            np.add.at(trains[b_], (hk[sel], hp[sel] - (c0 - maxL)), hg[sel])
            ys.append(Y[chs[b_], c0: c0 + nC])
        H = waves()[:, torch.tensor(chs, device=dev)].transpose(0, 1)  # (B, K, maxL)
        T = torch.tensor(trains, device=dev)
        out = torch.fft.irfft((torch.fft.rfft(T, n=nfft) * torch.fft.rfft(H, n=nfft)).sum(1), n=nfft)[:, maxL: maxL + nC]
        loss = mrstft_dev(out, torch.stack(ys))
        smooth = sum(torch.mean(torch.diff(b, dim=0) ** 2) + torch.mean(torch.diff(b, dim=1) ** 2) for b in B.values())
        opt.zero_grad()
        (loss + MASK_SMOOTH * smooth).backward()
        opt.step()
    with torch.no_grad():
        W = waves().cpu().numpy()
    return {k: W[i, :, : st.L[k]].astype(np.float32) for i, k in enumerate(keys)}, {g: b.detach().cpu().numpy() for g, b in B.items()}


def mrstft_dev(x: torch.Tensor, y: torch.Tensor) -> torch.Tensor:
    loss = 0.0
    for nfft in FFTS:
        win = torch.hann_window(nfft, device=x.device)
        X = torch.stft(x, nfft, nfft // 4, window=win, return_complex=True).abs()
        Y = torch.stft(y, nfft, nfft // 4, window=win, return_complex=True).abs()
        sc = torch.linalg.norm(Y - X) / (torch.linalg.norm(Y) + 1e-7)
        lm = torch.mean(torch.abs(torch.log(X + 1e-5) - torch.log(Y + 1e-5)))
        loss = loss + sc + lm
    return loss / len(FFTS)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if "--mask" in sys.argv:
        for s in args or SONGS:
            run_mask(s)
        sys.exit()
    rows = [run(s, "--no-grad" not in sys.argv) for s in (args or SONGS)]
    for r in rows:
        (OUT / r["song"] / "optimize.json").write_text(json.dumps(r, ensure_ascii=False, indent=1))
