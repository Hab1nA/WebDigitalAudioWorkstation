"""Drum stem separation: Demucs, or any UVR-community model (e.g. BS-RoFormer) via audio-separator."""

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


MODEL_DIR = Path.home() / ".cache" / "audio-separator"


def _separate_uvr(audio_path: Path, out_path: Path, model_file: str) -> Path:
    from audio_separator.separator import Separator

    # Keep all stems next to the output (multi-stem models ignore output_single_stem).
    stem_dir = out_path.parent / f"stems.{Path(model_file).stem}"
    sep = Separator(output_dir=str(stem_dir), model_file_dir=str(MODEL_DIR), output_format="WAV", output_single_stem="drums")
    sep.load_model(model_filename=model_file)
    files = [stem_dir / Path(f).name for f in sep.separate(str(audio_path))]
    (drums,) = [f for f in files if "drums" in f.name.lower() and "no drums" not in f.name.lower()]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    drums.replace(out_path)
    return out_path


def separate_drums(audio_path: Path, out_path: Path, model_name: str = "htdemucs") -> Path:
    """Write the drum stem of `audio_path` to `out_path` (wav). Skips if it exists.

    `model_name` is a Demucs model name, or a UVR model filename (e.g. "BS-Roformer-SW.ckpt").
    """
    if out_path.exists():
        return out_path
    if model_name.endswith((".ckpt", ".onnx", ".pth")):
        return _separate_uvr(audio_path, out_path, model_name)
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
