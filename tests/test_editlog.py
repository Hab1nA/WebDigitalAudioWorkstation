"""The song's edit log (core/editlog.py): one log and undo history for the whole song; parts register their ops."""

import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from drumscribe.core import editlog


class EditLogTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_grid_ops_and_undo(self):
        editlog.push(self.dir, {"op": "grid", "scale": 2, "bar_shift": 1})
        editlog.push(self.dir, {"op": "grid", "scale": 2, "bar_shift": 1, "meter": 3})
        self.assertEqual(editlog.grid_state(editlog.load_tempo(self.dir)), {"scale": 2, "bar_shift": 1, "meter": 3})
        editlog.undo(self.dir)
        self.assertEqual(editlog.grid_state(editlog.load_tempo(self.dir))["meter"], None)
        for bad in ({"op": "grid", "scale": 3}, {"op": "grid", "meter": 9}, {"op": "nope"}):
            with self.assertRaises(ValueError):
                editlog.push(self.dir, bad)

    def test_first_bar_number(self):
        pickup, full = [2, 4, 4], [4, 4, 4]
        log = lambda: editlog.load_tempo(self.dir)  # noqa: E731
        self.assertEqual((editlog.first_bar(log(), pickup), editlog.first_bar(log(), full)), (0, 1))  # defaults
        editlog.push(self.dir, {"op": "barnum", "first": -1})
        self.assertEqual(editlog.first_bar(log(), pickup), -1)
        self.assertEqual(editlog.load(self.dir)["ops"], [])  # a song op: in the tempo log, shared by all versions
        editlog.push(self.dir, {"op": "barnum", "first": None})  # back to the default
        self.assertEqual(editlog.first_bar(log(), pickup), 0)
        editlog.undo(self.dir)
        self.assertEqual(editlog.barnum_state(log()), -1)
        for bad in ({"op": "barnum", "first": 1.5}, {"op": "barnum", "first": 500}, {"op": "barnum", "first": True}):
            with self.assertRaises(ValueError):
                editlog.push(self.dir, bad)

    def test_start_bar(self):
        starts = [-0.5, 0.5, 2.5, 4.5]  # a pickup, then bars
        log = lambda: editlog.load_tempo(self.dir)  # noqa: E731
        self.assertEqual(editlog.start_bar(log(), starts, 0), 1)  # default: the bar numbered 1
        self.assertEqual(editlog.start_bar(log(), starts, 1), 0)
        self.assertEqual(editlog.start_bar(log(), starts, -5), 3)  # clamped to the song
        editlog.push(self.dir, {"op": "start", "t": 2.4})
        self.assertEqual(editlog.start_bar(log(), starts, 0), 2)  # the bar line nearest the time set
        self.assertEqual(editlog.load(self.dir)["ops"], [])  # a song op, in the tempo log
        editlog.push(self.dir, {"op": "start", "t": None})
        self.assertIsNone(editlog.start_state(log()))
        for bad in ({"op": "start", "t": "x"}, {"op": "start", "t": True}, {"op": "start", "t": 1e9}):
            with self.assertRaises(ValueError):
                editlog.push(self.dir, bad)

    def test_exports_follow_the_song_numbering(self):
        from drumscribe.parts.drums.export import write_lilypond, write_musicxml
        from drumscribe.parts.drums.quantize import Bar, Beat

        bars = [Bar([Beat(i, i + 1, 4, {}) for i in range(n)]) for n in (2, 4, 4)]
        out = self.dir / "s.musicxml"
        write_musicxml(bars, out, "t")
        self.assertEqual(re.findall(r'<measure number="(-?\d+)"', out.read_text()), ["0", "1", "2"])
        write_musicxml(bars, out, "t", first=1)
        self.assertEqual(re.findall(r'<measure number="(-?\d+)"', out.read_text()), ["1", "2", "3"])
        ly = self.dir / "s.ly"
        write_lilypond(bars, ly, "t", first=-1)
        self.assertIn("\\set Score.currentBarNumber = #0 ", ly.read_text())

    def test_parts_register_their_ops(self):
        from drumscribe.parts.drums import revision  # noqa: F401  registers add / delete / move / label / batch / review

        self.assertTrue({"grid", "add", "delete", "move", "label", "batch", "review"} <= set(editlog.VALIDATORS))
        with self.assertRaises(ValueError):
            editlog.push(self.dir, {"op": "label", "t": 1.0, "family": "hihat", "label": "banjo"})
        editlog.push(self.dir, {"op": "label", "t": 1.0, "family": "hihat", "label": "hh_open", "teach": True})
        editlog.push(self.dir, {"op": "grid", "scale": 1, "bar_shift": 0})
        self.assertEqual(editlog.song_summary(self.dir)["head"], 2)  # one history for both logs


class MarkerTest(unittest.TestCase):
    """Sections: "marker" ops in the tempo log, landing on the nearest bar line."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.starts = [0.0, 2.0, 4.0, 6.0, 8.0]

    def marks(self, starts=None):
        return editlog.markers(editlog.load_tempo(self.dir), starts or self.starts)

    def test_set_rename_remove_and_undo(self):
        editlog.push(self.dir, {"op": "marker", "t": 0.0, "name": "A"})
        editlog.push(self.dir, {"op": "marker", "t": 4.1, "name": "B"})  # snaps to the bar at 4.0
        editlog.push(self.dir, {"op": "marker", "t": 4.0, "name": "B1"})  # same bar: rename
        self.assertEqual(self.marks(), {0: "A", 2: "B1"})
        self.assertEqual(editlog.load(self.dir)["ops"], [])  # the song's, not the version's
        editlog.push(self.dir, {"op": "marker", "t": 0.0, "name": None})
        self.assertEqual(self.marks(), {2: "B1"})
        editlog.undo(self.dir)
        self.assertEqual(self.marks(), {0: "A", 2: "B1"})

    def test_kept_by_time_through_grid_changes(self):
        editlog.push(self.dir, {"op": "marker", "t": 4.0, "name": "B"})
        self.assertEqual(self.marks([0.0, 1.0, 2.0, 3.0, 4.0, 5.0]), {4: "B"})  # tempo x2: more bars, same place
        self.assertEqual(self.marks([0.0, 2.0]), {})  # past the last bar: not shown there

    def test_bad_markers(self):
        for op in ({"op": "marker", "name": "A"}, {"op": "marker", "t": 1.0, "name": " "},
                   {"op": "marker", "t": 1.0, "name": "x" * (editlog.MARKER_NAME_MAX + 1)}):
            with self.assertRaises(ValueError):
                editlog.push(self.dir, op)


class LegacyLogTest(unittest.TestCase):
    """A song from before versions: grid ops among the drum ops in edits.json."""

    def setUp(self):
        from drumscribe.parts.drums import revision  # noqa: F401  (registers the drum ops)

        self.dir = Path(tempfile.mkdtemp())
        self.old = {"ops": [{"op": "label", "t": 1.0, "family": "hihat", "label": "hh_open", "ts": 10.0},
                            {"op": "grid", "scale": 2, "bar_shift": 0, "ts": 11.0},
                            {"op": "delete", "t": 2.0, "family": "snare", "ts": 12.0},
                            {"op": "grid", "scale": 2, "bar_shift": 1, "ts": 13.0}],  # undone (redo history)
                    "head": 3, "touched": [10.0, 11.0, 12.0, 13.0, 14.0]}
        (self.dir / "edits.json").write_text(json.dumps(self.old))

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_reading_splits_in_memory_and_writes_nothing(self):
        before = (self.dir / "edits.json").read_bytes()
        part, tempo = editlog.load(self.dir), editlog.load_tempo(self.dir)
        self.assertEqual(([o["op"] for o in part["ops"]], part["head"]), (["label", "delete"], 2))
        self.assertEqual((len(tempo["ops"]), tempo["head"]), (2, 1))
        self.assertEqual(editlog.grid_state(tempo), {"scale": 2, "bar_shift": 0, "meter": None})
        self.assertEqual(editlog.song_summary(self.dir)["head"], 3)
        self.assertEqual((self.dir / "edits.json").read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["edits.json"])

    def test_first_change_migrates_with_a_backup(self):
        editlog.push(self.dir, {"op": "add", "t": 3.0, "label": "kick"})
        self.assertEqual(json.loads((self.dir / "edits.json.pre-versions").read_text()), self.old)
        part = json.loads((self.dir / "edits.json").read_text())
        self.assertEqual([o["op"] for o in part["ops"]], ["label", "delete", "add"])
        tempo = json.loads((self.dir / "tempo_edits.json").read_text())
        self.assertEqual((len(tempo["ops"]), tempo["head"]), (1, 1))  # the new op dropped the undone grid op

    def test_one_undo_history_across_the_two_logs(self):
        # in effect: label (10), grid (11), delete (12); undo goes back newest first, redo forward oldest first
        editlog.undo(self.dir)
        self.assertEqual((editlog.load(self.dir)["head"], editlog.load_tempo(self.dir)["head"]), (1, 1))
        editlog.undo(self.dir)
        self.assertEqual((editlog.load(self.dir)["head"], editlog.load_tempo(self.dir)["head"]), (1, 0))
        editlog.redo(self.dir)
        self.assertEqual((editlog.load(self.dir)["head"], editlog.load_tempo(self.dir)["head"]), (1, 1))
        editlog.redo(self.dir)
        self.assertEqual((editlog.load(self.dir)["head"], editlog.load_tempo(self.dir)["head"]), (2, 1))
        editlog.redo(self.dir)  # the grid op that was undone before versions
        self.assertEqual(editlog.grid_state(editlog.load_tempo(self.dir))["bar_shift"], 1)


class VersionsTest(unittest.TestCase):
    def setUp(self):
        from drumscribe.parts.drums import revision  # noqa: F401

        self.dir = Path(tempfile.mkdtemp())
        editlog.push(self.dir, {"op": "label", "t": 1.0, "family": "hihat", "label": "hh_open"})
        editlog.push(self.dir, {"op": "grid", "scale": 2, "bar_shift": 0})

    def tearDown(self):
        shutil.rmtree(self.dir)

    def ops(self):
        log = editlog.load(self.dir)
        return [o["op"] for o in log["ops"][: log["head"]]]

    def test_versions_are_separate_scores_with_one_tempo(self):
        self.assertEqual(editlog.versions(self.dir)["versions"][0]["name"], editlog.MAIN_NAME)
        vid = editlog.create_version(self.dir, "简化版")
        self.assertEqual(editlog.versions(self.dir)["active"], vid)
        self.assertEqual(self.ops(), ["label"])  # a copy of the main version's edits
        self.assertFalse(editlog.song_summary(self.dir)["can_redo"])
        editlog.push(self.dir, {"op": "delete", "t": 2.0, "family": "snare"})
        editlog.push(self.dir, {"op": "grid", "scale": 2, "bar_shift": 1})  # tempo: for every version
        self.assertEqual(self.ops(), ["label", "delete"])
        editlog.switch_version(self.dir, editlog.MAIN)
        self.assertEqual(self.ops(), ["label"])
        self.assertEqual(editlog.grid_state(editlog.load_tempo(self.dir))["bar_shift"], 1)
        with self.assertRaises(ValueError):
            editlog.create_version(self.dir, "简化版")  # names are unique
        editlog.rename_version(self.dir, vid, "给新人练")
        self.assertEqual([v["name"] for v in editlog.versions(self.dir)["versions"]], [editlog.MAIN_NAME, "给新人练"])

    def test_versions_from_before_bases_replay_on_the_transcription(self):
        (self.dir / editlog.VERSIONS_JSON).write_text(json.dumps({"active": "main", "versions": [
            {"id": "main", "name": editlog.MAIN_NAME, "created": None, "from": None}]}))
        self.assertEqual(editlog.version_base(self.dir), editlog.TRANSCRIPTION)
        vid = editlog.create_version(self.dir, "简化版")
        self.assertEqual(editlog.version_base(self.dir, vid), editlog.TRANSCRIPTION)

    def test_a_version_made_from_an_imported_one_keeps_its_base(self):
        base = {"kind": "import", "dir": "imports/abc"}
        (self.dir / editlog.VERSIONS_JSON).write_text(json.dumps({"active": "abc", "versions": [
            {"id": "main", "name": editlog.MAIN_NAME, "created": None, "from": None},
            {"id": "abc", "name": "MuseScore 谱", "created": 1.0, "from": "main", "base": base}]}))
        vid = editlog.create_version(self.dir, "简化版")
        self.assertEqual(editlog.version_base(self.dir, vid), base)
        self.assertEqual(editlog.version_base(self.dir), base)  # the new one is active
        self.assertEqual(editlog.version_base(self.dir, editlog.MAIN), editlog.TRANSCRIPTION)

    def test_delete(self):
        vid = editlog.create_version(self.dir, "现场版")
        editlog.push(self.dir, {"op": "add", "t": 3.0, "label": "crash"})
        editlog.delete_version(self.dir, vid)
        d = editlog.versions(self.dir)
        self.assertEqual((d["active"], [v["id"] for v in d["versions"]]), (editlog.MAIN, [editlog.MAIN]))
        kept = list((self.dir / "versions" / "_deleted").glob(f"{vid}@*.json"))
        self.assertEqual(len(kept), 1)  # recoverable
        self.assertEqual(list((self.dir / "versions").glob(f"{vid}*")), [])
        with self.assertRaises(ValueError):
            editlog.delete_version(self.dir, editlog.MAIN)


if __name__ == "__main__":
    unittest.main()
