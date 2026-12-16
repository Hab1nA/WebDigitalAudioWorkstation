"""Tests for the Stage 1 WebDAW platform API (ui/stage1_api.py) and its agent-facing contract."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

from drumscribe.ui import stage1_api
from drumscribe.ui.server import app


def _make_project(root: Path, name: str = "TestSong") -> Path:
    d = root / name
    (d / "audio").mkdir(parents=True)
    (d / "midi").mkdir(parents=True)
    (d / "scores").mkdir(parents=True)
    (d / "analysis").mkdir(parents=True)
    (d / "serum" / "samples").mkdir(parents=True)
    with zipfile.ZipFile(d / "Song.dawproject", "w") as z:
        z.writestr("project.xml", "<Project/>")
    (d / "report.md").write_text("# Stage 1 report — Test Song\n\n## Warnings\n\n- a warning\n", encoding="utf-8")
    sr = 44100
    t = np.arange(int(sr * 1.0)) / sr
    y = (0.1 * np.sin(2 * np.pi * 440 * t)).astype("float32")
    for nm in ("mix.wav", "drums.wav", "bass_preview.wav"):
        sf.write(d / "audio" / nm, np.stack([y, y], 1), sr, subtype="PCM_16")
    (d / "analysis" / "tempo.json").write_text(json.dumps({
        "bpm": 150.0, "mode": "constant", "reason": "test", "beats_per_bar": 4, "phase": 0,
        "beats": [i * 0.4 for i in range(9)], "downbeats": [0.0, 1.6], "bars": [{"start": 0.0, "end": 1.6, "beats": []}],
        "duration": 1.0, "start_bar": 5,
    }), encoding="utf-8")
    (d / "analysis" / "key.json").write_text(json.dumps({"name": "C major", "fifths": 0}), encoding="utf-8")
    (d / "analysis" / "sections.json").write_text(json.dumps([{"bar": 0, "name": "A", "start": 0.0}]), encoding="utf-8")
    (d / "analysis" / "run_options.json").write_text(json.dumps({"start_bar": 5, "active": True}), encoding="utf-8")
    (d / "analysis" / "audit.json").write_text(json.dumps({
        "midi": {"drums.mid": {"notes": 2}, "bass.mid": {"notes": 3}, "vocal.mid": {"notes": 1}, "chords.mid": {"notes": 4}},
        "flags": ["bass: test flag"],
    }), encoding="utf-8")
    (d / "analysis" / "drums.json").write_text(json.dumps({
        "fine_labels": {"counts": {"hh_closed": 1, "snare": 1}, "substem_refine": {"cross_stick": 1, "snare_added": 2}},
    }), encoding="utf-8")
    (d / "analysis" / "bass.json").write_text(json.dumps({
        "quantized": [{"start": 0.0, "end": 0.4, "pitch": 40, "start_beat": 0, "duration_beats": 1}],
        "active": {"ops": {}},
        "slides": {"slides": 1, "details": [{"time": 0.4, "from_pitch": 40, "to_pitch": 45}]},
    }), encoding="utf-8")
    (d / "analysis" / "vocals.json").write_text(json.dumps({"active": {}}), encoding="utf-8")
    (d / "analysis" / "chords.json").write_text(json.dumps([
        {"start_beat": 0, "end_beat": 4, "root": 0, "quality": "maj", "symbol": "C"},
    ]), encoding="utf-8")
    (d / "analysis" / "active_adjustments.json").write_text(json.dumps({
        "summary": {"edits": 2, "edits_by_part": {"bass": {"pitch": 2}}, "review_items": 2,
                    "review_by_part": {"bass": 1, "drums": 1}, "parts": {}},
        "edits": [],
    }), encoding="utf-8")
    (d / "analysis" / "review_queue.json").write_text(json.dumps({
        "summary": {"review_items": 2, "review_by_part": {"bass": 1, "drums": 1}},
        "items": [
            {"part": "bass", "kind": "model-absent", "bar": 6, "beat_in_bar": 2.5, "time_s": 0.4, "pitch": 40,
             "current": "pitch 40", "candidates": ["keep", "delete"], "reason": "weak", "evidence": {"s": 0.1},
             "severity": "high"},
            {"part": "drums", "kind": "onset-missing-hit", "bar": 6, "beat_in_bar": 3.0, "time_s": 0.5, "pitch": None,
             "current": "no hit", "candidates": ["inspect"], "reason": "onset", "evidence": {"s": 2.0},
             "severity": "low"},
        ],
    }), encoding="utf-8")
    (d / "serum" / "manifest_drums.json").write_text(json.dumps({
        "timbres": [{"name": "Drums", "zones": [{"sample": "drums_p036.wav", "pitch": 36}]}],
    }), encoding="utf-8")
    sf.write(d / "serum" / "samples" / "drums_p036.wav", y, sr, subtype="PCM_16")
    import mido

    for part, note, count in (("drums", 38, 2), ("bass", 40, 3), ("vocal", 60, 1), ("chords", 48, 4)):
        mid = mido.MidiFile(ticks_per_beat=480)
        tr = mido.MidiTrack()
        mid.tracks.append(tr)
        for i in range(count):
            tr.append(mido.Message("note_on", note=note + i, velocity=90, time=0 if i == 0 else 480))
            tr.append(mido.Message("note_off", note=note + i, velocity=0, time=480))
        mid.save(d / "midi" / f"{part}.mid")
    (d / "scores" / "bass.musicxml").write_text("<score-partwise/>", encoding="utf-8")
    (d / "scores" / "bass.pdf").write_bytes(b"%PDF-1.4\n")
    return d


class Stage1PlatformTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "stage1"
        self.proj = _make_project(self.root)
        self._old_env = {k: os.environ.get(k) for k in ("DRUMSCRIBE_STAGE1_ROOTS", "DRUMSCRIBE_STAGE1_OUT")}
        os.environ["DRUMSCRIBE_STAGE1_ROOTS"] = str(self.root)
        os.environ.pop("DRUMSCRIBE_STAGE1_OUT", None)
        stage1_api.JOBS._jobs = []
        stage1_api.JOBS._loaded = True
        self.c = TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))

    def tearDown(self):
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def test_guide_and_config(self):
        g = self.c.get("/api/stage1/guide")
        self.assertEqual(g.status_code, 200)
        self.assertIn("workflow", g.json())
        cfg = self.c.get("/api/stage1/config").json()
        self.assertIn(str(self.root), cfg["roots"])
        self.assertEqual(cfg["project_count"], 1)

    def test_list_and_detail(self):
        r = self.c.get("/api/stage1/projects")
        self.assertEqual(r.status_code, 200)
        ps = r.json()["projects"]
        self.assertEqual(len(ps), 1)
        p = ps[0]
        self.assertEqual(p["id"], "stage1/TestSong")
        self.assertEqual(p["bpm"], 150.0)
        self.assertEqual(p["note_counts"], {"drums": 2, "bass": 3, "vocal": 1, "chords": 4})
        self.assertEqual(p["review_items"], 2)
        self.assertEqual(p["active_edits"], 2)
        self.assertEqual(p["cross_stick"], 1)
        self.assertEqual(p["title"], "Test Song")
        d = self.c.get("/api/stage1/projects/stage1/TestSong").json()
        self.assertEqual(d["tempo"]["bpm"], 150.0)
        self.assertEqual(d["key"], "C major")
        self.assertEqual(len(d["audio"]), 3)
        self.assertTrue(d["sample_rate_check"]["uniform"])
        self.assertEqual(d["sample_rate_check"]["rates"], {"44100": 4})
        bass = next(n for n in d["notes"] if n["part"] == "bass")
        self.assertEqual(bass["notes"], 3)
        self.assertEqual(bass["slides"]["count"], 1)
        drums = next(n for n in d["notes"] if n["part"] == "drums")
        self.assertEqual(drums["substem_refine"]["cross_stick"], 1)
        self.assertEqual(d["audit_flags"], ["bass: test flag"])
        self.assertIn("a warning", d["warnings"])
        self.assertEqual(len(d["scores"]), 1)

    def test_review_filters(self):
        base = "/api/stage1/projects/stage1/TestSong/review"
        self.assertEqual(self.c.get(base).json()["total"], 2)
        r = self.c.get(base + "?part=bass").json()
        self.assertEqual(r["total"], 1)
        self.assertEqual(r["items"][0]["kind"], "model-absent")
        self.assertEqual(self.c.get(base + "?severity=high").json()["total"], 1)
        self.assertEqual(self.c.get(base + "?kind=onset-missing-hit").json()["total"], 1)
        self.assertEqual(self.c.get(base + "?part=vocal").json()["total"], 0)

    def test_analysis_and_files(self):
        r = self.c.get("/api/stage1/projects/stage1/TestSong/analysis/tempo")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["bpm"], 150.0)
        self.assertEqual(self.c.get("/api/stage1/projects/stage1/TestSong/analysis/secret").status_code, 404)
        for kind, name, ct in (("audio", "mix.wav", "audio/wav"), ("midi", "bass.mid", "audio/midi"),
                               ("scores", "bass.pdf", "application/pdf"), ("report", "report.md", "text/markdown"),
                               ("dawproject", "Song.dawproject", "application/zip"),
                               ("analysis", "tempo.json", "application/json"),
                               ("serum", "manifest_drums.json", "application/json")):
            rr = self.c.get(f"/api/stage1/projects/stage1/TestSong/file/{kind}/{name}")
            self.assertEqual(rr.status_code, 200, (kind, name, rr.text[:100]))
            self.assertIn(ct.split(";")[0], rr.headers["content-type"])
        # no path traversal / wrong names
        for path in ("audio/..%2F..%2Freport.md", "audio/..%5Creport.md", "report/other.md",
                     "audio/mix.flac", "scores/..%2Fanalysis%2Ftempo.json", "analysis/secret"):
            self.assertIn(self.c.get(f"/api/stage1/projects/stage1/TestSong/file/{path}").status_code, (400, 404))
        self.assertEqual(self.c.get("/api/stage1/projects/stage1%2FTestSong").status_code, 200)
        self.assertEqual(self.c.get("/api/stage1/projects/nope").status_code, 404)

    def test_job_submission_validation_and_upload(self):
        bad = self.c.post("/api/stage1/jobs", json={"source": str(self.root / "missing.flac")})
        self.assertEqual(bad.status_code, 400)
        seen = {}

        def fake_submit(**kw):
            seen.update(kw)
            return {"id": "job1", "status": "queued", "title": kw["title"], "source": str(kw["source"])}

        old = stage1_api.JOBS.submit
        stage1_api.JOBS.submit = fake_submit
        try:
            r = self.c.post("/api/stage1/jobs", json={
                "source": str(self.proj / "audio" / "mix.wav"), "title": "My Song",
                "options": {"pdf": False, "start_bar": 3, "sample_rate": 44100},
            })
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(seen["title"], "My Song")
            self.assertEqual(seen["out_dir"].name, "My Song")
            self.assertEqual(seen["options"].start_bar, 3)
            self.assertFalse(seen["options"].pdf)
            # upload raw bytes
            up = self.c.post("/api/stage1/upload?filename=demo.wav&title=Demo", content=b"RIFFxxxxWAVE")
            self.assertEqual(up.status_code, 200, up.text)
            self.assertEqual(seen["title"], "Demo")
            self.assertTrue(seen["source"].exists())
            self.assertIn("_uploads", seen["source"].as_posix())
            # bad extension refused
            badup = self.c.post("/api/stage1/upload?filename=demo.txt", content=b"x")
            self.assertEqual(badup.status_code, 400)
        finally:
            stage1_api.JOBS.submit = old

    def test_job_runner_subprocess_logs_progress_and_output(self):
        out = Path(self._tmp.name) / "job_out"
        job = {"id": "run1", "status": "running", "out": str(out), "log": [], "created": 1.0}
        script = (
            "import pathlib, sys\n"
            "print('[1/7] stems', flush=True)\n"
            "print('[3/7] vocal', flush=True)\n"
            "pathlib.Path(sys.argv[1]).write_text('<Project/>')\n"
        )
        stage1_api.JOBS._run(job, [sys.executable, "-c", script, str(out / "Song.dawproject")])
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["stage"], "完成")
        self.assertEqual(job["progress"], 1.0)
        self.assertIn("[1/7] stems", "\n".join(job["log"]))
        self.assertTrue((out / "_stage1_run.log").exists())
        # a non-zero exit marks the job failed with a readable error
        bad = {"id": "run2", "status": "running", "out": str(Path(self._tmp.name) / "job_bad"), "log": [], "created": 2.0}
        stage1_api.JOBS._run(bad, [sys.executable, "-c", "import sys; print('boom'); sys.exit(3)"])
        self.assertEqual(bad["status"], "failed")
        self.assertIn("退出码 3", bad["error"] or "")

    def test_jobs_list_and_get_persist(self):
        self.c.get("/api/stage1/jobs")
        stage1_api.JOBS._jobs = [{"id": "abc123", "status": "done", "title": "T", "source": "s", "out": "o",
                                  "created": 1.0, "log": ["line"]}]
        r = self.c.get("/api/stage1/jobs").json()
        self.assertEqual(r["jobs"][0]["id"], "abc123")
        j = self.c.get("/api/stage1/jobs/abc123")
        self.assertEqual(j.status_code, 200)
        self.assertEqual(j.json()["log"], ["line"])
        self.assertEqual(self.c.get("/api/stage1/jobs/nope").status_code, 404)


if __name__ == "__main__":
    unittest.main()
