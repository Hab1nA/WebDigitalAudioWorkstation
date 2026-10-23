"""The song's edit log (core/editlog.py): one log and undo history for the whole song; parts register their ops."""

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
        self.assertEqual(editlog.grid_state(editlog.load(self.dir)), {"scale": 2, "bar_shift": 1, "meter": 3})
        editlog.undo(self.dir)
        self.assertEqual(editlog.grid_state(editlog.load(self.dir))["meter"], None)
        for bad in ({"op": "grid", "scale": 3}, {"op": "grid", "meter": 9}, {"op": "nope"}):
            with self.assertRaises(ValueError):
                editlog.push(self.dir, bad)

    def test_parts_register_their_ops(self):
        from drumscribe.parts.drums import revision  # noqa: F401  registers add / delete / move / label / batch / review

        self.assertTrue({"grid", "add", "delete", "move", "label", "batch", "review"} <= set(editlog.VALIDATORS))
        with self.assertRaises(ValueError):
            editlog.push(self.dir, {"op": "label", "t": 1.0, "family": "hihat", "label": "banjo"})
        editlog.push(self.dir, {"op": "label", "t": 1.0, "family": "hihat", "label": "hh_open", "teach": True})
        editlog.push(self.dir, {"op": "grid", "scale": 1, "bar_shift": 0})
        self.assertEqual(editlog.summary(editlog.load(self.dir))["head"], 2)  # one history for both


if __name__ == "__main__":
    unittest.main()
