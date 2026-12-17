"""Print Basic Pitch note onsets as JSON. Runs in the isolated `.venv-bp` environment.

Usage: `.venv-bp/Scripts/python.exe src/drumscribe/transcribe/bp_onsets.py <audio> [fmin] [fmax]`
The model is Apache-2.0, 230 KB, and ONNX-only; it needs no TensorFlow. Basic Pitch is used only as an onset
candidate generator — its note pitches are not trusted, SwiftF0 remains the pitch track.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path


def main() -> int:
    audio = Path(sys.argv[1])
    fmin = float(sys.argv[2]) if len(sys.argv) > 2 else 28.0
    fmax = float(sys.argv[3]) if len(sys.argv) > 3 else 400.0
    from basic_pitch.inference import predict  # noqa: PLC0415

    with contextlib.redirect_stdout(io.StringIO()):
        _output, _midi, notes = predict(audio, minimum_frequency=fmin, maximum_frequency=fmax)
    out = [[round(float(n[0]), 6), int(n[2])] for n in notes]
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
