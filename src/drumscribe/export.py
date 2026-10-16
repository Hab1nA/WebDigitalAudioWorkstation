"""Exporters: tempo-mapped MIDI, LilyPond drum score (-> PDF)."""

import subprocess
from pathlib import Path

import mido
import numpy as np

from .events import GM_NOTE
from .quantize import Bar, Beat

TPB = 480  # MIDI ticks per beat

# ---------------------------------------------------------------- MIDI


def write_midi(bars: list[Bar], path: Path) -> None:
    """Quantized MIDI with a per-beat tempo map, so bars line up when imported into a DAW / GP."""
    mid = mido.MidiFile(ticks_per_beat=TPB)
    meta, drums = mido.MidiTrack(), mido.MidiTrack()
    mid.tracks += [meta, drums]
    drums.append(mido.MetaMessage("track_name", name="Drums", time=0))

    meta_events: list[tuple[int, mido.MetaMessage]] = []
    notes: list[tuple[int, int, int, bool]] = []  # tick, note, vel, is_on
    # Keep audio time zero when the grid starts before/after the audio origin.
    # A negative first beat represents a pickup crossing t=0.
    first = bars[0].beats[0] if bars else None
    tick = round(first.start / (first.end - first.start) * TPB) if first else 0
    prev_n = None
    for bar in bars:
        if len(bar.beats) != prev_n:
            meta_events.append((max(0, tick), mido.MetaMessage("time_signature", numerator=len(bar.beats), denominator=4)))
            prev_n = len(bar.beats)
        for b in bar.beats:
            meta_events.append((max(0, tick), mido.MetaMessage("set_tempo", tempo=int((b.end - b.start) * 1e6))))
            for slot, cell in b.slots.items():
                t = tick + round(slot * TPB / b.subdiv)
                # An onset snapped just before the audio boundary is kept at t=0.
                t = max(0, t)
                for inst, vel in cell.items():
                    notes += [(t, GM_NOTE[inst], vel, True), (t + TPB // 8, GM_NOTE[inst], 0, False)]
            tick += TPB

    if first and first.start > 0:
        meta_events.insert(0, (0, mido.MetaMessage("set_tempo", tempo=int((first.end - first.start) * 1e6))))
    for track, events in ((meta, meta_events), (drums, [(t, n, v, on) for t, n, v, on in sorted(notes, key=lambda e: (e[0], e[3]))])):
        last = 0
        for ev in events:
            t = ev[0]
            msg = ev[1] if track is meta else mido.Message("note_on" if ev[3] else "note_off", channel=9, note=ev[1], velocity=ev[2])
            track.append(msg.copy(time=t - last))
            last = t
    mid.save(path)


# ---------------------------------------------------------------- LilyPond

LY_NAME = {
    "kick": "bd", "snare": "sn", "tom": "tommh", "hihat": "hh", "cymbal": "cymc",
    "hh_closed": "hh", "hh_open": "hho", "ride": "cymr", "crash": "cymc",
    "tom_high": "tomh", "tom_mid": "tomml", "tom_low": "tomfh",
    "cross_stick": "ss", "hh_pedal": "hhp", "ride_bell": "rb", "china": "cymch", "splash": "cyms",
}
LOWER = ["kick", "hh_pedal"]  # feet
UPPER = [k for k in LY_NAME if k not in LOWER]
# subdiv -> (slot duration denominator, tuplet wrapper)
SUBDIV_UNIT = {1: (4, None), 2: (8, None), 4: (16, None), 8: (32, None), 3: (8, "3/2"), 6: (16, "6/4")}
GHOST_VEL = 55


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
            names.append(f"\\parenthesize {n}" if inst == "snare" and cell[inst] < GHOST_VEL else n)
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


def _voice(bars: list[Bar], insts: list[str], rest: str) -> str:
    lines, prev_n = [], None
    for k, bar in enumerate(bars):
        n = len(bar.beats)
        head = ""
        if k == 0 and len(bars) > 1 and n < len(bars[1].beats):
            head = f"\\time {len(bars[1].beats)}/4 \\partial 4*{n} "
            prev_n = len(bars[1].beats)
        elif n != prev_n:
            head = f"\\time {n}/4 "
            prev_n = n
        lines.append(head + " ".join(_beat_voice(b, insts, rest) for b in bar.beats) + " |")
    return "\n    ".join(lines)


def write_lilypond(bars: list[Bar], path: Path, title: str) -> None:
    beat_lens = [b.end - b.start for bar in bars for b in bar.beats]
    bpm = round(60 / float(np.median(beat_lens)))
    ly = f"""\\version "2.24.0"
\\header {{ title = "{title}" subtitle = "drum transcription draft (auto)" tagline = ##f }}
\\paper {{ #(set-paper-size "a4") }}
up = \\drummode {{
    \\tempo 4 = {bpm}
    {_voice(bars, UPPER, "r")}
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
    path.write_text(ly)


def render_pdf(ly_path: Path) -> Path:
    subprocess.run(["lilypond", "-s", "-o", str(ly_path.with_suffix("")), str(ly_path)], check=True)
    return ly_path.with_suffix(".pdf")


assert set(LY_NAME) == set(GM_NOTE)
