"""Helpers the core API (ui/server.py) and the parts' APIs share: finding a song folder, its UI cache, and the
pitch-preserving time stretch of any audio file of it.
"""

import os
import re
import subprocess
import threading
import time
from pathlib import Path

from fastapi import HTTPException

from ..core import audiofile, paths
from . import events


def song_dir(song_id: str) -> Path:
    d = paths.WORK / song_id
    if not d.is_dir() or d.name.startswith("_") or d.resolve().parent != paths.WORK.resolve():
        raise HTTPException(404, "unknown song")
    return d


RATES = [round(0.8 + 0.05 * i, 2) for i in range(9)]  # 0.80 … 1.20
STRETCH_CAP = 2 * 1024**3  # all songs' stretched audio together; least recently used is deleted beyond this
_file_locks: dict[Path, threading.Lock] = {}
_file_locks_guard = threading.Lock()


def file_lock(path: Path) -> threading.Lock:
    """One lock per cache file (or source being analysed): requests that need the same file at once (the browser
    asks for several spectrogram tiles in parallel) make it once, the others wait for it."""
    with _file_locks_guard:
        return _file_locks.setdefault(path, threading.Lock())


def write_atomic(path: Path, content: bytes) -> None:
    """A cache file appears whole or not at all (a reader never gets half of it; a crash leaves no torn file)."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(content)
    tmp.replace(path)


# Speeds are rendered in the background, a few at a time, never inside a request: on a small server a track takes
# minutes, longer than a reverse proxy waits for an answer (Apache 60 s, Cloudflare 100 s), and running every track at
# once on one CPU only made each of them slower. A request for a speed not made yet gets its place in the queue (202,
# stretch_or_job); the page asks again until the file is there.
#
#   --stretch-engine finer   Rubber Band R3: the best sound, ~11 s of CPU per 4-minute track on an M3
#                    faster  R2: ~1-2 s for the same track; for a server with one or two CPUs
#                    auto    finer with 4 CPUs or more, else faster (the default)
#   --stretch-workers N      renders at once (default: half the CPUs, at least 1)
# A speed made with either engine is kept and used, whichever is set now.

def stretch_engine() -> str:
    e = os.environ.get("DRUMSCRIBE_STRETCH_ENGINE", "auto")
    if e not in ("finer", "faster"):
        e = "finer" if (os.cpu_count() or 1) >= 4 else "faster"
    return e


def stretch_workers() -> int:
    try:
        n = int(os.environ.get("DRUMSCRIBE_STRETCH_WORKERS") or 0)
    except ValueError:
        n = 0
    return n if n > 0 else max(1, (os.cpu_count() or 1) // 2)


def _stretch_out(song_id: str, key: str, rate: float, engine: str) -> Path:
    return cache(song_id) / "stretch" / f"{key}@{rate:.2f}{'' if engine == 'finer' else '.r2'}.m4a"


def _fresh(out: Path, src: Path) -> bool:
    return out.exists() and out.stat().st_mtime >= src.stat().st_mtime


_jobs: dict[Path, dict] = {}  # out file -> {"state": "queued" | "running" | "failed", "p", "error", ...}
_queue: list[Path] = []  # waiting, in the order asked for
_jobs_lock = threading.Condition()
_workers_started = 0


def stretch_or_job(song_id: str, path: Path, key: str, rate: float) -> Path | dict:
    """The track at this speed: its file when made (either engine), else its job, queued now if it was not:
    {"state": "queued" | "running", "p": 0..1, "ahead": renders before it}. A render that failed raises its error
    once (500); the next request queues it again."""
    if abs(rate - 1.0) < 1e-6:
        return path
    if rate not in RATES:
        raise HTTPException(400, f"rate must be one of {RATES}")
    for engine in ("finer", "faster"):
        out = _stretch_out(song_id, key, rate, engine)
        if _fresh(out, path):
            out.touch()  # recently used (the cache's trimming)
            return out
    out = _stretch_out(song_id, key, rate, stretch_engine())
    with _jobs_lock:
        job = _jobs.get(out)
        if job and job["state"] == "failed":
            _jobs.pop(out)
            raise HTTPException(500, job["error"])
        if not job:
            job = _jobs[out] = {"state": "queued", "p": 0.0, "error": None, "song": song_id, "key": key, "rate": rate,
                                "src": path, "engine": stretch_engine()}
            _queue.append(out)
            _start_workers()
            _jobs_lock.notify()
        ahead = _queue.index(out) + sum(1 for j in _jobs.values() if j["state"] == "running") if out in _queue else 0
        return {"state": job["state"], "p": round(job["p"], 3), "ahead": ahead, "engine": job["engine"]}


def _start_workers() -> None:
    global _workers_started
    while _workers_started < stretch_workers():
        _workers_started += 1
        threading.Thread(target=_stretch_worker, name=f"stretch-{_workers_started}", daemon=True).start()


def _stretch_worker() -> None:
    while True:
        with _jobs_lock:
            while not _queue:
                _jobs_lock.wait()
            out = _queue.pop(0)
            job = _jobs.get(out)
            if not job:
                continue
            job["state"] = "running"

        def progress(p, job=job):
            job["p"] = p
            events.publish({"type": "stretch", "song": job["song"], "key": job["key"], "rate": job["rate"], "p": round(p, 3)})

        try:
            with file_lock(out):
                _render_stretch(job["src"], out, job["rate"], progress, job["engine"])
            with _jobs_lock:
                _jobs.pop(out, None)
        except Exception as e:
            msg = e.detail if isinstance(e, HTTPException) else f"{type(e).__name__}: {e}"
            with _jobs_lock:
                job.update(state="failed", error=str(msg))
            events.publish({"type": "stretch", "song": job["song"], "key": job["key"], "rate": job["rate"], "p": None,
                            "error": str(msg)})


def stretched(song_id: str, path: Path, key: str, rate: float, timeout: float = 600) -> Path:
    """The file at this speed, waiting for it (tests, scripts; the routes answer with the job instead)."""
    t = time.time()
    while True:
        r = stretch_or_job(song_id, path, key, rate)
        if isinstance(r, Path):
            return r
        if time.time() - t > timeout:
            raise HTTPException(504, "变速处理超时")
        time.sleep(0.2)


_PCT = re.compile(rb"(\d{1,3})%")


def _rubberband(cmd: list[str], progress) -> tuple[int, bytes]:
    """Run rubberband, reporting its progress (two passes, each counting 0-100 % on stderr) as 0..0.9; returns the
    exit code and the end of its output for an error message."""
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    tail, passno, last = b"", 0, 0.0
    while chunk := proc.stderr.read1(4096):  # as it comes: the percentages are redrawn with "\r"
        tail = (tail + chunk)[-2000:]
        if b"Pass 2" in chunk:
            passno = 1
        hits = _PCT.findall(chunk)
        if hits and time.monotonic() - last > 0.25:
            progress(0.9 * (passno + min(100, int(hits[-1])) / 100) / 2)
            last = time.monotonic()
    return proc.wait(), tail


def _render_stretch(path: Path, out: Path, rate: float, progress=lambda p: None, engine: str = "finer") -> Path:
    if not out.exists() or out.stat().st_mtime < path.stat().st_mtime:
        out.parent.mkdir(exist_ok=True)
        wav = out.with_suffix(".part.wav")
        src = out.with_suffix(".src.wav")  # an .m4a source, decoded for rubberband (core/audiofile.py)
        hint = "（变速要 Rubber Band 3.0 以上的 rubberband 命令；python -m drumscribe.doctor 可检查）"
        try:
            progress(0.0)
            code, err = _rubberband(["rubberband", *(["-3"] if engine == "finer" else []), "-T", f"{rate}",
                                     str(audiofile.to_wav(path, src)), str(wav)], progress)
        except (OSError, RuntimeError) as e:
            raise HTTPException(500, f"rubberband failed: {e}{hint}")
        finally:
            src.unlink(missing_ok=True)
        if code != 0 or not wav.exists():
            raise HTTPException(500, f"rubberband failed: {err.decode(errors='replace')[-300:]}{hint}")
        progress(0.9)
        tmp = out.with_suffix(".part.m4a")
        r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-ar", "44100", "-c:a", "aac", "-b:a", "192k", str(tmp)],
                           capture_output=True)
        wav.unlink(missing_ok=True)
        if r.returncode != 0 or not tmp.exists():
            raise HTTPException(500, f"ffmpeg failed: {r.stderr.decode()[-300:]}")
        tmp.replace(out)
        progress(1.0)
        _trim_stretch_cache()
    else:
        out.touch()  # mark as recently used
    return out


def _trim_stretch_cache() -> None:
    # finished files only: *.part.m4a is another track still being encoded
    files = sorted((f for f in paths.WORK.glob("*/ui_cache/stretch/*.m4a") if not f.name.endswith(".part.m4a")),
                   key=lambda f: f.stat().st_mtime)
    total = sum(f.stat().st_size for f in files)
    for f in files:
        if total <= STRETCH_CAP:
            break
        total -= f.stat().st_size
        f.unlink()


def cache(song_id: str) -> Path:
    c = song_dir(song_id) / "ui_cache"
    c.mkdir(exist_ok=True)
    return c
