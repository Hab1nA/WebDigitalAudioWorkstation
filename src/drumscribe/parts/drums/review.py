"""To-confirm list: places where the transcription is probably wrong, for the user to audition and accept / reject.

Kinds (each suggests one edit; nothing is applied until the user accepts it):
    doubt        kick / snare hit where its song template is (almost) silent    -> delete it
    missed       strong kick / snare template hit with no hit there             -> add it
    offbeat_hat  hi-hat / cymbal on an off-beat kick (ADTOF's co-occurrence     -> delete it
                 false positive), "high" when its >6 kHz attack in the drum stem
                 is weak (< 4 dB), else "low" (strong attacks are mostly real
                 pushed crashes, a common J-pop figure)
    similar      the hits that sound most like one the user picked (similar.py) -> give it that hit's label
                 (accepting or rejecting both teach the model)
    crash_ring   crash within 1 s after another crash, with no rise of the      -> delete it
                 >6 kHz level 120-250 ms after it (a new stroke lifts the ring,
                 a snare or kick on top of it does not), "high" below -2 dB; or
                 on the beat one 8th after an off-beat crash with a >3 dB weaker
                 attack: the ring of the first crash heard as a second stroke
    model        the song model (samples.py), trained on the user's samples,    -> relabel it (accepting or
                 hears this hit as another label; "high" at confidence >= 0.8      rejecting both teach the model)
    floor_tom    kick where the toms sub-stem is about as loud as at the song's -> add a floor tom
                 floor-tom hits and no tom was detected (kick + floor tom in
                 unison, where only the kick was heard; GO MY WAY!! 19)
    gap          grid positions most like a missed stroke the user added      -> add that stroke
                 (gaps.py, "找漏检"); accepted ones join the seeds, so the
                 list re-ranks as the user confirms
    same_bar     the last add / delete / relabel, offered in the bars whose -> the same change there
                 pattern looks like the edited bar's (samebars.py, "high"
                 from 0.85 similarity)

Calibration: doubt flags were real false positives 73-94% of the time and missed flags real misses ~80%
(docs/stage3-exemplars.md). Off-beat kick hats on the 9 benchmark songs: 48% real false positives overall,
65% with a weak attack, and 331 of the 413 real ones have a strong attack (experiments/review/hf_attack.py;
the earlier isolation split gave 59% / 41%, offbeat_hats.py). crash_ring: of the crashes within 1 s after
another crash in the 9 songs, 45% are real; with no lift 77% are false, below -3 dB 90% (experiments/review/
ring_step.py); the pushed-crash rule: 16 crashes, 19% real, GO MY WAY!! 8 of 8 rings. All are suggestions to audition, never applied by default.

Candidates are computed on the revised transcription every time, so hits the user already edited drop out
by themselves; decisions are "review" ops in the edit log (revision.py), and a rejected candidate is not
listed again.
"""

from pathlib import Path


import numpy as np
import soundfile as sf

from . import templates as tpl
from .events import Transcription

KINDS = ("doubt", "missed", "offbeat_hat", "model", "floor_tom", "crash_ring", "similar", "gap", "same_bar")
HF_HOP = 220 / 22050  # >6 kHz attack envelope of the drum stem
WEAK_ATTACK = 4.0  # dB: below this an off-beat cymbal on a kick is most likely ADTOF's co-occurrence guess
RING_DROP = 3.0  # dB weaker attack than the crash one 8th earlier = its ring
RING_WINDOW = 1.0  # s: a crash this soon after another one may be its ring ...
RING_LIFT = 0.0  # ... when the >6 kHz level after it is no higher than just before it (dB)
RING_LIFT_SURE = -2.0
CRASHES = ("crash", "crash2", "china", "splash")
MODEL_SURE = 0.8
TOM_FRAME = 0.01  # toms sub-stem envelope resolution (s)
TOM_WINDOW = 0.06  # onset energy window
TOM_MARGIN = 6.0  # dB below the median floor-tom level that still counts
TOM_MIN_REF = 5  # floor-tom hits needed to know how loud one is
SAME = 0.03  # hat and kick count as one stroke within this
OFFBEAT = 0.15  # off-beat: further than this (fraction of a beat) from the nearest beat
CONTEXT_BEATS = 2
MISSED_NEAR = 0.05  # a missed flag is moot when a hit of that family is this close
DECIDED = 0.04  # a decision covers the candidate of the same kind / family within this
USER_SOURCES = {"taught", "set", "added", "moved"}  # hits the user already touched are not second-guessed


def _template_checks(song_dir: Path, base: Transcription) -> tuple[list[dict], str]:
    """Doubt / missed flags of the last template run (computed against the original transcription)."""
    if not tpl.result_path(song_dir).exists():
        return [], "none"
    result, fresh = tpl.cached_result(song_dir, base)
    coarse = {c["name"]: c.get("coarse") for c in result["components"]}
    checks = [{**c, "family": coarse.get(c["template"])} for c in result.get("checks", [])]
    return [c for c in checks if c["family"] in ("kick", "snare")], "fresh" if fresh else "stale"


def _beat_frac(beats: np.ndarray, t: float) -> tuple[float, float]:
    """(distance to the nearest beat as a fraction of the local beat, local beat length)."""
    i = int(np.clip(np.searchsorted(beats, t, side="right") - 1, 0, len(beats) - 2))
    period = float(beats[i + 1] - beats[i])
    frac = (t - beats[i]) / period
    return float(min(abs(frac), abs(1 - frac))) if 0 <= frac <= 1 else 0.5, period


def _hf_attack(song_dir: Path):
    """attack(t): the largest 10 ms rise of >6 kHz energy in the drum stem within +-25 ms (dB); envelope cached."""
    import librosa

    stem = tpl.drum_stem(song_dir)
    cache = song_dir / "ui_cache" / "hf_env.npy"
    if cache.exists() and cache.stat().st_mtime >= stem.stat().st_mtime:
        hf = np.load(cache)
    else:
        y, _ = librosa.load(stem, sr=22050, mono=True)
        S = np.abs(librosa.stft(y, n_fft=1024, hop_length=220)) ** 2
        f = librosa.fft_frequencies(sr=22050, n_fft=1024)
        hf = (10 * np.log10(S[f >= 6000].sum(0) + 1e-10)).astype(np.float32)
        cache.parent.mkdir(exist_ok=True)
        np.save(cache, hf)

    def attack(t: float) -> float:
        a, b = int((t - 0.025) / HF_HOP), int((t + 0.025) / HF_HOP) + 1
        seg = hf[max(0, a - 1) : b]
        return float(np.max(np.diff(seg))) if len(seg) > 1 else 0.0

    def lift(t: float) -> float:
        """>6 kHz level 120-250 ms after t minus 80-20 ms before it (dB, power means): a new cymbal stroke lifts the
        ring of an earlier one and it stays up; a snare / kick on top of the ring is gone by then (ring_step.py)."""
        def mean(a: float, b: float) -> float:
            seg = hf[max(0, int((t + a) / HF_HOP)) : max(1, int((t + b) / HF_HOP))]
            return float(np.mean(10 ** (seg / 10))) if len(seg) else 1e-12
        return float(10 * np.log10(mean(0.12, 0.25) / mean(-0.08, -0.02)))

    attack.lift = lift
    return attack


def _crash_rings(hits: list[dict], beats: list[float], attack) -> list[dict]:
    if len(beats) < 2:
        return []
    beats = np.asarray(beats, float)
    crashes = [h for h in hits if h["label"] in CRASHES]
    out = []
    for h in crashes:
        if h["source"] in USER_SOURCES:
            continue
        earlier = [p for p in crashes if 0.05 < h["t"] - p["t"] < RING_WINDOW]
        if not earlier:
            continue
        frac, period = _beat_frac(beats, h["t"])
        # the first, narrower rule: on the beat one 8th after an off-beat crash, with a much weaker attack
        pushed = [p for p in earlier if 0.3 * period < h["t"] - p["t"] < 0.7 * period and _beat_frac(beats, p["t"])[0] > 0.35]
        after_push = frac <= OFFBEAT and bool(pushed) and attack(h["t"]) < max(attack(p["t"]) for p in pushed) - RING_DROP
        lift = attack.lift(h["t"])
        if lift >= RING_LIFT and not after_push:
            continue
        gap = h["t"] - max(p["t"] for p in earlier)
        out.append({"kind": "crash_ring", "t": round(h["t"], 3), "family": h["family"], "label": h["label"],
                    "level": "high" if after_push or lift < RING_LIFT_SURE else "low", "action": "delete",
                    "note": f"{gap:.2f} 秒前刚打过 crash，这一下之后高频没有被重新抬高（{lift:+.1f} dB），多半是那一下的余音"})
    return out


def _offbeat_hats(hits: list[dict], beats: list[float], attack=None) -> list[dict]:
    if len(beats) < 2:
        return []
    beats = np.asarray(beats, float)
    kicks = np.array(sorted(h["t"] for h in hits if h["family"] == "kick"))
    on_kick = lambda t: len(kicks) > 0 and float(np.min(np.abs(kicks - t))) <= SAME
    metal = [h for h in hits if h["family"] in ("hihat", "cymbal")]
    info = {}
    for h in metal:
        frac, period = _beat_frac(beats, h["t"])
        info[id(h)] = (frac > OFFBEAT, on_kick(h["t"]), period)
    # off-beat hats played without a kick: the groove itself has off-beat hats there
    free = np.array(sorted(h["t"] for h in metal if info[id(h)][0] and not info[id(h)][1]))
    out = []
    for h in metal:
        off, kick, period = info[id(h)]
        if not (off and kick) or h["source"] in USER_SOURCES:
            continue
        ctx = len(free) > 0 and float(np.min(np.abs(free - h["t"]))) < CONTEXT_BEATS * period
        a = attack(h["t"]) if attack else None
        weak = a < WEAK_ATTACK if a is not None else not ctx  # no drum stem: fall back to the isolation split
        out.append({"kind": "offbeat_hat", "t": round(h["t"], 3), "family": h["family"], "label": h["label"],
                    "level": "high" if weak else "low", "action": "delete",
                    "note": f"反拍底鼓处的{'踩镲' if h['family'] == 'hihat' else '镲片'}（置信度 {h['conf']:.2f}"
                            + (f"，高频起音 {a:.0f} dB{'，偏弱' if weak else '，较强，可能是真的切分镲'}" if a is not None else "")
                            + "）" + ("，附近有不带底鼓的反拍镲" if ctx else "，附近反拍没有别的镲")})
    return out


def _toms_envelope(song_dir: Path) -> tuple[np.ndarray, float] | None:
    """Power envelope (dB per TOM_FRAME) of the drumsep toms sub-stem, cached next to the song."""
    stem = next((song_dir / "drumsep").glob("*(toms)*.wav"), None)
    if stem is None:
        return None
    cache = song_dir / "ui_cache" / "toms_env.npy"
    if cache.exists() and cache.stat().st_mtime >= stem.stat().st_mtime:
        return np.load(cache), TOM_FRAME
    y, sr = sf.read(stem, dtype="float32", always_2d=True)
    y = y.mean(1)
    hop = int(sr * TOM_FRAME)
    n = len(y) // hop
    env = 10 * np.log10(np.mean(y[: n * hop].reshape(n, hop) ** 2, axis=1) + 1e-10).astype(np.float32)
    cache.parent.mkdir(exist_ok=True)
    np.save(cache, env)
    return env, TOM_FRAME


def _floor_toms(song_dir: Path, hits: list[dict]) -> list[dict]:
    floor = [h["t"] for h in hits if h["label"] == "tom_low"]
    if len(floor) < TOM_MIN_REF:
        return []
    got = _toms_envelope(song_dir)
    if got is None:
        return []
    env, step = got
    k = max(1, int(round(TOM_WINDOW / step)))

    def level(t: float) -> float:
        a = int(t / step)
        seg = env[a : a + k]
        return float(10 * np.log10(np.mean(10 ** (seg / 10)) + 1e-12)) if len(seg) else -120.0

    ref = float(np.median([level(t) for t in floor]))
    toms = np.array(sorted(h["t"] for h in hits if h["family"] == "tom"))
    out = []
    for h in hits:
        if h["family"] != "kick" or (len(toms) and float(np.min(np.abs(toms - h["t"]))) <= DECIDED):
            continue
        lv = level(h["t"])
        if lv >= ref - TOM_MARGIN:
            out.append({"kind": "floor_tom", "t": round(h["t"], 3), "family": "tom", "label": "tom_low", "level": "high",
                        "action": "add", "note": f"底鼓处嗵鼓子轨有声音（{lv - ref:+.1f} dB，相对本曲落地嗵），但没有识别出嗵鼓"})
    return out


def _model_items(suggestions: list[dict], names: dict[str, str]) -> list[dict]:
    out = []
    for s in suggestions:
        conf = s.get("conf")
        sure = conf is not None and conf >= MODEL_SURE
        out.append({"kind": "model", "t": s["t"], "family": s["family"], "label": s["to"], "from": s["from"],
                    "level": "high" if sure else "low", "action": "relabel",
                    "note": f"本曲模型根据你的样本，把这一下（{names.get(s['from'], s['from'])}）听成 {names.get(s['to'], s['to'])}"
                            + (f"（把握 {conf:.2f}）" if conf is not None else "")})
    return out


def _similar_items(song_dir: Path, hits: list[dict], names: dict[str, str]) -> list[dict]:
    from . import similar

    found = similar.load(song_dir)
    if not found:
        return []
    seed = found["seed"]
    now = {(round(h["t"], 3), h["family"]): h["label"] for h in hits}
    out = []
    for it in found["items"]:
        if now.get((it["t"], it["family"])) != it["from"]:  # changed or gone since the search
            continue
        out.append({"kind": "similar", "t": it["t"], "family": it["family"], "label": it["to"], "from": it["from"],
                    "level": "high", "action": "relabel", "rank": it["rank"],
                    "note": f"和你选的那一下（{seed['t']:.2f} s 的 {names.get(seed['label'], seed['label'])}）第 {it['rank']} 像"})
    return out


def _gap_items(song_dir: Path, hits: list[dict], bars: list[dict], decided: list[dict], names: dict[str, str]) -> list[dict]:
    from . import gaps

    seed = gaps.load(song_dir)
    if not seed:
        return []
    name = names.get(seed["label"], seed["label"])
    return [{"kind": "gap", "t": it["t"], "family": seed["family"], "label": seed["label"], "level": "high",
             "action": "add", "rank": it["rank"],
             "note": f"像你补的那一下（{seed['t']:.2f} s 的 {name}），这里没有识别出{name}（第 {it['rank']} 像）"}
            for it in gaps.items(song_dir, hits, bars, decided)]


def candidates(song_dir: Path, base: Transcription, hits: list[dict], beats: list[float], decided: list[dict],
               model: list[dict] | None = None, names: dict[str, str] | None = None, bars: list[dict] | None = None,
               log: dict | None = None) -> dict:
    """Pending to-confirm items for the revised hits (viewer dicts: t / family / label / conf / source)."""
    checks, tpl_state = _template_checks(song_dir, base)
    by_fam: dict[str, np.ndarray] = {}
    for f in ("kick", "snare"):
        by_fam[f] = np.array(sorted(h["t"] for h in hits if h["family"] == f))
    items = []
    for c in checks:
        near = by_fam[c["family"]]
        d = float(np.min(np.abs(near - c["t"]))) if len(near) else 9.0
        if c["kind"] == "doubt" and d <= DECIDED:
            items.append({"kind": "doubt", "t": c["t"], "family": c["family"], "label": c["family"], "level": "high",
                          "action": "delete", "note": c["note"]})
        elif c["kind"] == "missed" and d > MISSED_NEAR:
            items.append({"kind": "missed", "t": c["t"], "family": c["family"], "label": c["family"], "level": "high",
                          "action": "add", "note": c["note"]})
    try:
        attack = _hf_attack(song_dir)
    except FileNotFoundError:
        attack = None
    items += _offbeat_hats(hits, beats, attack)
    if attack:
        items += _crash_rings(hits, beats, attack)
    items += _model_items(model or [], names or {})
    items += _similar_items(song_dir, hits, names or {})
    items += _floor_toms(song_dir, hits)
    items += _gap_items(song_dir, hits, bars or [], decided, names or {})
    if log is not None:
        from . import samebars
        from .revision import first_bar, load_tempo
        first = first_bar(load_tempo(song_dir), [len(b["beats"]) for b in bars]) if bars else None
        items += samebars.items(hits, bars or [], log, first)

    def is_decided(it: dict) -> bool:
        return any(d["kind"] == it["kind"] and d.get("family") == it["family"] and abs(d["t"] - it["t"]) <= DECIDED
                   for d in decided)

    pending = sorted((it for it in items if not is_decided(it)), key=lambda it: it["t"])
    accepted = sum(1 for d in decided if d.get("accept"))
    return {"items": pending, "templates": tpl_state,
            "decided": {"accepted": accepted, "rejected": len(decided) - accepted}}
