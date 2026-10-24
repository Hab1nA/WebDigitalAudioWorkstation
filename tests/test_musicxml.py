import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from drumscribe.parts.drums.export import TPB, write_lilypond, write_midi, write_musicxml
from drumscribe.parts.drums.quantize import Bar, Beat


def export(bars):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "t.musicxml"
        write_musicxml(bars, p, "test")
        return ET.parse(p).getroot()


def voice_lengths(measure):
    tot = {}
    for n in measure.iter("note"):
        if n.find("chord") is None:
            v = n.findtext("voice")
            tot[v] = tot.get(v, 0) + int(n.findtext("duration"))
    return tot


class MusicXMLTests(unittest.TestCase):
    def test_voices_fill_every_bar(self):
        bars = [Bar([Beat(0, .5, 4, {0: {"kick": 100, "hh_closed": 90}, 2: {"hh_closed": 80}, 3: {"snare": 40}}),
                     Beat(.5, 1, 3, {0: {"snare": 100}, 1: {"tom_high": 90}, 2: {"tom_low": 90}}),
                     Beat(1, 1.5, 6, {0: {"hh_pedal": 80, "crash": 110}, 5: {"snare": 90}}),
                     Beat(1.5, 2, 8, {0: {"ride": 90}, 3: {"kick": 90}, 5: {"ride_bell": 90}})])]
        root = export(bars)
        for m in root.iter("measure"):
            self.assertEqual(set(voice_lengths(m).values()), {4 * 24})

    def test_pickup_has_no_measure_rest(self):
        # readers count a measure rest as a full bar, which would shift every later bar
        bars = [Bar([Beat(0, .5), Beat(.5, 1)]), Bar([Beat(1 + .5 * i, 1.5 + .5 * i, 1, {0: {"kick": 90}}) for i in range(4)])]
        root = export(bars)
        first = root.find(".//measure")
        self.assertEqual(first.get("implicit"), "yes")
        self.assertEqual(first.get("number"), "0")
        self.assertIsNone(first.find(".//rest[@measure='yes']"))
        self.assertEqual(set(voice_lengths(first).values()), {2 * 24})

    def test_notation_follows_user_drum_set(self):
        bars = [Bar([Beat(0, .5, 2, {0: {"hh_open": 90, "kick": 90}, 1: {"cross_stick": 90}}),
                     Beat(.5, 1), Beat(1, 1.5), Beat(1.5, 2)])]
        notes = [n for n in export(bars).iter("note") if n.find("unpitched") is not None]
        got = {(n.find("instrument").get("id"), n.findtext("unpitched/display-step") + n.findtext("unpitched/display-octave"),
                n.findtext("notehead"), n.findtext("stem")) for n in notes}
        self.assertIn(("P1-I47", "G5", "circle-x", "up"), got)
        self.assertIn(("P1-I37", "F4", "normal", "down"), got)
        self.assertIn(("P1-I38", "C5", "slashed", "up"), got)

    def test_feet_on_the_beat_stay_quarters_under_triplet_hands(self):
        bars = [Bar([Beat(0, .5, 3, {0: {"kick": 90, "snare": 90}, 1: {"snare": 90}, 2: {"snare": 90}}),
                     Beat(.5, 1), Beat(1, 1.5), Beat(1.5, 2)])]
        feet = [n for n in export(bars).iter("note") if n.findtext("voice") == "2" and n.find("rest") is None]
        self.assertEqual(feet[0].findtext("type"), "quarter")
        self.assertIsNone(feet[0].find("time-modification"))


class SectionMarkTests(unittest.TestCase):
    """The song's sections (core/editlog.py markers) in the exports: rehearsal marks and MIDI markers."""

    bars = [Bar([Beat(2 * k + .5 * i, 2 * k + .5 * (i + 1), 1, {0: {"kick": 90}}) for i in range(4)]) for k in range(4)]

    def test_rehearsal_marks_on_their_bars(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.musicxml"
            write_musicxml(self.bars, p, "test", {0: "A", 2: "B1 <&>"})
            root = ET.parse(p).getroot()
        got = {m.get("number"): m.findtext(".//rehearsal") for m in root.iter("measure")}
        self.assertEqual(got, {"1": "A", "2": None, "3": "B1 <&>", "4": None})

    def test_midi_markers_on_bar_lines(self):
        import mido

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.mid"
            write_midi(self.bars, p, {1: "A", 3: "B"})
            mid = mido.MidiFile(p)
        tick, marks = 0, []
        for msg in mid.tracks[0]:
            tick += msg.time
            if msg.type == "marker":
                marks.append((tick, msg.text))
        self.assertEqual(marks, [(4 * TPB, "A"), (12 * TPB, "B")])

    def test_lilypond_marks(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.ly"
            write_lilypond(self.bars, p, "test", {2: 'C "2"'})
            ly = p.read_text()
        self.assertEqual(ly.count("\\mark "), 1)
        self.assertIn('\\mark \\markup \\box "C \\"2\\""', ly)


if __name__ == "__main__":
    unittest.main()

    def test_ghost_note_has_parenthesised_head(self):
        bars = [Bar([Beat(0, .5, 2, {0: {"snare": 100}, 1: {"snare_ghost": 40}}), Beat(.5, 1), Beat(1, 1.5), Beat(1.5, 2)])]
        heads = [n.find("notehead") for n in export(bars).iter("note") if n.findtext("unpitched/display-step") == "C"]
        self.assertEqual([(h.text, h.get("parentheses")) for h in heads], [("normal", None), ("normal", "yes")])
