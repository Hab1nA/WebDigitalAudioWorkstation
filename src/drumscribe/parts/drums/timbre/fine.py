"""Fine labels for detected hits, using the drumsep sub-stems.

- hihat / cymbal hits -> hh_closed / hh_open / ride / crash: a small classifier on sub-stem
  energies (relative to this song's own level) and decays, trained on the user's transcriptions.
- tom hits -> tom_high / tom_mid / tom_low: pitch on the toms sub-stem, ranked within the song
  (kits are tuned differently, so absolute pitch is meaningless).
- snare stays plain snare; kick stays kick.

    python -m drumscribe.parts.drums.timbre.fine train   # train on benchmark/songs.json -> data/cymbal_clf.joblib
    python -m drumscribe.parts.drums.timbre.fine loso    # leave-one-song-out evaluation of the whole labeller
"""

import argparse
import collections
import json
from pathlib import Path

import joblib
import librosa
import numpy as np
from sklearn.cluster import KMeans
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from ....dev.analyze import load_reference, unmasked
from ..events import Hit, Transcription
from ....core.paths import DATA, WORK
from ..substems import load_substems, split_drums

SR = 22050
MODEL_PATH = DATA / "cymbal_clf.joblib"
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


# ---------------------------------------------------------------- training / evaluation on the benchmark


def _songs(path: Path = Path("benchmark/songs.json"), tag: str = "BS-Roformer-SW"):
    for song in json.loads(path.read_text()):
        work = WORK / Path(song["audio"]).stem
        tr = Transcription.load(work / f"transcription.{tag}.json")
        paths = split_drums(work / f"drums.{tag}.wav", work / "drumsep")
        yield song, tr, paths


def _ref_label(ref, rt, t, table) -> str | None:
    idx = np.where(np.abs(rt - t) < 0.05)[0]
    labs = {table[ref.notes[k][1]] for k in idx if ref.notes[k][1] in table}
    return labs.pop() if len(labs) == 1 else None


def _training_rows(song, tr, paths):
    ref = load_reference(Path(song["reference"]), tr, song.get("mask"))
    tr = unmasked(tr, ref)
    rt = np.array([t for t, _ in ref.notes])
    cym = [h for h in tr.hits if h.inst in ("hihat", "cymbal")]
    X = cymbal_features(cym, load_substems(paths, SR))
    y = np.array([_ref_label(ref, rt, h.time, GM_CYMBAL) for h in cym], dtype=object)
    return X[y != None], y[y != None].astype(str), ref, rt


def train() -> None:
    rows = [_training_rows(*s)[:2] for s in _songs()]
    model = make_cymbal_model().fit(np.vstack([r[0] for r in rows]), np.concatenate([r[1] for r in rows]))
    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(model, MODEL_PATH)
    print(f"trained on {sum(len(r[1]) for r in rows)} hits -> {MODEL_PATH}")


def loso() -> None:
    """Train on all songs but one, label the held-out song end to end, compare with its reference."""
    songs = list(_songs())
    rows = [_training_rows(*s) for s in songs]
    total = collections.defaultdict(collections.Counter)
    for i, (song, tr, paths) in enumerate(songs):
        model = make_cymbal_model().fit(np.vstack([r[0] for j, r in enumerate(rows) if j != i]),
                                        np.concatenate([r[1] for j, r in enumerate(rows) if j != i]))
        label_hits(tr, paths, model)
        ref, rt = rows[i][2], rows[i][3]
        conf = collections.defaultdict(collections.Counter)
        for h in tr.hits:
            table = GM_CYMBAL if h.inst in ("hihat", "cymbal") else GM_TOM if h.inst == "tom" else None
            r = _ref_label(ref, rt, h.time, table) if table else None
            if r:
                conf[r][h.fine] += 1
                total[r][h.fine] += 1
        print(f"{song['title']:12} " + "  ".join(f"{r} {c[r] / sum(c.values()):.0%} (n={sum(c.values())})" for r, c in sorted(conf.items())))
    print("all          " + "  ".join(f"{r} {c[r] / sum(c.values()):.0%}" for r, c in sorted(total.items())))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["train", "loso"])
    {"train": train, "loso": loso}[ap.parse_args().cmd]()


if __name__ == "__main__":
    main()
