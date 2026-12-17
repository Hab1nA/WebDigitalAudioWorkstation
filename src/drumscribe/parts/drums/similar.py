"""Find similar: the user picks one hit they are sure of; the song's other hits that sound most like it are listed in
the to-confirm list (review.py kind "similar"), so a rare cymbal (china, splash, crash 2) or a tom can be found by
listening down a ranked list instead of searching bar by bar.

Cymbals (incl. open hats): mean log spectrum 50-500 ms after the hit, drum stem, 2-16 kHz in 1/24 octave, level
removed, standardised + PCA(6) over the song's cymbal / open-hat hits. Toms: pitch on the drumsep toms sub-stem.
(docs/stage6-spectral.md: for rare cymbals the top 5 are often half the same kind, 4-8x their share; toms help
in some songs only.)

The last search is kept in work/<song>/similar.json; a new search replaces it.
"""

import json
from pathlib import Path

import numpy as np

from .samples import family_of_label

SR, NFFT, HOP = 44100, 4096, 441
TOP = 20
SEED_MATCH = 0.04
USER_SOURCES = {"taught", "set", "added"}  # hits the user already decided are not offered again
RING = 0.5  # a hit this soon after a stroke with a clearly stronger attack mostly carries that stroke's ring
RING_DROP = 3.0  # dB weaker >6 kHz attack = "clearly"
CYMBAL_POOL = ("cymbal", "hihat")
SKIP_LABELS = {"hh_closed", "hh_pedal"}  # hundreds of short hat strokes: never what a cymbal search is after


def path(song_dir: Path) -> Path:
    return song_dir / "similar.json"


def load(song_dir: Path) -> dict | None:
    p = path(song_dir)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _bands() -> list[tuple[float, float]]:
    edges = 2000 * 2 ** (np.arange(0, np.log2(16000 / 2000) * 24 + 1) / 24)
    return list(zip(edges[:-1], edges[1:]))


def _cymbal_bands(song_dir: Path) -> np.ndarray:
    """(bands, frames) power of the drum stem, cached in ui_cache."""
    import librosa

    from .templates import drum_stem

    stem = drum_stem(song_dir)
    cache = song_dir / "ui_cache" / "cym_bands.npy"
    if cache.exists() and cache.stat().st_mtime >= stem.stat().st_mtime:
        return np.load(cache)
    y = librosa.load(stem, sr=SR, mono=True)[0]
    S = np.abs(librosa.stft(y, n_fft=NFFT, hop_length=HOP)) ** 2
    f = librosa.fft_frequencies(sr=SR, n_fft=NFFT)
    P = np.stack([S[(f >= a) & (f < b)].sum(0) for a, b in _bands()]).astype(np.float32)
    cache.parent.mkdir(exist_ok=True)
    np.save(cache, P)
    return P


def _cymbal_features(song_dir: Path, times: list[float]) -> np.ndarray:
    from sklearn.decomposition import PCA
    from sklearn.preprocessing import StandardScaler

    P = _cymbal_bands(song_dir)
    fps = SR / HOP
    X = []
    for t in times:
        a, b = int((t + 0.05) * fps), int((t + 0.5) * fps)
        v = 10 * np.log10(P[:, a : max(a + 1, b)].mean(1) + 1e-12)
        X.append(v - v.mean())
    X = StandardScaler().fit_transform(np.array(X))
    return PCA(n_components=min(6, len(X) - 1, X.shape[1]), random_state=0).fit_transform(X)


def _tom_features(song_dir: Path, times: list[float]) -> np.ndarray:
    import librosa

    stem = next((song_dir / "drumsep").glob("*(toms)*.wav"), None)
    if stem is None:
        raise FileNotFoundError("这首歌没有鼓内分离的嗵鼓子轨")
    y = librosa.load(stem, sr=22050, mono=True)[0]
    out = []
    for t in times:
        seg = y[int(t * 22050) : int((t + 0.15) * 22050)]
        out.append(np.median(librosa.yin(seg, fmin=50, fmax=400, sr=22050, frame_length=2048)) if len(seg) >= 2048 else np.nan)
    p = np.log(np.array(out))
    return np.nan_to_num(p, nan=np.nanmedian(p))[:, None]


def _ringing(song_dir: Path, times: list[float]) -> np.ndarray:
    """Hits within RING s after another pool hit whose >6 kHz attack is RING_DROP dB stronger: their 50-500 ms window
    is mostly that stroke's ring, so they "sound like" whatever rang before them (docs/stage6-spectral.md)."""
    from .review import _hf_attack

    attack = _hf_attack(song_dir)
    a = np.array([attack(t) for t in times])
    t = np.array(times)
    out = np.zeros(len(t), bool)
    for i in range(len(t)):
        before = (t < t[i] - 0.01) & (t > t[i] - RING)
        out[i] = bool(np.any(a[before] > a[i] + RING_DROP))
    return out


def search(song_dir: Path, hits: list[dict], t: float, family: str) -> dict:
    """hits: the viewer's revised hits (t / label / family / source). Writes and returns the search."""
    group = CYMBAL_POOL if family in CYMBAL_POOL else (family,)
    if group != ("tom",) and group != CYMBAL_POOL:
        raise ValueError("找相似只支持镲片 / 踩镲和嗵鼓")
    pool = [h for h in hits if h["family"] in group and h["label"] not in SKIP_LABELS]
    seed_i = min(range(len(pool)), key=lambda i: abs(pool[i]["t"] - t), default=None)
    if seed_i is None or abs(pool[seed_i]["t"] - t) > SEED_MATCH:
        raise ValueError("没找到要作为参照的那一下")
    seed = pool[seed_i]
    if len(pool) < 4:
        raise ValueError("这首歌里同类的音太少")
    times = [h["t"] for h in pool]
    Z = _tom_features(song_dir, times) if group == ("tom",) else _cymbal_features(song_dir, times)
    dist = np.sqrt(((Z - Z[seed_i]) ** 2).sum(1))
    ringing = _ringing(song_dir, times) if group == CYMBAL_POOL else np.zeros(len(pool), bool)
    items, rank = [], 0
    for i in np.argsort(dist):
        if i == seed_i:
            continue
        rank += 1
        h = pool[i]
        if h["label"] == seed["label"] or h["source"] in USER_SOURCES or ringing[i]:
            continue
        if 0 < h["t"] - seed["t"] < 0.6:  # right after the seed: its ring is in this window
            continue
        if any(abs(it["t"] - h["t"]) < 0.03 for it in items):  # two detections of one stroke
            continue
        items.append({"t": round(h["t"], 3), "family": h["family"], "from": h["label"], "to": seed["label"], "rank": rank})
        if len(items) >= TOP:
            break
    result = {"seed": {"t": round(seed["t"], 3), "label": seed["label"], "family": seed["family"]}, "pool": len(pool), "items": items}
    path(song_dir).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


def clear(song_dir: Path) -> None:
    path(song_dir).unlink(missing_ok=True)


assert family_of_label("crash2") == "cymbal"
