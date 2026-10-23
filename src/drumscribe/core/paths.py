"""Where everything lives: one data root, so the server, the import jobs and the CLI find the same files whichever
directory they were started from.

The root is $DRUMSCRIBE_ROOT if set, else the project checkout this package runs from (an editable install), else the
current directory. Under it: work/ (one folder per song), data/ (trained models), benchmark/ (dev evaluation only).
"""

import os
from pathlib import Path


def _root() -> Path:
    env = os.environ.get("DRUMSCRIBE_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    checkout = Path(__file__).resolve().parents[3]  # src/drumscribe/core/paths.py
    if (checkout / "pyproject.toml").exists():
        return checkout
    return Path.cwd().resolve()


ROOT = _root()
WORK = ROOT / "work"
DATA = ROOT / "data"
BENCHMARK = ROOT / "benchmark"


def resolve(p: str | Path) -> Path:
    """A path stored in a song's files: relative ones (older songs: "dataset/songs/...") are relative to the root."""
    p = Path(p)
    return p if p.is_absolute() else ROOT / p
