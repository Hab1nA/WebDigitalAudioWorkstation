"""Transcription: a key estimate for readable scores (Krumhansl profiles on the average chroma).

The tempo/beat pipeline does not need a key; the score does: without it every black key is an accidental. The key is
only a hint for engraving and can be changed later.
"""

from __future__ import annotations

from pathlib import Path

import librosa
import numpy as np

ROOTS = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
# fifths for a major key on each pitch class
FIFTHS = {0: 0, 7: 1, 2: 2, 9: 3, 4: 4, 11: 5, 6: 6, 1: 7, 5: -1, 10: -2, 3: -3, 8: -4}


def detect_key(mix_wav: Path) -> tuple[str, int]:
    """(name, MusicXML fifths); minor keys use their relative major's signature."""
    try:
        y, sr = librosa.load(mix_wav, sr=22050, mono=True)
        chroma = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=512).mean(axis=1)
        chroma = chroma / max(1e-9, np.linalg.norm(chroma))
        best = (-1e9, 0, False)
        for root in range(12):
            for profile, minor in ((MAJOR, False), (MINOR, True)):
                p = np.roll(profile, root)
                p = p / max(1e-9, np.linalg.norm(p))
                score = float(chroma @ p)
                if score > best[0]:
                    best = (score, root, minor)
        _, root, minor = best
        major_root = (root + 3) % 12 if minor else root
        return ROOTS[root] + ("m" if minor else ""), int(FIFTHS.get(major_root, 0))
    except Exception:
        return "C", 0
