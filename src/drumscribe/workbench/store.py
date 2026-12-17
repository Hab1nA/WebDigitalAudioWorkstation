"""Project store + background transcription jobs for the workbench.

One folder per project under `projects/<id>/`, holding a `.dawproject` archive plus optional
sidecars (`analysis/`, `midi/`, `scores/`, `serum/`, `report.md`).  The store turns any
`.dawproject` into the JSON model returned by `/api/projects/{id}` and runs the transcription
pipeline (`python -m drumscribe.transcribe`) as a subprocess for new songs.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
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


def slug(value: str, limit: int = 60) -> str:
    s = _BAD_NAME.sub(" ", str(value or "")).strip(" ._")
    s = re.sub(r"\s+", " ", s)
    return (s[:limit].strip(" ._") or "project")


def _atomic_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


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

    def _file(self) -> Path:
        return self.root / "_jobs.json"

    def _save(self) -> None:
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
                task = next((t for t in self._jobs if t.get("status") == "queued"), None)
                if task is None:
                    self._wake.wait(timeout=2.0)
                    continue
                task.update(status="running", started=time.time(), progress=0.0)
                self._save()
            self._run(task)

    def _command(self, task: dict) -> list[str]:
        cmd = [sys.executable, "-u", "-m", "drumscribe.transcribe", str(task["source"]),
               "--out", str(self.root / task["project_id"]), "--title", task.get("title") or task["project_id"]]
        opts = task.get("options") or {}
        for key, flag in (("drums", "--no-drums"), ("bass", "--no-bass"), ("vocals", "--no-vocals"),
                          ("chords", "--no-chords"), ("serum", "--no-serum"), ("active", "--no-active"),
                          ("pdf", "--no-pdf"), ("sections", "--no-sections"), ("game", "--no-game")):
            if key in opts and opts[key] is False:
                cmd.append(flag)
        if opts.get("reuse_game"):
            cmd.append("--reuse-game")
        if opts.get("no_btc"):
            cmd.append("--no-btc")
        return cmd

    def _run(self, task: dict) -> None:
        project_dir = self.root / task["project_id"]
        project_dir.mkdir(parents=True, exist_ok=True)
        log_path = project_dir / "job.log"
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["UV_OFFLINE"] = env.get("UV_OFFLINE", "1")
        try:
            proc = subprocess.Popen(self._command(task), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace", bufsize=1,
                                    cwd=str(core_paths.CHECKOUT), env=env)
        except OSError as exc:
            with self._lock:
                task.update(status="failed", finished=time.time(), error=f"无法启动扒谱程序：{exc}")
                self._save()
            return
        with self._lock:
            self._procs[task["id"]] = proc
        lines: list[str] = []
        last_save = 0.0
        try:
            with log_path.open("w", encoding="utf-8") as logf:
                for raw in proc.stdout:
                    line = raw.rstrip("\r\n").split("\r")[-1].rstrip()
                    if not line:
                        continue
                    logf.write(line + "\n")
                    logf.flush()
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
            try:
                proc.kill()
            except OSError:
                pass
            with self._lock:
                self._procs.pop(task["id"], None)
                task.update(status="failed", finished=time.time(), error=f"任务异常：{exc}", log_tail=lines[-40:])
                self._save()
            return
        with self._lock:
            self._procs.pop(task["id"], None)
            if task.get("cancel"):
                task.update(status="cancelled", finished=time.time(), log_tail=lines[-40:])
            elif code == 0 and self._has_dawproject(task["project_id"]):
                task.update(status="done", finished=time.time(), progress=1.0, log_tail=lines[-40:], error=None)
            else:
                err = next((x for x in reversed(lines) if "Error" in x or "Traceback" in x), "")
                if not err and lines:
                    err = lines[-1]
                task.update(status="failed", finished=time.time(), error=f"exit {code}: {err}"[:500],
                            log_tail=lines[-40:])
            self._save()
            self._wake.notify_all()

    def _has_dawproject(self, project_id: str) -> bool:
        d = self.root / project_id
        return d.is_dir() and any(d.glob("*.dawproject"))

    def submit(self, project_id: str, title: str, source: Path | str, *, options: dict | None = None) -> dict:
        self.load()
        json_opts = {k: bool(options.get(k, True)) for k in ("drums", "bass", "vocals", "chords", "serum",
                                                              "active", "pdf", "sections", "game")
                     if isinstance(options, dict) and k in options}
        if isinstance(options, dict):
            for k in ("reuse_game", "no_btc"):
                if options.get(k):
                    json_opts[k] = True
        with self._lock:
            for t in self._jobs:
                if t.get("project_id") == project_id and t.get("status") in _ACTIVE:
                    raise ValueError(f"项目 {project_id} 已有任务在运行")
            task = {
                "id": uuid.uuid4().hex[:10],
                "project_id": project_id,
                "title": title,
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
            elif t["status"] == "running" and job_id in self._procs:
                t["cancel"] = True
                try:
                    self._procs[job_id].terminate()
                except OSError:
                    pass
            self._save()
            return dict(t)

    def stop(self) -> None:
        with self._lock:
            self._stopping = True
            for p in self._procs.values():
                try:
                    p.terminate()
                except OSError:
                    pass
            self._wake.notify_all()


class ProjectStore:
    def __init__(self, root: Path | None = None):
        self.root = Path(root or os.environ.get("DRUMSCRIBE_PROJECTS")
                         or (core_paths.CHECKOUT / "projects")).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.jobs = JobManager(self.root)
        self._cache: dict[tuple[str, int, int], dict] = {}
        self._lock = threading.RLock()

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

    def _new_id(self, hint: str) -> str:
        base = slug(hint)
        with self._lock:
            if not (self.root / base).exists():
                return base
            for i in range(2, 1000):
                cand = f"{base}-{i}"
                if not (self.root / cand).exists():
                    return cand
        return f"{base}-{uuid.uuid4().hex[:4]}"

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

    # ------------------------------------------------------------ reading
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
            model = {**model}
        d = path.parent
        model["has_sidecars"] = (d / "analysis").is_dir() or (d / "report.md").exists()
        model["analysis_files"] = self.analysis_files(project_id)
        model["artifacts"] = self.artifacts(project_id)
        meta = self._meta(project_id)
        if meta.get("title"):
            model["title"] = meta["title"]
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
            "artist": model.get("artist") or "",
            "status": job.get("status") if job else "ready",
            "job_id": job.get("id") if job else None,
            "progress": 1.0 if not job or job.get("status") == "done" else job.get("progress", 0.0),
            "error": job.get("error") if job and job.get("status") == "failed" else None,
            "duration_seconds": model.get("duration_seconds"),
            "total_beats": model.get("total_beats"),
            "bpm": model["tempo_points"][0]["bpm"] if model.get("tempo_points") else None,
            "tracks": len(tracks),
            "notes": sum(len(t.get("notes") or []) for t in tracks),
            "audio_tracks": sum(1 for t in tracks if t["kind"] == "audio" and not t.get("is_preview")),
            "midi_tracks": sum(1 for t in tracks if t["kind"] == "notes"),
            "has_analysis": bool(model.get("analysis_files")),
            "updated": st.st_mtime,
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
        src = src.resolve()
        title = title or (src.stem if src.is_file() else src.name)
        pid = self._new_id(title)
        d = self.root / pid
        d.mkdir(parents=True, exist_ok=True)
        self._write_meta(pid, {"id": pid, "title": title, "created": time.time(),
                               "source": {"kind": "path", "path": str(src)}, "options": options or {}})
        job = self.jobs.submit(pid, title, src, options=options)
        return pid, job

    def create_from_upload(self, filename: str, data: bytes, title: str | None = None,
                           options: dict | None = None) -> tuple[str, dict]:
        name = Path(filename or "audio.flac").name
        ext = Path(name).suffix.lower()
        if ext not in AUDIO_EXT:
            raise ValueError(f"不支持的音频格式：{ext or '(无扩展名)'}，支持 {', '.join(AUDIO_EXT)}")
        title = title or Path(name).stem
        pid = self._new_id(title)
        d = self.root / pid
        d.mkdir(parents=True, exist_ok=True)
        src = d / f"source{ext}"
        src.write_bytes(data)
        self._write_meta(pid, {"id": pid, "title": title, "created": time.time(),
                               "source": {"kind": "upload", "path": str(src), "original_name": name},
                               "options": options or {}})
        job = self.jobs.submit(pid, title, src, options=options)
        return pid, job

    def import_dawproject(self, filename: str, data: bytes, title: str | None = None) -> dict:
        name = Path(filename or "project.dawproject").name
        if not name.lower().endswith(".dawproject"):
            name += ".dawproject"
        if len(data) < 22 or data[:2] != b"PK":
            raise ValueError("不是有效的 DAWproject（ZIP）文件")
        pid = self._new_id(title or Path(name).stem)
        d = self.root / pid
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / (name + ".tmp")
        tmp.write_bytes(data)
        try:
            with zipfile.ZipFile(tmp) as z:
                if "project.xml" not in z.namelist():
                    raise ValueError("DAWproject 缺少 project.xml")
            target = d / name
            tmp.replace(target)
            model = parse_dawproject(target, project_id=pid)
            meta = {"id": pid, "title": title or model.get("title") or Path(name).stem,
                    "created": time.time(), "source": {"kind": "import", "original_name": name}}
            _atomic_json(d / "meta.json", meta)
            # re-parse with final id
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
        return self.jobs.submit(project_id, title, src, options=options or meta.get("options") or {})

    # ------------------------------------------------------------ audio + peaks + sidecars
    def _dawproject_zip(self, project_id: str) -> tuple[Path, zipfile.ZipFile]:
        path = self.dawproject_path(project_id)
        if path is None:
            raise KeyError(project_id)
        return path, zipfile.ZipFile(path)

    def audio_entry(self, project_id: str, rel: str) -> tuple[Path, str]:
        rel = str(rel).replace("\\", "/").lstrip("/")
        if ".." in rel.split("/") or not rel:
            raise KeyError(rel)
        path, zf = self._dawproject_zip(project_id)
        with zf:
            names = set(zf.namelist())
            if rel not in names:
                raise KeyError(rel)
            st = path.stat()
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
        media = {".wav": "audio/wav", ".flac": "audio/flac", ".mp3": "audio/mpeg",
                 ".ogg": "audio/ogg", ".m4a": "audio/mp4", ".aif": "audio/aiff", ".aiff": "audio/aiff"}.get(ext, "application/octet-stream")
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

    def review(self, project_id: str, part: str = "", kind: str = "", severity: str = "",
               limit: int = 500) -> dict:
        data = _read_json(self.project_dir(project_id) / "analysis" / "review_queue.json", {}) or {}
        items = data.get("items") or []
        summary = data.get("summary") or {}
        model = None
        try:
            model = self.load(project_id)
        except Exception:
            pass
        # translate raw audio seconds to project seconds when a reference clip is present
        base_sec = 0.0
        if model:
            for t in model["tracks"]:
                if t["kind"] == "audio" and not t.get("is_preview") and t["clips"]:
                    base_sec = beat_to_seconds(model["tempo_points"], float(t["clips"][0]["start_beat"]))
                    break
        out = []
        for it in items:
            if part and it.get("part") != part:
                continue
            if kind and it.get("kind") != kind:
                continue
            if severity and it.get("severity") != severity:
                continue
            item = dict(it)
            if isinstance(item.get("time_s"), (int, float)):
                item["project_time_s"] = round(base_sec + float(item["time_s"]), 3)
            out.append(item)
        total = len(out)
        if limit and len(out) > limit:
            out = out[:limit]
        return {"summary": summary, "total": total, "items": out}

    def artifacts(self, project_id: str) -> list[dict]:
        try:
            d = self.project_dir(project_id)
        except KeyError:
            return []
        out = []
        for sub in ("midi", "scores", "serum"):
            p = d / sub
            if p.is_dir():
                for f in sorted(p.iterdir()):
                    if f.is_file():
                        out.append({"kind": sub, "name": f.name, "path": f"{sub}/{f.name}", "size": f.stat().st_size})
        for name in ("report.md", "job.log"):
            p = d / name
            if p.is_file():
                out.append({"kind": "report" if name.endswith(".md") else "log", "name": name, "path": name,
                            "size": p.stat().st_size})
        return out

    def sidecar_file(self, project_id: str, rel: str) -> Path:
        d = self.project_dir(project_id)
        rel = str(rel).replace("\\", "/").lstrip("/")
        parts = rel.split("/")
        if not rel or ".." in parts or parts[0] in (".cache",) or parts[0].startswith("_"):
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
