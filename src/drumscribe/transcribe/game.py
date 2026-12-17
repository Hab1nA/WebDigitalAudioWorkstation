"""GAME large ONNX singing transcription, run in the isolated Basic Pitch environment."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from .pitch import PitchNote, find_basic_pitch_python

ROOT = Path(__file__).resolve().parents[3]


def available() -> bool:
    env = os.environ.get("DRUMSCRIBE_GAME_DIR")
    c = [Path(env)] if env else []
    c += [ROOT / "work" / "tools" / "game_onnx" / "GAME-1.0.3-large-onnx"]
    return find_basic_pitch_python() is not None and any((p / "encoder.onnx").exists() for p in c)


def transcribe(wav: Path) -> list[PitchNote] | None:
    py = find_basic_pitch_python()
    script = Path(__file__).with_name("game_notes.py")
    if py is None or not script.exists():
        return None
    try:
        r = subprocess.run([str(py), str(script), str(wav)], capture_output=True, text=True, timeout=1200)
        if r.returncode != 0:
            return None
        line = next((x for x in reversed(r.stdout.splitlines()) if x.strip().startswith("[")), None)
        data = json.loads(line) if line else []
        return [PitchNote(start=float(a), end=float(b), pitch=int(round(p)), velocity=90, confidence=1.0)
                for a, b, p in data if b > a]
    except Exception:
        return None
