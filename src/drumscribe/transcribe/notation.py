"""Transcription: generic MIDI and MusicXML writers.

The drum part already has its own tempo-mapped writers. This module covers pitched monophonic parts (bass, lead
vocal) and a chord track: a MIDI file with tempo/markers, and a MusicXML score that MuseScore can engrave to PDF —
optionally as a 4-line bass tab with `<technical><string>/<fret>`.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

import mido

TPB = 480
DIV = 480
EPS = 1e-6

# (ticks at DIV=480/beat, type, dots, tuplet actual/normal), longest first. Covers the binary grid down to
# a 64th, dotted values, and the triplet/sextuplet grids the transcription pipeline quantises to, down to a 64th triplet
# (1/24 beat = 20 ticks, the 1/24-beat analysis cell of pitch.fill_active_gaps and the adaptive beats).
_DURATION_TICKS = [
    (1920, "whole", 0, None), (1440, "half", 1, None), (960, "half", 0, None),
    (720, "quarter", 1, None), (480, "quarter", 0, None),
    (360, "eighth", 1, None), (320, "quarter", 0, (3, 2)), (240, "eighth", 0, None),
    (180, "16th", 1, None), (160, "eighth", 0, (3, 2)), (120, "16th", 0, None),
    (80, "16th", 0, (3, 2)), (60, "32nd", 0, None), (40, "32nd", 0, (3, 2)),
    (30, "64th", 0, None), (20, "64th", 0, (3, 2)),
]
MIN_TICKS = _DURATION_TICKS[-1][0]  # 20 ticks = 1/24 beat; nothing on the grid is shorter than this
_PITCH_STEPS = [("C", 0), ("C", 1), ("D", 0), ("D", 1), ("E", 0), ("F", 0), ("F", 1),
                ("G", 0), ("G", 1), ("A", 0), ("A", 1), ("B", 0)]


@dataclass
class MidiNote:
    start_beat: float
    duration_beats: float
    pitch: int
    velocity: int = 90
    channel: int = 0
    string: int | None = None
    fret: int | None = None
    slide_from: int | None = None
    slide_to: int | None = None
    slide_beats: float | None = None


# Pitch-bend range (semitones) written as RPN 0,0 at the start of a track that contains slides.
SLIDE_BEND_RANGE = 12
SLIDE_BEND_CENTER = 8192


def _slide_events(notes: list[MidiNote], channel: int) -> list[tuple[int, int, mido.Message]]:
    """Pitch-wheel ramp events for notes tagged with slide_from (target of a bass slide)."""
    targets = [n for n in notes if n.slide_from is not None and int(n.pitch) != int(n.slide_from)]
    if not targets:
        return []
    ev: list[tuple[int, int, mido.Message]] = []
    ch = int(channel)
    # RPN pitch-bend sensitivity so slides up to an octave bend the right interval in any synth.
    for cc, val in ((101, 0), (100, 0), (6, SLIDE_BEND_RANGE), (38, 0), (101, 127), (100, 127)):
        ev.append((0, 0, mido.Message("control_change", channel=ch, control=cc, value=val)))
    for n in targets:
        on = max(0, round(n.start_beat * TPB))
        delta = max(-SLIDE_BEND_RANGE, min(SLIDE_BEND_RANGE, int(n.pitch) - int(n.slide_from)))
        if delta == 0:
            continue
        slide_beats = float(n.slide_beats or 0.25)
        slide_ticks = max(2, round(slide_beats * TPB))
        # Never bend before the departure note starts: if the slide is longer than the source note
        # the ramp must begin at the source note-on, not on whatever sounded before it.
        ch_n = int(n.channel or channel)
        src_on = [max(0, round(s.start_beat * TPB)) for s in notes
                  if s is not n and int(s.pitch) == int(n.slide_from) and int(s.channel or channel) == ch_n
                  and round(s.start_beat * TPB) <= on]
        start_tick = max(max(src_on) if src_on else 0, on - slide_ticks)
        end_tick = max(start_tick, on - 1) if on > start_tick else on
        steps = max(2, min(24, int(round(slide_ticks / 12)) + 1))
        final = int(round(SLIDE_BEND_CENTER + delta * 100 * SLIDE_BEND_CENTER / (SLIDE_BEND_RANGE * 100)))
        final = max(0, min(16383, final))
        sent: set[int] = set()
        for k in range(1, steps + 1):
            frac = k / steps
            tick = start_tick + round((end_tick - start_tick) * frac)
            if tick in sent or tick >= on:
                continue
            sent.add(tick)
            val = int(round(SLIDE_BEND_CENTER + (final - SLIDE_BEND_CENTER) * frac))
            ev.append((tick, 0, mido.Message("pitchwheel", channel=ch,
                                             pitch=max(-8192, min(8191, val - SLIDE_BEND_CENTER)))))
        # Reset the wheel just before the target note-on so the target sounds at its own pitch.
        ev.append((on, 1, mido.Message("pitchwheel", channel=ch, pitch=0)))
    return ev


def write_midi(notes: list[MidiNote], path: Path, tempo_points: list[tuple[float, float]],
               markers: list[tuple[int, str]] | None = None, name: str = "Track",
               beats_per_bar: int = 4, program: int | None = None, channel: int = 0) -> None:
    """A type-1 MIDI file with a tempo map, markers and an optional GM program change."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mid = mido.MidiFile(ticks_per_beat=TPB)
    meta, track = mido.MidiTrack(), mido.MidiTrack()
    mid.tracks += [meta, track]
    meta.append(mido.MetaMessage("track_name", name=name, time=0))
    meta.append(mido.MetaMessage("time_signature", numerator=beats_per_bar, denominator=4, time=0))
    events: list[tuple[int, int, mido.MetaMessage]] = []
    for beat, bpm in tempo_points or [(0, 120.0)]:
        events.append((round(beat * TPB), 0, mido.MetaMessage("set_tempo", tempo=int(60_000_000 / max(1.0, bpm)))))
    for beat, text in markers or []:
        events.append((round(beat * TPB), 1, mido.MetaMessage("marker", text=text)))
    last = 0
    for tick, _, msg in sorted(events, key=lambda x: (x[0], x[1])):
        meta.append(msg.copy(time=max(0, tick - last)))
        last = tick

    track.append(mido.MetaMessage("track_name", name=name, time=0))
    if program is not None:
        track.append(mido.Message("program_change", channel=int(channel), program=int(program), time=0))
    note_events: list[tuple[int, int, mido.Message]] = []
    for n in notes:
        on = max(0, round(n.start_beat * TPB))
        off = max(on + 1, round((n.start_beat + max(1 / 32, n.duration_beats)) * TPB))
        # At the same tick note_off must come before note_on. Otherwise a repeated same-pitch note
        # (e.g. quarter notes on bass) is silenced by the previous note's off immediately after its on,
        # turning every re-articulation into a zero-length click.
        note_events.append((on, 2, mido.Message("note_on", channel=int(n.channel or channel), note=int(n.pitch),
                                                velocity=int(max(1, min(127, n.velocity))))))
        note_events.append((off, 1, mido.Message("note_off", channel=int(n.channel or channel), note=int(n.pitch),
                                                 velocity=0)))
    note_events += _slide_events(notes, channel)
    last = 0
    for tick, _, msg in sorted(note_events, key=lambda x: (x[0], x[1])):
        track.append(msg.copy(time=max(0, tick - last)))
        last = tick
    meta.append(mido.MetaMessage("end_of_track", time=0))
    track.append(mido.MetaMessage("end_of_track", time=0))
    mid.save(path)


def write_multitrack_midi(parts: list[tuple[str, list[MidiNote], int | None, int]], path: Path,
                          tempo_points: list[tuple[float, float]],
                          markers: list[tuple[int, str]] | None = None, beats_per_bar: int = 4) -> None:
    """SMF1 with one track per part and a GM program change on each. Cubase can import this with
    Destination=Instrument Tracks to create instrument tracks and load presets in one step."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mid = mido.MidiFile(ticks_per_beat=TPB)
    meta = mido.MidiTrack()
    mid.tracks.append(meta)
    meta.append(mido.MetaMessage("track_name", name="Tempo", time=0))
    meta.append(mido.MetaMessage("time_signature", numerator=beats_per_bar, denominator=4, time=0))
    events: list[tuple[int, int, mido.MetaMessage]] = []
    for beat, bpm in tempo_points or [(0, 120.0)]:
        events.append((round(beat * TPB), 0, mido.MetaMessage("set_tempo", tempo=int(60_000_000 / max(1.0, bpm)))))
    for beat, text in markers or []:
        events.append((round(beat * TPB), 1, mido.MetaMessage("marker", text=text)))
    last = 0
    for tick, _, msg in sorted(events, key=lambda x: (x[0], x[1])):
        meta.append(msg.copy(time=max(0, tick - last)))
        last = tick
    meta.append(mido.MetaMessage("end_of_track", time=0))
    for name, notes, program, channel in parts:
        tr = mido.MidiTrack()
        mid.tracks.append(tr)
        tr.append(mido.MetaMessage("track_name", name=name, time=0))
        if program is not None:
            tr.append(mido.Message("program_change", channel=int(channel), program=int(program), time=0))
        ev: list[tuple[int, int, mido.Message]] = []
        for n in notes:
            on = max(0, round(n.start_beat * TPB))
            off = max(on + 1, round((n.start_beat + max(1 / 32, n.duration_beats)) * TPB))
            ev.append((on, 2, mido.Message("note_on", channel=channel, note=int(n.pitch),
                                           velocity=int(max(1, min(127, n.velocity))))))
            ev.append((off, 1, mido.Message("note_off", channel=channel, note=int(n.pitch), velocity=0)))
        ev += _slide_events(notes, channel)
        last = 0
        for tick, _, msg in sorted(ev, key=lambda x: (x[0], x[1])):
            tr.append(msg.copy(time=max(0, tick - last)))
            last = tick
        tr.append(mido.MetaMessage("end_of_track", time=0))
    mid.save(path)


def _split_ticks(ticks: int) -> list[tuple[int, str, int, tuple[int, int] | None]]:
    """Split an integer tick duration into notatable pieces, largest first. Exact for every multiple of
    MIN_TICKS (1/24 beat); a sub-MIN_TICKS remainder is float noise and is dropped."""
    left = max(0, int(ticks))
    out = []
    while left >= MIN_TICKS:
        for t, typ, dots, tup in _DURATION_TICKS:
            if t <= left:
                out.append((t, typ, dots, tup))
                left -= t
                break
    return out


def _align_ticks(t: int, typ: str, dots: int, tup: tuple[int, int] | None) -> int:
    """The metrical grid modulus on which a note value may start. A non-tuplet value must start on
    its own (undotted) binary grid; a tuplet value on its tuplet grid. Starting a binary value at a
    fractional beat (e.g. a quarter rest at 1/3 beat) crashes MuseScore's importer, so every piece is
    placed only at ticks where its value is metrically valid."""
    if tup is not None:
        return t
    if dots:
        # dotted value: base undotted duration (e.g. dotted half = 3/2 * 960 -> grid 960)
        return t * 2 // 3
    return t


def _split_span(start: int, end: int, grid: int = MIN_TICKS) -> list[tuple[int, str, int, tuple[int, int] | None]]:
    """Split the absolute-tick span [start, end) into metrically valid notatable pieces. Both ends
    are multiples of `grid` (20 ticks adaptive, 60 ticks binary-only). Each piece starts on the grid
    of its own note value, so ties/rests never land a binary value on a fractional-beat tick, and its
    duration is a multiple of `grid`, so the span is covered exactly (e.g. a 30-tick 64th is not
    allowed on the 20-tick adaptive grid because it would leave an unrepresentable remainder)."""
    pos = max(0, int(start))
    end = int(end)
    out = []
    while end - pos >= grid:
        rem = end - pos
        picked = None
        for t, typ, dots, tup in _DURATION_TICKS:
            if t > rem or t % grid != 0 or pos % _align_ticks(t, typ, dots, tup) != 0:
                continue
            # Tuplet pieces must also stay inside their beat: a triplet value straddling a beat
            # boundary after a different tuplet subdivision (e.g. 3:2 quarter at 2/3 beat) makes
            # MuseScore 4 crash. Intra-beat tuplets (e.g. eighth-triplet + quarter-triplet = 1 beat)
            # import fine.
            if tup is not None and (pos % DIV) + t > DIV:
                continue
            picked = (t, typ, dots, tup)
            break
        if picked is None:
            break  # unaligned remainder (cannot happen for grid-snapped spans)
        out.append(picked)
        pos += picked[0]
    return out


def _split_duration(d: float) -> list[tuple[float, str, int, tuple[int, int] | None]]:
    """Split a duration (beats) into representable pieces, largest first."""
    pieces = _split_ticks(int(round(float(d) * DIV)))
    return [(t / DIV, typ, dots, tup) for t, typ, dots, tup in pieces] or [(0.25, "16th", 0, None)]


def _pitch_xml(pitch: int) -> str:
    step, alter = _PITCH_STEPS[pitch % 12]
    octave = pitch // 12 - 1
    a = f"<alter>{alter}</alter>" if alter else ""
    return f"<pitch><step>{step}</step>{a}<octave>{octave}</octave></pitch>"


def _duration_xml(beats: float, typ: str, dots: int, tup: tuple[int, int] | None) -> str:
    dur = int(round(beats * DIV))
    tm = (f"<time-modification><actual-notes>{tup[0]}</actual-notes><normal-notes>{tup[1]}</normal-notes>"
          f"</time-modification>") if tup else ""
    return f"<duration>{dur}</duration>{tm}<type>{typ}</type>{'<dot/>' * dots}"


def _attributes(beats_per_bar: int, tab: bool, clef: str, key_fifths: int = 0) -> str:
    if tab:
        tuning = [("E", 0, 1), ("A", 0, 1), ("D", 0, 2), ("G", 0, 2)]
        lines = "".join(
            f'<staff-tuning line="{i + 1}"><tuning-step>{s}</tuning-step><tuning-octave>{o}</tuning-octave>'
            f"</staff-tuning>" for i, (s, _, o) in enumerate(tuning))
        c = ('<clef><sign>TAB</sign><line>5</line></clef>'
             f'<staff-details number="1"><staff-type>tab</staff-type><staff-lines>4</staff-lines>{lines}'
             "</staff-details>")
    elif clef == "bass":
        c = '<clef><sign>F</sign><line>4</line></clef>'
    else:
        c = '<clef><sign>G</sign><line>2</line></clef>'
    return (f"<attributes><divisions>{DIV}</divisions><key><fifths>{int(key_fifths)}</fifths></key>"
            f"<time><beats>{beats_per_bar}</beats><beat-type>4</beat-type></time>{c}</attributes>")


def _note(pitch: int, beats: float, typ: str, dots: int, tup: tuple[int, int] | None, *,
          tie_start: bool = False, tie_stop: bool = False, string: int | None = None,
          fret: int | None = None, tab: bool = False, chord: bool = False,
          tuplet_start: bool = False, tuplet_stop: bool = False,
          gliss_start: bool = False, gliss_stop: bool = False) -> str:
    tie = ('<tie type="start"/>' if tie_start else "") + ('<tie type="stop"/>' if tie_stop else "")
    tech = ""
    if tab and string is not None and fret is not None:
        tech = f"<technical><string>{string}</string><fret>{fret}</fret></technical>"
    tied = ""
    if tie_start and tie_stop:
        tied = '<tied type="start"/><tied type="stop"/>'
    elif tie_start:
        tied = '<tied type="start"/>'
    elif tie_stop:
        tied = '<tied type="stop"/>'
    tup_nt = ('<tuplet type="start"/>' if tuplet_start else '') + (
        '<tuplet type="stop"/>' if tuplet_stop else '')
    gliss = ('<glissando type="start" number="1"/>' if gliss_start else '') + (
        '<glissando type="stop" number="1"/>' if gliss_stop else '')
    notations = f"<notations>{tied}{tup_nt}{gliss}{tech}</notations>" if (tied or tup_nt or gliss or tech) else ""
    tm = (f"<time-modification><actual-notes>{tup[0]}</actual-notes><normal-notes>{tup[1]}</normal-notes>"
          f"</time-modification>") if tup else ""
    staff = "<staff>1</staff>" if tab else ""
    # MusicXML requires <chord/> before <pitch>; it says "sounds with the previous note", not "after it".
    ch = "<chord/>" if chord else ""
    # MusicXML 3.1 <note> child order: (chord?, pitch/rest, duration, tie*, voice?, type?, dot*,
    # time-modification?, staff?, notations*). Strict validators/importers expect this order.
    return (f"<note>{ch}{_pitch_xml(pitch)}<duration>{int(round(beats * DIV))}</duration>{tie}"
            f"<voice>1</voice><type>{typ}</type>{'<dot/>' * dots}{tm}{staff}{notations}</note>")


def _rest(beats: float, typ: str, dots: int, tup: tuple[int, int] | None, *,
          tuplet_start: bool = False, tuplet_stop: bool = False) -> str:
    tm = (f"<time-modification><actual-notes>{tup[0]}</actual-notes><normal-notes>{tup[1]}</normal-notes>"
          f"</time-modification>") if tup else ""
    tup_nt = ('<tuplet type="start"/>' if tuplet_start else '') + (
        '<tuplet type="stop"/>' if tuplet_stop else '')
    notations = f"<notations>{tup_nt}</notations>" if tup_nt else ""
    return (f"<note><rest/><duration>{int(round(beats * DIV))}</duration><voice>1</voice>"
            f"<type>{typ}</type>{'<dot/>' * dots}{tm}{notations}</note>")


_HARMONY_ROOTS = [("C", 0), ("C", 1), ("D", 0), ("E", -1), ("E", 0), ("F", 0),
                   ("F", 1), ("G", 0), ("A", -1), ("A", 0), ("B", -1), ("B", 0)]
_HARMONY_ROOTS_SHARP = [("C", 0), ("C", 1), ("D", 0), ("D", 1), ("E", 0), ("F", 0),
                        ("F", 1), ("G", 0), ("G", 1), ("A", 0), ("A", 1), ("B", 0)]
_HARMONY_ROOTS_FLAT = [("C", 0), ("D", -1), ("D", 0), ("E", -1), ("E", 0), ("F", 0),
                       ("G", -1), ("G", 0), ("A", -1), ("A", 0), ("B", -1), ("B", 0)]
_PC_OF_STEP = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_HARMONY_KINDS = {"maj": "major", "min": "minor", "7": "dominant", "maj7": "major-seventh",
                  "min7": "minor-seventh", "dim": "diminished", "sus4": "suspended-fourth"}


def _harmony_xml(root: int, quality: str, symbol: str, key_fifths: int = 0) -> str:
    pc = int(root) % 12
    step = alter = None
    # Prefer the root spelling already present in the printed symbol (e.g. "Dbm" in a flat key,
    # "G#m" in a sharp key) when it agrees with the root pitch class; otherwise fall back to the
    # key signature's sharp/flat convention.
    m = re.match(r"^([A-G])([#b]?)", symbol or "")
    if m:
        cand_step = m.group(1)
        cand_alter = {"": 0, "#": 1, "b": -1}[m.group(2)]
        if (_PC_OF_STEP[cand_step] + cand_alter) % 12 == pc:
            step, alter = cand_step, cand_alter
    if step is None:
        table = _HARMONY_ROOTS_FLAT if key_fifths < 0 else (
            _HARMONY_ROOTS_SHARP if key_fifths > 0 else _HARMONY_ROOTS)
        step, alter = table[pc]
    a = f"<root-alter>{alter}</root-alter>" if alter else ""
    kind = _HARMONY_KINDS.get(quality, "major")
    return (f'<harmony placement="above"><root><root-step>{step}</root-step>{a}</root>'
            f'<kind text="{escape(symbol)}">{kind}</kind></harmony>')


def _rehearsal_xml(text: str) -> str:
    return ('<direction placement="above"><direction-type>'
            f'<rehearsal enclosure="rectangle">{escape(text)}</rehearsal>'
            '</direction-type></direction>')


def _with_offset(xml: str, delta_ticks: int) -> str:
    """Position a <harmony>/<direction> event `delta_ticks` after the current musical position
    using MusicXML <offset> (in divisions), so a sustained note never needs to be split just to
    place a chord symbol or rehearsal mark at its exact tick."""
    if not delta_ticks:
        return xml
    if xml.endswith("</harmony>"):
        return xml[:-len("</harmony>")] + f"<offset>{int(delta_ticks)}</offset></harmony>"
    if xml.endswith("</direction>"):
        return xml[:-len("</direction>")] + f"<offset>{int(delta_ticks)}</offset></direction>"
    return xml


def _emit_markers(body: list, harmony_at: dict[int, list[str]], marks_at: dict[int, list[str]],
                  start: int, end: int) -> None:
    """Append raw harmony/rehearsal XML whose ticks fall in [start, end), with offsets relative
    to `start` (the current musical position before the next note/rest)."""
    ticks = sorted({t for t in harmony_at if start <= t < end}
                   | {t for t in marks_at if start <= t < end})
    for t in ticks:
        for hx in marks_at.pop(t, []):
            body.append(_with_offset(hx, t - start))
        for hx in harmony_at.pop(t, []):
            body.append(_with_offset(hx, t - start))


def _flush_markers(body: list, harmony_at: dict[int, list[str]], marks_at: dict[int, list[str]]) -> None:
    for t in sorted(set(harmony_at) | set(marks_at)):
        body.extend(marks_at.pop(t, []))
        body.extend(harmony_at.pop(t, []))


def _emit_rests(body: list, harmony_at: dict[int, list[str]], t0: int, t1: int,
                marks_at: dict[int, list[str]] | None = None, grid: int = MIN_TICKS) -> None:
    """Emit rests covering [t0, t1) and place harmony/marks inside the gap using <offset> so the
    rest itself is not fragmented at chord/marker ticks."""
    marks_at = marks_at or {}
    pos = t0
    for t, typ, dots, tup in _split_span(t0, t1, grid):
        _emit_markers(body, harmony_at, marks_at, pos, pos + t)
        body.append(("rest", t / DIV, typ, dots, tup))
        pos += t
    if pos < t1:  # unaligned remainder safety (grid-snapped spans reach t1 exactly)
        _emit_markers(body, harmony_at, marks_at, pos, t1)
        rem = t1 - pos
        if rem > 0:
            body.append(("rest", rem / DIV, "64th", 1, None))


def _render_body(items: list) -> str:
    """Serialize a measure body: raw XML strings pass through; note/rest entries get explicit
    MusicXML `<tuplet type="start|stop">` markings. MuseScore 4 crashes when mixed tuplet
    subdivisions (e.g. triplet eighth + triplet sixteenth in one beat) have only
    `<time-modification>`; grouping each contiguous same-beat tuplet run with start/stop fixes the
    import and gives the engraved score proper triplet brackets."""
    info: dict[int, tuple[int, int, tuple[int, int] | None, bool]] = {}
    pos = 0
    order: list[int] = []
    for i, it in enumerate(items):
        if isinstance(it, str):
            continue
        if it[0] == "rest":
            _, beats, typ, dots, tup = it
            dur = int(round(beats * DIV))
            info[i] = (pos, dur, tup, False)
            order.append(i)
            pos += dur
        else:
            _, d = it
            dur = int(round(d["beats"] * DIV))
            chord = bool(d.get("chord"))
            info[i] = (pos, dur, d.get("tup"), chord)
            if not chord:
                order.append(i)
                pos += dur
    flags: dict[int, list[bool]] = {}
    group: list[int] = []
    gtup = gbeat = None

    def close() -> None:
        nonlocal group
        if group:
            flags.setdefault(group[0], [False, False])[0] = True
            flags.setdefault(group[-1], [False, False])[1] = True
            group = []

    for i in order:
        p, _dur, tup, _chord = info[i]
        if tup is None:
            close()
            gtup = gbeat = None
            continue
        beat = p // DIV
        if group and tup == gtup and beat == gbeat:
            group.append(i)
        else:
            close()
            group = [i]
            gtup, gbeat = tup, beat
    close()
    out: list[str] = []
    for i, it in enumerate(items):
        if isinstance(it, str):
            out.append(it)
            continue
        st, sp = flags.get(i, [False, False])
        if it[0] == "rest":
            out.append(_rest(it[1], it[2], it[3], it[4], tuplet_start=st, tuplet_stop=sp))
        else:
            d = it[1]
            out.append(_note(d["pitch"], d["beats"], d["typ"], d["dots"], d["tup"],
                             tie_start=d.get("tie_start", False), tie_stop=d.get("tie_stop", False),
                             string=d.get("string"), fret=d.get("fret"), tab=d.get("tab", False),
                             chord=d.get("chord", False), tuplet_start=st, tuplet_stop=sp,
                             gliss_start=d.get("gliss_start", False), gliss_stop=d.get("gliss_stop", False)))
    return "".join(out)


def _events_for_bar(notes: list[MidiNote], bar_start: float, bar_end: float) -> list[dict]:
    out = []
    for n in notes:
        s, e = n.start_beat, n.start_beat + n.duration_beats
        if e <= bar_start + EPS or s >= bar_end - EPS:
            continue
        piece_s, piece_e = max(s, bar_start), min(e, bar_end)
        out.append({"start": piece_s - bar_start, "dur": piece_e - piece_s, "pitch": n.pitch,
                    "string": n.string, "fret": n.fret,
                    "slide_start": n.slide_to is not None, "slide_stop": n.slide_from is not None,
                    "tie_stop": s < bar_start - EPS, "tie_start": e > bar_end + EPS})
    out.sort(key=lambda x: (x["start"], x["pitch"]))
    return out


def _tempo_direction(bpm: float, show_metronome: bool) -> str:
    bpm = float(bpm)
    if show_metronome:
        return ('<direction placement="above"><direction-type><metronome><beat-unit>quarter</beat-unit>'
                f'<per-minute>{bpm:g}</per-minute></metronome></direction-type><sound tempo="{bpm:g}"/></direction>')
    return f'<direction><sound tempo="{bpm:g}"/></direction>'


def _part_list(title: str, *, program: int | None, channel: int) -> str:
    inst = ""
    if program is not None:
        inst = (f'<score-instrument id="P1-I1"><instrument-name>{escape(title)}</instrument-name>'
                "</score-instrument>"
                f'<midi-instrument id="P1-I1"><midi-channel>{channel + 1}</midi-channel>'
                f"<midi-program>{program + 1}</midi-program><volume>80</volume><pan>0</pan></midi-instrument>")
    return f'<score-part id="P1"><part-name>{escape(title)}</part-name>{inst}</score-part>'


def _bpm_at(tempo_points: list[tuple[float, float]] | None, beat: float, default: float | None) -> float | None:
    if tempo_points:
        cur = sorted(tempo_points)
        val = cur[0][1] if cur[0][0] <= beat + EPS else None
        for b, v in cur:
            if b > beat + EPS:
                break
            val = v
        if val is not None:
            return float(val)
    return float(default) if default is not None else None


def write_musicxml(notes: list[MidiNote], path: Path, title: str, *, beats_per_bar: int = 4,
                   tab: bool = False, clef: str = "treble", key_fifths: int = 0,
                   bpm: float | None = None, tempo_points: list[tuple[float, float]] | None = None,
                   program: int | None = None, channel: int = 0, polyphonic: bool = False,
                   chord_labels: list[tuple[float, int, str, str]] | None = None,
                   marks: list[tuple[float, str]] | None = None,
                   binary_only: bool = False) -> None:
    """A score with one voice (or block chords), proper durations / ties / triplets.

    `bpm` / `tempo_points` make the file self-contained for MuseScore playback: without them MuseScore uses 120 BPM
    regardless of the project's tempo. `program` is a 0-based GM program (bass 33, voice 53, piano 0). `polyphonic`
    writes simultaneous notes with `<chord/>`, which the monophonic path would drop to the lowest note.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    # Globally snap every note/harmony boundary to the notation grid BEFORE splitting into bars:
    # a fractional project shift (e.g. phase 0, beat0=0.00275) puts events a sub-tick before a bar
    # line; per-bar snapping alone would drop that event from both bars. Bars are exact multiples
    # of the grid (1920 ticks / 20 or 60), so the measures stay gapless and exact.
    snap = 60 if binary_only else MIN_TICKS
    snapped_notes: list[MidiNote] = []
    for n in notes:
        st_t = int(round(n.start_beat * DIV / snap)) * snap
        en_t = int(round((n.start_beat + n.duration_beats) * DIV / snap)) * snap
        if en_t <= 0:
            continue  # note ends before the score begins: nothing to engrave
        if st_t < 0:
            # A note starting before the score is clipped to the downbeat of bar 1; the clipped
            # first piece must not carry an orphan tie-stop (there is no preceding tied note).
            st_t = 0
        if en_t - st_t < snap:
            en_t = st_t + snap
        snapped_notes.append(MidiNote(start_beat=st_t / DIV, duration_beats=(en_t - st_t) / DIV,
                                      pitch=n.pitch, velocity=n.velocity, channel=n.channel,
                                      string=n.string, fret=n.fret,
                                      slide_from=n.slide_from, slide_to=n.slide_to,
                                      slide_beats=n.slide_beats))
    notes = snapped_notes
    if chord_labels:
        chord_labels = [(round(float(hb) * DIV / snap) * snap / DIV, hr, hq, hs)
                        for hb, hr, hq, hs in chord_labels]
    norm_marks: list[tuple[float, str]] = []
    for mb, text in marks or []:
        mb = float(mb)
        # A section marker a few milliseconds before a bar line (fractional project shift) belongs
        # to that bar line in the engraved score; genuine mid-bar markers stay at their tick.
        near = round(mb / beats_per_bar) * beats_per_bar
        if abs(mb - near) <= 0.02:
            mb = near
        norm_marks.append((round(mb * DIV / snap) * snap / DIV, str(text)))
    marks = norm_marks
    end = max((n.start_beat + n.duration_beats for n in notes), default=beats_per_bar)
    n_bars = max(1, int(math.ceil((end - EPS) / beats_per_bar)))
    if chord_labels:
        # A chord symbol after the last note (or in a measure with only rests) still needs its measure.
        n_bars = max(n_bars, int(math.floor(max(float(hb) for hb, *_ in chord_labels) / beats_per_bar)) + 1)
    if marks:
        n_bars = max(n_bars, int(math.floor(max(mb for mb, _ in marks) / beats_per_bar)) + 1)
    measures = []
    last_bpm: float | None = None
    for b in range(n_bars):
        bar_start, bar_end = b * beats_per_bar, (b + 1) * beats_per_bar
        bar_ticks = DIV * beats_per_bar
        # Work in integer ticks so 1/3 and 2/3 beat values rounded to 6 decimals in analysis JSON
        # (e.g. 66.333333 + 0.333333 vs next start 66.666667) do not leave a 1e-6-beat gap that
        # used to be written as a zero-duration "16th" rest.
        events = []
        for ev in _events_for_bar(notes, bar_start, bar_end):
            # Snap both boundaries to the notation grid (20 ticks = 1/24 beat, or 60 ticks binary
            # only): a fractional project shift (e.g. phase 0 with beat0 = 0.00275) offsets every
            # event by a sub-tick fraction; consistent snapping keeps durations representable,
            # adjacent events gapless and every measure summing to exactly bar_ticks.
            st = int(round(ev["start"] * DIV / snap)) * snap
            en = int(round((ev["start"] + ev["dur"]) * DIV / snap)) * snap
            st = max(0, min(bar_ticks, st))
            en = max(0, min(bar_ticks, en))
            du = en - st
            if du >= snap:
                events.append({**ev, "start_t": st, "dur_t": du})
        body = [_attributes(beats_per_bar, tab, clef, key_fifths)] if b == 0 else []
        harmony_at: dict[int, list[str]] = {}
        for hb, hroot, hqual, hsym in chord_labels or []:
            if bar_start - 1e-6 <= hb < bar_end - 1e-6:
                tick_local = int(round((hb - bar_start) * DIV / snap)) * snap
                if 0 <= tick_local <= bar_ticks:
                    harmony_at.setdefault(tick_local, []).append(
                        _harmony_xml(hroot, hqual, hsym, key_fifths=key_fifths))
        marks_at: dict[int, list[str]] = {}
        for mb, mtext in marks or []:
            if bar_start - 1e-6 <= mb < bar_end - 1e-6:
                tick_local = int(round((mb - bar_start) * DIV / snap)) * snap
                if 0 <= tick_local <= bar_ticks:
                    marks_at.setdefault(tick_local, []).append(_rehearsal_xml(mtext))
        bpm_now = _bpm_at(tempo_points, bar_start, bpm)
        if bpm_now is not None and (b == 0 or last_bpm is None or abs(bpm_now - last_bpm) > 0.005):
            body.append(_tempo_direction(bpm_now, show_metronome=b == 0))
            last_bpm = bpm_now
        if not events:
            if harmony_at or marks_at:
                _emit_rests(body, harmony_at, 0, bar_ticks, marks_at, grid=snap)
                _flush_markers(body, harmony_at, marks_at)
                measures.append(f'<measure number="{b + 1}">{_render_body(body)}</measure>')
            else:
                measures.append(f'<measure number="{b + 1}">{_render_body(body)}<note><rest measure="yes"/>'
                                f"<duration>{bar_ticks}</duration><voice>1</voice></note></measure>")
            continue

        if polyphonic:
            groups: list[list[dict]] = []
            for ev in events:
                if groups and abs(ev["start_t"] - groups[-1][0]["start_t"]) <= 1:
                    groups[-1].append(ev)
                else:
                    groups.append([ev])
            cursor = 0
            for group in groups:
                start = group[0]["start_t"]
                if start < cursor:  # overlapping chord onset: keep the first, drop the rest
                    continue
                gap = start - cursor
                if gap >= MIN_TICKS:
                    _emit_rests(body, harmony_at, cursor, start, marks_at, grid=snap)
                ends = sorted({min(start + ev["dur_t"], bar_ticks) for ev in group})
                ends = [e for e in ends if e > start]
                if not ends:
                    continue
                # Notes in a chord may have different durations: emit tied chord segments bounded
                # by every distinct note end (shorter notes stop, longer notes continue tied).
                cuts = [start] + ends
                for seg_i, (seg_a, seg_b) in enumerate(zip(cuts, cuts[1:])):
                    active = [ev for ev in group
                              if min(start + ev["dur_t"], bar_ticks) >= seg_b - 0.5]
                    if not active:
                        continue
                    pieces = _split_span(seg_a, seg_b, snap)
                    pos = seg_a
                    for k, (t, typ, dots, tup) in enumerate(pieces):
                        _emit_markers(body, harmony_at, marks_at, pos, pos + t)
                        for j, ev in enumerate(active):
                            note_end = min(start + ev["dur_t"], bar_ticks)
                            body.append(("note", dict(
                                pitch=ev["pitch"], beats=t / DIV, typ=typ, dots=dots, tup=tup,
                                tie_start=ev["tie_start"] or note_end > seg_b + 0.5 or k < len(pieces) - 1,
                                tie_stop=ev["tie_stop"] or seg_i > 0 or k > 0,
                                string=ev["string"], fret=ev["fret"], tab=tab, chord=j > 0,
                                gliss_start=bool(ev.get("slide_start") and seg_i == 0 and k == 0
                                                 and not ev["tie_stop"]),
                                gliss_stop=bool(ev.get("slide_stop") and seg_i == 0 and k == 0
                                                and not ev["tie_stop"]))))
                        pos += t
                cursor = min(bar_ticks, start + max(ev["dur_t"] for ev in group))
            if cursor < bar_ticks:
                _emit_rests(body, harmony_at, cursor, bar_ticks, marks_at, grid=snap)
        else:
            cursor = 0
            for ev in events:
                start, dur = ev["start_t"], ev["dur_t"]
                if start < cursor:  # monophonic: the later note wins
                    dur -= cursor - start
                    start = cursor
                if dur < MIN_TICKS:
                    continue
                gap = start - cursor
                if gap >= MIN_TICKS:
                    _emit_rests(body, harmony_at, cursor, start, marks_at, grid=snap)
                pieces = _split_span(start, start + dur, snap)
                pos = start
                for k, (t, typ, dots, tup) in enumerate(pieces):
                    _emit_markers(body, harmony_at, marks_at, pos, pos + t)
                    body.append(("note", dict(
                        pitch=ev["pitch"], beats=t / DIV, typ=typ, dots=dots, tup=tup,
                        tie_start=ev["tie_start"] or k < len(pieces) - 1,
                        tie_stop=ev["tie_stop"] or k > 0,
                        string=ev["string"], fret=ev["fret"], tab=tab,
                        gliss_start=bool(ev.get("slide_start") and k == 0 and not ev["tie_stop"]),
                        gliss_stop=bool(ev.get("slide_stop") and k == 0 and not ev["tie_stop"]))))
                    pos += t
                cursor = start + dur
            if cursor < bar_ticks:
                _emit_rests(body, harmony_at, cursor, bar_ticks, marks_at, grid=snap)
        _flush_markers(body, harmony_at, marks_at)
        measures.append(f'<measure number="{b + 1}">{_render_body(body)}</measure>')
    xml = (f'<?xml version="1.0" encoding="UTF-8"?>\n'
           f'<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 3.1 Partwise//EN" '
           f'"http://www.musicxml.org/dtds/partwise.dtd">\n'
           f'<score-partwise version="3.1"><work><work-title>{escape(title)}</work-title></work>'
           f'<identification><encoding><software>drumscribe</software></encoding></identification>'
           f'<part-list>{_part_list(title, program=program, channel=channel)}</part-list>'
           f'<part id="P1">{"".join(measures)}</part></score-partwise>\n')
    path.write_text(xml, encoding="utf-8")


def find_mscore() -> Path | None:
    env = os.environ.get("DRUMSCRIBE_MSCORE")
    candidates = [Path(env)] if env else []
    candidates += [Path(r"C:\Program Files\MuseScore 4\bin\MuseScore4.exe"),
                   Path(r"C:\Program Files\MuseScore 4\bin\mscore.exe")]
    for name in ("MuseScore4", "mscore", "musescore"):
        p = shutil.which(name)
        if p:
            candidates.append(Path(p))
    return next((p for p in candidates if p.exists()), None)


def render_pdf(xml: Path, pdf: Path) -> bool:
    pdf.parent.mkdir(parents=True, exist_ok=True)
    try:
        pdf.unlink(missing_ok=True)  # never leave a stale PDF from an earlier run if this render fails
    except OSError:
        pass
    exe = find_mscore()
    if exe is None:
        return False
    try:
        subprocess.run([str(exe), "-o", str(pdf), str(xml)], capture_output=True, timeout=240)
    except Exception:
        return False
    return pdf.exists() and pdf.stat().st_size > 1024
