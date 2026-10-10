"""Drum stem separation via Demucs."""

from pathlib import Path

import numpy as np
import soundfile as sf
import torch
from demucs.apply import apply_model
from demucs.pretrained import get_model


def _device() -> str:
    if torch.backends.mps.is_available():
        return "mps"
    return "cuda" if torch.cuda.is_available() else "cpu"


def separate_drums(audio_path: Path, out_path: Path, model_name: str = "htdemucs") -> Path:
    """Write the drum stem of `audio_path` to `out_path` (wav). Skips if it exists."""
    if out_path.exists():
        return out_path
    model = get_model(model_name)
    model.eval()
    audio, sr = sf.read(audio_path, dtype="float32", always_2d=True)
    if sr != model.samplerate:
        import librosa

        audio = librosa.resample(audio.T, orig_sr=sr, target_sr=model.samplerate).T
        sr = model.samplerate
    if audio.shape[1] == 1:
        audio = np.repeat(audio, 2, axis=1)
    wav = torch.from_numpy(audio.T.copy())
    ref = wav.mean(0)
    wav = (wav - ref.mean()) / ref.std()
    with torch.no_grad():
        sources = apply_model(model, wav[None], device=_device(), split=True, overlap=0.25, progress=True)[0]
    sources = sources * ref.std() + ref.mean()
    drums = sources[model.sources.index("drums")].cpu().numpy().T
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(out_path, drums, sr)
    return out_path
