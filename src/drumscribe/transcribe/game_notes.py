"""GAME 1.0.3 large ONNX singing transcription -> JSON notes.

Run in the isolated `.venv-bp` environment (onnxruntime CPU, numpy, soundfile; no torch/Lightning):

    .venv-bp/Scripts/python.exe src/drumscribe/transcribe/game_notes.py vocals.wav [model_dir]

GAME is split into encoder/segmenter/estimator ONNX modules. The D3PM segmenter needs eight sampling steps; we
process the vocal in overlapping 30 s chunks so the transformer attention stays tractable on CPU. Output is
`[[start_seconds, end_seconds, midi_pitch], ...]` on stdout.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import numpy as np
import onnxruntime as ort
import soundfile as sf

SR = 44100
CHUNK = 20.0
CONTEXT = 1.0
NSTEPS = 8
SEG_THRESHOLD = float(os.environ.get("DRUMSCRIBE_GAME_SEG_THRESHOLD", "0.3"))
EST_THRESHOLD = float(os.environ.get("DRUMSCRIBE_GAME_EST_THRESHOLD", "0.2"))


def _model_dir() -> Path:
    env = os.environ.get("DRUMSCRIBE_GAME_DIR")
    c = [Path(env)] if env else []
    c += [Path("work/tools/game_onnx/GAME-1.0.3-large-onnx"),
          Path(__file__).resolve().parents[3] / "work" / "tools" / "game_onnx" / "GAME-1.0.3-large-onnx"]
    for p in c:
        if (p / "encoder.onnx").exists() and (p / "segmenter.onnx").exists() and (p / "estimator.onnx").exists():
            return p
    raise FileNotFoundError("GAME ONNX model not found; set DRUMSCRIBE_GAME_DIR")


def _sessions(base: Path):
    so = ort.SessionOptions()
    so.intra_op_num_threads = 4
    so.inter_op_num_threads = 1
    prov = ["CPUExecutionProvider"]
    return tuple(ort.InferenceSession(str(base / f"{n}.onnx"), so, providers=prov)
                 for n in ("encoder", "segmenter", "estimator"))


def _infer(audio: np.ndarray, enc, seg, est) -> list[tuple[float, float, float]]:
    xs, xe, mt = enc.run(None, {"waveform": audio[None, :].astype(np.float32),
                                "duration": np.array([len(audio) / SR], np.float32)})
    n = xs.shape[1]
    known = np.zeros((1, n), bool)
    prev = known.copy()
    mask = mt.astype(bool)
    for i in range(NSTEPS):
        prev = seg.run(None, {
            "x_seg": xs, "language": np.array([2], np.int64),
            "known_boundaries": known, "prev_boundaries": prev,
            "t": np.array([i / NSTEPS], np.float32), "maskT": mask,
            "threshold": np.array(SEG_THRESHOLD, np.float32), "radius": np.array(2, np.int64),
        })[0].astype(bool)
    regions = np.cumsum(prev.astype(np.int64), axis=1) + 1
    max_n = int(regions.max())
    mask_n = (np.arange(max_n)[None, :] < regions.max(axis=1)[:, None]).astype(bool)
    presence, scores = est.run(None, {"x_est": xe, "boundaries": prev, "maskT": mask,
                                      "maskN": mask_n, "threshold": np.array(EST_THRESHOLD, np.float32)})
    counts = np.zeros(max_n, np.int64)
    np.add.at(counts, regions[0] - 1, 1)
    durations = counts * 0.01
    onsets = np.concatenate([[0], np.cumsum(durations)[:-1]])
    offsets = np.cumsum(durations)
    return [(float(a), float(b), float(p)) for a, b, p, ok in
            zip(onsets, offsets, scores[0], presence[0]) if ok and b > a]


def main() -> int:
    wav = Path(sys.argv[1])
    base = Path(sys.argv[2]) if len(sys.argv) > 2 else _model_dir()
    y, sr = sf.read(wav, dtype="float32")
    y = y.mean(1) if y.ndim > 1 else y
    if sr != SR:
        raise SystemExit(f"GAME needs {SR} Hz audio, got {sr}")
    enc, seg, est = _sessions(base)
    raw: list[tuple[float, float, float, bool, int]] = []
    start = 0.0
    total = len(y) / SR
    chunk_id = 0
    while start < total:
        a0 = max(0.0, start - CONTEXT)
        a1 = min(total, start + CHUNK + CONTEXT)
        chunk = y[int(a0 * SR):int(a1 * SR)]
        clip_end = a0 + len(chunk) / SR
        for a, b, p in _infer(chunk, enc, seg, est):
            ga, gb = a + a0, b + a0
            # A note touching the edge of this chunk can be truncated; the overlapping next/previous
            # chunk also emits it from its context region, and the deduplication below keeps the
            # complete version.
            clipped = ga <= a0 + 0.04 or gb >= clip_end - 0.04
            raw.append((ga, gb, float(p), clipped, chunk_id))
        start += CHUNK
        chunk_id += 1

    # Deduplicate notes that appear in the ±CONTEXT overlap of two chunks. Same-pitch notes that
    # overlap by more than half of the shorter duration are the same event; keep the complete (unclipped,
    # longer) instance. Consecutive repeated notes only touch, they do not overlap, so they stay separate.
    raw.sort(key=lambda x: (x[0], x[2]))
    merged: list[tuple[float, float, float, bool, int]] = []
    for ga, gb, p, clipped, ci in raw:
        if gb - ga <= 0.01:
            continue
        hit = None
        for i in range(len(merged) - 1, -1, -1):
            ma, mb, mp, mc, mci = merged[i]
            if ma < ga - 1.5:
                break
            ov = min(mb, gb) - max(ma, ga)
            # Same event from two overlapping chunks: strong overlap or near-identical onset across
            # chunks. Pitches may differ by a transient semitone/tritone between chunks; keeping both
            # would put two overlapping notes on a monophonic vocal track.
            if ov > 0.5 * min(mb - ma, gb - ga) or (ci != mci and abs(ma - ga) < 0.08):
                hit = i
                break
        if hit is None:
            merged.append((ga, gb, p, clipped, ci))
        else:
            ma, mb, mp, mc, mci = merged[hit]
            old_key = (not mc, mb - ma)
            new_key = (not clipped, gb - ga)
            if new_key > old_key:
                merged[hit] = (ga, gb, p, clipped, ci)

    dedup = sorted([n for n in merged if 0.0 <= n[0] < total], key=lambda x: x[0])
    notes = [(a, b, p) for a, b, p, _, _ in dedup]
    print(json.dumps([[round(a, 4), round(b, 4), round(p, 3)] for a, b, p in notes]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
