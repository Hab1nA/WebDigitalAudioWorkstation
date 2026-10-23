"""Tom pitch within a song from three sources, against the reference tom labels.

    substem  yin median on the drumsep toms sub-stem, 0-150 ms (what the pipeline uses now)
    stem     strongest ADDED peak 60-400 Hz in the drum stem (after minus before the onset), 20-150 ms,
             parabolic interpolation on 10.8 Hz bins
    mix      the same on the original mix
For every pair of tom kinds in a song: AUC that the higher drum measures higher (1 = always, 0.5 = random).

    python experiments/stage6/tom_pitch.py
"""

import json
import sys
from itertools import combinations
from pathlib import Path

import librosa
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from insong_fingerprints import TOM_ORDER, load  # noqa: E402
from wash import auc  # noqa: E402

SR, NFFT, HOP = 22050, 4096, 220


def added_peak(path: Path, times: np.ndarray, onsets: np.ndarray) -> np.ndarray:
    y = librosa.load(path, sr=SR, mono=True)[0]
    S = np.abs(librosa.stft(y, n_fft=NFFT, hop_length=HOP)) ** 2
    f = librosa.fft_frequencies(sr=SR, n_fft=NFFT)
    sel = np.where((f >= 60) & (f <= 400))[0]
    fps = SR / HOP
    out = []
    for t in times:
        later = onsets[onsets > t + 0.025]
        end = min(t + 0.15, later[0] - 0.01) if len(later) else t + 0.15
        post = S[:, int((t + 0.02) * fps) : max(int((t + 0.02) * fps) + 2, int(end * fps))].mean(1)
        pre = S[:, max(0, int((t - 0.06) * fps)) : max(1, int((t - 0.01) * fps))].mean(1)
        a = np.maximum(post - pre, 1e-12)[sel]
        k = int(np.argmax(a))
        if 0 < k < len(a) - 1:  # parabolic interpolation in log power
            l, c, r = np.log(a[k - 1 : k + 2])
            k = k + 0.5 * (l - r) / (l - 2 * c + r + 1e-12)
        out.append(np.interp(k, np.arange(len(sel)), f[sel]))
    return np.array(out)


def yin_pitch(path: Path, times: np.ndarray) -> np.ndarray:
    y = librosa.load(path, sr=SR, mono=True)[0]
    out = []
    for t in times:
        seg = y[int(t * SR) : int((t + 0.15) * SR)]
        out.append(np.median(librosa.yin(seg, fmin=50, fmax=400, sr=SR, frame_length=2048)) if len(seg) >= 2048 else np.nan)
    return np.array(out)


def main() -> None:
    from drumscribe.parts.drums.substems import split_drums

    total = {"substem": [], "stem": [], "mix": []}
    for s in json.loads(Path("benchmark/songs.json").read_text()):
        d = load(s["id"])
        keep = np.isin(d["labels"], TOM_ORDER)
        if keep.sum() < 6:
            continue
        work = Path("work") / Path(s["audio"]).stem
        times, labels = d["times"][keep], d["labels"][keep]
        onsets = np.array(sorted(d["times"]))
        tr = json.loads((work / "transcription.BS-Roformer-SW.json").read_text())
        onsets = np.array(sorted({round(h["time"], 3) for h in tr["hits"]} | set(np.round(onsets, 3))))
        paths = split_drums(work / "drums.BS-Roformer-SW.wav", work / "drumsep")
        pitch = {"substem": yin_pitch(paths["toms"], times),
                 "stem": added_peak(work / "drums.BS-Roformer-SW.wav", times, onsets),
                 "mix": added_peak(Path(tr["audio"]), times, onsets)}
        kinds = [k for k in TOM_ORDER if np.sum(labels == k) >= 3]
        line = []
        for lo, hi in combinations(kinds, 2):  # TOM_ORDER is low -> high
            res = {src: auc(p[labels == hi], p[labels == lo]) for src, p in pitch.items()}
            for src, v in res.items():
                total[src].append(v)
            line.append(f"{lo}<{hi}: " + " ".join(f"{src} {v:.2f}" for src, v in res.items()))
        med = {k: {src: float(np.nanmedian(p[labels == k])) for src, p in pitch.items()} for k in kinds}
        print(f"{s['id']:15s} " + " | ".join(line))
        print("   median Hz: " + "  ".join(f"{k}: sub {m['substem']:.0f} / stem {m['stem']:.0f} / mix {m['mix']:.0f}" for k, m in med.items()))
    print("mean pairwise AUC: " + "  ".join(f"{src} {np.mean(v):.2f}" for src, v in total.items()))


if __name__ == "__main__":
    main()
