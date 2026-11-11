"""Per-bar features for automatic section (rehearsal mark) detection, cached per song.

For every song in work/ with imported rehearsal marks: the song's bars (the tempo map the UI shows), the marks
(ground truth: bar index -> name), and per bar
  chroma   (n_bars, 4, 12)  beat-synchronous chroma of the mix (harmony), 4 slots per bar
  mfcc     (n_bars, 13)     mean MFCC of the mix (timbre)
  energy   (n_bars, S)      log RMS of each stem (vocals, guitar, bass, piano, other, drums)
  drums    (n_bars, 5, 16)  detector hits per family on a 16-step grid (the drum pattern)
  mfcc_half, energy_half    the same per half bar (n_bars, 2, ...), for pickups into the next section
Hits come from the detector transcription, never the imported score, so nothing leaks from the ground truth.

    uv run python experiments/sections/features.py
"""

from pathlib import Path

import librosa
import numpy as np

from drumscribe.ui import data
from drumscribe.core import song as core_song
from drumscribe.parts.drums import view as drum_view

OUT = Path(__file__).parent / "cache"
SR = 22050
HOP = 512
STEMS = ["vocals", "guitar", "bass", "piano", "other", "drums"]
FAMS = ["kick", "snare", "tom", "hihat", "cymbal"]


def family(inst: str) -> str:
    for f, keys in {"kick": ["kick"], "snare": ["snare", "cross"], "tom": ["tom"], "hihat": ["hh", "hihat"],
                    "cymbal": ["crash", "ride", "china", "splash", "cymbal"]}.items():
        if any(k in inst for k in keys):
            return f
    return "cymbal"


def frames_of(t: np.ndarray) -> np.ndarray:
    return librosa.time_to_frames(t, sr=SR, hop_length=HOP)


def pool(feat: np.ndarray, edges: np.ndarray) -> np.ndarray:
    """Mean of feat (d, frames) between consecutive edges (times)."""
    f = np.clip(frames_of(edges), 0, feat.shape[1] - 1)
    return np.stack([feat[:, a:max(b, a + 1)].mean(1) for a, b in zip(f[:-1], f[1:])])


def song_features(song_dir: Path) -> dict | None:
    p = data.song_payload(song_dir)
    if not p["markers"]:
        return None
    bars = p["bars"]
    starts = np.array([b["start"] for b in bars])
    ends = np.array([b["end"] for b in bars])
    src = data.audio_sources(song_dir)
    y, _ = librosa.load(src["mix"], sr=SR, mono=True)

    # beat-synchronous chroma: each bar split in 4 equal slots (bars are 4/4 in this set; 3/4 gets 4 slots too)
    chroma = librosa.feature.chroma_cqt(y=y, sr=SR, hop_length=HOP)
    slots = np.array([np.linspace(s, e, 5) for s, e in zip(starts, ends)])
    ch = np.stack([pool(chroma, sl) for sl in slots])  # (n, 4, 12)
    mf = librosa.feature.mfcc(y=y, sr=SR, hop_length=HOP, n_mfcc=13)
    mfcc = pool(mf, np.append(starts, ends[-1]))
    halves = np.ravel(np.stack([starts, (starts + ends) / 2], 1))  # bar starts and midpoints, interleaved
    halves = np.append(halves, ends[-1])
    mfcc_half = pool(mf, halves).reshape(len(bars), 2, -1)

    energy, energy_half = [], []
    for s in STEMS:
        if s not in src:
            energy.append(np.zeros(len(bars)))
            energy_half.append(np.zeros((len(bars), 2)))
            continue
        ys, _ = librosa.load(src[s], sr=SR, mono=True)
        rms = librosa.feature.rms(y=ys, hop_length=HOP)
        energy.append(np.log(pool(rms, np.append(starts, ends[-1]))[:, 0] + 1e-4))
        energy_half.append(np.log(pool(rms, halves)[:, 0] + 1e-4).reshape(len(bars), 2))
    energy = np.stack(energy, 1)
    energy_half = np.stack(energy_half, -1)  # (n, 2, S)

    drums = np.zeros((len(bars), len(FAMS), 16))
    for h in drum_view.detector_transcription(song_dir).hits:
        i = np.searchsorted(starts, h.time, side="right") - 1
        if 0 <= i < len(bars):
            pos = int((h.time - starts[i]) / (ends[i] - starts[i]) * 16 + 0.5)
            if pos == 16:
                i, pos = i + 1, 0
            if i < len(bars):
                drums[i, FAMS.index(family(h.inst)), pos] += 1

    return {"starts": starts, "ends": ends, "chroma": ch, "mfcc": mfcc, "energy": energy, "drums": drums,
            "mfcc_half": mfcc_half, "energy_half": energy_half,
            "mark_bars": np.array([m["bar"] for m in p["markers"]]),
            "mark_names": np.array([m["name"] for m in p["markers"]]),
            "title": p["title"]}


def main() -> None:
    OUT.mkdir(exist_ok=True)
    for d in core_song.song_dirs():
        out = OUT / f"{d.name}.npz"
        if out.exists():
            continue
        f = song_features(d)
        if f is None:
            print("skip (no marks)", d.name)
            continue
        np.savez(out, **f)
        print(d.name, len(f["starts"]), "bars,", len(f["mark_bars"]), "marks")


if __name__ == "__main__":
    main()
