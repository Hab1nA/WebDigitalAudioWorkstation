"""Transcription: beat tracking, the tempo map, and section markers.

The tempo map is the song's own (core.tempo), fitted on the drum stem when there is one, else on the tracker's beats.
Beat times stay in absolute audio time; the pipeline places the audio (and MIDI) relative to the first full bar.
Sections come from the song's own marker log when there is one, otherwise from a conservative self-similarity split.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import librosa
import numpy as np

from ..core import audiofile, beats as beats_mod, editlog, tempo as tempo_mod
from ..parts.drums import transcribe
from ..parts.drums.events import Hit, Transcription


def _snap_bpm(bpm: float) -> float:
    """Snap a fitted BPM to an integer / half / quarter when it is within 0.03 BPM (a tracker fit, not a real change)."""
    for grid in (1.0, 0.5, 0.25):
        v = round(bpm / grid) * grid
        if abs(bpm - v) <= 0.05:
            return float(v)
    return round(float(bpm), 2)


@dataclass
class TempoResult:
    beats: list[float]
    downbeats: list[float]
    tempo: tempo_mod.TempoMap
    bars: list[dict]
    hits: list[Hit]
    duration: float
    origin: float = 0.0  # kept for compatibility; 0 means absolute audio time
    warnings: list[str] = field(default_factory=list)

    @property
    def bpm(self) -> float | None:
        return self.tempo.bpm

    @property
    def beats_per_bar(self) -> int:
        return self.tempo.beats_per_bar

    def beat_at(self, t: float) -> float:
        """Musical position (beats, 0-based) of an audio time. Linear inside a beat."""
        b = np.asarray(self.beats, float)
        if len(b) < 2:
            return 0.0
        i = int(np.clip(np.searchsorted(b, t, side="right") - 1, 0, len(b) - 2))
        return float(i + (t - b[i]) / max(1e-9, b[i + 1] - b[i]))

    def bar_index(self, t: float) -> int:
        starts = np.asarray([x["start"] for x in self.bars], float)
        return int(np.clip(np.searchsorted(starts, t, side="right") - 1, 0, max(0, len(starts) - 1)))

    def tempo_points(self) -> list[tuple[int, float]]:
        """(beat index, bpm) with tempo changes collapsed; beat 0 always present.
        BPMs very close to an integer/half/quarter are snapped so a song at 197 BPM does not show 196.995."""
        b = np.asarray(self.beats, float)
        if len(b) < 2:
            return [(0, 120.0)]
        out: list[tuple[int, float]] = []
        for i in range(len(b) - 1):
            bpm = _snap_bpm(round(60.0 / max(1e-9, b[i + 1] - b[i]), 4))
            if not out or abs(out[-1][1] - bpm) > 0.005:
                out.append((i, bpm))
        return out or [(0, _snap_bpm(round(60.0 / (b[1] - b[0]), 4)))]

    def exact_tempo_points(self) -> list[tuple[int, float]]:
        """Time-accurate preview tempo map: snapped tempos for a stable constant grid (integer BPM),
        exact per-beat tempos for a tracked map (snapping each beat would drift the guide audio)."""
        if self.tempo.mode == "constant":
            return self.tempo_points()
        b = np.asarray(self.beats, float)
        if len(b) < 2:
            return [(0, 120.0)]
        return [(i, round(60.0 / max(1e-9, float(b[i + 1] - b[i])), 6)) for i in range(len(b) - 1)]


def analyze(mix_wav: Path, drums_wav: Path | None, out_dir: Path, *, source: Path | None = None) -> TempoResult:
    """Beat This! + ADTOF, then core.tempo.build; writes beats.json / drums_raw.json / tempo.json.

    For a drumscribe library source, the song's own tempo log (`tempo_edits.json` grid ops: tempo
    x2/half, bar-line shift, meter) is applied to the tracker beats before building the map, the same
    way the library's viewer/export does.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_beats, raw_downbeats = beats_mod.track_beats(mix_wav)
    bpb_override = None
    if source is not None:
        try:
            log_path = Path(source) / "tempo_edits.json"
            if log_path.exists():
                log = editlog.load_tempo(Path(source))
                g = editlog.grid_state(log)
                if g.get("scale", 1) != 1 or g.get("bar_shift", 0) or g.get("meter"):
                    raw_beats, raw_downbeats = editlog.apply_grid(
                        raw_beats, raw_downbeats, float(g.get("scale", 1)), int(g.get("bar_shift", 0)),
                        int(g.get("meter") or 4))
                if g.get("meter"):
                    bpb_override = int(g["meter"])
        except Exception:
            pass
    (out_dir / "beats.json").write_text(json.dumps(
        {"beats": [round(b, 4) for b in raw_beats], "downbeats": [round(d, 4) for d in raw_downbeats]}), encoding="utf-8")
    hits: list[Hit] = []
    warnings: list[str] = []
    if drums_wav is not None:
        try:
            act = transcribe.activations(drums_wav)
            hits = transcribe.pick_hits(act)
        except Exception as e:
            warnings.append(f"drum detection failed; tempo uses tracker beats only ({type(e).__name__}: {e})")
    duration = audiofile.duration(mix_wav)
    tm = tempo_mod.build(raw_beats, raw_downbeats, hits, duration, beats_per_bar=bpb_override)
    if not tm.beats:
        raise RuntimeError("Beat This! returned no beats")
    tr = Transcription(audio=str(mix_wav), hits=hits, beats=raw_beats, downbeats=raw_downbeats)
    tr.save(out_dir / "drums_raw.json")
    bars = tm.bar_list()
    payload = {
        "bpm": tm.bpm, "mode": tm.mode, "reason": tm.reason,
        "beats_per_bar": tm.beats_per_bar, "phase": tm.phase,
        "beats": [round(b, 4) for b in tm.beats],
        "downbeats": [round(d, 4) for d in raw_downbeats],
        "bars": [{"start": round(b["start"], 4), "end": round(b["end"], 4),
                  "beats": [round(x, 4) for x in b["beats"]]} for b in bars],
        "duration": round(duration, 4), "origin": 0.0,
        "hits": len(hits),
    }
    (out_dir / "tempo.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return TempoResult(beats=list(tm.beats), downbeats=list(raw_downbeats), tempo=tm, bars=bars,
                       hits=hits, duration=duration, origin=0.0, warnings=warnings)


def load_result(analysis_dir: Path) -> TempoResult:
    """Rebuild a TempoResult from saved analysis sidecars (tempo.json + drums_raw.json).

    Used by selective stage re-runs and agent tools that need the pipeline's tempo object
    without re-running beat tracking.
    """
    analysis_dir = Path(analysis_dir)
    d = json.loads((analysis_dir / "tempo.json").read_text(encoding="utf-8"))
    tm = tempo_mod.TempoMap(beats=[float(x) for x in d.get("beats") or []],
                  phase=int(d.get("phase") or 0), beats_per_bar=int(d.get("beats_per_bar") or 4),
                  mode=str(d.get("mode") or "none"), reason=str(d.get("reason") or ""))
    bars = [{"start": float(b["start"]), "end": float(b["end"]),
             "beats": [float(x) for x in b.get("beats") or []]} for b in (d.get("bars") or tm.bar_list())]
    hits: list[Hit] = []
    raw_path = analysis_dir / "drums_raw.json"
    if raw_path.is_file():
        try:
            hits = Transcription.load(raw_path).hits
        except Exception:
            hits = []
    return TempoResult(beats=[float(x) for x in d.get("beats") or []],
                       downbeats=[float(x) for x in d.get("downbeats") or []],
                       tempo=tm, bars=bars, hits=hits, duration=float(d.get("duration") or 0.0),
                       origin=float(d.get("origin") or 0.0), warnings=[])


def _letters(n: int) -> list[str]:
    out, i = [], 0
    while len(out) < n:
        out.append(chr(ord("A") + i % 26) + ("" if i < 26 else str(i // 26 + 1)))
        i += 1
    return out


def manual_markers(source: Path, bars: list[dict]) -> list[dict]:
    """The song's own marker log (a library song has one); [] when it has none."""
    p = source / "tempo_edits.json"
    if not p.exists() or not bars:
        return []
    try:
        log = editlog.load_tempo(source)
        marks = editlog.markers(log, [b["start"] for b in bars])
    except Exception:
        return []
    return [{"bar": int(i), "name": str(name), "start": bars[int(i)]["start"]} for i, name in sorted(marks.items())
            if 0 <= int(i) < len(bars)]


def detect_sections(source: Path, mix_wav: Path, tempo: TempoResult) -> list[dict]:
    """Marker list {bar, name, start}. Manual markers win; otherwise a conservative clustering of the chroma."""
    manual = manual_markers(source, tempo.bars)
    if manual:
        return manual
    bars = tempo.bars
    if len(bars) < 8:
        return [{"bar": 0, "name": "A", "start": bars[0]["start"] if bars else 0.0}]
    try:
        y, sr = librosa.load(mix_wav, sr=22050, mono=True)
        chroma = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=512)
        beat_times = np.asarray([b for b in tempo.beats if 0 <= b <= tempo.duration], float)
        if len(beat_times) < 8:
            raise ValueError("too few beats")
        frames = librosa.time_to_frames(beat_times, sr=sr, hop_length=512)
        sync = librosa.util.sync(chroma, frames, aggregate=np.median)
        k = int(np.clip(round(tempo.duration / 25.0), 4, 10))
        k = min(k, max(2, sync.shape[1] - 1))
        bounds = librosa.segment.agglomerative(sync, k)
        # agglomerative returns left boundaries (column numbers), not labels
        bar_cuts = []
        for i in bounds:
            i = int(np.clip(int(i), 0, len(beat_times) - 1))
            b = tempo.bar_index(float(beat_times[i]))
            if not bar_cuts or b > bar_cuts[-1]:
                bar_cuts.append(b)
        if bar_cuts and bar_cuts[0] != 0:
            bar_cuts.insert(0, 0)
        # drop sections shorter than 4 bars (merge into the previous)
        merged = [bar_cuts[0]] if bar_cuts else [0]
        for b in bar_cuts[1:]:
            if b - merged[-1] >= 4:
                merged.append(b)
        names = _letters(len(merged))
        return [{"bar": b, "name": names[i], "start": bars[b]["start"]} for i, b in enumerate(merged)]
    except Exception:
        # conservative fallback: one marker every 16 bars, labelled in order
        step = max(8, int(round(16)))
        cuts = list(range(0, len(bars), step)) or [0]
        names = _letters(len(cuts))
        return [{"bar": b, "name": names[i], "start": bars[b]["start"]} for i, b in enumerate(cuts)]


def write_sections(path: Path, sections: list[dict]) -> None:
    path.write_text(json.dumps(sections, ensure_ascii=False, indent=1), encoding="utf-8")
