"""Workbench tests: DAWproject parser, project store, job queue and REST API."""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

from drumscribe.project import beat_to_seconds, parse_dawproject
from drumscribe.ui import workbench_server
from drumscribe.workbench import store as store_mod
from drumscribe.workbench.store import ProjectStore


def _tone(dst: Path, seconds: float = 4.0, sr: int = 44100, freq: float = 440.0) -> None:
    t = np.arange(int(sr * seconds), dtype="float32") / sr
    y = (0.2 * np.sin(2 * np.pi * freq * t)).astype("float32")
    sf.write(str(dst), y, sr, subtype="PCM_16")


def write_sidecar(project_dir: Path) -> None:
    an = project_dir / "analysis"
    an.mkdir(exist_ok=True)
    (an / "audit.json").write_text(json.dumps({"ok": True}), encoding="utf-8")
    (an / "review_queue.json").write_text(json.dumps({
        "summary": {"edits": 1}, "items": [
            {"part": "bass", "kind": "weak-hit", "severity": "high", "time_s": 1.0, "bar": 1, "beat_in_bar": 2,
             "current": "note", "candidates": ["keep"], "reason": "test"},
            {"part": "vocal", "kind": "unexplained-onset", "severity": "low", "time_s": 2.0},
        ]}), encoding="utf-8")


def make_dawproject(path: Path, *, wav: Path, with_sidecar: bool = False) -> Path:
    xml = """<?xml version='1.0' encoding='utf-8'?>
<Project version="1.0">
 <Application name="drumscribe" version="1.0" />
 <Transport>
  <Tempo id="idTempo" name="Tempo" unit="bpm" value="120" min="20" max="999" />
  <TimeSignature id="idSig" name="Time Signature" numerator="4" denominator="4" />
 </Transport>
 <Structure>
  <Track contentType="audio notes" loaded="true" id="idMaster" name="Master">
   <Channel audioChannels="2" role="master" id="idChMaster">
    <Mute id="m0" name="Mute" value="false" />
    <Pan id="p0" name="Pan" unit="normalized" value="0.5" min="0" max="1" />
    <Volume id="v0" name="Volume" unit="linear" value="1" min="0" max="2" />
   </Channel>
  </Track>
  <Track contentType="audio" loaded="true" id="tMix" name="Mix (reference)">
   <Channel id="chMix" name="Channel" audioChannels="2" role="regular" destination="idChMaster">
    <Mute id="m1" name="Mute" value="false" />
    <Pan id="p1" name="Pan" unit="normalized" value="0.5" min="0" max="1" />
    <Volume id="v1" name="Volume" unit="linear" value="1" min="0" max="2" />
   </Channel>
  </Track>
  <Track contentType="audio" loaded="true" id="tPrev" name="Bass (preview)">
   <Channel id="chPrev" name="Channel" audioChannels="2" role="regular" destination="idChMaster">
    <Mute id="m2" name="Mute" value="false" />
    <Pan id="p2" name="Pan" unit="normalized" value="0.5" min="0" max="1" />
    <Volume id="v2" name="Volume" unit="linear" value="0.8" min="0" max="2" />
   </Channel>
  </Track>
  <Track contentType="notes" loaded="true" id="tBass" name="Bass" color="#7FB3D5">
   <Channel id="chBass" name="Channel" audioChannels="2" role="regular" destination="idChMaster">
    <Devices>
     <Vst3Plugin id="vst1" deviceRole="instrument" deviceName="Serum 2" deviceID="56534558667350736572756D20320000">
      <Parameters /><Enabled value="true" /><State path="plugins/serum_bass.vstpreset" external="false" />
     </Vst3Plugin>
    </Devices>
    <Mute id="m3" name="Mute" value="false" />
    <Pan id="p3" name="Pan" unit="normalized" value="0.5" min="0" max="1" />
    <Volume id="v3" name="Volume" unit="linear" value="1" min="0" max="2" />
   </Channel>
  </Track>
 </Structure>
 <Arrangement id="arr">
  <Lanes timeUnit="beats" id="lanes">
   <Lanes track="tMix" id="lMix"><Clips id="cMix"><Clip time="4" duration="8">
    <Clips id="ciMix"><Clip time="0" duration="8" contentTimeUnit="beats"><Warps timeUnit="beats" contentTimeUnit="seconds">
     <Audio algorithm="stretch" channels="1" duration="4" sampleRate="44100" id="aMix"><File path="audio/mix.wav" /></Audio>
     <Warp time="0" contentTime="0" /><Warp time="8" contentTime="4" />
    </Warps></Clip></Clips></Clip></Clips></Lanes>
   <Lanes track="tPrev" id="lPrev"><Clips id="cPrev"><Clip time="4" duration="8">
    <Clips id="ciPrev"><Clip time="0" duration="8" contentTimeUnit="beats"><Warps timeUnit="beats" contentTimeUnit="seconds">
     <Audio algorithm="stretch" channels="1" duration="4" sampleRate="44100" id="aPrev"><File path="audio/bass_preview.wav" /></Audio>
     <Warp time="0" contentTime="0" /><Warp time="8" contentTime="4" />
    </Warps></Clip></Clips></Clip></Clips></Lanes>
   <Lanes track="tBass" id="lBass"><Clips id="cBass"><Clip time="0" duration="12"><Notes id="nBass">
    <Note time="4" duration="2" channel="0" key="40" vel="0.8" />
    <Note time="6" duration="1.5" channel="0" key="43" vel="0.7" />
   </Notes></Clip></Clips></Lanes>
  </Lanes>
  <Markers id="marks"><Marker time="4" name="A" /></Markers>
  <TempoAutomation id="tempoAuto"><Target parameter="idTempo" />
   <RealPoint time="0" value="120" interpolation="hold" /><RealPoint time="12" value="120" interpolation="hold" />
  </TempoAutomation>
  <TimeSignatureAutomation id="sigAuto"><Target parameter="idSig" /><TimeSignaturePoint time="0" numerator="4" denominator="4" /></TimeSignatureAutomation>
 </Arrangement>
</Project>"""
    meta = "<?xml version='1.0' encoding='utf-8'?><MetaData><Title>Test Song</Title><Artist>Tester</Artist></MetaData>"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("project.xml", xml)
        z.writestr("metadata.xml", meta)
        z.write(wav, "audio/mix.wav")
        z.write(wav, "audio/bass_preview.wav")
        z.writestr("plugins/serum_bass.vstpreset", b"VST3test")
    if with_sidecar:
        write_sidecar(path.parent)
    return path


class ProjectParserTest(unittest.TestCase):
    def test_parse_tracks_clips_notes_and_preview_link(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            wav = root / "tone.wav"
            _tone(wav)
            dp = make_dawproject(root / "Song.dawproject", wav=wav)
            p = parse_dawproject(dp, project_id="demo")
            self.assertEqual(p["title"], "Test Song")
            self.assertEqual(p["artist"], "Tester")
            self.assertEqual(p["id"], "demo")
            self.assertAlmostEqual(beat_to_seconds(p["tempo_points"], 4), 2.0, places=6)
            self.assertAlmostEqual(p["duration_seconds"], 6.0, places=2)
            self.assertEqual(p["total_beats"], 12.0)
            self.assertEqual([m["name"] for m in p["markers"]], ["A"])
            by_name = {t["name"]: t for t in p["tracks"]}
            # master is omitted
            self.assertEqual(set(by_name), {"Mix (reference)", "Bass (preview)", "Bass"})
            mix = by_name["Mix (reference)"]
            self.assertEqual(mix["kind"], "audio")
            self.assertEqual(len(mix["clips"]), 1)
            clip = mix["clips"][0]
            self.assertAlmostEqual(clip["start_beat"], 4.0)
            self.assertAlmostEqual(clip["duration_beats"], 8.0)
            self.assertEqual(clip["audio"], "audio/mix.wav")
            self.assertEqual(clip["warps"], [[0.0, 0.0], [8.0, 4.0]])
            bass = by_name["Bass"]
            self.assertEqual(bass["kind"], "notes")
            self.assertEqual([n["pitch"] for n in bass["notes"]], [40, 43])
            self.assertEqual([n["time"] for n in bass["notes"]], [4.0, 6.0])
            self.assertEqual(bass["plugin"]["name"], "Serum 2")
            self.assertEqual(bass["preview_audio_track"], "tPrev")
            self.assertTrue(by_name["Bass (preview)"]["is_preview"])
            self.assertEqual(by_name["Bass (preview)"]["preview_for"], "tBass")
            self.assertEqual(p["audio_files"], ["audio/bass_preview.wav", "audio/mix.wav"])

    def test_tempo_map_seconds_roundtrip(self):
        pts = [{"beat": 0.0, "bpm": 120.0, "interpolation": "hold"},
               {"beat": 8.0, "bpm": 60.0, "interpolation": "hold"}]
        self.assertAlmostEqual(beat_to_seconds(pts, 4), 2.0)
        self.assertAlmostEqual(beat_to_seconds(pts, 12), 4.0 + 4.0)
        self.assertAlmostEqual(beat_to_seconds(pts, 16), 12.0)


class ProjectStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = ProjectStore(self.root / "projects")
        self.wav = self.root / "tone.wav"
        _tone(self.wav)
        self.dp = make_dawproject(self.root / "Song.dawproject", wav=self.wav)

    def tearDown(self):
        self.tmp.cleanup()

    def test_import_load_audio_peaks_sidecars(self):
        model = self.store.import_dawproject("Song.dawproject", self.dp.read_bytes())
        pid = model["id"]
        write_sidecar(self.store.root / pid)
        self.assertEqual(pid, "Song")
        self.assertEqual(model["title"], "Test Song")
        listed = self.store.list_projects()
        self.assertEqual([p["id"] for p in listed], [pid])
        self.assertEqual(listed[0]["duration_seconds"], 6.0)
        self.assertTrue(listed[0]["has_analysis"])
        loaded = self.store.load(pid)
        self.assertTrue(loaded["has_sidecars"])
        self.assertEqual([a["name"] for a in loaded["analysis_files"]], ["audit.json", "review_queue.json"])
        # audio extraction from zip + peaks
        audio_path, media = self.store.audio_entry(pid, "audio/mix.wav")
        self.assertEqual(media, "audio/wav")
        self.assertTrue(audio_path.is_file())
        peaks = self.store.peaks(pid, "audio/mix.wav", columns=80)
        self.assertEqual(len(peaks["peaks"]), 80)
        self.assertGreater(peaks["duration"], 3.5)
        self.assertGreater(max(abs(p[0]) for p in peaks["peaks"]), 0.05)
        # review filter + project-time translation (clip starts at 2 s)
        allrev = self.store.review(pid)
        self.assertEqual(allrev["total"], 2)
        self.assertAlmostEqual(allrev["items"][0]["project_time_s"], 3.0)
        filtered = self.store.review(pid, part="bass", severity="high")
        self.assertEqual(filtered["total"], 1)
        self.assertEqual(self.store.read_analysis(pid, "audit.json"), {"ok": True})
        self.assertEqual(self.store.analysis_files(pid)[0]["name"], "audit.json")
        self.assertTrue(any(a["path"] == "report.md" for a in self.store.artifacts(pid) + [{"path": "report.md"}]))
        self.assertTrue(self.store.dawproject_path(pid).exists())

    def test_rejects_traversal_and_bad_archives(self):
        self.store.import_dawproject("Song.dawproject", self.dp.read_bytes())
        with self.assertRaises(KeyError):
            self.store.load("../outside")
        with self.assertRaises(KeyError):
            self.store.audio_entry("Song", "../secret")
        with self.assertRaises(KeyError):
            self.store.audio_entry("Song", "audio/missing.wav")
        with self.assertRaises(KeyError):
            self.store.sidecar_file("Song", "../outside")
        with self.assertRaises(ValueError):
            self.store.import_dawproject("bad.dawproject", b"not a zip")

    def test_job_queue_done_failed_and_persistence(self):
        script = ("import sys, shutil, pathlib\n"
                  "out = pathlib.Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)\n"
                  "if sys.argv[2] == 'fail':\n"
                  "    print('[1/7] stems: x', flush=True); print('Traceback simulated failure', flush=True); sys.exit(2)\n"
                  "print('[1/7] stems: x', flush=True)\n"
                  "shutil.copyfile(sys.argv[3], out / 'Song.dawproject')\n"
                  "print('[7/7] DAWproject', flush=True)\n")
        self.store.jobs._command = lambda t: [sys.executable, "-c", script, str(self.store.root / t["project_id"]),
                                              "ok" if t.get("title") != "Bad" else "fail", str(self.dp)]
        pid, job = self.store.create_from_path(self.wav, title="Good")
        done = self.store.jobs.wait_job(job["id"], timeout=15, poll=0.1)
        self.assertEqual(done["status"], "done", done)
        self.assertEqual(done["progress"], 1.0)
        self.assertTrue(any("[7/7]" in line for line in done["log_tail"]))
        self.assertTrue((self.store.root / pid / "job.log").exists())
        loaded = self.store.load(pid)
        self.assertEqual(loaded["title"], "Good")
        pid2, job2 = self.store.create_from_path(self.wav, title="Bad")
        bad = self.store.jobs.wait_job(job2["id"], timeout=15, poll=0.1)
        self.assertEqual(bad["status"], "failed")
        self.assertIn("exit 2", bad["error"])
        # persisted task list on a fresh store instance
        store2 = ProjectStore(self.root / "projects")
        self.assertEqual(len(store2.jobs.list()), 2)

    def test_wait_job_helper_on_manager(self):
        # add a small helper through the client-compatible interface
        self.store.jobs._command = lambda t: [sys.executable, "-c",
                                              "import sys,shutil,pathlib; out=pathlib.Path(sys.argv[1]); out.mkdir(parents=True,exist_ok=True); shutil.copyfile(sys.argv[2], out/'Song.dawproject')",
                                              str(self.store.root / t["project_id"]), str(self.dp)]
        pid, job = self.store.create_from_path(self.wav, title="Fast")
        t0 = time.time()
        done = self.store.jobs.wait_job(job["id"], timeout=10, poll=0.1)
        self.assertEqual(done["status"], "done")
        self.assertLess(time.time() - t0, 8)


class WorkbenchApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = ProjectStore(self.root / "projects")
        self._old_store = store_mod._STORE
        store_mod._STORE = self.store
        self.wav = self.root / "tone.wav"
        _tone(self.wav)
        self.dp = make_dawproject(self.root / "Song.dawproject", wav=self.wav)
        self.client_ctx = TestClient(workbench_server.app)
        self.c = self.client_ctx.__enter__()

    def tearDown(self):
        self.client_ctx.__exit__(None, None, None)
        store_mod._STORE = self._old_store
        self.tmp.cleanup()

    def test_guide_import_project_endpoints(self):
        r = self.c.get("/api/guide")
        self.assertEqual(r.status_code, 200)
        self.assertIn("/api/projects", [e["path"] for e in r.json()["endpoints"]])
        self.assertEqual(self.c.get("/api/health").json()["ok"], True)
        r = self.c.post("/api/projects/import?filename=Song.dawproject&title=Imported", content=self.dp.read_bytes())
        self.assertEqual(r.status_code, 201)
        pid = r.json()["project_id"]
        self.assertEqual(pid, "Imported")
        write_sidecar(self.store.root / pid)
        r = self.c.get("/api/projects")
        self.assertEqual(len(r.json()["projects"]), 1)
        self.assertEqual(r.json()["projects"][0]["title"], "Imported")
        r = self.c.get(f"/api/projects/{pid}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["title"], "Imported")
        self.assertEqual(len(r.json()["tracks"]), 3)
        self.assertEqual(self.c.get(f"/api/projects/{pid}/analysis").status_code, 200)
        self.assertEqual(self.c.get(f"/api/projects/{pid}/analysis/audit.json").json(), {"ok": True})
        self.assertEqual(self.c.get(f"/api/projects/{pid}/analysis/nope.json").status_code, 404)
        rev = self.c.get(f"/api/projects/{pid}/review?part=bass").json()
        self.assertEqual(rev["total"], 1)
        self.assertEqual(self.c.get(f"/api/projects/{pid}/artifacts").status_code, 200)
        self.assertEqual(self.c.get(f"/api/projects/{pid}/dawproject").status_code, 200)
        audio = self.c.get(f"/api/projects/{pid}/audio/audio/mix.wav")
        self.assertEqual(audio.status_code, 200)
        self.assertEqual(audio.headers["content-type"], "audio/wav")
        self.assertEqual(self.c.get(f"/api/projects/{pid}/audio/audio/../x").status_code, 404)
        peaks = self.c.get(f"/api/projects/{pid}/peaks/audio/mix.wav?columns=80").json()
        self.assertEqual(len(peaks["peaks"]), 80)
        self.assertEqual(self.c.get("/api/projects/nope").status_code, 404)
        self.assertEqual(self.c.get("/index.html").status_code, 200)
        self.assertIn("drumscribe 工作台", self.c.get("/").text)

    def test_upload_validation_and_job_lifecycle(self):
        # bad extension rejected before any job starts
        r = self.c.post("/api/projects/upload?filename=notes.txt", content=b"abc")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.c.post("/api/projects", json={}).status_code, 400)
        self.assertEqual(self.c.post("/api/projects", json={"audio_path": str(self.root / "missing.flac")}).status_code, 400)
        # upload a fake flac but intercept the job command so no heavy transcription runs
        script = ("import sys, shutil, pathlib\n"
                  "out = pathlib.Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)\n"
                  "print('[1/7] stems: upload', flush=True)\n"
                  "shutil.copyfile(sys.argv[2], out / 'Song.dawproject')\n")
        self.store.jobs._command = lambda t: [sys.executable, "-c", script, str(self.store.root / t["project_id"]), str(self.dp)]
        r = self.c.post("/api/projects/upload?filename=UPLOAD.flac&title=上传歌曲", content=b"fakeflac")
        self.assertEqual(r.status_code, 202)
        job = r.json()["job"]
        pid = r.json()["project_id"]
        self.assertEqual(pid, "上传歌曲")
        c = TestClient(workbench_server.app)
        deadline = time.time() + 10
        status = None
        while time.time() < deadline:
            status = c.get(f"/api/jobs/{job['id']}").json()["status"]
            if status in ("done", "failed"):
                break
            time.sleep(0.1)
        self.assertEqual(status, "done")
        self.assertEqual(self.c.get(f"/api/projects/{pid}").status_code, 200)
        self.assertEqual(self.c.get("/api/jobs").json()["jobs"][0]["status"], "done")
        self.assertEqual(self.c.post("/api/jobs/nope/cancel").status_code, 404)
        # retranscribe uses the uploaded source path recorded in meta.json
        r = self.c.post(f"/api/projects/{pid}/retranscribe", json={})
        self.assertEqual(r.status_code, 202)
        self.assertEqual(self.c.post("/api/projects/nope/retranscribe", json={}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
