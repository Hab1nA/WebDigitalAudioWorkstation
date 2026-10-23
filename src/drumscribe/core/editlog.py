"""The song's edit log: every manual change, in order, with undo / redo. Shared by the whole song: the tempo map's
"grid" op lives here, parts add their own ops (parts/drums/revision.py: add / delete / move / label / batch /
review) by registering a check for them. One log, one undo history for the song, like a DAW's.

work/<song>/edits.json = {"ops": [...], "head": n, "touched": [...]}. ops[:head] are in effect; undo moves head
back, redo forward, and a new op drops everything after head. All ops carry "ts", the wall-clock time they were made.

    {"op": "grid", "scale": 1 | 2 | 0.5, "bar_shift": k,     tempo x2 / half, bar-line shift and beats per bar (absent:
     "meter": n | absent}                                    detected); absolute state, the last one in effect wins

Saving is atomic (temp file + rename) and serialized per song; the version before each save is kept in
edits.json.bak, which load() falls back to if edits.json does not parse. "touched" lists the time of every push /
undo / redo, so effort counts the clicks that undid work too.
"""

import json
import logging
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Callable

import numpy as np

log_ = logging.getLogger(__name__)

IDLE = 120  # s; a longer pause between two edits counts as a break, not checking time (p99 gap in real logs ~90 s)
BEATS_PER_BAR = 4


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


# op kind -> check (raises ValueError): this module's "grid"; parts register theirs (parts/drums/revision.py)
VALIDATORS: dict[str, Callable[[dict], None]] = {}


def register_op(kind: str, validate: Callable[[dict], None]) -> None:
    VALIDATORS[kind] = validate


def _validate_grid(op: dict) -> None:
    if op.get("scale", 1) not in (1, 2, 0.5):
        raise ValueError("scale must be 1, 2 or 0.5")
    if op.get("meter") is not None and not 2 <= int(op["meter"]) <= 7:
        raise ValueError("meter must be 2-7 beats per bar")


register_op("grid", _validate_grid)


def push(song_dir: Path, op: dict) -> dict:
    """Append an op at head (dropping any redo history)."""
    if op.get("op") not in VALIDATORS:
        raise ValueError(f"unknown op {op.get('op')}")
    VALIDATORS[op["op"]](op)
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
    from .grid import smooth_grid
    from .tempo import detect_meter

    b = scaled_beats(beats, downbeats, grid.get("scale", 1))
    return detect_meter(smooth_grid(b), downbeats) if len(b) > 2 else BEATS_PER_BAR


def grid_state(log: dict) -> dict:
    """The tempo-map edits in effect: the last "grid" op before head (batches never contain one)."""
    grid = {"scale": 1, "bar_shift": 0, "meter": None}
    for op in log["ops"][: log["head"]]:
        if op["op"] == "grid":
            grid = {"scale": op.get("scale", 1), "bar_shift": op.get("bar_shift", 0), "meter": op.get("meter")}
    return grid
