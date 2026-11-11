"""Helpers the core API (ui/server.py) and the parts' APIs share: finding a song folder, its UI cache, and the
pitch-preserving time stretch of any audio file of it.
"""

import subprocess
import threading
from pathlib import Path

from fastapi import HTTPException

from . import data


def song_dir(song_id: str) -> Path:
    d = data.WORK / song_id
    if not d.is_dir() or d.name.startswith("_") or d.resolve().parent != data.WORK.resolve():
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
        return _render_stretch(path, out, rate)


def _render_stretch(path: Path, out: Path, rate: float) -> Path:
    if not out.exists() or out.stat().st_mtime < path.stat().st_mtime:
        out.parent.mkdir(exist_ok=True)
        wav = out.with_suffix(".part.wav")
        hint = "（变速要 Rubber Band 3.0 以上的 rubberband 命令；python -m drumscribe.doctor 可检查）"
        try:
            r = subprocess.run(["rubberband", "-q", "-3", "-T", f"{rate}", str(path), str(wav)], capture_output=True)
        except OSError as e:
            raise HTTPException(500, f"rubberband failed: {e}{hint}")
        if r.returncode != 0 or not wav.exists():
            raise HTTPException(500, f"rubberband failed: {r.stderr.decode()[-300:]}{hint}")
        tmp = out.with_suffix(".part.m4a")
        r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-ar", "44100", "-c:a", "aac", "-b:a", "192k", str(tmp)],
                           capture_output=True)
        wav.unlink(missing_ok=True)
        if r.returncode != 0 or not tmp.exists():
            raise HTTPException(500, f"ffmpeg failed: {r.stderr.decode()[-300:]}")
        tmp.replace(out)
        _trim_stretch_cache()
    else:
        out.touch()  # mark as recently used
    return out


def _trim_stretch_cache() -> None:
    # finished files only: *.part.m4a is another track still being encoded
    files = sorted((f for f in data.WORK.glob("*/ui_cache/stretch/*.m4a") if not f.name.endswith(".part.m4a")),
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
