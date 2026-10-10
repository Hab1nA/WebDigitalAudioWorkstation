"""Beat / downbeat tracking via Beat This!."""

from pathlib import Path

from beat_this.inference import File2Beats


def track_beats(audio_path: Path) -> tuple[list[float], list[float]]:
    f2b = File2Beats(checkpoint_path="final0", device="cpu", dbn=False)
    beats, downbeats = f2b(str(audio_path))
    return [float(b) for b in beats], [float(d) for d in downbeats]
