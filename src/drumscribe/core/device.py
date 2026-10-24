"""Which torch device the models run on: one decision for all of them.

    DRUMSCRIBE_DEVICE=auto (default) | cuda | mps | cpu

auto: cuda if available, else mps, else cpu. Two kinds of model:

- separation (BS-RoFormer, MDX23C DrumSep, HTDemucs): minutes of work, on the chosen device
- light models (Beat This!, ADTOF): seconds; on cuda when that is the choice, otherwise on the CPU (they always ran
  on the CPU on Apple Silicon, and are not tried on MPS)

A device that was asked for but is not available falls back to the CPU with a warning.
"""

import os
import sys

import torch

CHOICES = ("auto", "cuda", "mps", "cpu")


def _available(dev: str) -> bool:
    if dev == "cuda":
        return torch.cuda.is_available()
    if dev == "mps":
        return torch.backends.mps.is_available()
    return dev == "cpu"


def requested() -> str:
    v = (os.environ.get("DRUMSCRIBE_DEVICE") or "auto").strip().lower()
    return v if v in CHOICES else "auto"


def device() -> str:
    """The device of the separation models."""
    req = requested()
    if req == "auto":
        return next(d for d in ("cuda", "mps", "cpu") if _available(d))
    if not _available(req):
        print(f"[warn] DRUMSCRIBE_DEVICE={req} 不可用，改用 cpu", file=sys.stderr, flush=True)
        return "cpu"
    return req


def light_device() -> str:
    """The device of the light models (Beat This!, ADTOF)."""
    return "cuda" if device() == "cuda" else "cpu"


def apply_to_separator(sep) -> None:
    """audio-separator picks its own device when constructed (cuda > mps > cpu) and has no option to choose: set ours
    when it differs (e.g. DRUMSCRIBE_DEVICE=cpu). Call before load_model()."""
    dev = device()
    if sep.torch_device.type == dev:
        return
    sep.torch_device = torch.device(dev)
    sep.torch_device_mps = torch.device("mps") if dev == "mps" else None
    if dev == "cpu":
        sep.onnx_execution_provider = ["CPUExecutionProvider"]
