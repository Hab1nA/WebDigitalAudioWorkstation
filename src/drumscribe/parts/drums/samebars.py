"""Same fix in similar bars ("相似小节"): after the user adds, deletes or relabels a hit, the same change is offered in
the bars that look like the edited one, as to-confirm items (review.py kind "same_bar"). Nothing is changed unless
the user accepts; an intentional variation (a fill, a pushed crash) stays as it is when the user rejects it.

A bar's pattern = set of (position, label) of its hits, 12 positions per beat (16ths and triplets), labels kept
coarse plus open / closed hat and ride / crash. The fix comes from the last add / delete / relabel (or batch of
them) in the edit log; a bar is offered the same fix where it is possible there (add: no such stroke at that
position; delete / relabel: that label at that position) and its pattern is at least LOW similar to the edited
bar's pattern before the edit (Jaccard, the fixed stroke left out); "high" from HIGH.

On the 9 benchmark songs (experiments/recommend/similar_bars.py, docs/recommend.md) the same fix was right in
85-94% of the bars at >= 0.85 similarity and 83-92% at 0.70-0.85; going through a whole song bar by bar,
accepting the right offers would have done 10% of all fixes at >= 0.85 (offers right 81% of the time), 19% at >= 0.7
(68%).
"""

from pathlib import Path

from .samples import family_of_label

PER_BEAT = 12
HIGH, LOW = 0.85, 0.7
MAX_ITEMS = 40
SIMPLE = {"kick": "kick", "snare": "snare", "cross_stick": "xstick", "snare_ghost": "ghost", "hh_closed": "hh_c", "hh_pedal": "hh_c",
          "hh_open": "hh_o", "tom_high": "tom", "tom_mid": "tom", "tom_low": "tom", "crash": "crash", "crash2": "crash",
          "china": "crash", "splash": "crash", "ride": "ride", "ride_bell": "ride"}
EDIT_OPS = ("add", "delete", "label")


def simple(label: str) -> str:
    return SIMPLE.get(label, label)


def last_fixes(log: dict) -> list[dict]:
    """The add / delete / label ops of the last such step in effect (a batch counts as one step)."""
    for op in reversed(log["ops"][: log["head"]]):
        if op["op"] in EDIT_OPS:
            return [op]
        if op["op"] == "batch":  # the editor's paste / move / arrow batches ("at_once") are not fixes to repeat
            return [] if op.get("at_once") else [it for it in op["items"] if it["op"] in EDIT_OPS]
    return []


def locate(bars: list[dict], t: float) -> tuple[int, int] | None:
    """(bar index, position) of time t, or None outside the bars."""
    for b, bar in enumerate(bars):
        if bar["start"] - 0.03 <= t < bar["end"] - 0.03 or (b == len(bars) - 1 and t < bar["end"] + 0.03):
            beats = bar["beats"] + [bar["end"]]
            j = max(0, min(len(bar["beats"]) - 1, sum(1 for x in bar["beats"] if x <= t + 0.03) - 1))
            p = j * PER_BEAT + round((t - beats[j]) / (beats[j + 1] - beats[j]) * PER_BEAT)
            if p >= len(bar["beats"]) * PER_BEAT:
                return (b + 1, 0) if b + 1 < len(bars) else None
            return b, max(0, p)
    return None


def time_at(bar: dict, p: int) -> float:
    beats = bar["beats"] + [bar["end"]]
    j, k = divmod(p, PER_BEAT)
    j = min(j, len(bar["beats"]) - 1)
    return beats[j] + k / PER_BEAT * (beats[j + 1] - beats[j])


def items(hits: list[dict], bars: list[dict], log: dict, first: int | None = None) -> list[dict]:
    """Offers of the last fix in the bars that look like the edited one, most similar first. first: the number of
    bars[0] (the song's numbering, core/editlog.py first_bar)."""
    if not bars:
        return []
    fixes = last_fixes(log)
    if not fixes:
        return []
    where: dict[tuple[int, int], list[dict]] = {}
    patterns = [set() for _ in bars]
    for h in hits:
        loc = locate(bars, h["t"])
        if loc is None:
            continue
        where.setdefault(loc, []).append(h)
        patterns[loc[0]].add((loc[1], simple(h["label"])))
    out = []
    # bar numbers as the song shows them (ui/static/core/timeline.js barNo); without the song's: a partial first bar
    # is the pickup, bar 0
    if first is None:
        first = 0 if len(bars) > 1 and len(bars[0]["beats"]) < max(len(b["beats"]) for b in bars) else 1
    for fx in fixes:
        loc = locate(bars, fx["t"])
        if loc is None:
            continue
        x, p = loc
        before = set(patterns[x])
        if fx["op"] == "add":
            kind, a, b = "add", None, fx["label"]
            before.discard((p, simple(b)))
        elif fx["op"] == "delete":
            if not fx.get("label"):  # logs written before deletes recorded the label
                continue
            kind, a, b = "delete", fx["label"], None
            before.add((p, simple(a)))
        else:
            if not fx.get("from") or fx["from"] == fx["label"]:
                continue
            kind, a, b = "relabel", fx["from"], fx["label"]
            before.discard((p, simple(b)))
            before.add((p, simple(a)))
        note = {(p, simple(a))} if a else set()
        px = before - note
        for y in range(len(bars)):
            if y == x:
                continue
            here = where.get((y, p), [])
            if kind == "add":
                if any(simple(h["label"]) == simple(b) for h in here):
                    continue
                target = None
            else:
                target = next((h for h in here if h["label"] == a), None)
                if target is None:
                    continue
            py = patterns[y] - note
            sim = len(px & py) / max(1, len(px | py))
            if sim < LOW:
                continue
            label = b if kind != "delete" else a
            item = {"kind": "same_bar", "t": round(target["t"] if target else time_at(bars[y], p), 3),
                    "family": target["family"] if target else family_of_label(label), "label": label, "action": kind,
                    "level": "high" if sim >= HIGH else "low", "sim": round(sim, 2), "bar_from": x + first,
                    "note": f"和第 {x + first} 小节刚才的改法一样（两小节相似度 {sim:.2f}）"}
            if kind == "relabel":
                item["from"] = a
                item["teach"] = bool(fx.get("teach"))
            out.append(item)
    out.sort(key=lambda it: -it["sim"])
    return out[:MAX_ITEMS]
