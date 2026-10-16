"""Recover a stable musical grid without using reference MIDI.

The tracker supplies the tempo octave and quarter-note phase. Kick/snare onsets
supply a constant-tempo hypothesis; independent time windows decide whether it
is safe to use. Variable-tempo material falls back to the tracked grid.
"""

from dataclasses import dataclass

import numpy as np

from .events import Transcription


@dataclass
class GridFit:
    period: float
    offset: float
    accepted: bool
    coherence: float
    coverage: float
    reason: str


def fit_constant_grid(tr: Transcription) -> GridFit | None:
    beats = np.asarray(tr.beats, dtype=float)
    if len(beats) < 2 or not np.all(np.isfinite(beats)) or np.any(np.diff(beats) <= 0):
        return None
    period = float(np.median(np.diff(beats)))
    hits = [h for h in tr.hits if h.inst in ("kick", "snare") and h.confidence >= 0.5]
    if len(hits) < 32:
        return None
    times = np.array([h.time for h in hits])
    weights = np.array([h.confidence for h in hits])
    duration = float(np.ptp(times))
    if duration < 16 or not np.all(np.isfinite(times)):
        return None

    # Eighth-note periodicity tolerates looser playing better than sixteenths.
    # Search finely enough that a whole-song fit cannot skip a narrow peak.
    freqs = np.arange(2 / period * 0.92, 2 / period * 1.08, 1 / (duration * 8))
    scores = np.array([abs(np.sum(weights * np.exp(2j * np.pi * f * times))) / weights.sum()
                       for f in freqs])
    best = int(np.argmax(scores))
    frequency = float(freqs[best])
    coherence = float(scores[best])
    for _ in range(5):
        z = np.sum(weights * np.exp(2j * np.pi * frequency * times))
        offset = float(np.angle(z) / (2 * np.pi * frequency))
        indices = np.round((times - offset) * frequency)
        residual = times - (offset + indices / frequency)
        keep = np.abs(residual) < 0.025
        if keep.sum() < 16:
            return None
        step, offset = np.polyfit(indices[keep], times[keep], 1, w=np.sqrt(weights[keep]))
        frequency = 1 / step
    period = float(2 / frequency)
    # Resolve the two possible quarter-note phases using tracker beats, not
    # the drum pattern (a song may have syncopated kicks or a half-time snare).
    offsets = offset + np.arange(2) / frequency
    errors = [np.median(np.abs((beats - o + period / 2) % period - period / 2)) for o in offsets]
    offset = float(offsets[int(np.argmin(errors))])
    residual = (times - offset + period / 4) % (period / 2) - period / 4
    tolerance = min(0.03, period * 0.10)
    coverage = float(np.mean(np.abs(residual) < tolerance))

    # Global periodicity alone can be dominated by one long stable section.
    # Require evidence across the song, including its beginning and ending.
    windows_ok = True
    windows = 0
    for start in np.arange(times.min(), times.max(), 15):
        r = residual[(times >= start) & (times < start + 15)]
        if len(r) < 8:
            continue
        windows += 1
        if np.mean(np.abs(r) < tolerance) < 0.5 or abs(float(np.median(r))) > tolerance:
            windows_ok = False
    accepted = coherence >= 0.45 and coverage >= 0.65 and windows >= 2 and windows_ok
    reason = "stable onset timing across song" if accepted else "insufficient constant-tempo evidence; using tracker"
    return GridFit(period, offset, accepted, coherence, coverage, reason)


def bar_phase(grid: list[float], downbeats: list[float], beats_per_bar: int) -> int:
    """Vote using absolute beat positions; reject downbeats far from the grid."""
    if not downbeats:
        return 0
    g = np.asarray(grid)
    scores = np.zeros(beats_per_bar)
    period = float(np.median(np.diff(g)))
    for downbeat in downbeats:
        if not np.isfinite(downbeat) or downbeat < g[0] - period / 2 or downbeat > g[-1] + period / 2:
            continue
        index = int(np.argmin(np.abs(g - downbeat)))
        distance = abs(g[index] - downbeat)
        if distance < period * 0.25:
            scores[index % beats_per_bar] += 1 - distance / (period * 0.25)
    return int(scores.argmax())
