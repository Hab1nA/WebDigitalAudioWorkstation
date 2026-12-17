"""Coordinate conversion between project beats (the workbench / DAWproject grid) and song beats.

The pipeline shifts every raw detector beat by ``shift`` so the song enters project bar
``start_bar`` (default 5).  Analysis sidecars keep raw beats; the project model and the
workbench API use project beats.  Agent tools and diagnosis need one place for this
conversion instead of re-deriving the phase/pickup formula at each call site.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np


def _song_beat_at(t: float, beats: list[float]) -> float:
    b = np.asarray(beats, float)
    if len(b) < 2:
        return 0.0
    i = int(np.clip(np.searchsorted(b, t, side="right") - 1, 0, len(b) - 2))
    return float(i + (t - b[i]) / max(1e-9, b[i + 1] - b[i]))


def _beats_to_sec(beats: list[float] | np.ndarray, x: float) -> float:
    b = np.asarray(beats, float)
    if len(b) < 2:
        return float(x)
    if x <= 0:
        return float(b[0] + x * (b[1] - b[0]))
    if x >= len(b) - 1:
        return float(b[-1] + (x - (len(b) - 1)) * (b[-1] - b[-2]))
    j = int(np.floor(x))
    return float(b[j] + (x - j) * (b[j + 1] - b[j]))


def _sec_to_beat(beats: list[float] | np.ndarray, t: float) -> float:
    b = np.asarray(beats, float)
    if len(b) < 2:
        return float(t)
    if t <= b[0]:
        return float((t - b[0]) / max(1e-9, b[1] - b[0]))
    if t >= b[-1]:
        return float(len(b) - 1 + (t - b[-1]) / max(1e-9, b[-1] - b[-2]))
    i = int(np.searchsorted(b, t, side="right") - 1)
    return float(i + (t - b[i]) / max(1e-9, b[i + 1] - b[i]))


class Coords:
    """Project beat <-> raw song beat <-> audio seconds for one project."""

    def __init__(self, tempo: dict, *, start_bar: int = 5, audio_shift_ms: float = 0.0):
        self.beats = [float(x) for x in (tempo.get("beats") or [])]
        self.bpb = int(tempo.get("beats_per_bar") or 4)
        self.phase = int(tempo.get("phase") or 0)
        self.bpm = float(tempo.get("bpm") or 120.0)
        self.start_bar = max(1, int(start_bar))
        self.audio_shift_ms = float(audio_shift_ms or 0.0)
        self.beat0 = _song_beat_at(0.0, self.beats)
        p = float(self.phase)
        pickup = (p - self.beat0) % self.bpb
        if pickup > self.bpb - 1e-9:
            pickup = 0.0
        target = self.bpb * (self.start_bar - 1)
        self.base_start = target + ((self.bpb - (target + pickup) % self.bpb) % self.bpb)
        self.shift = self.beat0 - self.base_start

    def to_song_beat(self, project_beat: float) -> float:
        return float(project_beat) + self.shift

    def to_project_beat(self, song_beat: float) -> float:
        return float(song_beat) - self.shift

    def to_seconds(self, project_beat: float) -> float:
        return _beats_to_sec(self.beats, self.to_song_beat(project_beat))

    def from_seconds(self, seconds: float) -> float:
        return self.to_project_beat(_sec_to_beat(self.beats, float(seconds)))

    def song_seconds(self, song_beat: float) -> float:
        return _beats_to_sec(self.beats, float(song_beat))

    def bar_beat(self, project_beat: float) -> tuple[int, float]:
        pb = float(project_beat)
        bar = int(np.floor(pb / self.bpb + 1e-9)) + 1
        if bar < 1:
            bar = 1
        return bar, round(pb - (bar - 1) * self.bpb + 1.0, 3)

    def bar_range(self, bar_start: int | None = None, bar_end: int | None = None) -> tuple[float, float]:
        """Project-beat interval [start, end) for inclusive 1-based bars."""
        b0 = max(1, int(bar_start or 1))
        b1 = int(bar_end) if bar_end else None
        lo = (b0 - 1) * self.bpb
        hi = b1 * self.bpb if b1 else None
        return lo, hi  # type: ignore[return-value]

    def total_bars(self) -> int:
        if not self.beats or len(self.beats) < 2:
            return 0
        end_song_beat = len(self.beats) - 1
        end_project = self.to_project_beat(end_song_beat)
        return max(0, int(np.floor(end_project / self.bpb)))


def load_coords(project_dir: Path) -> Coords:
    """Build Coords from analysis/tempo.json + run_options.json in a project folder."""
    pd = Path(project_dir)
    tempo = {}
    try:
        tempo = json.loads((pd / "analysis" / "tempo.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        tempo = {}
    opts = {}
    try:
        opts = json.loads((pd / "analysis" / "run_options.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        opts = {}
    start_bar = int(opts.get("start_bar") or tempo.get("start_bar") or 5)
    shift_ms = float(opts.get("audio_shift_ms") or 0.0)
    return Coords(tempo, start_bar=start_bar, audio_shift_ms=shift_ms)


def project_tempo_dict(project_dir: Path) -> dict:
    try:
        return json.loads((Path(project_dir) / "analysis" / "tempo.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
