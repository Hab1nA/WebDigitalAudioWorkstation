"""Note/frame metrics for the transcription benchmark."""
from __future__ import annotations
import json
from pathlib import Path
import numpy as np


def load_notes(path: Path):
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    if not d:
        return np.zeros((0, 4))
    if isinstance(d[0], dict):
        return np.array([[x["start"], x["end"], x["pitch"], x.get("velocity", 90)] for x in d], float)
    return np.array(d, float)


def match(pred: np.ndarray, gt: np.ndarray, onset_tol=0.08, offset_tol=0.12):
    """One-to-one note match: same pitch, onset within 80 ms, offset within max(120 ms, 50% duration)."""
    pairs = []
    for i, p in enumerate(pred):
        for j, g in enumerate(gt):
            if int(p[2]) != int(g[2]):
                continue
            do = abs(p[0] - g[0])
            if do > onset_tol:
                continue
            dd = abs((p[1] - p[0]) - (g[1] - g[0]))
            if dd > max(offset_tol, 0.5 * (g[1] - g[0])):
                continue
            pairs.append((do + 0.3 * dd, i, j))
    pairs.sort()
    up, ug, tp = set(), set(), 0
    for _, i, j in pairs:
        if i in up or j in ug:
            continue
        up.add(i)
        ug.add(j)
        tp += 1
    prec = tp / len(pred) if len(pred) else 0.0
    rec = tp / len(gt) if len(gt) else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    onset = sorted((abs(p[0] - g[0]), i, j) for i, p in enumerate(pred) for j, g in enumerate(gt)
                   if int(p[2]) == int(g[2]) and abs(p[0] - g[0]) <= onset_tol)
    up, ug, otp = set(), set(), 0
    for _, i, j in onset:
        if i in up or j in ug:
            continue
        up.add(i)
        ug.add(j)
        otp += 1
    op = otp / len(pred) if len(pred) else 0.0
    orr = otp / len(gt) if len(gt) else 0.0
    of1 = 2 * op * orr / (op + orr) if op + orr else 0.0
    return {"note_p": round(prec, 3), "note_r": round(rec, 3), "note_f1": round(f1, 3),
            "onset_f1": round(of1, 3), "pred_n": len(pred), "gt_n": len(gt)}


def frame_f1(pred: np.ndarray, gt: np.ndarray, duration: float, step=0.01):
    F = int(np.ceil(duration / step))
    P = np.zeros((F, 128), bool)
    G = np.zeros((F, 128), bool)
    for n in pred:
        a, b = max(0, int(round(n[0] / step))), min(F, int(round(n[1] / step)))
        p = int(n[2])
        if 0 <= p < 128 and b > a:
            P[a:b, p] = True
    for n in gt:
        a, b = max(0, int(round(n[0] / step))), min(F, int(round(n[1] / step)))
        p = int(n[2])
        if 0 <= p < 128 and b > a:
            G[a:b, p] = True
    tp = int((P & G).sum())
    fp = int((P & ~G).sum())
    fn = int((~P & G).sum())
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return {"frame_p": round(p, 3), "frame_r": round(r, 3), "frame_f1": round(f, 3)}
