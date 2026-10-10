"""Per-instrument onset F1 of a transcription against a reference MIDI (e.g. exported from Logic).

    python -m drumscribe.evaluate work/<song>/transcription.stem.json reference.mid
"""

import sys
from pathlib import Path

import mir_eval
import numpy as np
import pretty_midi

from .events import INSTRUMENTS, Transcription

# GM drum note -> 5-class scheme
GM_TO_CLASS = {
    **dict.fromkeys([35, 36], "kick"),
    **dict.fromkeys([37, 38, 39, 40], "snare"),
    **dict.fromkeys([41, 43, 45, 47, 48, 50], "tom"),
    **dict.fromkeys([42, 44, 46], "hihat"),
    **dict.fromkeys([49, 51, 52, 53, 55, 57, 59], "cymbal"),
}


def load_reference(path: Path) -> dict[str, np.ndarray]:
    pm = pretty_midi.PrettyMIDI(str(path))
    out = {i: [] for i in INSTRUMENTS}
    for inst in pm.instruments:
        for n in inst.notes:
            if n.pitch in GM_TO_CLASS:
                out[GM_TO_CLASS[n.pitch]].append(n.start)
    return {k: np.sort(v) for k, v in out.items()}


def best_offset(ref: np.ndarray, est: np.ndarray, search: float = 5.0) -> float:
    """Global time shift (s) to add to `ref` that best aligns it with `est` (MIDI may not start at 0)."""
    cands = np.arange(-search, search, 0.01)
    scores = [mir_eval.onset.f_measure(ref + c, est, window=0.05)[0] for c in cands[::5]]
    coarse = cands[::5][int(np.argmax(scores))]
    fine = np.arange(coarse - 0.05, coarse + 0.05, 0.002)
    return float(fine[int(np.argmax([mir_eval.onset.f_measure(ref + c, est, window=0.05)[0] for c in fine]))])


def main() -> None:
    tr = Transcription.load(Path(sys.argv[1]))
    ref = load_reference(Path(sys.argv[2]))
    est = {i: np.array([h.time for h in tr.hits if h.inst == i]) for i in INSTRUMENTS}
    all_ref = np.sort(np.concatenate(list(ref.values())))
    all_est = np.sort(np.concatenate(list(est.values())))
    off = best_offset(all_ref, all_est)
    print(f"offset applied to reference: {off:+.3f}s")
    print(f"{'inst':8} {'ref':>5} {'est':>5}  {'P':>5} {'R':>5} {'F1':>5}")
    for i in INSTRUMENTS:
        if len(ref[i]) == 0 and len(est[i]) == 0:
            continue
        f, p, r = mir_eval.onset.f_measure(ref[i] + off, est[i], window=0.05)
        print(f"{i:8} {len(ref[i]):5d} {len(est[i]):5d}  {p:5.2f} {r:5.2f} {f:5.2f}")


if __name__ == "__main__":
    main()
