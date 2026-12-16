"""Song-specific real bass one-shot samples extracted from the isolated bass stem.

The Serum 2 bass patch already carries one sample per played pitch, but those samples used to be
rendered through FluidSynth with a generic GM bass program (chosen by render matching). Cutting each
pitch's best sustained note directly from the song's own bass stem (a real bass, not a synth patch)
makes the MIDI-track bass timbre match the original recording much more closely: a bass-stem-sample
resynthesis matches the stem at ~0.85-0.995 log-mel shape similarity vs ~0.75-0.97 for the GM render.

The bass is monophonic, so a note is cut from its onset to just before the next onset, trimmed to its
attack, peak-normalised (0.85, same as the GM/drum samples) and written as a stereo WAV; the existing
Serum patch builder pools these with GM-rendered fallback samples for any pitch that has no usable
note and computes SFZ loop points with `synthparts._loop_points`. The audible preview track remains
the FluidSynth GM render; the MIDI track's Serum patch uses the song's real bass samples.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np


def _load(path: Path) -> tuple[np.ndarray, int]:
    try:
        import soundfile as sf

        y, sr = sf.read(str(path), dtype="float32", always_2d=True)
        return y, int(sr)
    except Exception:
        import librosa

        y, sr = librosa.load(str(path), sr=None, mono=False)
        if y.ndim == 1:
            y = y[:, None]
        else:
            y = y.T
        return np.ascontiguousarray(y, dtype=np.float32), int(sr)


def _beat_time(beats: list[float] | None, b: float) -> float:
    if not beats:
        raise ValueError("no tempo beats for bass extraction")
    arr = np.asarray(beats, dtype=float)
    if len(arr) == 0:
        raise ValueError("empty tempo beats")
    if len(arr) == 1:
        return float(arr[0] + b * 0.5)
    i = int(np.floor(b))
    f = b - i
    if i < 0:
        return float(arr[0] + b * (arr[1] - arr[0]))
    if i >= len(arr) - 1:
        return float(arr[-1] + (b - (len(arr) - 1)) * (arr[-1] - arr[-2]))
    return float(arr[i] + f * (arr[i + 1] - arr[i]))


def _trim_attack_tail(seg: np.ndarray, sr: int, peak: float) -> np.ndarray:
    mono = np.max(np.abs(seg), axis=1)
    nz = np.where(mono > peak * 0.01)[0]
    if len(nz):
        a = max(0, int(nz[0] - 0.004 * sr))
        b = min(len(seg), int(nz[-1] + 0.02 * sr))
        if b > a:
            seg = seg[a:b]
    return seg


def _harmonic_profile(seg: np.ndarray, sr: int, pitch: int, n_harm: int = 16) -> np.ndarray | None:
    """Normalised energy at harmonics k*f0 (k=1..n_harm) from the sustain part of a note segment."""
    mono = seg.mean(axis=1) if seg.ndim > 1 else seg
    n = len(mono)
    if n < 256:
        return None
    a = n // 5
    b = min(n, a + int(0.35 * sr))
    x = mono[a:b].astype(np.float64)
    if len(x) < 256:
        x = mono.astype(np.float64)
    if len(x) < 64:
        return None
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    df = sr / max(1, len(x))
    f0 = 440.0 * 2.0 ** ((int(pitch) - 69) / 12.0)
    prof = []
    for k in range(1, n_harm + 1):
        fc = k * f0
        if fc >= sr / 2.0:
            prof.append(0.0)
            continue
        lo = max(0, int((fc * 0.97) / df))
        hi = min(len(spec), int((fc * 1.03) / df) + 1)
        prof.append(float(spec[lo:hi].max()) if hi > lo else 0.0)
    arr = np.asarray(prof, dtype=float)
    total = float(arr.sum())
    return arr / total if total > 1e-12 else None


def extract_bass_kit(notes: list[dict], bass_wav: Path, out_dir: Path, *,
                     tempo_beats: list[float] | None = None, min_seconds: float = 0.12,
                     max_seconds: float = 2.0, min_peak: float = 1e-4) -> dict[int, dict]:
    """Cut one real bass sample per played pitch from `bass_wav`; returns {pitch: metadata}.

    For each pitch the candidate whose 16-harmonic profile is closest to the pitch's median profile
    is chosen (representative timbre rather than merely the longest note), preferring high-confidence
    detected notes over coverage-fill notes. Candidates whose labelled pitch has essentially no odd
    harmonics (actual pitch an octave higher than the sheet label) are rejected; missing pitches fall
    back to the GM bass render in the Serum patch.
    """
    if not notes or not Path(bass_wav).exists():
        return {}
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    y, sr = _load(Path(bass_wav))
    if y.ndim == 1:
        y = y[:, None]
    if len(y) == 0 or sr <= 0:
        return {}
    times: list[tuple[float, float, int, float]] = []
    for n in notes:
        try:
            p = int(n["pitch"])
            if not 0 <= p <= 127:
                continue
            try:
                conf = float(n.get("confidence", 1.0))
            except Exception:
                conf = 1.0
            if not np.isfinite(conf):
                conf = 1.0
            if n.get("start") is not None:
                t0 = float(n["start"])
                t1 = float(n.get("end", t0 + 0.2))
            else:
                t0 = _beat_time(tempo_beats, float(n["start_beat"]))
                t1 = _beat_time(tempo_beats, float(n["start_beat"]) + float(n["duration_beats"]))
            if np.isfinite(t0) and np.isfinite(t1):
                times.append((max(0.0, t0), max(t0, t1), p, conf))
        except Exception:
            continue
    if not times:
        return {}
    times.sort()
    candidates: dict[int, list[dict]] = {}
    for idx, (t0, t1, pitch, conf) in enumerate(times):
        nxt = times[idx + 1][0] if idx + 1 < len(times) else t1 + 1.0
        avail = min(max_seconds, max(0.0, nxt - t0 - 0.008))
        if avail < min_seconds:
            continue
        a = max(0, int(round((t0 - 0.012) * sr)))
        b = min(len(y), int(round((t0 + avail) * sr)))
        if b - a < int(min_seconds * 0.8 * sr):
            continue
        seg = y[a:b].copy()
        peak = float(np.max(np.abs(seg))) if len(seg) else 0.0
        if peak < min_peak:
            continue
        seg = _trim_attack_tail(seg, sr, peak)
        if len(seg) < int(min_seconds * 0.7 * sr):
            continue
        candidates.setdefault(pitch, []).append(
            {"seg": seg, "t0": t0, "conf": conf, "seconds": len(seg) / sr})
    chosen: dict[int, dict] = {}
    for pitch, cands in sorted(candidates.items()):
        valid = []
        for c in cands:
            prof = _harmonic_profile(c["seg"], sr, pitch)
            if prof is None:
                continue
            odd = float(prof[0::2].sum())
            even = float(prof[1::2].sum())
            if odd / (odd + even + 1e-12) < 0.02:
                continue  # almost no energy at odd harmonics of the labelled f0: octave-up mislabel
            c["prof"] = prof
            valid.append(c)
        if not valid:
            continue
        # Prefer detected notes (confidence >= .5) over 0.35-confidence coverage fill when available.
        pool = [c for c in valid if c["conf"] >= 0.5] or valid
        med = np.median(np.stack([c["prof"] for c in pool]), axis=0)
        for c in pool:
            c["dist"] = float(np.linalg.norm(c["prof"] - med))
        best = min(pool, key=lambda c: (c["dist"] - 0.02 * min(1.0, c["seconds"] / 0.6)
                                        - 0.01 * min(1.5, c["conf"])))
        chosen[pitch] = best
    result: dict[int, dict] = {}
    for pitch, v in sorted(chosen.items()):
        seg = v["seg"]
        pk = float(np.max(np.abs(seg))) if len(seg) else 0.0
        if pk <= 1e-9:
            continue
        seg = (seg * (0.85 / pk)).astype(np.float32)
        fade_in = min(len(seg) // 10, max(1, int(0.002 * sr)))
        fade_out = min(len(seg) // 5, max(1, int(0.008 * sr)))
        if fade_in > 1:
            seg[:fade_in] *= np.linspace(0.0, 1.0, fade_in, dtype=np.float32)[:, None]
        if fade_out > 1:
            seg[-fade_out:] *= np.linspace(1.0, 0.0, fade_out, dtype=np.float32)[:, None]
        dst = out_dir / f"bass_kit_p{int(pitch):03d}.wav"
        import soundfile as sf

        sf.write(dst, np.clip(seg, -1.0, 1.0), sr, subtype="PCM_16")
        result[int(pitch)] = {
            "path": str(dst), "pitch": int(pitch), "source": "bass-stem",
            "seconds": round(len(seg) / sr, 3), "onset_time": round(float(v["t0"]), 3),
            "sample_conf": round(float(v["conf"]), 2),
        }
    return result
