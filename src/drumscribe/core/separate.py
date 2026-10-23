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
    """Write the drum stem of `audio_path` to `out_path` (wav), and the other stems into stems.<model>/ next to it.
    Skips if `out_path` exists (it is written last, so it marks a finished separation).

    `model_name` is a Demucs model name, or a UVR model filename (e.g. "BS-Roformer-SW.ckpt").
    """
    if out_path.exists():
        return out_path
    if model_name.endswith((".ckpt", ".onnx", ".pth")):
        return _separate_uvr(audio_path, out_path, model_name)
    return _separate_demucs(audio_path, out_path, model_name)


def _separate_demucs(audio_path: Path, out_path: Path, model_name: str) -> Path:
    import shutil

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
    sources = (sources * ref.std() + ref.mean()).cpu().numpy()
    # every stem, named like audio-separator's ("<song>_(bass)_<model>.wav"), in a folder renamed into place when
    # complete; the drum stem goes to out_path last
    stem_dir = out_path.parent / f"stems.{model_name}"
    tmp = stem_dir.with_name(stem_dir.name + ".part")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    for name, y in zip(model.sources, sources):
        if name != "drums":
            sf.write(tmp / f"{Path(audio_path).stem}_({name})_{model_name}.wav", y.T, sr, subtype="PCM_16")
    shutil.rmtree(stem_dir, ignore_errors=True)
    tmp.rename(stem_dir)
    part = out_path.with_name(out_path.name + ".part.wav")
    sf.write(part, sources[model.sources.index("drums")].T, sr, subtype="PCM_16")
    part.replace(out_path)
    return out_path
