"""Crash followed by more "crashes" while it rings: is the later one a new stroke or the ring?

For a crash-family hit H with an earlier crash-family hit within 1 s, compare the >6 kHz level of the drum stem
just after H (120-250 ms) with just before it (80-20 ms before): a new cymbal stroke lifts the ring and it stays up;
a snare / kick on top of a ringing crash adds a burst that is gone after ~100 ms, so the level keeps decaying.
Also the plain attack (largest 10 ms rise) for comparison. Real = the reference has a crash / china / splash there.

    python experiments/review/ring_step.py
"""

import json
from pathlib import Path

import librosa
import numpy as np

from drumscribe.dev.analyze import load_reference
from drumscribe.parts.drums.events import Transcription
from drumscribe.parts.drums.samples import current_label
from drumscribe.core import song as core_song
from drumscribe.core import paths as lib_paths

SR, HOP = 22050, 110
CRASH_REF = {49, 57, 52, 55}
CRASHY = ("crash", "china", "splash")


def env(stem: Path) -> np.ndarray:
    y = librosa.load(stem, sr=SR, mono=True)[0]
    S = np.abs(librosa.stft(y, n_fft=1024, hop_length=HOP)) ** 2
    f = librosa.fft_frequencies(sr=SR, n_fft=1024)
    return 10 * np.log10(S[(f >= 6000) & (f < 16000)].sum(0) + 1e-10)


def measures(e: np.ndarray, t: float) -> tuple[float, float]:
    fps = SR / HOP
    lvl = lambda a, b: float(np.mean(10 ** (e[int((t + a) * fps) : int((t + b) * fps)] / 10)))
    step = 10 * np.log10(lvl(0.12, 0.25) / lvl(-0.08, -0.02))
    a, b = int((t - 0.025) * fps), int((t + 0.025) * fps) + 1
    attack = float(np.max(np.diff(e[max(0, a - 1):b])))
    return step, attack


def main() -> None:
    rows = []
    for s in json.loads(Path("benchmark/songs.json").read_text()):
        d = lib_paths.WORK / Path(s["audio"]).stem
        tr = Transcription.load(core_song.transcription_path(d))
        ref = load_reference(Path(s["reference"]), tr, s.get("mask"))
        rc = np.array(sorted(t for t, p in ref.notes if p in CRASH_REF))
        e = env(next(d.glob("drums*.wav")))
        crashes = sorted(h.time for h in tr.hits if current_label(h) in CRASHY and not ref.masked(h.time))
        for i, t in enumerate(crashes):
            prev = [p for p in crashes[:i] if 0.05 < t - p < 1.0]
            if not prev:
                continue
            real = len(rc) > 0 and float(np.min(np.abs(rc - t))) < 0.05
            rows.append((s["id"], *measures(e, t), real))
    st = np.array([r[1] for r in rows]); at = np.array([r[2] for r in rows]); y = np.array([r[3] for r in rows])
    auc = lambda x: float(np.mean(x[y][:, None] > x[~y][None, :]))
    print(f"crashes within 1 s after another crash: {len(rows)}, real {y.mean():.0%}")
    print(f"  ring step: real median {np.median(st[y]):.1f} dB, false {np.median(st[~y]):.1f} dB, AUC {auc(st):.2f}")
    print(f"  attack:    real median {np.median(at[y]):.1f} dB, false {np.median(at[~y]):.1f} dB, AUC {auc(at):.2f}")
    for thr in (-3, -1, 0, 1, 2):
        k = st < thr
        print(f"  flag step < {thr:+d} dB: {k.sum()} flagged, {(~y[k]).mean() if k.any() else 0:.0%} false; real ones flagged {np.sum(k & y)} of {y.sum()}")
    by = {}
    for r in rows:
        by.setdefault(r[0], []).append(r)
    for sid, rr in by.items():
        yy = np.array([r[3] for r in rr]); ss = np.array([r[1] for r in rr])
        k = ss < 0
        print(f"    {sid:15s} n={len(rr):3d} real {yy.mean():.0%} | step<0: {k.sum():3d} flagged, {(~yy[k]).mean() if k.any() else 0:.0%} false")


if __name__ == "__main__":
    main()
