"""Speeds rendered in the background (ui/common.py): a request never waits for a render, a few run at a time, a file
made with either engine is used, a failure is said once and then the speed is queued again."""

import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from drumscribe.ui import common


class Queue(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.song = self.root / "song"
        self.song.mkdir()
        self.src = self.song / "source.m4a"
        self.src.write_bytes(b"audio")
        os.utime(self.src, (1, 1))
        # one worker (started once, kept between tests as in the server), an empty queue, the song's folder as its cache
        with common._jobs_lock:
            common._jobs.clear()
            common._queue.clear()
        patches = [mock.patch.dict(os.environ, {"DRUMSCRIBE_STRETCH_WORKERS": "1", "DRUMSCRIBE_STRETCH_ENGINE": "faster"}),
                   mock.patch.object(common, "cache", lambda sid: self.song), mock.patch.object(common.events, "publish", lambda m: None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.running, self.most, self.release = 0, 0, threading.Event()

    def fake_render(self, fail=False):
        def render(path, out, rate, progress, engine):
            self.running += 1
            self.most = max(self.most, self.running)
            progress(0.5)
            self.release.wait(5)
            self.running -= 1
            if fail:
                raise HTTPException(500, "rubberband failed: boom")
            out.parent.mkdir(exist_ok=True)
            out.write_bytes(f"{engine}".encode())
            return out
        return render

    def wait(self, cond, t=5):
        end = time.time() + t
        while not cond() and time.time() < end:
            time.sleep(0.01)
        self.assertTrue(cond())

    def test_queued_then_made_one_at_a_time(self):
        with mock.patch.object(common, "_render_stretch", self.fake_render()):
            a = common.stretch_or_job("s", self.src, "mix", 0.85)
            b = common.stretch_or_job("s", self.src, "bass", 0.85)
            self.assertIsInstance(a, dict)  # answered at once, not after the render
            self.wait(lambda: common.stretch_or_job("s", self.src, "mix", 0.85)["state"] == "running")
            self.assertEqual(common.stretch_or_job("s", self.src, "bass", 0.85)["state"], "queued")
            self.assertEqual(b["ahead"], 1)
            self.release.set()
            self.wait(lambda: isinstance(common.stretch_or_job("s", self.src, "bass", 0.85), Path))
            self.assertEqual(self.most, 1)
            out = common.stretch_or_job("s", self.src, "mix", 0.85)
            self.assertEqual((out.name, out.read_text()), ("mix@0.85.r2.m4a", "faster"))

    def test_either_engine_is_used(self):
        made = self.song / "stretch" / "mix@0.90.m4a"  # rendered with R3 before (e.g. on the Mac, exported)
        made.parent.mkdir()
        made.write_bytes(b"r3")
        self.assertEqual(common.stretch_or_job("s", self.src, "mix", 0.9), made)

    def test_failure_said_once_then_queued_again(self):
        with mock.patch.object(common, "_render_stretch", self.fake_render(fail=True)):
            self.release.set()
            common.stretch_or_job("s", self.src, "mix", 0.85)
            self.wait(lambda: common._jobs.get(self.song / "stretch" / "mix@0.85.r2.m4a", {}).get("state") == "failed")
            with self.assertRaises(HTTPException) as e:
                common.stretch_or_job("s", self.src, "mix", 0.85)
            self.assertIn("boom", e.exception.detail)
            self.assertIsInstance(common.stretch_or_job("s", self.src, "mix", 0.85), dict)  # asked again: queued

    def test_normal_speed_and_bad_rate(self):
        self.assertEqual(common.stretch_or_job("s", self.src, "mix", 1.0), self.src)
        with self.assertRaises(HTTPException):
            common.stretch_or_job("s", self.src, "mix", 0.83)

    def test_engine_choice(self):
        with mock.patch.dict(os.environ, {"DRUMSCRIBE_STRETCH_ENGINE": "auto"}):
            with mock.patch.object(os, "cpu_count", lambda: 1):
                self.assertEqual((common.stretch_engine(), common.stretch_workers()), ("faster", 1))
            with mock.patch.object(os, "cpu_count", lambda: 8):
                self.assertEqual(common.stretch_engine(), "finer")


if __name__ == "__main__":
    unittest.main()
