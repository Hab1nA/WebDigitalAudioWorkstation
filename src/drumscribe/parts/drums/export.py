"""Exporters: tempo-mapped MIDI, LilyPond drum score (-> PDF), MusicXML drum score (MuseScore / Guitar Pro / viewer).

Each takes the song's sections as `marks` ({bar index: name}, core/editlog.py markers()): MIDI marker events,
rehearsal marks in the scores."""

import subprocess
from pathlib import Path

import mido
import numpy as np

from .events import GM_NOTE
from .quantize import Bar, Beat

TPB = 480  # MIDI ticks per beat

# Natural ring time (beats) per drum key. The MIDI note lasts min(this, gap to the next hit of the
# same key), so repeated hits on one kit piece never overlap themselves, while an isolated crash /
# ride / snare gets a real duration instead of a 1/8-beat click. The Serum drum patch also has a
# long release, so even a short notated value lets the sampled one-shot ring out.
DRUM_RING_BEATS = {
    "kick": 1.0, "snare": 1.0, "snare_ghost": 0.5, "cross_stick": 0.5,
    "tom": 1.0, "tom_high": 1.0, "tom_mid": 1.0, "tom_low": 1.0,
    "hihat": 0.5, "hh_closed": 0.5, "hh_pedal": 0.5, "hh_open": 1.5,
    "cymbal": 1.5, "ride": 1.5, "ride_bell": 1.5, "crash": 4.0, "crash2": 4.0,
    "china": 4.0, "splash": 3.0,
}


def drum_hits(bars: list[Bar]) -> list[tuple[float, str, int, float]]:
    """(beat position from bars[0] start, key, velocity, duration_beats) for every drum hit."""
    raw: list[tuple[float, str, int]] = []
    beat0 = 0
    for bar in bars:
        for bi, b in enumerate(bar.beats):
            for slot, cell in b.slots.items():
                pos = beat0 + bi + slot / max(1, b.subdiv)
                for key, vel in cell.items():
                    raw.append((float(pos), key, int(vel)))
        beat0 += len(bar.beats)
    raw.sort(key=lambda x: (x[0], x[1]))
    positions: dict[str, list[float]] = {}
    for pos, key, _vel in raw:
        positions.setdefault(key, []).append(pos)
    next_pos: dict[tuple[float, str], float] = {}
    for key, ps in positions.items():
        for i, p in enumerate(ps):
            if i + 1 < len(ps) and ps[i + 1] > p + 1e-9:
                next_pos[(p, key)] = ps[i + 1]
    out: list[tuple[float, str, int, float]] = []
    for pos, key, vel in raw:
        ring = DRUM_RING_BEATS.get(key, 1.0)
        gap = next_pos.get((pos, key))
        dur = min(ring, gap - pos) if gap is not None else ring
        out.append((pos, key, vel, max(1 / 32, float(dur))))
    return out

# ---------------------------------------------------------------- MIDI


def write_midi(bars: list[Bar], path: Path, marks: dict[int, str] | None = None, *,
               offset_beats: float = 0.0) -> None:
    """Quantized MIDI with a per-beat tempo map, so bars line up when imported into a DAW / GP; sections as marker
    events (Logic / Studio One show them on their marker track). Each hit lasts for its musical ring time
    (`drum_hits`), not a fixed 1/8 beat.

    `offset_beats` moves the whole drum part into project coordinates (project beat = raw beat - shift):
    without it the writer's beat 0 is the audio's beat 0; the transcription pipeline passes the project beat of audio time 0 so
    drums.mid lines up with bass.mid / vocal.mid / chords.mid and the DAWproject timeline.
    """
    marks = marks or {}
    mid = mido.MidiFile(ticks_per_beat=TPB)
    meta, drums = mido.MidiTrack(), mido.MidiTrack()
    mid.tracks += [meta, drums]
    drums.append(mido.MetaMessage("track_name", name="Drums", time=0))

    meta_events: list[tuple[int, mido.MetaMessage]] = []
    notes: list[tuple[int, int, int, int]] = []  # tick, priority (0 off / 1 on), note, vel
    # Keep audio time zero when the grid starts before/after the audio origin.
    # A negative first beat represents a pickup crossing t=0.
    first = bars[0].beats[0] if bars else None
    tick = round((((first.start / (first.end - first.start)) if first else 0.0) + offset_beats) * TPB)
    base_tick = tick
    if offset_beats and first is not None:
        # The song enters later than project bar 1: establish the meter/tempo from beat 0 so the
        # preceding empty bars are not read at MIDI's default 120 BPM.
        full_n = max((len(bar.beats) for bar in bars), default=4)
        meta_events.append((0, mido.MetaMessage("time_signature", numerator=full_n, denominator=4)))
        meta_events.append((0, mido.MetaMessage("set_tempo", tempo=int((first.end - first.start) * 1e6))))
    prev_n = None
    for k, bar in enumerate(bars):
        if len(bar.beats) != prev_n:
            meta_events.append((max(0, tick), mido.MetaMessage("time_signature", numerator=len(bar.beats), denominator=4)))
            prev_n = len(bar.beats)
        if k in marks:
            meta_events.append((max(0, tick), mido.MetaMessage("marker", text=marks[k])))
        for b in bar.beats:
            meta_events.append((max(0, tick), mido.MetaMessage("set_tempo", tempo=int((b.end - b.start) * 1e6))))
            tick += TPB

    for pos, key, vel, dur in drum_hits(bars):
        if key not in GM_NOTE:
            continue
        vel = min(vel, GHOST_VEL) if key == "snare_ghost" else vel
        t = max(0, base_tick + round(pos * TPB))
        t_off = max(t + 1, base_tick + round((pos + dur) * TPB))
        notes.append((t, 1, GM_NOTE[key], vel))
        notes.append((t_off, 0, GM_NOTE[key], 0))

    if first and first.start > 0:
        meta_events.insert(0, (0, mido.MetaMessage("set_tempo", tempo=int((first.end - first.start) * 1e6))))
    for track, events in ((meta, [(e[0], e[1]) for e in sorted(meta_events, key=lambda x: x[0])]),
                          (drums, sorted(notes, key=lambda e: (e[0], e[1], e[2])))):
        last = 0
        for ev in events:
            t = ev[0]
            if track is meta:
                msg = ev[1]
            else:
                _tick, prio, key, vel = ev
                msg = mido.Message("note_on" if prio else "note_off", channel=9, note=key, velocity=vel)
            track.append(msg.copy(time=t - last))
            last = t
    mid.save(path)


# ---------------------------------------------------------------- LilyPond

LY_NAME = {
    "kick": "bd", "snare": "sn", "tom": "tommh", "hihat": "hh", "cymbal": "cymc",
    "hh_closed": "hh", "hh_open": "hho", "ride": "cymr", "crash": "cymc",
    "tom_high": "tomh", "tom_mid": "tomml", "tom_low": "tomfh",
    "cross_stick": "ss", "hh_pedal": "hhp", "ride_bell": "rb", "china": "cymch", "splash": "cyms", "crash2": "cymcb",
    "snare_ghost": "sn",
}
LOWER = ["kick", "hh_pedal"]  # feet
UPPER = [k for k in LY_NAME if k not in LOWER]
# subdiv -> (slot duration denominator, tuplet wrapper)
SUBDIV_UNIT = {1: (4, None), 2: (8, None), 4: (16, None), 8: (32, None), 3: (8, "3/2"), 6: (16, "6/4")}
GHOST_VEL = 40  # MIDI velocity of a ghost note (label snare_ghost; set by the user, the pipeline never guesses one)


def _durations(unit: int, length: int) -> list[str]:
    """Split `length` slots of 1/unit into LilyPond durations (largest first)."""
    out = []
    while length > 0:
        for L in sorted({2**k for k in range(6)} | {3 * 2**k for k in range(5)}, reverse=True):
            if L > length:
                continue
            if L & (L - 1) == 0 and unit % L == 0:
                out.append(str(unit // L))
                break
            if L % 3 == 0 and unit % (2 * L // 3) == 0:
                out.append(f"{unit // (2 * L // 3)}.")
                break
        else:
            raise ValueError(f"cannot express {length}/{unit}")
        length -= L
    return out


def _chord(cell: dict[str, int], insts: list[str]) -> str:
    names = []
    for inst in insts:
        if inst in cell:
            n = LY_NAME[inst]
            names.append(f"\\parenthesize {n}" if inst == "snare_ghost" else n)
    return names[0] if len(names) == 1 else "<" + " ".join(names) + ">"


def _beat_voice(b: Beat, insts: list[str], rest: str) -> str:
    unit, tup = SUBDIV_UNIT[b.subdiv]
    onsets = sorted(s for s, cell in b.slots.items() if any(i in cell for i in insts))
    if not onsets:
        return f"{rest}4"
    toks = []
    if onsets[0] > 0:
        toks += [f"{rest}{d}" for d in _durations(unit, onsets[0])]
    for j, s in enumerate(onsets):
        nxt = onsets[j + 1] if j + 1 < len(onsets) else b.subdiv
        durs = _durations(unit, nxt - s)
        toks.append(_chord(b.slots[s], insts) + durs[0])
        toks += [f"{rest}{d}" for d in durs[1:]]
    body = " ".join(toks)
    return f"\\tuplet {tup} {{ {body} }}" if tup else body


def _voice(bars: list[Bar], insts: list[str], rest: str, marks: dict[int, str] | None = None,
           first: int | None = None) -> str:
    lines, prev_n = [], None
    for k, bar in enumerate(bars):
        mark = f'\\mark \\markup \\box "{_ly_str(marks[k])}" ' if marks and k in marks else ""
        n = len(bar.beats)
        # the song's bar numbers (first: bars[0]'s), set where the second bar starts: no doubt about how LilyPond
        # counts a \partial bar
        head = f"\\set Score.currentBarNumber = #{first + 1} " if first is not None and k == 1 else ""
        if k == 0 and len(bars) > 1 and n < len(bars[1].beats):
            head += f"\\time {len(bars[1].beats)}/4 \\partial 4*{n} "
            prev_n = len(bars[1].beats)
        elif n != prev_n:
            head += f"\\time {n}/4 "
            prev_n = n
        lines.append(head + mark + " ".join(_beat_voice(b, insts, rest) for b in bar.beats) + " |")
    return "\n    ".join(lines)


def _ly_str(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def write_lilypond(bars: list[Bar], path: Path, title: str, marks: dict[int, str] | None = None,
                   first: int | None = None) -> None:
    """first: the number of bars[0] (the song's numbering, core/editlog.py first_bar); None: LilyPond's own."""
    beat_lens = [b.end - b.start for bar in bars for b in bar.beats]
    bpm = round(60 / float(np.median(beat_lens))) if beat_lens else 120
    ly = f"""\\version "2.24.0"
\\header {{ title = "{title}" subtitle = "drum transcription draft (auto)" tagline = ##f }}
\\paper {{ #(set-paper-size "a4") }}
up = \\drummode {{
    \\tempo 4 = {bpm}
    {_voice(bars, UPPER, "r", marks, first)}
}}
down = \\drummode {{
    {_voice(bars, LOWER, "s")}
}}
\\score {{
  \\new DrumStaff \\with {{ \\override StaffSymbol.staff-space = #1.0 }} <<
    \\new DrumVoice {{ \\voiceOne \\up }}
    \\new DrumVoice {{ \\voiceTwo \\down }}
  >>
  \\layout {{ \\context {{ \\Score barNumberVisibility = #all-bar-numbers-visible }} }}
}}
"""
    path.write_text(ly, encoding="utf-8")


def render_pdf(ly_path: Path) -> Path:
    subprocess.run(["lilypond", "-s", "-o", str(ly_path.with_suffix("")), str(ly_path)], check=True)
    return ly_path.with_suffix(".pdf")


# ---------------------------------------------------------------- MusicXML

# label -> (MuseScore drum-set instrument / GM pitch, display step+octave, notehead, voice). Staff positions and
# noteheads follow the user's own MuseScore scores (all 9 reference scores use exactly these), so an exported
# file opens in MuseScore looking like their hand-made transcriptions. Toms: their scores use Hi-Mid / Low-Mid /
# High Floor Tom for the three toms they play.
XML_NOTE = {
    "kick": (36, "F4", "normal", 2), "hh_pedal": (44, "D4", "x", 2),
    "snare": (38, "C5", "normal", 1), "cross_stick": (37, "C5", "slashed", 1),
    "tom_high": (48, "E5", "normal", 1), "tom_mid": (47, "D5", "normal", 1), "tom_low": (43, "A4", "normal", 1),
    "hh_closed": (42, "G5", "x", 1), "hh_open": (46, "G5", "circle-x", 1),
    "ride": (51, "F5", "x", 1), "ride_bell": (53, "F5", "diamond", 1),
    "crash": (49, "A5", "x", 1), "crash2": (57, "B5", "x", 1), "china": (52, "B5", "other", 1), "splash": (55, "C6", "x", 1),
}
XML_COARSE = {"tom": "tom_mid", "hihat": "hh_closed", "cymbal": "crash",  # coarse keys without a fine label
              "snare_ghost": "snare"}  # a ghost note is a snare with a parenthesised head
XML_INST_NAME = {36: "Bass Drum 1", 44: "Pedal Hi-Hat", 38: "Acoustic Snare", 37: "Side Stick", 48: "Hi-Mid Tom",
                 47: "Low-Mid Tom", 43: "High Floor Tom", 42: "Closed Hi-Hat", 46: "Open Hi-Hat", 51: "Ride Cymbal 1",
                 53: "Ride Bell", 49: "Crash Cymbal 1", 57: "Crash Cymbal 2", 52: "China Cymbal", 55: "Splash Cymbal"}
DIV = 24  # divisions per quarter: 16ths, 32nds, triplets and sextuplets are all whole numbers
# slots of a beat split in s -> note type (+ dot) for that many slots; triplet-family subdivisions are 3:2 tuplets
XML_TYPES = {
    1: {1: ("quarter", 0)},
    2: {1: ("eighth", 0), 2: ("quarter", 0)},
    4: {1: ("16th", 0), 2: ("eighth", 0), 3: ("eighth", 1), 4: ("quarter", 0)},
    8: {1: ("32nd", 0), 2: ("16th", 0), 3: ("16th", 1), 4: ("eighth", 0), 6: ("eighth", 1), 8: ("quarter", 0)},
    3: {1: ("eighth", 0), 2: ("quarter", 0)},
    6: {1: ("16th", 0), 2: ("eighth", 0), 3: ("eighth", 1), 4: ("quarter", 0)},
}
BEAMED = {"eighth", "16th", "32nd"}


def _xml_key(key: str) -> str:
    return XML_COARSE.get(key, key)


def _split(sub: int, length: int) -> list[int]:
    """`length` slots as a sum of note lengths that have a single (possibly dotted) type, largest first."""
    out, sizes = [], sorted(XML_TYPES[sub], reverse=True)
    while length > 0:
        n = next(k for k in sizes if k <= length)
        out.append(n)
        length -= n
    return out


def _beat_events(b: Beat, voice: int) -> tuple[int, list[tuple[int, list[str] | None]]]:
    """(subdivision, [(length in slots, keys or None for a rest)]) for one voice in one beat. The subdivision is
    reduced to the coarsest one that still holds this voice's onsets (feet on the beat stay quarter notes even
    when the hands play triplets)."""
    cells = {s: [k for k in cell if XML_NOTE[_xml_key(k)][3] == voice] for s, cell in b.slots.items()}
    onsets = sorted(s for s, ks in cells.items() if ks)
    sub = b.subdiv
    for cand in sorted(d for d in XML_TYPES if b.subdiv % d == 0):
        if all((s * cand) % b.subdiv == 0 for s in onsets):
            sub = cand
            break
    scale = b.subdiv // sub
    pos = [s // scale for s in onsets]
    ev: list[tuple[int, list[str] | None]] = []
    if not pos:
        return 1, [(1, None)]
    if pos[0] > 0:
        ev += [(n, None) for n in _split(sub, pos[0])]
    for j, p in enumerate(pos):
        nxt = pos[j + 1] if j + 1 < len(pos) else sub
        parts = _split(sub, nxt - p)
        ev.append((parts[0], cells[onsets[j]]))
        ev += [(n, None) for n in parts[1:]]
    return sub, ev


def _xml_note(sub: int, n: int, keys: list[str] | None, voice: int, vel: dict[str, int], beam: str | None,
              tuplet: str | None) -> list[str]:
    typ, dot = XML_TYPES[sub][n]
    dur = DIV * n // sub
    tm = "<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification>" \
        if sub in (3, 6) else ""
    tup = f'<notations><tuplet type="{tuplet}" bracket="yes"/></notations>' if tuplet else ""
    dots = "<dot/>" * dot
    if keys is None:
        return [f"<note><rest/><duration>{dur}</duration><voice>{voice}</voice><type>{typ}</type>{dots}{tm}{tup}</note>"]
    out = []
    for i, key in enumerate(sorted(keys, key=lambda k: XML_NOTE[_xml_key(k)][1])):
        pitch, pos, head, _ = XML_NOTE[_xml_key(key)]
        ghost = key == "snare_ghost"
        head_xml = '<notehead smufl="noteheadHeavyXHat">other</notehead>' if head == "other" else \
            f'<notehead parentheses="yes">{head}</notehead>' if ghost else f"<notehead>{head}</notehead>"
        out.append(
            f"<note>{'<chord/>' if i else ''}<unpitched><display-step>{pos[0]}</display-step>"
            f"<display-octave>{pos[1]}</display-octave></unpitched><duration>{dur}</duration>"
            f'<instrument id="P1-I{pitch + 1}"/><voice>{voice}</voice><type>{typ}</type>{dots}{tm}'
            f"<stem>{'up' if voice == 1 else 'down'}</stem>{head_xml}"
            + (f'<beam number="1">{beam}</beam>' if beam and not i else "")
            + (tup if not i else "") + "</note>")
    return out


def _xml_voice_bar(bar: Bar, voice: int, beats_per_bar: int) -> list[str]:
    beats = [_beat_events(b, voice) for b in bar.beats]
    # whole-bar rest only for a full bar: readers count a measure rest as a whole bar even in a pickup
    if len(bar.beats) == beats_per_bar and all(ev == [(1, None)] for _, ev in beats):
        return [f'<note><rest measure="yes"/><duration>{DIV * len(bar.beats)}</duration><voice>{voice}</voice></note>']
    out = []
    for b, (sub, ev) in zip(bar.beats, beats):
        if ev == [(1, None)]:
            out.append(f"<note><rest/><duration>{DIV}</duration><voice>{voice}</voice><type>quarter</type></note>")
            continue
        flagged = [i for i, (n, k) in enumerate(ev) if k is not None and XML_TYPES[sub][n][0] in BEAMED]
        for i, (n, keys) in enumerate(ev):
            beam = None
            if len(flagged) > 1 and i in flagged:
                beam = "begin" if i == flagged[0] else "end" if i == flagged[-1] else "continue"
            tuplet = None
            if sub in (3, 6) and len(ev) > 1:
                tuplet = "start" if i == 0 else "stop" if i == len(ev) - 1 else None
            out += _xml_note(sub, n, keys, voice, b.slots.get(sum(m for m, _ in ev[:i]) * (b.subdiv // sub), {}), beam, tuplet)
    return out


def _rest_xml(beats: int, voice: int) -> list[str]:
    """A rest of whole beats (1..4) with a matching note type (leading rest in the first measure)."""
    left = int(beats)
    out: list[str] = []
    for b, typ, dots in ((4, "whole", 0), (3, "half", 1), (2, "half", 0), (1, "quarter", 0)):
        while left >= b:
            out.append(f"<note><rest/><duration>{DIV * b}</duration><voice>{voice}</voice>"
                       f"<type>{typ}</type>{'<dot/>' * dots}</note>")
            left -= b
    return out


def write_musicxml(bars: list[Bar], path: Path, title: str, marks: dict[int, str] | None = None,
                   first: int | None = None, *, lead_bars: int = 0, lead_rest_beats: int = 0) -> None:
    """MusicXML 3.1 drum score: one percussion staff, hands in voice 1 (stems up), feet in voice 2 (stems down);
    sections as rehearsal marks. first: the number of bars[0] (the song's numbering); None: 0 for a pickup, else 1.

    `lead_bars` (empty full measures before the song) and `lead_rest_beats` (rest before bars[0] inside its
    first measure) put the score in project coordinates like the bass/vocal/chords scores: the song enters
    inside project bar 5 instead of at measure 1.
    """
    from xml.sax.saxutils import escape

    marks = marks or {}
    beat_lens = [b.end - b.start for bar in bars for b in bar.beats]
    bpm = round(60 / float(np.median(beat_lens))) if beat_lens else 120
    full = max((len(bar.beats) for bar in bars), default=4)
    used = sorted({XML_NOTE[_xml_key(k)][0] for bar in bars for b in bar.beats for c in b.slots.values() for k in c})
    insts = "".join(f'<score-instrument id="P1-I{p + 1}"><instrument-name>{XML_INST_NAME[p]}</instrument-name></score-instrument>'
                    for p in used)
    midi = "".join(f'<midi-instrument id="P1-I{p + 1}"><midi-channel>10</midi-channel><midi-unpitched>{p + 1}</midi-unpitched></midi-instrument>'
                   for p in used)
    measures = []
    attrs = (f"<attributes><divisions>{DIV}</divisions><key><fifths>0</fifths></key>"
             f"<time><beats>{full}</beats><beat-type>4</beat-type></time><clef><sign>percussion</sign></clef></attributes>"
             f'<direction placement="above"><direction-type><metronome><beat-unit>quarter</beat-unit>'
             f"<per-minute>{bpm}</per-minute></metronome></direction-type><sound tempo=\"{bpm}\"/></direction>")
    for m in range(max(0, int(lead_bars))):
        head = attrs if m == 0 else ""
        body = ([f'<note><rest measure="yes"/><duration>{DIV * full}</duration><voice>1</voice></note>']
                + [f"<backup><duration>{DIV * full}</duration></backup>"]
                + [f'<note><rest measure="yes"/><duration>{DIV * full}</duration><voice>2</voice></note>'])
        measures.append(f'<measure number="{m + 1}">{"".join([head] + body)}</measure>')
    for k, bar in enumerate(bars):
        n = len(bar.beats)
        rest_here = int(lead_rest_beats) if k == 0 else 0
        # Leading rests only fill the unused part of the first measure; an out-of-range value must
        # never push the measure past its time signature or drop the bar's notes.
        rest_here = max(0, min(rest_here, max(0, full - n)))
        if first is not None:
            pickup = k == 0 and n + rest_here < full
            number = k + lead_bars + first
        elif lead_bars > 0:
            # Project coordinates: leading empty measures are 1..lead_bars and the song's first bar
            # (including any pickup rests inside it) is lead_bars+1.
            pickup = False
            number = k + lead_bars + 1
        else:
            rest0 = max(0, min(int(lead_rest_beats), max(0, full - len(bars[0].beats)))) if bars else 0
            first_complete = bool(bars and len(bars[0].beats) + rest0 >= full)
            pickup = k == 0 and not first_complete
            number = 0 if pickup else k + (1 if first_complete or not bars else 0)
        head = ""
        if k == 0 and lead_bars <= 0:
            head = attrs
        if k in marks:
            head += (f'<direction placement="above"><direction-type><rehearsal enclosure="rectangle">{escape(marks[k])}</rehearsal>'
                     f"</direction-type></direction>")
        if rest_here >= full:
            v1 = [f'<note><rest measure="yes"/><duration>{DIV * full}</duration><voice>1</voice></note>']
            v2 = [f'<note><rest measure="yes"/><duration>{DIV * full}</duration><voice>2</voice></note>']
            span = full
        else:
            v1 = _rest_xml(rest_here, 1) + _xml_voice_bar(bar, 1, full)
            v2 = _rest_xml(rest_here, 2) + _xml_voice_bar(bar, 2, full)
            span = n + rest_here
        body = v1 + [f"<backup><duration>{DIV * span}</duration></backup>"] + v2
        implicit = ' implicit="yes"' if pickup else ""
        measures.append(f'<measure number="{number}"{implicit}>{head}{"".join(body)}</measure>')
    xml = (f'<?xml version="1.0" encoding="UTF-8"?>\n'
           f'<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 3.1 Partwise//EN" "http://www.musicxml.org/dtds/partwise.dtd">\n'
           f'<score-partwise version="3.1"><work><work-title>{escape(title)}</work-title></work>'
           f'<identification><encoding><software>drumscribe</software></encoding></identification>'
           f'<part-list><score-part id="P1"><part-name>Drum Kit</part-name>{insts}{midi}</score-part></part-list>'
           f'<part id="P1">{"".join(measures)}</part></score-partwise>\n')
    path.write_text(xml, encoding="utf-8")


assert set(LY_NAME) == set(GM_NOTE)
assert set(XML_NOTE) | set(XML_COARSE) == set(GM_NOTE)
