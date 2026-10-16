"""To-confirm list: places where the transcription is probably wrong, for the user to audition and accept / reject.

Kinds (each suggests one edit; nothing is applied until the user accepts it):
    doubt        kick / snare hit where its song template is (almost) silent    -> delete it
    missed       strong kick / snare template hit with no hit there             -> add it
    offbeat_hat  hi-hat / cymbal on an off-beat kick (ADTOF's co-occurrence     -> delete it
                 false positive), "high" when no off-beat hat without a kick
                 is within 2 beats, else "low"

Calibration: doubt flags were real false positives 73-94% of the time and missed flags real misses ~80%
(docs/stage3-exemplars.md). Off-beat kick hats on the 9 benchmark songs: 47% real false positives overall,
59% "high" vs 41% "low" (experiments/review/offbeat_hats.py) -- so they are suggestions to audition, never
applied by default.

Candidates are computed on the revised transcription every time, so hits the user already edited drop out
by themselves; decisions are "review" ops in the edit log (revision.py), and a rejected candidate is not
listed again.
"""

from pathlib import Path

import numpy as np

from . import templates as tpl
from .events import Transcription

KINDS = ("doubt", "missed", "offbeat_hat")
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


def _offbeat_hats(hits: list[dict], beats: list[float]) -> list[dict]:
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
        out.append({"kind": "offbeat_hat", "t": round(h["t"], 3), "family": h["family"], "label": h["label"],
                    "level": "low" if ctx else "high", "action": "delete",
                    "note": f"反拍底鼓处的{'踩镲' if h['family'] == 'hihat' else '镲片'}（置信度 {h['conf']:.2f}）"
                            + ("，附近有不带底鼓的反拍镲" if ctx else "，附近反拍没有别的镲")})
    return out


def candidates(song_dir: Path, base: Transcription, hits: list[dict], beats: list[float], decided: list[dict]) -> dict:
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
    items += _offbeat_hats(hits, beats)

    def is_decided(it: dict) -> bool:
        return any(d["kind"] == it["kind"] and d.get("family") == it["family"] and abs(d["t"] - it["t"]) <= DECIDED
                   for d in decided)

    pending = sorted((it for it in items if not is_decided(it)), key=lambda it: it["t"])
    accepted = sum(1 for d in decided if d.get("accept"))
    return {"items": pending, "templates": tpl_state,
            "decided": {"accepted": accepted, "rejected": len(decided) - accepted}}
