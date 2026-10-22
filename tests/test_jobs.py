"""Import queue (ui/jobs.py): stage tracking, readable errors / warnings, cancel, and resuming after a restart."""

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from drumscribe.ui import jobs


def fake_cli(script: str):
    """Replace the pipeline command with a small Python script."""
    return mock.patch.object(jobs, "_command", lambda job: [sys.executable, "-u", "-c", script])


class JobsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.patches = [mock.patch.object(jobs, "WORK", self.tmp), mock.patch.object(jobs, "JOBS", self.tmp / "_jobs.json"),
                        mock.patch.object(jobs, "ROOT", self.tmp)]
        for p in self.patches:
            p.start()
        jobs._jobs[:] = []
        jobs._stopping = False
        (self.tmp / "song-1").mkdir()
        (self.tmp / "song-1" / "title.txt").write_text("My Song\n")

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def run_job(self, script: str) -> dict:
        job = jobs.add("song-1")
        with fake_cli(script):
            job.update(status="running", started=time.time())
            jobs._run(job)
        return job

    def test_done_with_stages_and_warnings(self):
        job = self.run_job("print('[beats] b'); print('[separate] s'); print('[fine] x'); print('[warn] 没有细分模型'); print('[export] q')")
        self.assertEqual((job["status"], job["title"]), ("done", "My Song"))
        self.assertEqual(job["warnings"], ["没有细分模型"])

    def test_failure_message_is_the_error_line(self):
        job = self.run_job("import sys; print('[separate] s'); print('Traceback ...'); print('[error] 分轨失败：OSError: x'); sys.exit(1)")
        self.assertEqual((job["status"], job["stage"], job["error"]), ("failed", "separate", "分轨失败：OSError: x"))

    def test_killed_by_signal_is_interrupted_and_resumes_after_restart(self):
        job = self.run_job("import os, signal; print('[separate] s', flush=True); os.kill(os.getpid(), signal.SIGTERM)")
        self.assertEqual(job["status"], "interrupted")
        jobs._load()  # next server start
        self.assertEqual(jobs._jobs[0]["status"], "queued")
        self.assertNotIn("resume", jobs._jobs[0])

    def test_cancel(self):
        job = jobs.add("song-1")
        job.update(status="running", started=time.time())
        with fake_cli("import time; print('[separate] s', flush=True); time.sleep(30)"):
            t = threading.Thread(target=jobs._run, args=(job,))
            t.start()
            while jobs._proc is None:
                time.sleep(0.05)
            jobs.cancel(job["id"])
            t.join(10)
        self.assertEqual(job["status"], "cancelled")
        jobs._load()
        self.assertEqual(jobs._jobs[0]["status"], "cancelled")  # a cancelled job does not come back by itself

    def test_one_active_job_per_song_and_delete_rules(self):
        jobs.add("song-1")
        with self.assertRaises(ValueError):
            jobs.add("song-1")
        with self.assertRaises(ValueError):
            jobs.forget_song("song-1")
        jobs.cancel(jobs._jobs[0]["id"])
        jobs.add("song-1")  # processing again replaces the cancelled job
        self.assertEqual([j["status"] for j in jobs._jobs], ["queued"])
        jobs.cancel(jobs._jobs[0]["id"])
        jobs.forget_song("song-1")
        self.assertEqual(json.loads((self.tmp / "_jobs.json").read_text()), [])


if __name__ == "__main__":
    unittest.main()
