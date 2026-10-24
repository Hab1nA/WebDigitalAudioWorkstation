"""Drum hit detection + classification via ADTOF (Frame RNN, PyTorch port)."""

from pathlib import Path

import numpy as np
import torch
from adtof_pytorch import (
    FRAME_RNN_THRESHOLDS,
    calculate_n_bins,
    create_frame_rnn_model,
    get_default_weights_path,
    load_audio_for_model,
    load_pytorch_weights,
)
from adtof_pytorch.post_processing import NotePeakPickingProcessor

from ...core.device import light_device
from .events import INSTRUMENTS, Hit

FPS = 100


def activations(audio_path: Path) -> np.ndarray:
    """Per-frame onset probabilities, shape [frames, 5] in INSTRUMENTS order."""
    model = create_frame_rnn_model(calculate_n_bins())
    dev = light_device()
    model = load_pytorch_weights(model, get_default_weights_path(), strict=False).eval().to(dev)
    x = load_audio_for_model(str(audio_path)).to(dev)
    with torch.no_grad():
        return model(x)[0].cpu().numpy()


def pick_hits(act: np.ndarray, thresholds=FRAME_RNN_THRESHOLDS) -> list[Hit]:
    hits = []
    for ci, inst in enumerate(INSTRUMENTS):
        picker = NotePeakPickingProcessor(threshold=thresholds[ci], fps=FPS)
        for t, _ in picker.process(act[:, ci]):
            p = float(act[int(round(t * FPS)), ci])
            hits.append(Hit(time=round(t, 3), inst=inst, velocity=int(np.clip(30 + 97 * p, 1, 127)), confidence=round(p, 3)))
    hits.sort(key=lambda h: (h.time, INSTRUMENTS.index(h.inst)))
    return hits
