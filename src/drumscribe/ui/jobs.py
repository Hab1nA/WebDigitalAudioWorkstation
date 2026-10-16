"""Import queue: run the full pipeline (drumscribe.cli) on imported songs, one at a time, in the background.

Jobs are kept in work/_jobs.json so the library still shows them after a restart: queued jobs are resumed, a job
that was running when the server stopped is marked "interrupted" (retrying it is cheap: the pipeline reuses the
stems / transcription it already wrote). Progress comes from the stage lines the CLI prints.
"""

import json
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from . import data

JOBS = data.WORK / "_jobs.json"
LIBRARY = Path("library")  # imported audio (not in git)
AUDIO_EXT = (".flac", ".wav", ".mp3", ".m4a", ".aac", ".ogg", ".aiff", ".aif")
# CLI output line prefix -> stage; expected seconds per stage on an M3 (for the progress estimate)
STAGES = [("separate", "[1/3]", "分离鼓轨", 240), ("beats", "[2/3]", "节拍", 25), ("transcribe", "[3/3]", "识别击打", 25),
          ("fine", "[fine]", "鼓内分离 + 细分", 240), ("export", "[grid]", "量化 / 导出", 15)]
LOG_LINES = 40

_lock = threading.Lock()
_wake = threading.Event()
_jobs: list[dict] = []
_proc: subprocess.Popen | None = None
_started = False


def _save() -> None:
    JOBS.write_text(json.dumps(_jobs, ensure_ascii=False, indent=1))


def _load() -> None:
    global _jobs
    _jobs = json.loads(JOBS.read_text()) if JOBS.exists() else []
    for j in _jobs:
        if j["status"] == "running":
            j.update(status="interrupted", finished=time.time(), error="服务重启时任务被中断")
    _save()


def start() -> None:
    """Load the job list and start the worker (once per process)."""
    global _started
    with _lock:
        if _started:
            return
        _started = True
        _load()
    threading.Thread(target=_worker, daemon=True).start()
    _wake.set()


def stages() -> list[dict]:
    return [{"id": s, "name": n, "expected": e} for s, _, n, e in STAGES]


def snapshot() -> list[dict]:
    with _lock:
        return [dict(j) for j in _jobs]


def song_id_for(name: str) -> str:
    return Path(name).stem


def add(audio: Path) -> dict:
    job = {"id": uuid.uuid4().hex[:8], "song": song_id_for(audio.name), "audio": str(audio), "status": "queued",
           "stage": None, "stage_started": None, "created": time.time(), "started": None, "finished": None,
           "log": [], "error": None}
    with _lock:
        _jobs.append(job)
        _save()
    _wake.set()
    return job


def retry(job_id: str) -> dict:
    with _lock:
        job = _find(job_id)
        if job["status"] not in ("failed", "interrupted", "cancelled"):
            raise ValueError("only a failed / interrupted / cancelled job can be retried")
        job.update(status="queued", stage=None, stage_started=None, started=None, finished=None, error=None, log=[])
        _save()
    _wake.set()
    return job


def cancel(job_id: str) -> dict:
    with _lock:
        job = _find(job_id)
        if job["status"] == "queued":
            job.update(status="cancelled", finished=time.time())
        elif job["status"] == "running" and _proc is not None:
            job["cancel"] = True
            _proc.terminate()
        _save()
        return job


def dismiss(job_id: str) -> None:
    """Remove a finished job from the list (the song itself stays)."""
    with _lock:
        job = _find(job_id)
        if job["status"] in ("queued", "running"):
            raise ValueError("cancel the job first")
        _jobs.remove(job)
        _save()


def active_songs() -> dict[str, dict]:
    """song id -> its latest unfinished job (queued / running)."""
    with _lock:
        return {j["song"]: dict(j) for j in _jobs if j["status"] in ("queued", "running")}


def _find(job_id: str) -> dict:
    for j in _jobs:
        if j["id"] == job_id:
            return j
    raise KeyError(job_id)


def _worker() -> None:
    while True:
        _wake.wait()
        with _lock:
            job = next((j for j in _jobs if j["status"] == "queued"), None)
            if job is None:
                _wake.clear()
                continue
            job.update(status="running", started=time.time())
            _save()
        _run(job)


def _run(job: dict) -> None:
    global _proc
    cmd = [sys.executable, "-u", "-c", "from drumscribe.cli import main; main()", job["audio"], "-o", str(data.WORK)]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    except OSError as e:
        with _lock:
            job.update(status="failed", finished=time.time(), error=str(e))
            _save()
        return
    with _lock:
        _proc = proc
    for line in proc.stdout:
        line = line.rstrip()
        if not line:
            continue
        with _lock:
            job["log"] = (job["log"] + [line])[-LOG_LINES:]
            for sid, prefix, _, _ in STAGES:
                if line.startswith(prefix) and job["stage"] != sid:
                    job.update(stage=sid, stage_started=time.time())
            _save()
    code = proc.wait()
    with _lock:
        _proc = None
        if job.pop("cancel", False):
            job.update(status="cancelled", finished=time.time())
        elif code == 0:
            job.update(status="done", stage=None, finished=time.time())
        else:
            tail = [l for l in job["log"] if l.strip()][-3:]
            job.update(status="failed", finished=time.time(), error=" / ".join(tail) or f"exit code {code}")
        _save()
