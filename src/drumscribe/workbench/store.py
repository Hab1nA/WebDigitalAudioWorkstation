"""Project store + background transcription jobs for the workbench.

One folder per project under `projects/<id>/`, holding a `.dawproject` archive plus optional
sidecars (`analysis/`, `midi/`, `scores/`, `serum/`, `report.md`).  The store turns any
`.dawproject` into the JSON model returned by `/api/projects/{id}` and runs the transcription
pipeline (`python -m drumscribe.transcribe`) as a subprocess for new songs.
"""
from __future__ import annotations

import contextvars
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np

from ..project import beat_to_seconds, parse_dawproject
from ..core import paths as core_paths

AUDIO_EXT = (".flac", ".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".aiff", ".aif")
_ACTIVE = ("queued", "running")
_BAD_NAME = re.compile(r'[\x00-\x1f/\\:*?"<>|#%]+')
_STAGE_RE = re.compile(r"^\[(\d+)/7\]")

# Request-scoped agent token (set by the HTTP middleware from X-Drumscribe-Token).
REQUEST_TOKEN: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "drumscribe_request_token", default=None)


def slug(value: str, limit: int = 60) -> str:
    s = _BAD_NAME.sub(" ", str(value or "")).strip(" ._")
    s = re.sub(r"\s+", " ", s)
    return (s[:limit].strip(" ._") or "project")


def _atomic_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex[:8] + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


BOOL_OPTIONS = ("drums", "bass", "vocals", "chords", "serum", "active", "pdf", "sections",
                "game", "mvsep_drumsep", "reuse_game", "btc", "agent")
PIPELINE_OPTIONS = {
    "drums": {"type": "boolean", "default": True, "cli": "--no-drums"},
    "bass": {"type": "boolean", "default": True, "cli": "--no-bass"},
    "vocals": {"type": "boolean", "default": True, "cli": "--no-vocals"},
    "chords": {"type": "boolean", "default": True, "cli": "--no-chords"},
    "serum": {"type": "boolean", "default": True, "cli": "--no-serum"},
    "active": {"type": "boolean", "default": True, "cli": "--no-active"},
    "pdf": {"type": "boolean", "default": True, "cli": "--no-pdf"},
    "sections": {"type": "boolean", "default": True, "cli": "--no-sections"},
    "game": {"type": "boolean", "default": True, "cli": "--no-game", "description": "GAME vocal model; false uses SwiftF0"},
    "mvsep_drumsep": {"type": "boolean", "default": True, "cli": "--no-mvsep-drumsep"},
    "reuse_game": {"type": "boolean", "default": False, "cli": "--reuse-game"},
    "btc": {"type": "boolean", "default": True, "cli": "--no-btc", "description": "BTC chords; false uses chroma backend"},
    "start_bar": {"type": "integer", "min": 1, "max": 64, "default": 5, "cli": "--start-bar"},
    "audio_shift_ms": {"type": "number", "default": 0, "cli": "--audio-shift-ms"},
    "sample_rate": {"type": "integer", "min": 0, "max": 192000, "default": 44100, "cli": "--sample-rate"},
    "artist": {"type": "string", "maxLength": 200, "default": "", "cli": "--artist"},
    "agent": {"type": "boolean", "default": True,
              "description": "after transcription, launch the ZCode AI review/correction agent"},
}


def normalize_options(options: dict | None) -> dict:
    """Validate and normalize pipeline options; unknown keys or wrong types are rejected."""
    if options is None:
        return {}
    if not isinstance(options, dict):
        raise ValueError("options must be a JSON object")
    unknown = sorted(set(options) - set(PIPELINE_OPTIONS) - {"no_btc", "reference_source"})
    if unknown:
        raise ValueError(f"unknown option(s): {', '.join(unknown)}")
    out: dict = {}
    for key in BOOL_OPTIONS:
        if key in options:
            if not isinstance(options[key], bool):
                raise ValueError(f"option '{key}' must be a boolean")
            out[key] = options[key]
    if "no_btc" in options:
        if not isinstance(options["no_btc"], bool):
            raise ValueError("option 'no_btc' must be a boolean")
        if "btc" in out and out["btc"] == options["no_btc"]:
            raise ValueError("options 'btc' and 'no_btc' conflict")
        out["btc"] = not options["no_btc"]
    if "start_bar" in options:
        v = options["start_bar"]
        if isinstance(v, bool) or not isinstance(v, int) or not (1 <= v <= 64):
            raise ValueError("option 'start_bar' must be an integer 1..64")
        out["start_bar"] = v
    if "audio_shift_ms" in options:
        v = options["audio_shift_ms"]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not np.isfinite(v) or abs(float(v)) > 5000:
            raise ValueError("option 'audio_shift_ms' must be a number within ±5000 ms")
        out["audio_shift_ms"] = float(v)
    if "sample_rate" in options:
        v = options["sample_rate"]
        if isinstance(v, bool) or not isinstance(v, int) or v != 0 and not (8000 <= v <= 192000):
            raise ValueError("option 'sample_rate' must be 0 or 8000..192000")
        out["sample_rate"] = v
    if "artist" in options:
        v = options["artist"]
        if not isinstance(v, str) or len(v) > 200:
            raise ValueError("option 'artist' must be a string (max 200 chars)")
        out["artist"] = v
    if "reference_source" in options:
        v = options["reference_source"]
        if not isinstance(v, str) or not Path(v).exists():
            raise ValueError("option 'reference_source' must be an existing path")
        out["reference_source"] = v
    return out


from .edit_ops import EditMixin  # noqa: E402
from .audio import AudioMixin  # noqa: E402
from .agent_tools import AgentToolsMixin  # noqa: E402


class ProjectBusyError(RuntimeError):
    """Raised when a transcription job is running for a project and a mutation/render is attempted."""


def _terminate_process(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=15)
        else:
            import signal
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except Exception:  # noqa: BLE001
        try:
            proc.terminate()
        except OSError:
            pass


class JobManager:
    """Single-worker subprocess queue for transcription runs (persisted in `<projects>/_jobs.json`)."""

    def __init__(self, root: Path):
        self.root = root
        self._lock = threading.RLock()
        self._wake = threading.Condition(self._lock)
        self._jobs: list[dict] = []
        self._procs: dict[str, subprocess.Popen] = {}
        self._loaded = False
        self._started = False
        self._stopping = False
        self.on_done = None
        self.read_only = os.environ.get("DRUMSCRIBE_READ_ONLY") == "1"

    def _file(self) -> Path:
        return self.root / "_jobs.json"

    def _save(self) -> None:
        if self.read_only:
            return
        self.root.mkdir(parents=True, exist_ok=True)
        _atomic_json(self._file(), self._jobs)

    def load(self) -> None:
        with self._lock:
            if self._loaded:
                return
            self._loaded = True
            data = _read_json(self._file(), [])
            self._jobs = data if isinstance(data, list) else []
            for t in self._jobs:
                if t.get("status") in _ACTIVE:
                    t.update(status="failed", finished=time.time(),
                             error="服务重启时任务中断，可重新提交")
            self._save()

    def start(self) -> None:
        self.load()
        if self.read_only:
            return
        with self._lock:
            if self._started:
                return
            self._started = True
        threading.Thread(target=self._worker, name="workbench-jobs", daemon=True).start()

    def _worker(self) -> None:
        while True:
            with self._lock:
                if self._stopping:
                    return
                task = next((t for t in self._jobs
                             if t.get("status") == "queued" and t.get("kind", "transcribe") == "transcribe"), None)
                if task is None:
                    self._wake.wait(timeout=2.0)
                    continue
                task.update(status="running", started=time.time(), progress=0.0)
                self._save()
            self._run(task)

    def _stage_dir(self, task: dict) -> Path:
        return self.root / "_staging" / task["id"]

    def _command(self, task: dict) -> list[str]:
        stage = self._stage_dir(task)
        cmd = [sys.executable, "-u", "-m", "drumscribe.transcribe", str(task["source"]),
               "--out", str(stage), "--title", task.get("title") or task["project_id"]]
        opts = task.get("options") or {}
        for key, flag in (("drums", "--no-drums"), ("bass", "--no-bass"), ("vocals", "--no-vocals"),
                          ("chords", "--no-chords"), ("serum", "--no-serum"), ("active", "--no-active"),
                          ("pdf", "--no-pdf"), ("sections", "--no-sections"), ("game", "--no-game"),
                          ("mvsep_drumsep", "--no-mvsep-drumsep")):
            if key in opts and opts[key] is False:
                cmd.append(flag)
        if opts.get("reuse_game") is True:
            cmd.append("--reuse-game")
        if opts.get("btc") is False or opts.get("no_btc") is True:
            cmd.append("--no-btc")
        if "start_bar" in opts:
            cmd += ["--start-bar", str(int(opts["start_bar"]))]
        if "sample_rate" in opts:
            cmd += ["--sample-rate", str(int(opts["sample_rate"]))]
        if opts.get("audio_shift_ms"):
            cmd += ["--audio-shift-ms", str(float(opts["audio_shift_ms"]))]
        if opts.get("artist"):
            cmd += ["--artist", str(opts["artist"])]
        if opts.get("reference_source"):
            cmd += ["--reference-source", str(opts["reference_source"])]
        return cmd

    def _run(self, task: dict) -> None:
        project_dir = self.root / task["project_id"]
        project_dir.mkdir(parents=True, exist_ok=True)
        logs_dir = project_dir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        log_path = logs_dir / f"{task['id']}.log"
        task["log_path"] = f"logs/{task['id']}.log"
        latest_path = project_dir / "job.log"
        stage = self._stage_dir(task)
        shutil.rmtree(stage, ignore_errors=True)
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["UV_OFFLINE"] = env.get("UV_OFFLINE", "1")
        popen_kw = {}
        if os.name == "nt":
            popen_kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            popen_kw["start_new_session"] = True
        try:
            proc = subprocess.Popen(self._command(task), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace", bufsize=1,
                                    cwd=str(core_paths.CHECKOUT), env=env, **popen_kw)
        except OSError as exc:
            with self._lock:
                task.update(status="failed", finished=time.time(), error=f"无法启动扒谱程序：{exc}")
                self._save()
            return
        with self._lock:
            self._procs[task["id"]] = proc
            if task.get("cancel"):
                _terminate_process(proc)
        lines: list[str] = []
        last_save = 0.0
        try:
            with log_path.open("w", encoding="utf-8") as logf, latest_path.open("w", encoding="utf-8") as latest:
                for raw in proc.stdout:
                    line = raw.rstrip("\r\n").split("\r")[-1].rstrip()
                    if not line:
                        continue
                    logf.write(line + "\n")
                    logf.flush()
                    latest.write(line + "\n")
                    latest.flush()
                    lines.append(line)
                    if len(lines) > 400:
                        lines = lines[-400:]
                    m = _STAGE_RE.match(line)
                    with self._lock:
                        if m:
                            task["progress"] = min(0.99, int(m.group(1)) / 7.0)
                        task["log_tail"] = lines[-40:]
                        if time.time() - last_save > 0.5:
                            self._save()
                            last_save = time.time()
            code = proc.wait()
            try:
                proc.stdout.close()
            except OSError:
                pass
        except Exception as exc:  # noqa: BLE001
            _terminate_process(proc)
            with self._lock:
                self._procs.pop(task["id"], None)
                task.update(status="failed", finished=time.time(), error=f"任务异常：{exc}", log_tail=lines[-40:])
                self._save()
            shutil.rmtree(stage, ignore_errors=True)
            return
        with self._lock:
            self._procs.pop(task["id"], None)
            if task.get("cancel"):
                task.update(status="cancelled", finished=time.time(), log_tail=lines[-40:])
            elif code == 0 and any(stage.glob("*.dawproject")):
                try:
                    self._commit_staging(project_dir, stage)
                    task.update(status="done", finished=time.time(), progress=1.0, log_tail=lines[-40:], error=None)
                except Exception as exc:  # noqa: BLE001
                    task.update(status="failed", finished=time.time(),
                                error=f"提交结果失败：{type(exc).__name__}: {exc}"[:500], log_tail=lines[-40:])
            else:
                err = next((x for x in reversed(lines) if "Error" in x or "Traceback" in x), "")
                if not err and lines:
                    err = lines[-1]
                task.update(status="failed", finished=time.time(), error=f"exit {code}: {err}"[:500],
                            log_tail=lines[-40:])
            if task.get("status") != "done":
                shutil.rmtree(stage, ignore_errors=True)
            self._save()
            self._wake.notify_all()
        if task.get("status") == "done" and callable(self.on_done):
            try:
                self.on_done(dict(task))
            except Exception:  # noqa: BLE001
                pass

    def _commit_staging(self, project_dir: Path, stage: Path) -> None:
        """Replace generated outputs: clear old outputs, move staged results in."""
        keep = {"meta.json", "logs", "job.log"}
        for p in list(project_dir.iterdir()):
            if p.name in keep or p.name.startswith("source."):
                continue
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)
        for p in sorted(stage.iterdir()):
            dst = project_dir / p.name
            if dst.exists():
                if dst.is_dir():
                    shutil.rmtree(dst, ignore_errors=True)
                else:
                    dst.unlink(missing_ok=True)
            shutil.move(str(p), str(dst))
        shutil.rmtree(stage, ignore_errors=True)

    def submit(self, project_id: str, title: str, source: Path | str, *, options: dict | None = None) -> dict:
        self.load()
        json_opts = normalize_options(options)
        with self._lock:
            for t in self._jobs:
                if t.get("project_id") == project_id and t.get("status") in _ACTIVE:
                    raise ProjectBusyError(f"项目 {project_id} 已有任务在运行")
            task = {
                "id": uuid.uuid4().hex[:10],
                "project_id": project_id,
                "title": title,
                "kind": "transcribe",
                "source": str(Path(source).resolve()),
                "status": "queued",
                "created": time.time(),
                "started": None,
                "finished": None,
                "progress": 0.0,
                "error": None,
                "options": json_opts,
                "log_tail": [],
            }
            self._jobs.append(task)
            self._save()
            self._wake.notify_all()
        self.start()
        return self.get(task["id"])

    def add_agent_job(self, project_id: str, title: str, *, trigger_job: str | None = None,
                      limits: dict | None = None) -> dict:
        """Register an agent-review job; it runs in its own thread, not the transcription worker."""
        self.load()
        with self._lock:
            for t in self._jobs:
                if t.get("project_id") == project_id and t.get("status") in _ACTIVE:
                    raise ProjectBusyError(f"项目 {project_id} 已有任务在运行")
            task = {
                "id": uuid.uuid4().hex[:10],
                "project_id": project_id,
                "title": title,
                "kind": "agent",
                "source": "",
                "status": "running",
                "created": time.time(),
                "started": time.time(),
                "finished": None,
                "progress": 0.02,
                "error": None,
                "options": {},
                "log_tail": [],
                "token": uuid.uuid4().hex,
                "trigger_job": trigger_job,
                "limits": dict(limits or {}),
            }
            self._jobs.append(task)
            self._save()
        return dict(task)

    def update(self, job_id: str, **fields) -> dict | None:
        with self._lock:
            t = next((x for x in self._jobs if x["id"] == job_id), None)
            if t is None:
                return None
            t.update(fields)
            self._save()
            return dict(t)

    def set_proc(self, job_id: str, proc: subprocess.Popen) -> None:
        with self._lock:
            self._procs[job_id] = proc
            t = next((x for x in self._jobs if x["id"] == job_id), None)
            if t is not None and t.get("cancel"):
                _terminate_process(proc)

    def clear_proc(self, job_id: str) -> None:
        with self._lock:
            self._procs.pop(job_id, None)

    def get(self, job_id: str) -> dict | None:
        self.load()
        with self._lock:
            t = next((x for x in self._jobs if x["id"] == job_id), None)
            return dict(t) if t else None

    def list(self) -> list[dict]:
        self.load()
        with self._lock:
            return [dict(t) for t in sorted(self._jobs, key=lambda x: x.get("created") or 0, reverse=True)]

    def latest_for_project(self, project_id: str) -> dict | None:
        self.load()
        with self._lock:
            for t in sorted(self._jobs, key=lambda x: x.get("created") or 0, reverse=True):
                if t.get("project_id") == project_id:
                    return dict(t)
        return None

    def has_active(self, project_id: str) -> bool:
        self.load()
        with self._lock:
            return any(t.get("project_id") == project_id and t.get("status") in _ACTIVE for t in self._jobs)

    def forget_project(self, project_id: str) -> list[dict]:
        """Remove terminal job records for a deleted project; returns the removed records."""
        self.load()
        with self._lock:
            removed = [t for t in self._jobs if t.get("project_id") == project_id]
            if removed:
                self._jobs = [t for t in self._jobs if t.get("project_id") != project_id]
                self._save()
            return [dict(t) for t in removed]

    def wait_job(self, job_id: str, timeout: float = 0.0, poll: float = 0.2) -> dict:
        deadline = time.time() + timeout if timeout and timeout > 0 else None
        while True:
            j = self.get(job_id)
            if j is None:
                raise KeyError(job_id)
            if j.get("status") in ("done", "failed", "cancelled"):
                return j
            if deadline and time.time() > deadline:
                raise TimeoutError(f"job {job_id} still {j.get('status')}")
            time.sleep(poll)

    def cancel(self, job_id: str) -> dict | None:
        self.load()
        with self._lock:
            t = next((x for x in self._jobs if x["id"] == job_id), None)
            if t is None:
                return None
            if t["status"] == "queued":
                t.update(status="cancelled", finished=time.time())
            elif t["status"] == "running":
                t["cancel"] = True
                t["status"] = "cancelled"
                t["finished"] = time.time()
                _terminate_process(self._procs.get(job_id))
            self._save()
            return dict(t)

    def stop(self) -> None:
        with self._lock:
            self._stopping = True
            for p in self._procs.values():
                _terminate_process(p)
            self._wake.notify_all()


class ProjectStore(EditMixin, AgentToolsMixin, AudioMixin):
    def __init__(self, root: Path | None = None):
        self.root = Path(root or os.environ.get("DRUMSCRIBE_PROJECTS")
                         or (core_paths.CHECKOUT / "projects")).expanduser().resolve()
        self.read_only = os.environ.get("DRUMSCRIBE_READ_ONLY") == "1"
        if not self.read_only:
            self.root.mkdir(parents=True, exist_ok=True)
        self.jobs = JobManager(self.root)
        self.jobs.on_done = self._after_job_done
        self._cache: dict[tuple[str, int, int], dict] = {}
        self._lock = threading.RLock()
        self._agent_tokens: dict[str, dict] = {}

    # ------------------------------------------------------------ project folders
    def project_dir(self, project_id: str) -> Path:
        if not project_id or project_id in (".", "..") or _BAD_NAME.search(project_id):
            raise KeyError(project_id)
        d = (self.root / project_id).resolve()
        if d.parent != self.root or not d.is_dir():
            raise KeyError(project_id)
        return d

    def dawproject_path(self, project_id: str) -> Path | None:
        try:
            d = self.project_dir(project_id)
        except KeyError:
            return None
        for name in ("project.dawproject", "Song.dawproject"):
            p = d / name
            if p.is_file():
                return p
        found = sorted(d.glob("*.dawproject"))
        return found[0] if found else None

    def _new_project_dir(self, hint: str) -> Path:
        """Atomically create a fresh project directory and return it (no concurrent overwrite race)."""
        base = slug(hint)
        with self._lock:
            for cand in [base] + [f"{base}-{i}" for i in range(2, 1000)] + [f"{base}-{uuid.uuid4().hex[:4]}"]:
                d = self.root / cand
                try:
                    d.mkdir()
                    return d
                except FileExistsError:
                    continue
        raise RuntimeError("无法创建项目目录")

    def _meta(self, project_id: str) -> dict:
        try:
            return _read_json(self.project_dir(project_id) / "meta.json", {}) or {}
        except KeyError:
            return {}

    def _write_meta(self, project_id: str, meta: dict) -> None:
        try:
            _atomic_json(self.project_dir(project_id) / "meta.json", meta)
        except KeyError:
            pass

    def _patch_archive_metadata(self, project_id: str, *, title: str | None, artist: str | None) -> None:
        """Rewrite metadata.xml inside the .dawproject archive atomically, preserving all other entries."""
        path = self.dawproject_path(project_id)
        if path is None:
            raise KeyError(project_id)
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
            raw = zf.read("metadata.xml") if "metadata.xml" in names else b""
        try:
            root = ET.fromstring(raw) if raw else ET.Element("MetaData")
        except ET.ParseError:
            root = ET.Element("MetaData")

        def set_text(tag: str, value: str) -> None:
            el = next((c for c in root if c.tag.rsplit("}", 1)[-1] == tag), None)
            if el is None:
                el = ET.SubElement(root, tag)
            el.text = value

        if title is not None:
            set_text("Title", title)
        if artist is not None:
            set_text("Artist", artist)
        ET.indent(root, space=" ")
        data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        tmp = path.with_name(path.name + ".tmp." + uuid.uuid4().hex[:6])
        try:
            with zipfile.ZipFile(path) as src, zipfile.ZipFile(tmp, "w") as dst:
                for item in src.infolist():
                    zi = zipfile.ZipInfo(item.filename, date_time=item.date_time)
                    zi.compress_type = item.compress_type
                    zi.external_attr = item.external_attr
                    if item.filename == "metadata.xml":
                        dst.writestr(zi, data)
                    else:
                        with src.open(item) as fi, dst.open(zi, "w") as fo:
                            shutil.copyfileobj(fi, fo, 4 << 20)
                if "metadata.xml" not in names:
                    dst.writestr("metadata.xml", data)
            with zipfile.ZipFile(tmp) as check:
                bad = check.testzip()
                if bad is not None:
                    raise ValueError(f"corrupt archive entry {bad}")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    def update_project(self, project_id: str, patch: dict) -> dict:
        """Update project title/artist in meta.json and inside the archive metadata.xml."""
        if not isinstance(patch, dict) or not patch:
            raise ValueError("project patch must be a non-empty JSON object")
        unknown = sorted(set(patch) - {"title", "artist"})
        if unknown:
            raise ValueError(f"unknown project field(s): {', '.join(unknown)}")
        clean: dict[str, str] = {}
        if "title" in patch:
            v = patch["title"]
            if not isinstance(v, str):
                raise ValueError("project.title must be a string")
            v = " ".join(v.split())
            if not v or len(v) > 200:
                raise ValueError("project.title must be 1..200 characters")
            clean["title"] = v
        if "artist" in patch:
            v = patch["artist"]
            if not isinstance(v, str):
                raise ValueError("project.artist must be a string")
            v = " ".join(v.split())
            if len(v) > 200:
                raise ValueError("project.artist must be at most 200 characters")
            clean["artist"] = v
        with self._lock:
            self._check_editable(project_id)
            meta = dict(self._meta(project_id))
            meta.update(clean)
            self._write_meta(project_id, meta)
            self._patch_archive_metadata(project_id, title=clean.get("title"), artist=clean.get("artist"))
            self._cache.clear()
        model = self.load(project_id, fresh=True)
        return {"project": model, "summary": self.summary(project_id), "title": model.get("title"),
                "artist": model.get("artist")}

    def delete_project(self, project_id: str) -> dict:
        """Delete a project directory and its terminal job records; refuses while a job is active."""
        with self._lock:
            d = self.project_dir(project_id)
            if self.jobs.has_active(project_id):
                raise ProjectBusyError(f"项目 {project_id} 有任务在运行，取消或等待完成后再删除")
            removed_jobs = self.jobs.forget_project(project_id)
            for job in removed_jobs:
                stage = self.root / "_staging" / str(job.get("id") or "")
                if stage.is_dir():
                    shutil.rmtree(stage, ignore_errors=True)
            shutil.rmtree(d)
            self._cache = {k: v for k, v in self._cache.items() if not str(k[0]).startswith(str(d))}
        return {"deleted": project_id, "removed_jobs": len(removed_jobs)}

    # ------------------------------------------------------------ edits + reading
    def _edits(self, project_id: str) -> dict:
        try:
            d = self.project_dir(project_id)
        except KeyError:
            return {"revision": 0, "tracks": {}, "notes": {}}
        data = _read_json(d / "edits.json", None)
        if not isinstance(data, dict):
            data = {}
        return {"revision": int(data.get("revision") or 0),
                "tracks": data.get("tracks") if isinstance(data.get("tracks"), dict) else {},
                "notes": data.get("notes") if isinstance(data.get("notes"), dict) else {},
                "updated": data.get("updated")}

    def _render_state(self, project_id: str) -> dict:
        try:
            d = self.project_dir(project_id)
        except KeyError:
            return {}
        data = _read_json(d / "render_state.json", {})
        return data if isinstance(data, dict) else {}

    def _active_job(self, project_id: str) -> dict | None:
        job = self.jobs.latest_for_project(project_id)
        return job if job and job.get("status") in _ACTIVE else None

    def _agent_token_allowed(self, busy: dict, kind: str) -> bool:
        """True when the current request carries the token of the active agent job for this project."""
        if busy.get("kind") != "agent":
            return False
        tok = REQUEST_TOKEN.get()
        if not tok or not busy.get("token") or tok != busy.get("token"):
            return False
        state = self._agent_tokens.get(tok)
        if state:
            limits = state.get("limits") or {}
            key = "stage_runs" if kind == "stage" else "writes"
            count = int(state.get(key, 0)) + 1
            cap = limits.get("max_stage_runs" if kind == "stage" else "max_write_calls")
            if cap is not None and count > int(cap):
                raise ProjectBusyError(f"AI 校正预算已用尽（{key} 上限 {cap}）")
            state[key] = count
            if kind == "stage":
                state["writes"] = int(state.get("writes", 0)) + 1
        return True

    def _check_editable(self, project_id: str, *, stage_run: bool = False) -> None:
        self.project_dir(project_id)
        if self.dawproject_path(project_id) is None:
            raise ValueError("项目还没有生成 .dawproject")
        busy = self._active_job(project_id)
        if busy:
            if self._agent_token_allowed(busy, "stage" if stage_run else "write"):
                return
            if busy.get("kind") == "agent":
                raise ProjectBusyError(f"项目 {project_id} 正在由 AI 自动校正（任务 {busy.get('id')}），完成后再修改")
            raise ProjectBusyError(f"项目 {project_id} 正在运行任务 {busy.get('id')}，完成后再修改")

    # ------------------------------------------------------------ AI agent jobs
    def _after_job_done(self, task: dict) -> None:
        if task.get("kind", "transcribe") != "transcribe":
            return
        opts = task.get("options") or {}
        if opts.get("agent") is not True:
            return
        pid = task.get("project_id")
        try:
            if not pid or self.dawproject_path(pid) is None:
                return
            self.start_agent(pid, trigger_job=task.get("id"))
        except Exception:  # noqa: BLE001
            pass

    def start_agent(self, project_id: str, *, trigger_job: str | None = None) -> dict:
        """Start the AI review agent job in its own thread; returns the job record without token."""
        from . import agent as agent_mod

        with self._lock:
            self.project_dir(project_id)
            if self.dawproject_path(project_id) is None:
                raise ValueError("项目还没有生成 .dawproject，无法启动 AI 校正")
            if self.jobs.has_active(project_id):
                raise ProjectBusyError(f"项目 {project_id} 已有任务在运行，完成后再启动 AI 校正")
            meta = self._meta(project_id)
            title = meta.get("title") or project_id
            limits = agent_mod.agent_limits()
            task = self.jobs.add_agent_job(project_id, title, trigger_job=trigger_job, limits=limits)
            self._agent_tokens[task["token"]] = {"project_id": project_id, "limits": limits,
                                                 "writes": 0, "stage_runs": 0, "job_id": task["id"]}
        threading.Thread(target=self._run_agent_job, args=(task["id"],),
                         name=f"workbench-agent-{task['id']}", daemon=True).start()
        return {k: v for k, v in task.items() if k != "token"}

    def _run_agent_job(self, job_id: str) -> None:
        from . import agent as agent_mod

        job = self.jobs.get(job_id)
        if job is None:
            return
        token = job.get("token")
        try:
            agent_mod.run_agent_job(self, job_id)
        except Exception as exc:  # noqa: BLE001
            cur = self.jobs.get(job_id)
            if cur is not None and cur.get("status") == "running":
                self.jobs.update(job_id, status="failed", finished=time.time(),
                                 error=f"{type(exc).__name__}: {exc}"[:500])
        finally:
            if token:
                self._agent_tokens.pop(token, None)

    def restore_agent_state(self, project_id: str, job_id: str) -> dict:
        """Restore edits/sidecars from the backup made before an agent session."""
        with self._lock:
            pdir = self.project_dir(project_id)
            backup = pdir / ".agent_runs" / job_id / "backup"
            if not backup.is_dir():
                raise KeyError(f"agent backup for job {job_id}")
            restored = []
            for src in sorted(backup.rglob("*")):
                if not src.is_file():
                    continue
                rel = src.relative_to(backup)
                dst = pdir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
                restored.append(rel.as_posix())
            self._cache.clear()
        warning = None
        try:
            self.render(project_id)
        except Exception as exc:  # noqa: BLE001
            warning = f"恢复后重建产物失败：{type(exc).__name__}: {exc}"
        return {"restored": restored, "count": len(restored), "warning": warning}

    def _apply_edits(self, project_id: str, model: dict, edits: dict) -> dict:
        model = copy.deepcopy(model)
        _role_names = {
            "drums": "drums", "drum": "drums", "drum kit": "drums", "鼓": "drums",
            "bass": "bass", "贝斯": "bass", "bass guitar": "bass",
            "lead vocal": "vocal", "lead vocals": "vocal", "vocal": "vocal", "vocals": "vocal",
            "人声": "vocal", "主唱": "vocal",
            "chords": "chords", "chord": "chords", "piano": "chords", "keys": "chords", "和弦": "chords",
        }
        for tr in model.get("tracks") or []:
            tid = tr.get("id")
            if tr.get("kind") == "notes":
                tr["role"] = _role_names.get(str(tr.get("name") or "").strip().lower())
            ov = (edits.get("tracks") or {}).get(tid)
            if isinstance(ov, dict):
                for key in ("name", "volume", "pan", "mute", "color"):
                    if key in ov:
                        tr[key] = ov[key]
                if tr.get("kind") == "notes" and ov.get("role") in ("drums", "bass", "vocal", "chords"):
                    tr["role"] = ov["role"]
            if tid in (edits.get("notes") or {}):
                notes = copy.deepcopy(edits["notes"][tid])
                tr["notes"] = notes
                for c in tr.get("clips") or []:
                    c["note_count"] = len(notes)
            for i, n in enumerate(tr.get("notes") or []):
                n["id"] = f"{tid}:{i}"
        end_beats = 0.0
        for tr in model.get("tracks") or []:
            if tr.get("kind") == "audio":
                for c in tr.get("clips") or []:
                    end_beats = max(end_beats, float(c.get("start_beat") or 0) + float(c.get("duration_beats") or 0))
            else:
                for n in tr.get("notes") or []:
                    end_beats = max(end_beats, float(n["time"]) + float(n["duration"]))
                for c in tr.get("clips") or []:
                    end_beats = max(end_beats, float(c.get("start_beat") or 0) + float(c.get("duration_beats") or 0))
        if edits.get("notes") or edits.get("tracks"):
            model["total_beats"] = round(max(0.25, end_beats), 6)
            model["duration_seconds"] = round(beat_to_seconds(model.get("tempo_points") or [], model["total_beats"]), 3)
        rev = int(edits.get("revision") or 0)
        rs = self._render_state(project_id)
        rendered_rev = int(rs.get("revision") or 0)
        model["revision"] = rev
        model["edited"] = bool(edits.get("tracks") or edits.get("notes"))
        partial = bool(rs.get("partial"))
        model["needs_render"] = bool(model["edited"] and (rev > rendered_rev or partial))
        model["render_state"] = rs
        if rev <= rendered_rev or (partial and rs.get("stale")):
            model["stale"] = list(rs.get("stale") or [])
        else:
            model["stale"] = ["dawproject", "preview", "midi", "musicxml", "pdf"]
        return model

    def load(self, project_id: str, *, fresh: bool = False) -> dict:
        path = self.dawproject_path(project_id)
        if path is None:
            raise KeyError(project_id)
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size)
        with self._lock:
            model = None if fresh else self._cache.get(key)
            if model is None:
                model = parse_dawproject(path, project_id=project_id)
                self._cache[key] = model
        edits = self._edits(project_id)
        model = self._apply_edits(project_id, model, edits)
        d = path.parent
        model["has_sidecars"] = (d / "analysis").is_dir() or (d / "report.md").exists()
        model["analysis_files"] = self.analysis_files(project_id)
        model["artifacts"] = self.artifacts(project_id)
        meta = self._meta(project_id)
        if meta.get("title"):
            model["title"] = meta["title"]
        if meta.get("artist") is not None:
            model["artist"] = str(meta.get("artist") or "")
        job = self.jobs.latest_for_project(project_id)
        model["job"] = job
        return model

    def summary(self, project_id: str) -> dict | None:
        path = self.dawproject_path(project_id)
        job = self.jobs.latest_for_project(project_id)
        if path is None:
            if job is None:
                return None
            return {"id": project_id, "title": job.get("title") or project_id, "status": job.get("status"),
                    "job_id": job.get("id"), "progress": job.get("progress", 0.0), "error": job.get("error"),
                    "duration_seconds": None, "bpm": None, "tracks": 0, "notes": 0, "has_analysis": False,
                    "updated": job.get("finished") or job.get("started") or job.get("created")}
        try:
            model = self.load(project_id)
        except (OSError, zipfile.BadZipFile, ET.ParseError, KeyError, ValueError):
            return None
        st = path.stat()
        meta = self._meta(project_id)
        tracks = model["tracks"]
        return {
            "id": project_id,
            "title": meta.get("title") or model.get("title") or project_id,
            "artist": (meta.get("artist") if meta.get("artist") is not None else model.get("artist")) or "",
            "status": job.get("status") if job else "ready",
            "job_id": job.get("id") if job else None,
            "progress": 1.0 if not job or job.get("status") == "done" else job.get("progress", 0.0),
            "error": job.get("error") if job and job.get("status") == "failed" else None,
            "duration_seconds": model.get("duration_seconds"),
            "total_beats": model.get("total_beats"),
            "bpm": model["tempo_points"][0]["bpm"] if model.get("tempo_points") else None,
            "tracks": len(tracks),
            "visible_tracks": sum(1 for t in tracks if not (t["kind"] == "audio" and t.get("is_preview"))),
            "notes": sum(len(t.get("notes") or []) for t in tracks),
            "audio_tracks": sum(1 for t in tracks if t["kind"] == "audio" and not t.get("is_preview")),
            "midi_tracks": sum(1 for t in tracks if t["kind"] == "notes"),
            "has_analysis": bool(model.get("analysis_files")),
            "revision": model.get("revision", 0),
            "needs_render": model.get("needs_render", False),
            "updated": max(st.st_mtime, float(self._edits(project_id).get("updated") or 0)),
        }

    def list_projects(self) -> list[dict]:
        out: list[dict] = []
        seen: set[str] = set()
        if self.root.is_dir():
            for d in sorted(self.root.iterdir(), key=lambda p: p.name):
                if not d.is_dir() or d.name.startswith(("_", ".")):
                    continue
                s = self.summary(d.name)
                if s is not None:
                    out.append(s)
                    seen.add(d.name)
        for job in self.jobs.list():
            pid = job.get("project_id")
            if pid and pid not in seen and job.get("status") in _ACTIVE + ("failed",):
                s = self.summary(pid)
                if s is not None:
                    out.append(s)
                    seen.add(pid)
        out.sort(key=lambda s: s.get("updated") or 0, reverse=True)
        return out

    # ------------------------------------------------------------ creating / importing
    def create_from_path(self, audio_path: str | Path, title: str | None = None, options: dict | None = None) -> tuple[str, dict]:
        src = Path(audio_path).expanduser()
        if not src.exists():
            raise FileNotFoundError(str(src))
        opts = normalize_options(options)
        src = src.resolve()
        title = title or (src.stem if src.is_file() else src.name)
        d = self._new_project_dir(title)
        pid = d.name
        self._write_meta(pid, {"id": pid, "title": title, "created": time.time(),
                               "source": {"kind": "path", "path": str(src)}, "options": opts})
        try:
            job = self.jobs.submit(pid, title, src, options=opts)
        except Exception:
            shutil.rmtree(d, ignore_errors=True)
            raise
        return pid, job

    def create_from_upload(self, filename: str, data: bytes, title: str | None = None,
                           options: dict | None = None) -> tuple[str, dict]:
        name = Path(filename or "audio.flac").name
        ext = Path(name).suffix.lower()
        if ext not in AUDIO_EXT:
            raise ValueError(f"不支持的音频格式：{ext or '(无扩展名)'}，支持 {', '.join(AUDIO_EXT)}")
        opts = normalize_options(options)
        title = title or Path(name).stem
        d = self._new_project_dir(title)
        pid = d.name
        src = d / f"source{ext}"
        src.write_bytes(data)
        self._write_meta(pid, {"id": pid, "title": title, "created": time.time(),
                               "source": {"kind": "upload", "path": str(src), "original_name": name},
                               "options": opts})
        try:
            job = self.jobs.submit(pid, title, src, options=opts)
        except Exception:
            shutil.rmtree(d, ignore_errors=True)
            raise
        return pid, job

    def import_dawproject(self, filename: str, data: bytes, title: str | None = None) -> dict:
        name = _BAD_NAME.sub("_", Path(filename or "project.dawproject").name)
        if not name.lower().endswith(".dawproject"):
            name += ".dawproject"
        if len(data) < 22 or data[:2] != b"PK":
            raise ValueError("不是有效的 DAWproject（ZIP）文件")
        if len(data) > 2 * 1024 * 1024 * 1024:
            raise ValueError("DAWproject 文件过大（上限 2 GB）")
        d = self._new_project_dir(title or Path(name).stem)
        pid = d.name
        tmp = d / (name + ".tmp")
        tmp.write_bytes(data)
        try:
            with zipfile.ZipFile(tmp) as z:
                infos = z.infolist()
                if "project.xml" not in {i.filename for i in infos}:
                    raise ValueError("DAWproject 缺少 project.xml")
                if any(i.filename == "project.xml" and i.file_size > 32 * 1024 * 1024 for i in infos):
                    raise ValueError("project.xml 过大")
                if sum(i.file_size for i in infos) > 6 * 1024 * 1024 * 1024:
                    raise ValueError("DAWproject 解压后过大（上限 6 GB）")
                if any(i.file_size > 2 * 1024 * 1024 * 1024 for i in infos):
                    raise ValueError("DAWproject 内单个条目过大")
            target = d / name
            tmp.replace(target)
            model = parse_dawproject(target, project_id=pid)
            if not model.get("tracks"):
                raise ValueError("DAWproject 没有可显示的轨道")
            meta = {"id": pid, "title": title or model.get("title") or Path(name).stem,
                    "created": time.time(), "source": {"kind": "import", "original_name": name}}
            _atomic_json(d / "meta.json", meta)
            with self._lock:
                self._cache.clear()
            return self.load(pid, fresh=True)
        except Exception:
            tmp.unlink(missing_ok=True)
            shutil.rmtree(d, ignore_errors=True)
            raise

    def retranscribe(self, project_id: str, options: dict | None = None) -> dict:
        self.project_dir(project_id)
        meta = self._meta(project_id)
        src = (meta.get("source") or {}).get("path")
        if not src or not Path(src).exists():
            raise ValueError("这个项目没有可用的原始音频路径，无法重新扒谱；请新建任务")
        title = meta.get("title") or project_id
        opts = normalize_options(options if options is not None else (meta.get("options") or {}))
        return self.jobs.submit(project_id, title, src, options=opts)

    # ------------------------------------------------------------ audio + peaks + sidecars
    def _dawproject_zip(self, project_id: str) -> tuple[Path, zipfile.ZipFile]:
        path = self.dawproject_path(project_id)
        if path is None:
            raise KeyError(project_id)
        return path, zipfile.ZipFile(path)

    def audio_entry(self, project_id: str, rel: str) -> tuple[Path, str]:
        rel = str(rel).replace("\\", "/").lstrip("/")
        if ".." in rel.split("/") or not rel or not rel.lower().endswith(AUDIO_EXT):
            raise KeyError(rel)
        if not rel.lower().startswith("audio/"):
            raise KeyError(rel)
        path, zf = self._dawproject_zip(project_id)
        with zf:
            names = set(zf.namelist())
            if rel not in names:
                raise KeyError(rel)
            if zf.getinfo(rel).file_size > 1024 * 1024 * 1024:
                raise ValueError("audio entry too large")
            st = path.stat()
            if self.read_only:
                cache_dir = Path(tempfile.gettempdir()) / "drumscribe-readonly-cache" / project_id / "audio"
            else:
                cache_dir = path.parent / ".cache" / "audio"
            cache_dir.mkdir(parents=True, exist_ok=True)
            h = uuid.uuid5(uuid.NAMESPACE_URL, f"{path}:{st.st_mtime_ns}:{rel}").hex[:10]
            out = cache_dir / f"{h}_{Path(rel).name}"
            if not out.exists() or out.stat().st_size == 0:
                tmp = out.with_name(out.name + ".tmp")
                with zf.open(rel) as fi, tmp.open("wb") as fo:
                    shutil.copyfileobj(fi, fo, 4 << 20)
                tmp.replace(out)
        ext = out.suffix.lower()
        media = {".wav": "audio/wav", ".flac": "audio/flac", ".mp3": "audio/mpeg", ".aac": "audio/aac",
                 ".ogg": "audio/ogg", ".opus": "audio/ogg", ".m4a": "audio/mp4", ".aif": "audio/aiff",
                 ".aiff": "audio/aiff"}.get(ext, "application/octet-stream")
        return out, media

    def peaks(self, project_id: str, rel: str, columns: int = 1200) -> dict:
        audio_path, _ = self.audio_entry(project_id, rel)
        columns = max(64, min(6000, int(columns)))
        st = audio_path.stat()
        cache = audio_path.parent.parent / "peaks" / f"{audio_path.stem}_{columns}.json"
        c = _read_json(cache, None)
        if isinstance(c, dict) and c.get("_src_size") == st.st_size and c.get("_src_mtime") == st.st_mtime_ns:
            c.pop("_src_size", None)
            c.pop("_src_mtime", None)
            return c
        try:
            import soundfile as sf
            y, sr = sf.read(str(audio_path), dtype="float32", always_2d=True)
            mono = y.mean(axis=1) if y.shape[1] > 1 else y[:, 0]
        except Exception:
            mono = None
            try:
                import librosa
                mono, sr = librosa.load(str(audio_path), sr=None, mono=True)
            except Exception:
                mono = None
        if mono is None or len(mono) == 0:
            data = {"peaks": [], "columns": 0, "duration": 0.0}
        else:
            n = len(mono)
            edges = np.linspace(0, n, columns + 1).astype(int)
            peaks = []
            for i in range(columns):
                a, b = edges[i], max(edges[i] + 1, edges[i + 1])
                seg = mono[a:b]
                if len(seg) == 0:
                    peaks.append([0.0, 0.0])
                else:
                    peaks.append([round(float(seg.min()), 4), round(float(seg.max()), 4)])
            data = {"peaks": peaks, "columns": columns, "duration": round(n / float(sr), 3)}
        data["_src_size"] = st.st_size
        data["_src_mtime"] = st.st_mtime_ns
        try:
            _atomic_json(cache, data)
        except OSError:
            pass
        data.pop("_src_size", None)
        data.pop("_src_mtime", None)
        return data

    def analysis_files(self, project_id: str) -> list[dict]:
        try:
            d = self.project_dir(project_id) / "analysis"
        except KeyError:
            return []
        if not d.is_dir():
            return []
        out = []
        for p in sorted(d.iterdir()):
            if p.is_file() and p.suffix.lower() in (".json", ".md", ".txt"):
                out.append({"name": p.name, "size": p.stat().st_size})
        return out

    def read_analysis(self, project_id: str, name: str):
        if Path(name).name != name or not name.lower().endswith((".json", ".md", ".txt")):
            raise KeyError(name)
        p = self.project_dir(project_id) / "analysis" / name
        if not p.is_file():
            raise KeyError(name)
        if p.suffix.lower() == ".json":
            return _read_json(p, None)
        return {"text": p.read_text(encoding="utf-8")}

    def job_log(self, job_id: str) -> str | None:
        j = self.jobs.get(job_id)
        if j is None:
            return None
        d = self.root / str(j.get("project_id") or "")
        rel = j.get("log_path")
        if rel:
            p = d / rel
            if p.is_file():
                return p.read_text(encoding="utf-8", errors="replace")
        p = d / "job.log"
        if p.is_file():
            return p.read_text(encoding="utf-8", errors="replace")
        return "\n".join(j.get("log_tail") or [])

    def artifacts(self, project_id: str) -> list[dict]:
        try:
            d = self.project_dir(project_id)
        except KeyError:
            return []
        out: list[dict] = []
        for p in sorted(d.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(d).as_posix()
            parts = rel.split("/")
            if any(x.startswith(".") for x in parts) or parts[0] in ("_incoming",):
                continue
            low = rel.lower()
            if low.endswith(".dawproject"):
                kind = "dawproject"
            elif low.startswith("analysis/"):
                kind = "analysis"
            elif low.startswith("logs/") or parts[-1] == "job.log":
                kind = "log"
            elif low.startswith("serum/samples/"):
                kind = "serum_sample"
            elif low.startswith("serum/"):
                kind = "serum"
            elif low.startswith("midi/"):
                kind = "midi"
            elif low.startswith("scores/"):
                kind = "musicxml" if low.endswith(".musicxml") else ("pdf" if low.endswith(".pdf") else "score")
            elif low.startswith("audio/"):
                kind = "preview" if low.endswith("_preview.wav") else "audio"
            elif low.startswith(("mvsep/", "drumsep/")):
                kind = "stem"
            elif parts[-1].lower().startswith("original.") and p.suffix.lower() in AUDIO_EXT:
                kind = "source"
            elif low.startswith("source."):
                continue
            elif parts[-1] == "report.md":
                kind = "report"
            elif parts[-1] in ("meta.json", "edits.json", "render_state.json"):
                continue
            else:
                kind = "file"
            url = (f"/api/projects/{project_id}/dawproject" if kind == "dawproject"
                   else f"/api/projects/{project_id}/file/{rel}")
            out.append({"kind": kind, "name": p.name, "path": rel, "size": p.stat().st_size,
                        "mtime": p.stat().st_mtime, "url": url})
        return out

    def sidecar_file(self, project_id: str, rel: str) -> Path:
        d = self.project_dir(project_id)
        rel = str(rel).replace("\\", "/").lstrip("/")
        parts = rel.split("/")
        if not rel or ".." in parts or parts[0] in (".cache",) or parts[0].startswith("_"):
            raise KeyError(rel)
        allowed_dirs = {"analysis", "midi", "scores", "serum", "audio", "mvsep", "drumsep", "logs"}
        is_source = parts[-1].lower().startswith("original.") and Path(rel).suffix.lower() in AUDIO_EXT
        if parts[0] not in allowed_dirs and rel not in {"report.md", "job.log"} and not is_source:
            raise KeyError(rel)
        p = (d / rel).resolve()
        if d.resolve() not in p.parents or not p.is_file():
            raise KeyError(rel)
        return p


_STORE: ProjectStore | None = None
_STORE_LOCK = threading.Lock()


def get_store() -> ProjectStore:
    global _STORE
    with _STORE_LOCK:
        if _STORE is None:
            _STORE = ProjectStore()
        return _STORE
