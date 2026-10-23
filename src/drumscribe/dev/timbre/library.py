"""Build a labeled one-shot library from Logic Pro's drum content.

    python -m drumscribe.dev.timbre.library [--out data/library.npz]

Acoustic kits come from Drum Kit Designer (.exs zone maps into consolidated .caf files),
electronic one-shots from the "Electronic Drums" .aif folders. Labels are derived from
zone / file names into the fine vocabulary below.
"""

import argparse
import re
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf

from .exs import read_zones

LOGIC = Path.home() / "Music" / "Logic Pro Library.bundle"
DKD_EXS = LOGIC / "Plug-In Settings/Sampler/z_Internal/Drum Kit Designer/Drum Kit Designer/Stereo v2"
DKD_CAF = LOGIC / "Samples/Drums & Percussion/Acoustic Drums/Drum Kit Designer/Stereo v2"
ELECTRONIC = LOGIC / "Samples/Drums & Percussion/Electronic Drums"

SR = 22050
CLIP = 0.75  # seconds

# fine label -> coarse ADTOF class it belongs to (None: not a kit piece ADTOF knows)
FINE_TO_COARSE = {
    "kick": "kick",
    "snare": "snare", "rimshot": "snare", "sidestick": "snare", "clap": "snare",
    "hh_closed": "hihat", "hh_half": "hihat", "hh_open": "hihat", "hh_pedal": "hihat", "hh_splash": "hihat",
    "tom_high": "tom", "tom_mid": "tom", "tom_low": "tom",
    "crash": "cymbal", "ride": "cymbal", "ride_bell": "cymbal", "ride_edge": "cymbal",
    "shaker": None, "tambourine": None, "cowbell": None, "perc": None,
}


def acoustic_label(name: str) -> str | None:
    n = name.lower()
    if any(k in n for k in ("brush", "rods", "rubber", "stop")):
        return None  # sticks only for now; chokes skipped
    if "kick" in n:
        return "kick"
    if "sidestick" in n:
        return "sidestick"
    if "rimshot" in n:
        return "rimshot"
    if "snare" in n:
        return "snare"
    if "foot close" in n:
        return "hh_pedal"
    if "foot splash" in n:
        return "hh_splash"
    if n.startswith(("hihat", "hh ")):
        m = re.search(r"\b[o0](\d)\b", n)
        if not m:
            return None
        o = int(m.group(1))
        return "hh_closed" if o <= 2 else "hh_half" if o <= 4 else "hh_open"
    if "tomhigh" in n or "hi-tom" in n:
        return "tom_high"
    if "tommid" in n or "tomlowmid" in n:
        return "tom_mid"
    if "tom low" in n or "lo-tom" in n:
        return "tom_low"
    if "crash" in n:
        return "crash"
    if "ride bell" in n:
        return "ride_bell"
    if "ride edge" in n:
        return "ride_edge"
    if "ride" in n:
        return "ride"
    return None


def electronic_label(fname: str) -> str | None:
    n = fname.lower().replace("_", " ")
    rules = [
        (("hi-hat open",), "hh_open"), (("hi-hat crash",), None), (("hi-hat",), "hh_closed"),
        (("clap", "snap "), "clap"), (("rim",), "sidestick"), (("snare noise",), None), (("snare",), "snare"),
        (("kick",), "kick"), (("tom high", "tom highmid"), "tom_high"), (("tom mid",), "tom_mid"), (("tom low",), "tom_low"),
        (("crash fx", "cymbal fx"), None), (("crash",), "crash"), (("ride",), "ride"),
        (("shaker",), "shaker"), (("tambourine",), "tambourine"), (("cowbell",), "cowbell"),
        (("clave", "block", "conga", "bongo", "djembe", "timbale", "triangle"), "perc"),
    ]
    for keys, label in rules:
        if any(n.startswith(k) for k in keys):
            return label
    return None


def _fix_length(y: np.ndarray) -> np.ndarray:
    n = int(SR * CLIP)
    return np.pad(y, (0, max(0, n - len(y))))[:n].astype(np.float32)


def _trim_onset(y: np.ndarray) -> np.ndarray:
    """Start the clip a few ms before the first sample above -40 dB of peak."""
    thr = np.max(np.abs(y)) * 0.01
    i = int(np.argmax(np.abs(y) > thr)) if thr > 0 else 0
    return y[max(0, i - int(0.005 * SR)):]


def build(per_label_per_kit: int = 16, seed: int = 0):
    rng = np.random.default_rng(seed)
    clips, labels, sources, vels = [], [], [], []

    for exs in sorted(DKD_EXS.glob("*.exs")):
        kit = exs.stem.replace(" v2", "")
        caf = DKD_CAF / f"{exs.stem}_consolidated.caf"
        if not caf.exists():
            continue
        by_label: dict[str, list] = {}
        for z in read_zones(exs):
            lab = acoustic_label(z.name)
            if lab and z.end > z.start:
                by_label.setdefault(lab, []).append(z)
        with sf.SoundFile(caf) as f:
            sr0 = f.samplerate
            for lab, zs in by_label.items():
                # spread picks across the velocity range
                zs.sort(key=lambda z: (z.vel_lo + z.vel_hi))
                pick = np.unique(np.linspace(0, len(zs) - 1, min(per_label_per_kit, len(zs))).round().astype(int))
                for k in pick:
                    z = zs[k]
                    f.seek(z.start)
                    y = f.read(min(z.end - z.start, int(sr0 * CLIP * 1.2)), dtype="float32", always_2d=True).mean(1)
                    y = librosa.resample(y, orig_sr=sr0, target_sr=SR)
                    clips.append(_fix_length(_trim_onset(y)))
                    labels.append(lab)
                    sources.append(f"acoustic:{kit}")
                    vels.append((z.vel_lo + z.vel_hi) / 2)
        print(f"{kit}: {sum(len(v) for v in by_label.values())} zones, labels {sorted(by_label)}")

    for p in sorted(ELECTRONIC.rglob("*.aif")):
        lab = electronic_label(p.stem)
        if not lab:
            continue
        y, _ = librosa.load(p, sr=SR, mono=True, duration=CLIP * 1.2)
        clips.append(_fix_length(_trim_onset(y)))
        labels.append(lab)
        sources.append(f"electronic:{p.parent.name}")
        vels.append(100.0)

    order = rng.permutation(len(clips))
    return (np.stack(clips)[order], np.array(labels)[order], np.array(sources)[order], np.array(vels)[order])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=Path("data/library.npz"))
    ap.add_argument("--per-label-per-kit", type=int, default=16)
    args = ap.parse_args()
    clips, labels, sources, vels = build(args.per_label_per_kit)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(args.out, clips=clips.astype(np.float16), labels=labels, sources=sources, vels=vels, sr=SR)
    u, c = np.unique(labels, return_counts=True)
    print(f"{len(labels)} clips -> {args.out}")
    print(dict(zip(u.tolist(), c.tolist())))


if __name__ == "__main__":
    main()
