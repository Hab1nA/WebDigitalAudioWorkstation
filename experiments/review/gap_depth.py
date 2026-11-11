"""The "gap" between strokes on the spectrogram: after a hi-hat / cymbal stroke, how far does the >5 kHz energy of
the drum stem drop before the next stroke? A closed hat leaves a black gap, an open hat or a crash rings through.

gap depth = (peak within 30 ms of the onset) - (lowest level between onset + 30 ms and the next onset of any
instrument, at most 400 ms later). Measured on the drum stem; bounded by the next stroke instead of a fixed window,
so dense patterns do not leak the next hit into the measurement.

    python experiments/review/gap_depth.py work/<song>        # the user's own samples in that song
    python experiments/review/gap_depth.py --benchmark       # 9 songs with reference scores
"""

import json
import sys
from pathlib import Path

import librosa
import numpy as np

SR, HOP = 22050, 110  # 5 ms
BAND = (5000, 16000)


def hf_env(stem: Path) -> np.ndarray:
    y = librosa.load(stem, sr=SR, mono=True)[0]
    S = np.abs(librosa.stft(y, n_fft=1024, hop_length=HOP)) ** 2
    f = librosa.fft_frequencies(sr=SR, n_fft=1024)
    return 10 * np.log10(S[(f >= BAND[0]) & (f <= BAND[1])].sum(0) + 1e-10)


def gap_depths(env: np.ndarray, times: list[float], all_onsets: np.ndarray) -> np.ndarray:
    fps = SR / HOP
    out = []
    for t in times:
        a = int(t * fps)
        peak = env[max(0, a - 2) : a + int(0.03 * fps)].max()
        nxt = all_onsets[all_onsets > t + 0.04]
        end = min(t + 0.4, (nxt[0] - 0.01) if len(nxt) else t + 0.4)
        seg = env[a + int(0.03 * fps) : int(end * fps)]
        out.append(peak - seg.min() if len(seg) else np.nan)
    return np.array(out)


def song_samples(song_dir: Path) -> None:
    from drumscribe.parts.drums import revision
    from drumscribe.parts.drums.events import Transcription
    from drumscribe.core import song as core_song
    from drumscribe.core import paths as lib_paths

    tr, info, _ = revision.apply(song_dir, Transcription.load(core_song.transcription_path(song_dir)))
    env = hf_env(next(song_dir.glob("drums*.wav")))
    onsets = np.array(sorted({round(h.time, 3) for h in tr.hits}))
    by = {}
    for h, i in zip(tr.hits, info):
        if i["source"] == "taught" and i["label"] in ("hh_closed", "hh_open", "crash", "ride", "china"):
            by.setdefault(i["label"], []).append(h.time)
    g = {lab: gap_depths(env, ts, onsets) for lab, ts in by.items()}
    for lab, v in g.items():
        v = v[~np.isnan(v)]
        print(f"{lab:10s} n={len(v):3d}  gap depth median {np.median(v):5.1f} dB  (10-90%: {np.percentile(v, 10):5.1f} .. {np.percentile(v, 90):5.1f})")
    c, o = g.get("hh_closed"), g.get("hh_open")
    if c is not None and o is not None:
        c, o = c[~np.isnan(c)], o[~np.isnan(o)]
        best = max(((np.mean(c > thr) + np.mean(o <= thr)) / 2, thr) for thr in np.arange(3, 40, 0.5))
        print(f"closed vs open by one threshold: {best[0]:.0%} balanced accuracy at {best[1]:.1f} dB")


def benchmark() -> None:
    from drumscribe.dev.analyze import load_reference
    from drumscribe.parts.drums.events import Transcription
    from drumscribe.core import song as core_song
    from drumscribe.core import paths as lib_paths

    ref_lab = {42: "hh_closed", 44: "hh_pedal", 46: "hh_open", 49: "crash", 57: "crash", 51: "ride", 59: "ride", 53: "ride", 52: "china"}
    pooled = {}
    for s in json.loads(Path("benchmark/songs.json").read_text()):
        d = lib_paths.WORK / Path(s["audio"]).stem
        tr = Transcription.load(core_song.transcription_path(d))
        ref = load_reference(Path(s["reference"]), tr, s.get("mask"))
        env = hf_env(next(d.glob("drums*.wav")))
        onsets = np.array(sorted({round(h.time, 3) for h in tr.hits}))
        # reference cymbal notes that the detector found (gap measured at the detected time)
        notes = [(t, ref_lab[p]) for t, p in ref.notes if p in ref_lab]
        det = np.array(sorted(h.time for h in tr.hits if h.inst in ("hihat", "cymbal")))
        per = {}
        for t, lab in notes:
            if len(det) and np.min(np.abs(det - t)) < 0.05:
                per.setdefault(lab, []).append(det[np.argmin(np.abs(det - t))])
        res = {lab: gap_depths(env, ts, onsets) for lab, ts in per.items()}
        line = []
        for lab in ("hh_closed", "hh_open", "crash", "ride"):
            if lab in res:
                v = res[lab][~np.isnan(res[lab])]
                pooled.setdefault(lab, []).append(v)
                line.append(f"{lab} {np.median(v):4.1f} (n={len(v)})")
        c, o = res.get("hh_closed"), res.get("hh_open")
        acc = ""
        if c is not None and o is not None and len(c) > 5 and len(o) > 5:
            c, o = c[~np.isnan(c)], o[~np.isnan(o)]
            best = max(((np.mean(c > thr) + np.mean(o <= thr)) / 2, thr) for thr in np.arange(3, 40, 0.5))
            acc = f" | closed/open best threshold {best[1]:.1f} dB -> {best[0]:.0%}"
        print(f"{s['id']:15s} " + ", ".join(line) + acc)
    c, o = np.concatenate(pooled["hh_closed"]), np.concatenate(pooled["hh_open"])
    for thr in (8, 10, 12, 15):
        print(f"one threshold for all songs, {thr} dB: closed {np.mean(c > thr):.0%} / open {np.mean(o <= thr):.0%} right")


if __name__ == "__main__":
    if sys.argv[1] == "--benchmark":
        benchmark()
    else:
        song_samples(Path(sys.argv[1]))
