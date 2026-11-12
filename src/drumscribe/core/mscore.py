"""The MuseScore 4 command line: converts what we cannot read ourselves (Guitar Pro, MuseScore files) to MusicXML or
MIDI. Used by every score import (core/sources.py; a drum track's notes, parts/drums/importer.py)."""

import os
import subprocess
from pathlib import Path

MSCORE = Path(os.environ.get("DRUMSCRIBE_MSCORE", "/Applications/MuseScore 4.app/Contents/MacOS/mscore"))


def mscore_export(score: Path, out: Path) -> Path:
    """Export a score MuseScore can open to `out` (format by its suffix); kept while newer than the score."""
    if out.exists() and out.stat().st_mtime >= score.stat().st_mtime:
        return out
    if not MSCORE.exists():
        raise FileNotFoundError(f"MuseScore CLI not found at {MSCORE} (set DRUMSCRIBE_MSCORE)")
    out.parent.mkdir(parents=True, exist_ok=True)
    # MuseScore 4 may crash while shutting down after a successful export, so judge by the output file.
    subprocess.run([str(MSCORE), "-o", str(out), str(score)], capture_output=True, timeout=300)
    if not out.exists() or out.stat().st_size == 0 or out.stat().st_mtime < score.stat().st_mtime:
        raise RuntimeError(f"MuseScore failed to export {score} -> {out}")
    return out
