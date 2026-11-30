"""Band parts: repeats written out in playing order, measure lengths, the bar-by-bar map onto the song, the room."""

import os
import unittest
import xml.etree.ElementTree as ET

from drumscribe.core import musicxml, sources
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


    def test_knots_anchors(self):
        bars = song_bars(8)
        four = [{"length": 4, "time_q": 4}]
        # the recording has two bars the score does not (after its 2nd measure): the cursor waits there
        k = dict(map(tuple, sources.knots(four * 4, False, [{"measure": 0, "bar": 0}, {"measure": 2, "bar": 4}], bars)))
        assert k[0] == 1.0 and k[8] == 5.0 and k[8.0001] == 9.0 and k[16] == 13.0
        # the recording leaves out the score's 3rd measure: it gets no time, the 4th is on the next bar
        pts = sources.knots(four * 4, False, [{"measure": 0, "bar": 0}, {"measure": 3, "bar": 2}], bars)
        k = dict(map(tuple, pts))
        assert k[8] == 5.0 and k[12] == 5.0 and k[16] == 7.0
        assert all(b[0] > a[0] and b[1] >= a[1] for a, b in zip(pts, pts[1:]))
        with self.assertRaises(ValueError):
            sources.check_anchors([{"measure": 0, "bar": 3}, {"measure": 2, "bar": 3}])
        assert sources.anchors({"start_bar": 2}, 1) == [{"measure": 0, "bar": 2}]
        assert sources.anchors({"start_bar": None}, 1) == [{"measure": 0, "bar": 1}]

    def test_tidy_dynamics(self):
        dyn = lambda d: f"<direction><direction-type><dynamics><{d}/></dynamics></direction-type></direction>"  # noqa: E731
        part = lambda bars: ET.fromstring("<score-partwise><part id='P1'>" + "".join(  # noqa: E731
            f"<measure>{''.join(map(dyn, b))}<note/></measure>" for b in bars) + "</part></score-partwise>")
        marks = lambda r: [d[0].tag for d in r.iter("dynamics")]  # noqa: E731
        r = part([["ff", "mf", "ff"], ["ff", "mf"]])  # a velocity per note: more marks than bars, all dropped
        assert musicxml.tidy_dynamics(r) == 5 and marks(r) == []
        r = part([["mf"], ["mf"], ["f"], []])  # otherwise only a mark repeating the one before it goes
        assert musicxml.tidy_dynamics(r) == 1 and marks(r) == ["mf", "f"]
        both = ("<direction><direction-type><dynamics><ff/></dynamics></direction-type>"
                "<direction-type><words>cresc.</words></direction-type></direction>")
        r = ET.fromstring(f"<score-partwise><part id='P1'><measure>{both}{dyn('mf')}{dyn('ff')}</measure></part></score-partwise>")
        musicxml.tidy_dynamics(r)
        assert [w.text for w in r.iter("words")] == ["cresc."]  # a direction holding more than a dynamic stays

    def test_drop_tab_slurs(self):
        clefs = '<attributes><clef number="1"><sign>F</sign></clef><clef number="2"><sign>TAB</sign></clef></attributes>'
        note = lambda st: f'<note><staff>{st}</staff><notations><slur type="start"/></notations></note>'  # noqa: E731
        r = ET.fromstring(f"<score-partwise><part id='P1'><measure>{clefs}{note(1)}{note(2)}</measure></part></score-partwise>")
        assert musicxml.drop_tab_slurs(r) == 1 and len(list(r.iter("slur"))) == 1
        r = ET.fromstring("<score-partwise><part id='P1'><measure><attributes><clef><sign>TAB</sign></clef></attributes>"
                          '<note><notations><slur type="start"/></notations></note></measure></part></score-partwise>')
        assert musicxml.drop_tab_slurs(r) == 1 and not list(r.iter("slur"))  # tablature only too: the views draw H / P

    def test_mark_tab_techniques(self):
        import re as _re
        import tempfile
        from pathlib import Path

        clefs = ('<attributes><divisions>1</divisions><staves>2</staves><clef number="1"><sign>F</sign></clef>'
                 '<clef number="2"><sign>TAB</sign></clef></attributes>')

        def note(staff, step, octave, fret=None, tie=None, extra="", tech="", play=""):
            t = f'<tie type="{tie}"/>' if tie else ""
            tied = f'<tied type="{tie}"/>' if tie else ""
            ft = f"<string>3</string><fret>{fret}</fret>" if fret is not None else ""
            return (f"<note><pitch><step>{step}</step><octave>{octave}</octave></pitch><duration>1</duration>{t}"
                    f"<type>quarter</type><notehead>normal</notehead><staff>{staff}</staff><notations><technical>{tech}{ft}</technical>"
                    f"{tied}{extra}</notations>{play}</note>")

        mute = "<play><mute>straight</mute></play>"
        slap = '<?GP <root><bass-attack type="slap"/></root>?>'
        bar1 = (clefs + note(1, "A", 2, play=mute) + note(1, "B", 2) + note(1, "C", 3) + note(1, "C", 3)
                + "<backup><duration>4</duration></backup>"
                + note(2, "A", 1, 0, play=mute) + note(2, "B", 1, 2, tech='<hammer-on type="start" number="1">H</hammer-on>')
                + note(2, "A", 1, 0, tech='<hammer-on type="stop" number="1"/>', extra=slap)
                + note(2, "C", 2, 3, tie="start", extra="<articulations><falloff/></articulations>"))
        bar2 = (note(1, "C", 3) + note(1, "D", 3) + note(1, "D", 3) + note(1, "D", 3) + "<backup><duration>4</duration></backup>"
                + note(2, "C", 2, 3, tie="stop") + note(2, "D", 2, 5, tie="start") + note(2, "D", 2, 5, tie="stop")
                + note(2, "D", 2, 5, extra="<articulations><scoop/></articulations>"))
        xml = f"<score-partwise><part id='P1'><measure number='1'>{bar1}</measure><measure number='2'>{bar2}</measure></part></score-partwise>"
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "s.xml"
            f.write_text(xml)
            r = musicxml.read(f)  # Guitar Pro's slap / pop instruction is kept as an element
        counts = musicxml.mark_tab_techniques(r)
        ids = [n.get("id") for n in r.iter("note") if (n.findtext("staff") or "1") == "2"]
        assert ids[0].endswith(".x") and ids[3].endswith(".od")
        m = _re.fullmatch(r"tab-(\d+)\.lP(\d+)", ids[1])  # 2 -> 0 is a pull-off, though Guitar Pro writes "H"
        assert m and ids[2] == f"tab-{m.group(2)}.aS"
        assert ids[4].endswith(".tp") and ids[6].endswith(".th") and ids[7].endswith(".su")  # "(3)" starts bar 2; 5~5 inside it
        assert [n.findtext("notehead") for n in r.iter("note")][0] == "x"  # the notation's dead note
        assert all(n.find("notations/tied") is None for n in r.iter("note") if n.findtext("staff") == "2")  # tab: no tie arcs
        assert not list(r.iter("bass-attack")) and not list(r.iter("falloff")) and counts["x"] == 1

    def test_drop_chord_beams(self):
        note = lambda chord, beam: f"<note>{'<chord/>' if chord else ''}<beam number='1'>{beam}</beam></note>"  # noqa: E731
        r = ET.fromstring("<score-partwise><part id='P1'><measure>" + note(False, "begin") + note(True, "begin")
                          + note(False, "end") + note(True, "end") + "</measure></part></score-partwise>")
        assert musicxml.drop_chord_beams(r) == 2
        assert [n.findtext("beam") for n in r.iter("note")] == ["begin", None, "end", None]  # a chord's first note keeps it

    def test_drop_chord_symbols(self):
        words = lambda w: f"<direction><direction-type><words>{w}</words></direction-type></direction>"  # noqa: E731
        r = ET.fromstring("<score-partwise><part id='P1'><measure><harmony><root><root-step>F</root-step></root></harmony>"
                          + "".join(map(words, ["F#", "Bbm7", "G/B", "Clean", "Overdrive &amp; Wah"])) + "<note/></measure></part></score-partwise>")
        assert musicxml.drop_chord_symbols(r) == 4
        assert [w.text for w in r.iter("words")] == ["Clean", "Overdrive & Wah"] and r.find(".//harmony") is None

    def test_import_records_its_steps_and_reads_old_sources(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            up = d / "up.musicxml"
            musicxml.write(score(["", FWD, BACK, ""]), up)
            meta = sources.import_file(d, up, "Bass.musicxml")
            assert [s["step"] for s in meta["steps"]] == ["convert", "unroll", "tidy_dynamics", "drop_tab_slurs", "drop_chord_beams"]
            assert meta["steps"][1] == {"step": "unroll", "from": 4, "to": 6, "changed": True}
            assert (d / "sources" / meta["id"] / "linear.musicxml").exists() and not up.exists()
            # a source from before sources/ (band/<id>/, an older build): found where it is, rebuilt on reading
            old = d / "band" / "abcd1234"
            old.mkdir(parents=True)
            musicxml.write(score(["", ""]), old / "score.musicxml")
            (old / "meta.json").write_text('{"id": "abcd1234", "file": "x.xml", "label": "x", "uploaded": 1, "start_bar": 2, "build": 3}')
            got = {m["id"]: m for m in sources.sources(d)}
            assert set(got) == {meta["id"], "abcd1234"} and got["abcd1234"]["build"] == sources.BUILD
            assert sources.anchors(got["abcd1234"], 1) == [{"measure": 0, "bar": 2}]
            sources.set_align(d, "abcd1234", [{"measure": 0, "bar": 5}])
            assert sources.anchors(sources.current(old), 1) == [{"measure": 0, "bar": 5}]
            sources.delete(d, "abcd1234")
            assert [m["id"] for m in sources.sources(d)] == [meta["id"]] and any((d / "band" / "_deleted").iterdir())
            with self.assertRaises(sources.NotFound):
                sources.part_xml(d, meta["id"], "nope")
            assert b"<part " in sources.part_xml(d, meta["id"], "P1")
            # kept once made (every follow view asks on each song change); made again when the score is rebuilt
            from unittest import mock

            with mock.patch.object(musicxml, "only_part", side_effect=AssertionError("made again")):
                sources.part_xml(d, meta["id"], "P1")
            lin = d / "sources" / meta["id"] / "linear.musicxml"
            os.utime(lin, ns=(lin.stat().st_atime_ns, lin.stat().st_mtime_ns + 10**9))
            with mock.patch.object(musicxml, "only_part", wraps=musicxml.only_part) as made:
                sources.part_xml(d, meta["id"], "P1")
            assert made.call_count == 1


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
