"""The .steps.lock file lock: two processes of the same song take turns (POSIX flock, msvcrt on Windows).

Child A holds the lock until child B has started and had time to ask for it; B must only get in after A leaves."""

import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

CHILD = """
import sys, time
from pathlib import Path
from drumscribe.core.steps import _locked

song_dir, log, tag, sentinel = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4])


def note(s):
    with log.open("a", encoding="utf-8") as f:
        f.write(s + "\\n")


if tag == "a":
    with _locked(song_dir):
        note("a enter")
        deadline = time.monotonic() + 10  # do not hang the test if B fails to start
        while not sentinel.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(1)  # B has had time to try the lock while it is held
        note("a exit")
else:
    sentinel.write_text("", encoding="utf-8")
    with _locked(song_dir):
        note("b enter")
    note("b exit")
"""


def lines(p: Path) -> list[str]:
    return p.read_text(encoding="utf-8").splitlines() if p.exists() else []


class StepsLockTest(unittest.TestCase):
    def test_second_process_waits(self):
        with tempfile.TemporaryDirectory() as tmp:
            song_dir, log, sentinel = Path(tmp), Path(tmp) / "order.log", Path(tmp) / "b-started"
            a = subprocess.Popen([sys.executable, "-c", CHILD, str(song_dir), str(log), "a", str(sentinel)])
            self.addCleanup(a.kill)
            deadline = time.monotonic() + 10
            while "a enter" not in lines(log) and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertIn("a enter", lines(log), "first process did not take the lock")
            b = subprocess.Popen([sys.executable, "-c", CHILD, str(song_dir), str(log), "b", str(sentinel)])
            self.addCleanup(b.kill)
            self.assertEqual(a.wait(timeout=15), 0)
            self.assertEqual(b.wait(timeout=15), 0)
            self.assertEqual(lines(log), ["a enter", "a exit", "b enter", "b exit"])


if __name__ == "__main__":
    unittest.main()
