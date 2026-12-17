"""Audio-evidence articulation detection for transcription (currently bass slides / glissando).

A bass slide is a continuous pitch glide between two notes without a new pluck: the frame-level
F0 contour (SwiftF0) moves monotonically by >= 0.8 semitone within 40-500 ms at >= 8 semitones/s,
starts and ends on stable pitches, and the onset envelope has no re-attack inside the glide. When a
glide connects two quantised notes, the target note is tagged `slide_from=<source pitch>` and the
source note gets legato duration up to the target's start; MIDI writers turn the tag into a real
pitch-bend ramp (the preview audio then glides too) and the score gets a glissando marking.
"""

from __future__ import annotations

from pathlib import Path

import librosa
import numpy as np

from . import pitch

SLIDE_MIN_SPAN = 0.8       # semitones across the glide
SLIDE_MIN_SPEED = 8.0      # semitones / second ("fast slide")
SLIDE_MIN_DUR = 0.04       # seconds
SLIDE_MAX_DUR = 0.50       # seconds
SLIDE_MAX_STEP = 2.2       # max F0 jump between consecutive frames (reject octave glitches)
SLIDE_STABLE_FRAMES = 5    # frames of stable pitch required before / after
SLIDE_CONF_MIN = 0.35
SLIDE_MATCH_PITCH = 1.5    # semitones tolerance when matching glide ends to quantised notes
SLIDE_MATCH_TIME = 0.18    # seconds tolerance around glide start / end


def _onset_env(audio_path: Path, sr: int = 22050, hop: int = 128) -> tuple[np.ndarray, np.ndarray]:
    y, _ = librosa.load(str(audio_path), sr=sr, mono=True)
    env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop, n_fft=1024)
    return librosa.times_like(env, sr=sr, hop_length=hop), env


def find_glides(audio_path: Path) -> list[dict]:
    """Detect continuous monotonic F0 glides without an interior onset (raw evidence)."""
    ts, midi, conf, loud = pitch.f0_frames(audio_path, fmin=25, fmax=400)
    if len(ts) < 4:
        return []
    ots, oenv = _onset_env(audio_path)
    good = np.isfinite(midi) & (conf >= SLIDE_CONF_MIN) & np.isfinite(loud)
    lf = loud[np.isfinite(loud)]
    if len(lf):
        good &= loud > float(np.percentile(lf, 25)) - 3.0
    d = np.diff(midi)
    n = len(ts)
    out: list[dict] = []
    i = 0
    while i < n - 1:
        if not (good[i] and good[i + 1]):
            i += 1
            continue
        step = float(d[i])
        if abs(step) < 0.03 or abs(step) > SLIDE_MAX_STEP:
            i += 1
            continue
        sign = float(np.sign(step))
        j = i + 1
        while j < n - 1:
            if not good[j + 1]:
                break
            s2 = float(d[j])
            if s2 * sign < 0.02 or abs(s2) > SLIDE_MAX_STEP:
                break
            j += 1
        dur = float(ts[j] - ts[i])
        span = float(midi[j] - midi[i])
        if abs(span) >= SLIDE_MIN_SPAN and SLIDE_MIN_DUR <= dur <= SLIDE_MAX_DUR and j - i >= 3:
            speed = abs(span) / max(dur, 1e-6)
            if speed >= SLIDE_MIN_SPEED:
                pre = midi[max(0, i - SLIDE_STABLE_FRAMES): i + 1]
                post = midi[j: min(n, j + SLIDE_STABLE_FRAMES + 1)]
                pre_ok = len(pre) >= 2 and abs(float(np.median(pre)) - float(midi[i])) <= 0.5
                post_ok = len(post) >= 2 and abs(float(np.median(post)) - float(midi[j])) <= 0.5
                if pre_ok and post_ok:
                    # A re-plucked note change makes an onset peak INSIDE the pitch transition; a real
                    # slide only has the attack at its start (if any), so the interior onset strength
                    # must stay under the start attack / song baseline.
                    m = (ots >= float(ts[i]) + 0.015) & (ots <= float(ts[j]) + 0.03)
                    inner_on = float(oenv[m].max()) if m.any() else 0.0
                    ms = (ots >= float(ts[i]) - 0.03) & (ots <= float(ts[i]) + 0.02)
                    start_on = float(oenv[ms].max()) if ms.any() else 0.0
                    p75 = float(np.percentile(oenv, 75))
                    if inner_on <= max(start_on * 0.8, p75 * 0.8):
                        out.append({"t0": float(ts[i]), "t1": float(ts[j]), "p0": float(midi[i]),
                                    "p1": float(midi[j]), "dur": dur, "speed": speed})
        i = j + 1 if j > i else i + 1
    return out


def _beat_seconds(tempo, beat: float) -> float:
    beats = np.asarray(tempo.beats, float)
    if len(beats) < 2:
        return 0.5
    i = int(np.clip(np.floor(beat), 0, len(beats) - 2))
    return float(max(1e-3, beats[i + 1] - beats[i]))


def detect_bass_slides(notes: list[pitch.PitchNote], audio_path: Path, tempo) -> tuple[list[pitch.PitchNote], dict]:
    """Match detected glides to quantised bass notes; tag slide_from/slide_to and legato."""
    glides = find_glides(audio_path)
    report: dict = {"glides": len(glides), "slides": 0, "matched": 0, "details": []}
    if not glides or not notes:
        return notes, report
    beats = np.asarray(tempo.beats, float)

    def t_of(n: pitch.PitchNote) -> float:
        return pitch._beat_to_time(beats, float(n.start_beat or 0.0))

    def end_t_of(n: pitch.PitchNote) -> float:
        return pitch._beat_to_time(beats, float(n.start_beat or 0.0) + float(n.duration_beats or 0.0))

    order = sorted(range(len(notes)), key=lambda k: (notes[k].start_beat or 0.0, notes[k].pitch))
    used_targets: set[int] = set()
    best_by_target: dict[int, tuple[float, dict, int, int]] = {}
    for g in glides:
        p0, p1 = g["p0"], g["p1"]
        # target note: onset near the glide end, pitch near the arrival pitch
        tgt_idx, tgt_dt = None, 1e9
        for k in order:
            n = notes[k]
            ts_ = t_of(n)
            dt_ = abs(ts_ - (g["t1"] - 0.04))
            if dt_ <= SLIDE_MATCH_TIME and abs(int(n.pitch) - round(p1)) <= SLIDE_MATCH_PITCH:
                if dt_ < tgt_dt:
                    tgt_idx, tgt_dt = k, dt_
        if tgt_idx is None:
            continue
        tgt = notes[tgt_idx]
        tgt_start = t_of(tgt)
        # source note: sounding at glide start, pitch near the departure pitch, earlier than target
        src_idx, src_dt = None, 1e9
        for k in order:
            if k == tgt_idx:
                continue
            n = notes[k]
            if (n.start_beat or 0.0) >= (tgt.start_beat or 0.0):
                continue
            if abs(int(n.pitch) - round(p0)) > SLIDE_MATCH_PITCH:
                continue
            ns, ne = t_of(n), end_t_of(n)
            if ne < g["t0"] - 0.12 or ns > g["t0"] + 0.10:
                continue
            dt_ = abs(ne - g["t0"])
            if dt_ < src_dt:
                src_idx, src_dt = k, dt_
        if src_idx is None:
            continue
        src = notes[src_idx]
        span = abs(int(tgt.pitch) - int(src.pitch))
        if span < 1 or span > 12:
            continue
        # keep the strongest glide per target note
        prev = best_by_target.get(tgt_idx)
        if prev is None or g["speed"] > prev[0]:
            best_by_target[tgt_idx] = (g["speed"], g, src_idx, src_idx)
    drop: set[int] = set()
    for tgt_idx, (_speed, g, src_idx, _x) in sorted(best_by_target.items()):
        tgt = notes[tgt_idx]
        src = notes[src_idx]
        tgt_start = t_of(tgt)
        slide_beats = g["dur"] / _beat_seconds(tempo, float(tgt.start_beat or 0.0))
        max_beats = max(1.0 / 24.0, float(tgt.start_beat or 0.0) - float(src.start_beat or 0.0) - 1.0 / 24.0)
        slide_beats = float(np.clip(slide_beats, 1.0 / 24.0, min(0.5, max_beats)))
        tgt.slide_from = int(src.pitch)
        tgt.slide_beats = round(slide_beats, 4)
        src.slide_to = int(tgt.pitch)
        # Notes between the source and target are the quantiser's steps of the glide itself (e.g. a
        # short intermediate 36 between 34 and 39, or 55 between 54 and 56). Left in place they make
        # the slide sound like short plucked notes instead of one continuous bend, and prevent the
        # source from being held into the arrival. Drop only notes whose pitch is strictly between
        # the two endpoints; repeated source/target pitches are real re-plucks and stay.
        between = [k for k in order if (notes[k].start_beat or 0.0) > (src.start_beat or 0.0)
                   and k != tgt_idx and (notes[k].start_beat or 0.0) < (tgt.start_beat or 0.0)]
        lo, hi = sorted((int(src.pitch), int(tgt.pitch)))
        transit = [k for k in between if lo < int(notes[k].pitch) < hi]
        transit_ids = {id(notes[k]) for k in transit}
        drop.update(id(notes[k]) for k in transit)
        remaining = [k for k in between if id(notes[k]) not in transit_ids]
        extended = False
        if not remaining:
            gap_s = tgt_start - end_t_of(src)
            max_gap_s = 0.30 if transit else 0.13
            if 0.0 < gap_s <= max_gap_s:
                new_dur = float(tgt.start_beat or 0.0) - float(src.start_beat or 0.0)
                if new_dur > float(src.duration_beats or 0.0):
                    src.duration_beats = round(new_dur, 6)
                    src.end = max(float(src.end or 0.0), tgt_start)
                    extended = True
        used_targets.add(tgt_idx)
        report["slides"] += 1
        report["transit_removed"] = report.get("transit_removed", 0) + len(transit)
        report["details"].append({
            "time": round(tgt_start, 3), "beat": round(float(tgt.start_beat or 0.0), 3),
            "from_pitch": int(src.pitch), "to_pitch": int(tgt.pitch),
            "glide_s": round(g["dur"], 3), "speed_st_s": round(g["speed"], 1),
            "slide_beats": round(slide_beats, 3), "legato_extended": extended,
            "transit_notes": len(remaining), "transit_removed": len(transit),
        })
    report["matched"] = len(used_targets)
    if drop:
        notes = [n for n in notes if id(n) not in drop]
    return notes, report
