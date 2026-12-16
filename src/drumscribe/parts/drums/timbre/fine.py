"""Fine labels for detected hits, using the drumsep sub-stems.

- hihat / cymbal hits -> hh_closed / hh_open / ride / crash: a small classifier on sub-stem
  energies (relative to this song's own level) and decays, trained on the user's transcriptions.
- tom hits -> tom_high / tom_mid / tom_low: pitch on the toms sub-stem, ranked within the song
  (kits are tuned differently, so absolute pitch is meaningless).
- snare stays plain snare; kick stays kick.

The cymbal model is trained on the dev data set: dev/fine_train.py (train / leave-one-song-out evaluation).
"""

import collections
from pathlib import Path

import joblib
import librosa
import numpy as np
from sklearn.cluster import KMeans
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from ..events import Hit, Transcription
from ....core.paths import DATA
from ..substems import load_substems

SR = 22050
MODEL_PATH = DATA / "cymbal_clf.joblib"
CRASH_RIDE_MODEL_PATH = DATA / "cymbal_crash_ride_clf.joblib"
CRASH_RIDE_THRESHOLD = 0.45
CYMBAL_STEMS = ("hh", "ride", "crash")

# reference GM pitch -> label the cymbal model is trained on
GM_CYMBAL = {42: "hh_closed", 44: "hh_closed", 46: "hh_open", 49: "crash", 57: "crash", 52: "crash", 55: "crash",
             51: "ride", 59: "ride", 53: "ride"}
GM_TOM = {48: "tom_high", 50: "tom_high", 45: "tom_mid", 47: "tom_mid", 41: "tom_low", 43: "tom_low"}


def _level(y: np.ndarray, t: float, a: float, b: float) -> float:
    seg = y[max(0, int((t + a) * SR)) : max(0, int((t + b) * SR))]
    return 10 * np.log10(np.mean(seg**2) + 1e-12) if len(seg) else -120.0


def cymbal_features(hits: list[Hit], stems: dict[str, np.ndarray]) -> np.ndarray:
    """Per hit: onset level in hh/ride/crash sub-stems (relative to this song's loud hits),
    their decay (60-150 ms vs onset), and ADTOF's own coarse call and confidence."""
    E = np.array([[_level(stems[s], h.time, -0.005, 0.06) for s in CYMBAL_STEMS] for h in hits])
    D = np.array([[_level(stems[s], h.time, 0.06, 0.15) - _level(stems[s], h.time, -0.005, 0.03) for s in CYMBAL_STEMS] for h in hits])
    adt = np.array([[h.inst == "cymbal", h.confidence] for h in hits], dtype=float)
    return np.hstack([E - np.percentile(E, 90, axis=0), D, adt])


def make_cymbal_model():
    return make_pipeline(StandardScaler(), LogisticRegression(max_iter=3000, class_weight="balanced"))


def make_crash_ride_model():
    return make_pipeline(StandardScaler(), LogisticRegression(max_iter=3000, class_weight="balanced"))


def _stem_gain(full: np.ndarray, sub: np.ndarray) -> float:
    """Least-squares scale that maps a substem to its contribution to the full drum stem."""
    n = min(len(full), len(sub))
    if n <= 0:
        return 1.0
    a = np.asarray(full[:n], dtype=np.float64)
    b = np.asarray(sub[:n], dtype=np.float64)
    den = float(np.dot(b, b))
    if den <= 1e-12:
        return 1.0
    beta = float(np.dot(a, b) / den)
    return float(np.clip(beta, 0.25, 20.0)) if np.isfinite(beta) and beta > 0 else 1.0


def crash_ride_features(hits: list[Hit], stems: dict[str, np.ndarray], full: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Onset-aware features for the binary crash/ride model.

    `full` is the mono full drum stem at SR. Substems are first calibrated to the full stem's scale
    (DrumSep outputs have arbitrary per-stem scale), then their onset level is measured relative to
    one common song reference instead of each stem's own 90th percentile (a nearly silent stem's
    own p90 is just bleed, which made crash bleed look like a ride hit). Finally the part of the
    post-onset level that was already present before the hit is subtracted, so a hit during a
    previous crash's 2-3 s decay is not treated as a new crash. Returns (features, force_crash),
    where `force_crash` marks strong new crash-stem attacks that override the classifier threshold.
    """
    gains = {s: _stem_gain(full, stems[s]) for s in CYMBAL_STEMS}
    cal = {s: stems[s] * gains[s] for s in CYMBAL_STEMS}
    E = np.array([[_level(cal[s], h.time, -0.005, 0.06) for s in CYMBAL_STEMS] for h in hits])
    R = np.array([[_level(stems[s], h.time, 0.0, 0.05) - _level(stems[s], h.time, -0.06, -0.015)
                   for s in CYMBAL_STEMS] for h in hits])
    EB = E - float(np.percentile(E, 90))
    pre = EB - R
    E_eff = EB - np.maximum(0.0, pre + 16.0)
    D = np.array([[_level(stems[s], h.time, 0.06, 0.15) - _level(stems[s], h.time, -0.005, 0.03)
                   for s in CYMBAL_STEMS] for h in hits])
    adt = np.array([[h.inst == "cymbal", h.confidence] for h in hits], dtype=float)
    force_crash = (R[:, 2] >= 3.0) & (EB[:, 2] >= -10.0)
    return np.hstack([E_eff, D, adt]), force_crash


def tom_labels(hits: list[Hit], toms: np.ndarray) -> list[str]:
    """Rank toms by pitch within the song: up to 3 groups, merged when closer than ~10% in pitch."""
    f0 = []
    for h in hits:
        seg = toms[int(h.time * SR) : int((h.time + 0.15) * SR)]
        f0.append(np.median(librosa.yin(seg, fmin=50, fmax=400, sr=SR, frame_length=2048)) if len(seg) >= 2048 else np.nan)
    f0 = np.array(f0)
    ok = ~np.isnan(f0)
    if ok.sum() < 3:
        return ["tom_mid"] * len(hits)
    lp = np.log(f0[ok])[:, None]
    k = min(3, ok.sum())
    km = KMeans(k, n_init=10, random_state=0).fit(lp)
    centers = np.sort(km.cluster_centers_[:, 0])
    # merge centres closer than 10% in frequency
    groups = [[centers[0]]]
    for c in centers[1:]:
        (groups[-1].append(c) if c - groups[-1][-1] < np.log(1.1) else groups.append([c]))
    names = {1: ["tom_mid"], 2: ["tom_low", "tom_high"], 3: ["tom_low", "tom_mid", "tom_high"]}[len(groups)]
    bounds = [(g[0] + h[-1]) / 2 for g, h in zip(groups[1:], groups[:-1])]
    out = np.array(["tom_mid"] * len(hits), dtype=object)
    out[ok] = [names[int(np.searchsorted(bounds, x))] for x in lp[:, 0]]
    if (~ok).any():  # pitch unknown: assign the most common tom
        out[~ok] = collections.Counter(out[ok]).most_common(1)[0][0]
    return list(out)


def label_hits(tr: Transcription, substem_paths: dict[str, Path], model=None) -> None:
    """Set `fine` on hits in place."""
    model = model if model is not None else joblib.load(MODEL_PATH)
    stems = load_substems(substem_paths, SR)
    cym = [h for h in tr.hits if h.inst in ("hihat", "cymbal")]
    if cym:
        for h, lab in zip(cym, model.predict(cymbal_features(cym, stems))):
            h.fine = str(lab)
    toms = [h for h in tr.hits if h.inst == "tom"]
    if toms:
        for h, lab in zip(toms, tom_labels(toms, stems["toms"])):
            h.fine = lab
