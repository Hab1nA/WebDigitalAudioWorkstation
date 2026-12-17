"""Objective audio-file telemetry and WAV slice export.

File-level measurements only (loudness, clipping, stereo image, spectral balance, per-segment level); musical
evidence about notes lives in the transcription critic.  Used by the workbench inspect/audition API and by the
transcription audit to reject silent or clipped previews.  numpy + soundfile only; other formats go through
`core.audiofile`'s ffmpeg fallback.
"""
from __future__ import annotations

import math
import os
import uuid
from pathlib import Path

import numpy as np

from . import audiofile

SPECTRUM_BANDS = (
    ("sub_20_60hz", 20.0, 60.0),
    ("bass_60_250hz", 60.0, 250.0),
    ("low_mid_250_500hz", 250.0, 500.0),
    ("mid_500_2000hz", 500.0, 2000.0),
    ("high_mid_2000_6000hz", 2000.0, 6000.0),
    ("high_6000_20000hz", 6000.0, 20000.0),
)
N_FFT = 4096
HOP = N_FFT // 2
BLOCK = 65536
AUDIBLE = 1e-3  # -60 dBFS


def _dbfs(value: float) -> float | None:
    return round(20.0 * math.log10(value), 3) if value > 1e-12 else None


def _number(value, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _frames(path: Path) -> tuple[int, int, int] | tuple[int, int, int, np.ndarray]:
    """(sample_rate, channels, frames[, full_array]) for soundfile formats or the audiofile fallback."""
    if path.suffix.lower() in audiofile.SNDFILE:
        import soundfile as sf
        info = sf.info(str(path))
        return int(info.samplerate), int(info.channels), int(info.frames)
    y, sr = audiofile.read(path, dtype="float32", always_2d=True)
    return int(sr), int(y.shape[1]), int(y.shape[0]), y


def _range(path: Path, start_seconds, end_seconds, sr: int, total_frames: int) -> tuple[int, int]:
    start = 0.0 if start_seconds is None else _number(start_seconds, "start_seconds")
    end = total_frames / sr if end_seconds is None else _number(end_seconds, "end_seconds")
    if start < 0:
        raise ValueError("start_seconds must be >= 0")
    if end <= start:
        raise ValueError("end_seconds must be greater than start_seconds")
    s_frame = max(0, round(start * sr))
    e_frame = min(total_frames, round(end * sr))
    if s_frame >= e_frame:
        raise ValueError("empty audio range")
    return s_frame, e_frame


def _blocks(path: Path, s_frame: int, e_frame: int, full: np.ndarray | None):
    if full is not None:
        view = full[s_frame:e_frame]
        for i in range(0, len(view), BLOCK):
            yield view[i:i + BLOCK]
        return
    import soundfile as sf
    with sf.SoundFile(str(path)) as f:
        f.seek(s_frame)
        remaining = e_frame - s_frame
        while remaining > 0:
            block = f.read(min(BLOCK, remaining), dtype="float32", always_2d=True)
            n = block.shape[0]
            if n == 0:
                break
            remaining -= n
            yield block


def inspect_audio(path: Path, *, start_seconds: float | None = None, end_seconds: float | None = None,
                  segment_seconds: float = 1.0, max_segments: int = 120) -> dict:
    """Measure a full file or a seconds slice without loading the whole file into memory."""
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"audio file not found: {path}")
    if segment_seconds is not None:
        segment_seconds = _number(segment_seconds, "segment_seconds")
        if segment_seconds < 0:
            raise ValueError("segment_seconds must be >= 0")
    if isinstance(max_segments, bool) or not isinstance(max_segments, int) or max_segments < 0:
        raise ValueError("max_segments must be a non-negative integer")

    loaded = _frames(path)
    sr, ch, total_frames = loaded[0], loaded[1], loaded[2]
    full = loaded[3] if len(loaded) > 3 else None
    if total_frames <= 0 or sr <= 0 or ch <= 0:
        raise ValueError("empty audio file")
    s_frame, e_frame = _range(path, start_seconds, end_seconds, sr, total_frames)
    frames = e_frame - s_frame

    peak = 0.0
    sum_sq = 0.0
    clipped = 0
    ch_sum_sq = np.zeros(ch, dtype=np.float64)
    lr_dot = mid_sq = side_sq = 0.0
    first_audible = last_audible = None
    psd_acc = np.zeros(N_FFT // 2 + 1, dtype=np.float64)
    psd_frames = 0
    fft_tail = np.zeros(0, dtype=np.float64)
    window = np.hanning(N_FFT).astype(np.float64)
    win_norm = float(np.sum(window ** 2))

    segments: list[dict] = []
    seg_frames = round(segment_seconds * sr) if segment_seconds and segment_seconds > 0 else 0
    seg_start = s_frame
    seg_peak = seg_sum_sq = 0.0
    seg_count = 0
    rel_pos = 0

    for block in _blocks(path, s_frame, e_frame, full):
        n = len(block)
        if n == 0:
            continue
        b64 = block.astype(np.float64)
        abs_blk = np.abs(block)
        peak = max(peak, float(np.max(abs_blk)))
        sum_sq += float(np.sum(b64 ** 2))
        clipped += int(np.sum(abs_blk >= 0.999))
        ch_sum_sq += np.sum(b64 ** 2, axis=0)

        if ch >= 2:
            l_ch, r_ch = b64[:, 0], b64[:, 1]
            lr_dot += float(np.dot(l_ch, r_ch))
            mid = 0.5 * (l_ch + r_ch)
            side = 0.5 * (l_ch - r_ch)
            mid_sq += float(np.sum(mid ** 2))
            side_sq += float(np.sum(side ** 2))

        frame_env = np.max(abs_blk, axis=1)
        audible_idx = np.flatnonzero(frame_env >= AUDIBLE)
        if audible_idx.size:
            if first_audible is None:
                first_audible = s_frame + rel_pos + int(audible_idx[0])
            last_audible = s_frame + rel_pos + int(audible_idx[-1])

        mono = np.mean(b64, axis=1)
        buf = np.concatenate([fft_tail, mono]) if fft_tail.size else mono
        offset = 0
        while offset + N_FFT <= buf.size:
            spec = np.fft.rfft(buf[offset:offset + N_FFT] * window)
            psd_acc += (np.abs(spec) ** 2) / (N_FFT * win_norm)
            psd_frames += 1
            offset += HOP
        fft_tail = buf[offset:]

        if seg_frames > 0 and len(segments) < max_segments:
            cursor = 0
            while cursor < n and len(segments) < max_segments:
                take = min(seg_frames - seg_count, n - cursor)
                sub = b64[cursor:cursor + take]
                seg_peak = max(seg_peak, float(np.max(np.abs(sub))))
                seg_sum_sq += float(np.sum(sub ** 2))
                seg_count += take
                cursor += take
                if seg_count >= seg_frames:
                    s_rms = math.sqrt(seg_sum_sq / max(1, seg_count * ch))
                    segments.append({
                        "start_s": round(seg_start / sr, 3),
                        "end_s": round((seg_start + seg_count) / sr, 3),
                        "peak_dbfs": _dbfs(seg_peak),
                        "rms_dbfs": _dbfs(s_rms),
                    })
                    seg_start += seg_count
                    seg_peak = seg_sum_sq = 0.0
                    seg_count = 0
        rel_pos += n

    if seg_frames > 0 and seg_count > 0 and len(segments) < max_segments:
        s_rms = math.sqrt(seg_sum_sq / max(1, seg_count * ch))
        segments.append({
            "start_s": round(seg_start / sr, 3),
            "end_s": round((seg_start + seg_count) / sr, 3),
            "peak_dbfs": _dbfs(seg_peak),
            "rms_dbfs": _dbfs(s_rms),
        })

    rms = math.sqrt(sum_sq / max(1, frames * ch))
    peak_db = _dbfs(peak)
    rms_db = _dbfs(rms)
    crest = round(peak_db - rms_db, 3) if peak_db is not None and rms_db is not None else None

    stereo = None
    if ch >= 2:
        l_db = _dbfs(math.sqrt(ch_sum_sq[0] / max(1, frames)))
        r_db = _dbfs(math.sqrt(ch_sum_sq[1] / max(1, frames)))
        denom = math.sqrt(ch_sum_sq[0] * ch_sum_sq[1])
        corr = round(max(-1.0, min(1.0, lr_dot / denom)), 4) if denom > 1e-18 else None
        m_rms = math.sqrt(mid_sq / max(1, frames))
        s_rms = math.sqrt(side_sq / max(1, frames))
        width = round(s_rms / (m_rms + s_rms), 4) if (m_rms + s_rms) > 1e-12 else 0.0
        stereo = {
            "left_rms_dbfs": l_db,
            "right_rms_dbfs": r_db,
            "lr_balance_db": round(r_db - l_db, 3) if l_db is not None and r_db is not None else None,
            "phase_correlation": corr,
            "stereo_width": width,
        }

    spectrum_bands: dict = {}
    if psd_frames > 0:
        psd = psd_acc / psd_frames
        psd[1:-1] *= 2.0
        freqs = np.fft.rfftfreq(N_FFT, d=1.0 / sr)
        total_energy = float(np.sum(psd[(freqs >= 20.0) & (freqs <= min(20000.0, sr * 0.5))]))
        for name, lo, hi in SPECTRUM_BANDS:
            mask = (freqs >= lo) & (freqs < min(hi, sr * 0.5))
            energy = float(np.sum(psd[mask])) if np.any(mask) else 0.0
            spectrum_bands[name] = {
                "rms_dbfs": _dbfs(math.sqrt(max(0.0, energy))),
                "energy_pct": round(100.0 * energy / total_energy, 2) if total_energy > 1e-18 else 0.0,
            }

    result = {
        "file": str(path),
        "sample_rate": sr,
        "channels": ch,
        "frames": frames,
        "seconds": round(frames / sr, 4),
        "total_seconds": round(total_frames / sr, 4),
        "slice_seconds": [round(s_frame / sr, 4), round(e_frame / sr, 4)],
        "peak_dbfs": peak_db,
        "rms_dbfs": rms_db,
        "crest_factor_db": crest,
        "clipped_samples": clipped,
        "active_span_seconds": [round(first_audible / sr, 3), round(last_audible / sr, 3)]
        if first_audible is not None else None,
        "spectrum_bands": spectrum_bands,
        "segments": segments,
    }
    if stereo is not None:
        result["stereo"] = stereo
    return result


def write_wav_slice(src: Path, dst: Path, *, start_seconds: float | None = None,
                    end_seconds: float | None = None) -> dict:
    """Write a 16-bit PCM WAV slice (mono kept, stereo preserved, >2 channels take the first two)."""
    src, dst = Path(src), Path(dst)
    if not src.is_file():
        raise ValueError(f"audio file not found: {src}")
    loaded = _frames(src)
    sr, ch, total_frames = loaded[0], loaded[1], loaded[2]
    full = loaded[3] if len(loaded) > 3 else None
    if total_frames <= 0 or sr <= 0 or ch <= 0:
        raise ValueError("empty audio file")
    s_frame, e_frame = _range(src, start_seconds, end_seconds, sr, total_frames)
    out_ch = min(2, ch)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp." + uuid.uuid4().hex[:6])
    try:
        import soundfile as sf
        with sf.SoundFile(str(tmp), "w", sr, out_ch, format="WAV", subtype="PCM_16") as writer:
            for block in _blocks(src, s_frame, e_frame, full):
                writer.write(np.ascontiguousarray(block[:, :out_ch]))
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)
    frames = e_frame - s_frame
    return {"duration": round(frames / sr, 4), "sample_rate": sr, "channels": out_ch, "frames": frames}
