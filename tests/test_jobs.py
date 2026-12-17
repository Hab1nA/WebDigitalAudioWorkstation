"""Task queue (ui/jobs.py) over the processing steps (steps.py): what gets queued, in which order, and what happens
after failures, re-runs with another algorithm, cancels and restarts. Steps are faked: a small script that prints and
records the step as done (or fails)."""

import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from drumscribe.core import steps
from drumscribe.ui import jobs

FAKE = """
import sys
from pathlib import Path
from drumscribe.core import steps
step, song, algo = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
print("[step]", step, flush=True)
print(" 50%|#####     | 5/10 [01:50<01:36,  6.90s/it]", flush=True)
if (song / f"fail.{step}").exists():
    print("[error] 失败：boom", flush=True)
    sys.exit(1)
if (song / f"warn.{step}").exists():
    print("[warn] careful", flush=True)
if (song / f"sleep.{step}").exists():
    import time; time.sleep(30)
steps.record(song, step, algo)
"""


class QueueTest(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp())
        self.song = self.work / "song-1"
        self.song.mkdir()
        (self.song / "title.txt").write_text("My Song\n")
        (self.song / steps.STEPS_JSON).write_text(json.dumps({"settings": {"drums": True}, "steps": {}}))
        self.patches = [mock.patch.object(jobs.paths, "WORK", self.work),
                        mock.patch.object(jobs, "ROOT", self.work),
                        mock.patch.object(jobs, "_command", lambda t: [sys.executable, "-u", "-c", FAKE, t["step"],
                                                                       str(self.work / t["song"]), t["algo"]])]
        for p in self.patches:
            p.start()
        jobs._tasks[:] = []
        jobs._stopping = False

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.work)

    def queued(self):
        return [(t["step"], t["status"]) for t in jobs._tasks]

    def run_next(self, lane=None):
        """What a worker would do once: the first runnable queued task (of the lane), run, then plan."""
        t = next(t for t in jobs._tasks if t["status"] == "queued" and jobs._runnable(t) and (lane is None or t["lane"] == lane))
        t.update(status="running", started=time.time())
        jobs._run(t)
        if t["status"] == "done":
            jobs.plan(t["song"])
        return t

    def test_utf8_title_is_read_independent_of_windows_locale(self):
        # a UTF-8 title.txt with CJK text used to crash server startup on a GBK Windows locale
        (self.song / "title.txt").write_bytes("邂逅\n".encode("utf-8"))
        self.assertEqual(jobs._title("song-1"), "邂逅")
        jobs.plan("song-1")
        self.assertTrue(jobs._tasks)
        self.assertTrue(all(t["title"] == "邂逅" for t in jobs._tasks))

    def test_import_runs_every_step_in_dependency_order(self):
        jobs.plan("song-1")
        self.assertEqual(self.queued(), [(s, "queued") for s in steps.ORDER])
        runnable = [t["step"] for t in jobs._tasks if jobs._runnable(t)]
        self.assertEqual(runnable, ["beats", "stems"])  # both only need the audio: beats does not wait for stems
        order = [self.run_next()["step"] for _ in range(5)]
        self.assertEqual(order[:2], ["beats", "stems"])
        self.assertEqual(order[-1], "fine")
        self.assertTrue(all(v["state"] == "done" for v in steps.status(self.song).values()))
        self.assertEqual(jobs.plan("song-1"), [])  # nothing left to do
        self.assertEqual(jobs._tasks[0]["progress"], 1.0)
        self.assertEqual(jobs._tasks[0]["eta_s"], 96)  # tqdm's "<01:36"

    def test_no_drums_found_skips_the_kit_steps(self):
        jobs.plan("song-1")
        for _ in range(3):  # beats, stems, drums
            t = self.run_next()
            if t["step"] == "drums":  # the fake recorded it; make its transcription empty
                tag = steps.stem_tag(self.song)
                (self.song / f"transcription.{tag}.json").write_text(json.dumps({"audio": "", "hits": [], "beats": [], "downbeats": []}))
        st = steps.status(self.song)
        self.assertEqual((st["drumsep"]["state"], st["fine"]["state"]), ("skip", "skip"))
        self.assertFalse(any(jobs._runnable(t) for t in jobs._tasks if t["status"] == "queued"))
        self.assertEqual({t["step"]: t["status"] for t in jobs._tasks}["drumsep"], "skipped")

    def test_drums_off(self):
        steps.set_settings(self.song, drums=False)
        jobs.plan("song-1")
        self.assertEqual([t["step"] for t in jobs._tasks], ["beats", "stems"])
        self.assertEqual(steps.status(self.song)["fine"]["state"], "off")

    def test_failure_waits_for_the_user(self):
        (self.song / "fail.stems").touch()
        jobs.plan("song-1")
        self.run_next()  # beats
        t = self.run_next()  # stems
        self.assertEqual((t["status"], t["error"]), ("failed", "失败：boom"))
        self.assertFalse(any(jobs._runnable(o) for o in jobs._tasks if o["status"] == "queued"))  # drums... wait
        self.assertEqual(jobs.plan("song-1"), [])  # not queued again by itself
        (self.song / "fail.stems").unlink()
        jobs.retry(t["id"])
        while any(o["status"] == "queued" for o in jobs._tasks):
            self.run_next()
        self.assertTrue(all(v["state"] == "done" for v in steps.status(self.song).values()))

    def test_rerun_with_another_algorithm_makes_dependents_stale(self):
        jobs.plan("song-1")
        while any(o["status"] == "queued" for o in jobs._tasks):
            self.run_next()
        t = jobs.rerun("song-1", "stems", "htdemucs_6s")
        self.assertEqual(t["algo"], "htdemucs_6s")
        self.run_next()
        st = steps.status(self.song)
        self.assertEqual(st["stems"]["algo"], "htdemucs_6s")
        self.assertEqual(steps.stem_tag(self.song), "htdemucs_6s")
        # the drum steps made from the old stems were queued again by plan(), in order
        self.assertEqual([o["step"] for o in jobs._tasks if o["status"] == "queued"], ["drums", "drumsep", "fine"])
        while any(o["status"] == "queued" for o in jobs._tasks):
            self.run_next()
        self.assertTrue(all(v["state"] == "done" for v in steps.status(self.song).values()))
        with self.assertRaises(ValueError):
            jobs.rerun("song-1", "stems", "nope")

    def test_warnings_and_restart(self):
        (self.song / "warn.beats").touch()
        jobs.plan("song-1")
        t = self.run_next()
        self.assertEqual(t["warnings"], ["careful"])
        # a running task when the server died comes back queued
        stems = next(o for o in jobs._tasks if o["step"] == "stems")
        stems.update(status="interrupted", resume=True)
        jobs._save()
        jobs._load()
        self.assertEqual(next(o for o in jobs._tasks if o["step"] == "stems")["status"], "queued")

    def test_cancel_running(self):
        (self.song / "sleep.stems").touch()
        jobs.plan("song-1")
        t = next(o for o in jobs._tasks if o["step"] == "stems")
        t.update(status="running", started=time.time())
        th = threading.Thread(target=jobs._run, args=(t,))
        th.start()
        while t["id"] not in jobs._procs:
            time.sleep(0.05)
        jobs.cancel(t["id"])
        th.join(10)
        self.assertEqual(t["status"], "cancelled")
        with self.assertRaises(ValueError):
            jobs.forget_song("song-1")  # other steps still queued
        jobs.cancel_song("song-1")
        jobs.forget_song("song-1")
        self.assertEqual(json.loads((self.work / "_tasks.json").read_text()), [])


if __name__ == "__main__":
    unittest.main()
