"""The song's edit log: every manual change, in order, with undo / redo, like a DAW's (one undo history per song).

Two logs, one history:
- the tempo log (tempo_edits.json): the song's own ops, shared by every version of the score: the tempo map's "grid"
  and the section markers ("marker")
- the part log of the active version: the drum part's ops (parts/drums/revision.py: add / delete / move / label /
  batch / review; parts register their op kinds with register_op). Versions (versions.json): named copies of the
  part log that can each be edited on their own (a full transcription, a simplified one for practice …); the main
  version's log is edits.json, the others' versions/<id>.json. Each version also has a base, what its ops are
  replayed on: {"kind": "transcription"} (the detector's; the main version's always, and the default for entries
  written before bases existed) or {"kind": "import", "dir": "imports/<id>"} (notes imported from a MIDI / MuseScore
  file). A version made from another keeps its base.

A log = {"ops": [...], "head": n, "touched": [...]}: ops[:head] are in effect. Undo steps back the more recent of the
two logs' last ops (by "ts", the wall-clock time an op was made), redo the earlier of their next ones, and a new op
drops the redo history of both: exactly one undo stack across the two files.

    {"op": "grid", "scale": 1 | 2 | 0.5, "bar_shift": k,     tempo x2 / half, bar-line shift and beats per bar (absent:
     "meter": n | absent}                                    detected); absolute state, the last one in effect wins
    {"op": "marker", "t": s, "name": "A" | null}             a section (rehearsal mark) starting at the bar line
                                                             nearest t: set or rename it, null removes it. Kept as a
                                                             time, so it stays on its bar through grid edits
    {"op": "barnum", "first": n | null}                      the number of the song's first bar (null: the default,
                                                             0 for a pickup, else 1); absolute, the last one wins.
                                                             Every bar number shown or exported follows it (first_bar)
    {"op": "start", "t": s | null}                           where an outside start signal (ui/room.py's cue) starts
                                                             the song: the bar line nearest t, after the count-in; null:
                                                             the default, the bar numbered 1. Kept as a time, as markers

Songs from before versions kept everything in edits.json: reading splits it in memory (nothing is written by
looking at a song); the first change writes the two logs, after copying edits.json to edits.json.pre-versions.
Saving is atomic (temp file + rename) and serialized per song; the version before each save is kept in <log>.bak,
which reading falls back to if a log does not parse. "touched" (in the part log) lists the time of every push /
undo / redo.
"""

import json
import logging
import os
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

import numpy as np

log_ = logging.getLogger(__name__)

IDLE = 120  # s; a longer pause between two edits counts as a break, not checking time (p99 gap in real logs ~90 s)
BEATS_PER_BAR = 4


TEMPO_EDITS = "tempo_edits.json"
VERSIONS_JSON = "versions.json"
MAIN = "main"
MAIN_NAME = "主版本"
TRANSCRIPTION = {"kind": "transcription"}


# ------------------------------------------------------------------ versions


def versions(song_dir: Path) -> dict:
    """{"active": id, "versions": [{"id", "name", "created", "from"}]}; a song without versions.json has the main one."""
    p = song_dir / VERSIONS_JSON
    try:
        d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except ValueError:
        d = None
    if not d or not d.get("versions"):
        d = {"active": MAIN, "versions": [{"id": MAIN, "name": MAIN_NAME, "created": None, "from": None}]}
    if not any(v["id"] == d.get("active") for v in d["versions"]):
        d["active"] = MAIN
    for v in d["versions"]:
        v.setdefault("base", TRANSCRIPTION)
    return d


def version_base(song_dir: Path, version: str | None = None) -> dict:
    """What a version's ops are replayed on (default: the active version's); see the module docstring."""
    d = versions(song_dir)
    v = version or d["active"]
    return next((x["base"] for x in d["versions"] if x["id"] == v), TRANSCRIPTION)


def _write_json(p: Path, d: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(d, ensure_ascii=False, indent=1))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)


def edits_path(song_dir: Path, version: str | None = None) -> Path:
    """The part log of a version (default: the active one)."""
    v = version or versions(song_dir)["active"]
    return song_dir / "edits.json" if v == MAIN else song_dir / "versions" / f"{v}.json"


def tempo_path(song_dir: Path) -> Path:
    return song_dir / TEMPO_EDITS


def backup_path(song_dir: Path) -> Path:
    return song_dir / "edits.json.bak"


_locks: dict[Path, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock(song_dir: Path) -> threading.Lock:
    """One lock per song: the server runs requests in a thread pool, and each edit is a read-modify-write."""
    with _locks_guard:
        return _locks.setdefault(Path(song_dir).resolve(), threading.Lock())


def _read(p: Path) -> dict:
    if not p.exists():
        return {"ops": [], "head": 0}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        b = p.with_name(p.name + ".bak")
        if not b.exists():
            raise
        log_.warning("%s does not parse; using %s", p, b.name)
        return json.loads(b.read_text(encoding="utf-8"))


def _write(p: Path, log: dict) -> None:
    """Atomic save; the previous version (if it parses) is kept as <name>.bak."""
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(log, ensure_ascii=False, indent=1))
        f.flush()
        os.fsync(f.fileno())
    if p.exists():
        try:
            json.loads(p.read_text(encoding="utf-8"))
            shutil.copy2(p, p.with_name(p.name + ".bak"))  # only a version that parses replaces the backup
        except json.JSONDecodeError:
            pass
    os.replace(tmp, p)


def _split(log: dict) -> tuple[dict, dict]:
    """A log from before versions (grid ops among the part's ops) -> (part log, tempo log), heads kept in place."""
    ops, head = log["ops"], log["head"]
    part = [o for o in ops if o["op"] != "grid"]
    grid = [o for o in ops if o["op"] == "grid"]
    return ({**log, "ops": part, "head": sum(o["op"] != "grid" for o in ops[:head])},
            {"ops": grid, "head": sum(o["op"] == "grid" for o in ops[:head])})


def _legacy(song_dir: Path) -> bool:
    return not tempo_path(song_dir).exists() and (song_dir / "edits.json").exists()


def load(song_dir: Path, version: str | None = None) -> dict:
    """The part log of a version (default: the active one)."""
    v = version or versions(song_dir)["active"]
    if v == MAIN and _legacy(song_dir):
        return _split(_read(song_dir / "edits.json"))[0]
    return _read(edits_path(song_dir, v))


def load_tempo(song_dir: Path) -> dict:
    """The tempo log (shared by all versions)."""
    if _legacy(song_dir):
        return _split(_read(song_dir / "edits.json"))[1]
    return _read(tempo_path(song_dir))


def save(song_dir: Path, log: dict, version: str | None = None) -> None:
    """Write a part log (active version by default)."""
    with _lock(song_dir):
        _migrate(song_dir)
        _write(edits_path(song_dir, version), log)


def _migrate(song_dir: Path) -> None:
    """Under the song's lock, before the first write: split a log from before versions into the two files."""
    if not _legacy(song_dir):
        return
    old = song_dir / "edits.json"
    shutil.copy2(old, song_dir / "edits.json.pre-versions")
    part, tempo = _split(_read(old))
    _write(tempo_path(song_dir), tempo)
    _write(old, part)


def _touch(log: dict) -> None:
    log.setdefault("touched", []).append(round(time.time(), 1))


# op kind -> check (raises ValueError): this module's "grid" and "marker"; parts register theirs (parts/drums/revision.py)
VALIDATORS: dict[str, Callable[[dict], None]] = {}


def register_op(kind: str, validate: Callable[[dict], None]) -> None:
    VALIDATORS[kind] = validate


def _validate_grid(op: dict) -> None:
    if op.get("scale", 1) not in (1, 2, 0.5):
        raise ValueError("scale must be 1, 2 or 0.5")
    if op.get("meter") is not None and not 2 <= int(op["meter"]) <= 7:
        raise ValueError("每小节 2–7 拍")


register_op("grid", _validate_grid)

def _validate_barnum(op: dict) -> None:
    first = op.get("first")
    if first is not None and (not isinstance(first, int) or isinstance(first, bool) or not -99 <= first <= 99):
        raise ValueError("第一小节的编号要是 -99 到 99 的整数")


register_op("barnum", _validate_barnum)


def _validate_start(op: dict) -> None:
    t = op.get("t")
    if t is not None and (not isinstance(t, (int, float)) or isinstance(t, bool) or not -60 <= t <= 36000):
        raise ValueError("启动位置要是歌里的一个时间")


register_op("start", _validate_start)

TEMPO_OPS = ("grid", "marker", "barnum", "start")  # the song's ops, in the tempo log; the rest are the active version's
MARKER_NAME_MAX = 16


def _validate_marker(op: dict) -> None:
    if not isinstance(op.get("t"), (int, float)):
        raise ValueError("marker needs t")
    name = op.get("name")
    if name is not None and (not isinstance(name, str) or not name.strip() or len(name) > MARKER_NAME_MAX):
        raise ValueError(f"段落名要 1–{MARKER_NAME_MAX} 个字")


register_op("marker", _validate_marker)


def _both(song_dir: Path) -> tuple[dict, dict, Path, Path]:
    return load(song_dir), load_tempo(song_dir), edits_path(song_dir), tempo_path(song_dir)


def push(song_dir: Path, op: dict) -> dict:
    """Append an op at head of its log (TEMPO_OPS: the tempo log; else the active version's), dropping the redo
    history of both. Returns the part log."""
    if op.get("op") not in VALIDATORS:
        raise ValueError(f"unknown op {op.get('op')}")
    VALIDATORS[op["op"]](op)
    with _lock(song_dir):
        _migrate(song_dir)
        part, tempo, pp, tp = _both(song_dir)
        for log in (part, tempo):
            log["ops"] = log["ops"][: log["head"]]
        target = tempo if op["op"] in TEMPO_OPS else part
        target["ops"].append({**op, "ts": round(time.time(), 3)})  # ms: undo / redo order the two logs by it
        target["head"] = len(target["ops"])
        _touch(part)
        _write(pp, part)
        _write(tp, tempo)
    return part


def _ts(op: dict) -> float:
    return op.get("ts", 0.0)


def undo(song_dir: Path) -> dict:
    """Step back the most recent op in effect of the two logs."""
    with _lock(song_dir):
        _migrate(song_dir)
        part, tempo, pp, tp = _both(song_dir)
        live = [log for log in (part, tempo) if log["head"] > 0]
        if live:
            log = max(live, key=lambda l: _ts(l["ops"][l["head"] - 1]))
            log["head"] -= 1
        _touch(part)
        _write(pp, part)
        _write(tp, tempo)
    return part


def redo(song_dir: Path) -> dict:
    """Redo the earliest undone op of the two logs (undo took them latest first)."""
    with _lock(song_dir):
        _migrate(song_dir)
        part, tempo, pp, tp = _both(song_dir)
        undone = [log for log in (part, tempo) if log["head"] < len(log["ops"])]
        if undone:
            log = min(undone, key=lambda l: _ts(l["ops"][l["head"]]))
            log["head"] += 1
        _touch(part)
        _write(pp, part)
        _write(tp, tempo)
    return part


def check_version_name(song_dir: Path, name: str) -> str:
    """The name cleaned up; ValueError when it is empty or taken."""
    name = " ".join(name.split())[:60]
    if not name:
        raise ValueError("版本需要一个名字")
    if any(v["name"] == name for v in versions(song_dir)["versions"]):
        raise ValueError(f"已经有叫「{name}」的版本了")
    return name


def create_version(song_dir: Path, name: str, base: dict | None = None) -> str:
    """A new version: a copy of the active version's ops in effect (its undo history starts empty) on the same
    base, or, given a base, that base with no ops (an imported file). It becomes active. Returns its id."""
    with _lock(song_dir):
        name = check_version_name(song_dir, name)
        _migrate(song_dir)
        d = versions(song_dir)
        vid = uuid.uuid4().hex[:6]
        if base is None:
            part = load(song_dir)
            base = next(v["base"] for v in d["versions"] if v["id"] == d["active"])
            log = {"ops": part["ops"][: part["head"]], "head": part["head"], "touched": []}
        else:
            log = {"ops": [], "head": 0, "touched": []}
        _write(edits_path(song_dir, vid), log)
        d["versions"].append({"id": vid, "name": name, "created": round(time.time(), 1), "from": d["active"],
                              "base": base})
        d["active"] = vid
        _write_json(song_dir / VERSIONS_JSON, d)
    return vid


def switch_version(song_dir: Path, vid: str) -> None:
    with _lock(song_dir):
        d = versions(song_dir)
        if not any(v["id"] == vid for v in d["versions"]):
            raise ValueError("没有这个版本")
        d["active"] = vid
        _write_json(song_dir / VERSIONS_JSON, d)


def rename_version(song_dir: Path, vid: str, name: str) -> None:
    name = " ".join(name.split())[:60]
    if not name:
        raise ValueError("版本需要一个名字")
    with _lock(song_dir):
        d = versions(song_dir)
        if any(v["name"] == name and v["id"] != vid for v in d["versions"]):
            raise ValueError(f"已经有叫「{name}」的版本了")
        for v in d["versions"]:
            if v["id"] == vid:
                v["name"] = name
                break
        else:
            raise ValueError("没有这个版本")
        _write_json(song_dir / VERSIONS_JSON, d)


def delete_version(song_dir: Path, vid: str) -> None:
    """Move a version's log to versions/_deleted/ (recoverable); the main version stays. The active one -> main."""
    if vid == MAIN:
        raise ValueError("主版本不能删除")
    with _lock(song_dir):
        d = versions(song_dir)
        if not any(v["id"] == vid for v in d["versions"]):
            raise ValueError("没有这个版本")
        p = edits_path(song_dir, vid)
        dest = song_dir / "versions" / "_deleted" / f"{vid}@{time.strftime('%Y%m%d-%H%M%S')}.json"
        for src, to in ((p, dest), (p.with_name(p.name + ".bak"), dest.with_name(dest.name + ".bak"))):
            if src.exists():
                to.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(to))
        d["versions"] = [v for v in d["versions"] if v["id"] != vid]
        if d["active"] == vid:
            d["active"] = MAIN
        _write_json(song_dir / VERSIONS_JSON, d)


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


def song_summary(song_dir: Path) -> dict:
    """summary() of the active version's log, with undo / redo and the op count over both logs (one history)."""
    part, tempo = load(song_dir), load_tempo(song_dir)
    s = summary(part)
    s["head"] += tempo["head"]
    s["can_undo"] = s["can_undo"] or tempo["head"] > 0
    s["can_redo"] = s["can_redo"] or tempo["head"] < len(tempo["ops"])
    return s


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


def markers(log: dict, bar_starts: list[float]) -> dict[int, str]:
    """The sections in effect: {bar index: name}. Each marker op lands on the bar (of `bar_starts`) whose start is
    nearest its time, within half that bar; later ops on the same bar win."""
    starts = np.asarray(bar_starts, float)
    out: dict[int, str] = {}
    if len(starts) == 0:
        return out
    for op in log["ops"][: log["head"]]:
        if op["op"] != "marker":
            continue
        i = int(np.argmin(np.abs(starts - op["t"])))
        span = starts[i + 1] - starts[i] if i + 1 < len(starts) else starts[i] - starts[i - 1] if i else np.inf
        if abs(starts[i] - op["t"]) > span / 2:
            continue  # outside these bars (e.g. after the last drum bar of a score)
        if op.get("name"):
            out[i] = op["name"]
        else:
            out.pop(i, None)
    return dict(sorted(out.items()))


def barnum_state(log: dict) -> int | None:
    """The first bar's number set by hand (the last "barnum" op in effect), or None for the default."""
    first = None
    for op in log["ops"][: log["head"]]:
        if op["op"] == "barnum":
            first = op.get("first")
    return first


def start_state(log: dict) -> float | None:
    """Where an outside start signal starts the song, set by hand (the last "start" op in effect), or None."""
    t = None
    for op in log["ops"][: log["head"]]:
        if op["op"] == "start":
            t = op.get("t")
    return t


def start_bar(log: dict, bar_starts: list[float], first: int) -> int:
    """Index (into the song's bars) of the bar an outside start signal starts on: the bar line nearest the time set by
    hand, else the bar numbered 1 (first: the number of bars[0])."""
    if not bar_starts:
        return 0
    t = start_state(log)
    if t is None:
        return min(max(1 - first, 0), len(bar_starts) - 1)
    return int(np.argmin(np.abs(np.asarray(bar_starts) - t)))


def first_bar(log: dict, bar_beats: list[int]) -> int:
    """The number of the song's first bar: set by hand ("barnum"), else 0 when that bar is a pickup (shorter than
    the longest bar) and 1 otherwise, as printed scores number them. bar_beats: the beats in each bar."""
    first = barnum_state(log)
    if first is not None:
        return first
    return 0 if len(bar_beats) > 1 and bar_beats[0] < max(bar_beats) else 1


def grid_state(log: dict) -> dict:
    """The tempo-map edits in effect: the last "grid" op before head (batches never contain one)."""
    grid = {"scale": 1, "bar_shift": 0, "meter": None}
    for op in log["ops"][: log["head"]]:
        if op["op"] == "grid":
            grid = {"scale": op.get("scale", 1), "bar_shift": op.get("bar_shift", 0), "meter": op.get("meter")}
    return grid
