"""The HTTP paths the viewer uses most, through the real app: loading a song, an edit with undo / redo, a refused
op, importing an audio file, deleting a song. Each test gets its own library in a temporary folder (core/paths.py's
WORK, which every module reads when it needs it), with one small song: 12 s of silence and 20 hits."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

from drumscribe.core import ingest, paths
from drumscribe.ui import events, jobs
from drumscribe.ui.server import app

SONG = "song-1"
HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def make_song(lib: Path) -> Path:
    d = lib / SONG
    d.mkdir(parents=True)
    sf.write(d / "source.flac", np.zeros((44100 * 12, 2), np.float32), 44100)
    (d / "song.json").write_text(json.dumps({"id": SONG, "original_name": "song.wav", "created": 0, "duration": 12.0}))
    (d / "beats.json").write_text(json.dumps({"beats": [0.5 * i for i in range(1, 24)],
                                              "downbeats": [0.5 + 2 * i for i in range(6)]}))
    hits = [{"time": 0.5 * i + 0.5, "inst": "kick" if i % 2 == 0 else "snare", "velocity": 90, "confidence": 0.9,
             "fine": None} for i in range(20)]
    (d / "transcription.test.json").write_text(json.dumps({"audio": str(d / "source.flac"), "hits": hits}))
    return d


class HttpTest(unittest.TestCase):
    def setUp(self):
        self.lib = Path(tempfile.mkdtemp())
        self.song = make_song(self.lib)
        for p in (mock.patch.object(paths, "WORK", self.lib), mock.patch.object(jobs, "_tasks", [])):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.lib, ignore_errors=True)
        # this computer's viewer (no lifespan: the import workers are not started, queued steps just wait)
        self.c = TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))

    def hits(self, payload=None) -> list[dict]:
        return (payload or self.c.get(f"/api/songs/{SONG}").json())["hits"]

    def test_load(self):
        r = self.c.get(f"/api/songs/{SONG}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(self.hits(r.json())), 20)
        self.assertEqual(r.json()["edits"]["head"], 0)

    def test_unknown_song(self):
        self.assertEqual(self.c.get("/api/songs/nope").status_code, 404)
        self.assertEqual(self.c.get("/api/songs/_trash").status_code, 404)
        self.assertEqual(self.c.post("/api/songs/nope/edits", json={"op": "delete", "t": 0.5, "family": "kick"}).status_code, 404)

    def test_edit_undo_redo(self):
        h = self.hits()[0]
        r = self.c.post(f"/api/songs/{SONG}/edits", json={"op": "delete", "t": h["t"], "family": h["family"],
                                                           "label": h["label"]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(self.hits(r.json())), 19)
        self.assertTrue(r.json()["edits"]["can_undo"])
        log = json.loads((self.song / "edits.json").read_text())
        self.assertEqual([o["op"] for o in log["ops"]], ["delete"])

        r = self.c.post(f"/api/songs/{SONG}/edits/undo")
        self.assertEqual(len(self.hits(r.json())), 20)
        self.assertTrue(r.json()["edits"]["can_redo"])
        r = self.c.post(f"/api/songs/{SONG}/edits/redo")
        self.assertEqual(len(self.hits(r.json())), 19)
        self.assertEqual(len(self.hits()), 19)  # kept: a fresh load replays the log

    def test_writes_are_announced(self):
        sent = []
        with mock.patch.object(events, "publish", sent.append):
            h = self.hits()[0]
            r = self.c.post(f"/api/songs/{SONG}/edits", json={"op": "delete", "t": h["t"], "family": h["family"],
                                                               "label": h["label"]})
            self.c.post(f"/api/songs/{SONG}/edits", json={"op": "bogus"})  # refused: nothing to announce
            self.c.post(f"/api/library/{SONG}/title", json={"title": "New"})
        self.assertEqual(sent[0], {"type": "song", "id": SONG, "rev": r.json()["rev"]})  # the payload's own rev
        self.assertEqual([m["type"] for m in sent], ["song", "library"])
        self.assertGreater(r.json()["rev"], 0)

    def test_refused_op_changes_nothing(self):
        for bad in ({"op": "bogus"}, {"op": "delete", "t": 1.0}, {"op": "grid", "meter": 9}, {"op": "marker"}):
            r = self.c.post(f"/api/songs/{SONG}/edits", json=bad)
            self.assertIn(r.status_code, (400, 422), bad)  # 422: not an op; 400: an op the edit log refuses
        self.assertEqual(self.c.get(f"/api/songs/{SONG}").json()["edits"]["total"], 0)

    def test_edits_many_reports_failures(self):
        h0, h1 = self.hits()[:2]
        r = self.c.post(f"/api/songs/{SONG}/edits/many", json={"ops": [
            {"op": "delete", "t": h0["t"], "family": h0["family"], "label": h0["label"]},
            {"op": "bogus"},
            {"op": "delete", "t": h1["t"], "family": h1["family"], "label": h1["label"]}]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(self.hits(r.json())), 18)
        self.assertEqual(len(r.json()["edit_errors"]), 1)

    def test_delete_moves_to_trash(self):
        r = self.c.post(f"/api/library/{SONG}/delete")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(self.song.exists())
        self.assertTrue((self.lib / r.json()["trash"] / "edits.json").exists() or
                        (self.lib / r.json()["trash"] / "song.json").exists())

    def test_export_downloads_only_exports(self):
        (self.song / "drums.revised.mid").write_bytes(b"MThd")
        r = self.c.get(f"/api/songs/{SONG}/exports/drums.revised.mid")
        self.assertEqual(r.status_code, 200)
        self.assertIn("attachment", r.headers["content-disposition"])
        for name in ("source.flac", "edits.json", "song.json", "score.revised.pdf", "..%2Fsong.json"):
            self.assertEqual(self.c.get(f"/api/songs/{SONG}/exports/{name}").status_code, 404, name)

    def test_reveal_only_on_this_computer(self):
        with mock.patch("drumscribe.ui.room.token", lambda: "tok"):
            remote = TestClient(app, base_url="http://192.168.1.5:8765", client=("192.168.1.20", 1))
            r = remote.post(f"/api/songs/{SONG}/reveal", json={"name": "song.json"}, headers={"X-Room-Token": "tok"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.c.post(f"/api/songs/{SONG}/reveal", json={"name": "../x"}).status_code, 404)
        self.assertTrue(self.c.get("/api/config").json()["local"])

    def test_import_refuses_bad_files(self):
        self.assertEqual(self.c.post("/api/library/import?name=notes.txt", content=b"x").status_code, 400)
        self.assertEqual(self.c.post("/api/library/import?name=a.wav", content=b"").status_code, 400)
        self.assertEqual(list((self.lib / "_incoming").glob("*")), [])  # no upload left behind

    @unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg / ffprobe")
    def test_import(self):
        wav = self.lib.parent / f"{self.lib.name}-up.wav"
        self.addCleanup(wav.unlink, missing_ok=True)
        t = np.arange(44100 * 8) / 44100
        sf.write(wav, np.repeat((0.3 * np.sin(2 * np.pi * 220 * t))[:, None], 2, 1), 44100)
        r = self.c.post("/api/library/import?name=My Song.wav", content=wav.read_bytes())
        self.assertEqual(r.status_code, 200, r.text)
        sid = r.json()["song"]["id"]
        self.assertTrue((self.lib / sid / ingest.SOURCE).exists())
        self.assertTrue(r.json()["tasks"])  # its steps are queued
        self.assertIn(sid, [s["id"] for s in self.c.get("/api/library").json()["songs"]])


if __name__ == "__main__":
    unittest.main()
