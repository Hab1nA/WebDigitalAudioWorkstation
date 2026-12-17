"""Transcription: song-specific synth timbre instruments.

A synth track is not one sound: a song may layer a pad, a lead and an arp, each with its own oscillator,
filter and envelope. The mix gives us only the summed audio. This module asks a narrower, answerable
question than "invert the patch": can the *timbre* of each layer be measured, separated into note samples
and replayed on new MIDI notes?

The answer used here is a song-specific sampler, built from the stem itself:

1. transcribe notes (Basic Pitch),
2. describe every note with a pitch-normalised harmonic envelope plus attack/noise descriptors,
3. cluster notes into distinct timbres,
4. extract one or more pitch zones per timbre from the stem (harmonic masking when notes overlap),
5. replay the zones on the transcribed notes, looping the sustain for held notes.

That is a reference-driven resynthesis: it copies what the recording actually contains instead of guessing a
patch. The residual (original minus imitation) is returned too, so a DAW project can keep it as a safety net.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import librosa
import numpy as np
from scipy.signal import resample_poly

SR = 44100
HOP = 256
N_FFT = 4096
PREROLL = 0.008  # keep the onset transient in a zone; playback starts at note.start - PREROLL


# ---------------------------------------------------------------- data


@dataclass
class SynthNote:
    start: float  # seconds
    end: float
    pitch: int
    velocity: int = 96
    cluster: int = -1
    rms: float = 0.0  # measured loudness of this note in the stem (masked if it overlaps)
    features: np.ndarray | None = field(default=None, repr=False)


@dataclass
class Zone:
    pitch: int
    velocity: int
    audio: np.ndarray  # (frames, channels), float32
    sr: int
    loop: tuple[int, int] | None = None
    masked: bool = False

    @property
    def duration(self) -> float:
        return len(self.audio) / self.sr


@dataclass
class Timbre:
    index: int
    name: str
    color: str
    note_ids: list[int] = field(default_factory=list)
    zones: list[Zone] = field(default_factory=list)
    centroid_hz: float = 0.0
    attack_s: float = 0.0
    noise: float = 0.0
    median_pitch: float = 60.0

    @property
    def count(self) -> int:
        return len(self.note_ids)


_COLORS = ["#8E7CC3", "#76A5AF", "#E6B85C", "#D98880", "#7FB3D5", "#A9DFBF"]


# ---------------------------------------------------------------- io


def load_stem(path: Path, sr: int = SR) -> np.ndarray:
    y, _ = librosa.load(str(path), sr=sr, mono=False)
    y = np.asarray(y, np.float32)
    if y.ndim == 1:
        y = y[:, None]
    return y.T  # (frames, channels)


def save_stem(path: Path, audio: np.ndarray, sr: int = SR) -> Path:
    import soundfile as sf

    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), np.clip(audio, -1.0, 1.0), sr, subtype="FLOAT")
    return path


# ---------------------------------------------------------------- notes


def notes_from_basic_pitch(wav: Path, *, fmin: float = 32.0, fmax: float = 4000.0) -> list[SynthNote]:
    """Polyphonic note transcription in the isolated Basic Pitch env (see bp_notes.py)."""
    from .pitch import find_basic_pitch_python

    py = find_basic_pitch_python()
    script = Path(__file__).with_name("bp_notes.py")
    if py is None or not script.exists():
        raise RuntimeError("Basic Pitch env not found (.venv-bp / DRUMSCRIBE_BP_PYTHON)")
    import subprocess

    r = subprocess.run([str(py), str(script), str(wav), str(fmin), str(fmax)],
                       capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        raise RuntimeError(f"Basic Pitch failed: {r.stderr[-500:]}")
    line = next((x for x in reversed(r.stdout.splitlines()) if x.strip().startswith("[")), None)
    rows = json.loads(line) if line else []
    return [SynthNote(start=float(a), end=float(b), pitch=int(p),
                      velocity=int(round(40 + 87 * float(amp))))
            for a, b, p, amp in rows]


def notes_from_json(data: list) -> list[SynthNote]:
    out = []
    for n in data:
        if isinstance(n, dict):
            out.append(SynthNote(start=float(n["start"]), end=float(n["end"]), pitch=int(n["pitch"]),
                                 velocity=int(n.get("velocity", 96))))
        else:
            a, b, p, amp = n[:4]
            out.append(SynthNote(start=float(a), end=float(b), pitch=int(p),
                                 velocity=int(round(40 + 87 * float(amp)))))
    return out


# ---------------------------------------------------------------- note repair


def extend_held_notes(y: np.ndarray, notes: list[SynthNote], sr: int = SR, *,
                      max_extend: float = 1.2, min_ratio: float = 0.22) -> list[SynthNote]:
    """Continue a note while its harmonic series is still present.

    Basic Pitch is onset-driven and tends to cut a sustained pad at the next onset. A synth layer can hold
    a note for bars; leaving those gaps unmodelled is the main reason a per-note split loses low/mid energy.
    The test is deliberately narrow: energy at the note's first eight partials, relative to the note's own
    body, and only until the next note of the same pitch starts.
    """
    if not notes:
        return notes
    mono = y.mean(1)
    mag = np.abs(librosa.stft(mono, n_fft=2048, hop_length=HOP))
    ends_by_pitch: dict[int, list[float]] = {}
    for n in notes:
        ends_by_pitch.setdefault(n.pitch, []).append(n.start)
    for v in ends_by_pitch.values():
        v.sort()
    hop_s = HOP / sr
    for n in notes:
        f0 = librosa.midi_to_hz(n.pitch)
        bins = [int(round(k * f0 / (sr / 2048))) for k in range(1, 9)]
        bins = [b for b in bins if 0 <= b < mag.shape[0]]
        if not bins:
            continue
        cur = mag[bins, :]
        a = max(0, int(n.start / hop_s))
        b = min(cur.shape[1], int(n.end / hop_s))
        body = float(np.median(cur[:, a:b])) + 1e-9
        nxt = next((t for t in ends_by_pitch[n.pitch] if t > n.end + 1e-3), n.end + max_extend)
        limit = min(n.end + max_extend, nxt - 0.02)
        frame = int(n.end / hop_s)
        quiet = 0
        while frame * hop_s < limit and frame < cur.shape[1]:
            e = float(np.mean(cur[:, frame]))
            if e < min_ratio * body:
                quiet += 1
                if quiet >= 3:
                    break
            else:
                quiet = 0
                n.end = frame * hop_s
            frame += 1
    return notes


# ---------------------------------------------------------------- timbre features


def _harmonic_profile(seg: np.ndarray, sr: int, f0: float, partials: int = 24) -> np.ndarray:
    """Mean harmonic amplitudes of a note, normalised to partial 1. Pitch-invariant by construction."""
    mono = seg.mean(1) if seg.ndim > 1 else seg
    if len(mono) < N_FFT:
        mono = np.pad(mono, (0, N_FFT - len(mono)))
    S = np.abs(librosa.stft(mono, n_fft=N_FFT, hop_length=HOP))
    freqs = librosa.fft_frequencies(sr=sr, n_fft=N_FFT)
    # sustain only: skip the attack, take the middle half
    a = S.shape[1] // 3
    b = max(a + 1, S.shape[1] * 3 // 4)
    mag = S[:, a:b].mean(1)
    out = np.zeros(partials, np.float32)
    for k in range(1, partials + 1):
        f = k * f0
        if f >= sr / 2:
            break
        lo, hi = f * 0.985, f * 1.015
        sel = (freqs >= lo) & (freqs <= hi)
        out[k - 1] = float(mag[sel].max()) if sel.any() else 0.0
    if out[0] <= 1e-9:
        return out
    return out / out[0]


def _envelope_descriptors(seg: np.ndarray, sr: int) -> tuple[float, float, float]:
    """(attack seconds to 90% of peak, decay slope dB/s over the first 0.5 s, sustain/peak)."""
    mono = np.abs(seg.mean(1) if seg.ndim > 1 else seg)
    env = librosa.feature.rms(y=mono, frame_length=1024, hop_length=HOP)[0]
    if env.size == 0:
        return 0.0, 0.0, 0.0
    peak = float(env.max()) + 1e-12
    idx = int(np.argmax(env))
    attack = idx * HOP / sr
    db = 20 * np.log10(env + 1e-9)
    head = db[:max(2, min(len(db), int(0.5 * sr / HOP)))]
    slope = float(np.polyfit(np.arange(len(head)) * HOP / sr, head, 1)[0])
    tail = float(np.median(db[-max(2, len(db) // 4):]))
    return attack, slope, tail - 20 * math.log10(peak + 1e-9)


def describe_notes(y: np.ndarray, sr: int, notes: list[SynthNote], *, isolate: bool = True) -> np.ndarray:
    feats = []
    for n in notes:
        a = max(0, int((n.start - 0.005) * sr))
        b = min(len(y), int((n.end + 0.05) * sr))
        seg = y[a:max(a + 64, b)]
        if isolate and _overlaps(n, notes):
            seg = harmonic_mask(seg, sr, librosa.midi_to_hz(n.pitch), keep_noise=0.04)
        n.rms = float(np.sqrt(np.mean(seg ** 2)) + 1e-12)
        f0 = librosa.midi_to_hz(n.pitch)
        prof = _harmonic_profile(seg, sr, f0)
        # log compression makes the presence/absence of upper partials matter, not just their energy
        prof = np.log1p(8.0 * prof)
        centroid = float(librosa.feature.spectral_centroid(
            y=seg.mean(1), sr=sr, n_fft=min(N_FFT, max(512, 2 ** int(math.log2(max(512, len(seg)))))))[0].mean())
        flat = float(librosa.feature.spectral_flatness(y=seg.mean(1), n_fft=2048, hop_length=HOP)[0].mean())
        attack, slope, sustain = _envelope_descriptors(seg, sr)
        tonal = float(prof[1:8].sum())
        feats.append(np.concatenate([
            prof,
            [min(1.0, centroid / 8000.0), flat, min(1.0, attack / 0.3), np.clip(slope / 100.0, -1, 1),
             np.clip(sustain, -2, 0), min(1.0, tonal), min(1.0, float(n.end - n.start) / 2.0)],
        ]).astype(np.float32))
    return np.stack(feats) if feats else np.zeros((0, 31), np.float32)


def _name_timbre(notes: list[SynthNote], features: np.ndarray, idx: list[int]) -> tuple[str, float, float, float]:
    ids = np.asarray(idx)
    prof = features[ids, :24]
    centroid = float(np.mean(features[ids, 24])) * 8000.0
    noise = float(np.mean(features[ids, 25]))
    attack = float(np.mean(features[ids, 26])) * 0.3
    median_pitch = float(np.median([notes[i].pitch for i in idx]))
    dur = float(np.median([notes[i].end - notes[i].start for i in idx]))
    odd = float(np.sum(prof[:, 0::2]))
    even = float(np.sum(prof[:, 1::2])) + 1e-9
    if median_pitch < 42 and centroid < 1500:
        name = "Synth Bass"
    elif attack > 0.08 or (dur > 0.8 and attack > 0.04):
        name = "Pad"
    elif dur < 0.18 and centroid > 2500:
        name = "Arp / Pluck"
    elif centroid > 3500:
        name = "Bright Lead"
    elif odd / even > 2.5 and noise < 0.2:
        name = "Hollow / Square"
    else:
        name = "Synth / Lead"
    return name, centroid, attack, noise


def cluster_timbres(notes: list[SynthNote], features: np.ndarray, *, max_k: int = 5) -> dict[int, Timbre]:
    from sklearn.cluster import AgglomerativeClustering, KMeans
    from sklearn.metrics import silhouette_score
    from sklearn.preprocessing import StandardScaler

    n = len(notes)
    if n == 0:
        return {}
    if n < 4:
        labels = np.zeros(n, int)
    else:
        X = features.copy()
        # harmonic shape dominates; standardise the scalar descriptors so attack/duration are not drowned
        X[:, :24] = X[:, :24] / (np.linalg.norm(X[:, :24], axis=1, keepdims=True) + 1e-9)
        X = StandardScaler().fit_transform(X)
        min_size = max(3, int(0.04 * n))
        best, best_score = None, -2.0
        for k in range(2, min(max_k, n - 1) + 1):
            if n > 600:
                lab = KMeans(n_clusters=k, n_init=10, random_state=0).fit_predict(X)
            else:
                lab = AgglomerativeClustering(n_clusters=k, metric="euclidean", linkage="average").fit_predict(X)
            sizes = np.bincount(lab, minlength=k)
            if sizes.min() < min_size or len(set(lab)) < 2:
                continue
            score = float(silhouette_score(X, lab))
            if score > best_score:
                best, best_score = lab, score
        labels = best if best is not None and best_score > 0.10 else np.zeros(n, int)
    out: dict[int, Timbre] = {}
    for c in sorted(set(labels.tolist())):
        ids = [i for i, x in enumerate(labels) if x == c]
        name, centroid, attack, noise = _name_timbre(notes, features, ids)
        t = Timbre(index=len(out), name=f"{name} {len(out) + 1}", color=_COLORS[len(out) % len(_COLORS)],
                   note_ids=ids, centroid_hz=centroid, attack_s=attack, noise=noise,
                   median_pitch=float(np.median([notes[i].pitch for i in ids])))
        for i in ids:
            notes[i].cluster = t.index
        out[t.index] = t
    return out


# ---------------------------------------------------------------- extraction


def _overlaps(note: SynthNote, notes: list[SynthNote], pad: float = 0.03) -> bool:
    return any(o is not note and o.start < note.end + pad and note.start < o.end + pad for o in notes)


def harmonic_mask(seg: np.ndarray, sr: int, f0: float, keep_noise: float = 0.12) -> np.ndarray:
    """Keep the target note's harmonic series; attenuate everything else (other layers, bleed).

    A synth layer under another layer usually shares no exact partials, so a harmonic comb isolates it well
    enough to serve as a sample zone. `keep_noise` leaves a little inter-harmonic content so breath/noise
    timbres do not become pure sine tones.
    """
    mono = seg.mean(1) if seg.ndim > 1 else seg
    S = librosa.stft(mono, n_fft=N_FFT, hop_length=HOP)
    freqs = librosa.fft_frequencies(sr=sr, n_fft=N_FFT)
    mask = np.full(len(freqs), keep_noise, np.float32)
    bin_hz = sr / N_FFT
    for k in range(1, int((sr / 2) / max(f0, 1.0)) + 1):
        f = k * f0
        # ~20 cents of detune, but never wider than 30% of the harmonic spacing: above k≈55 a
        # frequency-proportional width would swallow the gaps and pass the whole high band.
        half = min(max(2.0 * bin_hz, f * 0.012), 0.3 * f0)
        mask[np.abs(freqs - f) <= half] = 1.0
    if seg.ndim == 1:
        return librosa.istft(S * mask, hop_length=HOP, length=len(seg))[:, None].astype(np.float32)
    # keep the stereo image: the same mask is applied per channel, not to the mono fold-down
    return np.stack([librosa.istft(librosa.stft(seg[:, c], n_fft=N_FFT, hop_length=HOP) * mask,
                                   hop_length=HOP, length=len(seg))
                     for c in range(seg.shape[1])], 1).astype(np.float32)


def _loop_points(seg: np.ndarray, sr: int) -> tuple[int, int] | None:
    """A stable sustain window near the middle of the sample, ~180 ms, or None if the note is decaying.

    A pluck has nothing to loop: repeating its release turns a short note into a pumping pad."""
    n = len(seg)
    if n < int(0.35 * sr):
        return None
    length = min(int(0.18 * sr), n // 3)
    start = min(n - length, int(0.45 * n))
    mono = seg.mean(1) if seg.ndim > 1 else seg
    rms = lambda a, b: float(np.sqrt(np.mean(mono[a:b] ** 2)) + 1e-12)  # noqa: E731
    if rms(start, start + length) < 0.35 * float(np.sqrt(np.mean(mono ** 2)) + 1e-12):
        return None
    return start, start + length


def extract_zone(y: np.ndarray, sr: int, note: SynthNote, notes: list[SynthNote],
                 *, tail: float = 0.25) -> Zone:
    a = max(0, int((note.start - PREROLL) * sr))
    b = min(len(y), int((note.end + tail) * sr))
    seg = y[a:max(a + 256, b)].copy()
    masked = _overlaps(note, notes)
    if masked:
        seg = harmonic_mask(seg, sr, librosa.midi_to_hz(note.pitch), keep_noise=0.04)
    fade = min(len(seg) // 8, int(0.006 * sr))
    if fade > 2:
        seg[:fade] *= np.linspace(0, 1, fade)[:, None]
        seg[-fade:] *= np.linspace(1, 0, fade)[:, None]
    return Zone(pitch=note.pitch, velocity=note.velocity, audio=seg.astype(np.float32),
                sr=sr, loop=_loop_points(seg, sr), masked=masked)


def _zone_candidates(notes: list[SynthNote], ids: list[int], features: np.ndarray | None = None,
                     max_zones: int = 32) -> list[int]:
    """One zone per played pitch (the most representative note), capped and spread over the register.

    A synth's filter cutoff often does not key-track, so transposing a sample by an octave changes the
    timbre audibly. Sampling every played pitch keeps the common case at factor 1.0 (bit-exact waveform)
    and leaves resampling only for pitches that were never played in the stem.

    Within a pitch, pick the note closest to the group's median harmonic profile; the loudest note is
    often a bright accent, and using it as the zone makes every quiet note of that pitch too bright.
    """
    by_pitch: dict[int, list[int]] = {}
    for i in ids:
        by_pitch.setdefault(notes[i].pitch, []).append(i)
    best: list[tuple[int, int]] = []  # (pitch, note id)
    for pitch, group in sorted(by_pitch.items()):
        if features is not None and len(group) > 1:
            prof = features[group, :24]
            med = np.median(prof, 0)
            dist = np.linalg.norm(prof - med, axis=1)
            # prefer an isolated note among the close-to-median candidates
            order = sorted(range(len(group)), key=lambda j: (dist[j], _overlaps(notes[group[j]], notes)))
            pick = group[order[0]]
        else:
            group.sort(key=lambda i: (_overlaps(notes[i], notes), -notes[i].rms, -(notes[i].end - notes[i].start), i))
            pick = group[0]
        best.append((pitch, pick))
    if len(best) <= max_zones:
        return [i for _, i in best]
    idx = np.linspace(0, len(best) - 1, max_zones).round().astype(int)
    return [best[i][1] for i in sorted(set(idx.tolist()))]


def build_instruments(y: np.ndarray, sr: int, notes: list[SynthNote], timbres: dict[int, Timbre],
                     *, exclude: set[int] | None = None, features: np.ndarray | None = None) -> None:
    exclude = exclude or set()
    for t in timbres.values():
        ids = [i for i in t.note_ids if i not in exclude]
        if not ids:
            ids = t.note_ids
        t.zones = [extract_zone(y, sr, notes[i], notes) for i in _zone_candidates(notes, ids, features)]


# ---------------------------------------------------------------- playback


def _resample(x: np.ndarray, factor: float) -> np.ndarray:
    if abs(factor - 1.0) < 1e-6:
        return x
    from fractions import Fraction

    frac = Fraction(factor).limit_denominator(96)
    return resample_poly(x, frac.numerator, frac.denominator, axis=0).astype(np.float32)


def _stretch_to(smp: Zone, target: int) -> np.ndarray:
    """Play a sample for `target` frames: truncate with a short fade, or loop the sustain window."""
    a = smp.audio
    if target <= len(a):
        out = a[:target].copy()
    elif smp.loop is None:
        out = a.copy()
    else:
        lo, hi = smp.loop
        # play attack + sustain up to the loop end, then repeat the loop body. Starting from the whole
        # sample and appending the loop at its (already releasing) end puts a step in the waveform and
        # lights up the spectrum with clicks.
        out = a[:hi].copy()
        loop = a[lo:hi]
        xf = min(len(loop) // 4, int(0.015 * smp.sr))
        while len(out) < target:
            body = loop.copy()
            if xf > 1:
                ramp = np.linspace(0, 1, xf)[:, None]
                body[:xf] = body[:xf] * ramp + out[-xf:] * (1 - ramp)
            out = np.concatenate([out, body])
        out = out[:target]
    fade = min(len(out) // 6, int(0.012 * smp.sr))
    if fade > 2:
        out[-fade:] *= np.linspace(1, 0, fade)[:, None]
    return out


def render_notes(notes: list[SynthNote], timbres: dict[int, Timbre], *, sr: int = SR,
                 duration: float | None = None, release: float = 0.18) -> np.ndarray:
    n = int((duration if duration is not None else max((x.end for x in notes), default=0.0) + 0.5) * sr)
    buf = np.zeros((n, 2), np.float32)
    for i, note in enumerate(notes):
        t = timbres.get(note.cluster)
        if not t or not t.zones:
            continue
        zone = min(t.zones, key=lambda z: abs(z.pitch - note.pitch))
        factor = 2.0 ** ((note.pitch - zone.pitch) / 12.0)
        audio = _resample(zone.audio, factor)
        loop = zone.loop
        if loop is not None:
            loop = (int(loop[0] * factor), int(loop[1] * factor))
        length = int((note.end - note.start + release) * sr)
        audio = _stretch_to(Zone(zone.pitch, zone.velocity, audio, sr, loop), max(64, length))
        # Per-note loudness is performance data, and the sampler must carry it. Using the measured RMS
        # instead of a velocity curve is what keeps a quiet arpeggio from turning into a wall of notes.
        measured = float(np.sqrt(np.mean(audio ** 2)) + 1e-12)
        gain = note.rms / measured if note.rms > 0 else (note.velocity / max(1, zone.velocity)) ** 1.2
        gain = float(np.clip(gain, 0.02, 12.0))
        start = max(0, int((note.start - PREROLL) * sr))
        end = min(n, start + len(audio))
        if audio.shape[1] == 1 and buf.shape[1] == 2:
            audio = np.repeat(audio, 2, axis=1)
        if end > start:
            ch = min(buf.shape[1], audio.shape[1])
            buf[start:end, :ch] += gain * audio[:end - start, :ch]
    return buf


# ---------------------------------------------------------------- matching


def spectral_match(est: np.ndarray, ref: np.ndarray, sr: int = SR, *,
                   smooth_hz: float = 180.0, max_db: float = 12.0) -> np.ndarray:
    """Static EQ that makes the imitation's average spectral balance follow the reference.

    The sampler copies individual notes, but zone selection, masking and resampling bias the average
    brightness (usually upward). A smoothed magnitude ratio is the cheapest correction that does not
    change note timing; it is exactly the "EQ match" a mix engineer would apply to a sampled layer.
    """
    n = min(len(est), len(ref))
    e, r = est[:n], ref[:n]
    out = e.copy()
    limit = 10 ** (max_db / 20)
    for ch in range(e.shape[1]):
        E = librosa.stft(e[:, ch], n_fft=N_FFT, hop_length=HOP)
        R = librosa.stft(r[:, ch], n_fft=N_FFT, hop_length=HOP)
        me = np.abs(E).mean(1)
        mr = np.abs(R).mean(1)
        ratio = mr / (me + 1e-9)
        # smooth over ~1/6 octave so the filter is a broad tone control, not a comb
        width = max(9, int(smooth_hz / (sr / N_FFT)))
        ratio = np.convolve(ratio, np.ones(width) / width, "same")
        ratio = np.clip(ratio, 1 / limit, limit)
        out[:n, ch] = librosa.istft(E * ratio[:, None], hop_length=HOP, length=n)
    return out


# ---------------------------------------------------------------- timbre-layer split


def split_by_timbre(y: np.ndarray, notes: list[SynthNote], timbres: dict[int, Timbre], *,
                    sr: int = SR, tail: float = 0.18, cents: float = 30.0,
                    chunk_s: float = 24.0, pad_s: float = 0.4) -> tuple[dict[int, np.ndarray], np.ndarray]:
    """Split the stem into one audio layer per timbre with a score-informed harmonic mask.

    This is the accurate half of the module. Each note owns its harmonic series; bins claimed by one
    timbre go to that timbre, bins claimed by several are split equally, and unclaimed bins stay in the
    residual. The layers keep the original phase and timbre (no resampling, no sample selection), so the
    sum of the layers plus residual is the stem itself, by construction.

    What it cannot do is separate two layers that play the same pitch: their harmonics coincide, and the
    split is physically ambiguous (the unison case). Those bins are halved, which is the honest answer.
    """
    n = len(y)
    ch = y.shape[1]
    out = {c: np.zeros_like(y) for c in timbres}
    fs = sr / N_FFT
    hop_s = HOP / sr
    chunk = int(chunk_s / hop_s)
    pad = int(pad_s / hop_s)
    start_frame = 0
    total_frames = int(np.ceil(n / HOP)) + 1
    while start_frame < total_frames:
        end_frame = min(total_frames, start_frame + chunk)
        a = max(0, (start_frame - pad) * HOP)
        b = min(n, (end_frame + pad) * HOP)
        seg = y[a:b]
        # librosa's multichannel STFT is (channels, freq, frames); the masks are built as (freq, frames)
        S = np.moveaxis(librosa.stft(seg.T, n_fft=N_FFT, hop_length=HOP), 0, 2)  # (F, T, ch)
        F, T = S.shape[:2]
        claims = np.zeros((F, T, len(timbres)), np.float32)
        for c_i, (cid, t) in enumerate(timbres.items()):
            for note in t.note_ids:
                nn = notes[note]
                ns, ne = nn.start, nn.end + tail
                if ne < start_frame * hop_s - pad_s or ns > end_frame * hop_s + pad_s:
                    continue
                f0 = librosa.midi_to_hz(nn.pitch)
                # frame index relative to the chunk's own STFT, which starts at sample `a`
                fr0 = int((ns * sr - a) / HOP)
                fr1 = int((ne * sr - a) / HOP) + 1
                fr0, fr1 = max(0, fr0), min(T, fr1)
                if fr1 <= fr0:
                    continue
                # cosine edges so a note does not switch on with a click
                win = np.ones(fr1 - fr0, np.float32)
                edge = min(len(win) // 3, max(1, int(0.02 / hop_s)))
                if edge:
                    win[:edge] = np.linspace(0, 1, edge) ** 0.5
                    win[-edge:] = np.linspace(1, 0, edge) ** 0.5
                for k in range(1, int((sr / 2) / max(f0, 1.0)) + 1):
                    f = k * f0
                    half = min(max(1.5 * fs, f * (2 ** (cents / 1200) - 1)), 0.3 * f0)
                    b0, b1 = int((f - half) / fs), int((f + half) / fs) + 1
                    b0, b1 = max(0, b0), min(F, b1)
                    if b1 > b0:
                        claims[b0:b1, fr0:fr1, c_i] += win[None, :]
        total = claims.sum(2, keepdims=True)
        # Inter-harmonic bins (detune, noise, distortion) belong to the timbres that are active in that
        # frame, in proportion to their harmonic energy. Hard harmonic masks alone leave ~40% of a
        # distorted synth in the residual; this fill keeps the layers complete without inventing notes.
        frame_total = claims.sum(0)  # (T, C)
        frame_sum = frame_total.sum(1, keepdims=True)
        frame_share = frame_total / np.maximum(frame_sum, 1e-9)  # (T, C)
        masks = np.where(total > 0, claims / np.maximum(total, 1e-9), frame_share[None, :, :])
        for c_i, cid in enumerate(timbres):
            if not timbres[cid].note_ids:
                continue
            m = masks[:, :, c_i, None]
            layer = librosa.istft(np.moveaxis(S * m, 2, 0), hop_length=HOP, length=len(seg))
            layer = layer.T
            if layer.ndim == 1:
                layer = layer[:, None] if ch == 1 else np.repeat(layer[:, None], ch, 1)
            # write the chunk's *core* only; neighbouring cores overlap by `pad` frames, and the two
            # fades in that overlap sum to one. Writing the whole padded chunk double-counts the overlap.
            core_a = start_frame * HOP
            core_b = min(n, end_frame * HOP)
            src0 = core_a - a
            ln = core_b - core_a
            if ln > 0:
                w = np.ones(ln, np.float32)
                xf = min(pad * HOP, ln // 2)
                if xf > 2 and start_frame > 0:
                    w[:xf] = np.linspace(0, 1, xf)
                if xf > 2 and core_b < n:
                    w[-xf:] = np.linspace(1, 0, xf)
                out[cid][core_a:core_b] += layer[src0:src0 + ln] * w[:, None]
        start_frame = end_frame - pad
        if end_frame >= total_frames:
            break
    residual = y - sum(out.values())
    return out, residual


# ---------------------------------------------------------------- instrument export


def export_sfz(timbres: dict[int, Timbre], out_dir: Path, *, name: str = "synth",
               title: str = "") -> dict:
    """Write one SFZ multisample per timbre plus a manifest.

    Serum 2 can load an `.sfz` multisample (OSC A/B/C → Multisample); sfizz and TX16Wx read the same file.
    The zones are the actual note samples, so this is the editable form of the song-specific instrument.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    samples = out_dir / "samples"
    samples.mkdir(exist_ok=True)

    manifest = {"name": name, "title": title, "timbres": []}
    for t in timbres.values():
        if not t.zones:
            continue
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in t.name)
        lines = ["// song-specific synth instrument: " + t.name,
                 "// generated by drumscribe.transcribe.synthparts", "<global> volume=-3"]
        entries = []
        by_pitch = sorted(t.zones, key=lambda z: z.pitch)
        for i, z in enumerate(by_pitch):
            fname = f"{safe}_{i:02d}_p{z.pitch}.wav"
            save_stem(samples / fname, z.audio, z.sr)
            lo = int((by_pitch[i - 1].pitch + z.pitch) / 2) + 1 if i else 0
            hi = int((z.pitch + by_pitch[i + 1].pitch) / 2) if i + 1 < len(by_pitch) else 127
            loop = ""
            if z.loop:
                loop = f" loop_mode=loop_continuous loop_start={z.loop[0]} loop_end={z.loop[1]}"
            # sample= must stay last: Serum 2's SFZ parser ignores opcodes after it.
            lines.append(f"<region> pitch_keycenter={z.pitch} lokey={lo} hikey={hi} "
                         f"lovel=1 hivel=127{loop} sample=samples/{fname}")
            entries.append({"sample": fname, "pitch": z.pitch, "lokey": lo, "hikey": hi,
                            "loop": list(z.loop) if z.loop else None, "masked": z.masked,
                            "seconds": round(z.duration, 3)})
        sfz = out_dir / f"{safe}.sfz"
        sfz.write_text("\n".join(lines) + "\n", encoding="utf-8")
        manifest["timbres"].append({"name": t.name, "sfz": str(sfz), "notes": t.count,
                                    "zones": entries, "centroid_hz": round(t.centroid_hz),
                                    "attack_s": round(t.attack_s, 3)})
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return manifest


# ---------------------------------------------------------------- evaluation


def _align(est: np.ndarray, ref: np.ndarray, max_lag_s: float = 0.05) -> tuple[np.ndarray, int]:
    a = est.mean(1)
    b = ref.mean(1)
    if len(a) != len(b):
        n = min(len(a), len(b))
        a, b = a[:n], b[:n]
    # lag search on a 100 Hz loudness envelope, not on every sample: a full correlation on 3 minutes of
    # 44.1 kHz audio is quadratic and never returns.
    hop = SR // 100
    ea = np.sqrt(np.convolve(np.abs(a), np.ones(hop) / hop, "same"))[::hop]
    eb = np.sqrt(np.convolve(np.abs(b), np.ones(hop) / hop, "same"))[::hop]
    n = min(len(ea), len(eb))
    ea, eb = ea[:n] - ea[:n].mean(), eb[:n] - eb[:n].mean()
    max_lag = int(max_lag_s * 100)
    scores = []
    for lag in range(-max_lag, max_lag + 1):
        if lag >= 0:
            x, y = ea[lag:], eb[:n - lag]
        else:
            x, y = ea[:n + lag], eb[-lag:]
        scores.append(float(np.dot(x, y)))
    lag_frames = int(np.argmax(scores)) - max_lag
    lag = lag_frames * hop
    if lag > 0:
        est = np.concatenate([np.zeros((lag, est.shape[1]), np.float32), est])[:len(ref)]
    elif lag < 0:
        est = est[-lag:]
        est = np.concatenate([est, np.zeros((len(ref) - len(est), est.shape[1]), np.float32)])
    return est[:len(ref)], lag



def metrics(est: np.ndarray, ref: np.ndarray, sr: int = SR) -> dict:
    est, lag = _align(est, ref)
    n = min(len(est), len(ref))
    e = est[:n].mean(1)
    r = ref[:n].mean(1)
    proj = float(np.dot(e, r) / (np.dot(r, r) + 1e-12))
    target = proj * r
    noise = e - target
    si = float(10 * np.log10((np.sum(target ** 2) + 1e-12) / (np.sum(noise ** 2) + 1e-12)))
    corr = float(np.corrcoef(e, r)[0, 1]) if np.std(e) > 1e-9 and np.std(r) > 1e-9 else 0.0
    mel_e = librosa.feature.melspectrogram(y=e, sr=sr, n_mels=80, n_fft=2048, hop_length=HOP)
    mel_r = librosa.feature.melspectrogram(y=r, sr=sr, n_mels=80, n_fft=2048, hop_length=HOP)
    db_e, db_r = librosa.power_to_db(mel_e), librosa.power_to_db(mel_r)
    active = db_r.max(0) > -55
    mel = float(np.mean(np.abs(db_e[:, active] - db_r[:, active]))) if active.any() else float("nan")
    ys = db_r - db_r.mean(0, keepdims=True)
    es = db_e - db_e.mean(0, keepdims=True)
    shape = float(np.mean(np.abs(es[:, active] - ys[:, active]))) if active.any() else float("nan")
    level = float(20 * np.log10((np.sqrt(np.mean(e ** 2)) + 1e-12) / (np.sqrt(np.mean(r ** 2)) + 1e-12)))
    null = float(20 * np.log10((np.sqrt(np.mean((e - r) ** 2)) + 1e-12) /
                               (np.sqrt(np.mean(r ** 2)) + 1e-12)))
    return {"si_sdr_db": round(si, 2), "corr": round(corr, 3), "logmel_db": round(mel, 2),
            "shape_db": round(shape, 2), "level_db": round(level, 2),
            "null_db": round(null, 1), "lag_ms": round(lag / sr * 1000, 1), "ref_frames": n}


# ---------------------------------------------------------------- synthetic self-check


def _additive(pitch: int, dur: float, *, kind: str, sr: int = SR) -> np.ndarray:
    n = int((dur + 0.3) * sr)
    t = np.arange(n) / sr
    f = librosa.midi_to_hz(pitch)
    if kind == "saw":
        amps = np.array([1.0 / k for k in range(1, 25)])
        amps *= np.exp(-np.arange(24) / 7.0)
        attack, release = 0.12, 0.25
    elif kind == "square":
        amps = np.array([(1.0 / k if k % 2 else 0.0) for k in range(1, 25)])
        amps *= np.exp(-np.arange(24) / 14.0)
        attack, release = 0.006, 0.08
    else:
        amps = np.array([1.0, 0.25] + [0.0] * 22)
        attack, release = 0.004, 0.12
    x = np.zeros(n, np.float32)
    for k, a in enumerate(amps, 1):
        if a > 1e-4 and f * k < sr / 2:
            x += a * np.sin(2 * np.pi * f * k * t)
    env = np.ones(n, np.float32)
    a = max(1, int(attack * sr))
    env[:a] = np.linspace(0, 1, a) ** 0.6
    r = max(1, int(release * sr))
    env[-r:] *= np.linspace(1, 0, r)
    x *= env / (np.max(np.abs(x)) + 1e-9) * 0.25
    return np.stack([x, x], 1)


def demo(out_dir: Path) -> dict:
    """Two-timbre synthetic song: saw pad/lead and square arp, with ground-truth notes."""
    sr = SR
    beat = 60.0 / 112.0
    notes: list[SynthNote] = []
    events: list[tuple[float, float, int, str]] = []
    # saw lead: half notes in bars 1-4
    for i, p in enumerate([64, 67, 69, 71, 72, 71, 69, 67]):
        events.append((i * 2 * beat, 1.8 * beat, p, "saw"))
    # square arp: 8ths from bar 2
    for i in range(16):
        p = [60, 64, 67, 72][i % 4]
        events.append(((8 + i * 0.5) * beat, 0.42 * beat, p, "square"))
    buf = np.zeros((int(20 * sr), 2), np.float32)
    for start, dur, p, kind in events:
        a = _additive(p, dur, kind=kind)
        i0 = int(start * sr)
        buf[i0:i0 + len(a)] += a[:max(0, len(buf) - i0)]
        notes.append(SynthNote(start=start, end=start + dur, pitch=p, velocity=100))
    out_dir.mkdir(parents=True, exist_ok=True)
    save_stem(out_dir / "synth_demo.wav", buf)
    feats = describe_notes(buf, sr, notes)
    timbres = cluster_timbres(notes, feats)
    build_instruments(buf, sr, notes, timbres, features=feats)
    est = render_notes(notes, timbres, sr=sr, duration=len(buf) / sr)
    save_stem(out_dir / "synth_demo_imitation.wav", est)
    save_stem(out_dir / "synth_demo_residual.wav", buf - est)
    # held-out check: rebuild zones without every third note, then score those notes only
    hold = {i for i in range(len(notes)) if i % 3 == 2}
    feats2 = describe_notes(buf, sr, notes)
    t2 = cluster_timbres(notes, feats2)
    build_instruments(buf, sr, notes, t2, exclude=hold, features=feats2)
    est2 = render_notes(notes, t2, sr=sr, duration=len(buf) / sr)
    mask = np.zeros(len(buf), bool)
    for i in hold:
        n = notes[i]
        mask[int(n.start * sr):int((n.end + 0.1) * sr)] = True
    res = {"all": metrics(est, buf, sr)}
    res["held_out"] = metrics(est2 * mask[:, None], buf * mask[:, None], sr)
    res["timbres"] = {t.name: t.count for t in timbres.values()}
    res["zones"] = {t.name: len(t.zones) for t in timbres.values()}
    return res


if __name__ == "__main__":
    import sys

    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("work/synth_demo")
    print(json.dumps(demo(target), ensure_ascii=False, indent=1))
