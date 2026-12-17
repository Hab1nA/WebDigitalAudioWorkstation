"""One-shot samples from the song itself: for every label, the hits that work best as a sample ("a kit made of
the song's own drums"), so the transcription can be played back with sounds close to the record.

Candidates are the song's revised hits. Each is scored on its own MDX23C sub-stem (onset refined there):
  - room after it: no other hit on the same sub-stem within the label's tail length
  - quiet before it
  - little bleed: low energy in the other sub-stems while it rings
  - no re-attack in its tail (a hit the transcription missed)
  - typical: its spectrum is close to the label's median
  - not clipped
Per label, up to 3 velocity layers (level terciles) each get their best-scored hit. Where no single hit is clean
(cymbals in dense songs), a "median" sample is built from the best hits instead: attack-aligned STFTs, median
magnitude per bin and frame, phase of the best hit - bleed and accompaniment that are not under every hit drop out.

Experiment: experiments/oneshots/; write-up: docs/oneshots.md.
"""

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf

from ...core import audiofile

SR = 44100
STEMS = ["kick", "snare", "toms", "hh", "ride", "crash"]
STEM_OF = {"kick": "kick", "snare": "snare", "snare_ghost": "snare", "cross_stick": "snare",
           "tom_high": "toms", "tom_mid": "toms", "tom_low": "toms",
           "hh_closed": "hh", "hh_open": "hh", "hh_pedal": "hh", "ride": "ride", "ride_bell": "ride",
           "crash": "crash", "crash2": "crash", "china": "crash", "splash": "crash"}
# sample length (s): how long the hit rings, and how much room after it a candidate needs
TAIL = {"kick": 0.45, "snare": 0.45, "snare_ghost": 0.25, "cross_stick": 0.25, "tom_high": 0.7, "tom_mid": 0.8,
        "tom_low": 0.9, "hh_closed": 0.2, "hh_pedal": 0.2, "hh_open": 0.7, "ride": 1.2, "ride_bell": 1.2,
        "crash": 2.0, "crash2": 2.0, "china": 1.6, "splash": 1.0}
CYMBALS = {"crash", "crash2", "china", "splash", "ride", "ride_bell", "hh_open"}
PRE = 0.003  # s kept before the refined onset
FADE = 0.03  # s fade-out at the end of a sample
LEVEL_WIN = 0.03  # s after the onset for the hit level
MAX_LAYERS = 3
LAYER_MIN = {2: 10, 3: 24}  # hits a label needs for 2 / 3 layers
MEDIAN_K = 12  # best hits averaged into a median sample


def stem_paths(song_dir: Path) -> dict[str, Path]:
    out = {}
    for s in STEMS:
        ps = [p for p in audiofile.glob(song_dir / "drumsep") if f"({s})" in p.name.lower()]
        if ps:
            out[s] = ps[0]
    return out


def drum_stem_path(song_dir: Path) -> Path:
    """The drum stem of the song's current stems (core/song.py)."""
    from ...core.song import drum_stem

    return drum_stem(song_dir)


def _load(p: Path) -> np.ndarray:
    y, sr = audiofile.read(p, dtype="float32", always_2d=True)
    if sr != SR:
        y = librosa.resample(y.T, orig_sr=sr, target_sr=SR).T
    return y.T  # (channels, n)


@dataclass
class Audio:
    drums: np.ndarray  # (2, n)
    stems: dict[str, np.ndarray]  # name -> (2, n)
    env: dict[str, np.ndarray] = field(default_factory=dict)  # name -> 1 ms RMS envelope (mono)
    mono: dict[str, np.ndarray] = field(default_factory=dict)

    @classmethod
    def load(cls, song_dir: Path) -> "Audio":
        a = cls(_load(drum_stem_path(song_dir)), {s: _load(p) for s, p in stem_paths(song_dir).items()})
        for s, y in a.stems.items():
            a.mono[s] = y.mean(0)
            a.env[s] = _envelope(a.mono[s])
        return a


    def source(self, kind: str, stem: str) -> np.ndarray:
        if kind == "drums":
            return self.drums
        if kind == "resid":
            if not hasattr(self, "_resid"):
                n = min(self.drums.shape[1], *(y.shape[1] for y in self.stems.values()))
                self._resid = self.drums[:, :n] - sum(y[:, :n] for y in self.stems.values())
            r = self._resid
            return self.stems[stem][:, : r.shape[1]] + r
        return self.stems[stem]


def _envelope(y: np.ndarray) -> np.ndarray:
    """RMS per millisecond: frame k is exactly [k, k+1) ms (44.1 samples at 44.1 kHz). A whole-sample hop (44)
    drifted 0.23 %: 0.1 s off by 0:44, which made every level / onset / score away from the start wrong."""
    n = int(len(y) * 1000 // SR)
    starts = np.round(np.arange(n) * SR / 1000).astype(int)
    sq = np.add.reduceat(y.astype(np.float64) ** 2, starts)
    cnt = np.diff(np.append(starts, len(y)))
    return np.sqrt(sq / cnt + 1e-12).astype(np.float32)


def _db(x):
    return 20 * np.log10(np.maximum(x, 1e-9))


def refine_onset(env: np.ndarray, t: float, back: float = 0.02, fwd: float = 0.04) -> float:
    """Attack time near t on a 1 ms envelope: the start of the rise to the local peak."""
    a, b = max(0, int((t - back) * 1000)), min(len(env), int((t + fwd) * 1000))
    if b - a < 3:
        return t
    seg = env[a:b]
    pk = int(np.argmax(seg))
    thr = seg[pk] * 0.15
    i = pk
    while i > 0 and seg[i - 1] > thr and pk - i < 20:
        i -= 1
    return (a + i) / 1000


def _window(env: np.ndarray, t0: float, t1: float) -> np.ndarray:
    a, b = max(0, int(t0 * 1000)), max(0, min(len(env), int(t1 * 1000)))
    return env[a:b] if b > a else np.full(1, 1e-6)


def _rms(seg: np.ndarray) -> float:
    return float(np.sqrt(np.mean(seg ** 2)))


@dataclass
class Cand:
    i: int  # hit index in the revised transcription
    label: str
    t: float  # refined onset
    level: float  # dB, peak 1 ms RMS in the first LEVEL_WIN on its sub-stem
    gap: float  # s to the next hit on the same sub-stem
    pre: float  # dB of the 40 ms before, relative to level
    bleed: float  # dB of the other sub-stems vs this one while it rings (first 150 ms)
    reattack: float  # dB: largest rise in the tail
    clipped: bool
    spec: np.ndarray | None = None  # log-mel shape (level removed), for typicality
    typ: float = 0.0  # distance to the label median (z)
    iso: float = 0.0  # badness from context (room, bleed, pre, re-attack, level, clipping)
    bad: float = 0.0  # combined badness, lower = better sample

    def as_dict(self) -> dict:
        return {k: (round(v, 3) if isinstance(v, float) else v) for k, v in self.__dict__.items() if k != "spec"}


_MEL = None


def _shape(y: np.ndarray) -> np.ndarray:
    """Level-free spectral shape of the first 80 ms (mean log-mel, 40 bands)."""
    global _MEL
    if _MEL is None:
        _MEL = librosa.filters.mel(sr=SR, n_fft=2048, n_mels=40, fmin=30, fmax=16000)
    S = np.abs(librosa.stft(y[: int(0.08 * SR)], n_fft=2048, hop_length=512, center=False)) ** 2
    m = np.log(_MEL @ S.mean(1) + 1e-10)
    return m - m.max()


def candidates(audio: Audio, hits: list[tuple[float, str]]) -> dict[str, list[Cand]]:
    """hits: (time, label) of the revised transcription. Returns scored candidates per label."""
    stem_times: dict[str, list[float]] = {}
    refined = []
    for t, lab in hits:
        s = STEM_OF.get(lab)
        if s is None or s not in audio.env:
            refined.append(None)
            continue
        rt = refine_onset(audio.env[s], t)
        refined.append(rt)
        stem_times.setdefault(s, []).append(rt)
    for s in stem_times:
        stem_times[s] = np.sort(stem_times[s])
    out: dict[str, list[Cand]] = {}
    n_total = audio.drums.shape[1]
    for i, ((t, lab), rt) in enumerate(zip(hits, refined)):
        if rt is None:
            continue
        s = STEM_OF[lab]
        env = audio.env[s]
        tail = TAIL[lab]
        st = stem_times[s]
        later = st[st > rt + 0.015]
        gap = float(later[0] - rt) if len(later) else 99.0
        peak = float(_window(env, rt, rt + LEVEL_WIN).max())
        level = float(_db(peak))
        pre = float(_db(_rms(_window(env, rt - 0.04, rt - 0.003)))) - level
        own = _rms(_window(env, rt, rt + 0.15))
        other = np.sqrt(sum(_rms(_window(audio.env[o], rt, rt + 0.15)) ** 2 for o in audio.env if o != s))
        bleed = float(_db(other) - _db(own))
        # re-attack: 10 ms envelope in the tail (inside the room we have) rising above its running minimum
        span = _window(env, rt + 0.05, rt + min(tail, gap))
        reattack = 0.0
        if len(span) >= 20:
            e10 = _db(span[: len(span) // 10 * 10].reshape(-1, 10).mean(1))
            reattack = float(np.max(e10 - np.minimum.accumulate(e10)))
        a = int((rt - PRE) * SR)
        b = min(n_total, a + int(tail * SR))
        clipped = bool(a < 0 or np.max(np.abs(audio.drums[:, max(a, 0):b])) > 0.985)
        spec = _shape(audio.mono[s][max(a, 0): max(a, 0) + int(0.08 * SR)]) if b - a > int(0.08 * SR) else None
        out.setdefault(lab, []).append(Cand(i, lab, rt, level, gap, pre, bleed, reattack, clipped, spec))
    for lab, cs in out.items():
        _score(cs)
    return out


def _score(cs: list[Cand]) -> None:
    lab = cs[0].label
    tail = TAIL[lab]
    specs = np.array([c.spec for c in cs if c.spec is not None])
    if len(specs) >= 3:
        med = np.median(specs, 0)
        d = np.array([np.mean(np.abs(c.spec - med)) if c.spec is not None else np.inf for c in cs])
        fin = d[np.isfinite(d)]
        mu, sd = np.median(fin), max(np.std(fin), 1e-6)
        for c, x in zip(cs, d):
            c.typ = float((x - mu) / sd) if np.isfinite(x) else 5.0
    lv = np.array([c.level for c in cs])
    lmed = np.median(lv)
    for c in cs:
        room = min(1.0, c.gap / tail)
        c.iso = (4.0 * (1 - room)  # the next hit would be baked into the sample
                 + max(0.0, c.pre + 30) / 8  # something ringing before it
                 + max(0.0, c.bleed + 15) / 8  # other drums playing at the same time
                 + max(0.0, c.reattack - 4) / 4  # an unlisted hit in the tail
                 + max(0.0, lmed - c.level - 12) / 6  # much quieter than the label's hits (weak, noisy)
                 + (10.0 if c.clipped else 0.0))
        c.bad = c.iso + max(0.0, c.typ)  # + atypical sound


def layers(cs: list[Cand]) -> list[tuple[float, float]]:
    """Level ranges (dB) of the velocity layers for a label: terciles / halves / one."""
    n = len(cs)
    k = 3 if n >= LAYER_MIN[3] else 2 if n >= LAYER_MIN[2] else 1
    k = min(k, MAX_LAYERS)
    lv = np.array([c.level for c in cs])
    edges = np.quantile(lv, np.linspace(0, 1, k + 1)) if k > 1 else np.array([lv.min(), lv.max()])
    edges[0], edges[-1] = -np.inf, np.inf
    return [(float(edges[j]), float(edges[j + 1])) for j in range(k)]


def cut(y: np.ndarray, t: float, length: float) -> np.ndarray:
    a = int(round((t - PRE) * SR))
    b = a + int(length * SR)
    seg = np.zeros((y.shape[0], b - a), np.float32)
    lo, hi = max(a, 0), min(b, y.shape[1])
    if hi > lo:
        seg[:, lo - a: hi - a] = y[:, lo:hi]
    nf = int(FADE * SR)
    seg[:, -nf:] *= np.linspace(1, 0, nf, dtype=np.float32)
    return seg


def cut_clean(y: np.ndarray, c: Cand) -> np.ndarray:
    """Cut a hit, shortened (with a fade) before the next hit on its sub-stem when that comes early."""
    length = TAIL[c.label]
    seg = cut(y, c.t, length)
    room = c.gap - 0.005
    if room < length:
        n_keep = max(int(room * SR), int(0.03 * SR))
        nf = min(int(0.015 * SR), n_keep // 2)
        seg[:, n_keep - nf: n_keep] *= np.linspace(1, 0, nf, dtype=np.float32)
        seg[:, n_keep:] = 0
    return seg


def median_sample(y: np.ndarray, best: list[Cand], length: float) -> np.ndarray:
    """Attack-aligned STFT median of hits (best first; level-normalised), with the phase of the first one."""
    segs = [cut(y, c.t, length) * 10 ** (-c.level / 20) for c in best]
    out = []
    for ch in range(y.shape[0]):
        Z = [librosa.stft(s[ch], n_fft=2048, hop_length=256) for s in segs]
        mag = np.median(np.abs(np.stack(Z)), axis=0)
        ph = np.exp(1j * np.angle(Z[0]))
        out.append(librosa.istft(mag * ph, hop_length=256, length=segs[0].shape[1]))
    seg = np.stack(out).astype(np.float32) * 10 ** (best[0].level / 20)
    nf = int(FADE * SR)
    seg[:, -nf:] *= np.linspace(1, 0, nf, dtype=np.float32)
    return seg


@dataclass
class Layer:
    lo: float
    hi: float
    level: float  # level of the chosen sample (dB); a hit at level L plays it at gain 10^((L - level) / 20)
    audio: np.ndarray  # (2, n)
    src: dict  # what it was made from


TYPICAL_FRAC = 0.25  # "typical": the most typical among this best fraction by context


def ranked(cs: list[Cand], method: str) -> list[Cand]:
    """Candidates best-first. best: by combined badness; typical: the cleanest TYPICAL_FRAC (at least 5) by
    context, most typical first, then the rest."""
    if method != "typical":
        return sorted(cs, key=lambda c: c.bad)
    by_iso = sorted(cs, key=lambda c: c.iso)
    k = max(5, int(len(cs) * TYPICAL_FRAC))
    return sorted(by_iso[:k], key=lambda c: c.typ) + by_iso[k:]


def build_kit(audio: Audio, cands: dict[str, list[Cand]], method: str = "best", source: str = "stem") -> dict[str, list[Layer]]:
    """method: best (best-scored single hit per layer) | typical (see ranked) | median / median_typical (cymbals:
    median of the best hits; others: the best one) | median_all / median_all_typical (median for every label) | random (baseline: a random hit per layer). source: stem (its sub-stem) | drums (the drum stem)."""
    rng = np.random.default_rng(0)
    kit: dict[str, list[Layer]] = {}
    for lab, cs in cands.items():
        y = audio.source(source, STEM_OF[lab])
        out = []
        for lo, hi in layers(cs):
            inl = [c for c in cs if lo <= c.level < hi] or cs
            order = ranked(inl, "typical" if "typical" in method else "best")
            if method.startswith("median") and (lab in CYMBALS or method.startswith("median_all")) and len(inl) >= 4:
                best = order[:MEDIAN_K]
                seg = median_sample(y, best, TAIL[lab])  # scaled to the first hit's level
                out.append(Layer(lo, hi, best[0].level, seg, {"kind": "median", "n": len(best), "i": [c.i for c in best]}))
                continue
            c = inl[rng.integers(len(inl))] if method == "random" else order[0]
            seg = cut_clean(y, c)
            out.append(Layer(lo, hi, c.level, seg, {"kind": "hit", **c.as_dict()}))
        kit[lab] = out
    return kit


def pick_layer(layers_: list[Layer], level: float) -> Layer:
    for L in layers_:
        if L.lo <= level < L.hi:
            return L
    return layers_[-1]


def render(kit: dict[str, list[Layer]], hits: list[tuple[float, str, float]], n: int) -> np.ndarray:
    """Mix the kit at (onset, label, level dB) into a (2, n) track."""
    out = np.zeros((2, n), np.float32)
    for t, lab, lev in hits:
        if lab not in kit:
            continue
        L = pick_layer(kit[lab], lev)
        g = 10 ** ((lev - L.level) / 20)
        a = int(round((t - PRE) * SR))
        seg = L.audio
        lo, hi = max(a, 0), min(a + seg.shape[1], n)
        if hi > lo:
            out[:, lo:hi] += g * seg[:, lo - a: hi - a]
    return out


def revised_hits(song_dir: Path) -> list[tuple[float, str]]:
    from . import revision
    from .view import base_transcription

    tr, info, _ = revision.apply(song_dir, base_transcription(song_dir))
    return [(h.time, inf["label"]) for h, inf in zip(tr.hits, info)]


# ------------------------------------------------------------------ comparing a render with the drum stem

CMP_WIN = 0.1  # s after each onset
CMP_FLOOR = 60  # dB below the stem's loudest band
_CMP_MEL = None


def logmel(y: np.ndarray) -> np.ndarray:
    """(64 bands, frames) dB log-mel of a mono signal, 512-sample hop."""
    global _CMP_MEL
    if _CMP_MEL is None:
        _CMP_MEL = librosa.filters.mel(sr=SR, n_fft=2048, n_mels=64, fmin=30, fmax=16000)
    S = np.abs(librosa.stft(y, n_fft=2048, hop_length=512)) ** 2
    return 10 * np.log10(_CMP_MEL @ S + 1e-10)


def compare(R: np.ndarray, X: np.ndarray, onsets: list[float]) -> np.ndarray:
    """Per onset: (mean |dB| diff, mean signed diff render - stem, mean |diff| after removing the signed mean)
    between stem log-mel R and render log-mel X over CMP_WIN."""
    n = max(1, int(CMP_WIN * SR / 512))
    out = np.full((len(onsets), 3), np.nan)
    for k, t in enumerate(onsets):
        a = int(round(t * SR / 512))
        r, x = R[:, a: a + n], X[:, a: a + n]
        if r.shape[1] == 0:
            continue
        floor = r.max() - CMP_FLOOR
        diff = np.maximum(x, floor) - np.maximum(r, floor)
        out[k] = (np.mean(np.abs(diff)), np.mean(diff), np.mean(np.abs(diff - diff.mean())))
    return out


CAL_HOP = 1024
CAL_FRAMES = 4000  # frames (near hits) used in the fit


def melpow(y: np.ndarray, hop: int = CAL_HOP) -> np.ndarray:
    logmel(np.zeros(2048, np.float32))  # builds the filterbank
    S = np.abs(librosa.stft(y, n_fft=2048, hop_length=hop)) ** 2
    return _CMP_MEL @ S


def calibrate(kit: dict[str, list[Layer]], hits: list[tuple[float, str, float]], drums: np.ndarray, n: int) -> dict[str, float]:
    """Make-up gain (dB) per label, fitted jointly: the renders of each label alone, each scaled by its gain,
    should sum to the drum stem's mel power in the 100 ms after each hit (least squares in dB per band and frame,
    both floored CMP_FLOOR dB under the stem frame's loudest band; linear relative error instead pulled every gain
    to the -24 dB bound, as overshoot is unbounded there and undershoot is not). Fitting one label at a time does not
    work: the windows after a cross stick are dominated by the kick and hats sounding with it, so its gain ran
    away (-33 dB on GO MY WAY!!). Applied to the kit's layers in place (.level lowered by the gain)."""
    from scipy.optimize import least_squares

    labs = sorted(lab for lab in kit if any(h[1] == lab for h in hits))
    M = melpow(drums.mean(0))
    T = M.shape[1]
    near = np.zeros(T, bool)
    for t, _, _ in hits:
        a = int(t * SR / CAL_HOP)
        near[a: a + max(1, int(CMP_WIN * SR / CAL_HOP)) + 1] = True
    frames = np.flatnonzero(near[:T])
    if len(frames) > CAL_FRAMES:
        frames = np.sort(np.random.default_rng(0).choice(frames, CAL_FRAMES, replace=False))
    Mf = M[:, frames]
    floor = Mf.max(0, keepdims=True) * 10 ** (-CMP_FLOOR / 10) + 1e-12
    target = 10 * np.log10(np.maximum(Mf, floor))
    P = np.stack([melpow(render(kit, [h for h in hits if h[1] == lab], n).mean(0))[:, frames] for lab in labs])

    def resid(x):
        mix = np.tensordot(10 ** (x / 10), P, axes=1)
        return (10 * np.log10(np.maximum(mix, floor)) - target).ravel()

    g = least_squares(resid, np.zeros(len(labs)), bounds=(-24, 24), x_scale=6.0, max_nfev=60).x
    gains = {}
    for lab, x in zip(labs, g):
        db = float(x)
        gains[lab] = db
        for L in kit[lab]:
            L.level -= db
    return gains


# ------------------------------------------------------------------ hi-hats: a bank of sounds instead of one per label

HATS = ("hh_closed", "hh_open", "hh_pedal")
HAT_WINS = [(0, 20), (20, 60), (60, 150)]
HAT_PER_CLUSTER = 15  # hats per cluster: K = n // 15, 1..16 (experiments/oneshots/hihat.py: 8-16 clusters beat
HAT_MAX_K = 16  # per-label samples by 8-29 % on held-out hits, 6 songs)
HAT_MIN_CLUSTER = 8
_HAT_MEL = None


def hat_features(y: np.ndarray, t: float) -> np.ndarray:
    """Level-free log-mel shape of a hat hit (mono hh sub-stem) in 0-20 / 20-60 / 60-150 ms + the decay between them."""
    global _HAT_MEL
    if _HAT_MEL is None:
        _HAT_MEL = librosa.filters.mel(sr=SR, n_fft=1024, n_mels=32, fmin=300, fmax=18000)
    a = max(0, int(t * SR))
    seg = y[a: a + int(0.16 * SR)]
    seg = np.pad(seg, (0, int(0.16 * SR) - len(seg)))
    M = np.log(_HAT_MEL @ np.abs(librosa.stft(seg, n_fft=1024, hop_length=220, center=False)) ** 2 + 1e-10)
    parts, lev = [], []
    for w0, w1 in HAT_WINS:
        f0 = w0 * SR // 1000 // 220
        m = M[:, f0: max(f0 + 1, w1 * SR // 1000 // 220)].mean(1)
        parts.append(m)
        lev.append(np.log(np.exp(m).sum()))
    ref = parts[0].max()
    return np.concatenate([p - ref for p in parts] + [np.diff(lev) * 4])


@dataclass
class HatBank:
    mean: np.ndarray
    scale: np.ndarray
    centers: np.ndarray
    layers: list  # Layer per cluster
    sizes: list

    def assign(self, F: np.ndarray) -> np.ndarray:
        Z = (np.atleast_2d(F) - self.mean) / self.scale
        return np.argmin(((Z[:, None, :] - self.centers[None]) ** 2).sum(-1), axis=1)


def hat_bank(audio: Audio, cands: dict[str, list[Cand]], source: str = "resid") -> tuple[HatBank, list[Cand], np.ndarray] | None:
    """Cluster all hat hits (labels pooled) by their sound; per cluster the attack-aligned median of the hits nearest
    its centre. Returns (bank, hat candidates, their cluster)."""
    from sklearn.cluster import KMeans

    hats = sorted((c for l in HATS for c in cands.get(l, [])), key=lambda c: c.t)
    if len(hats) < 2 * HAT_PER_CLUSTER or "hh" not in audio.mono:
        return None
    F = np.stack([hat_features(audio.mono["hh"], c.t) for c in hats])
    mean, scale = F.mean(0), F.std(0) + 1e-6
    K = int(np.clip(len(hats) // HAT_PER_CLUSTER, 1, HAT_MAX_K))
    Z = (F - mean) / scale
    km = KMeans(K, n_init=10, random_state=0).fit(Z)
    centers, labels_ = km.cluster_centers_, km.labels_
    # outliers make tiny clusters (1-4 hits) whose sample and gain are unreliable: merge them into the nearest
    while True:
        sizes = np.bincount(labels_, minlength=len(centers))
        small = [k for k in np.argsort(sizes) if sizes[k] < HAT_MIN_CLUSTER]
        if not small or len(centers) == 1:
            break
        keep = np.array([k for k in range(len(centers)) if k != small[0]])
        centers = centers[keep]
        labels_ = np.argmin(((Z[:, None, :] - centers[None]) ** 2).sum(-1), axis=1)
        centers = np.stack([Z[labels_ == k].mean(0) for k in range(len(centers))])
    K = len(centers)
    y = audio.source(source, "hh")
    times = np.array([c.t for c in hats])
    gaps = np.append(np.diff(times), 1.0)
    layers_ = []
    for k in range(K):
        members = np.flatnonzero(labels_ == k)
        d = np.linalg.norm(Z[members] - centers[k], axis=1)
        near = [hats[i] for i in members[np.argsort(d)][:MEDIAN_K]]
        length = float(np.clip(np.median(gaps[members]), 0.15, 0.7))
        layers_.append(Layer(-np.inf, np.inf, near[0].level, median_sample(y, near, length),
                             {"kind": "hat_cluster", "n": len(members), "length": round(length, 3),
                              "labels": {l: int(sum(hats[i].label == l for i in members)) for l in HATS}}))
    bank = HatBank(mean, scale, centers, layers_, np.bincount(labels_, minlength=K).tolist())
    return bank, hats, labels_


# ------------------------------------------------------------------ the song's kit for the viewer

KIT_METHOD = ("median_all_typical", "resid")  # best of 8 variants on 6 songs (docs/oneshots.md)
KIT_VERSION = 3  # 2: 1 ms envelope without drift; 3: hat bank
# a label with no hits in the song plays another label's sample: (label, playback rate, gain dB)
FALLBACK = {"crash2": ("crash", 1.06, 0), "china": ("crash", 0.9, 0), "splash": ("crash", 1.3, -4),
            "ride_bell": ("ride", 1.0, 0), "ride": ("crash", 1.15, -6), "crash": ("crash2", 1.0, 0),
            "hh_pedal": ("hh_closed", 1.0, -6), "hh_closed": ("hh_pedal", 1.0, 0), "hh_open": ("hh_closed", 1.0, 0),
            "snare_ghost": ("snare", 1.0, -14), "cross_stick": ("snare", 1.5, -10), "snare": ("snare_ghost", 1.0, 10),
            "tom_high": ("tom_mid", 1.2, 0), "tom_mid": ("tom_high", 0.85, 0), "tom_low": ("tom_mid", 0.8, 0)}


def kit_dir(song_dir: Path) -> Path:
    return song_dir / "ui_cache" / "kit"


def build_song_kit(song_dir: Path, method: str = KIT_METHOD[0], source: str = KIT_METHOD[1], use_hat_bank: bool = True) -> dict:
    """Pick the song's one-shots, calibrate their loudness against the drum stem, and write them with
    kit.json and the sub-stem envelopes (for hit levels later) to ui_cache/kit/."""
    out = kit_dir(song_dir)
    out.mkdir(parents=True, exist_ok=True)
    audio = Audio.load(song_dir)
    hits = revised_hits(song_dir)
    cands = candidates(audio, hits)
    kit = build_kit(audio, cands, method, source)
    allc = [c for cs in cands.values() for c in cs]
    bank = hat_bank(audio, cands, source) if use_hat_bank else None
    cluster = {}
    if bank:
        for k, L in enumerate(bank[0].layers):
            kit[f"hh#{k}"] = [L]
        cluster = {c.i: int(k) for c, k in zip(bank[1], bank[2])}
    # hats play their cluster's sound (and get its calibration gain)
    ren_hits = [(c.t, f"hh#{cluster[c.i]}" if c.i in cluster else c.label, c.level) for c in allc]
    n = audio.drums.shape[1]
    gains = calibrate(kit, ren_hits, audio.drums, n)
    hat_meta = None
    if bank:
        b = bank[0]
        # one gain for all hat sounds (the median): fitted one by one, clusters that alternate trade level with
        # each other, and small ones ran to the -24 dB bound
        hg = float(np.median([gains[f"hh#{k}"] for k in range(len(b.layers))]))
        for k, L in enumerate(b.layers):
            L.level += gains[f"hh#{k}"] - hg
            gains[f"hh#{k}"] = hg
        hat_meta = {"mean": b.mean.round(5).tolist(), "scale": b.scale.round(5).tolist(), "centers": b.centers.round(5).tolist(),
                    "clusters": [{"file": f"hh_bank{k}.wav", "level": round(L.level, 2), "n": b.sizes[k],
                                  "gain": round(gains.get(f"hh#{k}", 0.0), 1), "src": L.src} for k, L in enumerate(b.layers)]}
        for k in range(len(b.layers)):
            kit.pop(f"hh#{k}")
    for old in out.glob("*.wav"):
        old.unlink()
    labels = {}
    for lab, ls in kit.items():
        layers_ = []
        for j, L in enumerate(ls):
            name = f"{lab}_{j + 1}.wav"
            sf.write(out / name, L.audio.T, SR, subtype="PCM_16")
            layers_.append({"lo": L.lo if np.isfinite(L.lo) else None, "hi": L.hi if np.isfinite(L.hi) else None,
                            "level": round(L.level, 2), "file": name, "src": _src_summary(L.src)})
        labels[lab] = {"layers": layers_, "n": len(cands[lab]), "gain": round(gains.get(lab, 0.0), 1),
                       "median_level": round(float(np.median([c.level for c in cands[lab]])), 2)}
    if hat_meta:
        for k, L in enumerate(bank[0].layers):
            sf.write(out / hat_meta["clusters"][k]["file"], L.audio.T, SR, subtype="PCM_16")
    np.savez_compressed(out / "env.npz", **{s: e.astype(np.float32) for s, e in audio.env.items()})
    meta = {"version": KIT_VERSION, "method": method, "source": source, "labels": labels, "hat_bank": hat_meta,
            "edits_mtime": _edits_mtime(song_dir), "built": time.time(), "pre": PRE}
    (out / "kit.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return meta


def _src_summary(src: dict) -> dict:
    keep = ("kind", "n", "t", "level", "gap", "bleed", "typ")
    return {k: (round(v, 3) if isinstance(v, float) else v) for k, v in src.items() if k in keep}


def _edits_mtime(song_dir: Path) -> float:
    from ...core.editlog import edits_path

    p = edits_path(song_dir)  # the active version's drum edits
    return p.stat().st_mtime if p.exists() else 0.0


def load_song_kit(song_dir: Path) -> dict | None:
    p = kit_dir(song_dir) / "kit.json"
    if not p.exists():
        return None
    meta = json.loads(p.read_text(encoding="utf-8"))
    if meta.get("version") != KIT_VERSION:
        return None
    meta["stale"] = _edits_mtime(song_dir) > meta["edits_mtime"] + 1
    return meta


_LEVELS: dict[tuple, list] = {}  # (kit, hh sub-stem, hits) -> hit_levels' answer
_LEVELS_MAX = 16


def hit_levels(song_dir: Path, hits: list[tuple[float, str]], meta: dict | None = None) -> list[tuple | None]:
    """(onset offset s, level dB, hat cluster or None) per (time, label), from the kit's stored sub-stem envelopes;
    hat hits are assigned to the kit's hat bank by their own sound on the hh sub-stem. Kept for the same kit, sub-stem
    and hits: the page asks on every song open, and reading the whole hh sub-stem again each time (an .m4a: decoded
    by ffmpeg) was most of a second on a small server."""
    def stamp(p: Path) -> tuple:
        try:
            st = p.stat()
            return (str(p), st.st_mtime_ns, st.st_size)
        except OSError:
            return (str(p),)

    hh_path = stem_paths(song_dir).get("hh")
    key = (stamp(kit_dir(song_dir) / "kit.json"), stamp(kit_dir(song_dir) / "env.npz"),
           stamp(hh_path) if hh_path else None, json.dumps((meta or {}).get("hat_bank"), sort_keys=True),
           tuple((round(t, 4), lab) for t, lab in hits))
    if key in _LEVELS:
        return _LEVELS[key]
    out = _hit_levels(song_dir, hits, meta)
    _LEVELS[key] = out
    while len(_LEVELS) > _LEVELS_MAX:
        _LEVELS.pop(next(iter(_LEVELS)))
    return out


def _hit_levels(song_dir: Path, hits: list[tuple[float, str]], meta: dict | None = None) -> list[tuple | None]:
    z = np.load(kit_dir(song_dir) / "env.npz")
    env = {s: z[s] for s in z.files}
    hb = (meta or {}).get("hat_bank")
    hh = None
    if hb and any(lab in HATS for _, lab in hits) and "hh" in stem_paths(song_dir):
        hh = _load(stem_paths(song_dir)["hh"]).mean(0)
        bank = HatBank(np.array(hb["mean"]), np.array(hb["scale"]), np.array(hb["centers"]), [], [])
    out = []
    for t, lab in hits:
        s = STEM_OF.get(lab)
        if s not in env:
            out.append(None)
            continue
        rt = refine_onset(env[s], t)
        k = int(bank.assign(hat_features(hh, rt))[0]) if hh is not None and lab in HATS else None
        out.append((rt - t, float(_db(_window(env[s], rt, rt + LEVEL_WIN).max())), k))
    return out
