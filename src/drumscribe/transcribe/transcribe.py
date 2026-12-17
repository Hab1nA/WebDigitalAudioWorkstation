"""Transcription: cleaner synth transcription on top of Basic Pitch.

Basic Pitch is onset-heavy and over-detects sustained synth pads: fragments of the same note,
octave/harmonic ghosts, and notes held through the next onset. This module keeps Basic Pitch's
onsets/pitches, then:

1. merges same-pitch fragments unless an audio onset proves a re-articulation,
2. trims note ends by pitch-band energy decay,
3. extracts a monophonic top line (Viterbi over onset clusters) for dense layers,
4. snaps to a tempo grid.

The benchmark in `experiments/transcription/` measures these steps against known MIDI.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import librosa
import numpy as np

from .synthparts import SynthNote

HARMONICS = {12, 19, 24, 28, 31, 34, 36}


def basic_pitch_notes(wav: Path, *, onset: float = 0.7, frame: float = 0.4, min_ms: float = 60.0,
                      melodia: bool = True, fmin: float = 32.0, fmax: float = 4000.0) -> list[SynthNote]:
    from .pitch import find_basic_pitch_python

    py = find_basic_pitch_python()
    script = Path(__file__).with_name("bp_notes.py")
    if py is None or not script.exists():
        raise RuntimeError("Basic Pitch env not found (.venv-bp / DRUMSCRIBE_BP_PYTHON)")
    r = subprocess.run([str(py), str(script), str(wav), str(fmin), str(fmax), str(onset), str(frame),
                        str(min_ms), "1" if melodia else "0"], capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        raise RuntimeError(f"Basic Pitch failed: {r.stderr[-500:]}")
    line = next((x for x in reversed(r.stdout.splitlines()) if x.strip().startswith("[")), None)
    rows = json.loads(line) if line else []
    return [SynthNote(start=float(a), end=float(b), pitch=int(p), velocity=int(round(40 + 87 * float(amp))))
            for a, b, p, amp in rows]


def _array(notes) -> np.ndarray:
    if isinstance(notes, np.ndarray):
        return notes.copy()
    return np.array([[n.start, n.end, n.pitch, n.velocity] for n in notes], float) if notes else np.zeros((0, 4))


def merge_fragments(notes: np.ndarray, onsets: list[float], gap: float = 0.08, onset_guard: float = 0.05):
    notes = sorted([list(n) for n in notes], key=lambda x: (x[0], x[2]))
    out = []
    for n in notes:
        target = None
        for m in reversed(out):
            if int(m[2]) == int(n[2]) and m[1] >= n[0] - gap:
                target = m
                break
        new_onset = n[0] > (target[0] + 0.08 if target else 1e9) and any(abs(n[0] - o) <= onset_guard for o in onsets)
        if target is not None and not new_onset:
            target[1] = max(target[1], n[1])
            target[3] = max(target[3], n[3])
        else:
            out.append(n)
    return np.array(out) if out else np.zeros((0, 4))


def remove_ghosts(notes: np.ndarray, amp_ratio: float = 0.85, same_onset_ratio: float = 0.95,
                  onset_win: float = 0.08):
    notes = sorted([list(n) for n in notes], key=lambda x: (x[0], x[2]))
    keep = []
    for n in notes:
        drop = False
        for m in notes:
            if m is n or int(n[2]) - int(m[2]) not in HARMONICS:
                continue
            if not (m[0] <= n[0] + onset_win and m[1] >= n[0] + 0.01) or m[3] <= 0:
                continue
            same = abs(n[0] - m[0]) <= 0.06
            if n[3] / m[3] < (same_onset_ratio if same else amp_ratio):
                drop = True
                break
        if not drop:
            keep.append(n)
    return np.array(keep) if keep else np.zeros((0, 4))


def filter_notes(notes: np.ndarray, min_dur: float = 0.06, min_amp: float = 0.10):
    if len(notes) == 0:
        return notes
    dur = notes[:, 1] - notes[:, 0]
    return notes[(dur >= min_dur) & (notes[:, 3] >= min_amp)]


def trim_same_pitch(notes: np.ndarray):
    notes = sorted([list(n) for n in notes], key=lambda x: (x[0], x[2]))
    for i, n in enumerate(notes):
        for m in notes[i + 1:]:
            if int(m[2]) == int(n[2]) and m[0] < n[1] - 1e-4:
                n[1] = max(n[0] + 0.03, m[0])
            elif int(m[2]) == int(n[2]) and m[0] >= n[1]:
                break
    return np.array(notes) if notes else np.zeros((0, 4))


def _onsets(wav: Path) -> list[float]:
    y, sr = librosa.load(str(wav), sr=22050, mono=True)
    return sorted(float(x) for x in librosa.onset.onset_detect(y=y, sr=sr, hop_length=256, units="time"))


def trim_energy(notes: np.ndarray, wav: Path, rel_db: float = -12.0, tail: float = 0.02):
    if len(notes) == 0:
        return notes
    y, sr = librosa.load(str(wav), sr=22050, mono=True)
    S = np.abs(librosa.stft(y, n_fft=2048, hop_length=256))
    f = librosa.fft_frequencies(sr=sr, n_fft=2048)
    times = librosa.frames_to_time(np.arange(S.shape[1]), sr=sr, hop_length=256)
    out = []
    for n in notes:
        f0 = librosa.midi_to_hz(n[2])
        sel = (f >= f0 * 0.97) & (f <= f0 * 1.03)
        if not sel.any():
            out.append(list(n))
            continue
        e = S[sel].max(0)
        a = int(np.argmin(np.abs(times - n[0])))
        b = int(np.argmin(np.abs(times - n[1])))
        if b <= a + 2:
            out.append(list(n))
            continue
        body = float(np.percentile(e[a:b], 75)) + 1e-9
        idx = np.where(e[a:b] >= body * 10 ** (rel_db / 20.0))[0]
        if len(idx) == 0:
            out.append(list(n))
            continue
        m = list(n)
        m[1] = max(n[0] + 0.04, min(n[1], times[a + int(idx[-1])] + tail))
        out.append(m)
    return np.array(out) if out else np.zeros((0, 4))


def clean_polyphonic(notes, wav: Path, *, ghosts: bool = False, amp_ratio: float = 0.85,
                     same_onset_ratio: float = 0.95, min_dur: float = 0.06, min_amp: float = 0.10,
                     rel_db: float = -12.0) -> np.ndarray:
    out = _array(notes)
    if len(out) == 0:
        return out
    out = merge_fragments(out, _onsets(wav), gap=0.08, onset_guard=0.05)
    if ghosts:
        out = remove_ghosts(out, amp_ratio=amp_ratio, same_onset_ratio=same_onset_ratio)
    out = trim_same_pitch(out)
    out = filter_notes(out, min_dur=min_dur, min_amp=min_amp)
    out = trim_energy(out, wav, rel_db=rel_db)
    return out


def melody_viterbi(notes: np.ndarray, *, cluster_tol: float = 0.07, lam: float = 0.06,
                   amp_floor: float = 0.08) -> np.ndarray:
    if len(notes) == 0:
        return notes
    notes = sorted([list(n) for n in notes], key=lambda x: x[0])
    clusters = []
    for n in notes:
        if not clusters or n[0] - clusters[-1][0][0] > cluster_tol:
            clusters.append([n])
        else:
            clusters[-1].append(n)
    cands = []
    for cl in clusters:
        best = {}
        for n in cl:
            p = int(n[2])
            if n[3] >= amp_floor and (p not in best or n[3] > best[p][3]):
                best[p] = n
        if best:
            cands.append(list(best.values()))
    if not cands:
        return np.zeros((0, 4))
    dp, back = [], []
    for t, cl in enumerate(cands):
        scores, backs = [], []
        for n in cl:
            em = float(np.log(max(n[3], 1e-3)))
            if t == 0:
                scores.append(em)
                backs.append(-1)
            else:
                best_s, best_j = -1e9, 0
                for j, prev in enumerate(cands[t - 1]):
                    s = dp[t - 1][j] - lam * abs(int(n[2]) - int(prev[2]))
                    if s > best_s:
                        best_s, best_j = s, j
                scores.append(em + best_s)
                backs.append(best_j)
        dp.append(scores)
        back.append(backs)
    j = int(np.argmax(dp[-1]))
    path = [j]
    for t in range(len(cands) - 1, 0, -1):
        j = back[t][j]
        path.append(j)
    path = path[::-1]
    out = []
    for t, j in enumerate(path):
        n = list(cands[t][j])
        if t + 1 < len(path):
            n[1] = min(max(n[1], n[0] + 0.03), cands[t + 1][path[t + 1]][0])
        out.append(n)
    merged = []
    for n in out:
        if merged and int(merged[-1][2]) == int(n[2]) and n[0] - merged[-1][1] <= 0.06:
            merged[-1][1] = max(merged[-1][1], n[1])
            merged[-1][3] = max(merged[-1][3], n[3])
        else:
            merged.append(n)
    merged = [n for n in merged if n[1] - n[0] >= 0.05]
    return np.array(merged) if merged else np.zeros((0, 4))


def regularize_melody(notes: np.ndarray, grid: float = 0.125, min_ioi: float | None = None,
                      quantize: bool = True) -> np.ndarray:
    if len(notes) == 0:
        return notes
    notes = sorted([list(n) for n in notes], key=lambda x: x[0])
    if min_ioi is None:
        med = float(np.median([n[1] - n[0] for n in notes]))
        min_ioi = float(np.clip(0.55 * med, 0.07, 0.34))
    kept = []
    for n in notes:
        if kept and n[0] - kept[-1][0] < min_ioi:
            if n[3] > kept[-1][3] * 1.15:
                kept[-1] = n
            continue
        kept.append(n)
    for i, n in enumerate(kept):
        if i + 1 < len(kept):
            n[1] = min(max(n[1], n[0] + 0.03), kept[i + 1][0])
    if quantize and grid > 0:
        for n in kept:
            n[0] = round(n[0] / grid) * grid
            n[1] = max(n[0] + grid, round(n[1] / grid) * grid)
        merged = []
        for n in kept:
            if merged and int(merged[-1][2]) == int(n[2]) and n[0] - merged[-1][1] <= 1e-6:
                merged[-1][1] = max(merged[-1][1], n[1])
            else:
                merged.append(n)
        kept = merged
    return np.array(kept) if kept else np.zeros((0, 4))


def melody_line(notes, wav: Path, *, grid: float = 0.125, min_ioi: float | None = None,
                lam: float = 0.06) -> np.ndarray:
    arr = _array(notes)
    if len(arr) == 0:
        return arr
    return regularize_melody(melody_viterbi(arr, lam=lam), grid=grid, min_ioi=min_ioi)
