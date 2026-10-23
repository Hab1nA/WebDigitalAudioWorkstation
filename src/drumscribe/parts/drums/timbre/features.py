"""Per-hit timbre features and context augmentation.

Features only look at the first 150 ms after the onset: in real songs the next hit often
follows within one 8th note (~165 ms at 180 BPM), so longer windows are mostly polluted.
"""

import librosa
import numpy as np

SR = 22050
N_MELS = 64
HOP = 110  # 5 ms
WINDOWS_MS = [(0, 20), (20, 60), (60, 150)]
PRE = 0.01  # seconds of audio kept before the onset


def _logmel(y: np.ndarray) -> np.ndarray:
    S = librosa.feature.melspectrogram(y=y, sr=SR, n_fft=1024, hop_length=HOP, n_mels=N_MELS, center=False)
    return np.log(S + 1e-8)


def hit_features(y: np.ndarray) -> np.ndarray:
    """Feature vector of a clip whose onset is at PRE seconds.

    Mean log-mel in each window, relative to the loudest band of the first window
    (level-invariant), plus the window-to-window level change (decay).
    """
    M = _logmel(y)
    f0 = int(PRE * SR / HOP)
    parts, levels = [], []
    for a, b in WINDOWS_MS:
        seg = M[:, f0 + a * SR // 1000 // HOP : f0 + max(a + 5, b) * SR // 1000 // HOP]
        parts.append(seg.mean(1))
        levels.append(np.log(np.exp(seg).sum(0).mean() + 1e-8))
    ref = parts[0].max()
    return np.concatenate([p - ref for p in parts] + [np.diff(levels)]).astype(np.float32)


def snippet(audio: np.ndarray, t: float) -> np.ndarray:
    """Cut the analysis snippet for an onset at time t from a mono SR signal."""
    a = int((t - PRE) * SR)
    n = int((PRE + WINDOWS_MS[-1][1] / 1000 + 0.02) * SR)
    seg = audio[max(0, a) : max(0, a) + n]
    return np.pad(seg, (max(0, -a), 0))[:n] if a < 0 else np.pad(seg, (0, n - len(seg)))


def augment(target: np.ndarray, pool: np.ndarray, pool_coarse: np.ndarray, coarse: str, rng: np.random.Generator) -> np.ndarray:
    """Place a library one-shot (onset at sample 0) into a synthetic playing context.

    Returns a signal with the target onset at PRE seconds.
    """
    n = int((PRE + 0.75) * SR)
    out = np.zeros(n, np.float32)
    p = int(PRE * SR)

    def add(clip: np.ndarray, at: int, gain_db: float) -> None:
        g = 10 ** (gain_db / 20) / (np.max(np.abs(clip)) + 1e-6)
        a, c = max(0, at), max(0, -at)
        m = min(n - a, len(clip) - c)
        if m > 0:
            out[a : a + m] += g * clip[c : c + m]

    add(target, p, rng.uniform(-6, 0))
    others = np.where(pool_coarse != coarse)[0]
    if rng.random() < 0.5:  # simultaneous hit of another kit piece (e.g. kick under a crash)
        add(pool[rng.choice(others)], p + int(rng.normal(0, 0.004) * SR), rng.uniform(-14, 0))
    if rng.random() < 0.6:  # next hit
        add(pool[rng.integers(len(pool))], p + int(rng.uniform(0.07, 0.2) * SR), rng.uniform(-12, 0))
    if rng.random() < 0.5:  # ringing tail of an earlier hit
        add(pool[rng.integers(len(pool))], p - int(rng.uniform(0.08, 0.5) * SR), rng.uniform(-24, -6))
    out += rng.normal(0, 10 ** (rng.uniform(-55, -35) / 20), n).astype(np.float32)
    # random spectral tilt (mix / separation colouring)
    if rng.random() < 0.7:
        spec = np.fft.rfft(out)
        f = np.fft.rfftfreq(n, 1 / SR) + 50
        spec *= (f / 1000) ** (rng.uniform(-6, 6) / 20)  # ±6 dB/decade
        out = np.fft.irfft(spec, n).astype(np.float32)
    return out
