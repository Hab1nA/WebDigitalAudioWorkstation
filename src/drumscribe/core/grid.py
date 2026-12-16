"""Recover a stable musical grid without using reference MIDI.

The tracker supplies the tempo octave and quarter-note phase. Kick/snare onsets
supply a constant-tempo hypothesis; independent time windows decide whether it
is safe to use. Variable-tempo material falls back to the tracked grid.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:  # the drum hits are only read here (their times and classes): no import of the part at run time
    from ..parts.drums.events import Transcription


@dataclass
class GridFit:
    period: float
    offset: float
    accepted: bool
    coherence: float
    coverage: float
    reason: str


# fits by their inputs: the viewer fits the same detector hits on the same beats twice per payload (tempo map and
# quantizer), and again after every edit
_FITS: dict[tuple, GridFit | None] = {}


def fit_constant_grid(tr: Transcription) -> GridFit | None:
    key = (tuple(tr.beats), tuple((h.time, h.inst, h.confidence) for h in tr.hits))
    if key not in _FITS:
        if len(_FITS) >= 16:
            _FITS.pop(next(iter(_FITS)))
        _FITS[key] = _fit_constant_grid(tr)
    return _FITS[key]


def _fit_constant_grid(tr: Transcription) -> GridFit | None:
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
    # Judge the fitted tempo on the 8th grid, and on the 16th grid with a tighter tolerance: a busy 16th groove
    # scores low on 8ths even at a dead constant tempo (「ねえ、言っちゃうよ。」: 8th coherence 0.44, 16th 0.90).
    # The 16th thresholds sit well above slow-drift negatives (+-1-3 % tempo drift on all songs: at most 0.57
    # coherence, 65 % coverage, 40 % worst window; experiments/stage6/grid16.py).
    ok8, coherence, coverage = _judge(times, weights, offset, period / 2, min(0.03, period * 0.10), 0.45, 0.65)
    ok16, coh16, cov16 = _judge(times, weights, offset, period / 4, min(0.02, period / 4 * 0.2), 0.6, 0.8)
    if not (ok8 or ok16):
        # A syncopated/shuffled snare pattern can push kick/snare coverage below the threshold while the
        # pulse is still perfectly constant (邂逅: kick + hi-hat + cymbal sit on the 134 BPM grid, many
        # ghost snares sit on triplets). Judge the same fitted grid on every confident drum class before
        # concluding that the tempo is variable.
        all_hits = [h for h in tr.hits if h.confidence >= 0.5]
        if len(all_hits) >= 32 and len(all_hits) > len(hits):
            at = np.array([h.time for h in all_hits])
            aw = np.array([h.confidence for h in all_hits])
            a8, ac8, av8 = _judge(at, aw, offset, period / 2, min(0.03, period * 0.10), 0.45, 0.65)
            a16, ac16, av16 = _judge(at, aw, offset, period / 4, min(0.02, period / 4 * 0.2), 0.6, 0.8)
            if a8 or a16:
                ok8, coherence, coverage = a8, ac8, av8
                ok16, coh16, cov16 = a16, ac16, av16
    if not (ok8 or ok16):
        # The tracker's beat can be half/double-time relative to the real pulse (e.g. 叁日蝴蝶:
        # Beat This! alternates 75/150 BPM while the drums sit on a 150 BPM grid with dense 16ths).
        # Dense hits on the smallest subdivision make the coherence at the 8th-note frequency
        # cancel, so the narrow band above misses the true grid. Scan a wider band, refine every
        # strong periodicity peak as a quarter-period hypothesis and judge it with the same rules.
        grid_f = np.arange(0.85 / period, 4.6 / period, 1.0 / (duration * 4))
        coh_grid = np.array([abs(np.sum(weights * np.exp(2j * np.pi * f * times))) / weights.sum()
                             for f in grid_f])
        peaks = [i for i in range(1, len(coh_grid) - 1)
                 if coh_grid[i] >= coh_grid[i - 1] and coh_grid[i] >= coh_grid[i + 1] and coh_grid[i] >= 0.20]
        peaks = sorted(peaks, key=lambda i: -coh_grid[i])[:8]
        best_fb = None
        for ci in peaks:
            f = float(grid_f[ci])
            off_c = 0.0
            ok_ref = True
            for _ in range(5):
                z = np.sum(weights * np.exp(2j * np.pi * f * times))
                off_c = float(np.angle(z) / (2 * np.pi * f))
                indices = np.round((times - off_c) * f)
                residual = times - (off_c + indices / f)
                keep = np.abs(residual) < 0.025
                if keep.sum() < 16:
                    ok_ref = False
                    break
                stp, off_c = np.polyfit(indices[keep], times[keep], 1, w=np.sqrt(weights[keep]))
                f = 1.0 / stp
            if not ok_ref:
                continue
            period_c = float(2.0 / max(f, 1e-9))
            bpm_c = 60.0 / max(period_c, 1e-9)
            if not (30.0 <= bpm_c <= 260.0):
                continue
            offs = off_c + np.arange(2) / max(f, 1e-9)
            errs = [np.median(np.abs((beats - o + period_c / 2) % period_c - period_c / 2)) for o in offs]
            off_c = float(offs[int(np.argmin(errs))])
            c8, coh8c, cov8c = _judge(times, weights, off_c, period_c / 2, min(0.03, period_c * 0.10),
                                      0.45, 0.65, max_bad_frac=0.15)
            c16, coh16c, cov16c = _judge(times, weights, off_c, period_c / 4,
                                         min(0.02, period_c / 4 * 0.2), 0.6, 0.8, max_bad_frac=0.15)
            if c8 or c16:
                score = coh8c if c8 else coh16c
                if best_fb is None or score > best_fb[0]:
                    best_fb = (score, period_c, off_c, c8, coh8c, cov8c, c16, coh16c, cov16c)
        if best_fb is not None:
            _, period, offset, ok8, coherence, coverage, ok16, coh16, cov16 = best_fb
    accepted = ok8 or ok16
    reason = ("stable onset timing across song" + ("" if ok8 else " (16th-note grid)")) if accepted \
        else "insufficient constant-tempo evidence; using tracker"
    return GridFit(period, offset, accepted, coherence if ok8 or not ok16 else coh16, coverage if ok8 or not ok16 else cov16, reason)


def _judge(times: np.ndarray, weights: np.ndarray, offset: float, step: float, tolerance: float,
           min_coherence: float, min_coverage: float, max_bad_frac: float = 0.0) -> tuple[bool, float, float]:
    """(accepted, coherence, coverage) of onsets against a grid of `step` through `offset`.

    Global periodicity alone can be dominated by one long stable section, so every 15 s window (with >= 8 onsets)
    must also have half its onsets on the grid and no systematic offset, and there must be at least two windows.
    `max_bad_frac` allows a tail/outro window to disagree (a long fade or free-time ending) while the rest of the
    song holds the constant grid."""
    coherence = float(abs(np.sum(weights * np.exp(2j * np.pi * (times - offset) / step))) / weights.sum())
    residual = (times - offset + step / 2) % step - step / 2
    coverage = float(np.mean(np.abs(residual) < tolerance))
    windows, bad = 0, 0
    for start in np.arange(times.min(), times.max(), 15):
        r = residual[(times >= start) & (times < start + 15)]
        if len(r) < 8:
            continue
        windows += 1
        if np.mean(np.abs(r) < tolerance) < 0.5 or abs(float(np.median(r))) > tolerance:
            bad += 1
    windows_ok = windows >= 2 and bad <= max_bad_frac * windows
    return coherence >= min_coherence and coverage >= min_coverage and windows_ok, coherence, coverage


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


def smooth_grid(beats: list[float], half_window: int = 8) -> list[float]:
    """Denoise tracker beats (quantized to its 20 ms frames) with a local linear fit.

    Beats are first indexed against the median period so a missed beat leaves a gap in the
    index rather than bending the fit; the gap is then filled by the fit itself.
    """
    t = np.asarray(beats)
    period = float(np.median(np.diff(t)))
    k = np.concatenate([[0], np.cumsum(np.maximum(1, np.round(np.diff(t) / period)))]).astype(int)
    out = []
    for kk in range(k[-1] + 1):
        # Nearest beats by index (not a fixed index range: tracker gaps can exceed the window).
        m = np.argsort(np.abs(k - kk), kind="stable")[: 2 * half_window + 1]
        slope, icpt = np.polyfit(k[m], t[m], 1)
        out.append(float(slope * kk + icpt))
    return out


def _extend_grid(beats: list[float], t_min: float, t_max: float) -> list[float]:
    """Extrapolate the beat grid so it covers [t_min, t_max]."""
    beats = list(beats)
    period = float(np.median(np.diff(beats)))
    while beats[0] > t_min + 1e-6:
        beats.insert(0, beats[0] - period)
    while beats[-1] <= t_max:
        beats.append(beats[-1] + period)
    return beats
