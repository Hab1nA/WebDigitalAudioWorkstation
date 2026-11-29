"""A song's audio files in any of the formats a library may hold them in: WAV (what the pipeline writes), FLAC, or AAC
in .m4a (a slimmed copy for a server: scripts/export_server.py). The program finds a file by its name without the
extension (find, glob) and reads it with read / duration, whatever it is.

libsndfile (soundfile) reads WAV and FLAC; .m4a goes through ffmpeg (ffprobe for its length), which a server holding
such a library needs installed. ffmpeg honours the file's edit list, so the encoder's priming samples are dropped and
the decoded audio starts where the original did (the same as the browser's decodeAudioData).
"""

from __future__ import annotations

import json
import subprocess
from functools import lru_cache
from pathlib import Path

import numpy as np

EXT = (".wav", ".flac", ".m4a")  # preference order when a name exists in more than one
SNDFILE = (".wav", ".flac", ".aif", ".aiff", ".ogg")  # what soundfile reads itself


def find(base: Path) -> Path | None:
    """The file `base` + one of EXT (base: a path without the extension, e.g. song/drums.BS-Roformer-SW)."""
    for ext in EXT:
        p = base.with_name(base.name + ext)
        if p.exists():
            return p
    return None


def glob(folder: Path, pattern: str = "*") -> list[Path]:
    """The audio files in folder whose name without the extension matches pattern; one per name (EXT's order)."""
    if not folder.is_dir():
        return []
    best: dict[str, Path] = {}
    for p in folder.glob(pattern + ".*"):
        if p.name.startswith("."):  # hidden: macOS' "._name" sidecars (Finder metadata, left by copying elsewhere)
            continue
        ext = p.suffix.lower()
        if ext in EXT and (p.stem not in best or EXT.index(ext) < EXT.index(best[p.stem].suffix.lower())):
            best[p.stem] = p
    return sorted(best.values())


def is_audio(p: Path) -> bool:
    return p.suffix.lower() in EXT


def _probe(path: Path) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                        "stream=sample_rate,channels:format=duration", "-of", "json", str(path)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe {path.name}: {r.stderr.strip()[-200:]}")
    info = json.loads(r.stdout)
    st = info["streams"][0]
    return {"sr": int(st["sample_rate"]), "channels": int(st["channels"]), "duration": float(info["format"]["duration"])}


@lru_cache(maxsize=256)
def _probe_cached(path: str, mtime: float) -> dict:
    return _probe(Path(path))


def duration(path: Path) -> float:
    """Length in seconds."""
    if path.suffix.lower() in SNDFILE:
        import soundfile as sf

        return float(sf.info(str(path)).duration)
    return _probe_cached(str(path), path.stat().st_mtime)["duration"]


def read(path: Path, dtype: str = "float32", always_2d: bool = True) -> tuple[np.ndarray, int]:
    """(samples, sample rate), as soundfile.read gives them: (frames, channels) when always_2d."""
    if path.suffix.lower() in SNDFILE:
        import soundfile as sf

        return sf.read(path, dtype=dtype, always_2d=always_2d)
    info = _probe_cached(str(path), path.stat().st_mtime)
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "f32le", "-acodec", "pcm_f32le", "-"],
                       capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg {path.name}: {r.stderr.decode(errors='replace').strip()[-200:]}")
    y = np.frombuffer(r.stdout, np.float32).reshape(-1, info["channels"]).astype(dtype, copy=False)
    if not always_2d and y.shape[1] == 1:
        y = y[:, 0]
    return y, info["sr"]


def to_wav(path: Path, out: Path) -> Path:
    """For a tool that reads only what libsndfile does (rubberband): path itself, or decoded to out (a .wav)."""
    if path.suffix.lower() in SNDFILE:
        return path
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(path), "-c:a", "pcm_s16le", str(out)], capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg {path.name}: {r.stderr.decode(errors='replace').strip()[-200:]}")
    return out
