"""Importing a MIDI / MuseScore file as a version (parts/drums/importer.py)."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

import mido
import numpy as np

from drumscribe.core import editlog
from drumscribe.parts.drums import importer, revision, view
from drumscribe.parts.drums.events import Hit, Transcription

GRID = list(np.arange(0, 40, 0.5))  # the song's beats: 120 BPM from 0 s


def write_midi(path: Path, notes: list[tuple[float, int]], bpm: float = 120, tpb: int = 480) -> None:
    """(quarter, GM pitch) notes on channel 10, at a tempo of its own."""
    mid = mido.MidiFile(ticks_per_beat=tpb)
    tr = mido.MidiTrack()
    mid.tracks.append(tr)
    tr.append(mido.MetaMessage("set_tempo", tempo=int(60e6 / bpm), time=0))
    ev = sorted([(round(q * tpb), "note_on", p) for q, p in notes] + [(round(q * tpb) + 60, "note_off", p) for q, p in notes])
    last = 0
    for t, kind, p in ev:
        tr.append(mido.Message(kind, channel=9, note=p, velocity=90 if kind == "note_on" else 0, time=t - last))
        last = t
    mid.save(path)


def groove(bars: int) -> list[tuple[float, int]]:
    """Kick on 1 and 3, snare on 2 and 4, eighth hi-hats."""
    out = []
    for b in range(bars):
        for k in range(8):
            q = 4 * b + k / 2
            out.append((q, 42))
            if k in (0, 4):
                out.append((q, 36))
            if k in (2, 6):
                out.append((q, 38))
    return out


def detected(notes: list[tuple[float, int]], at) -> list[Hit]:
    """What the detector found: the groove's kicks and snares at audio times at(quarter)."""
    fam = {36: "kick", 38: "snare"}
    return [Hit(at(q), fam[p], 100, 0.9, fine=fam[p]) for q, p in notes if p in fam]


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def run_import(self, notes, hits, **kw):
        src = self.dir / "in.mid"
        write_midi(src, notes, **kw)
        return importer.import_file(src, "in.mid", self.dir, GRID, hits)

    def test_offset_found_from_the_detected_hits(self):
        notes = groove(4)
        # the file starts at its bar 1; in the song that bar starts 3 beats in (1.5 s)
        hits = detected(notes, lambda q: 1.5 + q * 0.5)
        res = self.run_import(notes, hits, bpm=97)  # the file's own tempo does not matter
        self.assertEqual((res.alignment.ratio, res.alignment.offset), (1.0, 3))
        self.assertEqual(res.alignment.matched, 1.0 * len(hits) / len(notes))
        tr = Transcription.load(self.dir / importer.NOTES_JSON)
        self.assertEqual(len(tr.hits), len(notes))
        self.assertAlmostEqual(min(h.time for h in tr.hits), 1.5)
        self.assertEqual({h.fine for h in tr.hits}, {"kick", "snare", "hh_closed"})
        self.assertEqual(res.quarter_times[:3], [1.5, 2.0, 2.5])

    def test_double_tempo_file(self):
        notes = groove(4)
        hits = detected(notes, lambda q: 2.0 + q * 0.25)  # the grid counts half notes of the file
        res = self.run_import(notes, hits)
        self.assertEqual((res.alignment.ratio, res.alignment.offset), (0.5, 4))

    def test_unmapped_pitches_and_rolls(self):
        notes = [(0, 36), (1, 38), (1.02, 38), (2, 81)]  # a roll stroke 10 ms after the first, a triangle (81)
        res = self.run_import(notes, [], bpm=120)
        self.assertEqual((res.notes, res.unmapped), (2, {81: 1}))
        self.assertIn("81", res.summary())
        self.assertIsNone(res.alignment.matched)  # nothing detected: file start on the first beat

    def test_refuses_what_it_cannot_use(self):
        with self.assertRaises(importer.ImportFailed):
            self.run_import([(0, 81)], [])  # nothing on a kit piece
        with self.assertRaises(importer.ImportFailed):
            importer.import_file(self.dir / "x.txt", "x.txt", self.dir, GRID, [])
        bad = self.dir / "bad.mid"
        bad.write_bytes(b"not midi")
        with self.assertRaises(importer.ImportFailed):
            importer.import_file(bad, "bad.mid", self.dir, GRID, [])


class ScoreMarksTests(unittest.TestCase):
    def xml(self, measures: str) -> Path:
        p = Path(tempfile.mkdtemp()) / "s.musicxml"
        self.addCleanup(shutil.rmtree, p.parent)
        p.write_text(f'<score-partwise><part id="P1">{measures}</part></score-partwise>')
        return p

    def test_marks_at_measure_starts(self):
        mark = lambda t: f'<direction><direction-type><rehearsal>{t}</rehearsal></direction-type></direction>'  # noqa: E731
        note = lambda d: f"<note><duration>{d}</duration><voice>1</voice></note>"  # noqa: E731
        m = ('<measure number="0" implicit="yes"><attributes><divisions>2</divisions><time><beats>4</beats>'
             f'<beat-type>4</beat-type></time></attributes>{note(2)}</measure>'  # a one-beat pickup
             f'<measure number="1">{mark("A")}{note(8)}</measure>'
             f'<measure number="2">{mark("A")}{note(8)}</measure>'  # repeated mark (measure repeat copy): dropped
             f'<measure number="3"></measure>'  # no notes: the time signature's length
             f'<measure number="4">{mark("B 1")}{note(4)}<backup><duration>4</duration></backup>{note(8)}</measure>')
        self.assertEqual(importer.score_marks(self.xml(m)), [(1.0, "A"), (13.0, "B 1")])

    def test_repeats_skip_marks(self):
        m = '<measure number="1"><barline><repeat direction="forward"/></barline></measure>'
        self.assertIsNone(importer.score_marks(self.xml(m)))


class ImportedVersionTests(unittest.TestCase):
    """create_version with a base: an empty log on the imported notes."""

    def test_new_version_on_imported_notes(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        editlog.push(d, {"op": "add", "t": 1.0, "label": "crash"})  # main version's edit: not copied
        (d / "imports" / "x").mkdir(parents=True)
        Transcription("", [Hit(0.5, "kick", 90, 1.0, fine="kick")]).save(d / "imports" / "x" / view.IMPORT_NOTES)
        vid = revision.create_version(d, "MuseScore 谱", {"kind": "import", "dir": "imports/x"})
        self.assertEqual(editlog.versions(d)["active"], vid)
        self.assertEqual(editlog.load(d)["ops"], [])
        tr, info, state = revision.apply(d, view.base_transcription(d))
        self.assertEqual([(h.time, h.fine, i["source"]) for h, i in zip(tr.hits, info)], [(0.5, "kick", "imported")])
        self.assertEqual(state["model"], [])
        with self.assertRaises(ValueError):
            revision.create_version(d, "MuseScore 谱", {"kind": "import", "dir": "imports/x"})
        self.assertEqual(json.loads((d / editlog.VERSIONS_JSON).read_text())["versions"][1]["base"]["dir"], "imports/x")


class OriginalScoreTests(unittest.TestCase):
    """The score panel: an imported MuseScore version also offers its original score, read-only."""

    def test_original_while_unedited(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        imp = d / "imports" / "x"
        imp.mkdir(parents=True)
        Transcription("", [Hit(0.5, "kick", 90, 1.0, fine="kick")]).save(imp / view.IMPORT_NOTES)
        (imp / "score.musicxml").write_text("<score-partwise/>")
        (imp / importer.IMPORT_JSON).write_text(json.dumps({"source": "score.mscz", "quarter_times": [0.5, 1.0]}))
        self.assertEqual(view.score_info(d)["sources"], ["transcription"])  # main version: nothing else
        revision.create_version(d, "MuseScore 谱", {"kind": "import", "dir": "imports/x"})
        info = view.score_info(d)
        self.assertEqual((info["source"], info["sources"], info["edited"]), ("original", ["transcription", "original"], False))
        self.assertEqual(info["quarter_times"], [0.5, 1.0])
        self.assertEqual(view.score_musicxml(d, "original"), imp / "score.musicxml")
        revision.push(d, {"op": "delete", "t": 0.5, "family": "kick"})
        self.assertEqual(view.score_info(d)["source"], "transcription")  # edited: its own score first
        self.assertTrue(view.score_info(d, "original")["edited"])
        editlog.switch_version(d, editlog.MAIN)
        self.assertIsNone(view.score_musicxml(d, "original"))


if __name__ == "__main__":
    unittest.main()
