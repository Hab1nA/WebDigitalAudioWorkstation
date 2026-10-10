"""Split a drum stem into kit-piece sub-stems (kick/snare/toms/hh/ride/crash) with MDX23C-DrumSep."""

from pathlib import Path

import librosa
import numpy as np

from .separate import MODEL_DIR

MODEL = "MDX23C-DrumSep-aufr33-jarredou.ckpt"
STEMS = ["kick", "snare", "toms", "hh", "ride", "crash"]


def split_drums(drum_stem: Path, out_dir: Path) -> dict[str, Path]:
    """Write the 6 sub-stems into `out_dir` (cached) and return their paths."""
    found = {s: [p for p in out_dir.glob("*.wav") if f"({s})" in p.name.lower()] for s in STEMS}
    if not all(found.values()):
        from audio_separator.separator import Separator

        sep = Separator(output_dir=str(out_dir), model_file_dir=str(MODEL_DIR), output_format="WAV")
        sep.load_model(model_filename=MODEL)
        sep.separate(str(drum_stem))
        found = {s: [p for p in out_dir.glob("*.wav") if f"({s})" in p.name.lower()] for s in STEMS}
    return {s: ps[0] for s, ps in found.items()}


def load_substems(paths: dict[str, Path], sr: int) -> dict[str, np.ndarray]:
    return {s: librosa.load(p, sr=sr, mono=True)[0] for s, p in paths.items()}
