"""Train and check the cymbal model of the fine labelling step (parts/drums/timbre/fine.py) on the dev data set
(benchmark/songs.json: each song's hand-made reference score).

    python -m drumscribe.dev.fine_train train   # -> data/cymbal_clf.joblib
    python -m drumscribe.dev.fine_train loso    # leave-one-song-out evaluation of the whole labeller
"""

import argparse
import collections
import json
from pathlib import Path

import joblib
import numpy as np

from ..core.paths import WORK
from ..parts.drums.events import Transcription
from ..parts.drums.substems import load_substems, split_drums
from ..parts.drums.timbre.fine import GM_CYMBAL, GM_TOM, MODEL_PATH, SR, cymbal_features, label_hits, make_cymbal_model
from .analyze import load_reference, unmasked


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
    return X[y != None], y[y != None].astype(str), ref, rt  # noqa: E711 (element-wise, numpy)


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
