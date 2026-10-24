"""Where the library is (core/paths.py): settings and their order, the remembered --library, and refusing a library
on a disconnected external drive. Paths are read at import, so each case runs in a fresh interpreter."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from drumscribe.core import paths

CODE = "from drumscribe.core import paths; import json; print(json.dumps([str(paths.WORK), paths.WORK_FROM, str(paths.DATA)]))"


def where(**env) -> tuple[str, str, str]:
    e = {k: v for k, v in os.environ.items() if not k.startswith("DRUMSCRIBE_")}
    e.update(env)
    out = subprocess.run([sys.executable, "-c", CODE], env=e, capture_output=True, text=True, check=True).stdout
    return tuple(json.loads(out.strip().splitlines()[-1]))


class PathsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = self.tmp / "cfg"  # XDG_CONFIG_HOME: a config of our own

    def test_order(self):
        lib = self.tmp / "lib"
        (self.cfg / "drumscribe").mkdir(parents=True)
        (self.cfg / "drumscribe" / "config.json").write_text(json.dumps({"library": str(self.tmp / "remembered")}))
        base = {"XDG_CONFIG_HOME": str(self.cfg)}
        self.assertEqual(where(**base)[0], str((self.tmp / "remembered").resolve()))
        self.assertEqual(where(**base, DRUMSCRIBE_ROOT=str(self.tmp))[0], str(self.tmp.resolve() / "work"))
        self.assertEqual(where(**base, DRUMSCRIBE_ROOT=str(self.tmp), DRUMSCRIBE_LIBRARY=str(lib))[0], str(lib.resolve()))
        # the models stay with the program wherever the library is
        self.assertEqual(where(**base, DRUMSCRIBE_LIBRARY=str(lib))[2], str(paths.CHECKOUT / "data"))

    def test_default(self):
        work, src, _ = where(XDG_CONFIG_HOME=str(self.cfg))
        self.assertEqual((work, src), (str(paths.default_library(paths.CHECKOUT)), "default"))

    def test_default_without_work_folder(self):
        # an exported copy has no work/: the library goes to the home folder, outside the program
        lib = paths.default_library(self.tmp)
        self.assertIn(lib, (Path.home() / "Music" / "drumscribe", Path.home() / "drumscribe"))
        (self.tmp / "work").mkdir()
        self.assertEqual(paths.default_library(self.tmp), self.tmp / "work")

    def test_check_library(self):
        self.assertIsNone(paths.check_library(self.tmp / "new"))  # created: its parent exists
        self.assertTrue((self.tmp / "new").is_dir())
        self.assertIn("不存在", paths.check_library(self.tmp / "no" / "such"))
        self.assertFalse((self.tmp / "no").exists())
        self.assertIn("没有接上", paths.check_library(Path("/Volumes/drumscribe-test-not-mounted/library")))
        self.assertFalse(Path("/Volumes/drumscribe-test-not-mounted").exists())


if __name__ == "__main__":
    unittest.main()
