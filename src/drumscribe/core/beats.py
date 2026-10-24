"""Beat / downbeat tracking via Beat This!."""

from pathlib import Path

from beat_this.inference import File2Beats

from .device import light_device


def track_beats(audio_path: Path, checkpoint: str = "final0") -> tuple[list[float], list[float]]:
    """Beats and downbeats (seconds). checkpoint: "final0" (default) or another released one, e.g. "final2"; looked up
    as ~/.cache/torch/hub/checkpoints/beat_this-<name>.ckpt, downloaded there if missing."""
    f2b = File2Beats(checkpoint_path=checkpoint, device=light_device(), dbn=False)
    beats, downbeats = f2b(str(audio_path))
    return [float(b) for b in beats], [float(d) for d in downbeats]
