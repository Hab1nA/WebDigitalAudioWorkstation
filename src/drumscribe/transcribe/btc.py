"""Transcription: optional BTC chord backend.

BTC (Bi-Directional Transformer for Chord Recognition, MIT) is a stronger chord model than the chroma templates.
The repo and its two 12 MB weights are kept outside the package; set `DRUMSCRIBE_BTC_DIR` or place the checkout at
`work/tools/BTC-ISMIR19`. The wrapper runs its `test.py` on a temporary copy of the mix and maps the `.lab` output
onto the existing `Chord` vocabulary. If the checkout or torch is missing, the caller keeps the chroma backend.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .chords import QUALITIES, ROOTS, ROOTS_FLAT, Chord
from .tempo import TempoResult

ROOT = Path(__file__).resolve().parents[3]
QUALITY_MAP = {
    "maj": "maj", "": "maj", "min": "min", "maj7": "maj7", "min7": "min7", "7": "7",
    "dim": "dim", "dim7": "dim", "hdim7": "dim", "sus4": "sus4", "sus2": "sus4",
    "min6": "min", "maj6": "maj", "aug": "maj", "minmaj7": "min",
}


def repo_dir() -> Path | None:
    env = os.environ.get("DRUMSCRIBE_BTC_DIR")
    c = [Path(env)] if env else []
    c += [ROOT / "work" / "tools" / "BTC-ISMIR19"]
    for p in c:
        if (p / "test.py").exists() and (p / "test" / "btc_model_large_voca.pt").exists():
            return p
    return None


def available() -> bool:
    return repo_dir() is not None


def _chord_name(label: str, flat: bool) -> tuple[str, int | None, str | None]:
    if label in ("N", "X", ""):
        return "N", None, None
    root_name, _, quality = label.partition(":")
    if root_name not in ROOTS:
        return "N", None, None
    root = ROOTS.index(root_name)
    q = QUALITY_MAP.get(quality, "maj")
    shown = (ROOTS_FLAT if flat else ROOTS)[root] + next((s for name, _, s in QUALITIES if name == q), "")
    return shown, root, q


def detect(mix_wav: Path, tempo: TempoResult, *, flat: bool = False) -> list[Chord] | None:
    repo = repo_dir()
    if repo is None:
        return None
    with tempfile.TemporaryDirectory(prefix="drumscribe-btc-") as d:
        tmp, out = Path(d) / "in", Path(d) / "out"
        tmp.mkdir()
        out.mkdir()
        # BTC scans a directory; a copy keeps the source tree untouched.
        shutil.copyfile(mix_wav, tmp / "mix.wav")
        r = subprocess.run([sys.executable, "test.py", "--audio_dir", str(tmp), "--save_dir", str(out),
                            "--voca", "True"], cwd=repo, capture_output=True, text=True, timeout=900)
        labs = list(out.glob("*.lab"))
        if r.returncode != 0 or not labs:
            return None
        rows: list[tuple[float, float, str]] = []
        for line in labs[0].read_text(encoding="utf-8", errors="ignore").splitlines():
            parts = line.split()
            if len(parts) == 3:
                try:
                    rows.append((float(parts[0]), float(parts[1]), parts[2]))
                except ValueError:
                    continue
    chords: list[Chord] = []
    for start, end, label in rows:
        if end <= start:
            continue
        symbol, root, quality = _chord_name(label, flat)
        b0, b1 = tempo.beat_at(start), tempo.beat_at(end)
        if b1 <= b0:
            continue
        if chords and chords[-1].symbol == symbol and abs(chords[-1].end_beat - b0) < 1e-6:
            chords[-1].end_beat, chords[-1].end = b1, end
            continue
        chords.append(Chord(start_beat=b0, end_beat=b1, start=start, end=end,
                            symbol=symbol, root=root, quality=quality, confidence=1.0))
    return chords or None
