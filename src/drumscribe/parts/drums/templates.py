"""Per-song timbre templates from exemplars, and NMF deconvolution of the drum stem with them.

State (editable, e.g. from the viewer) lives in work/<song>/templates.json:

    {"templates": [{"name": "kick", "coarse": "kick", "exemplars": [{"t": 12.3, "source": "auto"},
                                                                    {"t0": 40.0, "t1": 44.0, "source": "user"}]}, ...]}

An exemplar is a single onset ({"t"}) or a time range that contains only that sound ({"t0", "t1"}; every
onset found inside is used). Each template is the median of its exemplars' spectrogram patches.
`compute()` decomposes the drum stem into template activations (+ a few free components that soak up
everything else), picks hits from each activation, writes a separated wav per component, and compares the
template hits with the ADTOF transcription.
"""

import hashlib
import json
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf

from .events import INSTRUMENTS, Transcription

SR, HOP, NFFT, NMELS = 22050, 256, 2048, 128
FPS = SR / HOP
T = 16  # template length in frames (~186 ms)
N_FREE = 4
ITERS = 40
ISO_BEFORE, ISO_AFTER = 0.06, 0.18
AUTO_PER_CLASS = 12
PEAK_THR = 0.15
# Calibrated on the 3 benchmark songs: "doubt" flags were real false positives 73-94% of the time,
# "missed" flags real misses ~80%. A snare~tom "ambiguous" flag was tried and dropped (it fired on real snares).
DOUBT_SUPPORT = 0.05  # ADTOF hit where its template is (almost) silent
MISSED_STRENGTH = 0.5  # template hit with no ADTOF hit
CHECK_CLASSES = ("kick", "snare")
VERSION = 2  # bump when compute() output changes, to invalidate caches  # where template hits are trusted as a second opinion


# ------------------------------------------------------------------ state


def state_path(song_dir: Path) -> Path:
    return song_dir / "templates.json"


def auto_exemplars(tr: Transcription, coarse: str, n: int = AUTO_PER_CLASS) -> list[dict]:
    times = np.array([h.time for h in tr.hits])
    iso = [h for h in tr.hits if h.inst == coarse
           and np.sum((times > h.time - ISO_BEFORE) & (times < h.time + ISO_AFTER)) == 1]
    iso.sort(key=lambda h: -h.confidence)
    return [{"t": round(h.time, 3), "source": "auto"} for h in sorted(iso[:n], key=lambda h: h.time)]


def load_state(song_dir: Path, tr: Transcription) -> dict:
    p = state_path(song_dir)
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    state = {"templates": [{"name": c, "coarse": c, "exemplars": auto_exemplars(tr, c)} for c in INSTRUMENTS]}
    save_state(song_dir, state)
    return state


def save_state(song_dir: Path, state: dict) -> None:
    state_path(song_dir).write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


# ------------------------------------------------------------------ signal


def drum_stem(song_dir: Path) -> Path:
    """The drum stem of the song's current stems (core/song.py)."""
    from ...core.song import drum_stem

    return drum_stem(song_dir)


def _mel_fb() -> np.ndarray:
    return librosa.filters.mel(sr=SR, n_fft=NFFT, n_mels=NMELS)


def _flux(V: np.ndarray) -> np.ndarray:
    L = np.log1p(V * 100)
    return np.concatenate([[0], np.maximum(0, np.diff(L, axis=1)).sum(0)])


def exemplar_onsets(ex: dict, flux: np.ndarray) -> list[int]:
    """Onset frames for an exemplar: the flux peak near a point, or all flux peaks inside a range."""
    if "t" in ex:
        c = int(round(ex["t"] * FPS))
        a, b = max(0, c - 3), min(len(flux), c + 4)
        return [a + int(np.argmax(flux[a:b]))] if b > a else []
    a, b = int(ex["t0"] * FPS), int(ex["t1"] * FPS)
    seg = flux[a:b]
    if len(seg) < 3:
        return []
    thr = np.median(seg) + 0.5 * (seg.max() - np.median(seg))
    pk = np.where((seg[1:-1] > seg[:-2]) & (seg[1:-1] >= seg[2:]) & (seg[1:-1] > thr))[0] + 1
    return [a + int(i) for i in pk]


def build_template(V: np.ndarray, onsets: list[int]) -> np.ndarray | None:
    patches = []
    for f in onsets:
        a = f - 1
        if a >= 0 and a + T <= V.shape[1]:
            p = V[:, a : a + T]
            patches.append(p / p.sum())
    if not patches:
        return None
    return np.median(np.stack(patches), 0) if len(patches) >= 3 else np.mean(np.stack(patches), 0)


def nmfd(V: np.ndarray, W_fixed: np.ndarray, n_free: int, iters: int = ITERS, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """KL NMF deconvolution. W_fixed (K0, F, T) stays fixed; n_free extra templates are learned.
    Returns (W (K, F, T), H (K, N))."""
    rng = np.random.default_rng(seed)
    F, N = V.shape
    W = np.concatenate([W_fixed, rng.random((n_free, F, T)) + 0.1]) if n_free else W_fixed.copy()
    W /= W.sum(axis=(1, 2), keepdims=True)
    K, k0 = len(W), len(W_fixed)
    H = rng.random((K, N)) * V.mean() + 1e-6

    def recon() -> np.ndarray:
        L = np.full_like(V, 1e-9)
        for t in range(T):
            L[:, t:] += W[:, :, t].T @ H[:, : N - t]
        return L

    colsum = W.sum(1)  # (K, T)
    for _ in range(iters):
        R = V / recon()
        num, den = np.zeros_like(H), np.zeros_like(H)
        for t in range(T):
            num[:, : N - t] += W[:, :, t] @ R[:, t:]
            den[:, : N - t] += colsum[:, t : t + 1]
        H *= num / np.maximum(den, 1e-9)
        if n_free:
            R = V / recon()
            Hf = H[k0:]
            for t in range(T):
                upd = R[:, t:] @ Hf[:, : N - t].T  # (F, n_free)
                W[k0:, :, t] *= (upd / np.maximum(Hf[:, : N - t].sum(1), 1e-9)).T
            W[k0:] /= W[k0:].sum(axis=(1, 2), keepdims=True)
            colsum = W.sum(1)
    return W, H


def component_specs(W: np.ndarray, H: np.ndarray, N: int) -> np.ndarray:
    """Per-component mel reconstruction (K, F, N)."""
    K, F, _ = W.shape
    out = np.zeros((K, F, N), np.float32)
    for t in range(T):
        out[:, :, t:] += W[:, :, t][:, :, None] * H[:, None, : N - t]
    return out


def peaks(act: np.ndarray, thr: float = PEAK_THR) -> list[tuple[float, float]]:
    """(time, strength) of activation peaks; strength is relative to the component's 99.5th percentile."""
    a = act / (np.percentile(act, 99.5) + 1e-12)
    idx = np.where((a[1:-1] > a[:-2]) & (a[1:-1] >= a[2:]) & (a[1:-1] > thr))[0] + 1
    keep: list[int] = []
    for i in idx:
        if keep and (i - keep[-1]) / FPS < 0.04:
            if a[i] > a[keep[-1]]:
                keep[-1] = i
        else:
            keep.append(int(i))
    # activation peaks one frame after the template start (patches were cut one frame early)
    return [((i + 1) / FPS, float(a[i])) for i in keep]


# ------------------------------------------------------------------ compute


def _key(state: dict, stem: Path) -> str:
    raw = json.dumps(state, sort_keys=True) + str(stem.stat().st_mtime) + f"v{VERSION}"
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def cache_dir(song_dir: Path) -> Path:
    d = song_dir / "templates_cache"
    d.mkdir(exist_ok=True)
    return d


def result_path(song_dir: Path) -> Path:
    return cache_dir(song_dir) / "result.json"


def cached_result(song_dir: Path, tr: Transcription) -> tuple[dict | None, bool]:
    """(last result, whether it is up to date with the current state)."""
    rp = result_path(song_dir)
    if not rp.exists():
        return None, False
    old = json.loads(rp.read_text(encoding="utf-8"))
    return old, old.get("key") == _key(load_state(song_dir, tr), drum_stem(song_dir))


def compute(song_dir: Path, tr: Transcription) -> dict:
    old, fresh = cached_result(song_dir, tr)
    if fresh:
        return old
    state = load_state(song_dir, tr)
    stem = drum_stem(song_dir)
    key = _key(state, stem)
    rp = result_path(song_dir)

    y, _ = librosa.load(stem, sr=SR, mono=True)
    S = librosa.stft(y, n_fft=NFFT, hop_length=HOP)
    fb = _mel_fb()
    V = fb @ np.abs(S) + 1e-9
    flux = _flux(V)

    names, coarse, W_fixed, n_ex = [], [], [], []
    for tpl in state["templates"]:
        onsets = sorted({f for ex in tpl["exemplars"] for f in exemplar_onsets(ex, flux)})
        w = build_template(V, onsets)
        if w is None:
            continue
        names.append(tpl["name"])
        coarse.append(tpl.get("coarse"))
        W_fixed.append(w)
        n_ex.append(len(onsets))
    W, H = nmfd(V, np.stack(W_fixed), N_FREE)
    names_all = names + [f"?{i + 1}" for i in range(N_FREE)]
    N = V.shape[1]

    # separated audio via soft masks (mel masks spread back onto STFT bins)
    comp = component_specs(W, H, N)
    total = comp.sum(0) + 1e-9
    spread = fb.T / np.maximum(fb.T.sum(1, keepdims=True), 1e-9)  # (bins, mels)
    cd = cache_dir(song_dir)
    for f in cd.glob("sep.*.wav"):
        f.unlink()
    for k, name in enumerate(names_all):
        mask = spread @ (comp[k] / total)
        audio = librosa.istft(S * mask, hop_length=HOP, length=len(y))
        sf.write(cd / f"sep.{k}.wav", audio, SR, subtype="PCM_16")

    # activations for display: normalised per component, 0..1.5 mapped to uint8
    act = np.stack([np.clip(H[k] / (np.percentile(H[k], 99.5) + 1e-12), 0, 1.5) for k in range(len(H))])
    (act / 1.5 * 255).round().astype(np.uint8).tofile(cd / "activations.u8")

    pk = [peaks(H[k]) for k in range(len(H))]
    result = {
        "key": key, "fps": FPS, "frames": N,
        "components": [{"name": n, "coarse": coarse[k] if k < len(names) else None, "free": k >= len(names),
                        "onsets": n_ex[k] if k < len(names) else 0, "audio": f"sep.{k}.wav",
                        "peaks": [[round(t, 3), round(s, 3)] for t, s in pk[k]]} for k, n in enumerate(names_all)],
        "checks": _checks(tr, names, coarse, H),
    }
    rp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return result


def _checks(tr: Transcription, names: list[str], coarse: list[str | None], H: np.ndarray) -> list[dict]:
    """Where templates and ADTOF disagree, for the classes whose templates proved reliable (kick/snare)."""
    norm = np.stack([h / (np.percentile(h, 99.5) + 1e-12) for h in H])
    out = []
    for k, c in enumerate(coarse):
        if c not in CHECK_CLASSES:
            continue
        adt = np.array([h.time for h in tr.hits if h.inst == c])
        for t in adt:
            f = int(round(t * FPS))
            support = float(norm[k, max(0, f - 3) : f + 2].max()) if f < norm.shape[1] else 0.0
            if support < DOUBT_SUPPORT:
                out.append({"kind": "doubt", "t": round(float(t), 3), "template": names[k],
                            "note": f"识别为 {c}，但 {names[k]} 模板几乎没有响应（{support:.2f}）"})
        for t, s in peaks(H[k]):
            if s >= MISSED_STRENGTH and (len(adt) == 0 or np.min(np.abs(adt - t)) > 0.05):
                out.append({"kind": "missed", "t": round(t, 3), "template": names[k],
                            "note": f"{names[k]} 模板有明显响应（{s:.2f}），但没有识别出 {c}"})
    return sorted(out, key=lambda x: x["t"])
