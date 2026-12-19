"""Workbench tests: DAWproject parser, project store, job queue and REST API."""
from __future__ import annotations

import io
import json
import sys
import os
import tempfile
import time
import unittest
from unittest import mock
import zipfile
from pathlib import Path

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient
import mido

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


def rewrite_dawproject_xml(src: Path, dst: Path, transform) -> Path:
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "project.xml":
                data = transform(data.decode("utf-8")).encode("utf-8")
            zout.writestr(item, data)
    return dst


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
        # linear tempo segments are integrated as integral(60/bpm): 60 -> 120 over 8 beats
        lin = [{"beat": 0.0, "bpm": 60.0, "interpolation": "linear"},
               {"beat": 8.0, "bpm": 120.0, "interpolation": "hold"}]
        self.assertAlmostEqual(beat_to_seconds(lin, 8), 8 * 0.6931471805599453, places=6)
        self.assertAlmostEqual(beat_to_seconds(lin, 4), 8 * 0.4054651081081644, places=6)
        self.assertAlmostEqual(beat_to_seconds(lin, 12), 8 * 0.6931471805599453 + 2.0, places=6)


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
        self.assertTrue(self.store.dawproject_path(pid).exists())
        # recursive artifacts: analysis + nested files + report/log
        sd = self.store.root / pid
        (sd / "report.md").write_text("# report", encoding="utf-8")
        (sd / "serum" / "samples").mkdir(parents=True, exist_ok=True)
        (sd / "serum" / "samples" / "kick_p036.wav").write_bytes(b"RIFF0000")
        (sd / "logs").mkdir(exist_ok=True)
        (sd / "logs" / "abc.log").write_text("log line", encoding="utf-8")
        paths = {a["path"]: a for a in self.store.artifacts(pid)}
        self.assertIn("report.md", paths)
        self.assertIn("analysis/audit.json", paths)
        self.assertIn("serum/samples/kick_p036.wav", paths)
        self.assertIn("logs/abc.log", paths)
        self.assertEqual(paths["serum/samples/kick_p036.wav"]["kind"], "serum_sample")
        self.assertEqual(paths["analysis/audit.json"]["kind"], "analysis")
        self.assertNotIn("meta.json", paths)
        self.assertTrue(self.store.sidecar_file(pid, "report.md").exists())
        # artifact URLs resolve for the archive and original audio, including non-flac sources
        self.assertTrue(paths["Song.dawproject"]["url"].endswith(f"/api/projects/{pid}/dawproject"))
        self.assertEqual(paths["Song.dawproject"]["kind"], "dawproject")
        (sd / "original.wav").write_bytes(b"RIFF0000")
        paths2 = {a["path"]: a for a in self.store.artifacts(pid)}
        self.assertEqual(paths2["original.wav"]["kind"], "source")
        self.assertTrue(self.store.sidecar_file(pid, "original.wav").exists())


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
        self.store.jobs._command = lambda t: [sys.executable, "-c", script, str(self.store.root / "_staging" / t["id"]),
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
                                              str(self.store.root / "_staging" / t["id"]), str(self.dp)]
        pid, job = self.store.create_from_path(self.wav, title="Fast")
        t0 = time.time()
        done = self.store.jobs.wait_job(job["id"], timeout=10, poll=0.1)
        self.assertEqual(done["status"], "done")
        self.assertLess(time.time() - t0, 8)


    def test_track_note_edit_and_render_roundtrip(self):
        model = self.store.import_dawproject("Song.dawproject", self.dp.read_bytes())
        pid = model["id"]
        res = self.store.update_track(pid, "tBass", {"volume": 0.6, "pan": 0.25, "name": "Bass"})
        self.assertEqual(res["revision"], 1)
        self.assertTrue(res["project"]["needs_render"])
        bass = next(t for t in res["project"]["tracks"] if t["id"] == "tBass")
        notes = [dict(n) for n in bass["notes"]]
        for n in notes:
            n.pop("id", None)
        notes[0].update({"pitch": 41, "time": 4.0, "duration": 1.0, "velocity": 100})
        res = self.store.set_notes(pid, "tBass", notes)
        self.assertEqual(res["revision"], 2)
        res = self.store.add_note(pid, "tBass", {"time": 8.0, "duration": 0.5, "pitch": 45, "velocity": 80})
        self.assertEqual([n["pitch"] for n in res["track"]["notes"]], [41, 43, 45])
        res = self.store.update_note(pid, "tBass", 2, {"pitch": 46})
        self.assertEqual(res["note"]["pitch"], 46)
        res = self.store.delete_note(pid, "tBass", 0)
        self.assertEqual([n["pitch"] for n in res["track"]["notes"]], [43, 46])
        # persistence via edits.json and revision monotonicity
        self.assertEqual(res["revision"], 5)
        self.assertEqual(self.store._edits(pid)["revision"], 5)
        with self.assertRaises(ValueError):
            self.store.set_notes(pid, "tBass", [{"time": 1, "duration": 0, "pitch": 40}])
        with self.assertRaises(ValueError):
            self.store.update_track(pid, "tBass", {"volume": 9})
        with self.assertRaises(ValueError):
            self.store.update_track(pid, "tBass", {"bogus": 1})
        with self.assertRaises(KeyError):
            self.store.update_note(pid, "tBass", 99, {"pitch": 40})
        with self.assertRaises(ValueError):
            self.store.set_notes(pid, "tMix", [])
        # render subset rebuilds archive, MIDI and preview audio
        old_zip = self.store.root / pid / "Song.dawproject"
        zf_old = zipfile.ZipFile(old_zip)
        old_prev = zf_old.read("audio/bass_preview.wav")
        old_xml = zf_old.read("project.xml")
        zf_old.close()
        out = self.store.render(pid, targets=["dawproject", "preview", "midi"])
        # a partial render must not mark the project as fully synced
        self.assertTrue(out["project"]["needs_render"])
        self.assertIn("musicxml", out["stale"])
        self.assertIn("pdf", out["stale"])
        self.assertNotIn("dawproject", out["stale"])
        self.assertIn("audio/bass_preview.wav", out["rebuilt"])
        self.assertIn("midi/bass.mid", out["rebuilt"])
        self.assertTrue(out["project"]["edited"])
        fresh = parse_dawproject(old_zip, project_id=pid)
        fb = next(t for t in fresh["tracks"] if t["id"] == "tBass")
        self.assertEqual([n["pitch"] for n in fb["notes"]], [43, 46])
        self.assertIn("bass", (self.store.root / pid / "midi" / "bass.mid").name)
        with zipfile.ZipFile(old_zip) as zf:
            self.assertNotEqual(zf.read("audio/bass_preview.wav"), old_prev)
            self.assertNotEqual(zf.read("project.xml"), old_xml)
        # a full render clears needs_render and rebuilds the remaining targets
        out2 = self.store.render(pid)
        self.assertFalse(out2["project"]["needs_render"])
        self.assertIn("scores/bass.musicxml", out2["rebuilt"])
        # empty target selection must not mark anything as synced
        out3 = self.store.render(pid, targets=[])
        self.assertEqual(out3["rebuilt"], [])
        self.assertIn("dawproject", out3["stale"])
        self.assertIn("midi", out3["stale"])

    def test_render_rejects_unsafe_preview_paths_from_imported_archive(self):
        from drumscribe.workbench import rebuild as rebuild_mod
        bad = rewrite_dawproject_xml(
            self.dp, self.root / "Bad.dawproject",
            lambda xml: xml.replace("audio/bass_preview.wav", "../../escaped_preview.wav"))
        model = self.store.import_dawproject("Bad.dawproject", bad.read_bytes())
        pid = model["id"]

        def fake_preview(_pm, pw, _dur, sample_rate=44100):
            sf.write(str(pw), np.zeros(4410, dtype="float32"), int(sample_rate))
            return pw

        with mock.patch.object(rebuild_mod.preview_mod, "render", side_effect=fake_preview):
            out = self.store.render(pid, targets=["preview"])
        escaped = self.root / "escaped_preview.wav"
        self.assertFalse(escaped.exists(), "render wrote preview audio outside the project directory")
        self.assertFalse(any(".." in x or x.startswith("/") for x in out["rebuilt"]))
        self.assertTrue(any("unsafe preview" in w or "escapes" in w for w in out["warnings"]))

    def test_rename_alias_track_preserves_role(self):
        alias = rewrite_dawproject_xml(
            self.dp, self.root / "Alias.dawproject",
            lambda xml: xml.replace('name="Bass (preview)"', 'name="Drum Kit (preview)"')
                            .replace('name="Bass"', 'name="Drum Kit"'))
        model = self.store.import_dawproject("Alias.dawproject", alias.read_bytes())
        pid = model["id"]
        bass = next(t for t in model["tracks"] if t["id"] == "tBass")
        self.assertEqual(bass["role"], "drums")
        res = self.store.update_track(pid, "tBass", {"name": "Renamed Kit"})
        renamed = next(t for t in res["project"]["tracks"] if t["id"] == "tBass")
        self.assertEqual(renamed["role"], "drums")
        fresh = self.store.load(pid, fresh=True)
        fresh_track = next(t for t in fresh["tracks"] if t["id"] == "tBass")
        self.assertEqual(fresh_track["role"], "drums")

    def test_concurrent_note_and_review_mutations_do_not_lose_updates(self):
        from concurrent.futures import ThreadPoolExecutor
        model = self.store.import_dawproject("Song.dawproject", self.dp.read_bytes())
        pid = model["id"]
        write_sidecar(self.store.root / pid)
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(self.store.add_note, pid, "tBass", {"time": 8.0, "duration": 0.5, "pitch": 47})
            f2 = pool.submit(self.store.add_note, pid, "tBass", {"time": 9.0, "duration": 0.5, "pitch": 48})
            f1.result(timeout=20)
            f2.result(timeout=20)
        loaded = self.store.load(pid, fresh=True)
        bass = next(t for t in loaded["tracks"] if t["id"] == "tBass")
        self.assertEqual([n["pitch"] for n in bass["notes"]], [40, 43, 47, 48])
        with ThreadPoolExecutor(max_workers=2) as pool:
            g1 = pool.submit(self.store.review_decide, pid, [{"id": "r0", "decision": "accepted"}])
            g2 = pool.submit(self.store.review_decide, pid, [{"id": "r1", "decision": "rejected"}])
            g1.result(timeout=20)
            g2.result(timeout=20)
        decisions = {i["id"]: i["decision"] for i in self.store.review(pid)["items"]}
        self.assertEqual(decisions, {"r0": "accepted", "r1": "rejected"})

    def test_rename_midi_track_preserves_preview_link_and_role_after_render(self):
        model = self.store.import_dawproject("Song.dawproject", self.dp.read_bytes())
        pid = model["id"]
        write_sidecar(self.store.root / pid)
        model = self.store.update_track(pid, "tBass", {"name": "My Bass", "color": "#c17c8e"})["project"]
        self.assertEqual(next(t for t in model["tracks"] if t["id"] == "tBass")["role"], "bass")
        out = self.store.render(pid, targets=["dawproject", "preview", "midi"])
        self.assertIn("audio/bass_preview.wav", out["rebuilt"])
        self.assertIn("midi/bass.mid", out["rebuilt"])
        fresh = parse_dawproject(self.store.root / pid / "Song.dawproject", project_id=pid)
        bass = next(t for t in fresh["tracks"] if t["id"] == "tBass")
        prev = next(t for t in fresh["tracks"] if t["id"] == "tPrev")
        self.assertEqual(bass["name"], "My Bass")
        self.assertEqual(prev["name"], "My Bass (preview)")
        self.assertEqual(bass["preview_audio_track"], "tPrev")
        self.assertTrue(prev["is_preview"])
        self.assertEqual(prev["preview_for"], "tBass")
        loaded = self.store.load(pid, fresh=True)
        lb = next(t for t in loaded["tracks"] if t["id"] == "tBass")
        lp = next(t for t in loaded["tracks"] if t["id"] == "tPrev")
        self.assertEqual(lb["role"], "bass")
        self.assertEqual(lb["preview_audio_track"], "tPrev")
        self.assertTrue(lp["is_preview"])
        self.assertEqual(lp["preview_for"], "tBass")
        # a second rename after reload still preserves the role and preview link
        self.store.update_track(pid, "tBass", {"name": "Bass Again"})
        self.store.render(pid, targets=["dawproject"])
        loaded2 = self.store.load(pid, fresh=True)
        lb2 = next(t for t in loaded2["tracks"] if t["id"] == "tBass")
        self.assertEqual(lb2["role"], "bass")
        self.assertEqual(lb2["preview_audio_track"], "tPrev")

    def test_review_decisions_persist(self):
        model = self.store.import_dawproject("Song.dawproject", self.dp.read_bytes())
        pid = model["id"]
        write_sidecar(self.store.root / pid)
        rev = self.store.review(pid)
        self.assertEqual([i["id"] for i in rev["items"]], ["r0", "r1"])
        self.assertEqual(rev["items"][0]["decision"], "open")
        res = self.store.review_decide(pid, [{"id": "r0", "decision": "accepted"},
                                              {"id": "r1", "decision": "rejected"}])
        self.assertEqual((res["accepted"], res["rejected"]), (1, 1))
        rev2 = self.store.review(pid)
        self.assertEqual([i["decision"] for i in rev2["items"]], ["accepted", "rejected"])
        with self.assertRaises(ValueError):
            self.store.review_decide(pid, [{"id": "r0", "decision": "maybe"}])
        with self.assertRaises(KeyError):
            self.store.review_decide(pid, [{"id": "r99", "decision": "accepted"}])

    def test_update_and_delete_project_lifecycle(self):
        model = self.store.import_dawproject("Song.dawproject", self.dp.read_bytes())
        pid = model["id"]
        d = self.store.root / pid
        (d / "meta.json").write_text(json.dumps({
            "source": {"path": "/tmp/source.flac"}, "options": {"drums": False}, "title": "Old",
        }), encoding="utf-8")
        res = self.store.update_project(pid, {"title": "New Title", "artist": "New Artist"})
        self.assertEqual(res["project"]["title"], "New Title")
        self.assertEqual(res["project"]["artist"], "New Artist")
        self.assertEqual(res["summary"]["title"], "New Title")
        self.assertEqual(res["summary"]["artist"], "New Artist")
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["source"], {"path": "/tmp/source.flac"})
        self.assertEqual(meta["options"], {"drums": False})
        fresh = parse_dawproject(d / "Song.dawproject", project_id=pid)
        self.assertEqual(fresh["title"], "New Title")
        self.assertEqual(fresh["artist"], "New Artist")
        loaded = self.store.load(pid, fresh=True)
        self.assertEqual((loaded["title"], loaded["artist"]), ("New Title", "New Artist"))
        for bad in ({}, {"bogus": "x"}, {"title": "  "}, {"title": "x" * 201}, {"artist": "a" * 201}):
            with self.assertRaises(ValueError):
                self.store.update_project(pid, bad)
        # terminal job records are removed together with the project folder
        self.store.jobs._jobs.append({"id": "jdone", "project_id": pid, "status": "done", "title": "Old"})
        self.store.jobs._save()
        out = self.store.delete_project(pid)
        self.assertEqual(out["deleted"], pid)
        self.assertFalse(d.exists())
        self.assertIsNone(self.store.jobs.get("jdone"))
        with self.assertRaises(KeyError):
            self.store.delete_project(pid)
        # active project jobs block deletion
        model2 = self.store.import_dawproject("Song.dawproject", self.dp.read_bytes())
        pid2 = model2["id"]
        self.store.jobs._jobs.append({"id": "jrun", "project_id": pid2, "status": "running", "title": "Busy"})
        self.store.jobs._save()
        with self.assertRaises(store_mod.ProjectBusyError):
            self.store.delete_project(pid2)
        self.assertTrue((self.store.root / pid2).exists())
        self.store.jobs._jobs[-1]["status"] = "done"
        self.store.jobs._save()
        self.store.delete_project(pid2)
        self.assertFalse((self.store.root / pid2).exists())

    def test_pipeline_option_validation_and_command(self):
        from drumscribe.workbench.store import normalize_options
        self.assertEqual(normalize_options({"drums": False, "btc": False, "start_bar": 3}),
                         {"drums": False, "btc": False, "start_bar": 3})
        self.assertEqual(normalize_options({"no_btc": True}), {"btc": False})
        for bad in ({"drums": "false"}, {"wat": 1}, {"start_bar": 0}, {"pan": 0.5}, {"sample_rate": 123}):
            with self.assertRaises(ValueError):
                normalize_options(bad)
        jm = self.store.jobs
        task = {"id": "t1", "project_id": "p", "source": "x.flac", "title": "T",
                "options": {"drums": False, "game": False, "btc": False, "mvsep_drumsep": False,
                            "start_bar": 3, "sample_rate": 48000, "audio_shift_ms": 20, "artist": "A"}}
        cmd = jm._command(task)
        for flag in ("--no-drums", "--no-game", "--no-btc", "--no-mvsep-drumsep"):
            self.assertIn(flag, cmd)
        self.assertIn("--start-bar", cmd)
        self.assertEqual(cmd[cmd.index("--start-bar") + 1], "3")
        self.assertEqual(cmd[cmd.index("--sample-rate") + 1], "48000")
        self.assertEqual(cmd[cmd.index("--audio-shift-ms") + 1], "20.0")
        self.assertEqual(cmd[cmd.index("--artist") + 1], "A")

    def test_cancel_kills_child_process_tree(self):
        child = self.root / "child.py"
        grand = self.root / "grand.py"
        marker = self.root / "late_marker.txt"
        grand.write_text("import time, pathlib, sys\ntime.sleep(2.0)\npathlib.Path(sys.argv[1]).write_text('late')\n",
                         encoding="utf-8")
        child.write_text("import subprocess, sys, time\n"
                         "subprocess.Popen([sys.executable, sys.argv[1], sys.argv[2]])\n"
                         "print('[1/7] stems: running', flush=True)\n"
                         "time.sleep(30)\n", encoding="utf-8")
        self.store.jobs._command = lambda t: [sys.executable, str(child), str(grand), str(marker)]
        pid, job = self.store.create_from_path(self.wav, title="CancelMe")
        deadline = time.time() + 10
        status = None
        while time.time() < deadline:
            status = self.store.jobs.get(job["id"])["status"]
            if status == "running":
                break
            time.sleep(0.05)
        self.assertEqual(status, "running")
        time.sleep(0.4)
        res = self.store.jobs.cancel(job["id"])
        self.assertEqual(res["status"], "cancelled")
        j = self.store.jobs.wait_job(job["id"], timeout=10, poll=0.1)
        self.assertEqual(j["status"], "cancelled")
        time.sleep(2.5)
        self.assertFalse(marker.exists(), "grandchild process survived job cancellation")

    def test_transform_notes_actions(self):
        pid = self.store.import_dawproject("Song.dawproject", self.dp.read_bytes())["id"]
        original = [dict(n) for n in self.store.load(pid)["tracks"][2]["notes"]]
        rev = self.store.load(pid)["revision"]

        r = self.store.transform_notes(pid, "tBass", {"action": "transpose", "start_beat": 4, "end_beat": 5,
                                                      "semitones": 2})
        self.assertEqual(r["changed"], 1)
        self.assertEqual([n["pitch"] for n in r["track"]["notes"]], [42, 43])
        self.assertEqual(r["revision"], rev + 1)
        self.assertTrue(r["project"]["needs_render"])
        r = self.store.transform_notes(pid, "tBass", {"action": "transpose", "semitones": 127})
        self.assertEqual([n["pitch"] for n in r["track"]["notes"]], [127, 127])

        self.store.set_notes(pid, "tBass", original)
        r = self.store.transform_notes(pid, "tBass", {"action": "shift_time", "start_beat": 6, "delta_beats": 0.5})
        self.assertEqual([n["time"] for n in r["track"]["notes"]], [4.0, 6.5])
        before = self.store.load(pid)
        with self.assertRaises(ValueError):
            self.store.transform_notes(pid, "tBass", {"action": "shift_time", "delta_beats": -5})
        self.assertEqual(self.store.load(pid)["revision"], before["revision"])

        self.store.set_notes(pid, "tBass", original)
        r = self.store.transform_notes(pid, "tBass", {"action": "scale_velocity", "start_beat": 5,
                                                      "factor": 0.5, "offset": 10})
        self.assertEqual(r["track"]["notes"][0]["velocity"], original[0]["velocity"])
        self.assertLess(r["track"]["notes"][1]["velocity"], original[1]["velocity"])
        r = self.store.transform_notes(pid, "tBass", {"action": "scale_velocity", "factor": 4, "offset": 127})
        self.assertEqual([n["velocity"] for n in r["track"]["notes"]], [127.0, 127.0])

        self.store.set_notes(pid, "tBass", [dict(original[0], time=4.13), dict(original[1], time=6.37)])
        r = self.store.transform_notes(pid, "tBass", {"action": "quantize", "grid_beats": 0.5})
        self.assertEqual([n["time"] for n in r["track"]["notes"]], [4.0, 6.5])
        self.store.set_notes(pid, "tBass", [dict(original[0], time=4.2)])
        r = self.store.transform_notes(pid, "tBass", {"action": "quantize", "grid_beats": 0.5, "strength": 0.5})
        self.assertEqual(r["track"]["notes"][0]["time"], 4.1)
        self.store.set_notes(pid, "tBass", [dict(original[0], time=4.0)])
        before = self.store.load(pid)
        r = self.store.transform_notes(pid, "tBass", {"action": "quantize", "grid_beats": 0.5})
        self.assertEqual(r["changed"], 0)
        self.assertEqual(r["revision"], before["revision"])

        self.store.set_notes(pid, "tBass", original)
        r = self.store.transform_notes(pid, "tBass", {"action": "delete_range", "start_beat": 5, "end_beat": 7})
        self.assertEqual(r["changed"], 1)
        self.assertEqual([n["time"] for n in r["track"]["notes"]], [4.0])

        for op in ({"action": "delete_range"}, {"action": "transpose"}, {"action": "bogus"},
                   {"action": "transpose", "semitones": 1, "grid_beats": 0.5},
                   {"action": "transpose", "semitones": 1, "wat": 2}):
            with self.assertRaises(ValueError):
                self.store.transform_notes(pid, "tBass", op)

    def test_audio_inspect_and_audition(self):
        model = self.store.import_dawproject("Song.dawproject", self.dp.read_bytes())
        pid = model["id"]
        m = self.store.inspect_audio(pid, "audio/mix.wav", segment_seconds=1.0)
        self.assertEqual(m["sample_rate"], 44100)
        self.assertEqual(m["channels"], 1)
        self.assertAlmostEqual(m["seconds"], 4.0, places=2)
        self.assertIsNotNone(m["peak_dbfs"])
        self.assertGreater(m["spectrum_bands"]["low_mid_250_500hz"]["energy_pct"], 80.0)
        self.assertEqual(len(m["segments"]), 4)
        sliced = self.store.inspect_audio(pid, "audio/mix.wav", start_seconds=1.0, end_seconds=2.0)
        self.assertAlmostEqual(sliced["seconds"], 1.0, places=2)
        out = self.store.audition_audio(pid, "audio/mix.wav", start_seconds=1.0, end_seconds=2.0)
        self.assertTrue(out.is_file())
        info = sf.info(str(out))
        self.assertAlmostEqual(info.duration, 1.0, places=2)
        self.assertEqual(info.samplerate, 44100)
        self.assertEqual(self.store.audition_audio(pid, "audio/mix.wav", start_seconds=1.0, end_seconds=2.0), out)
        with self.assertRaises(ValueError):
            self.store.inspect_audio(pid, "audio/mix.wav", start_seconds=-1)
        with self.assertRaises(KeyError):
            self.store.inspect_audio(pid, "audio/../x")
        # read-only mode keeps audition caches outside the project directory
        cache_dir = self.store.root / pid / ".cache" / "audition"
        before = sorted(p.name for p in cache_dir.iterdir())
        self.store.read_only = True
        try:
            ro = self.store.audition_audio(pid, "audio/mix.wav", start_seconds=0.5, end_seconds=1.5)
            self.assertIn("drumscribe-readonly-cache", Path(ro).parts)
            self.assertEqual(sorted(p.name for p in cache_dir.iterdir()), before)
        finally:
            self.store.read_only = False

    def test_read_only_and_artifact_endpoint_paths(self):
        model = self.store.import_dawproject("Song.dawproject", self.dp.read_bytes())
        pid = model["id"]
        write_sidecar(self.store.root / pid)
        sd = self.store.root / pid
        (sd / "report.md").write_text("# Report\n", encoding="utf-8")
        self.assertTrue(self.store.sidecar_file(pid, "report.md").exists())
        self.assertTrue(self.store.sidecar_file(pid, "analysis/audit.json").exists())
        for bad in ("meta.json", "Song.dawproject", "source.flac", "edits.json", "../x"):
            with self.assertRaises(KeyError):
                self.store.sidecar_file(pid, bad)
        with self.assertRaises(KeyError):
            self.store.audio_entry(pid, "project.xml")


class SlideRebuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = ProjectStore(self.root / "projects")
        self.wav = self.root / "tone.wav"
        _tone(self.wav)
        self.dp = make_dawproject(self.root / "Song.dawproject", wav=self.wav)
        self.pid = self.store.import_dawproject("Song.dawproject", self.dp.read_bytes())["id"]
        self.sd = self.store.root / self.pid

    def tearDown(self):
        self.tmp.cleanup()

    def _write_bass_json(self, data: dict) -> None:
        (self.sd / "analysis").mkdir(exist_ok=True)
        (self.sd / "analysis" / "bass.json").write_text(json.dumps(data), encoding="utf-8")

    @staticmethod
    def _messages(path: Path) -> list:
        return [msg for track in mido.MidiFile(str(path)).tracks for msg in track]

    def test_rebuild_restores_pitch_bend_and_glissando(self):
        self._write_bass_json({"shift": -4.0, "slides": {"details": [
            {"beat": 2.0, "from_pitch": 40, "to_pitch": 43, "slide_beats": 0.25}]}})
        res = self.store.render(self.pid, targets=["midi", "musicxml"])
        self.assertIn("midi/bass.mid", res["rebuilt"])
        self.assertIn("midi/bass_preview.mid", res["rebuilt"])
        self.assertIn("midi/Song_instruments.mid", res["rebuilt"])
        self.assertIn("scores/bass.musicxml", res["rebuilt"])
        for rel in ("midi/bass.mid", "midi/bass_preview.mid", "midi/Song_instruments.mid"):
            msgs = self._messages(self.sd / rel)
            self.assertTrue(any(m.type == "pitchwheel" for m in msgs), rel)
            rpn = [(m.control, m.value) for m in msgs if m.type == "control_change"]
            self.assertIn((101, 0), rpn, rel)
            self.assertIn((6, 12), rpn, rel)
        xml = (self.sd / "scores" / "bass.musicxml").read_text(encoding="utf-8")
        self.assertIn('glissando type="start"', xml)
        self.assertIn('glissando type="stop"', xml)
        # an unrelated note edit keeps the slide
        bass = next(t for t in self.store.load(self.pid)["tracks"] if t["id"] == "tBass")
        self.store.update_note(self.pid, "tBass", 0, {"velocity": 80})
        self.store.render(self.pid, targets=["midi"])
        self.assertTrue(any(m.type == "pitchwheel" for m in self._messages(self.sd / "midi" / "bass.mid")))
        # deleting the target drops the slide cleanly
        target = next(i for i, n in enumerate(bass["notes"]) if n["pitch"] == 43)
        self.store.delete_note(self.pid, "tBass", target)
        self.store.render(self.pid, targets=["midi", "musicxml"])
        self.assertFalse(any(m.type == "pitchwheel" for m in self._messages(self.sd / "midi" / "bass.mid")))
        xml = (self.sd / "scores" / "bass.musicxml").read_text(encoding="utf-8")
        self.assertNotIn("glissando", xml)

    def test_old_or_unmatched_slide_metadata_is_ignored(self):
        old_pid = self.store.import_dawproject("Old.dawproject", self.dp.read_bytes())["id"]
        old_sd = self.store.root / old_pid
        (old_sd / "analysis").mkdir(exist_ok=True)
        (old_sd / "analysis" / "bass.json").write_text(json.dumps({"slides": {"details": [
            {"beat": 2.0, "from_pitch": 40, "to_pitch": 43}]}}), encoding="utf-8")
        res = self.store.render(old_pid, targets=["midi"])
        self.assertIn("midi/bass.mid", res["rebuilt"])
        self.assertFalse(any(m.type == "pitchwheel" for m in self._messages(old_sd / "midi" / "bass.mid")))
        # shift present but the target beat does not match any note
        self._write_bass_json({"shift": -4.0, "slides": {"details": [
            {"beat": 99.0, "from_pitch": 40, "to_pitch": 43, "slide_beats": 0.25}]}})
        self.store.render(self.pid, targets=["midi"])
        self.assertFalse(any(m.type == "pitchwheel" for m in self._messages(self.sd / "midi" / "bass.mid")))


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
        self.assertIn("drumscribe", self.c.get("/").text)

    def test_transform_notes_api(self):
        r = self.c.post("/api/projects/import?filename=Song.dawproject", content=self.dp.read_bytes())
        pid = r.json()["project_id"]
        r = self.c.post(f"/api/projects/{pid}/tracks/tBass/notes/transform",
                        json={"action": "transpose", "start_beat": 4, "end_beat": 5, "semitones": 1})
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()
        self.assertEqual(data["changed"], 1)
        self.assertEqual(data["track"]["notes"][0]["pitch"], 41)
        self.assertTrue(data["needs_render"])
        self.assertTrue(data["stale"])
        self.assertEqual(self.c.post(f"/api/projects/{pid}/tracks/tBass/notes/transform",
                                     json={"action": "delete_range"}).status_code, 400)
        self.assertEqual(self.c.post(f"/api/projects/{pid}/tracks/tBass/notes/transform",
                                     json={"action": "shift_time", "delta_beats": -10}).status_code, 400)
        self.assertEqual(self.c.post(f"/api/projects/{pid}/tracks/tBass/notes/transform",
                                     json={"action": "transpose", "semitones": 1, "extra": 1}).status_code, 422)
        self.assertEqual(self.c.post(f"/api/projects/{pid}/tracks/tMix/notes/transform",
                                     json={"action": "transpose", "semitones": 1}).status_code, 400)
        self.assertEqual(self.c.post(f"/api/projects/{pid}/tracks/nope/notes/transform",
                                     json={"action": "transpose", "semitones": 1}).status_code, 404)

    def test_audio_inspect_and_audition_api(self):
        r = self.c.post("/api/projects/import?filename=Song.dawproject", content=self.dp.read_bytes())
        self.assertEqual(r.status_code, 201, r.text)
        pid = r.json()["project_id"]
        paths = [e["path"] for e in self.c.get("/api/guide").json()["endpoints"]]
        self.assertTrue(any("/inspect/" in p for p in paths))
        self.assertTrue(any("/audition/" in p for p in paths))
        r = self.c.get(f"/api/projects/{pid}/inspect/audio/mix.wav?segment_seconds=2")
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()
        self.assertEqual(data["channels"], 1)
        self.assertEqual(len(data["segments"]), 2)
        self.assertIn("peak_dbfs", data)
        r = self.c.get(f"/api/projects/{pid}/audition/audio/mix.wav?start_seconds=1&end_seconds=2.5")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.headers["content-type"], "audio/wav")
        y, sr = sf.read(io.BytesIO(r.content), always_2d=True)
        self.assertEqual(sr, 44100)
        self.assertEqual(y.shape[0], round(1.5 * 44100))
        self.assertEqual(self.c.get(f"/api/projects/{pid}/inspect/audio/../x").status_code, 404)
        self.assertEqual(self.c.get(f"/api/projects/{pid}/audition/audio/missing.wav").status_code, 404)
        self.assertEqual(self.c.get(f"/api/projects/{pid}/inspect/audio/mix.wav?start_seconds=5&end_seconds=6").status_code, 400)
        self.assertEqual(self.c.get(f"/api/projects/{pid}/audition/audio/mix.wav?start_seconds=-1").status_code, 400)

    def test_edit_render_and_review_decision_api(self):
        r = self.c.post("/api/projects/import?filename=Song.dawproject", content=self.dp.read_bytes())
        pid = r.json()["project_id"]
        write_sidecar(self.store.root / pid)
        # track patch
        r = self.c.patch(f"/api/projects/{pid}/tracks/tBass", json={"volume": 0.5, "pan": 0.4, "mute": False, "name": "Bass"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["revision"], 1)
        self.assertTrue(r.json()["needs_render"])
        # notes replace / add / patch / delete
        notes = self.c.get(f"/api/projects/{pid}").json()["tracks"]
        bass = next(t for t in notes if t["id"] == "tBass")
        clean = [{k: v for k, v in n.items() if k != "id"} for n in bass["notes"]]
        clean[0]["pitch"] = 41
        r = self.c.put(f"/api/projects/{pid}/tracks/tBass/notes", json={"notes": clean})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["track"]["notes"][0]["pitch"], 41)
        r = self.c.post(f"/api/projects/{pid}/tracks/tBass/notes", json={"time": 9.0, "duration": 0.5, "pitch": 47})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(r.json()["index"], 2)
        r = self.c.patch(f"/api/projects/{pid}/tracks/tBass/notes/2", json={"velocity": 77})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["note"]["velocity"], 77.0)
        r = self.c.delete(f"/api/projects/{pid}/tracks/tBass/notes/0")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(r.json()["track"]["notes"]), 2)
        # invalid payloads
        self.assertEqual(self.c.patch(f"/api/projects/{pid}/tracks/tBass", json={"volume": 3}).status_code, 422)
        self.assertEqual(self.c.patch(f"/api/projects/{pid}/tracks/nope", json={"volume": 0.5}).status_code, 404)
        self.assertEqual(self.c.put(f"/api/projects/{pid}/tracks/tMix/notes", json={"notes": []}).status_code, 400)
        self.assertEqual(self.c.patch(f"/api/projects/{pid}/tracks/tBass/notes/99", json={"pitch": 40}).status_code, 404)
        # review decisions
        rev = self.c.get(f"/api/projects/{pid}/review").json()
        self.assertEqual(rev["items"][0]["id"], "r0")
        r = self.c.post(f"/api/projects/{pid}/review/decisions", json={"decisions": [{"id": "r0", "decision": "accepted"}]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["accepted"], 1)
        self.assertEqual(self.c.get(f"/api/projects/{pid}/review").json()["items"][0]["decision"], "accepted")
        self.assertEqual(self.c.post(f"/api/projects/{pid}/review/decisions",
                                     json={"decisions": [{"id": "r0", "decision": "bad"}]}).status_code, 422)
        # render subset
        r = self.c.post(f"/api/projects/{pid}/render", json={"targets": ["dawproject", "preview", "midi"]})
        self.assertEqual(r.status_code, 200, r.text)
        out = r.json()
        self.assertTrue(out["project"]["needs_render"])
        self.assertIn("Song.dawproject", out["rebuilt"])
        self.assertIn("musicxml", out["stale"])
        r = self.c.post(f"/api/projects/{pid}/render", json={})
        self.assertEqual(r.status_code, 200, r.text)
        out = r.json()
        self.assertFalse(out["project"]["needs_render"])
        self.assertIn("Song.dawproject", out["rebuilt"])
        self.assertIn("scores/bass.musicxml", out["rebuilt"])
        # full project model after render still reflects the edits
        proj = self.c.get(f"/api/projects/{pid}").json()
        self.assertEqual(proj["revision"], 5)
        # artifacts + file/markdown endpoints
        sd = self.store.root / pid
        (sd / "report.md").write_text("# Report\n\nhello", encoding="utf-8")
        (sd / "analysis" / "notes.md").write_text("# Notes\nmarkdown body", encoding="utf-8")
        md = self.c.get(f"/api/projects/{pid}/analysis/notes.md")
        self.assertEqual(md.status_code, 200)
        self.assertIn("text/markdown", md.headers["content-type"])
        self.assertIn("markdown body", md.text)
        files = self.c.get(f"/api/projects/{pid}/artifacts").json()["artifacts"]
        self.assertTrue(any(a["path"] == "midi/bass.mid" for a in files))
        self.assertTrue(any(a["path"] == "report.md" for a in files))
        self.assertEqual(self.c.get(f"/api/projects/{pid}/file/report.md").status_code, 200)
        inline = self.c.get(f"/api/projects/{pid}/file/analysis/notes.md?inline=1")
        self.assertEqual(inline.status_code, 200)
        self.assertIn("text/markdown", inline.headers["content-type"])
        self.assertIn("inline", inline.headers.get("content-disposition", ""))
        self.assertEqual(self.c.get(f"/api/projects/{pid}/file/meta.json").status_code, 404)
        self.assertEqual(self.c.get(f"/api/projects/{pid}/file/Song.dawproject").status_code, 404)
        # malformed archive rejected as 400, empty project rejected
        bad = io.BytesIO()
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("project.xml", "<Project><broken")
        r = self.c.post("/api/projects/import?filename=bad.dawproject", content=bad.getvalue())
        self.assertEqual(r.status_code, 400)
        empty = io.BytesIO()
        with zipfile.ZipFile(empty, "w") as z:
            z.writestr("project.xml", "<Project version='1.0'><Structure/><Arrangement/></Project>")
        r = self.c.post("/api/projects/import?filename=empty.dawproject", content=empty.getvalue())
        self.assertEqual(r.status_code, 400)

    def test_project_metadata_and_delete_api(self):
        r = self.c.post("/api/projects/import?filename=Song.dawproject", content=self.dp.read_bytes())
        self.assertEqual(r.status_code, 201, r.text)
        pid = r.json()["project_id"]
        r = self.c.patch(f"/api/projects/{pid}", json={"title": "My Track", "artist": "Me"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["project"]["title"], r.json()["project"]["artist"]), ("My Track", "Me"))
        proj = self.c.get(f"/api/projects/{pid}").json()
        self.assertEqual((proj["title"], proj["artist"]), ("My Track", "Me"))
        listed = self.c.get("/api/projects").json()["projects"]
        self.assertEqual((listed[0]["title"], listed[0]["artist"]), ("My Track", "Me"))
        parsed = parse_dawproject(self.store.root / pid / "Song.dawproject", project_id=pid)
        self.assertEqual((parsed["title"], parsed["artist"]), ("My Track", "Me"))
        self.assertEqual(self.c.patch(f"/api/projects/{pid}", json={}).status_code, 400)
        self.assertEqual(self.c.patch(f"/api/projects/{pid}", json={"title": ""}).status_code, 422)
        self.assertEqual(self.c.patch(f"/api/projects/{pid}", json={"bogus": 1}).status_code, 422)
        self.assertEqual(self.c.patch("/api/projects/nope", json={"title": "X"}).status_code, 404)
        r = self.c.delete(f"/api/projects/{pid}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["deleted"], pid)
        self.assertEqual(self.c.get(f"/api/projects/{pid}").status_code, 404)
        self.assertEqual(self.c.delete(f"/api/projects/{pid}").status_code, 404)
        # busy projects refuse deletion with 409
        r = self.c.post("/api/projects/import?filename=Song.dawproject", content=self.dp.read_bytes())
        pid2 = r.json()["project_id"]
        self.store.jobs._jobs.append({"id": "jrun2", "project_id": pid2, "status": "running", "title": "Busy"})
        self.store.jobs._save()
        self.assertEqual(self.c.delete(f"/api/projects/{pid2}").status_code, 409)
        self.store.jobs._jobs[-1]["status"] = "done"
        self.store.jobs._save()
        self.assertEqual(self.c.delete(f"/api/projects/{pid2}").status_code, 200)

    def test_read_only_guard_blocks_writes(self):
        with mock.patch.dict(os.environ, {"DRUMSCRIBE_READ_ONLY": "1"}):
            self.assertEqual(self.c.get("/api/health").json()["read_only"], True)
            self.assertEqual(self.c.post("/api/projects", json={"audio_path": str(self.wav)}).status_code, 403)
            self.assertEqual(self.c.post("/api/projects/upload?filename=x.flac", content=b"x").status_code, 403)
            self.assertEqual(self.c.post("/api/projects/nope/render", json={}).status_code, 403)
            self.assertEqual(self.c.patch("/api/projects/nope", json={"title": "X"}).status_code, 403)
            self.assertEqual(self.c.delete("/api/projects/nope").status_code, 403)

    def test_upload_validation_and_job_lifecycle(self):
        # bad extension rejected before any job starts
        r = self.c.post("/api/projects/upload?filename=notes.txt", content=b"abc")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.c.post("/api/projects", json={}).status_code, 422)
        self.assertEqual(self.c.post("/api/projects", json={"audio_path": str(self.root / "missing.flac")}).status_code, 400)
        # upload a fake flac but intercept the job command so no heavy transcription runs
        script = ("import sys, shutil, pathlib\n"
                  "out = pathlib.Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)\n"
                  "print('[1/7] stems: upload', flush=True)\n"
                  "shutil.copyfile(sys.argv[2], out / 'Song.dawproject')\n")
        self.store.jobs._command = lambda t: [sys.executable, "-c", script, str(self.store.root / "_staging" / t["id"]), str(self.dp)]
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


class AgentWorkbenchTest(unittest.TestCase):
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
        r = self.c.post("/api/projects/import?filename=Song.dawproject", content=self.dp.read_bytes())
        self.assertEqual(r.status_code, 201, r.text)
        self.pid = r.json()["project_id"]
        self.pdir = self.store.root / self.pid
        write_sidecar(self.pdir)
        an = self.pdir / "analysis"
        tempo = {"bpm": 120.0, "beats_per_bar": 4, "phase": 0,
                 "beats": [i * 0.5 for i in range(9)], "downbeats": [], "bars": [], "duration": 4.0}
        (an / "tempo.json").write_text(json.dumps(tempo), encoding="utf-8")
        (an / "run_options.json").write_text(json.dumps({"start_bar": 1}), encoding="utf-8")
        (self.pdir / "audio").mkdir(exist_ok=True)
        _tone(self.pdir / "audio" / "bass.wav", freq=110.0)
        _tone(self.pdir / "audio" / "mix.wav", freq=220.0)

    def tearDown(self):
        self.client_ctx.__exit__(None, None, None)
        store_mod._STORE = self._old_store
        self.tmp.cleanup()

    def test_get_notes_apply_ops_score_and_review_note(self):
        r = self.c.get(f"/api/projects/{self.pid}/tracks/tBass/notes?start_beat=4&end_beat=6")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["count"], 1)
        self.assertEqual(r.json()["notes"][0]["pitch"], 40)
        ops = [
            {"action": "replace_range", "start_beat": 4, "end_beat": 6,
             "notes": [{"time": 4, "duration": 1, "pitch": 40}, {"time": 5, "duration": 1, "pitch": 43}]},
            {"action": "add", "note": {"time": 6.5, "duration": 0.5, "pitch": 45}},
            {"action": "update", "index": 0, "patch": {"pitch": 41}},
            {"action": "delete", "index": 1},
        ]
        r = self.c.post(f"/api/projects/{self.pid}/tracks/tBass/notes/ops", json={"ops": ops})
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()
        pitches = [n["pitch"] for n in data["track"]["notes"]]
        self.assertEqual(pitches, [41, 43, 45])
        self.assertEqual(data["revision"], 1)
        self.assertTrue(data["needs_render"])
        self.assertEqual(self.c.post(f"/api/projects/{self.pid}/tracks/tBass/notes/ops",
                                     json={"ops": [{"action": "bogus"}]}).status_code, 400)
        self.assertEqual(self.c.post(f"/api/projects/{self.pid}/tracks/tBass/notes/ops",
                                     json={"ops": [{"action": "delete", "index": 99}]}).status_code, 400)
        # counterfactual scoring on the bass track
        r = self.c.post(f"/api/projects/{self.pid}/score", json={
            "track_id": "tBass", "ops": [{"action": "delete", "index": 0}], "bar_start": 1, "bar_end": 2})
        self.assertEqual(r.status_code, 200, r.text)
        sc = r.json()
        self.assertEqual(sc["part"], "bass")
        self.assertIn("delta", sc)
        self.assertEqual(sc["changed_notes"], 1)
        # review decisions record agent notes and provenance
        r = self.c.post(f"/api/projects/{self.pid}/review/decisions", json={"decisions": [
            {"id": "r0", "decision": "rejected", "note": "no audio support", "source": "agent"}]})
        self.assertEqual(r.status_code, 200, r.text)
        rev = self.c.get(f"/api/projects/{self.pid}/review?part=bass").json()
        self.assertEqual(rev["items"][0]["decision"], "rejected")
        self.assertEqual(rev["items"][0]["note"], "no audio support")
        self.assertEqual(rev["items"][0]["decided_by"], "agent")

    def test_diagnose_stages_brief_and_agent_report_api(self):
        from drumscribe.workbench import restage

        r = self.c.get(f"/api/projects/{self.pid}/diagnose?part=bass")
        self.assertEqual(r.status_code, 200, r.text)
        diag = r.json()
        for key in ("project", "review", "active_audit", "pattern_groups", "coverage", "audit"):
            self.assertIn(key, diag)
        self.assertTrue((self.pdir / "analysis" / "agent_diagnosis.json").is_file())
        self.assertEqual(self.c.get(f"/api/projects/{self.pid}/brief").status_code, 200)
        r = self.c.get(f"/api/projects/{self.pid}/stages")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("bass", r.json()["stages"])
        # key stage: dry run does not write, apply writes sidecar
        with mock.patch.object(restage.key_mod, "detect_key", return_value=("C", 0)):
            r = self.c.post(f"/api/projects/{self.pid}/stages/key/run", json={"dry_run": True})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertFalse((self.pdir / "analysis" / "key.json").exists())
            r = self.c.post(f"/api/projects/{self.pid}/stages/key/run", json={"dry_run": False})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertTrue(r.json()["applied"])
            self.assertEqual(json.loads((self.pdir / "analysis" / "key.json").read_text(encoding="utf-8")),
                             {"name": "C", "fifths": 0})
        # fake bass stage applies notes + sidecar and journals the run
        new_notes = [{"time": 4.0, "duration": 1.0, "pitch": 42, "velocity": 90, "channel": 0}]

        def fake_bass(pd, model, coords, tempo, p, dry_run, stage):
            return {"role": "bass", "notes_after": new_notes,
                    "sidecar_writes": {"analysis/bass.json": {"quantized": new_notes, "shift": 0}},
                    "summary": {"notes": 1}, "warnings": []}

        with mock.patch.dict(restage._IMPL, {"bass": fake_bass}):
            r = self.c.post(f"/api/projects/{self.pid}/stages/bass/run",
                            json={"dry_run": True, "params": {"fill_active_fraction": 0.5}})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertFalse((self.pdir / "analysis" / "bass.json").exists())
            r = self.c.post(f"/api/projects/{self.pid}/stages/bass/run", json={"dry_run": False})
            self.assertEqual(r.status_code, 200, r.text)
            body = r.json()
            self.assertTrue(body["applied"])
            self.assertEqual(body["changed_notes"], 2)
            self.assertNotIn("sidecar_writes", body)
            self.assertEqual(json.loads((self.pdir / "analysis" / "bass.json").read_text(encoding="utf-8"))["shift"], 0)
            runs = json.loads((self.pdir / "analysis" / "stage_runs.json").read_text(encoding="utf-8"))
            self.assertEqual(runs[-1]["stage"], "bass")
            tr = next(t for t in self.c.get(f"/api/projects/{self.pid}").json()["tracks"] if t["id"] == "tBass")
            self.assertEqual([n["pitch"] for n in tr["notes"]], [42])
        self.assertEqual(self.c.post(f"/api/projects/{self.pid}/stages/nope/run", json={}).status_code, 400)
        self.assertEqual(self.c.post(f"/api/projects/{self.pid}/stages/bass/run",
                                     json={"params": {"bogus": 1}}).status_code, 400)
        # agent report endpoint persists json + markdown
        r = self.c.post(f"/api/projects/{self.pid}/agent/report", json={
            "summary": "checked backend", "findings": [{"bar": 4, "issue": "pattern"}],
            "decisions": [{"id": "r0", "decision": "rejected"}], "edits": [{"track": "tBass", "changed": 1}]})
        self.assertEqual(r.status_code, 200, r.text)
        report = json.loads((self.pdir / "analysis" / "agent_report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["summary"], "checked backend")
        md = (self.pdir / "analysis" / "agent_report.md").read_text(encoding="utf-8")
        self.assertIn("checked backend", md)
        self.assertIn("已做修改", md)

    def test_agent_job_fake_cli_backup_and_token_guard(self):
        from drumscribe.workbench import agent as agent_mod

        self.store.add_note(self.pid, "tBass", {"time": 4.0, "duration": 0.5, "pitch": 40})
        script = ("import pathlib, sys\n"
                  "p = pathlib.Path(sys.argv[1]); assert p.is_file(), p\n"
                  "assert (pathlib.Path.cwd() / '.zcode' / 'config.json').is_file()\n"
                  "print('fake agent ok')\n")
        env = {"DRUMSCRIBE_AGENT_CMD": json.dumps([sys.executable, "-c", script, "{prompt_file}"])}
        with mock.patch.dict(os.environ, env):
            job = self.store.start_agent(self.pid)
            self.assertNotIn("token", job)
            deadline = time.time() + 15
            cur = None
            while time.time() < deadline:
                cur = self.store.jobs.get(job["id"])
                if cur and cur.get("status") not in ("queued", "running"):
                    break
                time.sleep(0.1)
            self.assertEqual(cur["status"], "done", cur)
            self.assertEqual(cur["kind"], "agent")
            self.assertFalse(cur["has_report"])
            log = self.store.job_log(job["id"])
            self.assertIn("fake agent ok", log)
            workdir = self.pdir / ".agent_runs" / job["id"] / "workdir"
            self.assertTrue((workdir / ".zcode" / "config.json").is_file())
            cfg = json.loads((workdir / ".zcode" / "config.json").read_text(encoding="utf-8"))
            srv = cfg["mcp"]["servers"]["drumscribe"]
            self.assertEqual(srv["args"][:3], ["-m", "drumscribe.workbench.mcp", "--url"])
            self.assertIn("DRUMSCRIBE_AGENT_TOKEN", srv["env"])
            self.assertTrue(list((self.pdir / ".agent_runs" / job["id"] / "backup").glob("*")))
            # after the job finished the project is editable again
            r = self.c.post(f"/api/projects/{self.pid}/tracks/tBass/notes",
                            json={"time": 7.0, "duration": 0.5, "pitch": 43})
            self.assertEqual(r.status_code, 201, r.text)
        # backup + restore round-trip
        backup = agent_mod.create_agent_backup(self.pdir, "jobrestore")
        self.assertTrue((backup / "edits.json").is_file())

        def bass_notes():
            tr = next(t for t in self.store.load(self.pid)["tracks"] if t["id"] == "tBass")
            return [(n["time"], n["pitch"]) for n in tr["notes"]]

        before = bass_notes()
        self.c.post(f"/api/projects/{self.pid}/tracks/tBass/notes",
                    json={"time": 9.0, "duration": 0.5, "pitch": 44})
        with mock.patch.object(self.store, "render", return_value={}):
            res = self.store.restore_agent_state(self.pid, "jobrestore")
        self.assertIn("edits.json", res["restored"])
        self.assertEqual(before, bass_notes())
        # token guard: external write 409, matching agent token allowed
        self.store.jobs._jobs.append({"id": "agrun", "project_id": self.pid, "title": "T", "kind": "agent",
                                      "status": "running", "token": "tok123", "limits": {}, "created": time.time()})
        self.store.jobs._save()
        self.store._agent_tokens["tok123"] = {"project_id": self.pid, "limits": {},
                                              "writes": 0, "stage_runs": 0, "job_id": "agrun"}
        try:
            body = {"time": 10.0, "duration": 0.5, "pitch": 45}
            r = self.c.post(f"/api/projects/{self.pid}/tracks/tBass/notes", json=body)
            self.assertEqual(r.status_code, 409, r.text)
            r = self.c.post(f"/api/projects/{self.pid}/tracks/tBass/notes", json=body,
                            headers={"X-Drumscribe-Token": "tok123"})
            self.assertEqual(r.status_code, 201, r.text)
            r = self.c.get("/api/jobs/agrun")
            self.assertEqual(r.status_code, 200)
            self.assertNotIn("token", r.json())
        finally:
            self.store._agent_tokens.pop("tok123", None)
            self.store.jobs.update("agrun", status="done", finished=time.time())
        # auto-trigger decision on transcribe completion
        with mock.patch.object(self.store, "start_agent") as start:
            self.store._after_job_done({"kind": "transcribe", "project_id": self.pid, "id": "j1",
                                        "options": {"agent": True}})
            self.assertEqual(start.call_count, 1)
            self.store._after_job_done({"kind": "transcribe", "project_id": self.pid, "id": "j2", "options": {}})
            self.assertEqual(start.call_count, 1)
            self.store._after_job_done({"kind": "agent", "project_id": self.pid, "id": "j3",
                                        "options": {"agent": True}})
            self.assertEqual(start.call_count, 1)

    def test_agent_monitor_emits_progress_and_event_logs(self):
        from drumscribe.workbench import agent as agent_mod

        script = (
            "import json, pathlib, sys, time\n"
            "prompt = pathlib.Path(sys.argv[1])\n"
            "pdir = prompt.parents[3]\n"
            "time.sleep(0.3)\n"
            "edits = pdir / 'edits.json'\n"
            "d = json.loads(edits.read_text(encoding='utf-8')) if edits.is_file() "
            "else {'revision': 0, 'tracks': {}, 'notes': {}}\n"
            "d['revision'] = int(d.get('revision') or 0) + 1\n"
            "d['notes'] = d.get('notes') or {}\n"
            "d['notes']['tBass'] = []\n"
            "edits.write_text(json.dumps(d), encoding='utf-8')\n"
            "time.sleep(0.25)\n"
            "print('ZCode Built-in skipped (not-due)')\n"
            "print('monitor test done')\n"
        )
        env = {"DRUMSCRIBE_AGENT_CMD": json.dumps([sys.executable, "-c", script, "{prompt_file}"])}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(agent_mod, "MONITOR_INTERVAL", 0.05), \
                mock.patch.object(agent_mod, "HEARTBEAT_SECONDS", 0.1):
            job = self.store.start_agent(self.pid)
            deadline = time.time() + 10
            cur = None
            while time.time() < deadline:
                cur = self.store.jobs.get(job["id"])
                if cur and cur.get("status") not in ("queued", "running"):
                    break
                time.sleep(0.05)
        self.assertEqual(cur["status"], "done", cur)
        log = self.store.job_log(job["id"])
        self.assertIn("已修改音符", log)
        self.assertIn("运行中", log)
        self.assertFalse(any(line.startswith("ZCode Built-in") for line in log.splitlines()))
        self.assertIn("monitor test done", log)


if __name__ == "__main__":
    unittest.main()
