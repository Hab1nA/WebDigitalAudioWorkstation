"""Does the >6 kHz attack in the drum stem separate real cymbals from ADTOF's co-occurrence false positives?

Two questions on the 9 benchmark songs (run from the repo root):
1. off-beat hats / cymbals on a kick (review.py "offbeat_hat"): real (reference has a cymbal there) vs false
2. a crash one 8th after an off-beat cymbal, on the beat: a new stroke or the ring of the first one
"""

import json
from pathlib import Path

import librosa
import numpy as np

from drumscribe.dev.analyze import load_reference
from drumscribe.parts.drums.events import Transcription
from drumscribe.parts.drums.quantize import quantize
from drumscribe.parts.drums.samples import current_label, family_of_label
from drumscribe.core import song as core_song
from drumscribe.core import paths as lib_paths

SR, HOP = 22050, 220
CYM = {42, 44, 46, 49, 57, 52, 55, 51, 59, 53}


def hf_attack_fn(stem: Path):
    y = librosa.load(stem, sr=SR, mono=True)[0]
    S = np.abs(librosa.stft(y, n_fft=1024, hop_length=HOP)) ** 2
    f = librosa.fft_frequencies(sr=SR, n_fft=1024)
    hf = 10 * np.log10(S[f >= 6000].sum(0) + 1e-10)
    fps = SR / HOP

    def attack(t: float) -> float:  # largest 10 ms rise of >6 kHz energy within +-25 ms
        a, b = int((t - 0.025) * fps), int((t + 0.025) * fps) + 1
        return float(np.max(np.diff(hf[max(0, a - 1):b]))) if b > a else 0.0
    return attack


def main() -> None:
    rows, ring = [], []
    for s in json.loads(Path("benchmark/songs.json").read_text()):
        d = lib_paths.WORK / Path(s["audio"]).stem
        tr = Transcription.load(core_song.transcription_path(d))
        ref = load_reference(Path(s["reference"]), tr, s.get("mask"))
        ref_cym = np.array(sorted(t for t, p in ref.notes if p in CYM))
        beats = np.array([b.start for bar in quantize(tr) for b in bar.beats])
        period = float(np.median(np.diff(beats)))
        attack = hf_attack_fn(core_song.drum_stem(d))
        kicks = np.array([h.time for h in tr.hits if h.inst == "kick"])

        def frac(t):
            i = int(np.clip(np.searchsorted(beats, t) - 1, 0, len(beats) - 2))
            x = (t - beats[i]) / (beats[i + 1] - beats[i])
            return min(x, 1 - x)
        real = lambda t: len(ref_cym) > 0 and float(np.min(np.abs(ref_cym - t))) < 0.05
        metal = [h for h in tr.hits if h.inst in ("hihat", "cymbal") and not ref.masked(h.time)]
        for h in metal:
            if frac(h.time) > 0.15 and len(kicks) and float(np.min(np.abs(kicks - h.time))) <= 0.03:
                rows.append((s["id"], attack(h.time), real(h.time), current_label(h)))
        crash = [h for h in metal if current_label(h) in ("crash", "china", "splash")]
        ref_crash = np.array(sorted(t for t, p in ref.notes if p in {49, 57, 52, 55}))
        real_crash = lambda t: len(ref_crash) > 0 and float(np.min(np.abs(ref_crash - t))) < 0.05
        for h in metal:
            if frac(h.time) < 0.4:
                continue
            for h2 in crash:
                if 0.3 * period < h2.time - h.time < 0.7 * period and frac(h2.time) < 0.15:
                    ring.append((s["id"], attack(h.time), attack(h2.time), real(h2.time),
                                 current_label(h) in ("crash", "china", "splash"), real_crash(h2.time)))
    a = np.array([r[1] for r in rows]); y = np.array([r[2] for r in rows])
    print(f"off-beat hats/cymbals on a kick: {len(rows)}, real {y.mean():.0%}")
    print(f"  >6 kHz attack median: real {np.median(a[y]):.1f} dB, false {np.median(a[~y]):.1f} dB")
    for thr in (2, 4, 6, 8):
        keep = a < thr  # flag only weak attacks
        print(f"  flag only attack < {thr} dB: {keep.sum()} flagged, {(~y[keep]).mean():.0%} false (was {(~y).mean():.0%}); "
              f"real ones no longer flagged: {(~keep & y).sum()} of {y.sum()}")
    if ring:
        rc = [x for x in ring if x[4]]
        print(f"\noff-beat CRASH + on-beat crash one 8th later: {len(rc)}; the on-beat one is a crash in the reference "
              f"{np.mean([x[5] for x in rc]):.0%}, any cymbal {np.mean([x[3] for x in rc]):.0%}")
        for thr in (0, 3):
            w = [x for x in rc if x[2] < x[1] - thr]
            if w:
                print(f"  on-beat attack weaker by >{thr} dB: {len(w)}, a crash in the reference {np.mean([x[5] for x in w]):.0%}")
        r = np.array([(x[1], x[2], x[3]) for x in ring], float)
        print(f"\noff-beat cymbal + on-beat crash one 8th later: {len(ring)}; the on-beat one is in the reference {r[:, 2].mean():.0%}")
        weaker = r[:, 1] < r[:, 0] - 3
        print(f"  on-beat attack >3 dB weaker than the off-beat one: {weaker.sum()}, of which in the reference {r[weaker, 2].mean() if weaker.any() else 0:.0%}")
        print(f"  otherwise: {(~weaker).sum()}, in the reference {r[~weaker, 2].mean() if (~weaker).any() else 0:.0%}")


if __name__ == "__main__":
    main()


def weak_crashes() -> None:
    """Any crash / china / splash with a weak >6 kHz attack: how often is it a false positive?"""
    rows = []
    for s in json.loads(Path("benchmark/songs.json").read_text()):
        d = lib_paths.WORK / Path(s["audio"]).stem
        tr = Transcription.load(core_song.transcription_path(d))
        ref = load_reference(Path(s["reference"]), tr, s.get("mask"))
        ref_cym = np.array(sorted(t for t, p in ref.notes if p in CYM))
        attack = hf_attack_fn(next(d.glob("drums*.wav")))
        beats = np.array([b.start for bar in quantize(tr) for b in bar.beats])

        def frac(t):
            i = int(np.clip(np.searchsorted(beats, t) - 1, 0, len(beats) - 2))
            x = (t - beats[i]) / (beats[i + 1] - beats[i])
            return min(x, 1 - x)
        for h in tr.hits:
            if current_label(h) in ("crash", "china", "splash") and not ref.masked(h.time):
                real = len(ref_cym) > 0 and float(np.min(np.abs(ref_cym - h.time))) < 0.05
                rows.append((attack(h.time), real, frac(h.time) < 0.15))
    a = np.array([r[0] for r in rows]); y = np.array([r[1] for r in rows]); on = np.array([r[2] for r in rows])
    print(f"\ncrash / china / splash hits: {len(rows)}, false {(~y).mean():.0%}; attack median real {np.median(a[y]):.1f}, false {np.median(a[~y]):.1f}")
    for thr in (1, 2, 3, 4):
        k = a < thr
        print(f"  attack < {thr} dB: {k.sum()} hits, {(~y[k]).mean():.0%} false; on a beat {(k & on).sum()}, {(~y[k & on]).mean():.0%} false")


if __name__ == "__main__":
    weak_crashes()
