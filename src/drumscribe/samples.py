"""Sound samples: the user labels a few hits in a song ("this one is an open hat"), and every hit of the
same instrument family is re-classified with a song-specific model.

Samples live in work/<song>/samples.json as [{"t": seconds, "label": "hh_open", "family": "metal"}, ...];
they are matched to the nearest detected hit at use time, so re-running detection keeps them valid.
The original transcription is never modified: `revise()` returns a revised copy.

Per family, a song-specific classifier decides between the labels the user has given samples for:
  - training data: the user's samples, plus every hit whose current label is one the user has NOT sampled,
    as an extra "other" class (so untouched labels keep their current value);
  - features: spectral hit features on the drum stem, standardised + PCA'd within the song, plus the
    current label as a one-hot prior.
(An earlier variant that trained on all current labels as weak labels let a bad prior drown the samples:
Star-mine stayed at 38% with 10 samples per class.)
"""

import json
from pathlib import Path

import librosa
import numpy as np
from sklearn.decomposition import PCA
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from .events import Hit, Transcription
from .timbre.features import SR, hit_features, snippet

# instrument families and their labels (first = default when nothing finer is known)
# Hats and cymbals are separate families (small per-family classifiers learn from few samples; one 8-way
# "metal" classifier did not), but a sample may move a hit between them.
VOCAB = {
    "kick": ["kick"],
    "snare": ["snare", "cross_stick"],
    "tom": ["tom_mid", "tom_high", "tom_low"],
    "hihat": ["hh_closed", "hh_open", "hh_pedal"],
    "cymbal": ["ride", "ride_bell", "crash", "china", "splash"],
}
MOVABLE = {"hihat": "cymbal", "cymbal": "hihat"}
COARSE_OF_LABEL = {"kick": "kick", "snare": "snare", "cross_stick": "snare", "tom_high": "tom", "tom_mid": "tom",
                   "tom_low": "tom", "hh_closed": "hihat", "hh_open": "hihat", "hh_pedal": "hihat", "ride": "cymbal",
                   "ride_bell": "cymbal", "crash": "cymbal", "china": "cymbal", "splash": "cymbal"}
DEFAULT_OF_COARSE = {"kick": "kick", "snare": "snare", "tom": "tom_mid", "hihat": "hh_closed", "cymbal": "crash"}
PRIOR_SCALE = 3.0  # weight of the current-label one-hot among the (standardised) features
OTHER = "__other__"
MATCH = 0.03


def family_of(h: Hit) -> str:
    """Family of the hit's current label."""
    return COARSE_OF_LABEL[current_label(h)]


def family_of_label(label: str) -> str:
    return COARSE_OF_LABEL[label]


def current_label(h: Hit) -> str:
    return h.fine if h.fine and h.fine in COARSE_OF_LABEL else DEFAULT_OF_COARSE[h.inst]


# ------------------------------------------------------------------ storage


def samples_path(song_dir: Path) -> Path:
    return song_dir / "samples.json"


def load_samples(song_dir: Path) -> list[dict]:
    p = samples_path(song_dir)
    return json.loads(p.read_text())["samples"] if p.exists() else []


def save_samples(song_dir: Path, samples: list[dict]) -> None:
    samples_path(song_dir).write_text(json.dumps({"samples": sorted(samples, key=lambda s: s["t"])}, ensure_ascii=False, indent=1))


def set_sample(song_dir: Path, tr: Transcription, t: float, label: str) -> list[dict]:
    """Label the hit nearest to t (replacing any sample already on it)."""
    if label not in COARSE_OF_LABEL:
        raise ValueError(f"unknown label {label}")
    i = nearest_hit(tr, t)
    if i is None:
        raise ValueError("no detected hit near this time")
    h = tr.hits[i]
    fam, new = family_of(h), family_of_label(label)
    if new != fam and MOVABLE.get(fam) != new:
        raise ValueError(f"{label} is not a {fam} sound")
    samples = [s for s in load_samples(song_dir) if not abs(s["t"] - h.time) < MATCH]
    samples.append({"t": round(h.time, 3), "label": label, "family": new})
    save_samples(song_dir, samples)
    return samples


def delete_sample(song_dir: Path, t: float, family: str | None = None) -> list[dict]:
    samples = [s for s in load_samples(song_dir) if not (abs(s["t"] - t) < MATCH and (family is None or s["family"] == family))]
    save_samples(song_dir, samples)
    return samples


def nearest_hit(tr: Transcription, t: float, family: str | None = None) -> int | None:
    best, bd = None, MATCH
    for i, h in enumerate(tr.hits):
        d = abs(h.time - t)
        if d <= bd and (family is None or family_of(h) == family):
            best, bd = i, d
    return best


# ------------------------------------------------------------------ features


def drum_stem(song_dir: Path) -> Path:
    for name in ("drums.BS-Roformer-SW.wav", "drums.wav"):
        if (song_dir / name).exists():
            return song_dir / name
    raise FileNotFoundError(f"no drum stem in {song_dir}")


def hit_feature_matrix(song_dir: Path, tr: Transcription) -> np.ndarray:
    """Spectral features of every hit (drum stem), cached against the hit times."""
    cache = song_dir / "samples_cache.npz"
    times = np.array([h.time for h in tr.hits])
    if cache.exists():
        z = np.load(cache)
        if len(z["times"]) == len(times) and np.allclose(z["times"], times):
            return z["F"]
    y, _ = librosa.load(drum_stem(song_dir), sr=SR, mono=True)
    F = np.stack([hit_features(snippet(y, t)) for t in times]) if len(times) else np.zeros((0, 1))
    np.savez_compressed(cache, times=times, F=F)
    return F


# ------------------------------------------------------------------ revision


def revise(song_dir: Path, tr: Transcription, samples: list[dict] | None = None, F: np.ndarray | None = None):
    """Revised copy of the transcription plus per-hit info [{label, conf, source}]."""
    samples = load_samples(song_dir) if samples is None else samples
    F = hit_feature_matrix(song_dir, tr) if F is None else F
    labels = [current_label(h) for h in tr.hits]
    info = [{"label": lab, "conf": None, "source": "base"} for lab in labels]

    # every sample sits on a hit; a sample can move its hit into another family
    sample_at = {}
    for smp in samples:
        i = nearest_hit(tr, smp["t"])
        if i is not None:
            sample_at[i] = smp["label"]
    fam_of = [family_of_label(sample_at[i]) if i in sample_at else family_of(h) for i, h in enumerate(tr.hits)]
    for i, lab in sample_at.items():
        info[i] = {"label": lab, "conf": 1.0, "source": "sample"}
    moved = _regroup_metal(tr, F, labels, sample_at, fam_of)
    for i, fam in moved.items():
        fam_of[i] = fam
        labels[i] = VOCAB[fam][0] if fam != family_of_label(labels[i]) else labels[i]

    for fam, vocab in VOCAB.items():
        idx = np.array([i for i in range(len(tr.hits)) if fam_of[i] == fam], int)
        sample_of = {i: sample_at[i] for i in idx if i in sample_at}
        if len(vocab) < 2 or len(idx) < 3 or not sample_of:
            continue
        X = StandardScaler().fit_transform(F[idx])
        X = PCA(n_components=min(20, len(idx) - 1), random_state=0).fit_transform(X)
        X = StandardScaler().fit_transform(X)
        prior = np.stack([[labels[i] == v for v in vocab] for i in idx]).astype(float) * PRIOR_SCALE
        # a hit moved here from another family has no prior inside this family
        X = np.hstack([X, prior])
        sampled = set(sample_of.values())
        train = [(j, sample_of[i]) for j, i in enumerate(idx) if i in sample_of]
        train += [(j, OTHER) for j, i in enumerate(idx) if i not in sample_of and labels[i] not in sampled]
        tj = np.array([j for j, _ in train])
        ty = np.array([lab for _, lab in train])
        if len(set(ty)) < 2:
            pred, conf = np.array([ty[0]] * len(idx)), np.ones(len(idx))
        else:
            clf = LogisticRegression(C=0.3, max_iter=3000, class_weight="balanced").fit(X[tj], ty)
            P = clf.predict_proba(X)
            pred, conf = clf.classes_[P.argmax(1)], P.max(1)
        for j, i in enumerate(idx):
            if i in sample_of:
                info[i] = {"label": sample_of[i], "conf": 1.0, "source": "sample"}
            elif pred[j] == OTHER:
                info[i] = {"label": labels[i], "conf": round(float(conf[j]), 3), "source": "base"}
            else:
                info[i] = {"label": str(pred[j]), "conf": round(float(conf[j]), 3),
                           "source": "model" if pred[j] != labels[i] else "base"}

    hits = [Hit(time=h.time, inst=COARSE_OF_LABEL[inf["label"]], velocity=h.velocity, confidence=h.confidence,
                fine=_fine(inf["label"])) for h, inf in zip(tr.hits, info)]
    revised = Transcription(tr.audio, hits, tr.beats, tr.downbeats)
    return revised, info


def _regroup_metal(tr: Transcription, F: np.ndarray, labels: list[str], sample_at: dict, fam_of: list[str]) -> dict:
    """Level 1 for hats/cymbals: re-decide hi-hat vs cymbal within the song when samples exist for both.
    Returns {hit index: new family} for hits that move."""
    idx = np.array([i for i in range(len(tr.hits)) if fam_of[i] in ("hihat", "cymbal")], int)
    smp = {i: family_of_label(sample_at[i]) for i in idx if i in sample_at}
    if len(idx) < 3 or len(set(smp.values())) < 2:
        return {}
    X = StandardScaler().fit_transform(F[idx])
    X = StandardScaler().fit_transform(PCA(n_components=min(20, len(idx) - 1), random_state=0).fit_transform(X))
    X = np.hstack([X, np.array([[fam_of[i] == "cymbal"] for i in idx], float) * PRIOR_SCALE])
    tj = np.array([j for j, i in enumerate(idx) if i in smp])
    clf = LogisticRegression(C=0.3, max_iter=3000, class_weight="balanced").fit(X[tj], [smp[idx[j]] for j in tj])
    pred = clf.predict(X)
    return {int(i): str(p) for i, p in zip(idx, pred) if i not in smp and p != fam_of[i]}


def _fine(label: str) -> str | None:
    """Notation key for a label (labels the notation does not distinguish yet fall back to a neighbour)."""
    return {"kick": None, "snare": None, "cross_stick": None, "hh_pedal": "hh_closed", "ride_bell": "ride",
            "china": "crash", "splash": "crash"}.get(label, label)
