"""Reference labels: a MuseScore score (.mscz/.mscx) or a MIDI file per song.

MuseScore files are exported to MIDI (and PDF / MusicXML, for viewing) with the MuseScore CLI and cached
under work/_references/<folder>-<score name>/; the cache is refreshed whenever the score is newer.
"""

import os
import subprocess
from pathlib import Path

from ..core.paths import WORK

MSCORE = Path(os.environ.get("DRUMSCRIBE_MSCORE", "/Applications/MuseScore 4.app/Contents/MacOS/mscore"))
SCORE_SUFFIXES = (".mscz", ".mscx")
CACHE = WORK / "_references"
ROLL_GAP = 0.06  # same-pitch notes closer than this are one roll / tremolo (MuseScore expands them)


def _export(score: Path, out: Path) -> Path:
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


def _cache_dir(ref: Path) -> Path:
    # folder + name: dataset scores are all called score.mscz
    return CACHE / f"{ref.parent.name}-{ref.stem}"


def reference_midi(reference: str | Path) -> Path:
    """MIDI path for a reference: the file itself, or a cached export of a MuseScore score."""
    ref = Path(reference)
    if ref.suffix.lower() in SCORE_SUFFIXES:
        return _export(ref, _cache_dir(ref) / "reference.mid")
    return ref


def reference_pdf(reference: str | Path) -> Path | None:
    ref = Path(reference)
    if ref.suffix.lower() in SCORE_SUFFIXES:
        return _export(ref, _cache_dir(ref) / "reference.pdf")
    pdf = ref.with_suffix(".pdf")
    return pdf if pdf.exists() else None


def reference_musicxml(reference: str | Path) -> Path | None:
    """Uncompressed MusicXML of a MuseScore reference (for the viewer's score); None for a plain MIDI reference."""
    ref = Path(reference)
    if ref.suffix.lower() in SCORE_SUFFIXES:
        return _export(ref, _cache_dir(ref) / "reference.musicxml")
    return None


def reference_notes(reference: str | Path) -> list[tuple[float, int]]:
    """(time, GM pitch) of every reference note, with rolls collapsed to their first stroke."""
    import pretty_midi

    pm = pretty_midi.PrettyMIDI(str(reference_midi(reference)))
    notes, last = [], {}
    for t, p in sorted((n.start, n.pitch) for i in pm.instruments for n in i.notes):
        if t - last.get(p, -1.0) >= ROLL_GAP:
            notes.append((t, p))
        last[p] = t
    return notes
