"""Transcription: render guide audio from the preview MIDI with FluidSynth.

The preview MIDI carries the exact tempo map and a GM program per part, so FluidSynth gives a real instrument
category (electric bass / voice / piano / drum kit) at the project's own timing. MuseScore is left for engraving:
its CLI playback was slow to align and its percussion rendering is silent on this machine.

FluidSynth and a GM SoundFont are local tools; set `DRUMSCRIBE_FLUIDSYNTH` and `DRUMSCRIBE_SF3` when they are not in
the default locations. If either is missing, the pipeline falls back to the built-in `synth.py` guide sounds.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def find_fluidsynth() -> Path | None:
    env = os.environ.get("DRUMSCRIBE_FLUIDSYNTH")
    c = [Path(env)] if env else []
    p = shutil.which("fluidsynth")
    if p:
        c.append(Path(p))
    c += [ROOT / "work" / "tools" / "fluidsynth" /
          "fluidsynth-v2.6.4-win10-x64-cpp11" / "bin" / "fluidsynth.exe",
          Path(r"C:\Program Files\FluidSynth\bin\fluidsynth.exe")]
    return next((x for x in c if x.exists()), None)


def find_soundfont() -> Path | None:
    env = os.environ.get("DRUMSCRIBE_SF3") or os.environ.get("DRUMSCRIBE_SF2")
    c = [Path(env)] if env else []
    c += [Path(r"C:\Program Files\MuseScore 4\sound\MS Basic.sf3"),
          Path(r"C:\Program Files\MuseScore 4\sound\MuseScore_General.sf3"),
          ROOT / "work" / "tools" / "soundfont.sf3"]
    return next((x for x in c if x.exists()), None)


def available() -> bool:
    return find_fluidsynth() is not None and find_soundfont() is not None


def _normalize_preview(path: Path) -> bool:
    """Peak-normalize a rendered preview to 0.7; remove it and return False when it is silent."""
    try:
        import numpy as np
        import soundfile as sf
        y, sr = sf.read(path, dtype="float32")
    except Exception:
        return True
    peak = float(np.max(np.abs(y))) if len(y) else 0.0
    if peak <= 1e-9:
        path.unlink(missing_ok=True)
        return False
    try:
        sf.write(path, np.clip(y * (0.7 / peak), -1.0, 1.0), sr, subtype="PCM_16")
    except Exception:
        pass
    return True


def render(midi: Path, out: Path, duration: float, sample_rate: int = 44100) -> Path | None:
    fs, sf = find_fluidsynth(), find_soundfont()
    if fs is None or sf is None or not midi.exists():
        return None
    out.parent.mkdir(parents=True, exist_ok=True)
    raw = out.with_name(out.stem + "_raw.wav")
    try:
        subprocess.run([str(fs), "-i", "-F", str(raw), "-T", "wav", "-R", "0", "-g", "0.65",
                        "-o", "synth.reverb.active=0", "-o", "synth.chorus.active=0", str(sf), str(midi)],
                       capture_output=True, timeout=600)
    except Exception:
        raw.unlink(missing_ok=True)
        return None
    if not raw.exists() or raw.stat().st_size < 1024:
        raw.unlink(missing_ok=True)
        return None
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(raw), "-af", "apad",
                        "-t", f"{max(0.1, duration):.6f}", "-ac", "1", "-ar", str(int(sample_rate)),
                        "-c:a", "pcm_s16le", str(out)], capture_output=True)
    raw.unlink(missing_ok=True)
    if r.returncode != 0 or not out.exists() or out.stat().st_size < 1024:
        return None
    if not _normalize_preview(out):
        return None
    return out
