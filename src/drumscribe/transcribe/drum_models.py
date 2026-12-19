"""Multi-label onset model bundle for drum transcription.

A detected onset can carry several kit pieces at once (kick + hi-hat + crash, snare +
cross-stick bleed, ...).  The bundle holds one binary audio classifier per fine drum class,
trained on isolated audio features (see drum_features.py), plus per-class decision
thresholds.  The same recording/feature contract is used by the offline training script and
the runtime pipeline.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..core.paths import DATA
from ..parts.drums.events import FINE

MODEL_PATH = DATA / "drum_onset_model.joblib"

# Output classes, ordered so kick/snare/cymbals/hi-hats/toms are easy to group in reports.
ONSET_CLASSES = (
    "kick", "snare", "snare_ghost", "cross_stick",
    "hh_closed", "hh_open", "hh_pedal",
    "ride", "crash",
    "tom_high", "tom_mid", "tom_low",
)
HH_CLASSES = ("hh_closed", "hh_open", "hh_pedal")
HAND_CLASSES = {
    "snare", "snare_ghost", "cross_stick", "hh_closed", "hh_open",
    "ride", "crash", "tom_high", "tom_mid", "tom_low",
}
COARSE_OF = {
    "kick": "kick", "snare": "snare", "snare_ghost": "snare", "cross_stick": "snare",
    "hh_closed": "hihat", "hh_open": "hihat", "hh_pedal": "hihat",
    "ride": "cymbal", "crash": "cymbal",
    "tom_high": "tom", "tom_mid": "tom", "tom_low": "tom",
}
HAND_LIMIT = 2


def constrain_active(probs: dict[str, float], thresholds: dict[str, float]) -> list[str]:
    """Return the playable active class set for one onset from class probabilities.

    Rules match drum-kit playability: only one hi-hat state per slot, a normal snare
    suppresses a co-predicted ghost note, and at most two hand strikes (foot hi-hat and
    kick are feet).  Highest-probability candidates win.
    """
    active = [c for c in ONSET_CLASSES if float(probs.get(c, 0.0)) >= float(thresholds.get(c, 0.5))]
    if not active:
        return []
    # one hi-hat state
    hh = [c for c in active if c in HH_CLASSES]
    if len(hh) > 1:
        keep = max(hh, key=lambda c: float(probs.get(c, 0.0)))
        active = [c for c in active if c not in HH_CLASSES or c == keep]
    # normal snare vs ghost note at the same onset
    if "snare" in active and "snare_ghost" in active:
        active.remove("snare_ghost")
    # at most two hands
    hands = [c for c in active if c in HAND_CLASSES]
    if len(hands) > HAND_LIMIT:
        keep = set(sorted(hands, key=lambda c: float(probs.get(c, 0.0)), reverse=True)[:HAND_LIMIT])
        active = [c for c in active if c not in HAND_CLASSES or c in keep]
    return [c for c in ONSET_CLASSES if c in active]


@dataclass
class DrumOnsetModel:
    classes: tuple[str, ...]
    models: list
    thresholds: dict[str, float]
    feature_names: tuple[str, ...] | None = None
    metadata: dict | None = None
    # optional per-class feature column subsets (kick/snare trained without any feature whose
    # name contains kick/snare, so a misrouted or missing DrumSep substem cannot hide hits;
    # indices refer to feature_names)
    feature_masks: dict[str, tuple[int, ...]] | None = None

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        X = np.asarray(X, dtype=np.float64)
        P = np.zeros((len(X), len(self.classes)), dtype=np.float64)
        masks = getattr(self, "feature_masks", None) or {}
        for j, m in enumerate(self.models):
            if m is not None:
                Xj = X[:, masks[self.classes[j]]] if self.classes[j] in masks else X
                P[:, j] = m.predict_proba(Xj)[:, 1]
        return P

    def probs_dict(self, row: np.ndarray) -> dict[str, float]:
        return {c: float(row[j]) for j, c in enumerate(self.classes)}

    def predict_active(self, X: np.ndarray) -> list[list[tuple[str, float]]]:
        P = self.predict_proba(X)
        out: list[list[tuple[str, float]]] = []
        for row in P:
            d = {c: float(row[j]) for j, c in enumerate(self.classes)}
            labs = constrain_active(d, self.thresholds)
            out.append([(c, d[c]) for c in labs])
        return out

    def save(self, path: Path = MODEL_PATH) -> Path:
        import joblib

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump(self, path)
        return path

    @classmethod
    def load(cls, path: Path = MODEL_PATH) -> "DrumOnsetModel | None":
        p = Path(path)
        if not p.is_file():
            return None
        try:
            import joblib

            obj = joblib.load(p)
            if isinstance(obj, cls):
                return obj
            if isinstance(obj, dict) and "models" in obj and "classes" in obj:
                fm = obj.get("feature_masks")
                if fm:
                    fm = {str(k): tuple(int(i) for i in v) for k, v in fm.items()}
                return cls(classes=tuple(obj["classes"]), models=list(obj["models"]),
                           thresholds={str(k): float(v) for k, v in (obj.get("thresholds") or {}).items()},
                           feature_names=tuple(obj["feature_names"]) if obj.get("feature_names") else None,
                           metadata=obj.get("metadata"), feature_masks=fm)
        except Exception:
            return None
        return None


def fine_key_for_class(c: str) -> str | None:
    """Notation key to store in Hit.fine: None when the class is already a coarse name."""
    return None if c in ("kick", "snare") else c


def coarse_for_class(c: str) -> str:
    return FINE.get(c, c)
