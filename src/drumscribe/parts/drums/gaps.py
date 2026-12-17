"""Find missed strokes from one the user added: "找漏检".

The user adds (or picks) one stroke the detector missed; the song's grid positions with no hit of that family are
ranked by how likely the same kind of stroke is there, and the top PER_ROUND go into the to-confirm list (review.py
kind "gap", accepting adds the stroke). Every accepted one joins the seeds, so the list re-ranks as the user confirms.

    candidates   16th-note grid positions (triplet thirds in beats the quantizer reads as triplets) with no hit of the
                 seed's family within NEAR, snapped to the onset-strength maximum of the matching drumsep sub-stem
                 within SNAP (sub-stems also show strokes hidden under a simultaneous kick or snare: half of all misses)
    hats / cymbals / kick / cross stick
                 cosine similarity of the sub-stem log-mel patch (-20..+120 ms, level removed) to the seeds' mean,
                 + POS_BONUS where a seed sits at the same position in the bar (grooves repeat), - LEVEL_PENALTY when
                 far quieter than the quietest seed
    snare / toms the prototype is the song's own detected hits of that family plus the confirmed finds: missed snares
                 and toms sound like the detected ones, and one seed's pitch biases a tom search

On the 9 benchmark songs (experiments/misses/grid_search.py, docs/misses.md), simulating 3 rounds of 10 auditions
from one missed stroke: hats 7-9 found per 30, toms 7, snare 7, cymbals / kick ~4, Star-mine's cross sticks 6 of 7;
songs with whole runs of misses 16-28 per 30 (ENDROLL closed hats, Wherever you are open hats). The per-family
choice was made on those same songs.

The search is kept in work/<song>/gaps.json; a new search replaces it.
"""

import json
from pathlib import Path

import numpy as np

SR, HOP, NMELS = 22050, 220, 64
FPS = SR / HOP
PATCH = (-2, 12)  # frames around the onset
NEAR = 0.05
SNAP = 0.025
POS_BONUS = 0.15
LEVEL_GAP, LEVEL_PENALTY = 12.0, 0.3
PER_ROUND = 10
SUBSTEM = {"kick": "kick", "snare": "snare", "cross_stick": "snare", "tom": "toms", "hihat": "hh",
           "ride": "ride", "ride_bell": "ride", "crash": "crash", "crash2": "crash", "china": "crash", "splash": "crash"}
PROTOTYPE_LABELS = {"snare", "tom_high", "tom_mid", "tom_low"}  # ranked by the detected hits of the family


def path(song_dir: Path) -> Path:
    return song_dir / "gaps.json"


def load(song_dir: Path) -> dict | None:
    p = path(song_dir)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def clear(song_dir: Path) -> None:
    path(song_dir).unlink(missing_ok=True)


def start(song_dir: Path, t: float, label: str, family: str) -> dict:
    seed = {"t": round(t, 3), "label": label, "family": family}
    path(song_dir).write_text(json.dumps(seed, ensure_ascii=False), encoding="utf-8")
    return seed


def substem(song_dir: Path, label: str, family: str) -> Path:
    name = SUBSTEM.get(label) or SUBSTEM.get(family)
    stem = next((song_dir / "drumsep").glob(f"*({name})*.wav"), None) if name else None
    if stem is None:
        raise FileNotFoundError("这首歌没有对应的鼓内分离子轨")
    return stem


def _features(stem: Path, song_dir: Path) -> tuple[np.ndarray, np.ndarray]:
    """(log-mel (NMELS, frames), onset strength), cached in ui_cache."""
    import librosa

    cache = song_dir / "ui_cache" / f"gap_{stem.stem.split('(')[1].split(')')[0]}.npz"
    if cache.exists() and cache.stat().st_mtime >= stem.stat().st_mtime:
        d = np.load(cache)
        return d["L"], d["env"]
    y = librosa.load(stem, sr=SR, mono=True)[0]
    M = librosa.feature.melspectrogram(y=y, sr=SR, n_fft=1024, hop_length=HOP, n_mels=NMELS, fmin=30, fmax=11000)
    L = librosa.power_to_db(M, ref=1.0, top_db=None).astype(np.float32)
    env = librosa.onset.onset_strength(S=L, sr=SR, hop_length=HOP).astype(np.float32)
    cache.parent.mkdir(exist_ok=True)
    np.savez(cache, L=L, env=env)
    return L, env


def _patch(L: np.ndarray, f: int) -> np.ndarray:
    idx = np.clip(np.arange(f + PATCH[0], f + PATCH[1]), 0, L.shape[1] - 1)
    p = L[:, idx]
    v = p.ravel() - p.mean()
    return v / (np.linalg.norm(v) + 1e-9)


def _unit(v: np.ndarray) -> np.ndarray:
    return v / (np.linalg.norm(v) + 1e-9)


def grid_positions(bars: list[dict]) -> list[tuple[float, tuple[int, int, int]]]:
    """(time, (beat in bar, step, steps per beat)) for every 16th (or triplet third) of the viewer's bars."""
    out = []
    for bar in bars:
        beats = bar["beats"] + [bar["end"]]
        for j in range(len(bar["beats"])):
            steps = 3 if bar["subdivs"][j] % 3 == 0 else 4
            for k in range(steps):
                out.append((beats[j] + k * (beats[j + 1] - beats[j]) / steps, (j, k, steps)))
    return out


def items(song_dir: Path, hits: list[dict], bars: list[dict], decided: list[dict]) -> list[dict]:
    """The next PER_ROUND candidates of the current search (review.py kind "gap"), best first."""
    seed = load(song_dir)
    if not seed or not bars:
        return []
    label, family = seed["label"], seed["family"]
    try:
        L, env = _features(substem(song_dir, label, family), song_dir)
    except FileNotFoundError:
        return []
    found = [d["t"] for d in decided if d["kind"] == "gap" and d.get("accept") and d.get("label") == label]
    rejected = [d["t"] for d in decided if d["kind"] == "gap" and not d.get("accept")]
    same = np.array(sorted(h["t"] for h in hits if h["family"] == family))
    near = lambda arr, t, w: len(arr) > 0 and float(np.min(np.abs(np.asarray(arr) - t))) <= w

    def snap(t: float) -> int:
        a, b = max(0, int((t - SNAP) * FPS)), min(len(env), int((t + SNAP) * FPS) + 1)
        return a + int(np.argmax(env[a:b])) if b > a else int(round(t * FPS))

    grid = grid_positions(bars)
    frames, pos = [], []
    for t, p in grid:
        if near(same, t, NEAR) or near(rejected, t, NEAR):
            continue
        if t < SNAP or (t + SNAP) * FPS >= len(env):
            continue
        frames.append(snap(t))
        pos.append(p)
    if not frames:
        return []
    P = np.stack([_patch(L, f) for f in frames])
    seed_times = [seed["t"]] + found
    S = np.stack([_patch(L, snap(t)) for t in seed_times])
    pos_of = lambda t: min(grid, key=lambda g: abs(g[0] - t))[1]
    seed_pos = {pos_of(t) for t in seed_times}

    if label in PROTOTYPE_LABELS:
        det = [h["t"] for h in hits if h["family"] == family]
        proto = np.stack([_patch(L, int(round(t * FPS))) for t in det]).mean(0) if det else S.mean(0)
        c = proto + (S[1:].sum(0) if len(S) > 1 else 0)  # confirmed finds pull the prototype
        bonus_pos = {pos_of(t) for t in found}
        score = P @ _unit(c) + POS_BONUS * np.array([p in bonus_pos for p in pos])
    else:
        score = P @ _unit(S.mean(0)) + POS_BONUS * np.array([p in seed_pos for p in pos])
        lvl = np.array([float(L[:, f : f + 3].max()) for f in frames])
        floor = min(float(L[:, snap(t) : snap(t) + 3].max()) for t in seed_times)
        score -= LEVEL_PENALTY * (lvl < floor - LEVEL_GAP)

    out = []
    for i in np.argsort(-score, kind="stable"):
        t = round(frames[i] / FPS, 3)
        if any(abs(o["t"] - t) < NEAR for o in out):
            continue
        out.append({"t": t, "score": round(float(score[i]), 3), "rank": len(out) + 1})
        if len(out) >= PER_ROUND:
            break
    return out
