"""Tempo x2 / half: can the notation tempo be told from the drums alone?

For every benchmark song the reference grid (the user's notation tempo) is the truth. Each song is looked at on
three grids: the true one, twice as fast (beats halved) and half as fast (every other beat), each with the bar
phase that fits best. On each grid, from the DETECTED hits:

    backbeat   share of snare hits on beats 2 / 4 among snares on any beat (rock / pop notation)
    snare_off  share of snare hits off the beat (8th "and"s): high when the grid is half the real tempo
    hats/beat  hi-hat + ride strokes per beat in bars that have them (8ths = 2, 16ths = 4)
    bpm

A rule picks the grid; the question is how often it picks the true one (and the pipeline grid of Call your name,
which is the half tempo, is printed separately).

    python experiments/tempo/double_half.py
"""

import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from drumscribe.dev.analyze import load_reference, unmasked  # noqa: E402
from drumscribe.parts.drums.events import Transcription  # noqa: E402


def frac_in_beat(beats: np.ndarray, t: float) -> tuple[int, float]:
    i = int(np.clip(np.searchsorted(beats, t + 0.03, side="right") - 1, 0, len(beats) - 2))
    return i, (t - beats[i]) / (beats[i + 1] - beats[i])


def features(beats: np.ndarray, phase: int, hits) -> dict:
    snare = [h.time for h in hits if h.inst == "snare"]
    on, off, back = 0, 0, 0
    for t in snare:
        i, f = frac_in_beat(beats, t)
        if f < 0.12 or f > 0.88:
            on += 1
            bi = (i + (f > 0.5) - phase) % 4
            back += bi in (1, 3)
        elif 0.38 < f < 0.62:
            off += 1
    hats = [h.time for h in hits if h.inst == "hihat" or (h.fine or "") == "ride"]
    per_beat = np.bincount([frac_in_beat(beats, t)[0] for t in hats], minlength=len(beats))
    busy = per_beat[per_beat > 0]
    return {"backbeat": back / max(1, on), "snare_off": off / max(1, len(snare)), "hats": float(np.median(busy)) if len(busy) else 0.0,
            "bpm": 60 / float(np.median(np.diff(beats)))}


def grids(beats: np.ndarray) -> dict[str, np.ndarray]:
    mid = (beats[:-1] + beats[1:]) / 2
    return {"x1": beats, "x2": np.sort(np.concatenate([beats, mid])), "half": beats[::2]}


def best_phase(beats: np.ndarray, hits) -> dict:
    return max((features(beats, p, hits) for p in range(4)), key=lambda f: f["backbeat"])


def score(f: dict) -> float:
    """Higher = more plausible notation tempo."""
    s = 2.0 * f["backbeat"] - 2.0 * f["snare_off"]
    s -= 0.5 * abs(np.log2(max(f["hats"], 0.5) / 2.5))  # 8ths-16ths per beat is the normal hat density
    s -= 1.0 * max(0.0, np.log2(f["bpm"] / 200)) + 1.0 * max(0.0, np.log2(70 / f["bpm"]))
    return s


def main() -> None:
    right = total = 0
    for song in json.loads(Path("benchmark/songs.json").read_text()):
        d = Path("work") / Path(song["audio"]).stem
        tr = Transcription.load(d / "transcription.BS-Roformer-SW.json")
        ref = load_reference(Path(song["reference"]), tr, song.get("mask"))
        tr = unmasked(tr, ref)
        g = grids(np.asarray(ref.beats))
        F = {k: best_phase(b, tr.hits) for k, b in g.items()}
        S = {k: score(f) for k, f in F.items()}
        line = "  ".join(f"{k}: bb {f['backbeat']:.2f} off {f['snare_off']:.2f} hats {f['hats']:.1f} bpm {f['bpm']:5.1f} s {S[k]:+.2f}" for k, f in F.items())
        # each of the three grids as the "detected" one: the rule chooses among it, its x2 and its half
        for start, opts in (("x1", ("x1", "x2", "half")), ("x2", ("x2", "x1")), ("half", ("half", "x1"))):
            pick = max(opts, key=lambda k: S[k])
            total += 1
            right += pick == "x1"
        print(f"{song['id']:15s} pick {max(S, key=S.get):4s}  {line}")
    print(f"\ntrue tempo picked {right}/{total} times (start from true, x2 and half grids)")
    # the pipeline's own grid for every song, including the new ones without a reference
    print("\npipeline grids:")
    for d in sorted(Path("work").iterdir()):
        p = d / "transcription.BS-Roformer-SW.json"
        if not p.exists() or d.name.startswith("_"):
            continue
        tr = Transcription.load(p)
        from drumscribe.parts.drums.quantize import quantize
        bars = quantize(tr)
        beats = np.array([b.start for bar in bars for b in bar.beats] + [bars[-1].beats[-1].end])
        g = grids(beats)
        F = {k: best_phase(b, tr.hits) for k, b in g.items()}
        S = {k: score(f) for k, f in F.items()}
        print(f"  {d.name[:28]:28s} grid {F['x1']['bpm']:5.1f} -> pick {max(S, key=S.get):4s}  " +
              "  ".join(f"{k} bb {f['backbeat']:.2f} off {f['snare_off']:.2f} hats {f['hats']:.1f} s {S[k]:+.2f}" for k, f in F.items()))


if __name__ == "__main__":
    main()
