"""Song-specific re-classification from a few labelled hits ("sound samples").

The user labels a few hits in a song ("this one is an open hat"); every hit of the same instrument family
is then re-classified with a model trained on that song only. The edit log (revision.py) decides which
hits are taught; this module only does the classification.

Per family, a classifier decides between the labels the user has taught:
  - training data: the taught hits, plus every hit whose current label is one the user has NOT taught,
    as an extra "other" class (so untouched labels keep their current value);
  - features: spectral hit features on the drum stem, standardised + PCA'd within the song, plus the
    current label as a one-hot prior.
(An earlier variant that trained on all current labels as weak labels let a bad prior drown the samples:
Star-mine stayed at 38% with 10 samples per class.)
Hats and cymbals are separate families (small classifiers learn from few samples; one 8-way "metal"
classifier did not), but a taught label may move a hit between them, and with taught examples of both a
first-level hat-vs-cymbal model re-groups the rest.
"""

from pathlib import Path

import librosa
import numpy as np
from sklearn.decomposition import PCA
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from .events import Hit, Transcription
from .timbre.features import SR, hit_features, snippet

# instrument families and their labels (first = default when nothing finer is known)
VOCAB = {
    "kick": ["kick"],
    "snare": ["snare", "cross_stick", "snare_ghost"],
    "tom": ["tom_mid", "tom_high", "tom_low"],
    "hihat": ["hh_closed", "hh_open", "hh_pedal"],
    "cymbal": ["ride", "ride_bell", "crash", "china", "splash", "crash2"],  # crash2 last: number keys stay put
}
MOVABLE = {"hihat": "cymbal", "cymbal": "hihat"}
COARSE_OF_LABEL = {lab: fam for fam, labs in VOCAB.items() for lab in labs}
DEFAULT_OF_COARSE = {"kick": "kick", "snare": "snare", "tom": "tom_mid", "hihat": "hh_closed", "cymbal": "crash"}
PRIOR_SCALE = 3.0  # weight of the current-label one-hot among the (standardised) features
# a label becomes a class of its own only with this many samples; until then its hits stay as they are ("other").
# One sample of a label made the model re-decide every hit of the family between two classes, one of them known
# from a single example (GO MY WAY!!: one rejected suggestion turned 14 suggestions into 205).
MIN_SAMPLES = 3
OTHER = "__other__"
MATCH = 0.03


def current_label(h: Hit) -> str:
    return h.fine if h.fine and h.fine in COARSE_OF_LABEL else DEFAULT_OF_COARSE[h.inst]


def family_of(h: Hit) -> str:
    """Family of the hit's current label."""
    return COARSE_OF_LABEL[current_label(h)]


def family_of_label(label: str) -> str:
    return COARSE_OF_LABEL[label]


# ------------------------------------------------------------------ features


def drum_stem(song_dir: Path) -> Path:
    """The drum stem of the song's current stems (core/song.py)."""
    from ...core.song import drum_stem

    return drum_stem(song_dir)


def _stem_id(song_dir: Path) -> str:
    """The cached features' source. Caches written before this was recorded have none and are taken as they are
    (they were all computed from the default stems)."""
    from ...core.song import stem_id

    try:
        return stem_id(drum_stem(song_dir))
    except FileNotFoundError:
        return ""


def features_at(song_dir: Path, times: list[float] | np.ndarray) -> np.ndarray:
    """Spectral hit features (drum stem) at the given onset times; cached per time, extended on demand."""
    times = np.asarray(times, float)
    cache = song_dir / "samples_cache.npz"
    have_t, have_F = np.zeros(0), None
    stem = _stem_id(song_dir)
    if cache.exists():
        z = np.load(cache)
        if "stem" not in z or str(z["stem"]) == stem:  # computed from another stem (re-separated): start over
            have_t, have_F = z["times"], z["F"]
    key = np.round(times, 3)
    known = {t: i for i, t in enumerate(np.round(have_t, 3))}
    missing = sorted({t for t in key if t not in known})
    if missing:
        y, _ = librosa.load(drum_stem(song_dir), sr=SR, mono=True)
        new_F = np.stack([hit_features(snippet(y, t)) for t in missing])
        have_t = np.concatenate([have_t, missing])
        have_F = new_F if have_F is None else np.vstack([have_F, new_F])
        np.savez_compressed(cache, times=have_t, F=have_F, stem=stem)
        known = {t: i for i, t in enumerate(np.round(have_t, 3))}
    if not len(key):
        return np.zeros((0, have_F.shape[1] if have_F is not None else 1))
    return have_F[[known[t] for t in key]]


LEVEL_WINDOW = 0.04  # s after the onset
LEVEL_FAMILIES = {"snare"}  # ghost notes differ from normal strokes in loudness, which hit_features leaves out
LEVEL_SCALE = 2.0  # weight of the (standardised) level among the standardised features


def levels_at(song_dir: Path, times: list[float] | np.ndarray) -> np.ndarray:
    """Peak short-time level (dB) of the drum stem in the first LEVEL_WINDOW after each onset; cached per time."""
    times = np.asarray(times, float)
    cache = song_dir / "levels_cache.npz"
    have_t, have_v = np.zeros(0), np.zeros(0)
    stem = _stem_id(song_dir)
    if cache.exists():
        z = np.load(cache)
        if "stem" not in z or str(z["stem"]) == stem:
            have_t, have_v = z["times"], z["levels"]
    key = np.round(times, 3)
    known = {t: i for i, t in enumerate(np.round(have_t, 3))}
    missing = sorted({t for t in key if t not in known})
    if missing:
        y, _ = librosa.load(drum_stem(song_dir), sr=SR, mono=True)
        hop = int(0.005 * SR)
        new = []
        for t in missing:
            seg = y[max(0, int(t * SR)) : int((t + LEVEL_WINDOW) * SR)]
            n = len(seg) // hop
            frames = seg[: n * hop].reshape(n, hop) if n else seg[None, :]
            new.append(10 * np.log10(np.max(np.mean(frames ** 2, axis=1)) + 1e-10) if len(seg) else -100.0)
        have_t = np.concatenate([have_t, missing])
        have_v = np.concatenate([have_v, new])
        np.savez_compressed(cache, times=have_t, levels=have_v, stem=stem)
        known = {t: i for i, t in enumerate(np.round(have_t, 3))}
    return np.array([have_v[known[t]] for t in key])


def hit_feature_matrix(song_dir: Path, tr: Transcription) -> np.ndarray:
    return features_at(song_dir, [h.time for h in tr.hits])


# ------------------------------------------------------------------ classification


def classify(labels: list[str], F: np.ndarray, taught: dict[int, str], locked: set[int] = frozenset(),
             prior: list[str] | None = None, levels: np.ndarray | None = None) -> list[dict]:
    """Per-hit {label, conf, source} after song-specific re-classification.

    labels: current label of every hit; taught: {hit index: label} the model learns from;
    locked: hits whose label must not change (taught hits are always locked);
    prior: the label each hit had before the user corrected it (default: labels), used as the "current judgement"
    feature. It must not be the taught label itself: then that feature alone separates the samples perfectly, the
    model learns "keep every label as it is" and no other hit ever changes (GO MY WAY!!, 2026-10-19: 18 samples,
    0 changes).
    levels: per-hit loudness (levels_at); added as a feature for LEVEL_FAMILIES (snare vs ghost note).
    source: "taught" (a teaching label), "model" (changed by the song model), "base" (unchanged).
    """
    labels = list(labels)
    prior = list(prior) if prior is not None else labels
    locked = set(locked) | set(taught)
    info = [{"label": lab, "conf": None, "source": "base"} for lab in labels]
    for i, lab in taught.items():
        info[i] = {"label": lab, "conf": 1.0, "source": "taught"}
    if not taught:
        return info

    fam_of = [family_of_label(taught.get(i, lab)) for i, lab in enumerate(labels)]
    fam_prior = [family_of_label(p) for p in prior]
    for i, fam in _regroup_metal(F, fam_of, taught, locked, fam_prior).items():
        fam_of[i] = fam
        labels[i] = VOCAB[fam][0]
        info[i] = {"label": labels[i], "conf": None, "source": "model"}

    for fam, vocab in VOCAB.items():
        idx = np.array([i for i in range(len(labels)) if fam_of[i] == fam], int)
        taught_here = {i: taught[i] for i in idx if i in taught}
        if len(vocab) < 2 or len(idx) < 3 or not taught_here:
            continue
        X = StandardScaler().fit_transform(F[idx])
        X = PCA(n_components=min(20, len(idx) - 1), random_state=0).fit_transform(X)
        X = StandardScaler().fit_transform(X)
        X = np.hstack([X, np.stack([[prior[i] == v for v in vocab] for i in idx]).astype(float) * PRIOR_SCALE])
        if levels is not None and fam in LEVEL_FAMILIES:
            lv = levels[idx]
            X = np.hstack([X, ((lv - lv.mean()) / (lv.std() + 1e-9) * LEVEL_SCALE)[:, None]])
        counts = {lab: list(taught_here.values()).count(lab) for lab in set(taught_here.values())}
        sampled = {lab for lab, c in counts.items() if c >= MIN_SAMPLES}
        if not sampled:
            continue
        train = [(j, taught_here[i]) for j, i in enumerate(idx) if i in taught_here and taught_here[i] in sampled]
        train += [(j, OTHER) for j, i in enumerate(idx)
                  if labels[i] not in sampled and (i not in taught_here or taught_here[i] not in sampled)]
        tj = np.array([j for j, _ in train])
        ty = np.array([lab for _, lab in train])
        if len(set(ty)) < 2:
            pred, conf = np.array([ty[0]] * len(idx)), np.ones(len(idx))
        else:
            clf = LogisticRegression(C=0.3, max_iter=3000, class_weight="balanced").fit(X[tj], ty)
            P = clf.predict_proba(X)
            pred, conf = clf.classes_[P.argmax(1)], P.max(1)
        for j, i in enumerate(idx):
            if i in locked:
                continue
            if pred[j] == OTHER or pred[j] == labels[i]:
                info[i] = {"label": labels[i], "conf": round(float(conf[j]), 3), "source": info[i]["source"]}
            else:
                info[i] = {"label": str(pred[j]), "conf": round(float(conf[j]), 3), "source": "model"}
    return info


def _regroup_metal(F: np.ndarray, fam_of: list[str], taught: dict[int, str], locked: set[int],
                   fam_prior: list[str] | None = None) -> dict:
    """Level 1 for hats/cymbals: re-decide hi-hat vs cymbal within the song when both are taught.
    Returns {hit index: new family} for unlocked hits that move."""
    idx = np.array([i for i in range(len(fam_of)) if fam_of[i] in ("hihat", "cymbal")], int)
    smp = {i: family_of_label(taught[i]) for i in idx if i in taught}
    if len(idx) < 3 or len(set(smp.values())) < 2:
        return {}
    X = StandardScaler().fit_transform(F[idx])
    X = StandardScaler().fit_transform(PCA(n_components=min(20, len(idx) - 1), random_state=0).fit_transform(X))
    fam_prior = fam_prior or fam_of
    X = np.hstack([X, np.array([[fam_prior[i] == "cymbal"] for i in idx], float) * PRIOR_SCALE])
    tj = np.array([j for j, i in enumerate(idx) if i in smp])
    clf = LogisticRegression(C=0.3, max_iter=3000, class_weight="balanced").fit(X[tj], [smp[idx[j]] for j in tj])
    pred = clf.predict(X)
    return {int(i): str(p) for i, p in zip(idx, pred) if i not in locked and p != fam_of[i]}


def nearest_hit(tr: Transcription, t: float, family: str | None = None) -> int | None:
    best, bd = None, MATCH
    for i, h in enumerate(tr.hits):
        d = abs(h.time - t)
        if d <= bd and (family is None or family_of(h) == family):
            best, bd = i, d
    return best


def revise(song_dir: Path, tr: Transcription, samples: list[dict], F: np.ndarray | None = None):
    """Experiment helper: re-classify `tr` from [{t, label}] samples. Returns (revised copy, info)."""
    F = hit_feature_matrix(song_dir, tr) if F is None else F
    taught = {}
    for s in samples:
        i = nearest_hit(tr, s["t"])
        if i is not None:
            taught[i] = s["label"]
    info = classify([current_label(h) for h in tr.hits], F, taught)
    hits = [Hit(time=h.time, inst=COARSE_OF_LABEL[inf["label"]], velocity=h.velocity, confidence=h.confidence,
                fine=inf["label"]) for h, inf in zip(tr.hits, info)]
    return Transcription(tr.audio, hits, tr.beats, tr.downbeats), info
