"""Transcription: monophonic pitch -> notes -> beat-quantised notes -> tab.

SwiftF0 (14k parameters, MIT, ~180x realtime on one CPU core) is the default front end; librosa.pyin is the fallback
when the optional `transcribe` extra is not installed. The stage is monophonic by design: bass and lead vocal. Guitar
chords / piano need a polyphonic model and are not claimed here.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
from dataclasses import dataclass, field, asdict, replace
from pathlib import Path

import librosa
import numpy as np
from scipy.signal import find_peaks

from .tempo import TempoResult
from ..core.rhythm import assign_subdivs

BASS_TUNING = [(1, 43), (2, 38), (3, 33), (4, 28)]  # (string, MIDI); string 1 = G2, string 4 = E1
MAX_FRET = 20
ROOT = Path(__file__).resolve().parents[3]


@dataclass
class PitchNote:
    start: float
    end: float
    pitch: int
    velocity: int = 90
    confidence: float = 0.0
    start_beat: float | None = None
    duration_beats: float | None = None
    string: int | None = None
    fret: int | None = None
    source: str = ""  # "detector" / "fill"; lets audit surface coverage-fill share
    slide_from: int | None = None   # target note of a bass slide: pitch the glide started from
    slide_to: int | None = None     # source note of a bass slide: pitch the glide arrives at
    slide_beats: float | None = None  # duration of the pitch-bend ramp ending at this note's onset

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass
class PitchResult:
    notes: list[PitchNote] = field(default_factory=list)
    backend: str = ""
    warnings: list[str] = field(default_factory=list)
    fmin: float = 30.0
    fmax: float = 1000.0

    @property
    def median_confidence(self) -> float:
        vals = [n.confidence for n in self.notes if n.confidence > 0]
        return float(np.median(vals)) if vals else 0.0

    @property
    def range(self) -> tuple[int, int] | None:
        ps = [n.pitch for n in self.notes]
        return (min(ps), max(ps)) if ps else None


def _velocity_from_db(db: float, lo: float, hi: float) -> int:
    if not math.isfinite(db) or hi <= lo:
        return 90
    return int(np.clip(round(30 + 90 * (db - lo) / (hi - lo)), 20, 127))


def _swift(path: Path, *, fmin: float, fmax: float, confidence: float, hold_ms: float) -> PitchResult:
    from swift_f0 import SwiftF0, segment_notes  # optional transcribe dependency

    res = SwiftF0().detect_file(str(path), fmin=fmin, fmax=fmax)
    pr = res
    pr.pitch_hz = pr.pitch_hz.copy()
    pr.pitch_hz[pr.confidence < confidence] = np.nan
    notes = segment_notes(pr, pitch_hold_ms=hold_ms)
    if not notes:
        return PitchResult(backend="swift-f0", fmin=fmin, fmax=fmax)
    ts = np.asarray(res.timestamps, float)
    loud = np.asarray(res.loudness_db, float)
    finite = loud[np.isfinite(loud)]
    lo, hi = (float(np.percentile(finite, 10)), float(np.percentile(finite, 90))) if len(finite) else (-60.0, 0.0)
    out = []
    for n in notes:
        i = int(np.clip(np.searchsorted(ts, n.start), 0, len(ts) - 1))
        j = int(np.clip(np.searchsorted(ts, n.end), 0, len(ts) - 1))
        conf = float(np.mean(np.asarray(res.confidence)[i:max(i + 1, j)]))
        out.append(PitchNote(
            start=float(n.start), end=float(max(n.end, n.start + 0.02)),
            pitch=int(round(69 + 12 * math.log2(n.pitch_hz / 440.0))),
            velocity=_velocity_from_db(float(np.median(loud[i:max(i + 1, j)])), lo, hi),
            confidence=round(conf, 3)))
    return PitchResult(notes=out, backend="swift-f0", fmin=fmin, fmax=fmax)


def _pyin(path: Path, *, fmin: float, fmax: float, confidence: float) -> PitchResult:
    y, sr = librosa.load(path, sr=22050, mono=True)
    f0, voiced, prob = librosa.pyin(y, fmin=fmin, fmax=min(fmax, sr / 2 - 1), sr=sr,
                                    frame_length=2048, hop_length=256, fill_na=np.nan)
    times = librosa.times_like(f0, sr=sr, hop_length=256)
    midi = 69 + 12 * np.log2(np.where(np.isfinite(f0), f0, 440.0) / 440.0)
    out: list[PitchNote] = []
    cur = None

    def close(end):
        nonlocal cur
        if cur and end - cur["start"] >= 0.06:
            out.append(PitchNote(start=cur["start"], end=float(end), pitch=int(round(cur["p"])),
                                 velocity=90, confidence=round(float(np.mean(cur["c"])), 3)))
        cur = None

    for i, m in enumerate(midi):
        if not np.isfinite(m) or not voiced[i] or prob[i] < confidence:
            if cur and times[i] - cur["last"] > 0.06:
                close(cur["last"] + 0.01)
            continue
        if cur is None:
            cur = {"start": float(times[i]), "p": float(m), "last": float(times[i]), "c": [float(prob[i])]}
        elif abs(m - cur["p"]) > 0.7:
            close(cur["last"] + 0.01)
            cur = {"start": float(times[i]), "p": float(m), "last": float(times[i]), "c": [float(prob[i])]}
        else:
            cur["p"] = 0.8 * cur["p"] + 0.2 * m
            cur["last"] = float(times[i])
            cur["c"].append(float(prob[i]))
    if cur:
        close(cur["last"] + 0.01)
    notes = [n for n in out if n.pitch >= 12 and n.pitch <= 108]
    return PitchResult(notes=notes, backend="librosa.pyin", fmin=fmin, fmax=fmax,
                       warnings=["SwiftF0 not installed; pyin is a coarser fallback (uv sync --extra transcribe)"])


def filter_vocal_range(notes: list[PitchNote], *, min_pitch: int = 36,
                       max_pitch: int = 100) -> tuple[list[PitchNote], int]:
    """Drop GAME/SwiftF0 vocal notes outside the singable-range (e.g. G1/Ab1 sustained artifacts
    at the end of the stem, MIDI 31-32, far below the tracker's 65 Hz fmin). Returns (kept, dropped)."""
    kept = [n for n in notes if min_pitch <= int(n.pitch) <= max_pitch]
    return kept, len(notes) - len(kept)


def transcribe(path: Path, *, fmin: float = 30.0, fmax: float = 1000.0,
               confidence: float = 0.4, hold_ms: float = 90.0) -> PitchResult:
    try:
        return _swift(path, fmin=fmin, fmax=fmax, confidence=confidence, hold_ms=hold_ms)
    except ImportError:
        return _pyin(path, fmin=fmin, fmax=fmax, confidence=confidence)
    except Exception as e:
        r = _pyin(path, fmin=fmin, fmax=fmax, confidence=confidence)
        r.warnings.append(f"SwiftF0 failed ({type(e).__name__}: {e}); pyin fallback used")
        return r


def find_basic_pitch_python() -> Path | None:
    env = os.environ.get("DRUMSCRIBE_BP_PYTHON")
    c = [Path(env)] if env else []
    c += [ROOT / ".venv-bp" / "Scripts" / "python.exe", ROOT / ".venv-bp" / "bin" / "python"]
    return next((p for p in c if p.exists()), None)


def basic_pitch_onsets(audio_path: Path, *, fmin: float = 28.0, fmax: float = 400.0) -> list[tuple[float, int]] | None:
    """Note starts from Basic Pitch (Apache-2.0, ONNX) used only as split candidates for SwiftF0 notes.

    Basic Pitch alone is weaker than SwiftF0 on bass, but its onsets recover repeated notes that SwiftF0 merges.
    It runs in an isolated env so it cannot downgrade the project's numpy/TensorFlow stack.
    """
    py = find_basic_pitch_python()
    script = Path(__file__).with_name("bp_onsets.py")
    if py is None or not script.exists():
        return None
    try:
        r = subprocess.run([str(py), str(script), str(audio_path), str(fmin), str(fmax)],
                           capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            return None
        line = next((x for x in reversed(r.stdout.splitlines()) if x.strip().startswith("[")), None)
        data = json.loads(line) if line else []
        return [(float(t), int(p)) for t, p in data]
    except Exception:
        return None


def split_at_candidates(notes: list[PitchNote], candidates: list[tuple[float, int]], *,
                        margin: float = 0.06, min_dur: float = 0.04) -> list[PitchNote]:
    """Split held notes at candidate onsets of the same pitch (Basic Pitch note starts)."""
    if not notes or not candidates:
        return notes
    out: list[PitchNote] = []
    for n in notes:
        cuts = sorted(float(t) for t, p in candidates
                      if n.start + margin < t < n.end - margin and abs(int(p) - n.pitch) <= 1)
        pts = [n.start] + cuts + [n.end]
        for a, b in zip(pts, pts[1:]):
            if b - a >= min_dur:
                out.append(PitchNote(start=float(a), end=float(b), pitch=n.pitch, velocity=n.velocity,
                                     confidence=n.confidence, source=n.source))
    return out


def _strong_onsets(audio_path: Path, *, percentile: float = 75.0, hop: int = 256,
                   backtrack: bool = True) -> list[float]:
    """Onsets from librosa's detector, keeping only attacks in the top `percentile`% of the onset envelope.

    Voice 'ooh's and sustained vowels modulate amplitude/spectrum continuously; the unfiltered detector
    fires inside held notes and turns one note into many fragments (and corrupts phase calibration).
    Real re-articulations and note attacks are clear flux peaks, so filtering weak peaks keeps splits.
    """
    y, sr = librosa.load(audio_path, sr=22050, mono=True)
    strength = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    # Evaluate the peak strength at the detected onset (backtrack=False): with backtrack=True the
    # frame index is moved to the local energy minimum *before* the attack, where onset_strength is
    # systematically low, so comparing that value against the global percentile filtered out real
    # attacks. Pair the peak frames with their backtracked positions for filtering.
    peak_frames = librosa.onset.onset_detect(y=y, sr=sr, hop_length=hop, units="frames", backtrack=False)
    if len(peak_frames) == 0 or len(strength) == 0:
        return []
    vals = strength[np.clip(peak_frames, 0, len(strength) - 1)]
    thresh = float(np.percentile(strength, percentile))
    # A sustained voice/synth has strong periodic spectral-flux peaks from vibrato/tremolo that pass
    # the strength percentile but are not note attacks. A real attack rises out of a local energy
    # valley; require the local RMS peak after the onset to be at least 1.5x the pre-onset minimum.
    rms = librosa.feature.rms(y=y, frame_length=512, hop_length=hop)[0]
    rms_times = librosa.times_like(rms, sr=sr, hop_length=hop)
    peak_times = librosa.frames_to_time(peak_frames, sr=sr, hop_length=hop)
    rises = np.zeros(len(peak_frames), bool)
    for j, t in enumerate(peak_times):
        a = int(np.searchsorted(rms_times, t - 0.07))
        b = int(np.searchsorted(rms_times, t - 0.005))
        c = int(np.searchsorted(rms_times, t - 0.005))
        d = int(np.searchsorted(rms_times, t + 0.09))
        if d <= c:
            continue
        pre_min = float(rms[a:b].min()) if b > a else 0.0
        post_max = float(rms[c:d].max())
        if post_max <= 1e-12:
            # A short attack near the very start of the file can peak in the onset envelope after
            # the short RMS window has already passed; fall back to a window covering the attack.
            w0 = int(np.searchsorted(rms_times, t - 0.06))
            if d > w0:
                post_max = float(rms[w0:d].max())
        rises[j] = post_max >= 1.5 * (pre_min + 1e-6)
    keep = (vals >= thresh) & rises
    out_frames = peak_frames
    if backtrack:
        bt_frames = librosa.onset.onset_detect(y=y, sr=sr, hop_length=hop, units="frames", backtrack=True)
        if len(bt_frames) == len(peak_frames):
            out_frames = bt_frames
    out_frames = np.asarray(out_frames)[keep]
    return [float(t) for t in librosa.frames_to_time(out_frames, sr=sr, hop_length=hop)]


def filter_onset_candidates(candidates: list[tuple[float, int]], audio_path: Path, *,
                            percentile: float = 75.0, window: float = 0.05,
                            hop: int = 256) -> list[tuple[float, int]]:
    """Drop Basic Pitch onset candidates that do not sit on a real attack in the stem's onset envelope."""
    if not candidates or not audio_path.exists():
        return candidates
    try:
        y, sr = librosa.load(audio_path, sr=22050, mono=True)
        strength = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
        times = librosa.times_like(strength, sr=sr, hop_length=hop)
    except Exception:
        return candidates
    if len(strength) == 0:
        return candidates
    thresh = float(np.percentile(strength, percentile))
    kept: list[tuple[float, int]] = []
    for t, p in candidates:
        a = int(np.searchsorted(times, float(t) - window))
        b = int(np.searchsorted(times, float(t) + window))
        if b > a and float(strength[a:b].max()) >= thresh:
            kept.append((t, p))
    return kept


def split_at_onsets(notes: list[PitchNote], audio_path: Path, *, margin: float = 0.06,
                    min_dur: float = 0.04) -> list[PitchNote]:
    """Split a held note at internal re-articulations (same pitch played again). SwiftF0 merges them; a bass line
    often repeats a note, so this recovers recall without changing the pitch track."""
    if not notes:
        return notes
    try:
        onsets = _strong_onsets(audio_path)
    except Exception:
        return notes
    out: list[PitchNote] = []
    for n in notes:
        cuts = [float(o) for o in onsets if n.start + margin < o < n.end - margin]
        pts = [n.start] + cuts + [n.end]
        for a, b in zip(pts, pts[1:]):
            if b - a >= min_dur:
                out.append(PitchNote(start=float(a), end=float(b), pitch=n.pitch, velocity=n.velocity,
                                     confidence=n.confidence, source=n.source))
    return out


# ---------------------------------------------------------------- quantisation


def onset_envelope(audio_path: Path, *, n_fft: int = 1024, hop: int = 128, fmax: float = 1000.0,
                   sr: int = 22050) -> tuple[np.ndarray, np.ndarray]:
    """High-resolution spectral-flux onset envelope used to pull model note starts back to the audio attack.

    SwiftF0's DP note segmentation starts a new note when a pitch has been observed for a while, which is
    30-60 ms late relative to the attack at fast tempi. Basic Pitch's frame grid has a similar lag. The
    flux peaks here follow the broadband attack of the stem itself, so snapping to a 16th grid does not
    flip a note into the next 16th slot.
    """
    y, sr = librosa.load(audio_path, sr=sr, mono=True)
    S = np.abs(librosa.stft(y, n_fft=n_fft, hop_length=hop))
    freqs = librosa.fft_frequencies(sr=sr, n_fft=n_fft)
    S = S[freqs <= fmax]
    flux = np.sum(np.maximum(0.0, np.diff(np.log1p(20.0 * S), axis=1)), axis=0)
    times = librosa.frames_to_time(np.arange(len(flux)) + 1, sr=sr, hop_length=hop)
    return times, flux


def refine_onsets(notes: list[PitchNote], audio_path: Path, *,
                  envelope: tuple[np.ndarray, np.ndarray] | None = None,
                  pre: float = 0.12, post: float = 0.05, prior: float = -0.03, sigma: float = 0.04,
                  fmax: float = 1000.0, min_distance_s: float = 0.03) -> list[PitchNote]:
    """Move note starts to the nearest strong attack in the stem's spectral flux, with a latency prior.

    Only the start is moved; the raw end is left for the quantiser (which decides legato vs rest). The
    search window is asymmetric because the front ends being corrected are late, not early.
    """
    if not notes:
        return notes
    times, flux = envelope if envelope is not None else onset_envelope(audio_path, fmax=fmax)
    if len(times) < 2:
        return notes
    dt = float(np.median(np.diff(times)))
    peaks, _ = find_peaks(flux, distance=max(1, int(min_distance_s / max(dt, 1e-6))))
    if not len(peaks):
        return notes
    ptimes, pvals = times[peaks], flux[peaks]
    out: list[PitchNote] = []
    for n in notes:
        lo = int(np.searchsorted(ptimes, n.start - pre))
        hi = int(np.searchsorted(ptimes, n.start + post))
        new_start = n.start
        if hi > lo:
            idx = np.arange(lo, hi)
            score = pvals[idx] * np.exp(-0.5 * ((ptimes[idx] - (n.start + prior)) / sigma) ** 2)
            new_start = float(ptimes[idx[int(np.argmax(score))]])
        out.append(PitchNote(start=new_start, end=max(n.end, new_start + 0.02), pitch=n.pitch,
                             velocity=n.velocity, confidence=n.confidence, source=n.source))
    return out


def calibrate_phase(notes: list[PitchNote], tempo: TempoResult, *, subdiv: int = 4) -> float:
    """Return a global time shift (seconds, positive = later) that centres onset residuals on the grid.

    After the audio-attack refinement there is still a small constant lag (or lead) caused by the beat
    tracker/stem/window latency. Circular mean of onset phase modulo one grid slot estimates it without a
    reference score. If the onset phases are not concentrated on the grid (resultant < 0.1) the shift is 0.
    """
    if not notes or len(tempo.beats) < 2:
        return 0.0
    beats = np.asarray(tempo.beats, float)
    beat_len = float(np.median(np.diff(beats)))
    b = np.array([tempo.beat_at(n.start) for n in notes], float)
    frac = b * subdiv - np.round(b * subdiv)
    z = np.mean(np.exp(2j * np.pi * frac))
    if abs(z) < 0.10:
        return 0.0
    slot_off = float(np.angle(z) / (2 * np.pi))  # fraction of a grid slot, in (-0.5, 0.5]
    slot_sec = beat_len / subdiv
    return float(np.clip(-slot_off * slot_sec, -0.5 * slot_sec, 0.5 * slot_sec))


def shift_notes(notes: list[PitchNote], delta: float) -> list[PitchNote]:
    """Shift raw note times by delta seconds (used by the phase calibration before quantising)."""
    if abs(delta) < 1e-9:
        return notes
    return [PitchNote(start=n.start + delta, end=max(n.end + delta, n.start + delta + 0.02), pitch=n.pitch,
                      velocity=n.velocity, confidence=n.confidence, source=n.source) for n in notes]


def _subdiv_at(subdivs: list[int], beat: float, default: int = 4) -> int:
    if not subdivs:
        return default
    i = int(np.floor(beat + 1e-6))
    i = max(0, min(len(subdivs) - 1, i))
    return max(1, int(subdivs[i]))


def _snap_beat(x: float, subdivs: list[int], *, tol: float = 0.08, default: int = 4) -> float:
    """Snap a beat coordinate to the adaptive grid; `subdivs[i]` is the subdivision of beat i."""
    if x <= 0:
        return 0.0
    i = int(np.floor(x + 1e-9))
    f = x - i
    if f >= 1.0 - tol:
        i += 1
        f = 0.0
    elif f <= tol:
        f = 0.0
    if i >= len(subdivs):
        s = default
        return round(float(x) * s) / s
    s = max(1, int(subdivs[i]))
    k = int(round(f * s))
    if k >= s:
        return float(i + 1)
    return float(i + k / s)


def assign_beat_subdivs(notes: list[PitchNote], tempo: TempoResult, *,
                        subdiv: int = 4) -> list[int]:
    """Pick a rhythmic subdivision per beat for a pitched part from raw onsets.

    Returns one subdivision per beat of `tempo.beats` (4=16th, 8=32nd, 3=triplet 8th,
    6=sextuplet 16th). A triplet passage gets 3/6 instead of being forced onto the 16th grid;
    straight 16ths and dotted figures keep 4. Empty beats are handled by Viterbi smoothing.
    """
    n_beats = max(1, len(tempo.beats) - 1)
    fracs: list[list[float]] = [[] for _ in range(n_beats)]
    for n in notes:
        s = max(0.0, tempo.beat_at(n.start))
        i = int(np.floor(s + 1e-9))
        f = s - i
        if f >= 1.0 - 0.08:
            i, f = i + 1, 0.0
        elif f <= 0.08:
            f = 0.0
        i = max(0, min(n_beats - 1, i))
        fracs[i].append(f)
    lens = [float(tempo.beats[i + 1] - tempo.beats[i]) for i in range(n_beats)]
    out = assign_subdivs(fracs, lens)
    if subdiv not in (3, 4, 6, 8):
        # preserve the legacy caller's base grid if it is not the normal 16th default
        out = [int(subdiv)] * n_beats
    return out


def quantize(notes: list[PitchNote], tempo: TempoResult, *, monophonic: bool = True,
             subdiv: int = 4, legato: bool = False, rest_min_beats: float = 0.5,
             adaptive: bool = True) -> list[PitchNote]:
    """Snap starts and durations to an adaptive musical grid in the beat coordinate of `tempo.beats`.

    `subdiv=4` is the baseline 16th-note grid (0.25 beat per slot), but each beat can switch to a
    triplet (3), sextuplet (6) or 32nd (8) grid when its onsets support it (`core.rhythm.assign_subdivs`).
    This keeps triplet / shuffle / dotted bass and vocal lines from being flattened onto the 16th grid.
    With `adaptive=False` the old fixed grid is used. Other rules:
    - collisions at one grid slot keep the strongest note (same-pitch collisions merge);
    - every note lasts at least one slot of its local grid;
    - a monophonic part never overlaps the next onset;
    - with ``legato=True`` (bass) a note runs to the next onset unless the raw pitch note really stopped
      at least ``rest_min_beats`` earlier;
    - with ``legato=False`` (voice) the raw note end is snapped, preserving model releases/rests.
    """
    if not notes or len(tempo.beats) < 2:
        return notes
    subdiv = max(1, int(subdiv))
    if adaptive and subdiv == 4:
        subdivs = assign_beat_subdivs(notes, tempo, subdiv=subdiv)
    else:
        subdivs = [subdiv] * max(1, len(tempo.beats) - 1)
    items: list[dict] = []
    for n in notes:
        s = max(0.0, tempo.beat_at(n.start))
        e = max(s, tempo.beat_at(n.end))
        sb = _snap_beat(s, subdivs)
        eb = _snap_beat(e, subdivs)
        local = _subdiv_at(subdivs, sb)
        slot = 1.0 / local
        items.append({"sb": float(sb), "n": n, "eb": float(max(sb + slot, eb)), "e": float(e),
                      "slot": slot})
    items.sort(key=lambda x: (x["sb"], -x["n"].confidence, -(x["n"].end - x["n"].start)))

    # Resolve grid collisions: same pitch merges to the longest hold; different pitches keep the
    # most confident/first note (these stages are monophonic).
    kept: list[dict] = []
    i = 0
    while i < len(items):
        j = i + 1
        while j < len(items) and abs(items[j]["sb"] - items[i]["sb"]) < 1e-9:
            j += 1
        group = items[i:j]
        if len(group) == 1:
            kept.append(group[0])
        else:
            best = max(group, key=lambda x: (x["n"].confidence, x["n"].end - x["n"].start, x["eb"]))
            if all(item["n"].pitch == best["n"].pitch for item in group):
                best = dict(best)
                best["eb"] = max(item["eb"] for item in group)
                best["e"] = max(item["e"] for item in group)
            kept.append(best)
        i = j

    out: list[PitchNote] = []
    for k, it in enumerate(kept):
        sb = it["sb"]
        slot = it["slot"]
        n = it["n"]
        nxt = kept[k + 1]["sb"] if k + 1 < len(kept) else None
        if legato and monophonic:
            if nxt is not None:
                raw_end = max(sb + slot, it["eb"])
                # A genuine rest: the raw note stopped clearly before the next onset.
                end = raw_end if (it["e"] > it["n"].start and nxt - raw_end >= rest_min_beats - 1e-9) else nxt
                end = max(sb + slot, min(end, nxt))
            else:
                end = max(sb + slot, it["eb"])
        else:
            end = max(sb + slot, it["eb"])
            if nxt is not None:
                if end > nxt or nxt - end < 0.5 * slot:
                    end = nxt
                end = min(end, nxt)
                end = max(end, sb + slot)
        dur = max(slot, round(end - sb, 6))
        out.append(PitchNote(start=n.start, end=n.end, pitch=n.pitch, velocity=n.velocity,
                             confidence=n.confidence, start_beat=round(float(sb), 6),
                             duration_beats=round(float(dur), 6), string=n.string, fret=n.fret,
                             source=n.source))
    out.sort(key=lambda x: (x.start_beat, x.pitch))
    # Rounding 1/3-beat starts and durations to 6 decimals can make a note end 1 µs past the next
    # onset; clamp so the monophonic track never overlaps, even by a rounding error.
    for i in range(len(out) - 1):
        if out[i].start_beat is None or out[i].duration_beats is None:
            continue
        limit = round(float(out[i + 1].start_beat) - float(out[i].start_beat), 6)
        if out[i].duration_beats > limit + 1e-9:
            out[i].duration_beats = max(1e-6, limit)
    return out


# ---------------------------------------------------------------- coverage


def _beat_to_time(beats: np.ndarray, beat: float) -> float:
    """Inverse of TempoResult.beat_at: musical beat position -> audio time (linear inside a beat)."""
    if len(beats) < 2:
        return float(beat)
    if beat <= 0:
        return float(beats[0] + beat * (beats[1] - beats[0]))
    if beat >= len(beats) - 1:
        return float(beats[-1] + (beat - (len(beats) - 1)) * (beats[-1] - beats[-2]))
    i = int(np.floor(beat))
    return float(beats[i] + (beat - i) * (beats[i + 1] - beats[i]))


def _bass_activity(audio_path: Path, *, f_lo: float = 30.0, f_hi: float = 500.0,
                   sr: int = 22050, hop: int = 128
                   ) -> tuple[np.ndarray, np.ndarray, float, np.ndarray, int]:
    """Spectral-band energy envelope, active mask, duration and loaded mono audio (same active rule as audit.py)."""
    y, sr = librosa.load(str(audio_path), sr=sr, mono=True)
    S = np.abs(librosa.stft(y, n_fft=1024, hop_length=hop))
    freqs = librosa.fft_frequencies(sr=sr, n_fft=1024)
    sel = (freqs >= f_lo) & (freqs <= f_hi)
    e = np.sqrt(np.mean(S[sel] ** 2, axis=0)) if sel.any() else np.sqrt(np.mean(S ** 2, axis=0))
    scale = float(np.percentile(e, 95)) + 1e-9
    active = e >= max(scale * 0.06, float(np.percentile(e, 60)) * 0.12)
    times = librosa.frames_to_time(np.arange(len(e)), sr=sr, hop_length=hop)
    return times, active, float(len(y) / sr), y, sr


def _octave_down(p: int, y: np.ndarray, sr: int, t0: float, t1: float, *,
                 margin: float = 0.15, threshold: float = 0.45, semis: float = 1.5) -> int:
    """Lower a low-confidence pitch by an octave when the stem has odd harmonics of the lower octave.

    SwiftF0 often hears the 2nd harmonic of a low bass note (D#1/E1) when the fundamental is weak, giving a
    pitch 12 semitones too high. The lower octave's odd harmonics (f/2, 3f/2, 5f/2, 7f/2 for the observed f)
    cannot come from the octave-up note; when their spectral energy is a meaningful share of the even
    harmonics, the lower pitch is the real one. This works even when the fundamental itself is very quiet
    (GO-MY-WAY's E1 has a 41 Hz peak 24x weaker than its 83 Hz 2nd harmonic but a strong 3rd harmonic).
    """
    if p - 12 < 27 or not len(y):
        return p
    s0 = max(0, int((t0 - margin) * sr))
    s1 = min(len(y), int((t1 + margin) * sr))
    seg = y[s0:s1]
    if len(seg) < 128:
        return p
    S = np.abs(np.fft.rfft(seg * np.hanning(len(seg)), n=8192))
    ff = np.fft.rfftfreq(8192, 1 / sr)

    def peak(f0: float) -> float:
        lo, hi = f0 * 2 ** (-semis / 12), f0 * 2 ** (semis / 12)
        sel = (ff >= lo) & (ff <= hi)
        return float(S[sel].max()) if sel.any() else 0.0

    fp = 440.0 * 2 ** ((p - 69) / 12)
    odd = sum(peak(fp * m) for m in (0.5, 1.5, 2.5, 3.5))
    even = sum(peak(fp * m) for m in (1.0, 2.0, 3.0, 4.0))
    if odd / max(1e-9, even) >= threshold:
        return p - 12
    return p


_HARMONIC_NFFT = 16384


def _harmonic_pitch(p: int, y: np.ndarray, sr: int, t0: float, t1: float, *,
                    margin: float = 0.15, lo: int = 27, hi: int = 60,
                    semis: float = 1.5, max_k: int = 8) -> int:
    """Lower a bass pitch to a subharmonic when its non-common harmonics are really present.

    First applies the established octave check (`_octave_down`). If that did not trigger, tests the
    3rd and 4th harmonic errors (E1 -> B2 is +19 semitones; E1 -> E3 is +24) only for a low-register
    candidate (q <= 36) and with stricter ratio thresholds (.60 / .65): on real band-mixed stems a
    wider search drifts mid-register notes down to the wrong pitch, while low E1/F1 notes with a
    weak fundamental really do produce strong non-common harmonics of the lower pitch.
    """
    q2 = _octave_down(p, y, sr, t0, t1, margin=margin, semis=semis)
    if q2 != p:
        return q2
    if not len(y) or p < lo:
        return p
    s0 = max(0, int((t0 - margin) * sr))
    s1 = min(len(y), int((t1 + margin) * sr))
    seg = y[s0:s1]
    if len(seg) < 256:
        return p
    nfft = 8192
    S = np.abs(np.fft.rfft(seg * np.hanning(len(seg)), n=nfft))
    if float(S.max()) <= 1e-9:
        return p
    ff = np.fft.rfftfreq(nfft, 1.0 / sr)

    def peak(f: float) -> float:
        a = int(np.searchsorted(ff, f * 2 ** (-semis / 12)))
        b = int(np.searchsorted(ff, f * 2 ** (semis / 12)))
        return float(S[a:b].max()) if b > a else 0.0

    fp = 440.0 * 2 ** ((int(p) - 69) / 12.0)
    best, best_ratio = int(p), 0.0
    for div, thresh in ((3, 0.60), (4, 0.65)):
        shift = int(round(12.0 * math.log2(div)))
        q = int(p) - shift
        if q < lo or q > min(int(hi), 36):
            continue
        fq = 440.0 * 2 ** ((q - 69) / 12.0)
        # The lower fundamental itself must be clearly present relative to the observed harmonic;
        # otherwise noise/bleed in a fill segment can fake the non-common harmonics.
        if peak(fq) / max(1e-9, peak(fp)) < 0.45:
            continue
        non = sum(peak(fq * k) for k in range(1, max_k + 1) if k % div != 0)
        common = sum(peak(fq * k) for k in range(1, max_k + 1) if k % div == 0)
        ratio = non / max(1e-9, common)
        if ratio >= thresh and ratio > best_ratio:
            best, best_ratio = q, ratio
    return best


def load_mono(audio_path: Path, sr: int = 22050) -> tuple[np.ndarray, int]:
    """Load a mono stem once for harmonic pitch correction / gap filling."""
    return librosa.load(str(audio_path), sr=sr, mono=True)


def correct_bass_pitches(notes: list[PitchNote], audio_path: Path | None = None, *,
                         audio: tuple[np.ndarray, int] | None = None,
                         lo: int = 27, hi: int = 60, margin: float = 0.15) -> list[PitchNote]:
    """Correct each note's pitch with the conservative subharmonic test on its own audio segment."""
    if not notes:
        return notes
    if audio is not None:
        y, sr = audio
    elif audio_path is not None:
        y, sr = load_mono(audio_path)
    else:
        return notes
    out: list[PitchNote] = []
    for n in notes:
        q = _harmonic_pitch(n.pitch, y, sr, n.start, n.end, lo=lo, hi=hi, margin=margin)
        out.append(replace(n, pitch=q) if q != n.pitch else n)
    return out


def f0_frames(audio_path: Path, *, fmin: float = 25.0, fmax: float = 400.0
              ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Frame-level MIDI pitch / confidence / loudness used only for gap filling."""
    try:
        from swift_f0 import SwiftF0
        res = SwiftF0().detect_file(str(audio_path), fmin=fmin, fmax=fmax)
        ts = np.asarray(res.timestamps, float)
        hz = np.asarray(res.pitch_hz, float)
        conf = np.asarray(res.confidence, float)
        loud = np.asarray(res.loudness_db, float)
        midi = 69.0 + 12.0 * np.log2(np.where(hz > 0, hz, 440.0) / 440.0)
        return ts, midi, conf, loud
    except Exception:
        y, sr = librosa.load(str(audio_path), sr=22050, mono=True)
        f0, voiced, prob = librosa.pyin(y, fmin=fmin, fmax=min(fmax, sr / 2 - 1), sr=sr,
                                        frame_length=2048, hop_length=256, fill_na=np.nan)
        ts = librosa.times_like(f0, sr=sr, hop_length=256)
        hz = np.where(np.isfinite(f0) & (f0 > 0), f0, 440.0)
        midi = 69.0 + 12.0 * np.log2(hz / 440.0)
        rms = librosa.feature.rms(y=y, frame_length=2048, hop_length=256)[0][:len(ts)]
        loud = 20.0 * np.log10(rms + 1e-9)
        conf = np.where(voiced, np.nan_to_num(prob), 0.0).astype(float)
        return ts, midi, conf, loud


def _local_fill_step(notes: list[PitchNote], beat_start: float, beat_end: float) -> float:
    """Choose the fill grid (8th, triplet-8th or sextuplet) from surrounding quantised notes."""
    ternary = sext = binary = 0
    for n in notes:
        sb = n.start_beat
        if sb is None or sb < beat_start - 8 or sb > beat_end + 8:
            continue
        f = sb - int(np.floor(sb + 1e-9))
        if f < 1e-3 or f > 1 - 1e-3:
            continue
        if abs(f * 3 - round(f * 3)) < 1e-3:
            ternary += 1
        elif abs(f * 6 - round(f * 6)) < 1e-3:
            sext += 1
        elif abs(f * 4 - round(f * 4)) < 1e-3:
            binary += 1
    if ternary == 0 and sext > binary:
        return 1 / 6
    if ternary > binary:
        return 1 / 3
    return 1 / 2


def fill_active_gaps(notes: list[PitchNote], audio_path: Path, tempo: TempoResult, *,
                     onset_candidates: list[tuple[float, int]] | None = None,
                     subdiv: int = 4, snap_subdiv: int | None = None, active_fraction: float = 0.35,
                     fmin: float = 25.0, fmax: float = 400.0,
                     pitch_window: int = 3, split_onsets: bool = True) -> tuple[list[PitchNote], dict]:
    """Cover active bass-stem time that the pitch detector left empty.

    SwiftF0's note segmenter treats a long, stable, but low-confidence pitch (distorted or sustained bass)
    as a gap even when the stem is loud. Every uncovered 1/24-beat cell whose bass-band energy is active
    is filled from the frame F0 track; the local grid is an 8th (or 1/3, 1/6 triplet) step chosen from
    surrounding quantised notes, never a forced global grid. Repeated attacks split at detected onsets,
    a same-pitch adjacent note is extended, otherwise a note is inserted. Silent cells stay rests.
    """
    stats = {"filled_notes": 0, "extended_notes": 0, "filled_beats": 0.0, "needed_slots": 0}
    if not notes or len(tempo.beats) < 2 or not audio_path.exists():
        return notes, stats
    A = 24  # analysis grid cells per beat (covers 32nd, 16th, 8th, triplet and sextuplet)
    beats = np.asarray(tempo.beats, float)
    times, active, dur, y, sr_audio = _bass_activity(audio_path)
    if len(times) == 0 or not active.any():
        return notes, stats
    beat_end = tempo.beat_at(dur)
    n_cells = max(1, int(np.floor(beat_end * A + 1e-9)))
    occ = np.full(n_cells, -1, dtype=int)
    for i, n in enumerate(notes):
        if n.start_beat is None or n.duration_beats is None:
            continue
        a = int(round(n.start_beat * A))
        b = int(round((n.start_beat + n.duration_beats) * A))
        occ[max(0, a):min(n_cells, max(0, b))] = i
    need: list[int] = []
    for k in range(n_cells):
        if occ[k] >= 0:
            continue
        t0 = _beat_to_time(beats, k / A)
        t1 = _beat_to_time(beats, (k + 1) / A)
        a = int(np.searchsorted(times, t0))
        b = int(np.searchsorted(times, t1))
        if b > a and float(active[a:b].mean()) >= active_fraction:
            need.append(k)
    stats["needed_slots"] = len(need)
    if not need:
        return notes, stats

    ts, midi, conf, loud = f0_frames(audio_path, fmin=fmin, fmax=fmax)
    out_notes = [replace(n) for n in notes]
    end_at: dict[float, int] = {}
    for i, n in enumerate(out_notes):
        if n.start_beat is not None and n.duration_beats is not None:
            end_at[round(n.start_beat + n.duration_beats, 6)] = i
    med_vel = int(np.clip(np.median([n.velocity for n in out_notes]), 40, 120))

    try:
        audio_onsets = _strong_onsets(audio_path, backtrack=False)
    except Exception:
        audio_onsets = [float(t) for t, _p in onset_candidates or []]
    onset_beats = [b for t in audio_onsets if (b := tempo.beat_at(float(t))) >= 0]

    runs: list[list[int]] = []
    for k in need:
        if runs and k == runs[-1][-1] + 1:
            runs[-1].append(k)
        else:
            runs.append([k])
    # A one-cell run is STFT window leakage at an edge, shorter than any real note (a 32nd is 3 cells).
    runs = [run for run in runs if len(run) >= 2]
    for run in runs:
        run_b0, run_b1 = run[0] / A, (run[-1] + 1) / A
        step = _local_fill_step(out_notes, run_b0, run_b1)
        if snap_subdiv:
            step = 1.0 / max(1, int(snap_subdiv))
        group = max(1, int(round(step * A)))
        cells: list[list] = []  # [start_cell, end_cell_exclusive, pitch_or_None]
        i = 0
        while i < len(run):
            c = run[i] // group
            j = i
            while j < len(run) and run[j] // group == c:
                j += 1
            a_cell, b_cell = run[i], run[j - 1] + 1
            t0 = _beat_to_time(beats, a_cell / A)
            t1 = _beat_to_time(beats, b_cell / A)
            fa = int(np.searchsorted(ts, t0))
            fb = int(np.searchsorted(ts, t1))
            p = None
            if fb > fa:
                ai = np.clip(np.searchsorted(times, ts[fa:fb]), 0, len(times) - 1)
                sel = active[ai] & np.isfinite(midi[fa:fb]) & (conf[fa:fb] > 0.01)
                if sel.sum() >= 1:
                    vals = np.round(midi[fa:fb][sel]).astype(int)
                    weights = conf[fa:fb][sel] + 0.05
                    uniq, inv = np.unique(vals, return_inverse=True)
                    wsum = np.bincount(inv, weights=weights)
                    cand = int(uniq[int(np.argmax(wsum))])
                    if 20 <= cand <= 80:
                        p = _harmonic_pitch(cand, y, sr_audio, t0, t1)
            cells.append([a_cell, b_cell, p])
            i = j
        # STFT window leakage can light up a fraction of the first/last snap cell at a sound edge;
        # drop a tiny partial edge cell rather than turning it into a stray 1/24-beat note.
        while len(cells) > 1 and cells[0][1] - cells[0][0] < max(1, group // 2):
            cells.pop(0)
        while len(cells) > 1 and cells[-1][1] - cells[-1][0] < max(1, group // 2):
            cells.pop()
        for i in range(len(cells)):
            if cells[i][2] is None:
                left = next((cells[j][2] for j in range(i - 1, -1, -1) if cells[j][2] is not None), None)
                right = next((cells[j][2] for j in range(i + 1, len(cells)) if cells[j][2] is not None), None)
                cells[i][2] = left if left is not None else right
        if all(c[2] is None for c in cells):
            continue
        arr = np.asarray([int(c[2]) for c in cells], float)
        if len(arr) >= 3 and pitch_window >= 3:
            smooth = arr.copy()
            half = pitch_window // 2
            for i in range(len(arr)):
                lo, hi = max(0, i - half), min(len(arr), i + half + 1)
                smooth[i] = float(np.median(arr[lo:hi]))
            arr = smooth
        for i, c in enumerate(cells):
            c[2] = int(round(arr[i]))
        onset_cells = sorted({int(round(b * A)) for b in onset_beats})
        # Boundaries where an onset actually occurs. Onsets within 2 cells (<1/8 beat) of a cell
        # edge are snapped to that edge instead of creating a tiny fragment; they still count as an
        # attack at the edge (so a previous same-pitch note is not extended across the re-attack).
        attack_cells = set(onset_cells) if split_onsets else set()
        if split_onsets and onset_cells:
            edge = 3
            expanded: list[list] = []
            for a_cell, b_cell, p in cells:
                cuts = [a_cell]
                for t in onset_cells:
                    if a_cell < t < b_cell:
                        if t - a_cell >= edge and b_cell - t >= edge:
                            cuts.append(t)
                            attack_cells.add(t)
                        elif t - a_cell < edge:
                            attack_cells.add(a_cell)
                        else:
                            attack_cells.add(b_cell)
                cuts.append(b_cell)
                for seg_a, seg_b in zip(cuts, cuts[1:]):
                    expanded.append([seg_a, seg_b, p])
            cells = expanded
        seg_start = 0
        for i in range(1, len(cells) + 1):
            split = False
            if i < len(cells):
                if cells[i][2] != cells[seg_start][2] or (split_onsets and cells[i][0] in attack_cells):
                    split = True
            if i == len(cells) or split:
                p = cells[seg_start][2]
                a_cell, b_cell = cells[seg_start][0], cells[i - 1][1]
                sb = a_cell / A
                dur_b = (b_cell - a_cell) / A
                t0 = _beat_to_time(beats, sb)
                t1 = _beat_to_time(beats, sb + dur_b)
                prev_idx = end_at.get(round(sb, 6))
                attack_at_start = a_cell in attack_cells
                if dur_b < 1 / 8 - 1e-9:
                    # A leftover edge/onset fragment shorter than a 32nd is audio leakage or a
                    # split artifact, not a note.
                    seg_start = i
                    continue
                if prev_idx is not None and out_notes[prev_idx].pitch == p and not attack_at_start:
                    pn = out_notes[prev_idx]
                    pn.duration_beats = round(float(pn.duration_beats) + dur_b, 6)
                    pn.end = max(pn.end, t1)
                    end_at[round((pn.start_beat or 0.0) + pn.duration_beats, 6)] = prev_idx
                    stats["extended_notes"] += 1
                else:
                    out_notes.append(PitchNote(
                        start=float(t0), end=float(t1), pitch=int(p), velocity=med_vel,
                        confidence=0.35, start_beat=round(float(sb), 6),
                        duration_beats=round(float(dur_b), 6), source="fill"))
                    stats["filled_notes"] += 1
                stats["filled_beats"] = round(stats["filled_beats"] + dur_b, 3)
                seg_start = i
    out_notes.sort(key=lambda n: (n.start_beat if n.start_beat is not None else 0.0, n.pitch))
    for i in range(len(out_notes) - 1):
        if out_notes[i].start_beat is None or out_notes[i].duration_beats is None:
            continue
        limit = round(float(out_notes[i + 1].start_beat) - float(out_notes[i].start_beat), 6)
        if out_notes[i].duration_beats > limit + 1e-9:
            out_notes[i].duration_beats = max(1e-6, limit)
    return out_notes, stats


# ---------------------------------------------------------------- tab


def _positions(pitch: int) -> list[tuple[int, int]]:
    return [(s, pitch - tune) for s, tune in BASS_TUNING if 0 <= pitch - tune <= MAX_FRET]


def assign_tab(notes: list[PitchNote]) -> list[PitchNote]:
    """Viterbi over the 4-string bass fretboard: low frets, open strings, little hand movement, few string jumps.

    Pitches outside the 4-string range (E1..G3 + MAX_FRET) keep their MIDI pitch with no TAB position
    (string/fret = None) instead of being silently mapped to a different pitch's fret.
    """
    if not notes:
        return notes
    cand: list[list[tuple[int | None, int | None]]] = []
    for n in notes:
        pos = _positions(n.pitch)
        cand.append(list(pos) if pos else [(None, None)])
    cost = [[float("inf")] * len(c) for c in cand]
    prev = [[-1] * len(c) for c in cand]

    def local(string: int | None, fret: int | None) -> float:
        if string is None or fret is None:
            return 0.0
        c = 0.06 * fret + (0.3 if fret > 12 else 0.0)
        if fret == 0:
            c -= 0.15
        return c

    def move(a: tuple[int | None, int | None], b: tuple[int | None, int | None]) -> float:
        s, f = a
        ps, pf = b
        if s is None or f is None or ps is None or pf is None:
            return 0.0
        return abs(f - pf) * 0.08 + abs(s - ps) * 0.04

    for j, (s, f) in enumerate(cand[0]):
        cost[0][j] = local(s, f)
    for i in range(1, len(cand)):
        for j, (s, f) in enumerate(cand[i]):
            best, bi = float("inf"), -1
            for k in range(len(cand[i - 1])):
                mv = move(cand[i][j], cand[i - 1][k])
                if cost[i - 1][k] + mv < best:
                    best, bi = cost[i - 1][k] + mv, k
            cost[i][j], prev[i][j] = best + local(s, f), bi
    j = int(np.argmin(cost[-1]))
    picks = [0] * len(notes)
    for i in range(len(notes) - 1, -1, -1):
        picks[i] = j
        j = prev[i][j]
    for i, n in enumerate(notes):
        n.string, n.fret = cand[i][picks[i]]
    return notes


def to_json(result: PitchResult, tempo: TempoResult | None = None) -> dict:
    return {
        "backend": result.backend, "fmin": result.fmin, "fmax": result.fmax,
        "median_confidence": round(result.median_confidence, 3),
        "range": result.range, "notes": [n.to_dict() for n in result.notes],
        "warnings": result.warnings,
    }
