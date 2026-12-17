"""Transcription: deterministic guide audio from the same notes as the MIDI tracks.

MuseScore is the engraver, not a reliable preview renderer here: it renders pitched scores at its own default tempo
unless the MusicXML carries one, and this machine's MuseScore 4 renders a percussion staff silent. The preview tracks
are therefore synthesized directly from `MidiNote` lists at the tempo map's own beat times. The timbres are simple,
distinct guide sounds (kit / bass / lead / pad); they are not emulations, but they line up sample-for-sample with the
MIDI notes and make the transcription audible before any VST is assigned.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from scipy.io import wavfile
from scipy.signal import lfilter

from .notation import MidiNote
from .tempo import TempoResult

SR = 44100


def beat_time(tempo: TempoResult, beat: float) -> float:
    """Absolute audio time of a (possibly fractional) beat index in the tempo map."""
    b = np.asarray(tempo.beats, float)
    if len(b) < 2:
        return float(beat) * 60.0 / max(1.0, tempo.bpm or 120.0)
    x = float(np.clip(beat, 0.0, len(b) - 1.0))
    i = int(np.clip(math.floor(x), 0, len(b) - 2))
    return float(b[i] + (x - i) * (b[i + 1] - b[i]))


def _lp(x: np.ndarray, cutoff: float, sr: int = SR) -> np.ndarray:
    a = math.exp(-2.0 * math.pi * max(20.0, cutoff) / sr)
    return lfilter([1.0 - a], [1.0, -a], x)


def _hp(x: np.ndarray, cutoff: float, sr: int = SR) -> np.ndarray:
    return x - _lp(x, cutoff, sr)


def _env(n: int, attack: float, decay: float, sustain: float, release: float) -> np.ndarray:
    a = max(1, int(attack * SR))
    d = max(1, int(decay * SR))
    r = max(1, int(release * SR))
    a, d, r = min(a, n), min(d, n), min(r, n)
    e = np.ones(n, np.float32) * sustain
    if a:
        e[:a] = np.linspace(0.0, 1.0, a, endpoint=False)
    if d:
        e[a:min(n, a + d)] = np.linspace(1.0, sustain, min(d, n - a), endpoint=False)
    if r and n > r:
        e[-r:] *= np.linspace(1.0, 0.0, r)
    return e


def _freq(pitch: int) -> float:
    return 440.0 * 2.0 ** ((float(pitch) - 69.0) / 12.0)


# ---------------------------------------------------------------- drum kit

_KICK = {35, 36}
_SNARE = {38, 40}
_STICK = {37}
_HAT = {42, 44}
_OPEN_HAT = {46}
_CRASH = {49, 52, 55, 57}
_RIDE = {51, 59, 53}
_TOM_HI = {48, 50}
_TOM_MID = {45, 47}
_TOM_LO = {41, 43}


def _drum_kind(pitch: int) -> str:
    if pitch in _KICK:
        return "kick"
    if pitch in _SNARE:
        return "snare"
    if pitch in _STICK:
        return "stick"
    if pitch in _HAT:
        return "hat"
    if pitch in _OPEN_HAT:
        return "openhat"
    if pitch in _CRASH:
        return "crash"
    if pitch in _RIDE:
        return "ride"
    if pitch in _TOM_HI:
        return "tom_hi"
    if pitch in _TOM_MID:
        return "tom_mid"
    return "tom_lo"


def _drum_template(kind: str, rng: np.random.Generator) -> np.ndarray:
    if kind == "kick":
        n = int(0.45 * SR)
        t = np.arange(n) / SR
        f = 44.0 + 120.0 * np.exp(-t * 24.0)
        phase = 2.0 * np.pi * np.cumsum(f) / SR
        x = np.sin(phase) * np.exp(-t * 7.5)
        x += rng.normal(0.0, 1.0, n) * np.exp(-t * 180.0) * 0.35
    elif kind == "snare":
        n = int(0.30 * SR)
        t = np.arange(n) / SR
        noise = _hp(rng.normal(0.0, 1.0, n), 1500.0)
        x = noise * np.exp(-t * 22.0) * 0.95
        x += 0.45 * np.sin(2.0 * np.pi * 185.0 * t) * np.exp(-t * 26.0)
    elif kind == "stick":
        n = int(0.09 * SR)
        t = np.arange(n) / SR
        x = _hp(rng.normal(0.0, 1.0, n), 2500.0) * np.exp(-t * 90.0)
        x += 0.5 * np.sin(2.0 * np.pi * 1700.0 * t) * np.exp(-t * 80.0)
    elif kind == "hat":
        n = int(0.09 * SR)
        t = np.arange(n) / SR
        x = _hp(rng.normal(0.0, 1.0, n), 6500.0) * np.exp(-t * 65.0)
    elif kind == "openhat":
        n = int(0.42 * SR)
        t = np.arange(n) / SR
        x = _hp(rng.normal(0.0, 1.0, n), 6200.0) * np.exp(-t * 11.0)
    elif kind == "crash":
        n = int(2.0 * SR)
        t = np.arange(n) / SR
        x = _hp(rng.normal(0.0, 1.0, n), 3200.0) * np.exp(-t * 3.3)
        x += 0.18 * np.sin(2.0 * np.pi * 6900.0 * t) * np.exp(-t * 2.6)
        x += 0.10 * np.sin(2.0 * np.pi * 9100.0 * t) * np.exp(-t * 2.2)
    elif kind == "ride":
        n = int(1.5 * SR)
        t = np.arange(n) / SR
        x = _hp(rng.normal(0.0, 1.0, n), 4800.0) * np.exp(-t * 3.0) * 0.7
        x += 0.35 * np.sin(2.0 * np.pi * 2250.0 * t) * np.exp(-t * 5.0)
    else:
        n = int(0.42 * SR)
        t = np.arange(n) / SR
        base = {"tom_hi": 210.0, "tom_mid": 160.0, "tom_lo": 115.0}.get(kind, 150.0)
        f = base * 0.55 + base * 0.45 * np.exp(-t * 18.0)
        phase = 2.0 * np.pi * np.cumsum(f) / SR
        x = np.sin(phase) * np.exp(-t * 10.0)
        x += rng.normal(0.0, 1.0, n) * np.exp(-t * 150.0) * 0.18
    peak = float(np.max(np.abs(x)))
    return (x / peak).astype(np.float32) if peak > 1e-9 else x.astype(np.float32)


_DRUM_GAIN = {"kick": 1.0, "snare": 0.9, "stick": 0.55, "hat": 0.42, "openhat": 0.50,
              "crash": 0.62, "ride": 0.48, "tom_hi": 0.75, "tom_mid": 0.75, "tom_lo": 0.78}


# ---------------------------------------------------------------- pitched


def _bass_note(pitch: int, dur: float, vel: int) -> np.ndarray:
    n = max(64, int((dur + 0.06) * SR))
    t = np.arange(n) / SR
    f = _freq(pitch)
    saw = 2.0 * ((t * f) % 1.0) - 1.0
    sq = np.sign(np.sin(2.0 * np.pi * f * t))
    x = 0.62 * saw + 0.28 * sq + 0.30 * np.sin(2.0 * np.pi * f * 0.5 * t)
    x = _lp(x, 260.0 + 1100.0 * (vel / 127.0))
    e = _env(n, 0.005, 0.07, 0.72, 0.05)
    return (x * e * (0.25 + 0.75 * vel / 127.0)).astype(np.float32)


def _lead_note(pitch: int, dur: float, vel: int) -> np.ndarray:
    n = max(64, int((dur + 0.09) * SR))
    t = np.arange(n) / SR
    f = _freq(pitch)
    vib = 1.0 + 0.004 * np.sin(2.0 * np.pi * 5.4 * t) * np.minimum(1.0, t / 0.13)
    phase = 2.0 * np.pi * np.cumsum(f * vib) / SR
    x = np.sin(phase) + 0.26 * np.sin(2.0 * phase) + 0.10 * np.sin(3.0 * phase)
    x = _lp(x, 4800.0)
    e = _env(n, 0.022, 0.10, 0.78, 0.08)
    return (x * e * (0.25 + 0.75 * vel / 127.0) * 0.55).astype(np.float32)


def _pad_note(pitch: int, dur: float, vel: int) -> np.ndarray:
    n = max(64, int((dur + 0.28) * SR))
    t = np.arange(n) / SR
    f = _freq(pitch)
    x = np.zeros(n, np.float32)
    for det in (-0.0035, 0.0, 0.0035):
        x += (2.0 * ((t * f * (1.0 + det)) % 1.0) - 1.0).astype(np.float32)
    x = _lp(x / 3.0, 1700.0)
    e = _env(n, 0.14, 0.20, 0.72, 0.25)
    return (x * e * (0.20 + 0.80 * vel / 127.0) * 0.30).astype(np.float32)


def render(notes: list[MidiNote], tempo: TempoResult, out: Path, kind: str, duration: float) -> Path:
    """Render `notes` (beats relative to the tempo map's beat 0) into a mono 16-bit WAV.

    `duration` is the preview length in seconds measured from beat 0 (the song's first musical beat, which may be a
    fraction of a beat before the audio file starts). The caller places the clip at project beat `base_start`.
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    n = max(1, int(round(duration * SR)))
    buf = np.zeros(n, np.float32)
    start = beat_time(tempo, 0.0)
    rng = np.random.default_rng(0xD00D)
    templates: dict[str, np.ndarray] = {}
    for note in notes:
        t0 = beat_time(tempo, note.start_beat) - start
        t1 = beat_time(tempo, note.start_beat + max(1.0 / 32.0, note.duration_beats)) - start
        if t1 <= 0.0 or t0 >= duration:
            continue
        i0 = max(0, int(round(t0 * SR)))
        if kind == "drums":
            dk = _drum_kind(note.pitch)
            smp = templates.get(dk)
            if smp is None:
                smp = templates[dk] = _drum_template(dk, rng)
            amp = (max(1, note.velocity) / 127.0) ** 1.4 * _DRUM_GAIN.get(dk, 0.7)
        else:
            dur = max(0.03, t1 - t0)
            smp = {"bass": _bass_note, "lead": _lead_note, "pad": _pad_note}[kind](note.pitch, dur, note.velocity)
            amp = 1.0
        i1 = min(n, i0 + len(smp))
        if i1 > i0:
            buf[i0:i1] += smp[:i1 - i0] * amp
    peak = float(np.max(np.abs(buf)))
    if peak <= 1e-9:
        raise RuntimeError("silent preview")
    target = {"drums": 0.72, "bass": 0.62, "lead": 0.52, "pad": 0.48}.get(kind, 0.6)
    buf *= target / peak
    fade = min(len(buf) // 2, int(0.005 * SR))
    if fade > 1:
        buf[:fade] *= np.linspace(0.0, 1.0, fade)
        buf[-fade:] *= np.linspace(1.0, 0.0, fade)
    wavfile.write(out, SR, np.clip(buf * 32767.0, -32768.0, 32767.0).astype(np.int16))
    return out
