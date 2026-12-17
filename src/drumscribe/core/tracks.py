"""The song's tracks, as a DAW has them: each a line of music for one instrument, shown as notes in the arrange view
and as a score. Audio (the mix, the separated stems) is on tracks of its own and tied to none of these: two guitar
tracks beside one guitar stem is fine.

A track has versions, one of them active, each a different content for the same line:
- the drum track ("drums", always there): the detector's notes or imported ones, each with its own edit log
  (core/editlog.py keeps them, versions.json; parts/drums edits and engraves them)
- a score track: each version is one part of a score source (core/sources.py), shown as it was written. Its notes
  are read from the score and cannot be edited here

    work/<song>/tracks.json = {"tracks": [{"id", "kind", "name", "active", "versions": [{"id", "source", "part"}]}],
                               "hidden": ["<source>-<part>", ...]}

Without the file, and for every part of a source no track holds yet, a part is a track of its own (id
"<source>-<part>", named after the part, its instrument guessed from the name): importing a score gives its tracks at
once. The file is written when something is changed by hand: a track renamed, its instrument set, another part made
a version of it, a track removed ("hidden": its part stays in the source, on no track).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import sources

TRACKS_JSON = "tracks.json"
DRUMS = "drums"
KINDS = ("drums", "bass", "guitar", "keys", "vocals", "other")  # the instrument a track is for
KIND_NAME = {"drums": "鼓", "bass": "贝斯", "guitar": "吉他", "keys": "键盘", "vocals": "人声", "other": "其他"}
NAME_MAX = 40
_GUESS = (("bass", r"bass|贝斯|ベース"), ("drums", r"drum|perc|鼓|ドラム"), ("guitar", r"guitar|gtr|吉他|ギター"),
          ("keys", r"piano|key|organ|synth|rhodes|键盘|钢琴|ピアノ|キーボード"), ("vocals", r"vocal|voice|vox|sing|人声|主唱|ボーカル"))


def guess_kind(name: str) -> str:
    """The instrument a part is for, from its name ("Electric Bass (finger)" -> bass)."""
    for kind, pattern in _GUESS:
        if re.search(pattern, name or "", re.I):
            return kind
    return "other"


def _path(d: Path) -> Path:
    return d / TRACKS_JSON


def _stored(d: Path) -> dict:
    try:
        s = json.loads(_path(d).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        s = {}
    return {"tracks": s.get("tracks") or [], "hidden": s.get("hidden") or []}


def _save(d: Path, tracks: list[dict], hidden: list[str]) -> None:
    keep = [{k: t[k] for k in ("id", "kind", "name", "active")} |
            {"versions": [{k: v[k] for k in ("id", "source", "part")} for v in t["versions"]]}
            for t in tracks if t["id"] != DRUMS]
    tmp = _path(d).with_name(TRACKS_JSON + ".tmp")
    tmp.write_text(json.dumps({"tracks": keep, "hidden": sorted(set(hidden))}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_path(d))


def mtime(d: Path) -> float:
    p = _path(d)
    return p.stat().st_mtime if p.exists() else 0.0


def score_tracks(d: Path, srcs: list[dict] | None = None) -> list[dict]:
    """The song's score tracks: {"id", "kind", "name", "active", "versions": [{"id", "name", "source", "part",
    "part_name"}]}. A version whose source was removed is gone; a track left without any is too."""
    srcs = sources.sources(d) if srcs is None else srcs
    parts = {(m["id"], p["id"]): (m, p) for m in srcs for p in m["parts"]}
    stored = _stored(d)
    out, held = [], set()
    for t in stored["tracks"]:
        versions = []
        for v in t.get("versions", []):
            key = (v.get("source"), v.get("part"))
            if key in parts and key not in held:
                held.add(key)
                m, p = parts[key]
                versions.append({"id": v["id"], "name": m["label"], "source": m["id"], "part": p["id"],
                                 "part_name": p["name"]})
        if not versions:
            continue
        active = t.get("active") if any(v["id"] == t.get("active") for v in versions) else versions[0]["id"]
        out.append({"id": t["id"], "kind": t.get("kind") if t.get("kind") in KINDS else "other",
                    "name": t.get("name") or versions[0]["part_name"], "active": active, "versions": versions})
    for (sid, pid), (m, p) in parts.items():
        key = f"{sid}-{pid}"
        if (sid, pid) in held or key in stored["hidden"]:
            continue
        out.append({"id": key, "kind": guess_kind(p["name"]), "name": p["name"], "active": key,
                    "versions": [{"id": key, "name": m["label"], "source": sid, "part": pid, "part_name": p["name"]}]})
    return out


def active_version(track: dict) -> dict:
    return next(v for v in track["versions"] if v["id"] == track["active"])


def _change(d: Path, tid: str):
    """(tracks, hidden, the track `tid`) to change and _save. KeyError: no such track."""
    tracks = score_tracks(d)
    t = next((t for t in tracks if t["id"] == tid), None)
    if t is None:
        raise KeyError(tid)
    return tracks, _stored(d)["hidden"], t


def update(d: Path, tid: str, name: str | None = None, kind: str | None = None, active: str | None = None) -> None:
    """Rename a score track, say which instrument it is for, or pick its version."""
    tracks, hidden, t = _change(d, tid)
    if name is not None:
        name = " ".join(name.split())[:NAME_MAX]
        if not name:
            raise ValueError("名字不能是空的")
        t["name"] = name
    if kind is not None:
        if kind not in KINDS:  # "drums" too: a drum part of an imported score is a score track like any other
            raise ValueError("没有这种乐器")
        t["kind"] = kind
    if active is not None:
        if not any(v["id"] == active for v in t["versions"]):
            raise ValueError("这条轨道没有这个版本")
        t["active"] = active
    _save(d, tracks, hidden)


def attach(d: Path, tid: str, version: str, to: str) -> None:
    """Move a version of track `tid` to track `to`, as one more version of it (two transcriptions of the same bass
    line are one track with two versions). A track left empty is gone."""
    tracks, hidden, t = _change(d, tid)
    target = next((x for x in tracks if x["id"] == to), None)
    v = next((v for v in t["versions"] if v["id"] == version), None)
    if target is None or v is None or target is t:
        raise ValueError("不能这样移动")
    t["versions"].remove(v)
    target["versions"].append(v)
    if t["active"] == version and t["versions"]:
        t["active"] = t["versions"][0]["id"]
    _save(d, [x for x in tracks if x["versions"]], hidden)


def detach(d: Path, tid: str, version: str) -> None:
    """A version of a track back to a track of its own."""
    tracks, hidden, t = _change(d, tid)
    v = next((v for v in t["versions"] if v["id"] == version), None)
    if v is None or len(t["versions"]) < 2:
        raise ValueError("不能这样移动")
    t["versions"].remove(v)
    if t["active"] == version:
        t["active"] = t["versions"][0]["id"]
    taken = {x["id"] for x in tracks}
    key, n = f"{v['source']}-{v['part']}", 2
    while key in taken:  # its own id is another track's (it was attached, and that track's part detached in turn)
        key, n = f"{v['source']}-{v['part']}-{n}", n + 1
    tracks.append({"id": key, "kind": t["kind"], "name": v["part_name"], "active": v["id"], "versions": [v]})
    _save(d, tracks, hidden)


def remove(d: Path, tid: str) -> None:
    """Take a score track off the song. Its parts stay in their sources (removed with the source, or put back with
    restore)."""
    tracks, hidden, t = _change(d, tid)
    hidden = hidden + [f"{v['source']}-{v['part']}" for v in t["versions"]]
    _save(d, [x for x in tracks if x is not t], hidden)


def restore(d: Path, source: str, part: str) -> None:
    """A part taken off the song (remove) as a track again."""
    stored = _stored(d)
    key = f"{source}-{part}"
    if key not in stored["hidden"]:
        raise KeyError(key)
    _save(d, score_tracks(d), [h for h in stored["hidden"] if h != key])


def hidden(d: Path) -> list[str]:
    return _stored(d)["hidden"]
