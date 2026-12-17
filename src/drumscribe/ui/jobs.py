"""Task queue: the processing steps of every song (steps.py), in two lanes.

    heavy  stems, drumsep          one at a time: minutes each, they use the whole machine
    light  beats, drums, fine      two at a time beside it: seconds, so a new song's beats never wait for another
                                   song's 5-minute separation

Within a lane, earlier steps go first across songs (priority = the step's place in steps.ORDER, then queue order):
every queued song gets its stems — practice with the parts — before any song gets its drum kit pieces.

Each task runs `python -m drumscribe.core.steps run <step> <song>` in a subprocess (killable, and a crash cannot take the
server down). When a task finishes, plan() queues whatever that song can do next: steps that are missing or stale
(an input changed) and whose inputs are current. A step whose last task failed or was cancelled is not queued again by
itself; the user retries it (or re-runs it with another algorithm).

Tasks are kept in work/_tasks.json so the library still shows them after a restart: queued tasks, and tasks the
server's own shutdown interrupted, carry on by themselves.
"""

import json
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from ..core import ingest, paths, steps
from ..core.paths import ROOT
from . import events

AUDIO_EXT = (".flac", ".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".aiff", ".aif")
LANES = {"heavy": 1, "light": 2}  # workers per lane
LOG_LINES = 40
ACTIVE = ("queued", "running")
_PROGRESS = re.compile(r"(\d{1,3})%\|")  # tqdm bars of the separators
_ETA = re.compile(r"\[(?:\d+:)?\d+:\d+<((?:\d+:)?\d+:\d+)")  # tqdm "[elapsed<remaining": remaining time

_lock = threading.Lock()
_wake = threading.Condition(_lock)
_tasks: list[dict] = []
_procs: dict[str, subprocess.Popen] = {}
_started = False
_stopping = False


def _tasks_file() -> Path:
    return paths.WORK / "_tasks.json"


def _save() -> None:
    """A task was added, started, ended or changed state: kept on disk (a restart carries on) and told to the open
    pages. Call with _lock held."""
    paths.WORK.mkdir(parents=True, exist_ok=True)
    f = _tasks_file()
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(json.dumps(_tasks, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f)
    _publish(status=True)


def _publish(status: bool) -> None:
    """The task list to the open pages (events.py); status=False: only progress moved (not written to disk: the
    list in memory is what pages read). Call with _lock held."""
    events.publish({"type": "tasks", "status": status,
                    "tasks": [{**t, "log": t.get("log", [])[-12:]} for t in _tasks]})


def _load() -> None:
    global _tasks
    try:
        _tasks = json.loads(_tasks_file().read_text(encoding="utf-8")) if _tasks_file().exists() else []
    except ValueError:
        _tasks = []
    for t in _tasks:
        # running: the server died without its shutdown handler; resume: stopped by a shutdown -> carry on
        if t["status"] == "running" or (t["status"] == "interrupted" and t.pop("resume", False)):
            t.update(status="queued", started=None, finished=None, error=None, progress=None)
    _save()


def start() -> None:
    """Load the task list, plan the songs the library manages, start the workers (once per process)."""
    global _started
    with _lock:
        if _started:
            return
        _started = True
        _load()
    for d in sorted(paths.WORK.iterdir()) if paths.WORK.is_dir() else []:
        if d.is_dir() and not d.name.startswith("_") and (d / steps.STEPS_JSON).exists():
            plan(d.name)
    for lane, n in LANES.items():
        for _ in range(n):
            threading.Thread(target=_worker, args=(lane,), daemon=True).start()


def stop() -> None:
    """Server shutdown: stop running steps and remember them as interrupted (not failed)."""
    global _stopping
    with _lock:
        _stopping = True
        for t in _tasks:
            if t["status"] == "running":
                t.update(status="interrupted", finished=time.time(), error="服务停止时还在处理，下次启动会自动继续", resume=True)
        _save()
        for p in _procs.values():
            p.terminate()


# ------------------------------------------------------------------ queueing


def _title(song_id: str) -> str:
    p = paths.WORK / song_id / "title.txt"
    return (p.read_text(encoding="utf-8").strip() if p.exists() else "") or song_id


def _new(song_id: str, step: str, algo: str, reason: str) -> dict:
    meta = ingest.load_song_json(paths.WORK / song_id) or {}
    t = {"id": uuid.uuid4().hex[:8], "song": song_id, "title": _title(song_id), "step": step, "algo": algo,
         "lane": steps.STEPS[step].lane, "reason": reason, "duration": meta.get("duration"), "status": "queued",
         "created": time.time(), "started": None, "finished": None, "progress": None, "log": [], "error": None,
         "warnings": []}
    # an older finished task of the same step is superseded
    _tasks[:] = [o for o in _tasks if not (o["song"] == song_id and o["step"] == step and o["status"] not in ACTIVE)]
    _tasks.append(t)
    return t


def plan(song_id: str) -> list[dict]:
    """Queue every step of the song that is missing or stale, that is turned on, and that is not already queued /
    running or waiting for the user after a failure. Steps whose inputs are not ready yet are queued too: the
    workers start them when their inputs are done."""
    song_dir = paths.WORK / song_id
    if not song_dir.is_dir():
        return []
    st = steps.status(song_dir)
    added = []
    with _wake:
        mine = {t["step"]: t for t in _tasks if t["song"] == song_id}
        for s, t in mine.items():  # a failure of a step that now has nothing to do is no longer the user's problem
            if st[s]["state"] in ("off", "skip") and t["status"] in ("failed", "cancelled", "interrupted"):
                t.update(status="skipped", error=None)
        for s in steps.ORDER:
            if st[s]["state"] not in ("missing", "stale"):
                continue
            last = mine.get(s)
            if last and last["status"] in ACTIVE + ("failed", "cancelled"):
                continue
            # an input that is off (drums off) or waiting after a failure never becomes ready: leave the step
            if any(st[d]["state"] in ("off", "skip") or (d in mine and mine[d]["status"] in ("failed", "cancelled"))
                   for d in steps.STEPS[s].deps):
                continue
            added.append(_new(song_id, s, st[s]["algo"], "stale" if st[s]["state"] == "stale" else "new"))
            mine[s] = added[-1]
        _save()
        _wake.notify_all()
    return added


def rerun(song_id: str, step: str, algo: str | None = None) -> dict:
    """Run a step again (possibly with another algorithm); what depends on it becomes stale and follows by itself."""
    st = steps.STEPS[step]
    algo = algo or steps.algo(paths.WORK / song_id, step)
    if algo not in st.algos:
        raise ValueError(f"「{st.name}」没有算法 {algo}")
    with _wake:
        if any(t["song"] == song_id and t["step"] == step and t["status"] == "running" for t in _tasks):
            raise ValueError(f"「{st.name}」正在处理，先取消")
        # queued dependents would run on the old result first: dropped here, planned again after the re-run
        later = _descendants(step) | {step}
        _tasks[:] = [t for t in _tasks if not (t["song"] == song_id and t["step"] in later and t["status"] == "queued")]
        t = _new(song_id, step, algo, "rerun")
        _save()
        _wake.notify_all()
    return t


def _descendants(step: str) -> set[str]:
    out, todo = set(), [step]
    while todo:
        s = todo.pop()
        for o in steps.ORDER:
            if s in steps.STEPS[o].deps and o not in out:
                out.add(o)
                todo.append(o)
    return out


def retry(task_id: str) -> dict:
    with _wake:
        t = _find(task_id)
        if t["status"] not in ("failed", "interrupted", "cancelled"):
            raise ValueError("只有失败 / 中断 / 取消的任务可以重试")
        t.update(status="queued", started=None, finished=None, error=None, log=[], warnings=[], progress=None)
        t.pop("resume", None)
        t.pop("eta_s", None)
        _save()
        _wake.notify_all()
    plan(t["song"])  # the steps after it were left alone while it was failed
    return t


def cancel(task_id: str) -> dict:
    with _wake:
        t = _find(task_id)
        if t["status"] == "queued":
            t.update(status="cancelled", finished=time.time())
        elif t["status"] == "running" and t["id"] in _procs:
            t["cancel"] = True
            _procs[t["id"]].terminate()
        _save()
        return t


def dismiss(task_id: str) -> None:
    """Remove a finished task from the list (its result, if any, stays)."""
    with _wake:
        t = _find(task_id)
        if t["status"] in ACTIVE:
            raise ValueError("先取消这个任务")
        _tasks.remove(t)
        _save()


def cancel_song(song_id: str) -> None:
    """Cancel everything queued for the song and stop what is running (before deleting it)."""
    with _wake:
        for t in _tasks:
            if t["song"] == song_id and t["status"] == "queued":
                t.update(status="cancelled", finished=time.time())
            elif t["song"] == song_id and t["status"] == "running" and t["id"] in _procs:
                t["cancel"] = True
                _procs[t["id"]].terminate()
        _save()


def forget_song(song_id: str) -> None:
    """The song is being deleted: drop its tasks. Refuses while one is queued or running."""
    with _wake:
        if any(t["song"] == song_id and t["status"] in ACTIVE for t in _tasks):
            raise ValueError("这首歌还在处理：先取消")
        _tasks[:] = [t for t in _tasks if t["song"] != song_id]
        _save()


def snapshot() -> list[dict]:
    with _lock:
        return [dict(t) for t in _tasks]


def busy(song_id: str) -> bool:
    with _lock:
        return any(t["song"] == song_id and t["status"] in ACTIVE for t in _tasks)


def _find(task_id: str) -> dict:
    for t in _tasks:
        if t["id"] == task_id:
            return t
    raise KeyError(task_id)


# ------------------------------------------------------------------ running


def _runnable(t: dict) -> bool:
    """Its inputs are done and current, and nothing it depends on is still queued or running. A queued step that
    turned out to have nothing to do (no drums found) is dropped here."""
    deps = steps.STEPS[t["step"]].deps
    if steps.status(paths.WORK / t["song"])[t["step"]]["state"] in ("skip", "off"):
        t.update(status="skipped", finished=time.time())
        _save()
        return False
    if any(o["song"] == t["song"] and o["step"] in deps and o["status"] in ACTIVE for o in _tasks):
        return False
    return steps.ready(paths.WORK / t["song"], t["step"])


def priority(t: dict) -> tuple:
    return steps.ORDER.index(t["step"]), t["created"]


def _worker(lane: str) -> None:
    while True:
        with _wake:
            task = None
            while task is None:
                if not _stopping:
                    queued = sorted((t for t in _tasks if t["lane"] == lane and t["status"] == "queued"), key=priority)
                    task = next((t for t in queued if _runnable(t)), None)
                if task is None:
                    _wake.wait(timeout=5)
            task.update(status="running", started=time.time(), progress=None)
            _save()
        _run(task)
        if task["status"] == "done":
            plan(task["song"])
        elif task["status"] == "interrupted":
            # killed by a signal: usually the whole server is being stopped (the terminal / process group gets it
            # first); give the shutdown handler a moment instead of starting, and losing, the next task
            time.sleep(3)
        with _wake:
            _wake.notify_all()


def _command(t: dict) -> list[str]:
    return [sys.executable, "-u", "-m", "drumscribe.core.steps", "run", t["step"], str(paths.WORK / t["song"]), "--algo", t["algo"]]


def _run(t: dict) -> None:
    try:
        proc = subprocess.Popen(_command(t), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                                cwd=ROOT)
    except OSError as e:
        with _lock:
            t.update(status="failed", finished=time.time(), error=f"无法启动处理程序：{e}")
            _save()
        return
    with _lock:
        _procs[t["id"]] = proc
    error, last_save = None, 0.0
    for raw in proc.stdout:
        line = raw.rstrip("\n").split("\r")[-1].rstrip()  # tqdm redraws with "\r": keep the line's last state
        if not line:
            continue
        with _lock:
            t["log"] = (t["log"] + [line])[-LOG_LINES:]
            if line.startswith("[error]"):
                error = line[len("[error]"):].strip()
            elif line.startswith("[warn]"):
                t["warnings"] = t.get("warnings", []) + [line[len("[warn]"):].strip()]
            m = _PROGRESS.search(line)
            if m:
                t["progress"] = min(1.0, int(m.group(1)) / 100)
            m = _ETA.search(line)
            if m:  # the separator's own estimate of the time left, and when it said so
                secs = 0
                for part in m.group(1).split(":"):
                    secs = secs * 60 + int(part)
                t["eta_s"], t["eta_at"] = secs, round(time.time(), 1)
            if time.time() - last_save > 1:  # progress lines come many times a second
                _publish(status=False)
                last_save = time.time()
    code = proc.wait()
    with _lock:
        _procs.pop(t["id"], None)
        if t.pop("cancel", False):
            t.update(status="cancelled", finished=time.time())
        elif t["status"] == "interrupted" or _stopping or code < 0:  # server shutting down / killed by a signal
            t.update(status="interrupted", finished=time.time(), error="处理被中断（服务停止），下次启动会自动继续",
                     resume=True)
        elif code == 0:
            t.update(status="done", finished=time.time(), progress=1.0)
        else:
            tail = [l for l in t["log"] if l.strip()][-1:]
            t.update(status="failed", finished=time.time(), error=error or f"处理失败（{' '.join(tail)[:200] or code}）")
        _save()
