"""Tracks: every part of a score source is a track until told otherwise; versions, removing, the notes of a part."""

import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from drumscribe.core import musicxml, sources, tracks


def two_part_score() -> ET.Element:
    def part(pid, notes):
        return (f'<part id="{pid}"><measure number="1"><attributes><divisions>2</divisions>'
                f'<time><beats>4</beats><beat-type>4</beat-type></time></attributes>{notes}</measure>'
                f'<measure number="2"><note><pitch><step>C</step><octave>3</octave></pitch><duration>8</duration>'
                f'<tie type="stop"/></note></measure></part>')

    def note(step, octave, dur, extra=""):
        return f"<note>{extra}<pitch><step>{step}</step><octave>{octave}</octave></pitch><duration>{dur}</duration></note>"

    bass = (note("E", 2, 2) + note("G", 2, 2, "<chord/>") + "<note><rest/><duration>2</duration></note>"
            + "<note><grace/><pitch><step>A</step><octave>2</octave></pitch></note>"
            + '<note><pitch><step>C</step><octave>3</octave></pitch><duration>4</duration><tie type="start"/></note>')
    return ET.fromstring(
        '<score-partwise><part-list><score-part id="P1"><part-name>Electric Bass (finger)</part-name></score-part>'
        '<score-part id="P2"><part-name>Lead Vocal</part-name></score-part></part-list>'
        + part("P1", bass) + part("P2", note("C", 4, 8)) + "</score-partwise>")


class TracksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        up = self.d / "up.musicxml"
        musicxml.write(two_part_score(), up)
        self.sid = sources.import_file(self.d, up, "Band.musicxml")["id"]

    def tearDown(self):
        self.tmp.cleanup()

    def ids(self):
        return [(t["id"], t["kind"], t["name"], t["active"], len(t["versions"])) for t in tracks.score_tracks(self.d)]

    def test_notes_of_a_part(self):
        # a chord, a rest, a grace note left out, a tie over the bar line as one note
        self.assertEqual(sources.part_notes(self.d, self.sid, "P1"), [[0.0, 1.0, 40], [0.0, 1.0, 43], [2.0, 6.0, 48]])
        self.assertEqual(sources.part_notes(self.d, self.sid, "nope"), [])

    def test_every_part_is_a_track_and_nothing_is_written(self):
        a, b = f"{self.sid}-P1", f"{self.sid}-P2"
        self.assertEqual(self.ids(), [(a, "bass", "Electric Bass (finger)", a, 1), (b, "vocals", "Lead Vocal", b, 1)])
        self.assertFalse((self.d / tracks.TRACKS_JSON).exists())
        self.assertEqual(tracks.guess_kind("Distortion Guitar"), "guitar")
        self.assertEqual(tracks.guess_kind("Trumpet"), "other")

    def test_update_attach_detach_remove_restore(self):
        a, b = f"{self.sid}-P1", f"{self.sid}-P2"
        tracks.update(self.d, a, name="  Bass  ", kind="bass")
        self.assertEqual(self.ids()[0][:3], (a, "bass", "Bass"))
        with self.assertRaises(ValueError):
            tracks.update(self.d, a, kind="kazoo")
        tracks.update(self.d, b, kind="drums")  # the drum part of an imported score: a score track like any other
        self.assertEqual(self.ids()[1][1], "drums")
        tracks.update(self.d, b, kind="vocals")
        with self.assertRaises(KeyError):
            tracks.update(self.d, "nope", name="x")
        tracks.attach(self.d, b, b, a)  # one track, two versions
        self.assertEqual(self.ids(), [(a, "bass", "Bass", a, 2)])
        tracks.update(self.d, a, active=b)
        self.assertEqual(tracks.active_version(tracks.score_tracks(self.d)[0])["part"], "P2")
        tracks.detach(self.d, a, b)
        self.assertEqual([t[0] for t in self.ids()], [a, b])
        # a detached version whose own id is taken (the track it came from now holds another part) gets a free one
        tracks.attach(self.d, a, a, b)
        tracks.update(self.d, b, active=b)
        tracks.detach(self.d, b, b)
        self.assertEqual(sorted(t[0] for t in self.ids()), sorted([b, f"{b}-2"]))
        tracks.attach(self.d, f"{b}-2", b, b)
        tracks.detach(self.d, b, a)
        self.assertEqual([t[0] for t in self.ids()], [b, a])
        tracks.update(self.d, a, name="Bass", kind="bass")
        tracks.remove(self.d, b)
        self.assertEqual([t[0] for t in self.ids()], [a])
        self.assertEqual(tracks.hidden(self.d), [b])
        tracks.restore(self.d, self.sid, "P2")
        self.assertEqual([t[0] for t in self.ids()], [a, b])
        # a later import is a track at once, beside the ones changed by hand
        up = self.d / "up2.musicxml"
        musicxml.write(two_part_score(), up)
        sid2 = sources.import_file(self.d, up, "Other.musicxml")["id"]
        self.assertEqual([t[0] for t in self.ids()], [a, b, f"{sid2}-P1", f"{sid2}-P2"])
        # a source removed takes its versions (and tracks left empty) with it
        sources.delete(self.d, self.sid)
        self.assertEqual([t[0] for t in self.ids()], [f"{sid2}-P1", f"{sid2}-P2"])


if __name__ == "__main__":
    unittest.main()
