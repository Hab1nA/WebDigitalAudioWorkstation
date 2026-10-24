"""Split a drum stem into kit-piece sub-stems (kick/snare/toms/hh/ride/crash) with MDX23C-DrumSep."""

import shutil
from pathlib import Path

import librosa
import numpy as np

from ...core.device import apply_to_separator
from ...core.separate import MODEL_DIR

MODEL = "MDX23C-DrumSep-aufr33-jarredou.ckpt"
STEMS = ["kick", "snare", "toms", "hh", "ride", "crash"]


def split_drums(drum_stem: Path, out_dir: Path, force: bool = False) -> dict[str, Path]:
    """Write the 6 sub-stems into `out_dir` (cached) and return their paths.

    The separator writes into a temporary folder that is renamed into place when all six are done, so a run that was
    interrupted (cancelled import, server restart) never leaves half-written files that look finished."""
    found = {s: [p for p in out_dir.glob("*.wav") if f"({s})" in p.name.lower()] for s in STEMS}
    if force or not all(found.values()):
        from audio_separator.separator import Separator

        tmp = out_dir.with_name(out_dir.name + ".part")
        shutil.rmtree(tmp, ignore_errors=True)
        sep = Separator(output_dir=str(tmp), model_file_dir=str(MODEL_DIR), output_format="WAV")
        apply_to_separator(sep)
        sep.load_model(model_filename=MODEL)
        sep.separate(str(drum_stem))
        if out_dir.exists():
            shutil.rmtree(out_dir)  # incomplete leftovers of an older run
        tmp.rename(out_dir)
        found = {s: [p for p in out_dir.glob("*.wav") if f"({s})" in p.name.lower()] for s in STEMS}
    return {s: ps[0] for s, ps in found.items()}


def load_substems(paths: dict[str, Path], sr: int) -> dict[str, np.ndarray]:
    return {s: librosa.load(p, sr=sr, mono=True)[0] for s, p in paths.items()}
