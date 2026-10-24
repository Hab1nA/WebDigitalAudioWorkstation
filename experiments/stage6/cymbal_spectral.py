"""First-pass cymbal labels (hh_closed / hh_open / ride / crash): sub-stem features (timbre/fine.py, current) vs
features read off the drum stem's spectrogram, leave-one-song-out on the 9 benchmark songs.

Spectrogram features per hit (drum stem only, no drumsep), the cues visible on the spectrogram:
    attack      largest 5 ms rise of >6 kHz energy within +-25 ms (a real stroke is a vertical "wall")
    hi_gap      >5 kHz: peak minus the lowest level before the next stroke (closed hats leave a black gap)
    mid_gap     same in 1-4 kHz (a crash's ring reaches down here, an open hat's does not)
    hi_mid      >5 kHz minus 1-4 kHz at the attack (brightness)
    centroid    spectral centroid at the attack (log Hz)
    room        log time to the next stroke (bounds how deep a gap can get)
"Song-relative" = each feature z-scored within its song, so a song's own spread defines bright / dark, long / short.

    python experiments/stage6/cymbal_spectral.py
"""

import collections
import json
import sys
from pathlib import Path

import librosa
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from drumscribe.dev.analyze import load_reference, unmasked  # noqa: E402
from drumscribe.parts.drums.events import Transcription  # noqa: E402
from drumscribe.parts.drums.substems import load_substems, split_drums  # noqa: E402
from drumscribe.dev.fine_train import _ref_label  # noqa: E402
from drumscribe.parts.drums.timbre.fine import GM_CYMBAL, SR, cymbal_features, make_cymbal_model  # noqa: E402

HOP = 110  # 5 ms at 22050
CACHE = Path("experiments/stage6/cache")
LABELS = ["hh_closed", "hh_open", "ride", "crash"]


def spectral_features(stem: Path, times: np.ndarray, onsets: np.ndarray) -> np.ndarray:
    y = librosa.load(stem, sr=SR, mono=True)[0]
    S = np.abs(librosa.stft(y, n_fft=1024, hop_length=HOP)) ** 2
    f = librosa.fft_frequencies(sr=SR, n_fft=1024)
    fps = SR / HOP
    band = lambda lo, hi: 10 * np.log10(S[(f >= lo) & (f < hi)].sum(0) + 1e-10)
    hi6, hi5, mid = band(6000, 11025), band(5000, 11025), band(1000, 4000)
    cent = np.log(librosa.feature.spectral_centroid(S=np.sqrt(S), sr=SR)[0] + 1)
    rows = []
    for t in times:
        a = int(t * fps)
        w0, w1 = max(1, a - 5), a + 6
        attack = float(np.max(np.diff(hi6[w0 - 1 : w1])))
        pk = a + int(np.argmax(hi5[a - 2 : a + 6])) - 2
        nxt = onsets[onsets > t + 0.04]
        end = min(t + 0.4, (nxt[0] - 0.01) if len(nxt) else t + 0.4)
        seg = slice(a + 6, max(a + 7, int(end * fps)))
        hi_gap = hi5[max(0, pk)] - hi5[seg].min()
        mid_gap = mid[a:a + 6].max() - mid[seg].min()
        rows.append([attack, hi_gap, mid_gap, hi5[max(0, pk)] - mid[max(0, pk)], cent[max(0, pk)], np.log(end - t + 0.01)])
    return np.array(rows, float)


def song_rows(song: dict):
    work = Path("work") / Path(song["audio"]).stem
    cache = CACHE / f"{work.name}.npz"
    if cache.exists():
        z = np.load(cache, allow_pickle=True)
        return z["Xsub"], z["Xspec"], z["y"]
    tr = Transcription.load(work / "transcription.BS-Roformer-SW.json")
    ref = load_reference(Path(song["reference"]), tr, song.get("mask"))
    tr = unmasked(tr, ref)
    rt = np.array([t for t, _ in ref.notes])
    cym = [h for h in tr.hits if h.inst in ("hihat", "cymbal")]
    y = np.array([_ref_label(ref, rt, h.time, GM_CYMBAL) for h in cym], dtype=object)
    keep = y != None  # noqa: E711
    paths = split_drums(work / "drums.BS-Roformer-SW.wav", work / "drumsep")
    Xsub = cymbal_features(cym, load_substems(paths, SR))
    onsets = np.array(sorted({round(h.time, 3) for h in tr.hits}))
    Xspec = spectral_features(work / "drums.BS-Roformer-SW.wav", np.array([h.time for h in cym]), onsets)
    adt = np.array([[h.inst == "cymbal", h.confidence] for h in cym], float)
    Xspec = np.hstack([Xspec, adt])
    CACHE.mkdir(parents=True, exist_ok=True)
    np.savez(cache, Xsub=Xsub[keep], Xspec=Xspec[keep], y=y[keep].astype(str))
    return Xsub[keep], Xspec[keep], y[keep].astype(str)


def zscore(X: np.ndarray, cols: slice) -> np.ndarray:
    X = X.copy()
    m, s = X[:, cols].mean(0), X[:, cols].std(0) + 1e-6
    X[:, cols] = (X[:, cols] - m) / s
    return X


def main() -> None:
    songs = json.loads(Path("benchmark/songs.json").read_text())
    data = [(s["title"], *song_rows(s)) for s in songs]
    variants = {
        "current (sub-stems)": lambda sub, spec: sub,
        "spectrogram, raw": lambda sub, spec: spec,
        "spectrogram, song-relative": lambda sub, spec: zscore(spec, slice(0, 6)),
        "current + spec (song-rel.)": lambda sub, spec: np.hstack([sub, zscore(spec, slice(0, 6))]),
    }
    for name, make in variants.items():
        Xs = [make(sub, spec) for _, sub, spec, _ in data]
        ys = [y for *_, y in data]
        total = collections.defaultdict(collections.Counter)
        per_song = []
        for i, (title, *_rest) in enumerate(data):
            model = make_cymbal_model().fit(np.vstack([X for j, X in enumerate(Xs) if j != i]),
                                            np.concatenate([y for j, y in enumerate(ys) if j != i]))
            pred = model.predict(Xs[i])
            for r, p in zip(ys[i], pred):
                total[r][p] += 1
            per_song.append(np.mean(pred == ys[i]))
        recall = {r: total[r][r] / sum(total[r].values()) for r in LABELS}
        acc = sum(total[r][r] for r in LABELS) / sum(sum(c.values()) for c in total.values())
        print(f"{name:28s} " + "  ".join(f"{r} {recall[r]:.0%}" for r in LABELS)
              + f"  | balanced {np.mean(list(recall.values())):.0%}  overall {acc:.0%}  worst song {min(per_song):.0%}")


if __name__ == "__main__" and len(sys.argv) == 1:
    main()


def hats_only() -> None:
    """Open vs closed only, on hits the reference calls a hi-hat: the current model (restricted to its two hat
    classes) vs splitting each song's hats into two clusters by gap depth, with no cross-song training."""
    from sklearn.mixture import GaussianMixture

    songs = json.loads(Path("benchmark/songs.json").read_text())
    data = [(s["title"], *song_rows(s)) for s in songs]
    rows = []
    for i, (title, sub, spec, y) in enumerate(data):
        hat = np.isin(y, ["hh_closed", "hh_open"])
        others = [(X, yy) for j, (_, X, _, yy) in enumerate(data) if j != i]
        model = make_cymbal_model().fit(np.vstack([X for X, _ in others]), np.concatenate([yy for _, yy in others]))
        P = model.predict_proba(sub[hat])
        cls = list(model.classes_)
        cur = np.where(P[:, cls.index("hh_open")] > P[:, cls.index("hh_closed")], "hh_open", "hh_closed")
        # unsupervised: two clusters on (hi_gap, mid_gap) within the song; the shallower one is "open"
        G = spec[hat][:, [1, 2]]
        gm = GaussianMixture(2, random_state=0).fit(G)
        lab = gm.predict(G)
        open_c = int(np.argmin(gm.means_[:, 0]))
        uns = np.where(lab == open_c, "hh_open", "hh_closed")
        yt = y[hat]
        bal = lambda p: np.mean([np.mean(p[yt == c] == c) for c in ("hh_closed", "hh_open") if np.any(yt == c)])
        rows.append((title, int(np.sum(yt == "hh_open")), int(np.sum(yt == "hh_closed")), bal(cur), bal(uns)))
        print(f"{title:14s} open {rows[-1][1]:4d} closed {rows[-1][2]:4d} | current {rows[-1][3]:.0%}  gap clusters {rows[-1][4]:.0%}")
    print(f"mean balanced accuracy: current {np.mean([r[3] for r in rows]):.0%}, gap clusters {np.mean([r[4] for r in rows]):.0%}")


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "hats":
    hats_only()
