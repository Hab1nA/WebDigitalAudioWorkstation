"""Tempo x2 / half hint: is the grid at the tempo a drummer would notate?

The constant-tempo grid is right in time but may be twice or half the notation tempo (Call your name: 71 vs the
user's 142). On the current grid, twice as fast and half as fast (each with its best bar phase), from the hits:

    backbeat    share of snare strokes on beats 2 / 4 among snares on any beat
    snare_off   share of snare strokes on the 8th "and"s (high when the grid is half the real tempo)
    bpm         penalised outside LO-HI (per octave)

score = W_BACK * backbeat - W_OFF * snare_off - BPM penalty. A hint is given when x2 or half beats the current grid
by MARGIN (hidden once the user has changed the grid). On the 9 benchmark songs (experiments/tempo/double_half.py,
docs/tempo-toms-ghosts.md) this picks the user's notation tempo on all 9 pipeline grids and in all 27 cases of the true / doubled / halved reference grids;
21 of 192 tried weight / range settings do that, all with W_OFF = 1, and the one real error (Call your name) is
decided by the low end of the BPM range: a hint, never applied by itself.
"""

import numpy as np

W_BACK, W_OFF = 2.0, 1.0
LO, HI = 80.0, 200.0
MARGIN = 0.05  # correct grids win by >= 0.20 on the 14 songs; Call your name's x2 wins by 0.09


def _features(beats: np.ndarray, snares: np.ndarray) -> dict:
    best = None
    for phase in range(4):
        on = off = back = 0
        for t in snares:
            i = int(np.clip(np.searchsorted(beats, t + 0.03, side="right") - 1, 0, len(beats) - 2))
            f = (t - beats[i]) / (beats[i + 1] - beats[i])
            if f < 0.12 or f > 0.88:
                on += 1
                back += (i + (f > 0.5) - phase) % 4 in (1, 3)
            elif 0.38 < f < 0.62:
                off += 1
        feats = {"backbeat": back / max(1, on), "snare_off": off / max(1, len(snares)),
                 "bpm": 60 / float(np.median(np.diff(beats)))}
        if best is None or feats["backbeat"] > best["backbeat"]:
            best = feats
    return best


def score(f: dict) -> float:
    return W_BACK * f["backbeat"] - W_OFF * f["snare_off"] - max(0.0, np.log2(f["bpm"] / HI)) - max(0.0, np.log2(LO / f["bpm"]))


def scores(beats: list[float] | np.ndarray, snares: list[float]) -> dict[str, dict]:
    """{"x1" | "x2" | "half": features + "score"} for the grid given by its beat times."""
    b = np.asarray(beats, float)
    snares = np.asarray(sorted(snares), float)
    grids = {"x1": b, "x2": np.sort(np.concatenate([b, (b[:-1] + b[1:]) / 2])), "half": b[::2]}
    out = {}
    for k, g in grids.items():
        if len(g) < 3:
            continue
        f = _features(g, snares)
        out[k] = {**{n: round(v, 3) for n, v in f.items()}, "score": round(score(f), 3)}
    return out


def suggest(hits: list[dict], bars: list[dict]) -> dict | None:
    """{"factor": 2 | 0.5, "bpm", "now_bpm", "why"} when another tempo fits clearly better, else None."""
    if len(bars) < 8:
        return None
    beats = [b for bar in bars for b in bar["beats"]] + [bars[-1]["end"]]
    snares = [h["t"] for h in hits if h["label"] == "snare"]
    if len(snares) < 16:
        return None
    s = scores(beats, snares)
    best = max(s, key=lambda k: s[k]["score"])
    if best == "x1" or s[best]["score"] < s["x1"]["score"] + MARGIN:
        return None
    a, n = s[best], s["x1"]
    why = [f"军鼓在 2、4 拍的比例 {n['backbeat']:.0%} → {a['backbeat']:.0%}，在反拍的 {n['snare_off']:.0%} → {a['snare_off']:.0%}"]
    if not LO <= n["bpm"] <= HI:
        why.insert(0, f"现在 {n['bpm']:.0f} BPM {'偏慢' if n['bpm'] < LO else '偏快'}（常见记谱 {LO:.0f}–{HI:.0f}）")
    return {"factor": 2 if best == "x2" else 0.5, "bpm": round(a["bpm"], 1), "now_bpm": round(n["bpm"], 1), "why": "；".join(why)}
