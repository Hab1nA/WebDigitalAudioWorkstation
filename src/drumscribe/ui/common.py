"""Helpers the core API (ui/server.py) and the parts' APIs share: finding a song folder, its UI cache, and the
pitch-preserving time stretch of any audio file of it.
"""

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


def stretched(song_id: str, path: Path, key: str, rate: float) -> Path:
    """Pitch-preserving time stretch: Rubber Band R3 ("finer") engine, encoded to AAC (~7 MB per 4-minute
    track and speed), cached per song; ~15 s per track the first time."""
    if abs(rate - 1.0) < 1e-6:
        return path
    if rate not in RATES:
        raise HTTPException(400, f"rate must be one of {RATES}")
    out = cache(song_id) / "stretch" / f"{key}@{rate:.2f}.m4a"
    # one render per file: a second request for the same track and speed (e.g. after a page reload while the
    # first is still running) waits for it instead of writing the same temporary files at the same time
    with file_lock(out):
        return _render_stretch(path, out, rate, lambda p: events.publish(
            {"type": "stretch", "song": song_id, "key": key, "rate": rate, "p": round(p, 3)}))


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


def _render_stretch(path: Path, out: Path, rate: float, progress=lambda p: None) -> Path:
    if not out.exists() or out.stat().st_mtime < path.stat().st_mtime:
        out.parent.mkdir(exist_ok=True)
        wav = out.with_suffix(".part.wav")
        src = out.with_suffix(".src.wav")  # an .m4a source, decoded for rubberband (core/audiofile.py)
        hint = "（变速要 Rubber Band 3.0 以上的 rubberband 命令；python -m drumscribe.doctor 可检查）"
        try:
            progress(0.0)
            code, err = _rubberband(["rubberband", "-3", "-T", f"{rate}", str(audiofile.to_wav(path, src)), str(wav)],
                                    progress)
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
