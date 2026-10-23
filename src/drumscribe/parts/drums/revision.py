"""Edit log: every manual change to a song, replayed on top of the original transcription.

work/<song>/edits.json = {"ops": [...], "head": n}. ops[:head] are in effect; undo moves head back, redo
forward, and a new op drops everything after head. The original transcription is never modified:

    revised = replay(original, ops[:head])   (+ song-model suggestions from the taught samples)

Ops (all carry "ts", the wall-clock time they were made, for counting effort):
    {"op": "add",    "t": s, "label": L}                              add a hit the detector missed
    {"op": "delete", "t": s, "family": F, "label": L}                 remove the hit of family F nearest to t (L: its
                                                                      label, recorded for samebars.py)
    {"op": "move",   "t": s, "family": F, "to": s2}                   move it to s2
    {"op": "label",  "t": s, "family": F, "label": L, "teach": bool,  relabel; teach=True also makes it a
     "from": L0}                                                      sample the song model learns from (L0: the
                                                                      label it had, recorded for samebars.py)
    {"op": "batch",  "items": [label / delete ops]}                   several hits changed at once (box-select in the
                                                                      editor): one step to undo
    {"op": "grid",   "scale": 1 | 2 | 0.5, "bar_shift": k,            tempo x2 / half, bar-line shift and beats per
     "meter": n | absent}                                             bar (absent: detected) (absolute state, last
                                                                      one wins; the song's tempo map, tempo.py)
    {"op": "review", "items": [{"kind": K, "t": s, "family": F,       decisions on to-confirm items (review.py),
                                "label": L, "accept": bool,           one op per click / batch:
                                "to": s2}, ...]}                        doubt / offbeat_hat: accept deletes the hit;
                                                                      missed / floor_tom / gap: accept adds L (at "to",
                                                                      the snapped time); model / similar: accept teaches L,
                                                                      reject teaches the hit's own label; same_bar:
                                                                      accept does its "action" (add / delete / relabel,
                                                                      "teach" as the fix it copies); other
                                                                      rejections change nothing but are not listed
                                                                      again
Saving is atomic (temp file + rename) and serialized per song; the version before each save is kept in
edits.json.bak, which load() falls back to if edits.json does not parse. "touched" lists the time of every push /
undo / redo, so effort counts the clicks that undid work too.
The song model never changes labels on its own: its re-classification is returned as suggestions (state "model").
Hits are found by time (+ family) rather than index, so ops survive re-running detection.
"""

import json
import logging
import os
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .events import Hit, Transcription
from .samples import COARSE_OF_LABEL, LEVEL_FAMILIES, current_label, family_of_label, classify, features_at, levels_at

log_ = logging.getLogger(__name__)

MATCH = 0.04
IDLE = 120  # s; a longer pause between two edits counts as a break, not checking time (p99 gap in real logs ~90 s)
BEATS_PER_BAR = 4
ADD_KINDS = {"missed", "floor_tom", "gap"}  # review kinds whose acceptance adds a hit (review.py)
RELABEL_KINDS = {"model", "similar"}  # review kinds that relabel a hit (accept / reject both teach)
SAME_BAR = "same_bar"  # review kind carrying its own action: add / delete / relabel (samebars.py)
BATCH_OPS = ("label", "delete")


def edits_path(song_dir: Path) -> Path:
    return song_dir / "edits.json"


def backup_path(song_dir: Path) -> Path:
    return song_dir / "edits.json.bak"


_locks: dict[Path, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock(song_dir: Path) -> threading.Lock:
    """One lock per song: the server runs requests in a thread pool, and each edit is a read-modify-write."""
    with _locks_guard:
        return _locks.setdefault(Path(song_dir).resolve(), threading.Lock())


def load(song_dir: Path) -> dict:
    p = edits_path(song_dir)
    if not p.exists():
        return {"ops": [], "head": 0}
    try:
        return json.loads(p.read_text())
    except json.JSONDecodeError:
        b = backup_path(song_dir)
        if not b.exists():
            raise
        log_.warning("%s does not parse; using %s", p, b.name)
        return json.loads(b.read_text())


def save(song_dir: Path, log: dict) -> None:
    p = edits_path(song_dir)
    tmp = p.with_name(p.name + ".tmp")
    with open(tmp, "w") as f:
        f.write(json.dumps(log, ensure_ascii=False, indent=1))
        f.flush()
        os.fsync(f.fileno())
    if p.exists():
        try:
            json.loads(p.read_text())
            shutil.copy2(p, backup_path(song_dir))  # only a version that parses replaces the backup
        except json.JSONDecodeError:
            pass
    os.replace(tmp, p)


def _touch(log: dict) -> None:
    log.setdefault("touched", []).append(round(time.time(), 1))


def push(song_dir: Path, op: dict) -> dict:
    """Append an op at head (dropping any redo history)."""
    if op.get("op") not in ("add", "delete", "move", "label", "grid", "review", "batch"):
        raise ValueError(f"unknown op {op.get('op')}")
    if op["op"] == "batch" and (not op.get("items") or any(it.get("op") not in BATCH_OPS for it in op["items"])):
        raise ValueError("batch needs label / delete items")
    for o in [op, *op.get("items", [])]:
        if "label" in o and o["label"] not in COARSE_OF_LABEL:
            raise ValueError(f"unknown label {o['label']}")
    if op["op"] == "review" and not op.get("items"):
        raise ValueError("review without items")
    with _lock(song_dir):
        log = load(song_dir)
        log["ops"] = log["ops"][: log["head"]] + [{**op, "ts": round(time.time(), 1)}]
        log["head"] = len(log["ops"])
        _touch(log)
        save(song_dir, log)
    return log


def undo(song_dir: Path) -> dict:
    with _lock(song_dir):
        log = load(song_dir)
        log["head"] = max(0, log["head"] - 1)
        _touch(log)
        save(song_dir, log)
    return log


def redo(song_dir: Path) -> dict:
    with _lock(song_dir):
        log = load(song_dir)
        log["head"] = min(len(log["ops"]), log["head"] + 1)
        _touch(log)
        save(song_dir, log)
    return log


def active_minutes(log: dict) -> tuple[float, int]:
    """(Minutes spent editing, number of sittings): gaps up to IDLE between consecutive actions count, longer ones
    are breaks. Actions are every op ever made (undone ones were work too) plus undo / redo clicks; logs written
    before "touched" existed only have the ops' times."""
    ts = sorted({o["ts"] for o in log["ops"] if "ts" in o} | set(log.get("touched", [])))
    if len(ts) < 2:
        return 0.0, len(ts)
    gaps = np.diff(ts)
    return round(float(gaps[gaps <= IDLE].sum()) / 60, 1), int(np.sum(gaps > IDLE)) + 1


def _flat(ops: list[dict]) -> list[dict]:
    """A batch counts and replays as its items, in order."""
    return [it for o in ops for it in (o["items"] if o["op"] == "batch" else [o])]


def summary(log: dict) -> dict:
    ops = log["ops"][: log["head"]]
    counts: dict[str, int] = {}
    for o in _flat(ops):
        k = o["op"] if o["op"] != "label" else ("teach" if o.get("teach") else "label")
        counts[k] = counts.get(k, 0) + 1
        for it in o.get("items", []):
            k = "review_accept" if it.get("accept") else "review_reject"
            counts[k] = counts.get(k, 0) + 1
    ts = [o["ts"] for o in ops if "ts" in o]
    minutes, sittings = active_minutes(log)
    return {"head": log["head"], "total": len(log["ops"]), "can_undo": log["head"] > 0,
            "can_redo": log["head"] < len(log["ops"]), "counts": counts,
            "minutes": minutes, "sittings": sittings,  # active editing time, see active_minutes
            "span_minutes": round((max(ts) - min(ts)) / 60, 1) if len(ts) > 1 else 0.0,
            "hits_changed": sum(len(o["items"]) if o["op"] == "review" else o["op"] != "grid" for o in _flat(ops)),
            "last": ops[-1] if ops else None}


# ------------------------------------------------------------------ replay


@dataclass
class Work:
    time: float
    label: str
    velocity: int
    confidence: float
    source: str = "base"  # base | added | moved
    taught: bool = False
    locked: bool = False
    prior: str | None = None  # label before the user first relabelled it (the song model's "current judgement")


def _relabel(w: "Work", label: str, teach: bool) -> None:
    if w.prior is None:
        w.prior = w.label
    w.label = label
    w.locked = True
    w.taught = teach


def _find(items: list[Work], t: float, family: str | None) -> int | None:
    best, bd = None, MATCH
    for i, w in enumerate(items):
        d = abs(w.time - t)
        if d <= bd and (family is None or family_of_label(w.label) == family):
            best, bd = i, d
    return best


def apply_grid(beats: list[float], downbeats: list[float], scale: float, bar_shift: int,
               beats_per_bar: int = BEATS_PER_BAR) -> tuple[list[float], list[float]]:
    """Tempo x2 / half on the tracker beats, and move bar lines by whole beats."""
    if scale == 1 and bar_shift == 0:
        return beats, downbeats
    b = np.asarray(beats, float)
    if scale == 2:
        b = np.sort(np.concatenate([b, (b[:-1] + b[1:]) / 2]))
    elif scale == 0.5:
        # keep the beat parity that carries more of the detected downbeats
        db = np.asarray(downbeats, float)
        hits = [sum(np.min(np.abs(b[p::2] - d)) < 0.05 for d in db) for p in (0, 1)]
        b = b[int(np.argmax(hits))::2]
    idx = [int(np.argmin(np.abs(b - d))) for d in downbeats] or [0]
    phase = int(np.bincount(np.asarray(idx) % beats_per_bar, minlength=beats_per_bar).argmax())
    phase = (phase + bar_shift) % beats_per_bar
    return b.tolist(), b[phase::beats_per_bar].tolist()


def scaled_beats(beats: list[float], downbeats: list[float], scale: float) -> list[float]:
    """The tracker beats after tempo x2 / half (apply_grid without the bar-line part)."""
    return apply_grid(beats, downbeats, scale, 0)[0] if scale != 1 else list(beats)


def meter_of(beats: list[float], downbeats: list[float], grid: dict) -> int:
    """Beats per bar: set by hand ("meter" in the grid op), else detected on the (x2 / half-adjusted) beats."""
    if grid.get("meter"):
        return int(grid["meter"])
    from .quantize import smooth_grid
    from ...core.tempo import detect_meter

    b = scaled_beats(beats, downbeats, grid.get("scale", 1))
    return detect_meter(smooth_grid(b), downbeats) if len(b) > 2 else BEATS_PER_BAR


def apply(song_dir: Path, base: Transcription) -> tuple[Transcription, list[dict], dict]:
    """(revised transcription, per-hit info, state) for the ops in effect; state = grid + stale op count +
    the review decisions in effect."""
    log = load(song_dir)
    items = [Work(h.time, current_label(h), h.velocity, h.confidence) for h in base.hits]
    grid = {"scale": 1, "bar_shift": 0, "meter": None}
    stale = 0
    reviewed: list[dict] = []
    for op in _flat(log["ops"][: log["head"]]):
        kind = op["op"]
        if kind == "grid":
            grid = {"scale": op.get("scale", 1), "bar_shift": op.get("bar_shift", 0), "meter": op.get("meter")}
            continue
        if kind == "review":
            for it in op["items"]:
                reviewed.append(it)
                if it["kind"] == SAME_BAR:
                    if not it.get("accept"):
                        continue
                    if it.get("action") == "add":
                        items.append(Work(it.get("to", it["t"]), it["label"], 90, 1.0, source="added", locked=True))
                        continue
                    i = _find(items, it["t"], it.get("family"))
                    if i is None:
                        stale += 1
                    elif it.get("action") == "delete":
                        items.pop(i)
                    else:
                        _relabel(items[i], it["label"], bool(it.get("teach")))
                    continue
                if it["kind"] in ADD_KINDS:
                    if it.get("accept"):
                        # "to": the flag's time snapped to the onset (the flag's own "t" identifies the decision)
                        items.append(Work(it.get("to", it["t"]), it["label"], 90, 1.0, source="added", locked=True))
                    continue
                if it["kind"] in RELABEL_KINDS:
                    # a song-model suggestion: either way the answer becomes a sample (accept = the suggested label,
                    # reject = the label it has), so every decision teaches the model a positive or a negative
                    i = _find(items, it["t"], it.get("family"))
                    if i is None:
                        stale += 1
                    else:
                        _relabel(items[i], it["label"] if it.get("accept") else items[i].label, True)
                    continue
                if not it.get("accept"):
                    continue
                i = _find(items, it["t"], it.get("family"))
                if i is None:
                    stale += 1
                else:
                    items.pop(i)
            continue
        if kind == "add":
            items.append(Work(op["t"], op["label"], 90, 1.0, source="added", locked=True))
            continue
        i = _find(items, op["t"], op.get("family"))
        if i is None:
            stale += 1
            continue
        if kind == "delete":
            items.pop(i)
        elif kind == "move":
            items[i].time = op["to"]
            items[i].source = "moved" if items[i].source == "base" else items[i].source
        elif kind == "label":
            _relabel(items[i], op["label"], bool(op.get("teach")))
    items.sort(key=lambda w: w.time)

    taught = {i: w.label for i, w in enumerate(items) if w.taught}
    locked = {i for i, w in enumerate(items) if w.locked}
    F = features_at(song_dir, [w.time for w in items]) if taught else None
    # loudness only matters where a taught label differs from its family's others by it (ghost notes)
    L = levels_at(song_dir, [w.time for w in items]) if any(family_of_label(l) in LEVEL_FAMILIES for l in taught.values()) else None
    cls = classify([w.label for w in items], F, taught, locked, prior=[w.prior or w.label for w in items], levels=L) if taught else \
        [{"label": w.label, "conf": None, "source": "base"} for w in items]

    # the song model only suggests (review.py lists the suggestions); labels change when the user accepts one
    suggestions, info, hits = [], [], []
    for w, c in zip(items, cls):
        if c["source"] == "model" and c["label"] != w.label:
            suggestions.append({"t": round(w.time, 3), "family": family_of_label(w.label), "from": w.label,
                                "to": c["label"], "conf": c["conf"]})
        source = ("taught" if w.taught else "set") if w.locked and w.source != "added" else \
                 "added" if w.source == "added" else w.source
        info.append({"label": w.label, "conf": c["conf"], "source": source})
        hits.append(Hit(time=w.time, inst=COARSE_OF_LABEL[w.label], velocity=min(w.velocity, 40) if w.label == "snare_ghost" else w.velocity,
                        confidence=w.confidence, fine=w.label))
    bpb = meter_of(base.beats, base.downbeats, grid)
    beats, downbeats = apply_grid(base.beats, base.downbeats, grid["scale"], grid["bar_shift"], bpb)
    revised = Transcription(base.audio, hits, beats, downbeats)
    return revised, info, {**grid, "beats_per_bar": bpb, "stale_ops": stale, "reviewed": reviewed, "model": suggestions}
