"""Train the fine timbre classifier on the augmented one-shot library.

    python -m drumscribe.dev.timbre.train [--library data/library.npz] [--out data/timbre_clf.joblib]
"""

import argparse
from pathlib import Path

import joblib
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from ...parts.drums.timbre.features import augment, hit_features
from .library import FINE_TO_COARSE


def make_dataset(lib: Path, n_aug: int = 4, seed: int = 0):
    d = np.load(lib)
    clips, labels, sources = d["clips"].astype(np.float32), d["labels"], d["sources"]
    coarse = np.array([FINE_TO_COARSE[l] or "other" for l in labels])
    rng = np.random.default_rng(seed)
    X, y, g = [], [], []
    for i in range(len(clips)):
        for _ in range(n_aug):
            X.append(hit_features(augment(clips[i], clips, coarse, coarse[i], rng)))
            y.append(labels[i])
            g.append(sources[i])
    return np.stack(X), np.array(y), np.array(g)


def make_model():
    return make_pipeline(StandardScaler(), LogisticRegression(C=0.5, max_iter=3000, class_weight="balanced"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--library", type=Path, default=Path("data/library.npz"))
    ap.add_argument("--out", type=Path, default=Path("data/timbre_clf.joblib"))
    ap.add_argument("--n-aug", type=int, default=4)
    args = ap.parse_args()

    X, y, g = make_dataset(args.library, args.n_aug)
    print(f"{len(y)} training examples, {X.shape[1]} features")
    # quick held-out check: leave 4 acoustic kits + half the electronic packs out
    kits = sorted(set(g))
    held = set(kits[::5])
    te = np.array([s in held for s in g])
    m = make_model().fit(X[~te], y[~te])
    print(f"held-out sources ({len(held)}): accuracy {np.mean(m.predict(X[te]) == y[te]):.3f}")
    model = make_model().fit(X, y)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(model, args.out)
    print(f"-> {args.out}")


if __name__ == "__main__":
    main()
