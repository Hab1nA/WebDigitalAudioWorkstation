"""Band parts: repeats written out in playing order, measure lengths, the bar-by-bar map onto the song, the room."""

import unittest
import xml.etree.ElementTree as ET

from drumscribe.core import musicxml
from drumscribe.ui import band, qr
from drumscribe.ui.room import Room


def score(measures: list[str], parts: int = 1, time: str = "<beats>4</beats><beat-type>4</beat-type>") -> ET.Element:
    """A partwise score; each measure's text is inserted after a whole-bar note (divisions 1)."""
    plist = "".join(f'<score-part id="P{p + 1}"><part-name>Part {p + 1}</part-name></score-part>' for p in range(parts))
    body = ""
    for p in range(parts):
        ms = ""
        for i, extra in enumerate(measures):
            attrs = f"<attributes><divisions>1</divisions><time>{time}</time></attributes>" if i == 0 else ""
            dur = 4
            if extra.startswith("dur="):
                dur, extra = int(extra[4]), extra[5:]
            ms += f'<measure number="{i + 1}">{attrs}<note><pitch><step>C</step><octave>4</octave></pitch><duration>{dur}</duration></note><words-marker>{i}</words-marker>{extra}</measure>'
        body += f'<part id="P{p + 1}">{ms}</part>'
    return ET.fromstring(f"<score-partwise><part-list>{plist}</part-list>{body}</score-partwise>")


FWD = '<barline location="left"><repeat direction="forward"/></barline>'
BACK = '<barline location="right"><repeat direction="backward"/></barline>'


def ending(n: str, start=True, stop=True, last=False) -> str:
    s = f'<barline location="left"><ending number="{n}" type="start"/></barline>' if start else ""
    if stop:
        rep = "" if last else '<repeat direction="backward"/>'
        kind = "discontinue" if last else "stop"
        s += f'<barline location="right">{rep}<ending number="{n}" type="{kind}"/></barline>'
    return s


def order(ms):
    return musicxml.play_order(musicxml.measures(score(ms).find("part")))


def song_bars(n=4, beats=4, period=0.5, t0=1.0, first=None):
    bars, t = [], t0
    for i in range(n):
        k = first if (i == 0 and first) else beats
        bs = [round(t + j * period, 4) for j in range(k)]
        t += k * period
        bars.append({"start": bs[0], "end": round(t, 4), "beats": bs})
    return bars


class BandTest(unittest.TestCase):
    def test_plain_score_is_in_order(self):
        assert order(["", "", ""]) == [0, 1, 2]


    def test_simple_repeat_and_times(self):
        assert order(["", FWD, BACK, ""]) == [0, 1, 2, 1, 2, 3]
        assert order([FWD, '<barline location="right"><repeat direction="backward" times="3"/></barline>']) == [0, 1, 0, 1, 0, 1]
        assert order(["", BACK, ""]) == [0, 1, 0, 1, 2]  # no forward repeat: from the start


    def test_voltas(self):
        # |: A | B |1. C :|2. D | E
        ms = [FWD, "", ending("1"), ending("2", last=True), ""]
        assert order(ms) == [0, 1, 2, 0, 1, 3, 4]
        # a later repeat after the endings counts its passes from 1 again
        assert order(ms + [FWD, ending("1"), ending("2", last=True)]) == [0, 1, 2, 0, 1, 3, 4, 5, 6, 5, 7]


    def test_dal_segno_al_coda_and_fine(self):
        segno = '<direction><direction-type><segno/></direction-type><sound segno="s"/></direction>'
        tocoda = '<direction><direction-type><words>To Coda</words></direction-type><sound tocoda="c"/></direction>'
        coda = '<direction><direction-type><coda/></direction-type><sound coda="c"/></direction>'
        ds = '<direction><direction-type><words>D.S. al Coda</words></direction-type><sound dalsegno="s"/></direction>'
        assert order(["", segno, tocoda, ds, coda, ""]) == [0, 1, 2, 3, 1, 2, 4, 5]
        fine = '<direction><direction-type><words>Fine</words></direction-type><sound fine="yes"/></direction>'
        dc = '<direction><direction-type><words>D.C. al Fine</words></direction-type></direction>'  # words only
        assert order(["", fine, "", dc]) == [0, 1, 2, 3, 0, 1]
        # repeats are not taken again after the jump; the last ending is
        assert order([FWD, ending("1"), ending("2", last=True), '<direction><sound dacapo="yes"/></direction>']) == [0, 1, 0, 2, 3, 0, 2, 3]


    def test_unroll_rebuilds_every_part_and_drops_repeat_marks(self):
        root = score(["", FWD, BACK, ""], parts=2)
        out, ms, order_ = musicxml.unroll(root)
        assert order_ == [0, 1, 2, 1, 2, 3]
        for p in out.findall("part"):
            nums = [m.findtext("words-marker") for m in p.findall("measure")]
            assert nums == ["0", "1", "2", "1", "2", "3"]
            assert [m.get("number") for m in p.findall("measure")] == ["1", "2", "3", "4", "5", "6"]
            assert not list(p.iter("repeat"))
        assert [m.length for m in ms] == [4] * 6
        one = musicxml.only_part(out, "P2")
        assert [p.get("id") for p in one.findall("part")] == ["P2"]
        assert [sp.get("id") for sp in one.iter("score-part")] == ["P2"]


    def test_unroll_drops_jump_marks_but_keeps_rehearsal_marks(self):
        segno = '<direction><direction-type><segno/></direction-type><sound segno="s"/></direction>'
        reh = '<direction><direction-type><rehearsal>B</rehearsal></direction-type></direction>'
        ds = '<direction><direction-type><words>D.S. al Coda</words></direction-type><sound dalsegno="s"/></direction>'
        out, _, order_ = musicxml.unroll(score(["", segno + reh, ds]))
        self.assertEqual(order_, [0, 1, 2, 1, 2])
        self.assertFalse(list(out.iter("segno")))
        self.assertFalse([w for w in out.iter("words") if "D.S." in (w.text or "")])
        self.assertEqual([r.text for r in out.iter("rehearsal")], ["B", "B"])

    def test_unroll_fills_empty_bars_with_rests(self):
        root = ET.fromstring(
            '<score-partwise><part-list><score-part id="P1"><part-name>Bass</part-name></score-part></part-list>'
            '<part id="P1"><measure number="1"><attributes><divisions>2</divisions><staves>2</staves>'
            '<time><beats>3</beats><beat-type>4</beat-type></time></attributes></measure>'
            '<measure number="2"><note><pitch><step>C</step><octave>2</octave></pitch><duration>6</duration></note></measure>'
            '</part></score-partwise>')
        out, ms, _ = musicxml.unroll(root)
        first, second = out.find("part").findall("measure")
        rests = first.findall("note")
        self.assertEqual([n.findtext("staff") for n in rests], ["1", "2"])
        self.assertEqual([n.findtext("duration") for n in rests], ["6", "6"])
        self.assertEqual(first.find("backup/duration").text, "6")
        self.assertEqual(len(second.findall("note")), 1)  # bars with notes are left alone
        self.assertEqual([m.length for m in ms], [3, 3])

    def test_lengths_and_pickup(self):
        root = score(["dur=1", "", ""])
        ms = musicxml.measures(root.find("part"))
        assert [m.length for m in ms] == [1, 4, 4] and musicxml.pickup(ms)
        root = score(["", ""], time="<beats>6</beats><beat-type>8</beat-type>")
        assert all(m.time_q == 3 for m in musicxml.measures(root.find("part")))


    def test_knots_bar_by_bar(self):
        bars = song_bars()
        k = band.knots([{"length": 4, "time_q": 4}] * 2, False, 1, bars)
        assert k[0] == [0, 3.0] and k[4] == [4, 5.0] and k[-1] == [8, 7.0]
        # a 6/8 score over 2-beat bars, and a pickup over the end of the bar before
        k = band.knots([{"length": 1, "time_q": 4}, {"length": 4, "time_q": 4}], True, 1, bars)
        assert k[0] == [0, 2.5] and k[1] == [1, 3.0]
        # before the song's first bar and after its last: the edge bars' beat length
        k = band.knots([{"length": 4, "time_q": 4}] * 6, False, -1, bars)
        assert k[0] == [0, -1.0] and k[-1][1] == 11.0


    def test_room_position_and_loop(self):
        r = Room()
        r.update({"song": "x", "playing": True, "pos": 10.0, "at": 100.0})
        assert r.position(103.0) == 13.0
        r.update({"rate": 0.5, "pos": 10.0, "at": 100.0})
        assert r.position(104.0) == 12.0
        r.update({"rate": 1.0, "pos": 10.0, "at": 100.0, "loop": {"a": 10.0, "b": 12.0}})
        assert abs(r.position(103.0) - 11.0) < 1e-9
        s = r.update({"playing": False})  # pause: keeps the position it had
        assert not s["playing"] and s["pos"] > 0
        s = r.update({"song": "y"})
        assert s["pos"] == 0 and not s["playing"] and s["loop"] is None


    def test_qr_sizes(self):
        assert len(qr.matrix("http://192.168.1.23:8765/follow")) == 29  # version 3
        assert "<svg" in qr.svg("hi")


if __name__ == "__main__":
    unittest.main()
