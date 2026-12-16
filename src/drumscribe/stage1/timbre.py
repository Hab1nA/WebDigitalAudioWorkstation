"""Song-specific timbre selection by reference-driven resynthesis matching.

The transcribed MIDI of a part is rendered with each candidate GM instrument (FluidSynth) and the
rendered audio's spectral shape is compared against the real stem in active note frames. The program
whose render is closest to the stem's own tone is used for the preview and the Serum 2 embedded-SFZ
patch, so the choice is data-driven per song rather than a fixed GM default.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import librosa
import numpy as np

from . import notation, preview

# GM 0-based bass programs: 33 finger, 34 pick, 35 fretless, 36 slap 1, 37 slap 2.
BASS_CANDIDATES = [
    (33, "Electric Bass (finger)"),
    (34, "Electric Bass (pick)"),
    (35, "Fretless Bass"),
    (36, "Slap Bass 1"),
    (37, "Slap Bass 2"),
]
SR = 22050
HOP = 256


def _mel_shape(y: np.ndarray, sr: int = SR) -> tuple[np.ndarray, np.ndarray]:
    """Log-mel spectral shape (per-frame mean removed) and broadband energy per frame."""
    S = librosa.feature.melspectrogram(y=y.astype(np.float32), sr=sr, n_fft=1024, hop_length=HOP,
                                       n_mels=40, fmin=30.0, fmax=2200.0, power=2.0)
    shape = np.log1p(20.0 * S)
    shape = shape - shape.mean(axis=0, keepdims=True)
    return shape, S.sum(axis=0)


def _distance(shape_a: np.ndarray, shape_b: np.ndarray) -> float:
    na = np.linalg.norm(shape_a)
    nb = np.linalg.norm(shape_b)
    if na < 1e-9 or nb < 1e-9:
        return 1.0
    return float(1.0 - float(np.dot(shape_a, shape_b)) / (na * nb))


def select_program(notes: list[notation.MidiNote], stem_wav: Path, tempo_points: list[tuple[float, float]],
                   stem_duration: float, *, candidates: list[tuple[int, str]] | None = None,
                   song_start: float = 0.0, max_frames: int = 2500) -> dict | None:
    """Choose the GM program whose FluidSynth render best matches the real stem's spectral shape.

    `notes` are in the song's raw beat coordinates (same as the preview MIDI); preview sample 0 is
    raw beat 0 at audio time `song_start`, so candidate frames are aligned by `time + song_start`.
    Returns {"program", "name", "scores", "method"} or None when FluidSynth is unavailable.
    """
    if not notes or not preview.available():
        return None
    candidates = candidates or BASS_CANDIDATES
    try:
        y_stem, sr = librosa.load(str(stem_wav), sr=SR, mono=True)
    except Exception:
        return None
    shape_s, energy_s = _mel_shape(y_stem, sr)
    if shape_s.size == 0 or float(energy_s.max()) <= 1e-9:
        return None
    times_s = librosa.times_like(shape_s, sr=sr, hop_length=HOP)
    e_s95 = float(np.percentile(energy_s, 95))
    active_s = energy_s >= max(e_s95 * 0.06, float(np.percentile(energy_s, 60)) * 0.12)
    if not active_s.any():
        return None
    idx_s = np.where(active_s)[0]
    if len(idx_s) > max_frames:
        idx_s = idx_s[np.linspace(0, len(idx_s) - 1, max_frames).astype(int)]

    scores: dict[int, float] = {}
    names: dict[int, str] = {}
    duration = max(1.0, float(stem_duration) + 1.0)
    with tempfile.TemporaryDirectory(prefix="drumscribe-timbre-") as d:
        root = Path(d)
        for program, name in candidates:
            midi = root / f"cand_{program}.mid"
            wav = root / f"cand_{program}.wav"
            try:
                notation.write_midi(notes, midi, tempo_points, name=name, program=program, channel=0)
                if preview.render(midi, wav, duration) is None:
                    continue
                y_c, sr_c = librosa.load(str(wav), sr=SR, mono=True)
            except Exception:
                continue
            shape_c, energy_c = _mel_shape(y_c, sr_c)
            if shape_c.size == 0 or float(energy_c.max()) <= 1e-9:
                continue
            times_c = librosa.times_like(shape_c, sr=sr_c, hop_length=HOP) + float(song_start)
            e_c95 = float(np.percentile(energy_c, 95))
            # map each active stem frame to the nearest candidate frame (audio time coordinates)
            pos = np.searchsorted(times_c, times_s[idx_s])
            pos = np.clip(pos, 0, len(times_c) - 1)
            prev = np.clip(pos - 1, 0, len(times_c) - 1)
            choose_prev = np.abs(times_c[prev] - times_s[idx_s]) < np.abs(times_c[pos] - times_s[idx_s])
            pos = np.where(choose_prev, prev, pos)
            keep = energy_c[pos] >= max(e_c95 * 0.04, 1e-12)
            if int(keep.sum()) < 5:
                scores[program] = 2.0
                names[program] = name
                continue
            dists = [_distance(shape_s[:, i], shape_c[:, j]) for i, j in zip(idx_s[keep], pos[keep])]
            scores[program] = round(float(np.median(dists)), 5)
            names[program] = name
    valid = {p: s for p, s in scores.items() if s < 2.0}
    if not valid:
        return None
    best = min(valid, key=valid.get)
    ordered = sorted(valid.items(), key=lambda kv: kv[1])
    second = ordered[1][1] if len(ordered) > 1 else None
    return {"program": int(best), "name": names.get(best, str(best)),
            "scores": {str(p): s for p, s in sorted(valid.items(), key=lambda kv: kv[1])},
            "margin": round((second - valid[best]), 5) if second is not None else None,
            "method": "fluid-synth render-match (log-mel cosine)"}


def select_bass_program(notes: list[notation.MidiNote], bass_wav: Path, tempo,
                        stem_duration: float) -> dict | None:
    """Convenience wrapper for the bass part (raw-beat notes, tempo map, audio time 0 = beat0)."""
    try:
        song_start = float(tempo.beats[0]) if tempo.beats else 0.0
    except Exception:
        song_start = 0.0
    pts = tempo.exact_tempo_points() if hasattr(tempo, "exact_tempo_points") else tempo.tempo_points()
    return select_program(notes, bass_wav, pts, stem_duration,
                          candidates=BASS_CANDIDATES, song_start=song_start)
