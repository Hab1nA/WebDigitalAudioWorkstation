"""Import queue: run the pipeline (drumscribe.cli) on imported songs, one at a time, in the background.

A job processes one song folder (work/<id>/, created and checked at upload by ingest.new_song). Jobs are kept in
work/_jobs.json so the library still shows them after a restart: queued jobs, and jobs the server's own shutdown
interrupted, carry on by themselves (cheap: the pipeline reuses the stems / transcription it already wrote). Progress comes from the stage lines the CLI prints; a failure's message is the CLI's "[error]" line.
"""

import json
import subprocess
import sys
import threading
import time
import uuid

from .. import ingest
from ..paths import ROOT, WORK

JOBS = WORK / "_jobs.json"
AUDIO_EXT = (".flac", ".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".aiff", ".aif")
# CLI output line prefix -> stage; seconds per second of audio on an M3 (measured: 4:18 song 612 s, 8:17 song 1275 s)
STAGES = [("beats", "[beats]", "节拍", 0.03), ("separate", "[separate]", "分轨", 1.15),
          ("transcribe", "[transcribe]", "识别击打", 0.03), ("fine", "[fine]", "鼓内分离 + 细分", 1.15),
          ("export", "[export]", "量化 / 导出", 0.03)]
PRACTICE_READY = "separate"  # from this stage on the song can be opened: its beats (bars, metronome) exist
LOG_LINES = 40
ACTIVE = ("queued", "running")

_lock = threading.Lock()
_wake = threading.Event()
_jobs: list[dict] = []
_proc: subprocess.Popen | None = None
_started = False
_stopping = False


def _save() -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    tmp = JOBS.with_name(JOBS.name + ".tmp")
    tmp.write_text(json.dumps(_jobs, ensure_ascii=False, indent=1))
    tmp.replace(JOBS)


def _load() -> None:
    global _jobs
    try:
        _jobs = json.loads(JOBS.read_text()) if JOBS.exists() else []
    except ValueError:
        _jobs = []
    for j in _jobs:
        # running: the server died without its shutdown handler; resume: stopped by a shutdown -> carry on
        if j["status"] == "running" or (j["status"] == "interrupted" and j.pop("resume", False)):
            j.update(status="queued", stage=None, stage_started=None, started=None, finished=None, error=None)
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


def stop() -> None:
    """Server shutdown: stop the running pipeline and remember it as interrupted (not failed)."""
    global _stopping
    with _lock:
        _stopping = True
        for j in _jobs:
            if j["status"] == "running":
                j.update(status="interrupted", finished=time.time(), error="服务停止时这首歌还在处理，下次启动会自动继续",
                         resume=True)
        _save()
        if _proc is not None:
            _proc.terminate()


def stages() -> list[dict]:
    return [{"id": s, "name": n, "rate": r} for s, _, n, r in STAGES]


def snapshot() -> list[dict]:
    with _lock:
        return [dict(j) for j in _jobs]


def add(song_id: str) -> dict:
    """Queue the pipeline for an imported song (or again, after a failure)."""
    song_dir = WORK / song_id
    meta = ingest.load_song_json(song_dir) or {}
    with _lock:
        if any(j["song"] == song_id and j["status"] in ACTIVE for j in _jobs):
            raise ValueError("这首歌已经在处理了")
        _jobs[:] = [j for j in _jobs if j["song"] != song_id]  # older, finished jobs of this song are superseded
        job = {"id": uuid.uuid4().hex[:8], "song": song_id, "title": _title(song_dir), "duration": meta.get("duration"),
               "status": "queued", "stage": None, "stage_started": None, "created": time.time(), "started": None,
               "finished": None, "log": [], "error": None, "warnings": []}
        _jobs.append(job)
        _save()
    _wake.set()
    return job


def _title(song_dir) -> str:
    p = song_dir / "title.txt"
    return (p.read_text().strip() if p.exists() else "") or song_dir.name


def retry(job_id: str) -> dict:
    with _lock:
        job = _find(job_id)
        if job["status"] not in ("failed", "interrupted", "cancelled"):
            raise ValueError("只有失败 / 中断 / 取消的任务可以重试")
        if any(j["song"] == job["song"] and j["status"] in ACTIVE for j in _jobs):
            raise ValueError("这首歌已经在处理了")
        job.update(status="queued", stage=None, stage_started=None, started=None, finished=None, error=None, log=[],
                   warnings=[])
        job.pop("resume", None)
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
        if job["status"] in ACTIVE:
            raise ValueError("先取消这个任务")
        _jobs.remove(job)
        _save()


def forget_song(song_id: str) -> None:
    """The song is being deleted: drop its finished jobs. Refuses while it is queued or running."""
    with _lock:
        if any(j["song"] == song_id and j["status"] in ACTIVE for j in _jobs):
            raise ValueError("这首歌还在导入：先取消导入任务")
        _jobs[:] = [j for j in _jobs if j["song"] != song_id]
        _save()


def song_jobs() -> dict[str, dict]:
    """song id -> its latest job (any status)."""
    with _lock:
        out: dict[str, dict] = {}
        for j in _jobs:
            if j["song"] not in out or j["created"] >= out[j["song"]]["created"]:
                out[j["song"]] = dict(j)
        return out


def _find(job_id: str) -> dict:
    for j in _jobs:
        if j["id"] == job_id:
            return j
    raise KeyError(job_id)


def _worker() -> None:
    while True:
        _wake.wait()
        with _lock:
            job = None if _stopping else next((j for j in _jobs if j["status"] == "queued"), None)
            if job is None:
                _wake.clear()
                continue
            job.update(status="running", started=time.time())
            _save()
        _run(job)
        if job["status"] == "interrupted":
            # killed by a signal: usually the whole server is being stopped (the terminal / process group gets it
            # first); give the shutdown handler a moment instead of starting, and losing, the next song
            time.sleep(3)


def _command(job: dict) -> list[str]:
    song_dir = WORK / job["song"]
    audio = song_dir / ingest.SOURCE
    if not audio.exists() and job.get("audio"):  # job queued by an older version: path of the uploaded file
        audio = ROOT / job["audio"]
    return [sys.executable, "-u", "-c", "from drumscribe.cli import main; main()", str(audio), "--dir", str(song_dir),
            "--no-pdf"]


def _run(job: dict) -> None:
    global _proc
    try:
        proc = subprocess.Popen(_command(job), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                                cwd=ROOT)
    except OSError as e:
        with _lock:
            job.update(status="failed", finished=time.time(), error=f"无法启动处理程序：{e}")
            _save()
        return
    with _lock:
        _proc = proc
    error = None
    for line in proc.stdout:
        line = line.rstrip()
        if not line:
            continue
        with _lock:
            job["log"] = (job["log"] + [line])[-LOG_LINES:]
            if line.startswith("[error]"):
                error = line[len("[error]"):].strip()
            elif line.startswith("[warn]"):
                job["warnings"] = job.get("warnings", []) + [line[len("[warn]"):].strip()]
            for sid, prefix, _, _ in STAGES:
                if line.startswith(prefix) and job["stage"] != sid:
                    job.update(stage=sid, stage_started=time.time())
            _save()
    code = proc.wait()
    with _lock:
        _proc = None
        if job.pop("cancel", False):
            job.update(status="cancelled", finished=time.time())
        elif job["status"] == "interrupted" or _stopping or code < 0:  # server shutting down / killed by a signal
            job.update(status="interrupted", finished=time.time(), error="处理被中断（服务停止），下次启动会自动继续",
                       resume=True)
        elif code == 0:
            job.update(status="done", stage=None, finished=time.time())
        else:
            tail = [l for l in job["log"] if l.strip()][-1:]
            job.update(status="failed", finished=time.time(), error=error or f"处理失败（{' '.join(tail)[:200] or code}）")
        _save()
