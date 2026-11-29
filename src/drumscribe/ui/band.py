"""Routes for a song's score sources (core/sources.py): import a Guitar Pro / MuseScore / MusicXML file, place it on
the song's bars, name it, remove it; and the list of every score the song can show (the follow view, ui/static/
follow.js). The paths say "band" because the first use was each band member's own part in the follow view.
"""

from __future__ import annotations

import logging
import re
import threading
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel

from ..core import sources, tracks
from ..core.sources import knots  # noqa: F401  (tests)
from . import data, room
from .common import song_dir as _song_dir

router = APIRouter(prefix="/api/songs/{song_id}")

MAX_BYTES = 50 * 1024**2
log = logging.getLogger(__name__)


# ------------------------------------------------------------------ getting a song's scores ready

_warming: set[str] = set()
_warming_lock = threading.Lock()


def warm_scores(song_id: str) -> None:
    """The room moved to a song (room.py): make each of its scores now, in the background (core/sources.py and the
    drum part keep them), so the follow views, all asking at once a moment later, get them without waiting."""
    with _warming_lock:
        if song_id in _warming:
            return
        _warming.add(song_id)

    def run():
        from ..parts.drums import view

        try:
            d = _song_dir(song_id)
            for sc in data.song_scores(d, data.song_timeline(d)):
                q = parse_qs(urlsplit(sc["url"]).query)
                m = re.search(r"/band/([^/]+)/score\.musicxml$", urlsplit(sc["url"]).path)
                if m:
                    sources.part_xml(d, m.group(1), q.get("part", [""])[0])
                else:
                    view.score_musicxml(d, q.get("source", ["transcription"])[0])
        except Exception as e:  # only a head start: a follow view asking makes it, or says why it cannot
            log.info("scores of %s not made ahead: %s", song_id, e)
        finally:
            with _warming_lock:
                _warming.discard(song_id)

    threading.Thread(target=run, name=f"warm-{song_id}", daemon=True).start()


# ------------------------------------------------------------------ routes


def listing(d: Path) -> dict:
    song = data.song_timeline(d)
    one = data.bar_one(song["first_bar"])
    fs = []
    for m in sources.sources(d):
        m = dict(m)
        m["align"] = sources.anchors(m, one)
        m["start_bar"] = m["align"][0]["bar"] - m["align"][0]["measure"]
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
    if not fname or Path(fname).suffix.lower() not in sources.EXT:
        raise HTTPException(400, "只能导入 Guitar Pro（.gp / .gpx / .gp5…）、MuseScore（.mscz / .mscx）或 MusicXML（.musicxml / .mxl）")
    incoming = d / sources.DIR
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
        await run_in_threadpool(sources.import_file, d, upload, fname)
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        upload.unlink(missing_ok=True)
    await room.song_changed(song_id)
    return listing(d)


class Anchor(BaseModel):
    measure: int
    bar: int


class BandSettings(BaseModel):
    start_bar: int | None = None  # index into the song's bars of the score's first full bar (= one anchor)
    align: list[Anchor] | None = None  # the anchors (core/sources.py), when the score and the recording part ways
    label: str | None = None


@router.post("/band/{fid}/settings")
def band_settings(song_id: str, fid: str, req: BandSettings):
    d = _song_dir(song_id)
    try:
        if req.align is not None:
            sources.set_align(d, fid, [a.model_dump() for a in req.align])
        elif req.start_bar is not None:
            sources.set_align(d, fid, [{"measure": 0, "bar": int(req.start_bar)}])
        if req.label is not None:
            sources.set_label(d, fid, req.label)
    except sources.NotFound:
        raise HTTPException(404, "没有这份谱")
    except ValueError as e:
        raise HTTPException(400, str(e))
    room.song_changed_sync(song_id)
    return listing(d)


@router.post("/band/{fid}/delete")
def band_delete(song_id: str, fid: str):
    d = _song_dir(song_id)
    try:
        sources.delete(d, fid)
    except sources.NotFound:
        raise HTTPException(404, "没有这份谱")
    room.song_changed_sync(song_id)
    return listing(d)


@router.get("/band/{fid}/score.musicxml")
def band_xml(song_id: str, fid: str, part: str):
    try:
        xml = sources.part_xml(_song_dir(song_id), fid, part)
    except sources.NotFound:
        raise HTTPException(404, "没有这个声部")
    return Response(xml, media_type="application/vnd.recordare.musicxml+xml")


@router.get("/follow")
def follow_info(song_id: str):
    """What the follow view needs for a song: its bars and sections, and every score it can show."""
    d = _song_dir(song_id)
    song = data.song_timeline(d)
    return {**{k: song[k] for k in ("id", "title", "duration", "bars", "markers", "pickup", "version", "first_bar")},
            "scores": data.song_scores(d, song)}


@router.get("/scores")
def scores(song_id: str):
    """Every score the song can show (the workspace's score panel): one per track that has one."""
    d = _song_dir(song_id)
    return {"scores": data.song_scores(d, data.song_timeline(d))}


# ------------------------------------------------------------------ tracks (core/tracks.py)


class TrackReq(BaseModel):
    name: str | None = None
    kind: str | None = None  # the instrument it is for (tracks.KINDS)
    active: str | None = None  # the version shown
    version: str | None = None  # attach / detach: which version
    to: str | None = None  # attach: the track it becomes a version of
    source: str | None = None  # restore: the part taken off the song
    part: str | None = None


@router.post("/tracks/{tid}/{action}")
def track_change(song_id: str, tid: str, action: str, req: TrackReq):
    """A score track: update (name / instrument / version shown), attach (one of its versions becomes a version of
    another track), detach (a version back to a track of its own), remove (off the song; its part stays in the
    source), restore (tid "_": a removed part back as a track). The drum track's versions are the edit log's
    (/versions/…). Returns the song payload."""
    d = _song_dir(song_id)
    try:
        if action == "update":
            tracks.update(d, tid, name=req.name, kind=req.kind, active=req.active)
        elif action == "attach":
            tracks.attach(d, tid, req.version or "", req.to or "")
        elif action == "detach":
            tracks.detach(d, tid, req.version or "")
        elif action == "remove":
            tracks.remove(d, tid)
        elif action == "restore":
            tracks.restore(d, req.source or "", req.part or "")
        else:
            raise HTTPException(404, f"unknown action {action}")
    except KeyError:
        raise HTTPException(404, "没有这条轨道")
    except ValueError as e:
        raise HTTPException(400, str(e))
    room.song_changed_sync(song_id)
    return data.song_payload(d)
