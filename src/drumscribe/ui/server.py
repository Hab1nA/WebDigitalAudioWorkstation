"""Local web viewer for transcriptions.

    python -m drumscribe.ui [--port 8765] [--host 0.0.0.0] [--library FOLDER]   (ui/__main__.py)

Serves the static front-end plus a small JSON/binary API over the work/ directory.
"""

import io
import platform
import shutil
import subprocess
import sys
import time
import uuid
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path

import librosa
import numpy as np
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image
from starlette.datastructures import Headers
from starlette.websockets import WebSocketClose

from typing import Annotated, Literal, Union

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from ..core import audiofile, editlog, ingest, paths, steps
from ..core import song as core_song
from ..parts.drums import api as drums_api
from . import access, band, data, events, jobs, room, stage1_api
from .common import cache as _cache, file_lock, song_dir as _song_dir, stretch_or_job, write_atomic

STATIC = Path(__file__).parent / "static"
PEAKS_PER_SEC = 200
SPEC_SR = 32000
SPEC_FPS = 100  # spectrogram columns per second
SPEC_TILE_SEC = 30
SPEC_BINS = 256

@asynccontextmanager
async def _lifespan(_app):
    """The import workers run while the server does (not in tests: TestClient without `with` skips this)."""
    problem = paths.check_library(paths.WORK)  # never mkdir a library on a disconnected drive
    if problem:
        print(f"曲目库不可用：{problem}", flush=True)
    run_jobs = not problem and not access.read_only()  # --read-only: nothing is processed either
    if run_jobs:
        jobs.start()
    try:
        yield
    finally:
        if run_jobs:
            jobs.stop()


app = FastAPI(title="drumscribe viewer", lifespan=_lifespan)
# the song payload (~500 KB of JSON after every edit), MusicXML, scripts: a few times smaller over a network (the
# viewer on another computer). Audio and range requests are left as they are (Starlette's exclusions)
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=5)
app.include_router(drums_api.router)  # the drum part's routes; parts are mounted before the static files
app.include_router(band.router)  # band members' own scores, and what the follow view loads for a song
app.include_router(room.router)  # the band room: shared playback position (room.py)
app.include_router(events.router)  # what changed, pushed to the open pages (instead of polling)
app.include_router(stage1_api.router)  # Stage 1 projects: browse, play files, review queue, run new transcriptions

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class _RemoteReadOnly:
    """Other devices on the network (--host 0.0.0.0: the band's phones) may look but not change anything: a request
    that writes needs to come from this computer or carry the room token (room.py), as the full viewer opened with
    ?token=… does. A write that went through is announced to the open pages (_announce).

    A plain ASGI middleware, not @app.middleware("http"): that one (Starlette's BaseHTTPMiddleware) wraps the
    response's stream, and a page that closed its event stream (events.py) was then never noticed: its subscription
    stayed, filling up."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in WRITE_METHODS:
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        if request.url.path in ("/api/login", "/api/logout"):  # the sign-in form (access.py)
            await self.app(scope, receive, send)
            return
        if not (room.is_master(request) or access.may_write(request)):
            host = request.client.host if request.client else ""
            detail = ("拒绝了来自其他网页的修改请求" if host in room.LOOPBACK
                      else "其他设备只能看谱：修改要在运行服务的电脑上做（或用房间 token）")
            await JSONResponse({"detail": detail}, status_code=403)(scope, receive, send)
            return
        status = None

        async def watch(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        await self.app(scope, receive, watch)
        if status is not None and status < 400:
            _announce(request)


app.add_middleware(_RemoteReadOnly)
app.add_middleware(access.Gate)  # --login / --read-only (access.py): outside the write guard, inside the host check
access.install(app)


def _announce(request: Request) -> None:
    """A write went through: tell the open pages (events.py) what may have changed. A song's write (an edit, undo,
    another version …) sends its revision; pages that already show it skip it. The library's: its list."""
    path, song_id = request.url.path, request.path_params.get("song_id")  # path_params: set by the route matched
    if path.startswith("/api/songs/") and song_id:
        try:
            d = _song_dir(song_id)
        except HTTPException:  # deleted meanwhile
            return
        events.publish({"type": "song", "id": d.name, "rev": data.song_rev(d)})
    elif path.startswith("/api/library/") and not path.startswith("/api/library/tasks"):
        events.publish({"type": "library"})  # tasks announce themselves (jobs.py)


class _HostGuard:
    """Every request (reads and WebSockets too) must name this server in its Host header (room.trusted_host): a page
    whose own domain was pointed at 127.0.0.1 (DNS rebinding) would otherwise read the library and the room token
    as if it were this computer's viewer. Outermost, so nothing else runs for such a request."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket") and not room.trusted_host(Headers(scope=scope).get("host", "")):
            if scope["type"] == "http":
                await PlainTextResponse("unknown host (start with --allow-host NAME to use this name)",
                                        status_code=400)(scope, receive, send)
            else:
                await WebSocketClose(code=1008)(scope, receive, send)
            return
        await self.app(scope, receive, send)


app.add_middleware(_HostGuard)
app.add_middleware(access.BasePath)  # --base-path: outermost, so every check sees the path without the prefix


@app.get("/follow")
def follow_page():
    """The follow view (static/follow.html): a read-only score for phones and tablets, following the room."""
    return FileResponse(STATIC / "follow.html", headers={"Cache-Control": "no-cache"})


def _source(song_id: str, src: str) -> Path:
    srcs = data.audio_sources(_song_dir(song_id))
    if src not in srcs:
        raise HTTPException(404, f"unknown source {src}")
    return srcs[src]


@app.get("/api/songs")
def songs():
    return data.song_list()


# ------------------------------------------------------------------ library: song list + import queue




@app.get("/api/library")
def library():
    """Every song (imported, importing, or whose import failed) with its latest import job; and the job list."""
    songs = []
    for d in core_song.song_dirs():
        try:
            e = data.library_entry(d)
            e["steps"] = steps.status(d)
            e["settings"] = steps.settings(d)
            e["managed"] = (d / steps.STEPS_JSON).exists()
        except Exception as err:  # one broken song must not hide the others
            e = {"id": d.name, "title": core_song.display_title(d), "broken": f"{type(err).__name__}: {err}"[:200],
                 "stages": {}, "steps": {}, "edits": {"ops": 0, "minutes": 0}, "touched": d.stat().st_mtime,
                 "created": d.stat().st_mtime}
        songs.append(e)
    return {"songs": songs, "tasks": jobs.snapshot(), "catalog": steps.catalog(), "limits": {
        "max_minutes": ingest.MAX_MINUTES, "ext": list(jobs.AUDIO_EXT)}, "location": _location()}


def _location() -> dict:
    """Where the library is and how much room is left there (the page shows it; --library changes it)."""
    try:
        free = shutil.disk_usage(paths.WORK).free / 1e9
    except OSError:
        free = None
    return {"path": str(paths.WORK), "from": paths.WORK_FROM, "free_gb": round(free, 1) if free is not None else None,
            "problem": paths.check_library(paths.WORK)}


@app.get("/api/library/tasks")
def library_tasks():
    """Just the task list and the step catalog (cheap: the workspace polls it while its song is being processed)."""
    return {"tasks": jobs.snapshot(), "catalog": steps.catalog(), "now": time.time()}


@app.get("/api/songs/{song_id}/steps")
def song_steps(song_id: str):
    d = _song_dir(song_id)
    return {"steps": steps.status(d), "settings": steps.settings(d), "managed": (d / steps.STEPS_JSON).exists(),
            "catalog": steps.catalog(), "tasks": jobs.snapshot(),  # all songs': waits depend on the whole queue
            "now": time.time()}


class StepReq(BaseModel):
    algo: str | None = None


@app.post("/api/songs/{song_id}/steps/{step}")
def song_step_rerun(song_id: str, step: str, req: StepReq):
    """Run one processing step again, optionally with another algorithm (the 「处理」 panel, advanced)."""
    d = _song_dir(song_id)
    if step not in steps.STEPS:
        raise HTTPException(404, f"unknown step {step}")
    if not data.mix_path(d).exists():
        raise HTTPException(400, "找不到这首歌的原曲音频")
    if not (d / steps.STEPS_JSON).exists():  # a song from the CLI: the queue manages it from now on
        steps.set_settings(d, drums=True)
    try:
        return jobs.rerun(song_id, step, req.algo)
    except ValueError as e:
        raise HTTPException(409, str(e))


class SettingsReq(BaseModel):
    drums: bool | None = None


@app.post("/api/songs/{song_id}/settings")
def song_settings(song_id: str, req: SettingsReq):
    """Turn the drum transcription of a song on / off (on: its missing steps are queued)."""
    d = _song_dir(song_id)
    s = steps.set_settings(d, **{k: v for k, v in req.model_dump().items() if v is not None})
    jobs.plan(song_id)
    return {"settings": s, "steps": steps.status(d)}


@app.get("/api/library/{song_id}/stats")
def library_stats(song_id: str):
    return data.library_stats(_song_dir(song_id))


class TitleReq(BaseModel):
    title: str


@app.post("/api/library/{song_id}/title")
def library_rename(song_id: str, req: TitleReq):
    """Rename = change the shown name only (title.txt); the work dir and song id stay (see core_song.display_title)."""
    try:
        return {"id": song_id, "title": core_song.set_title(_song_dir(song_id), req.title)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/library/import")
async def library_import(request: Request, name: str):
    """Raw audio file in the body (no multipart). Checked and decoded right away (ingest.new_song: a file we cannot
    use is refused with a message saying why), stored as work/<id>/source.flac and queued for the pipeline."""
    fname = Path(name).name
    if not fname or Path(fname).suffix.lower() not in jobs.AUDIO_EXT:
        raise HTTPException(400, f"不是支持的音频格式（{' / '.join(e.lstrip('.') for e in jobs.AUDIO_EXT)}）")
    try:
        ingest.check_disk()
    except ingest.IngestError as e:
        raise HTTPException(507, str(e))
    incoming = paths.WORK / "_incoming"
    incoming.mkdir(parents=True, exist_ok=True)
    upload = incoming / f"{uuid.uuid4().hex}{Path(fname).suffix.lower()}.part"
    try:
        with upload.open("wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
        if upload.stat().st_size == 0:
            raise HTTPException(400, "文件是空的")
        song = await run_in_threadpool(ingest.new_song, upload, fname)
    except ingest.IngestError as e:
        raise HTTPException(400, str(e))
    finally:
        upload.unlink(missing_ok=True)
    return {"song": song, "tasks": jobs.plan(song["id"])}


@app.post("/api/library/{song_id}/process")
def library_process(song_id: str):
    """Run (again) the pipeline on a song, e.g. after its import failed and the job was removed from the list."""
    d = _song_dir(song_id)
    if not data.mix_path(d).exists():
        raise HTTPException(400, "找不到这首歌的原曲音频")
    if not (d / steps.STEPS_JSON).exists():
        steps.set_settings(d, drums=True)
    # what the user retries: the steps waiting after a failure / cancel, then everything still missing
    for t in jobs.snapshot():
        if t["song"] == song_id and t["status"] in ("failed", "cancelled", "interrupted"):
            jobs.retry(t["id"])
    return {"tasks": jobs.plan(song_id)}


@app.post("/api/library/{song_id}/delete")
def library_delete(song_id: str):
    """Move the song's folder (audio, stems, edits) to work/_trash/; nothing is erased, so a mistake can be undone
    by moving the folder back. Refused while the song is still being processed."""
    d = _song_dir(song_id)
    try:
        jobs.forget_song(song_id)
    except ValueError as e:
        raise HTTPException(409, str(e))
    trash = paths.WORK / "_trash"
    trash.mkdir(exist_ok=True)
    dest = trash / f"{d.name}@{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.move(str(d), str(dest))
    return {"ok": True, "trash": str(dest.relative_to(paths.WORK))}


class JobRef(BaseModel):
    id: str


@app.post("/api/library/tasks/{action}")
def library_task(action: str, ref: JobRef):
    try:
        if action == "cancel":
            return jobs.cancel(ref.id)
        if action == "retry":
            return jobs.retry(ref.id)
        if action == "dismiss":
            jobs.dismiss(ref.id)
            return {"ok": True}
    except KeyError:
        raise HTTPException(404, "no such job")
    except ValueError as e:
        raise HTTPException(400, str(e))
    raise HTTPException(404, f"unknown action {action}")


@app.get("/api/songs/{song_id}")
def song(song_id: str):
    d = _song_dir(song_id)
    if not core_song.has_beats(d):
        raise HTTPException(409, "这首歌还没处理到可以打开的阶段")
    payload = data.song_payload(d)
    payload["busy"] = jobs.busy(song_id)
    return payload


@app.get("/api/songs/{song_id}/audio/{src}")
def audio(song_id: str, src: str, rate: float = 1.0):
    """The track, at this speed: the file once made; until then 202 with its place in the queue (common.py), and the
    page asks again."""
    r = stretch_or_job(song_id, _source(song_id, src), src, round(rate, 2))
    return FileResponse(r) if isinstance(r, Path) else JSONResponse(r, status_code=202)


@app.get("/api/songs/{song_id}/peaks/{src}")
def peaks(song_id: str, src: str):
    """Int8 pairs (min, max) per 1/PEAKS_PER_SEC s, mono."""
    path = _source(song_id, src)
    # v2: frame k is exactly [k, k+1) / PEAKS_PER_SEC s. v1 used a whole-sample hop (sr // PEAKS_PER_SEC = 220 at
    # 44.1 kHz instead of 220.5), so the waveform ran 0.23 % slow against the grid: 0.14 s late at 1:00.
    cache = _cache(song_id) / f"peaks.v2.{src}.bin"
    with file_lock(cache):
        if not cache.exists() or cache.stat().st_mtime < path.stat().st_mtime:
            y, sr = audiofile.read(path, dtype="float32", always_2d=True)
            write_atomic(cache, waveform_peaks(y.mean(1), sr).tobytes())
    return Response(cache.read_bytes(), media_type="application/octet-stream")


def waveform_peaks(y: np.ndarray, sr: int) -> np.ndarray:
    """(frames, 2) int8 min / max of mono y; frame k covers [k, k+1) / PEAKS_PER_SEC s for any sample rate."""
    n = int(len(y) * PEAKS_PER_SEC // sr)
    if not n:
        return np.zeros((0, 2), np.int8)
    starts = np.round(np.arange(n) * sr / PEAKS_PER_SEC).astype(int)
    lo, hi = np.minimum.reduceat(y, starts), np.maximum.reduceat(y, starts)
    scale = 127 / max(1e-6, float(max(-lo.min(), hi.max())))
    return np.clip(np.round(np.stack([lo, hi], 1) * scale), -127, 127).astype(np.int8)


@lru_cache(maxsize=8)
def _spectrogram(path: Path, mtime: float) -> np.ndarray:
    """Mel spectrogram in dB, normalised to 0..1, shape (SPEC_BINS, frames)."""
    y, _ = librosa.load(path, sr=SPEC_SR, mono=True)
    S = librosa.feature.melspectrogram(y=y, sr=SPEC_SR, n_fft=2048, hop_length=SPEC_SR // SPEC_FPS,
                                       n_mels=SPEC_BINS, fmin=30, fmax=15000)
    db = librosa.power_to_db(S, ref=np.max)
    return np.clip((db + 80) / 80, 0, 1)[::-1]  # low frequencies at the bottom


# perceptual "magma"-like ramp: black -> purple -> orange -> pale yellow
_RAMP = np.array([[0, 0, 4], [40, 11, 84], [101, 21, 110], [159, 42, 99], [212, 72, 66], [245, 125, 21], [250, 193, 39], [252, 255, 164]], float)
_LUT = np.stack([np.interp(np.linspace(0, 1, 256), np.linspace(0, 1, len(_RAMP)), _RAMP[:, c]) for c in range(3)], 1).astype(np.uint8)


@app.get("/api/songs/{song_id}/spec/{src}/{tile}.png")
def spec_tile(song_id: str, src: str, tile: int):
    path = _source(song_id, src)
    cache = _cache(song_id) / f"spec.{src}.{tile}.png"
    with file_lock(cache):
        if not cache.exists() or cache.stat().st_mtime < path.stat().st_mtime:
            with file_lock(path):  # the tiles asked for at once share one analysis of the song (lru_cache does not)
                S = _spectrogram(path, path.stat().st_mtime)
            a, b = tile * SPEC_TILE_SEC * SPEC_FPS, (tile + 1) * SPEC_TILE_SEC * SPEC_FPS
            seg = S[:, a:b]
            if seg.shape[1] == 0:
                raise HTTPException(404, "tile out of range")
            buf = io.BytesIO()
            Image.fromarray(_LUT[(seg * 255).astype(np.uint8)]).save(buf, format="PNG", optimize=True)
            write_atomic(cache, buf.getvalue())
    return Response(cache.read_bytes(), media_type="image/png")


# ------------------------------------------------------------------ the song's own one-shot kit (oneshots.py)



# ------------------------------------------------------------------ timbre templates


# ------------------------------------------------------------------ edit log (revisions)


class GridOp(BaseModel):
    op: Literal["grid"]
    scale: float = 1  # tempo x2 / half
    bar_shift: int = 0  # bar lines moved by beats
    meter: int | None = None  # beats per bar set by hand (absent: detected)


class MarkerOp(BaseModel):
    op: Literal["marker"]
    t: float  # where the section starts (its bar)
    name: str | None = None  # absent: remove the marker


class BarnumOp(BaseModel):
    op: Literal["barnum"]
    first: int | None = None  # the number of the song's first bar (absent: back to the default)


class StartOp(BaseModel):
    op: Literal["start"]
    t: float | None = None  # the bar an outside start signal starts on (absent: back to the default)


# one op of POST /edits: the song's own (the tempo log) or a part's; "op" says which model applies. What the edit
# log stores is checked there (core/editlog.py's validators, which parts register); these say what a request carries
Op = Annotated[Union[GridOp, MarkerOp, BarnumOp, StartOp, *drums_api.OPS], Field(discriminator="op")]
OP = TypeAdapter(Op)


@app.post("/api/songs/{song_id}/edits")
def add_edit(song_id: str, req: Op):
    """One op into the song's edit log: the song's own ("grid", "marker", "barnum", "start") here, a part's ops prepared by the part."""
    d = _song_dir(song_id)
    _push_op(d, req)
    if req.op in editlog.TEMPO_OPS:
        room.song_changed_sync(song_id)  # bars, sections or bar numbers: the follow views load the song again
    return data.song_payload(d)


class Ops(BaseModel):
    ops: list[dict]  # each parsed on its own (OP): a malformed one is reported, the others still apply


@app.post("/api/songs/{song_id}/edits/many")
def add_edits(song_id: str, req: Ops):
    """Several ops, in order, each its own step in the edit log (one undo each), and one payload for all of them:
    the viewer sends the edits made while the previous request was on its way. An op that fails is left out and
    reported in "edit_errors"; the others still apply."""
    d = _song_dir(song_id)
    errors, done = [], []
    for raw in req.ops:
        try:
            r = OP.validate_python(raw)
            _push_op(d, r)
            done.append(r)
        except ValidationError as e:
            errors.append(_op_error(raw, e))
        except HTTPException as e:
            errors.append(str(e.detail))
    if any(r.op in editlog.TEMPO_OPS for r in done):
        room.song_changed_sync(song_id)
    return {**data.song_payload(d), "edit_errors": errors}


def _op_error(raw, e: ValidationError) -> str:
    """A malformed op of /edits/many, in a line: which op, which fields."""
    what = raw.get("op") if isinstance(raw, dict) else None
    return f"{what or 'op'}: " + "; ".join(f"{'.'.join(map(str, x['loc'][1:]))} {x['msg']}".strip() for x in e.errors())


def _push_op(d: Path, req) -> None:
    """One parsed op (Op) into the edit log; what it stores is checked there (ValueError -> 400)."""
    if req.op == "marker":
        op = {"op": "marker", "t": round(req.t, 4), "name": " ".join((req.name or "").split()) or None}
    elif req.op == "barnum":
        op = {"op": "barnum", "first": req.first}
    elif req.op == "start":
        op = {"op": "start", "t": None if req.t is None else round(req.t, 4)}
    elif req.op == "grid":
        op = {"op": "grid", "scale": int(req.scale) if float(req.scale).is_integer() else req.scale, "bar_shift": req.bar_shift}
        if req.meter:
            op["meter"] = req.meter
    else:
        op = drums_api.drum_op(d, req)
    try:
        editlog.push(d, op)
    except ValueError as e:
        raise HTTPException(400, str(e))


class VersionReq(BaseModel):
    id: str | None = None
    name: str | None = None


@app.post("/api/songs/{song_id}/versions/{action}")
def song_version(song_id: str, action: str, req: VersionReq):
    """Versions of the score (core/editlog.py): new (a copy of the active one, which it replaces as active) / switch /
    rename / delete. Tempo and bar lines are shared by all versions."""
    d = _song_dir(song_id)
    try:
        if action == "new":
            editlog.create_version(d, req.name or "")
        elif action == "switch":
            editlog.switch_version(d, req.id or "")
        elif action == "rename":
            editlog.rename_version(d, req.id or "", req.name or "")
        elif action == "delete":
            editlog.delete_version(d, req.id or "")
        else:
            raise HTTPException(404, f"unknown action {action}")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return data.song_payload(d)


def _notify_if_song_level(song_id: str, d: Path, step) -> None:
    """Undo / redo: the follow views load the song again only when the step was one of the song's own ops (tempo map,
    sections, bar numbers: the tempo log moved), not a drum note: a ⌘Z on stage must not re-engrave everyone's score."""
    before = editlog.load_tempo(d)["head"]
    step()
    if editlog.load_tempo(d)["head"] != before:
        room.song_changed_sync(song_id)


@app.post("/api/songs/{song_id}/edits/undo")
def undo_edit(song_id: str):
    from ..parts.drums import revision

    d = _song_dir(song_id)
    _notify_if_song_level(song_id, d, lambda: revision.undo(d))
    return data.song_payload(d)


@app.post("/api/songs/{song_id}/edits/redo")
def redo_edit(song_id: str):
    from ..parts.drums import revision

    d = _song_dir(song_id)
    _notify_if_song_level(song_id, d, lambda: revision.redo(d))
    return data.song_payload(d)


@app.get("/api/config")
def config(request: Request):
    # local: the page runs on this computer (it may show a file in Finder); not for a master elsewhere with the token
    return {"peaks_per_sec": PEAKS_PER_SEC, "spec_fps": SPEC_FPS, "spec_tile_sec": SPEC_TILE_SEC, "spec_bins": SPEC_BINS,
            "spec_fmin": 30, "spec_fmax": 15000, "local": room.from_this_computer(request),
            # access.py: nobody may change anything (the page hides what edits); who is signed in (a 退出 button)
            "read_only": access.read_only(), "user": access.who(request), "room": access.room_enabled(),
            "can_edit": not access.read_only() and (room.is_master(request) or access.may_write(request))}


class RevealReq(BaseModel):
    name: str


@app.post("/api/songs/{song_id}/reveal")
def reveal(song_id: str, req: RevealReq, request: Request):
    """Show a file of the song's folder (an export) in Finder / Explorer / the file manager. Only for this computer's
    own viewer (not a master elsewhere with the token): the window would open here, not on the device asking."""
    if not room.from_this_computer(request):
        raise HTTPException(403, "只能在运行服务的电脑上打开文件夹")
    d = _song_dir(song_id)
    p = d / req.name
    if p.parent != d or req.name.startswith(".") or not p.exists():
        raise HTTPException(404, "没有这个文件")
    if sys.platform == "darwin":
        cmd = ["open", "-R", str(p)]
    elif sys.platform == "win32":
        cmd = ["explorer", f"/select,{p}"]
    elif "microsoft" in platform.release().lower() and shutil.which("wslpath"):  # WSL: Windows' Explorer
        win = subprocess.run(["wslpath", "-w", str(p)], capture_output=True, text=True).stdout.strip()
        cmd = ["explorer.exe", f"/select,{win}"]
    else:
        cmd = ["xdg-open", str(d)]
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as e:
        raise HTTPException(501, f"打不开文件夹：{e}")
    return {"ok": True}


_GZIPPED: dict[tuple, bytes] = {}  # (file, mtime, size) -> its gzip, made once
GZIP_TYPES = (".js", ".css", ".html", ".json", ".webmanifest", ".svg")


class FreshStatic(StaticFiles):
    """Front-end files with "no-cache": the browser revalidates every load (an unchanged file is still a 304), so a
    plain reload picks up new code instead of mixing a cached old module with a newer server.

    Text files are compressed once per version of the file and kept, not again for every request: on a small server
    (one CPU) compressing the engraver (7.7 MB) for each new visitor held up everything else meanwhile. The response
    says it is compressed, so the GZip middleware leaves it alone; it keeps the file's ETag, so a revisit is still a
    304."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        f = getattr(response, "path", None)
        if (response.status_code != 200 or not f or not str(f).endswith(GZIP_TYPES)
                or "gzip" not in Headers(scope=scope).get("accept-encoding", "")):
            return response
        st = Path(f).stat()
        key = (str(f), st.st_mtime_ns, st.st_size)
        if key not in _GZIPPED:
            import gzip

            _GZIPPED[key] = await run_in_threadpool(lambda: gzip.compress(Path(f).read_bytes(), 6))
        headers = {k: v for k, v in response.headers.items() if k.lower() not in ("content-length", "content-encoding")}
        return Response(_GZIPPED[key], headers={**headers, "Content-Encoding": "gzip", "Vary": "Accept-Encoding"})


# the workspace page, with every module it imports named up front (<link rel="modulepreload">): the browser fetches
# them all at once instead of finding them one import level at a time (7 round trips on a far-away server)
MODULE_DIRS = ("core", "drums")


@app.get("/")
@app.get("/index.html")
def index_page():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    mods = sorted(p.relative_to(STATIC).as_posix() for d in MODULE_DIRS for p in (STATIC / d).glob("*.js"))
    links = "".join(f'  <link rel="modulepreload" href="{m}">\n' for m in mods)
    return Response(html.replace("<!-- modulepreload -->\n", links), media_type="text/html",
                    headers={"Cache-Control": "no-cache"})


app.mount("/", FreshStatic(directory=STATIC, html=True), name="static")
