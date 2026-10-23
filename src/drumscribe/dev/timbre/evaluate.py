"""Evaluate fine timbre labels on the benchmark songs.

    python -m drumscribe.dev.timbre.evaluate [--model data/timbre_clf.joblib]

For every detected hit matched (±50 ms) to a reference note, compare the fine label we
predict with the reference's GM pitch, both within the hit's coarse class and globally.
"""

import argparse
import collections
import json
from pathlib import Path

import joblib
import librosa
import numpy as np

from ..analyze import load_reference
from ...parts.drums.events import Transcription
from ...parts.drums.timbre.features import SR, hit_features, snippet
from .library import FINE_TO_COARSE

# reference GM pitch -> fine label (None: not evaluated)
GM_FINE = {
    35: "kick", 36: "kick", 38: "snare", 40: "snare", 37: "sidestick", 39: "clap",
    42: "hh_closed", 44: "hh_pedal", 46: "hh_open",
    49: "crash", 57: "crash", 51: "ride", 59: "ride", 53: "ride_bell", 52: "china", 55: "splash",
    48: "tom_high", 50: "tom_high", 45: "tom_mid", 47: "tom_mid", 41: "tom_low", 43: "tom_low",
}
# the reference never notates half-open hats; count them as open
MERGE = {"hh_half": "hh_open", "hh_splash": "hh_open", "ride_edge": "crash"}


def predict(model, audio: np.ndarray, times: list[float], coarse: list[str]) -> tuple[list[str], list[str], np.ndarray]:
    X = np.stack([hit_features(snippet(audio, t)) for t in times])
    P = model.predict_proba(X)
    classes = model.classes_
    glob = [classes[i] for i in P.argmax(1)]
    within = []
    for p, c in zip(P, coarse):
        mask = np.array([FINE_TO_COARSE.get(k) == c for k in classes])
        within.append(classes[np.argmax(np.where(mask, p, -1))])
    return within, glob, P


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", type=Path, default=Path("data/timbre_clf.joblib"))
    ap.add_argument("--songs", type=Path, default=Path("benchmark/songs.json"))
    ap.add_argument("--tag", default="BS-Roformer-SW")
    args = ap.parse_args()
    model = joblib.load(args.model)

    total: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for song in json.loads(args.songs.read_text()):
        work = Path("work") / Path(song["audio"]).stem
        tr = Transcription.load(work / f"transcription.{args.tag}.json")
        ref = load_reference(Path(song["reference"]), tr)
        audio, _ = librosa.load(work / f"drums.{args.tag}.wav", sr=SR, mono=True)
        rt = np.array([t for t, _ in ref.notes])
        hits = [h for h in tr.hits if h.inst in ("hihat", "cymbal", "snare", "tom")]
        within, glob, _ = predict(model, audio, [h.time for h in hits], [h.inst for h in hits])
        conf: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
        for h, w, gl in zip(hits, within, glob):
            idx = np.where(np.abs(rt - h.time) < 0.05)[0]
            refs = {GM_FINE.get(ref.notes[k][1]) for k in idx} - {None}
            refs = {r for r in refs if FINE_TO_COARSE.get(r, r) in ("hihat", "cymbal") or r in ("china", "splash")} if h.inst in ("hihat", "cymbal") else \
                   {r for r in refs if FINE_TO_COARSE.get(r) == h.inst}
            if len(refs) != 1:
                continue
            (r,) = refs
            conf[r][MERGE.get(w, w)] += 1
        print(f"\n== {song['title']}  (rows: reference, cols: prediction within the detected coarse class)")
        for r, c in sorted(conf.items()):
            n = sum(c.values())
            total[r].update(c)
            print(f"  {r:10} n={n:4}  acc {c[r] / n:5.0%}   " + ", ".join(f"{k} {v / n:.0%}" for k, v in c.most_common(4)))
    print("\n== all songs")
    for r, c in sorted(total.items()):
        n = sum(c.values())
        print(f"  {r:10} n={n:4}  acc {c[r] / n:5.0%}   " + ", ".join(f"{k} {v / n:.0%}" for k, v in c.most_common(4)))


if __name__ == "__main__":
    main()
