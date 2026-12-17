"""Print Basic Pitch notes as JSON. Runs in the isolated `.venv-bp` environment.

Usage: `.venv-bp/Scripts/python.exe src/drumscribe/transcribe/bp_notes.py <audio> [fmin] [fmax]
       [onset_threshold] [frame_threshold] [min_note_ms] [melodia 0|1]`
Each row is [start_s, end_s, midi_pitch, amplitude 0..1]. Unlike `bp_onsets.py`, the pitches are used here:
a synth stem is often polyphonic, and Basic Pitch is the only polyphonic transcriber already installed.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path


def main() -> int:
    audio = Path(sys.argv[1])
    fmin = float(sys.argv[2]) if len(sys.argv) > 2 else 32.0
    fmax = float(sys.argv[3]) if len(sys.argv) > 3 else 4000.0
    onset = float(sys.argv[4]) if len(sys.argv) > 4 else 0.5
    frame = float(sys.argv[5]) if len(sys.argv) > 5 else 0.3
    min_ms = float(sys.argv[6]) if len(sys.argv) > 6 else 127.7
    melodia = (sys.argv[7] not in ("0", "false", "False")) if len(sys.argv) > 7 else True
    from basic_pitch.inference import predict  # noqa: PLC0415

    with contextlib.redirect_stdout(io.StringIO()):
        _output, _midi, notes = predict(
            audio, minimum_frequency=fmin, maximum_frequency=fmax,
            onset_threshold=onset, frame_threshold=frame, minimum_note_length=min_ms,
            melodia_trick=melodia)
    out = [[round(float(n[0]), 6), round(float(n[1]), 6), int(n[2]), round(float(n[3]), 4)] for n in notes]
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
