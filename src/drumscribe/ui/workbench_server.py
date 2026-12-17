"""FastAPI application for the unified drumscribe workbench.

Serves the workbench front-end and the `/api/projects` / `/api/jobs` REST interface.  Every project is a
folder under `projects/` containing one `.dawproject`; auto-transcription runs as a background job of
`python -m drumscribe.transcribe` and writes directly into that project folder.
"""
from __future__ import annotations

import json
import os
import time
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from ..workbench.store import get_store

STATIC = Path(__file__).parent / "static" / "workbench"


@asynccontextmanager
async def _lifespan(_app):
    get_store().jobs.start()
    try:
        yield
    finally:
        get_store().jobs.stop()


app = FastAPI(title="drumscribe workbench", version="1.0", lifespan=_lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=5)


@app.middleware("http")
async def _read_only_guard(request: Request, call_next):
    if os.environ.get("DRUMSCRIBE_READ_ONLY") == "1" and request.method in ("POST", "PUT", "PATCH", "DELETE"):
        return JSONResponse({"detail": "只读模式：不能修改项目或提交任务"}, status_code=403)
    return await call_next(request)


def _store():
    return get_store()


def _err(e: Exception) -> HTTPException:
    if isinstance(e, KeyError):
        return HTTPException(404, f"未找到：{e.args[0] if e.args else ''}")
    if isinstance(e, FileNotFoundError):
        return HTTPException(400, f"文件不存在：{e}")
    if isinstance(e, (ValueError, zipfile.BadZipFile)):
        return HTTPException(400, str(e))
    return HTTPException(500, f"{type(e).__name__}: {e}")


GUIDE = {
    "name": "drumscribe workbench",
    "summary": "Open and play DAWproject projects in the browser and run automatic transcription. "
               "Everything is reachable through /api/projects and /api/jobs.",
    "python_client": "from drumscribe.workbench import WorkbenchClient; wb = WorkbenchClient('http://127.0.0.1:8768')",
    "cli": "python -m drumscribe.workbench --help",
    "endpoints": [
        {"method": "GET", "path": "/api/guide", "description": "this document"},
        {"method": "GET", "path": "/api/projects", "description": "list projects and jobs"},
        {"method": "POST", "path": "/api/projects", "body": {"audio_path": "path to audio file or folder",
                                                              "title": "optional", "options": {"drums": True}}},
        {"method": "POST", "path": "/api/projects/upload?filename=song.flac&title=Song",
         "description": "raw audio bytes in the request body; creates a project and starts transcription"},
        {"method": "POST", "path": "/api/projects/import?filename=Song.dawproject",
         "description": "raw .dawproject bytes in the request body; registers an existing project"},
        {"method": "GET", "path": "/api/projects/{project_id}", "description": "parsed project model (tracks, clips, notes, tempo, markers)"},
        {"method": "GET", "path": "/api/projects/{project_id}/dawproject", "description": "download the .dawproject archive"},
        {"method": "GET", "path": "/api/projects/{project_id}/audio/{audio_path}",
         "description": "audio stream from the .dawproject archive (path as listed in the project model)"},
        {"method": "GET", "path": "/api/projects/{project_id}/peaks/{audio_path}", "description": "waveform peaks JSON"},
        {"method": "GET", "path": "/api/projects/{project_id}/analysis", "description": "list analysis sidecars"},
        {"method": "GET", "path": "/api/projects/{project_id}/analysis/{name}", "description": "one analysis JSON/Markdown file"},
        {"method": "GET", "path": "/api/projects/{project_id}/review?part=&severity=&kind=", "description": "active-critic review queue"},
        {"method": "GET", "path": "/api/projects/{project_id}/artifacts", "description": "MIDI, scores, Serum patches, report, log"},
        {"method": "GET", "path": "/api/projects/{project_id}/file/{relative_path}", "description": "download a sidecar artifact"},
        {"method": "POST", "path": "/api/projects/{project_id}/retranscribe", "description": "re-run transcription for this project"},
        {"method": "GET", "path": "/api/jobs", "description": "all transcription jobs"},
        {"method": "GET", "path": "/api/jobs/{job_id}", "description": "job status, progress, error and log tail"},
        {"method": "POST", "path": "/api/jobs/{job_id}/cancel", "description": "cancel a queued/running job"},
    ],
}


@app.get("/api/health")
def health():
    return {"ok": True, "projects_root": str(_store().root), "read_only": os.environ.get("DRUMSCRIBE_READ_ONLY") == "1"}


@app.get("/api/guide")
def guide():
    return {**GUIDE, "projects_root": str(_store().root)}


@app.get("/api/projects")
def list_projects():
    st = _store()
    return {"projects": st.list_projects(), "jobs": st.jobs.list(), "projects_root": str(st.root)}


@app.post("/api/projects")
async def create_project(request: Request):
    try:
        body = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"JSON body required: {exc}") from exc
    if not isinstance(body, dict) or not body.get("audio_path"):
        raise HTTPException(400, "audio_path is required")
    try:
        pid, job = _store().create_from_path(body["audio_path"], title=body.get("title"),
                                             options=body.get("options") if isinstance(body.get("options"), dict) else None)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    return JSONResponse({"project_id": pid, "job": job}, status_code=202)


@app.post("/api/projects/upload")
async def upload_project(request: Request, filename: str = "audio.flac", title: str | None = None,
                         options: str | None = None):
    data = await request.body()
    if not data:
        raise HTTPException(400, "empty upload")
    opts = None
    if options:
        try:
            parsed = json.loads(options)
            opts = parsed if isinstance(parsed, dict) else None
        except ValueError as exc:
            raise HTTPException(400, f"options must be JSON: {exc}") from exc
    try:
        pid, job = _store().create_from_upload(filename, data, title=title, options=opts)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    return JSONResponse({"project_id": pid, "job": job}, status_code=202)


@app.post("/api/projects/import")
async def import_project(request: Request, filename: str = "project.dawproject", title: str | None = None):
    data = await request.body()
    if not data:
        raise HTTPException(400, "empty upload")
    try:
        model = _store().import_dawproject(filename, data, title=title)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    return JSONResponse({"project_id": model["id"], "project": model}, status_code=201)


@app.get("/api/projects/{project_id}")
def get_project(project_id: str):
    try:
        return _store().load(project_id)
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


@app.get("/api/projects/{project_id}/audio/{audio_path:path}")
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
    return data


@app.get("/api/projects/{project_id}/review")
def project_review(project_id: str, part: str = "", kind: str = "", severity: str = "", limit: int = 500):
    try:
        return _store().review(project_id, part=part, kind=kind, severity=severity, limit=limit)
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
def project_file(project_id: str, rel: str):
    try:
        p = _store().sidecar_file(project_id, rel)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    return FileResponse(p, filename=p.name)


@app.post("/api/projects/{project_id}/retranscribe")
async def retranscribe(project_id: str, request: Request):
    options = None
    try:
        raw = await request.body()
        if raw:
            body = await request.json()
            if isinstance(body, dict):
                options = body.get("options") if isinstance(body.get("options"), dict) else body or None
    except Exception:
        options = None
    try:
        job = _store().retranscribe(project_id, options=options)
    except Exception as exc:  # noqa: BLE001
        raise _err(exc) from exc
    return JSONResponse({"project_id": project_id, "job": job}, status_code=202)


@app.get("/api/jobs")
def list_jobs():
    return {"jobs": _store().jobs.list(), "now": time.time()}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    job = _store().jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "unknown job")
    return job


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    job = _store().jobs.cancel(job_id)
    if job is None:
        raise HTTPException(404, "unknown job")
    return job


@app.get("/", response_class=HTMLResponse)
@app.get("/index.html", response_class=HTMLResponse)
def index():
    p = STATIC / "index.html"
    if not p.exists():
        return HTMLResponse("<h1>drumscribe workbench</h1>")
    return HTMLResponse(p.read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})


if STATIC.is_dir():
    app.mount("/static", StaticFiles(directory=STATIC), name="workbench-static")
