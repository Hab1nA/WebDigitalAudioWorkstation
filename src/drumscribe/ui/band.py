"""Band parts: each member's own score (Guitar Pro / MuseScore / MusicXML) attached to a song, for the follow view.

    work/<song>/band/<fid>/source.<ext>     the uploaded file, as it was
                          /score.musicxml   converted (MuseScore CLI for .gp* / .msc*), repeats as written
                          /linear.musicxml  repeats, endings and jumps written out in playing order (core/musicxml.py)
                          /meta.json        name, parts, measure lengths, and where it starts on the song's bars

A file may hold several parts (a Guitar Pro file usually has the whole band): the follow view offers each one.
Alignment is bar by bar: measure k of the written-out score is played over song bar start_bar + k (a pickup over the
end of the bar before), and inside a bar quarter notes map linearly onto the song's beats. The song's tempo map
drives the cursor; the score's own tempo marks are ignored, so a song that speeds up or slows down still lines up.
"""

from __future__ import annotations

import json
import shutil
import threading
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel

from ..core import musicxml
from ..parts.drums import importer
from . import data, room
from .common import song_dir as _song_dir

router = APIRouter(prefix="/api/songs/{song_id}")

BAND = "band"
META = "meta.json"
MUSESCORE_EXT = (".gp", ".gpx", ".gp3", ".gp4", ".gp5", ".gtp", ".mscz", ".mscx")
XML_EXT = (".musicxml", ".xml", ".mxl")
EXT = MUSESCORE_EXT + XML_EXT
MAX_BYTES = 50 * 1024**2
ET_ERRORS = (musicxml.ET.ParseError, KeyError, StopIteration)
BUILD = 3  # how linear.musicxml is made (core/musicxml.py); a file built by an older version is built again


def band_dir(d: Path) -> Path:
    return d / BAND


def _meta(f: Path) -> dict:
    return json.loads((f / META).read_text())


def _save_meta(f: Path, meta: dict) -> None:
    tmp = f / (META + ".tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=1))
    tmp.replace(f / META)


def _current(f: Path) -> dict:
    """The file's meta, its written-out score rebuilt first if an older version made it."""
    meta = _meta(f)
    if meta.get("build") != BUILD:
        meta.update(build(f))
        _save_meta(f, meta)
    return meta


def files(d: Path) -> list[dict]:
    out = []
    b = band_dir(d)
    if not b.is_dir():
        return out
    for f in sorted(b.iterdir()):
        if f.is_dir() and not f.name.startswith("_") and (f / META).exists():
            try:
                out.append(_current(f))
            except (OSError, ValueError, *ET_ERRORS):
                continue
    return sorted(out, key=lambda m: m.get("uploaded", 0))


def _file_dir(d: Path, fid: str) -> Path:
    f = band_dir(d) / fid
    if not fid or fid.startswith("_") or "/" in fid or not (f / META).exists():
        raise HTTPException(404, "没有这份谱")
    return f


# ------------------------------------------------------------------ the song's bars (light: no drum payload)

_bars_cache: dict[str, tuple[float, dict]] = {}
_bars_lock = threading.Lock()


def song_bars(d: Path) -> dict:
    """{title, bars: [{start, end, beats}], markers, pickup}: the song's own timeline, cached until an edit."""
    key = max(data._edits_mtime(d), *(p.stat().st_mtime for p in d.glob("*.json")))
    with _bars_lock:
        hit = _bars_cache.get(d.name)
        if hit and hit[0] == key:
            return hit[1]
    p = data.song_payload(d)
    bars = [{"start": b["start"], "end": b["end"], "beats": b["beats"]} for b in p["bars"]]
    full = max((len(b["beats"]) for b in bars), default=0)
    out = {"id": d.name, "title": p["title"], "duration": p["duration"], "bars": bars, "markers": p["markers"],
           "pickup": len(bars) > 1 and len(bars[0]["beats"]) < full, "version": p["versions"]["active"],
           "first_bar": p["first_bar"], "first_bar_set": p["first_bar_set"],
           "versions": p["versions"]}
    with _bars_lock:
        _bars_cache[d.name] = (key, out)
    return out


def bar_one(song: dict) -> int:
    """Index (into the song's bars) of the bar numbered 1 (the song's numbering, core/editlog.py first_bar)."""
    return 1 - song["first_bar"]


def knots(measures: list[dict], pickup: bool, start_bar: int, bars: list[dict]) -> list[list[float]]:
    """[(quarter, seconds)] points of the score's position against the song's time, ascending in both.

    measures: [{"length", "time_q"}] of the written-out score; measure k (k >= 1, or k >= 0 without a pickup) is
    played over song bar start_bar + k - pickup; a pickup over the last part of the bar before. Bars beyond the song's
    ends get the edge bars' beat length."""
    if not bars:
        return []
    beats = [t for b in bars for t in b["beats"]] + [bars[-1]["end"]]
    cum = [0]
    for b in bars:
        cum.append(cum[-1] + len(b["beats"]))
    full = max(len(b["beats"]) for b in bars)
    p0 = (beats[min(len(beats) - 1, full)] - beats[0]) / max(1, min(full, len(beats) - 1))
    p1 = (beats[-1] - beats[max(0, len(beats) - 1 - full)]) / max(1, min(full, len(beats) - 1))

    def beat_time(x: float) -> float:
        if x <= 0:
            return beats[0] + x * p0
        if x >= len(beats) - 1:
            return beats[-1] + (x - (len(beats) - 1)) * p1
        i = int(x)
        return beats[i] + (x - i) * (beats[i + 1] - beats[i])

    def bar_span(j: int) -> tuple[float, int]:  # (first beat index, beats in it)
        if j < 0:
            return cum[0] + j * full, full
        if j >= len(bars):
            return cum[-1] + (j - len(bars)) * full, full
        return cum[j], len(bars[j]["beats"])

    out: list[list[float]] = []
    q = 0.0
    for k, m in enumerate(measures):
        length = max(1e-3, float(m["length"]))
        j = start_bar + k - (1 if pickup else 0)
        b0, n = bar_span(j)
        if pickup and k == 0:  # the end of the bar before: as many beats as the pickup is long
            frac = min(1.0, length / max(1e-3, float(m["time_q"])))
            a, steps = b0 + n * (1 - frac), max(1, round(n * frac))
        else:
            a, steps = b0, max(1, n)
        span = (b0 + n) - a
        for s in range(steps + 1):
            point = [round(q + length * s / steps, 5), round(beat_time(a + span * s / steps), 5)]
            if out and point[0] <= out[-1][0] + 1e-9:
                continue
            out.append(point)
        q += length
    return out


# ------------------------------------------------------------------ import


def convert(src: Path, out: Path) -> Path:
    """The file as MusicXML at out (Guitar Pro / MuseScore through the MuseScore CLI)."""
    ext = src.suffix.lower()
    if ext in XML_EXT:
        musicxml.write(musicxml.read(src), out)
        return out
    try:
        importer.mscore_export(src, out)
    except FileNotFoundError as e:
        raise ValueError("没找到 MuseScore 4（Guitar Pro / MuseScore 文件要用它转换）：在 MuseScore 里打开后导出成 MusicXML 再导入") from e
    except Exception as e:
        raise ValueError("MuseScore 没能转换这个文件") from e
    return out


def build(f: Path) -> dict:
    """(Re)make linear.musicxml and the structure in meta.json from score.musicxml."""
    root = musicxml.read(f / "score.musicxml")
    parts = musicxml.part_list(root)
    if not parts:
        raise ValueError("谱里没有声部")
    linear, ms, order = musicxml.unroll(root)
    if not ms:
        raise ValueError("谱里没有小节")
    musicxml.write(linear, f / "linear.musicxml")
    src_n = len(musicxml.measures(root.find("part")))
    return {"build": BUILD, "parts": parts, "measures": [{"length": round(m.length, 4), "time_q": round(m.time_q, 4)} for m in ms],
            "pickup": musicxml.pickup(ms), "source_measures": src_n, "unrolled": order != list(range(src_n))}


def import_file(d: Path, upload: Path, name: str) -> dict:
    fid = uuid.uuid4().hex[:8]
    b = band_dir(d)
    f = b / f"_incoming-{fid}"
    f.mkdir(parents=True)
    try:
        src = f / f"source{Path(name).suffix.lower()}"
        shutil.move(str(upload), src)
        convert(src, f / "score.musicxml")
        meta = {"id": fid, "file": name, "label": Path(name).stem, "uploaded": time.time(), "start_bar": None}
        meta.update(build(f))
        _save_meta(f, meta)
        f.rename(b / fid)
        return meta
    except ET_ERRORS as e:
        shutil.rmtree(f, ignore_errors=True)
        raise ValueError(f"读不了这个文件：{e}") from e
    except Exception:
        shutil.rmtree(f, ignore_errors=True)
        raise



# ------------------------------------------------------------------ routes


def listing(d: Path) -> dict:
    song = song_bars(d)
    one = bar_one(song)
    fs = []
    for m in files(d):
        m = dict(m)
        m["start_bar"] = m["start_bar"] if m.get("start_bar") is not None else one
        m["measures_n"] = len(m.pop("measures", []))
        fs.append(m)
    return {"files": fs, "bar_one": one, "bars": len(song["bars"]), "pickup": song["pickup"],
            "first_bar": song["first_bar"], "first_bar_set": song["first_bar_set"]}


@router.get("/band")
def band_list(song_id: str):
    return listing(_song_dir(song_id))


@router.post("/band/import")
async def band_import(song_id: str, request: Request, name: str):
    """The raw file in the body (no multipart), as the audio import."""
    d = _song_dir(song_id)
    fname = Path(name).name
    if not fname or Path(fname).suffix.lower() not in EXT:
        raise HTTPException(400, "只能导入 Guitar Pro（.gp / .gpx / .gp5…）、MuseScore（.mscz / .mscx）或 MusicXML（.musicxml / .mxl）")
    incoming = band_dir(d)
    incoming.mkdir(exist_ok=True)
    upload = incoming / f"_upload-{uuid.uuid4().hex}.part"
    try:
        size = 0
        with upload.open("wb") as fh:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_BYTES:
                    raise HTTPException(413, "文件太大")
                fh.write(chunk)
        if size == 0:
            raise HTTPException(400, "文件是空的")
        await run_in_threadpool(import_file, d, upload, fname)
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        upload.unlink(missing_ok=True)
    await room.song_changed(song_id)
    return listing(d)


class BandSettings(BaseModel):
    start_bar: int | None = None  # index into the song's bars of the score's first full bar
    label: str | None = None


@router.post("/band/{fid}/settings")
def band_settings(song_id: str, fid: str, req: BandSettings):
    d = _song_dir(song_id)
    f = _file_dir(d, fid)
    meta = _meta(f)
    if req.start_bar is not None:
        meta["start_bar"] = int(req.start_bar)
    if req.label is not None:
        meta["label"] = " ".join(req.label.split())[:60] or meta["file"]
    _save_meta(f, meta)
    room.song_changed_sync(song_id)
    return listing(d)


@router.post("/band/{fid}/delete")
def band_delete(song_id: str, fid: str):
    """Moved to band/_deleted/ (recoverable), as the song's other deletions."""
    d = _song_dir(song_id)
    f = _file_dir(d, fid)
    trash = band_dir(d) / "_deleted"
    trash.mkdir(exist_ok=True)
    shutil.move(str(f), str(trash / f"{fid}@{time.strftime('%Y%m%d-%H%M%S')}"))
    room.song_changed_sync(song_id)
    return listing(d)


@router.get("/band/{fid}/score.musicxml")
def band_xml(song_id: str, fid: str, part: str):
    f = _file_dir(_song_dir(song_id), fid)
    _current(f)
    try:
        root = musicxml.only_part(musicxml.read(f / "linear.musicxml"), part)
    except KeyError:
        raise HTTPException(404, "没有这个声部")
    return Response(b'<?xml version="1.0" encoding="UTF-8"?>\n' + musicxml.ET.tostring(root, encoding="utf-8"),
                    media_type="application/vnd.recordare.musicxml+xml")


@router.get("/follow")
def follow_info(song_id: str):
    """What the follow view needs for a song: its bars and sections, and every score it can show (the drum part's
    current version, and each band part) with the map from score quarters to song time."""
    d = _song_dir(song_id)
    song = song_bars(d)
    from ..parts.drums import view

    scores = []
    try:
        info = view.score_info(d)
    except Exception:
        info = {"available": False}
    if info.get("available"):
        name = next((v["name"] for v in song["versions"]["versions"] if v["id"] == song["version"]), "")
        scores.append({"key": "drums", "name": "鼓", "detail": name, "instrument": "鼓",
                       "url": f"/api/songs/{song_id}/score.musicxml?source={info['source']}",
                       "knots": [[i, t] for i, t in enumerate(info["quarter_times"])]})
    one = bar_one(song)
    for m in files(d):
        start = m["start_bar"] if m.get("start_bar") is not None else one
        k = knots(m["measures"], m["pickup"], start, song["bars"])
        for p in m["parts"]:
            scores.append({"key": f"{m['id']}:{p['id']}", "name": p["name"], "detail": m["label"], "instrument": p["name"],
                           "url": f"/api/songs/{song_id}/band/{m['id']}/score.musicxml?part={p['id']}", "knots": k})
    return {**{k: song[k] for k in ("id", "title", "duration", "bars", "markers", "pickup", "version", "first_bar")}, "scores": scores}
