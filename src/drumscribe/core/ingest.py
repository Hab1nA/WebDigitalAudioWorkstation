"""Adding a song: check the uploaded file in seconds, then store it as the song's own source.flac.

Every later step (separation, beats, the browser's waveform and playback) reads that one file, so formats the models
or the browser cannot read (AAC .m4a, AIFF in Chrome), other sample rates, mono and files elsewhere on disk all stop
mattering, and the mix and the stems share one decoder (no MP3 padding offsets).

Each song gets a folder work/<id>/ with song.json; the id is the file name plus a short random suffix, so two songs
both called "01.mp3" can coexist. The shown title is title.txt (the file name without extension; renamable).
"""

import json
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import numpy as np
import soundfile as sf

from . import paths

SR = 44100
MIN_SECONDS = 5
MAX_MINUTES = 12  # separation memory grows with length: 4 min ≈ 5 GB, 8 min ≈ 8.4 GB (docs/import-risks.md)
MIN_FREE_GB = 5  # a 4-minute song takes ≈ 0.6 GB once processed, plus the speed-change cache
SILENT_PEAK = 1e-3  # -60 dBFS
SOURCE = "source.flac"
SONG_JSON = "song.json"


INSTALL_FFMPEG = "brew install ffmpeg" if sys.platform == "darwin" else "sudo apt install ffmpeg"


class IngestError(ValueError):
    """A file we cannot use; the message is shown to the user as is."""


def _check_tools() -> None:
    missing = [t for t in ("ffmpeg", "ffprobe") if shutil.which(t) is None]
    if missing:
        raise IngestError(f"服务器缺少 {' / '.join(missing)}，无法读取音频（{INSTALL_FFMPEG}）")


def check_disk(path: Path | None = None) -> None:
    path = paths.WORK if path is None else path
    path.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(path).free / 1e9
    if free < MIN_FREE_GB:
        raise IngestError(f"磁盘空间不足：只剩 {free:.1f} GB（至少需要 {MIN_FREE_GB} GB）。先在曲目库里删掉一些不用的歌")


def probe(path: Path) -> dict:
    """ffprobe facts about the first audio stream; IngestError if there is none."""
    _check_tools()
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                        "stream=codec_name,sample_rate,channels:format=duration,format_name", "-of", "json", str(path)],
                       capture_output=True, text=True, timeout=60)
    info = json.loads(r.stdout or "{}") if r.returncode == 0 else {}
    streams = info.get("streams") or []
    if not streams:
        raise IngestError("读不出音频：文件可能损坏，或者不是音频文件")
    s, f = streams[0], info.get("format", {})
    return {"codec": s.get("codec_name"), "sample_rate": int(s.get("sample_rate") or 0),
            "channels": int(s.get("channels") or 0), "format": f.get("format_name"),
            "duration": float(f.get("duration") or 0)}


def slug(name: str) -> str:
    """A folder-safe version of a file name: no path / control / URL-special characters, no leading '_' or '.'."""
    s = re.sub(r'[\x00-\x1f/\\:*?"<>|#%]+', " ", name)
    s = re.sub(r"\s+", " ", s).strip(" ._")
    return s[:60].strip(" ._") or "song"


def new_song(upload: Path, original_name: str) -> dict:
    """Validate `upload`, decode it to work/<id>/source.flac and write song.json. Returns the song.json content.
    The upload itself is left for the caller to remove."""
    meta = probe(upload)
    if meta["duration"] and meta["duration"] > MAX_MINUTES * 60:
        raise IngestError(f"太长了（{meta['duration'] / 60:.0f} 分钟）：最长 {MAX_MINUTES} 分钟。长的现场录音请先剪成单曲")
    check_disk()
    stem = Path(original_name).stem
    sid = f"{slug(stem)}-{uuid.uuid4().hex[:6]}"
    song_dir = paths.WORK / sid
    tmp_dir = paths.WORK / f"_incoming/{sid}"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        wav = tmp_dir / "decoded.wav"
        # first audio stream only (cover art is a video stream), stereo, 44.1 kHz, float so nothing clips on the way
        r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(upload), "-map", "0:a:0", "-vn",
                            "-ac", "2", "-ar", str(SR), "-c:a", "pcm_f32le", str(wav)], capture_output=True, text=True,
                           timeout=600)
        if r.returncode != 0 or not wav.exists():
            raise IngestError("音频解码失败：文件可能损坏，或者不完整")
        y, sr = sf.read(wav, dtype="float32", always_2d=True)
        seconds = len(y) / sr
        if seconds < MIN_SECONDS:
            raise IngestError(f"太短了（{seconds:.1f} 秒）：至少 {MIN_SECONDS} 秒")
        peak = float(np.abs(y).max()) if len(y) else 0.0
        if peak < SILENT_PEAK:
            raise IngestError("这个文件几乎是静音")
        if peak > 1.0:  # float sources can exceed full scale; keep the shape, avoid clipping in the 24-bit file
            y /= peak
        flac = tmp_dir / SOURCE
        sf.write(flac, y, sr, subtype="PCM_24")
        song = {"id": sid, "original_name": original_name, "created": time.time(), "duration": round(seconds, 3),
                "source": {k: meta[k] for k in ("codec", "sample_rate", "channels", "format")}}
        (tmp_dir / SONG_JSON).write_text(json.dumps(song, ensure_ascii=False, indent=1), encoding="utf-8")
        (tmp_dir / "title.txt").write_text(" ".join(stem.split())[:200] + "\n", encoding="utf-8")
        # managed by the task queue from now on (steps.py): nothing done yet, drum transcription on
        (tmp_dir / "steps.json").write_text(json.dumps({"settings": {"drums": True}, "steps": {}}), encoding="utf-8")
        wav.unlink()
        tmp_dir.rename(song_dir)  # the song appears complete or not at all
    except BaseException:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
    return song


def load_song_json(song_dir: Path) -> dict | None:
    p = song_dir / SONG_JSON
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except (OSError, ValueError):
        return None
