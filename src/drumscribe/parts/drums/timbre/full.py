"""Full-drum-stem fallback for cymbal / hi-hat fine labels.

When the kit-piece substems from MDX23C-DrumSep are not available (e.g. a song imported through
MVSEP rather than the library), the substem classifier in `fine.py` cannot run. This small model
uses the same ADTOF cymbal/hihat hits and a short time-frequency patch from the full drum stem
(relative band energies in seven windows after the attack + ADTOF coarse class/confidence) to
predict crash / ride / hh_closed / hh_open. It is trained on the substem teacher labels of the
library songs; leave-one-song-out agreement with the teacher is ~78% for ride and ~70% for crash.
"""

from __future__ import annotations

from pathlib import Path

import librosa
import numpy as np

from ....core.paths import DATA
from ..events import Hit, Transcription

SR = 22050
HOP = 128
BANDS = [(150, 400), (400, 1000), (1000, 2000), (2000, 4000), (4000, 7000), (7000, 11000)]
WINDOWS = [(-0.005, 0.03), (0.03, 0.08), (0.08, 0.16), (0.16, 0.30), (0.30, 0.55),
           (0.55, 0.90), (0.90, 1.30)]
MODEL_PATH = DATA / "cymbal_full_clf.joblib"
FINE_CLASSES = ("crash", "ride", "hh_closed", "hh_open")


def features(y: np.ndarray, hits: list[Hit], sr: int = SR) -> np.ndarray:
    """(len(hits), 7*6 + 2) feature matrix from a full drum stem."""
    S = np.abs(librosa.stft(y, n_fft=1024, hop_length=HOP)) ** 2
    freqs = librosa.fft_frequencies(sr=sr, n_fft=1024)
    times = librosa.frames_to_time(np.arange(S.shape[1]), sr=sr, hop_length=HOP)
    B = np.array([np.sqrt(S[(freqs >= lo) & (freqs < hi)].mean(axis=0)) for lo, hi in BANDS])
    ref = np.percentile(B, 90, axis=1, keepdims=True) + 1e-9
    Bdb = 20 * np.log10(B / ref + 1e-9)
    rows = []
    for h in hits:
        t = float(h.time)
        v = []
        for a, b in WINDOWS:
            i0 = int(np.searchsorted(times, t + a))
            i1 = max(i0 + 1, int(np.searchsorted(times, t + b)))
            i0 = max(0, min(i0, Bdb.shape[1] - 1))
            i1 = max(i0 + 1, min(i1, Bdb.shape[1]))
            v.extend(np.median(Bdb[:, i0:i1], axis=1))
        v.append(1.0 if h.inst == "cymbal" else 0.0)
        v.append(float(h.confidence))
        rows.append(v)
    return np.asarray(rows, float)


def label_full_hits(tr: Transcription, drum_wav: Path, *, model=None) -> int:
    """Label `hihat` / `cymbal` hits from the full drum stem; returns number of hits labelled."""
    hits = [h for h in tr.hits if h.inst in ("hihat", "cymbal")]
    if not hits:
        return 0
    if model is None:
        import joblib

        if not MODEL_PATH.exists():
            return 0
        model = joblib.load(MODEL_PATH)
    y, sr = librosa.load(str(drum_wav), sr=SR, mono=True)
    X = features(y, hits, sr=sr)
    if hasattr(model, "predict_proba"):
        classes = [str(c) for c in model.classes_]
        proba = model.predict_proba(X)
        for h, row in zip(hits, proba):
            allowed = ("hh_closed", "hh_open") if h.inst == "hihat" else ("crash", "ride")
            best = max((i for i, c in enumerate(classes) if c in allowed),
                       key=lambda i: float(row[i]))
            h.fine = classes[best]
    else:
        for h, lab in zip(hits, model.predict(X)):
            h.fine = str(lab)
    return len(hits)
