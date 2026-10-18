"""Toms of one passage, grouped by sound with no labels: how many drums are there and which hit is which?

A tom-only groove (ねえ、言っちゃうよ。 bars 2-25: four-on-the-floor kick + toms, no snare / hats) has many tom strokes
and few other sounds on top, so it is a clean test of in-song tom grouping. For each tom hit in the window:

    pitch     yin median 0-150 ms on the drumsep toms sub-stem (what find-similar uses), Hz
    sub / stem / mix
              the energy each stroke ADDED, 50 Hz - 1 kHz in 1/24 octave, 20-150 ms after minus 60-10 ms before,
              shape only (max band = 0 dB), on the toms sub-stem, the drum stem and the mix

Each view is clustered (Gaussian mixture, k by BIC, 1-5); the views are compared with each other (ARI) and with the
pipeline's tom_low / tom_mid / tom_high. For listening, one WAV per pitch cluster and source (drum stem / toms
sub-stem; each stroke alone, cut before the next hit, no strokes on a kick) and the cluster of every hit are written to work/<song>/tom_groove/.

    python experiments/stage6/tom_groove.py "work/07. 「ねえ、言っちゃうよ。」" 0.3 42.3 [--no-kick]
"""

import json
import sys
from collections import Counter
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from drumscribe.ui import data  # noqa: E402

SR, NFFT, HOP = 22050, 4096, 220
CLIP = 0.3
EDGES = 50 * 2 ** (np.arange(0, np.log2(1000 / 50) * 24 + 1) / 24)


def fingerprints(path: Path, times: np.ndarray) -> np.ndarray:
    y = librosa.load(path, sr=SR, mono=True)[0]
    S = np.abs(librosa.stft(y, n_fft=NFFT, hop_length=HOP)) ** 2
    f = librosa.fft_frequencies(sr=SR, n_fft=NFFT)
    P = np.stack([S[(f >= a) & (f < b)].sum(0) for a, b in zip(EDGES[:-1], EDGES[1:])])
    fps = SR / HOP
    out = []
    for t in times:
        post = P[:, int((t + 0.02) * fps) : int((t + 0.15) * fps)].mean(1)
        pre = P[:, max(0, int((t - 0.06) * fps)) : max(1, int((t - 0.01) * fps))].mean(1)
        v = 10 * np.log10(np.maximum(post - pre, 1e-12))
        out.append(np.maximum(v - v.max(), -40))
    return np.array(out)


def pitches(path: Path, times: np.ndarray) -> np.ndarray:
    y = librosa.load(path, sr=SR, mono=True)[0]
    out = []
    for t in times:
        seg = y[int(t * SR) : int((t + 0.15) * SR)]
        out.append(np.median(librosa.yin(seg, fmin=50, fmax=400, sr=SR, frame_length=2048)))
    return np.array(out)


def cluster(X: np.ndarray, max_k: int = 5) -> tuple[np.ndarray, int]:
    from sklearn.decomposition import PCA
    from sklearn.mixture import GaussianMixture
    from sklearn.preprocessing import StandardScaler

    Z = StandardScaler().fit_transform(X)
    if Z.shape[1] > 6:
        Z = PCA(n_components=6, random_state=0).fit_transform(Z)
    fits = [GaussianMixture(k, n_init=5, random_state=0).fit(Z) for k in range(1, max_k + 1)]
    best = min(fits, key=lambda g: g.bic(Z))
    return best.predict(Z), best.n_components


def by_pitch(lab: np.ndarray, p: np.ndarray) -> np.ndarray:
    """Renumber clusters low -> high median pitch, so cluster 0 is the lowest drum."""
    order = sorted(set(lab), key=lambda c: np.median(p[lab == c]))
    return np.array([order.index(c) for c in lab])


def main(song_dir: Path, t0: float, t1: float) -> None:
    from sklearn.metrics import adjusted_rand_score as ari

    p = data.song_payload(song_dir)
    hits = sorted((h for h in p["hits"] if h["family"] == "tom" and t0 <= h["t"] < t1), key=lambda h: h["t"])
    times = np.array([h["t"] for h in hits])
    labels = np.array([h["label"] for h in hits])
    kick = np.array([any(k["family"] == "kick" and abs(k["t"] - t) < 0.03 for k in p["hits"]) for t in times])
    sub = next((song_dir / "drumsep").glob("*(toms)*.wav"))
    stem = song_dir / "drums.BS-Roformer-SW.wav"
    mix = Path(json.loads(next(song_dir.glob("transcription.*.json")).read_text())["audio"])
    print(f"{len(times)} tom hits in {t0}-{t1} s, {kick.sum()} on a kick; pipeline labels {dict(Counter(labels))}")

    hz = pitches(sub, times)
    print("\npitch on the toms sub-stem (Hz), histogram in semitone bins:")
    st = np.round(12 * np.log2(hz / 55)).astype(int)
    for s, n in sorted(Counter(st).items()):
        print(f"  {55 * 2 ** (s / 12):6.1f} Hz {'#' * n} {n}")

    views = {"pitch": np.log(hz)[:, None]}
    for name, path in (("sub", sub), ("stem", stem), ("mix", mix)):
        if path.exists():
            views[name] = fingerprints(path, times)
    groups = {}
    clear = ~kick if "--no-kick" in sys.argv else np.ones(len(times), bool)
    if not clear.all():  # a kick under the stroke dominates 50-1000 Hz: compare the toms on their own
        times, labels, kick, hz = times[clear], labels[clear], kick[clear], hz[clear]
        views = {n: X[clear] for n, X in views.items()}
        print(f"\nonly the {clear.sum()} hits without a kick from here on")
    for name, X in views.items():
        lab, k = cluster(X)
        groups[name] = by_pitch(lab, hz)
        desc = ", ".join(f"#{c}: {np.sum(groups[name] == c)} hits ~{np.median(hz[groups[name] == c]):.0f} Hz"
                         for c in range(k))
        print(f"\n{name:5s} k={k}: {desc}")
        for c in range(k):
            print(f"        #{c} pipeline labels {dict(Counter(labels[groups[name] == c]))}, on a kick {kick[groups[name] == c].mean():.0%}")
    names = list(groups)
    print("\nagreement between views (ARI; 1 = same grouping):")
    for i, a in enumerate(names):
        print("  " + a.ljust(6) + " ".join(f"{b}={ari(groups[a], groups[b]):.2f}" for b in names[i + 1:])
              + f"  pipeline={ari(groups[a], labels):.2f}")

    out = song_dir / "tom_groove"
    out.mkdir(exist_ok=True)
    for old in out.glob("pitch_group_*.wav"):
        old.unlink()
    def bar_beat(t: float) -> str:
        k = next((k for k, bb in enumerate(p["bars"]) if bb["start"] - 0.03 <= t < bb["end"] - 0.03), None)
        if k is None:
            return "?"
        bb = p["bars"][k]
        return f"{k + 1}.{(t - bb['start']) / ((bb['end'] - bb['start']) / 4) + 1:.2f}"
    # listening clips: each stroke alone, cut 15 ms before the next detected hit of ANY instrument (at most 300 ms,
    # 10 ms fade), strokes on a kick or with < 90 ms before the next hit left out; drum stem and toms sub-stem
    every = np.array(sorted(h["t"] for h in p["hits"]))
    def span(t: float) -> tuple[float, float]:
        later = every[every > t + 0.02]
        return t - 0.005, min(t + CLIP, later[0] - 0.015) if len(later) else t + CLIP
    gap = np.zeros(int(0.4 * 44100), np.float32)
    fade = np.linspace(1, 0, int(0.01 * 44100), dtype=np.float32)
    for src, path in (("stem", stem), ("toms", sub)):
        y = librosa.load(path, sr=44100, mono=True)[0]
        for c in sorted(set(groups["pitch"])):
            idx = [i for i in np.where(groups["pitch"] == c)[0] if not kick[i] and np.diff(span(times[i]))[0] >= 0.09]
            idx = sorted(idx, key=lambda i: abs(np.log(hz[i]) - np.median(np.log(hz[idx]))))[:12]  # the most typical
            clips = []
            for i in sorted(idx):
                a, b = span(times[i])
                seg = y[int(a * 44100) : int(b * 44100)].copy()
                seg[-len(fade):] *= fade
                clips += [seg, gap]
            if clips:
                sf.write(out / f"pitch_group_{c}_{src}.wav", np.concatenate(clips), 44100)
            if src == "stem":
                print(f"  group {c}: {len(idx)} clips, {np.median([np.diff(span(times[i]))[0] for i in idx]) * 1000:.0f} ms each, "
                      f"bar.beat " + " ".join(f"{bar_beat(times[i])}" for i in sorted(idx)))
    bars = p["bars"]
    with open(out / "hits.tsv", "w") as fh:
        fh.write("t\tbar\tbeat\tpitch_hz\t" + "\t".join(names) + "\tpipeline\ton_kick\n")
        for i, t in enumerate(times):
            b = next((k for k, bb in enumerate(bars) if bb["start"] - 0.03 <= t < bb["end"] - 0.03), -1)
            beat = (t - bars[b]["start"]) / ((bars[b]["end"] - bars[b]["start"]) / 4) + 1 if b >= 0 else 0
            fh.write(f"{t:.3f}\t{b + 1}\t{beat:.2f}\t{hz[i]:.0f}\t" + "\t".join(str(groups[n][i]) for n in names)
                     + f"\t{labels[i]}\t{int(kick[i])}\n")
    print(f"\nwrote {out}/pitch_group_*.wav and hits.tsv")


if __name__ == "__main__":
    main(Path(sys.argv[1]), float(sys.argv[2]), float(sys.argv[3]))
