"""Transcription: audio -> stems -> tempo map -> drums / bass / vocal / chords -> DAWproject.

See `docs/audio-to-daw-project.md`. The package is deliberately a pipeline (no viewer / edit log yet): it produces
the files a later Stage 2 can import into the web DAW.
"""

from .pipeline import Options, TranscribeResult, run

__all__ = ["Options", "TranscribeResult", "run"]
