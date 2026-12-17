"""FastAPI application for the unified drumscribe workbench.

Serves the workbench front-end and the `/api/projects` / `/api/jobs` REST interface. Every project is a
folder under `projects/` containing one `.dawproject`; auto-transcription runs as a background job of
`python -m drumscribe.transcribe` and writes directly into that project folder. Tracks and MIDI notes can
be edited through `/api/projects/{id}/tracks...` and re-rendered into MIDI, MusicXML/PDF, preview audio
and the `.dawproject` archive through `/api/projects/{id}/render`.
"""
from __future__ import annotations

import json
import mimetypes
import os
import time
from urllib.parse import quote
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from xml.etree import ElementTree as ET

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from ..workbench.rebuild import REBUILD_TARGETS
from ..workbench.store import PIPELINE_OPTIONS, REQUEST_TOKEN, ProjectBusyError, get_store

STATIC = Path(__file__).parent / "static" / "workbench"
MAX_UPLOAD_BYTES = 512 * 1024 * 1024
MAX_IMPORT_BYTES = 2 * 1024 * 1024 * 1024


@asynccontextmanager
async def _lifespan(_app):
    get_store().jobs.start()
    try:
        yield
    finally:
        get_store().jobs.stop()


app = FastAPI(title="drumscribe workbench", version="1.0", lifespan=_lifespan,
              description="Open/play DAWproject projects, run automatic transcription, edit tracks/MIDI notes "
                          "and re-render derived artifacts. See /api/guide for the complete capability manifest.")
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=5)


@app.middleware("http")
async def _read_only_guard(request: Request, call_next):
    if os.environ.get("DRUMSCRIBE_READ_ONLY") == "1" and request.method in ("POST", "PUT", "PATCH", "DELETE"):
        return JSONResponse({"detail": "只读模式：不能修改项目或提交任务"}, status_code=403)
    return await call_next(request)


@app.middleware("http")
async def _agent_token_context(request: Request, call_next):
    ticket = REQUEST_TOKEN.set(request.headers.get("x-drumscribe-token"))
    try:
        return await call_next(request)
    finally:
        REQUEST_TOKEN.reset(ticket)


def _store():
    return get_store()


def _err(e: Exception) -> HTTPException:
    if isinstance(e, ProjectBusyError):
        return HTTPException(409, str(e))
    if isinstance(e, KeyError):
        return HTTPException(404, f"未找到：{e.args[0] if e.args else ''}")
    if isinstance(e, FileNotFoundError):
        return HTTPException(400, f"文件不存在：{e}")
    if isinstance(e, (ValueError, zipfile.BadZipFile, ET.ParseError)):
        return HTTPException(400, str(e))
    return HTTPException(500, f"{type(e).__name__}: {e}")


async def _read_limited(request: Request, limit: int) -> bytes:
    cl = request.headers.get("content-length")
    if cl:
        try:
            if int(cl) > limit:
                raise HTTPException(413, f"请求体太大（上限 {limit // (1024 * 1024)} MB）")
        except ValueError:
            pass
    buf = bytearray()
    async for chunk in request.stream():
        buf.extend(chunk)
        if len(buf) > limit:
            raise HTTPException(413, f"请求体太大（上限 {limit // (1024 * 1024)} MB）")
    return bytes(buf)


# ---------------------------------------------------------------- request models (also drive OpenAPI)

class ProjectCreate(BaseModel):
    audio_path: str = Field(description="existing local audio file or stem folder path")
    title: str | None = None
    options: dict | None = Field(None, description="pipeline options; see /api/guide#pipeline_options")


class ProjectUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(None, min_length=1, max_length=200)
    artist: str | None = Field(None, max_length=200)


class TrackUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    volume: float | None = Field(None, ge=0, le=2)
    pan: float | None = Field(None, ge=0, le=1)
    mute: bool | None = None
    color: str | None = Field(None, max_length=32)


class NoteInput(BaseModel):
    time: float = Field(ge=0, description="project beat")
    duration: float = Field(gt=0, le=4096, description="length in beats")
    pitch: int = Field(ge=0, le=127, description="MIDI note number")
    velocity: float = Field(90, ge=0, le=127)
    channel: int = Field(0, ge=0, le=15)


class NotesReplace(BaseModel):
    notes: list[NoteInput] = Field(max_length=5000)


class NotePatch(BaseModel):
    time: float | None = Field(None, ge=0)
    duration: float | None = Field(None, gt=0, le=4096)
    pitch: int | None = Field(None, ge=0, le=127)
    velocity: float | None = Field(None, ge=0, le=127)
    channel: int | None = Field(None, ge=0, le=15)


class NoteTransform(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["transpose", "shift_time", "scale_velocity", "quantize", "delete_range"]
    start_beat: float | None = Field(None, ge=0, description="range start (inclusive), project beat")
    end_beat: float | None = Field(None, description="range end (exclusive), project beat")
    semitones: int | None = Field(None, ge=-127, le=127)
    delta_beats: float | None = Field(None, ge=-4096, le=4096)
    factor: float | None = Field(None, ge=0, le=4)
    offset: float | None = Field(None, ge=-127, le=127)
    grid_beats: float | None = Field(None, gt=0, le=64)
    strength: float | None = Field(None, ge=0, le=1)


class RenderRequest(BaseModel):
    targets: list[str] | None = Field(None, description=f"subset of {list(REBUILD_TARGETS)}")
    track_ids: list[str] | None = None


class RetranscribeRequest(BaseModel):
    options: dict | None = None


class ReviewDecision(BaseModel):
    id: str = Field(pattern=r"^r\d+$")
    decision: Literal["accepted", "rejected", "open"]
    note: str | None = Field(None, max_length=500)
    reason: str | None = Field(None, max_length=500)
    source: str | None = Field(None, max_length=64)


class ReviewDecisions(BaseModel):
    decisions: list[ReviewDecision] = Field(min_length=1)


class NoteOps(BaseModel):
    ops: list[dict] = Field(min_length=1, max_length=2000)


class ScoreRequest(BaseModel):
    track_id: str
    ops: list[dict] | None = None
    candidate_notes: list[NoteInput] | None = None
    bar_start: int | None = Field(None, ge=1)
    bar_end: int | None = Field(None, ge=1)


class StageRunRequest(BaseModel):
    params: dict | None = None
    dry_run: bool = False


class AgentRestoreRequest(BaseModel):
    job_id: str


GUIDE = {
    "name": "drumscribe workbench",
    "summary": "Open/play DAWproject projects, run automatic transcription, inspect/audition audio, edit tracks "
               "and MIDI notes (including range transforms), and re-render derived MIDI, MusicXML/PDF, preview "
               "audio and DAWproject archives. Everything is reachable through /api/projects and /api/jobs; "
               "/openapi.json and /docs carry request schemas.",
    "python_client": "from drumscribe.workbench import WorkbenchClient; wb = WorkbenchClient('http://127.0.0.1:8768')",
    "cli": "python -m drumscribe.workbench --help",
    "mcp": "python -m drumscribe.workbench.mcp --url http://127.0.0.1:8768",
    "state_model": {
        "canonical": "the .dawproject archive; edits are stored in edits.json as a revisioned overlay and applied on read",
        "revision": "integer; increments on every track/note edit; render records the revision it rebuilt",
        "needs_render": "true when revision > render_state.revision or the last render was partial; call POST /render (default targets, or an explicit full target list) to rebuild derived files",
        "stale": "artifacts that are behind the current revision or could not be rebuilt",
    },
    "pipeline_options": PIPELINE_OPTIONS,
    "render_targets": list(REBUILD_TARGETS),
    "edit_semantics": {
        "notes": "times and durations are in project beats; pitch 0..127; velocity 0..127; channel 0..15; "
                 "PUT replaces all notes of a MIDI track, POST adds one, PATCH/DELETE address a sorted index; "
                 "POST /notes/transform applies one range edit [start_beat, end_beat): transpose, shift_time, "
                 "scale_velocity, quantize or delete_range",
        "tracks": "name, volume 0..2, pan 0..1, mute, color",
        "review": "GET /review items have id r0..rN and decision open|accepted|rejected (plus optional note, "
                  "decided_by); POST /review/decisions stores decisions and optional note/reason/source",
        "audio": "GET /inspect/{path} returns file-level metrics (peak/rms/crest dBFS, clipping, active span, stereo, "
                 "6-band spectrum, per-second segments); GET /audition/{path} returns a 16-bit WAV slice; "
                 "path is the audio/... path from the project model",
        "agent": "AI review agent jobs run in their own thread; while an agent job is active external writes get "
                 "409, the agent process writes with X-Drumscribe-Token. Options key 'agent': true on a new "
                 "transcription auto-starts the agent job after the pipeline completes. Local CLI command config: "
                 "agent.local.json (gitignored) or DRUMSCRIBE_AGENT_CMD.",
    },
    "endpoints": [
        {"method": "GET", "path": "/api/health", "description": "server health, projects_root, read_only"},
        {"method": "GET", "path": "/api/guide", "description": "this document"},
        {"method": "GET", "path": "/openapi.json", "description": "OpenAPI 3 schema (also /docs)"},
        {"method": "GET", "path": "/api/projects", "description": "list projects and jobs"},
        {"method": "POST", "path": "/api/projects", "body": "ProjectCreate",
         "description": "create a project from an existing local path and start transcription"},
        {"method": "POST", "path": "/api/projects/upload?filename=song.flac&title=Song&options=<urlencoded JSON>",
         "description": "raw audio bytes (max 512 MB); creates a project and starts transcription"},
        {"method": "POST", "path": "/api/projects/import?filename=Song.dawproject&title=Song",
         "description": "raw .dawproject ZIP bytes (max 2 GB); registers an existing project"},
        {"method": "PATCH", "path": "/api/projects/{project_id}", "body": "ProjectUpdate",
         "description": "update project title/artist in meta.json and archive metadata.xml"},
        {"method": "DELETE", "path": "/api/projects/{project_id}",
         "description": "delete a project folder and its terminal job records (409 while a job is active)"},
        {"method": "GET", "path": "/api/projects/{project_id}",
         "description": "parsed project model (tracks, clips, notes with ids, tempo, markers, revision, needs_render, stale, artifacts)"},
        {"method": "GET", "path": "/api/projects/{project_id}/tracks", "description": "tracks and revision"},
        {"method": "PATCH", "path": "/api/projects/{project_id}/tracks/{track_id}", "body": "TrackUpdate",
         "description": "update track name/volume/pan/mute/color; returns project, track and revision"},
        {"method": "PUT", "path": "/api/projects/{project_id}/tracks/{track_id}/notes", "body": "NotesReplace",
         "description": "replace all notes of a MIDI track"},
        {"method": "POST", "path": "/api/projects/{project_id}/tracks/{track_id}/notes", "body": "NoteInput",
         "description": "add one note to a MIDI track"},
        {"method": "PATCH", "path": "/api/projects/{project_id}/tracks/{track_id}/notes/{index}", "body": "NotePatch",
         "description": "patch one note (index in the sorted notes list from GET project)"},
        {"method": "DELETE", "path": "/api/projects/{project_id}/tracks/{track_id}/notes/{index}",
         "description": "delete one note"},
        {"method": "POST", "path": "/api/projects/{project_id}/tracks/{track_id}/notes/transform",
         "body": "NoteTransform",
         "description": "range note edit (start_beat inclusive, end_beat exclusive): transpose, shift_time, "
                        "scale_velocity, quantize, delete_range; returns track, changed count and revision"},
        {"method": "GET", "path": "/api/projects/{project_id}/tracks/{track_id}/notes?start_beat=&end_beat=",
         "description": "filtered notes of one MIDI track (project beats)"},
        {"method": "POST", "path": "/api/projects/{project_id}/tracks/{track_id}/notes/ops", "body": "NoteOps",
         "description": "batch note ops in one revision: replace_range / add / update / delete"},
        {"method": "GET", "path": "/api/projects/{project_id}/diagnose?part=&bar_start=&bar_end=",
         "description": "agent diagnosis: active-edit audit, repeated-bar pattern outliers + evidence, "
                        "coverage gaps/missing onsets, review/audit summary"},
        {"method": "POST", "path": "/api/projects/{project_id}/score", "body": "ScoreRequest",
         "description": "counterfactual score current vs candidate notes (ops or candidate_notes) with "
                        "audio evidence; lower is better"},
        {"method": "GET", "path": "/api/projects/{project_id}/brief", "description": "compact agent brief + stage catalog"},
        {"method": "GET", "path": "/api/projects/{project_id}/stages", "description": "selective stage rerun catalog"},
        {"method": "POST", "path": "/api/projects/{project_id}/stages/{stage}/run", "body": "StageRunRequest",
         "description": "rerun one pipeline stage (dry_run=true returns candidate notes without writing); "
                        "stages: drums_fine, drums, bass, vocals, chords, active, sections, key"},
        {"method": "POST", "path": "/api/projects/{project_id}/agent", "status_code": "202",
         "description": "start an AI review/correction agent job for this project"},
        {"method": "POST", "path": "/api/projects/{project_id}/agent/report",
         "description": "persist the agent's structured report (analysis/agent_report.json + .md)"},
        {"method": "POST", "path": "/api/projects/{project_id}/agent/restore", "body": "AgentRestoreRequest",
         "description": "restore edits/sidecars from the pre-agent backup and re-render"},
        {"method": "POST", "path": "/api/projects/{project_id}/render", "body": "RenderRequest (optional)",
         "description": "rebuild dawproject, preview, midi, musicxml, pdf (targets subset); returns rebuilt/warnings/stale/project"},
        {"method": "GET", "path": "/api/projects/{project_id}/dawproject", "description": "download the .dawproject archive"},
        {"method": "GET", "path": "/api/projects/{project_id}/audio/{audio_path}",
         "description": "audio stream from the .dawproject archive (path as listed in the project model; supports HEAD/Range)"},
        {"method": "GET", "path": "/api/projects/{project_id}/peaks/{audio_path}?columns=1200", "description": "waveform peaks JSON"},
        {"method": "GET", "path": "/api/projects/{project_id}/inspect/{audio_path}?start_seconds=&end_seconds=&segment_seconds=1.0",
         "description": "file-level audio telemetry: peak/rms/crest dBFS, clipping, active span, stereo, 6-band spectrum, segments"},
        {"method": "GET", "path": "/api/projects/{project_id}/audition/{audio_path}?start_seconds=&end_seconds=",
         "description": "16-bit PCM WAV audition slice of an archive audio entry (cached)"},
        {"method": "GET", "path": "/api/projects/{project_id}/analysis", "description": "list analysis sidecars"},
        {"method": "GET", "path": "/api/projects/{project_id}/analysis/{name}", "description": "one analysis JSON or Markdown/plain-text file"},
        {"method": "GET", "path": "/api/projects/{project_id}/review?part=&severity=&kind=&limit=", "description": "review queue items with id/decision"},
        {"method": "POST", "path": "/api/projects/{project_id}/review/decisions", "body": "ReviewDecisions",
         "description": "persist accepted/rejected/open decisions for review items"},
        {"method": "GET", "path": "/api/projects/{project_id}/artifacts", "description": "recursive listing of project files with kind/size/url"},
        {"method": "GET", "path": "/api/projects/{project_id}/file/{rel}", "description": "download a project file (artifact, audio, report, logs, meta)"},
        {"method": "POST", "path": "/api/projects/{project_id}/retranscribe", "body": "RetranscribeRequest (optional)",
         "description": "re-run the full transcription pipeline from the recorded source audio; replaces generated outputs, manual edits (edits.json) and review decisions"},
        {"method": "GET", "path": "/api/jobs", "description": "all transcription jobs"},
        {"method": "GET", "path": "/api/jobs/{job_id}", "description": "job status, progress, error, log_tail, log_url"},
        {"method": "GET", "path": "/api/jobs/{job_id}/log", "description": "full job log (text/plain)"},
        {"method": "POST", "path": "/api/jobs/{job_id}/cancel", "description": "cancel a queued/running job"},
    ],
}


@app.get("/api/health")
def health():
    return {"ok": True, "projects_root": str(_store().root),
            "read_only": os.environ.get("DRUMSCRIBE_READ_ONLY") == "1"}


@app.get("/api/guide")
def guide():
    return {**GUIDE, "projects_root": str(_store().root),
            "read_only": os.environ.get("DRUMSCRIBE_READ_ONLY") == "1"}


@app.get("/api/projects")
def list_projects():
    st = _store()
    return {"projects": st.list_projects(), "jobs": _job_dicts(st.jobs.list()), "projects_root": str(st.root)}


@app.post("/api/projects", status_code=202)
def create_project(body: ProjectCreate):
    try:
        pid, job = _store().create_from_path(body.audio_path, title=body.title, options=body.options)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    return {"project_id": pid, "job": job}


@app.post("/api/projects/upload", status_code=202)
async def upload_project(request: Request, filename: str = "audio.flac", title: str | None = None,
                         options: str | None = None):
    data = await _read_limited(request, MAX_UPLOAD_BYTES)
    if not data:
        raise HTTPException(400, "empty upload")
    opts = None
    if options:
        try:
            parsed = json.loads(options)
        except ValueError as exc:
            raise HTTPException(400, f"options must be URL-encoded JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise HTTPException(400, "options must be a JSON object")
        opts = parsed
    try:
        pid, job = _store().create_from_upload(filename, data, title=title, options=opts)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    return {"project_id": pid, "job": job}


@app.post("/api/projects/import", status_code=201)
async def import_project(request: Request, filename: str = "project.dawproject", title: str | None = None):
    data = await _read_limited(request, MAX_IMPORT_BYTES)
    if not data:
        raise HTTPException(400, "empty upload")
    try:
        model = _store().import_dawproject(filename, data, title=title)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    return {"project_id": model["id"], "project": model}


@app.get("/api/projects/{project_id}")
def get_project(project_id: str):
    try:
        return _store().load(project_id)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@app.patch("/api/projects/{project_id}")
def update_project(project_id: str, body: ProjectUpdate):
    try:
        return _store().update_project(project_id, body.model_dump(exclude_unset=True))
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: str):
    try:
        return _store().delete_project(project_id)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@app.get("/api/projects/{project_id}/tracks")
def get_tracks(project_id: str):
    try:
        model = _store().load(project_id)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    return {"revision": model.get("revision", 0), "tracks": model["tracks"],
            "needs_render": model.get("needs_render", False), "stale": model.get("stale", [])}


@app.patch("/api/projects/{project_id}/tracks/{track_id}")
def patch_track(project_id: str, track_id: str, body: TrackUpdate):
    patch = body.model_dump(exclude_unset=True)
    try:
        res = _store().update_track(project_id, track_id, patch)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    proj = res["project"]
    res.update(needs_render=proj.get("needs_render", False), stale=proj.get("stale", []))
    return res


@app.put("/api/projects/{project_id}/tracks/{track_id}/notes")
def replace_notes(project_id: str, track_id: str, body: NotesReplace):
    try:
        res = _store().set_notes(project_id, track_id, [n.model_dump() for n in body.notes])
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    proj = res["project"]
    res.update(needs_render=proj.get("needs_render", False), stale=proj.get("stale", []))
    return res


@app.post("/api/projects/{project_id}/tracks/{track_id}/notes", status_code=201)
def add_note(project_id: str, track_id: str, body: NoteInput):
    try:
        res = _store().add_note(project_id, track_id, body.model_dump())
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    proj = res["project"]
    res.update(needs_render=proj.get("needs_render", False), stale=proj.get("stale", []))
    return res


@app.patch("/api/projects/{project_id}/tracks/{track_id}/notes/{index}")
def patch_note(project_id: str, track_id: str, index: int, body: NotePatch):
    try:
        res = _store().update_note(project_id, track_id, index, body.model_dump(exclude_unset=True))
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    proj = res["project"]
    res.update(needs_render=proj.get("needs_render", False), stale=proj.get("stale", []))
    return res


@app.delete("/api/projects/{project_id}/tracks/{track_id}/notes/{index}")
def delete_note(project_id: str, track_id: str, index: int):
    try:
        res = _store().delete_note(project_id, track_id, index)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    proj = res["project"]
    res.update(needs_render=proj.get("needs_render", False), stale=proj.get("stale", []))
    return res


@app.post("/api/projects/{project_id}/tracks/{track_id}/notes/transform")
def transform_notes(project_id: str, track_id: str, body: NoteTransform):
    try:
        res = _store().transform_notes(project_id, track_id, body.model_dump(exclude_unset=True))
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    proj = res["project"]
    res.update(needs_render=proj.get("needs_render", False), stale=proj.get("stale", []))
    return res


@app.get("/api/projects/{project_id}/tracks/{track_id}/notes")
def get_notes(project_id: str, track_id: str, start_beat: float | None = None, end_beat: float | None = None):
    try:
        return _store().get_notes(project_id, track_id, start_beat=start_beat, end_beat=end_beat)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@app.post("/api/projects/{project_id}/tracks/{track_id}/notes/ops")
def apply_note_edits(project_id: str, track_id: str, body: NoteOps):
    try:
        res = _store().apply_note_edits(project_id, track_id, body.ops)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    proj = res["project"]
    res.update(needs_render=proj.get("needs_render", False), stale=proj.get("stale", []))
    return res


@app.post("/api/projects/{project_id}/render")
def render_project(project_id: str, body: RenderRequest | None = None):
    targets = body.targets if body else None
    track_ids = body.track_ids if body else None
    try:
        return _store().render(project_id, targets=targets, track_ids=track_ids)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@app.get("/api/projects/{project_id}/dawproject")
def download_dawproject(project_id: str):
    try:
        p = _store().dawproject_path(project_id)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    if p is None:
        raise HTTPException(404, "project has no .dawproject yet")
    return FileResponse(p, filename=p.name, media_type="application/zip")


@app.api_route("/api/projects/{project_id}/audio/{audio_path:path}", methods=["GET", "HEAD"])
def project_audio(project_id: str, audio_path: str):
    try:
        path, media = _store().audio_entry(project_id, audio_path)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    return FileResponse(path, media_type=media, headers={"Cache-Control": "no-cache"})


@app.get("/api/projects/{project_id}/peaks/{audio_path:path}")
def project_peaks(project_id: str, audio_path: str, columns: int = 1200):
    try:
        return _store().peaks(project_id, audio_path, columns=columns)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@app.get("/api/projects/{project_id}/inspect/{audio_path:path}")
def project_inspect(project_id: str, audio_path: str, start_seconds: float | None = None,
                    end_seconds: float | None = None, segment_seconds: float = 1.0):
    try:
        return _store().inspect_audio(project_id, audio_path, start_seconds=start_seconds,
                                      end_seconds=end_seconds, segment_seconds=segment_seconds)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@app.get("/api/projects/{project_id}/audition/{audio_path:path}")
def project_audition(project_id: str, audio_path: str, start_seconds: float | None = None,
                     end_seconds: float | None = None):
    try:
        path = _store().audition_audio(project_id, audio_path, start_seconds=start_seconds,
                                       end_seconds=end_seconds)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    return FileResponse(path, media_type="audio/wav", headers={"Cache-Control": "no-cache"})


@app.get("/api/projects/{project_id}/analysis")
def project_analysis_list(project_id: str):
    try:
        _store().project_dir(project_id)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    return {"files": _store().analysis_files(project_id)}


@app.get("/api/projects/{project_id}/analysis/{name}")
def project_analysis(project_id: str, name: str):
    try:
        data = _store().read_analysis(project_id, name)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    if data is None:
        raise HTTPException(404, f"未找到分析文件：{name}")
    if isinstance(data, dict) and set(data) == {"text"} and name.lower().endswith((".md", ".txt")):
        return PlainTextResponse(data["text"], media_type="text/markdown; charset=utf-8")
    return data


@app.get("/api/projects/{project_id}/review")
def project_review(project_id: str, part: str = "", kind: str = "", severity: str = "", limit: int = 500):
    try:
        return _store().review(project_id, part=part, kind=kind, severity=severity, limit=limit)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@app.post("/api/projects/{project_id}/review/decisions")
def review_decisions(project_id: str, body: ReviewDecisions):
    try:
        res = _store().review_decide(project_id, [d.model_dump() for d in body.decisions])
        res["review"] = _store().review(project_id, limit=500)
        return res
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@app.get("/api/projects/{project_id}/diagnose")
def project_diagnose(project_id: str, part: str = "", bar_start: int | None = None,
                     bar_end: int | None = None):
    try:
        return _store().diagnose(project_id, part=part, bar_start=bar_start, bar_end=bar_end)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@app.post("/api/projects/{project_id}/score")
def project_score(project_id: str, body: ScoreRequest):
    try:
        cand = [n.model_dump() for n in body.candidate_notes] if body.candidate_notes is not None else None
        return _store().score_edit(project_id, body.track_id, ops=body.ops, candidate_notes=cand,
                                   bar_start=body.bar_start, bar_end=body.bar_end)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@app.get("/api/projects/{project_id}/brief")
def project_brief(project_id: str):
    try:
        return _store().agent_brief(project_id)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@app.get("/api/projects/{project_id}/stages")
def project_stages(project_id: str):
    try:
        _store().project_dir(project_id)
        return _store().list_stages()
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@app.post("/api/projects/{project_id}/stages/{stage}/run")
def project_run_stage(project_id: str, stage: str, body: StageRunRequest | None = None):
    params = body.params if body else None
    dry_run = body.dry_run if body else False
    try:
        return _store().rerun_stage(project_id, stage, params=params, dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@app.post("/api/projects/{project_id}/agent", status_code=202)
def project_start_agent(project_id: str):
    try:
        job = _store().start_agent(project_id)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    return {"project_id": project_id, "job": job}


@app.post("/api/projects/{project_id}/agent/report")
def project_agent_report(project_id: str, body: dict):
    try:
        return _store().finish_agent_session(project_id, body)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@app.post("/api/projects/{project_id}/agent/restore")
def project_agent_restore(project_id: str, body: AgentRestoreRequest):
    try:
        return _store().restore_agent_state(project_id, body.job_id)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc


@app.get("/api/projects/{project_id}/artifacts")
def project_artifacts(project_id: str):
    try:
        _store().project_dir(project_id)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    return {"artifacts": _store().artifacts(project_id)}


@app.get("/api/projects/{project_id}/file/{rel:path}")
def project_file(project_id: str, rel: str, inline: bool = False):
    try:
        p = _store().sidecar_file(project_id, rel)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    if inline:
        ext = p.suffix.lower()
        media = {"md": "text/markdown; charset=utf-8", "txt": "text/plain; charset=utf-8",
                 "json": "application/json; charset=utf-8", "pdf": "application/pdf",
                 "musicxml": "application/vnd.recordare.musicxml+xml"}.get(ext.lstrip("."))
        media = media or mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        headers = {"Content-Disposition": f"inline; filename*=UTF-8''{quote(p.name)}"}
        return FileResponse(p, media_type=media, headers=headers)
    return FileResponse(p, filename=p.name)


@app.post("/api/projects/{project_id}/retranscribe", status_code=202)
def retranscribe(project_id: str, body: RetranscribeRequest | None = None):
    options = body.options if body else None
    try:
        job = _store().retranscribe(project_id, options=options)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    return {"project_id": project_id, "job": job}


@app.get("/api/jobs")
def list_jobs():
    return {"jobs": _job_dicts(_store().jobs.list()), "now": time.time()}


def _public_job(j: dict) -> dict:
    d = dict(j)
    d.pop("token", None)
    d.pop("limits", None)
    d["log_url"] = f"/api/jobs/{d['id']}/log"
    return d


def _job_dicts(jobs: list[dict]) -> list[dict]:
    return [_public_job(j) for j in jobs]


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    job = _store().jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "unknown job")
    return _public_job(job)


@app.get("/api/jobs/{job_id}/log")
def get_job_log(job_id: str):
    text = _store().job_log(job_id)
    if text is None:
        raise HTTPException(404, "unknown job")
    return PlainTextResponse(text, media_type="text/plain; charset=utf-8")


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    job = _store().jobs.cancel(job_id)
    if job is None:
        raise HTTPException(404, "unknown job")
    return _public_job(job)


@app.get("/", response_class=HTMLResponse)
@app.get("/index.html", response_class=HTMLResponse)
def index():
    p = STATIC / "index.html"
    if not p.exists():
        return HTMLResponse("<h1>drumscribe workbench</h1>")
    return HTMLResponse(p.read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})


if STATIC.is_dir():
    app.mount("/static", StaticFiles(directory=STATIC), name="workbench-static")
