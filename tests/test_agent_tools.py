"""Tests for agent-facing evidence scoring, diagnosis, coordinates and stage validation."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf

from drumscribe.transcribe import evidence
from drumscribe.transcribe.coords import Coords, load_coords
from drumscribe.transcribe.diagnose import diagnose_project
from drumscribe.workbench import restage


def _tempo_json(beats: list[float], *, bpb: int = 4, phase: int = 0, bpm: float = 120.0) -> dict:
    return {"bpm": bpm, "beats_per_bar": bpb, "phase": phase, "beats": beats,
            "downbeats": [], "bars": [], "duration": beats[-1] if beats else 0.0}


def _write_harmonic(path: Path, spans: list[tuple[float, float, float]], *, seconds: float,
                    sr: int = 22050) -> None:
    """Write a harmonic tone signal; each span is (start_s, end_s, freq_hz)."""
    t = np.arange(int(sr * seconds)) / sr
    y = np.zeros_like(t)
    for start, end, freq in spans:
        i0, i1 = int(start * sr), min(len(y), int(end * sr))
        if i1 <= i0:
            continue
        tt = t[i0:i1] - start
        seg = sum((0.25 / h) * np.sin(2 * np.pi * freq * h * tt) for h in range(1, 7))
        y[i0:i1] += seg * np.minimum(1.0, tt / 0.005) * np.exp(-tt * 0.4)
    sf.write(str(path), y.astype("float32"), sr)


class CoordsTest(unittest.TestCase):
    def test_start_bar_shift_and_bar_mapping(self):
        beats = [i * 0.5 for i in range(33)]
        c = Coords(_tempo_json(beats), start_bar=5)
        self.assertAlmostEqual(c.shift, -16.0)
        self.assertAlmostEqual(c.to_project_beat(0.0), 16.0)  # raw beat 0 (audio start) is project bar 5 beat 1
        self.assertEqual(c.bar_beat(0.0), (1, 1.0))
        self.assertEqual(c.bar_beat(16.0), (5, 1.0))
        self.assertAlmostEqual(c.to_song_beat(16.0), 0.0)
        self.assertAlmostEqual(c.to_seconds(16.0), 0.0)
        self.assertAlmostEqual(c.from_seconds(8.0), 32.0)  # 8 s = raw beat 16 -> project beat 32
        self.assertEqual(c.total_bars(), 12)
        lo, hi = c.bar_range(2, 3)
        self.assertEqual((lo, hi), (4.0, 12.0))

    def test_load_coords_reads_run_options(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / "analysis").mkdir()
            (p / "analysis" / "tempo.json").write_text(json.dumps(_tempo_json([i * 0.5 for i in range(9)])),
                                                       encoding="utf-8")
            (p / "analysis" / "run_options.json").write_text(json.dumps({"start_bar": 3, "audio_shift_ms": 0}),
                                                              encoding="utf-8")
            c = load_coords(p)
            self.assertAlmostEqual(c.shift, -8.0)


class ScoreTest(unittest.TestCase):
    def test_score_mono_rejects_wrong_pitch_and_improves_on_correct(self):
        with tempfile.TemporaryDirectory() as d:
            wav = Path(d) / "bass.wav"
            _write_harmonic(wav, [(0.0, 1.0, 82.41)], seconds=4.0)  # E2, beats 0..2 at 0.5 s/beat
            beats = [i * 0.5 for i in range(9)]
            coords = Coords(_tempo_json(beats), start_bar=1)
            cur = [{"time": 0.0, "duration": 1.0, "pitch": 40, "velocity": 90, "channel": 0}]
            wrong = [{"time": 0.0, "duration": 1.0, "pitch": 45, "velocity": 90, "channel": 0}]
            s_wrong = evidence.score_mono("bass", cur, wrong, audio_path=wav, tempo_beats=beats, coords=coords)
            self.assertGreater(s_wrong["delta"], 0.0)
            self.assertFalse(s_wrong["improvement"])
            # deleting the sounding note must be worse than keeping it
            s_del = evidence.score_mono("bass", cur, [], audio_path=wav, tempo_beats=beats, coords=coords)
            self.assertGreater(s_del["delta"], 0.0)
            # a bar range that contains the note scores the same region
            s_bar = evidence.score_mono("bass", cur, wrong, audio_path=wav, tempo_beats=beats, coords=coords,
                                        bar_start=1, bar_end=1)
            self.assertGreater(s_bar["delta"], 0.0)

    def test_score_drums_penalizes_deleting_a_sounding_hit(self):
        with tempfile.TemporaryDirectory() as d:
            sr = 22050
            n = int(sr * 2.0)
            y = np.zeros(n)
            rng = np.random.default_rng(1)

            def add(t0: float, kind: str) -> None:
                i = int(t0 * sr)
                L = min(int(0.15 * sr), n - i)
                tt = np.arange(L) / sr
                if kind == "kick":
                    s = np.sin(2 * np.pi * 65 * tt) * np.exp(-tt * 25)
                else:
                    s = (np.sin(2 * np.pi * 200 * tt) + 0.6 * rng.standard_normal(L)) * np.exp(-tt * 35)
                y[i:i + L] += 0.6 * s

            add(0.0, "kick")
            add(0.5, "snare")
            wav = Path(d) / "drums.wav"
            sf.write(str(wav), y.astype("float32"), sr)
            beats = [i * 0.5 for i in range(5)]
            coords = Coords(_tempo_json(beats), start_bar=1)
            cur = [{"time": 0.0, "duration": 0.5, "pitch": 36, "velocity": 100, "channel": 9},
                   {"time": 1.0, "duration": 0.5, "pitch": 38, "velocity": 100, "channel": 9}]
            s = evidence.score_drums(cur, cur[:1], audio_path=wav, tempo_beats=beats, coords=coords)
            self.assertGreaterEqual(s["cost_after"], s["cost_before"])
            self.assertGreater(s["changed_notes"], 0)

    def test_score_chord_segments_returns_residual(self):
        with tempfile.TemporaryDirectory() as d:
            wav = Path(d) / "mix.wav"
            _write_harmonic(wav, [(0.0, 2.0, 261.63)], seconds=2.0)
            beats = [i * 0.5 for i in range(5)]
            segs = [{"start_beat": 0.0, "end_beat": 4.0, "symbol": "C"}]
            res = evidence.score_chord_segments(segs, segs, tempo_beats=beats, mix_wav=wav)
            self.assertIn("cost_before", res)
            self.assertEqual(res["delta"], 0.0)


class DiagnoseTest(unittest.TestCase):
    def _project(self, root: Path) -> Path:
        pd = root / "Proj"
        (pd / "audio").mkdir(parents=True)
        (pd / "analysis").mkdir(parents=True)
        beats = [i * 0.5 for i in range(33)]  # 16 s, 32 beats
        (pd / "analysis" / "tempo.json").write_text(json.dumps(_tempo_json(beats)), encoding="utf-8")
        (pd / "analysis" / "run_options.json").write_text(json.dumps({"start_bar": 1}), encoding="utf-8")
        (pd / "analysis" / "key.json").write_text(json.dumps({"name": "E", "fifths": 4}), encoding="utf-8")
        _write_harmonic(pd / "audio" / "bass.wav", [(0.0, 1.0, 82.41), (2.5, 3.5, 82.41)], seconds=16.0)
        return pd

    def test_active_audit_patterns_and_coverage(self):
        with tempfile.TemporaryDirectory() as d:
            pd = self._project(Path(d))
            notes = [
                {"time": 0.0, "duration": 1.0, "pitch": 40, "velocity": 90, "channel": 0},
                {"time": 4.0, "duration": 1.0, "pitch": 40, "velocity": 90, "channel": 0},
                {"time": 8.0, "duration": 1.0, "pitch": 40, "velocity": 90, "channel": 0},
                {"time": 12.0, "duration": 1.0, "pitch": 43, "velocity": 90, "channel": 0},
            ]
            model = {"title": "T", "revision": 0, "tracks": [
                {"kind": "notes", "role": "bass", "id": "tBass", "name": "Bass", "notes": notes}]}
            (pd / "analysis" / "active_adjustments.json").write_text(json.dumps({
                "summary": {}, "edits": [
                    {"part": "bass", "op": "pitch", "bar": 1, "beat_in_bar": 1.0, "beat": 0.0,
                     "before": {"start": 0.0, "dur": 1.0, "pitch": 43},
                     "after": {"start": 0.0, "dur": 1.0, "pitch": 40}, "objective_delta": -1.0},
                    {"part": "bass", "op": "delete", "bar": 2, "beat_in_bar": 1.0, "beat": 4.0,
                     "before": {"start": 4.0, "dur": 1.0, "pitch": 40}, "after": None,
                     "objective_delta": -1.0},
                ]}), encoding="utf-8")
            (pd / "analysis" / "review_queue.json").write_text(json.dumps({
                "summary": {"edits": 2}, "items": [
                    {"part": "bass", "kind": "unexplained-onset", "severity": "medium", "bar": 2,
                     "beat_in_bar": 2.0, "beat": 4.0, "time_s": 2.0, "evidence": {"score": 1.0}}]}),
                encoding="utf-8")
            res = diagnose_project(pd, model)
            audit = res["active_audit"]
            self.assertEqual(audit["status_counts"].get("applied"), 1)
            self.assertEqual(audit["status_counts"].get("reverted"), 1)
            # repeated-rhythm bars 1-3 agree, bar 4 is the outlier
            groups = [g for g in res["pattern_groups"] if g["role"] == "bass"]
            self.assertTrue(groups)
            g = groups[0]
            self.assertIn(4, g["outlier_bars"])
            self.assertEqual(g["majority_count"], 3)
            self.assertEqual(g["outliers"][0]["bar"], 4)
            self.assertIn("evidence", g["outliers"][0])
            # coverage: active audio in bar 2 (2.5-3.5 s) is not covered by any note
            cov = res["coverage"]["bass"]
            self.assertTrue(any(gap["bar"] == 2 for gap in cov["gaps"]))
            self.assertEqual(res["review"]["total"], 1)
            self.assertEqual(res["review"]["open"], 1)
            self.assertEqual(res["untranscribed_stems"], [])

    def test_untranscribed_stem_flag(self):
        with tempfile.TemporaryDirectory() as d:
            pd = self._project(Path(d))
            (pd / "audio" / "synth.wav").write_bytes(b"RIFF0000")
            model = {"title": "T", "revision": 0, "tracks": [
                {"kind": "notes", "role": "bass", "id": "tBass", "name": "Bass", "notes": []}]}
            res = diagnose_project(pd, model)
            self.assertTrue(any(x["file"] == "audio/synth.wav" for x in res["untranscribed_stems"]))


class DrumSubstemTest(unittest.TestCase):
    def _project(self, root: Path) -> Path:
        pd = root / "DrumsProj"
        (pd / "audio").mkdir(parents=True)
        (pd / "drumsep").mkdir(parents=True)
        (pd / "analysis").mkdir(parents=True)
        sr = 22050
        n = int(sr * 2.6)
        rng = np.random.default_rng(3)

        def burst(t0: float, decay: float, amp: float = 0.5) -> np.ndarray:
            y = np.zeros(n)
            i = int(t0 * sr)
            L = min(n - i, int(0.6 * sr))
            tt = np.arange(L) / sr
            noise = rng.standard_normal(L)
            y[i:i + L] = amp * noise * np.exp(-tt * decay) * np.minimum(1.0, tt / 0.002)
            return y

        hh = burst(0.5, 60.0) + burst(1.0, 5.0)
        crash = burst(2.0, 4.0)
        drums = hh + crash
        sf.write(str(pd / "drumsep" / "hh.wav"), hh.astype("float32"), sr)
        sf.write(str(pd / "drumsep" / "crash.wav"), crash.astype("float32"), sr)
        for name in ("kick", "snare", "toms", "ride"):
            sf.write(str(pd / "drumsep" / f"{name}.wav"), np.zeros(n, dtype="float32"), sr)
        sf.write(str(pd / "audio" / "drums.wav"), drums.astype("float32"), sr)
        beats = [i * 0.5 for i in range(7)]
        (pd / "analysis" / "tempo.json").write_text(json.dumps(_tempo_json(beats)), encoding="utf-8")
        (pd / "analysis" / "run_options.json").write_text(json.dumps({"start_bar": 1}), encoding="utf-8")
        return pd

    def test_substem_evidence_distinguishes_kit_pieces_and_labels(self):
        with tempfile.TemporaryDirectory() as d:
            pd = self._project(Path(d))
            beats = [i * 0.5 for i in range(7)]
            coords = Coords(_tempo_json(beats), start_bar=1)
            ev = evidence.drum_evidence(pd / "audio" / "drums.wav", pd)
            self.assertIsInstance(ev, evidence.SubstemDrumEvidence)
            self.assertIn("hh", ev.substem_names)
            self.assertIn("crash", ev.substem_names)
            # same-time labels: hh is not crash, open and closed hats separate by decay
            self.assertGreater(ev.evidence("hh_closed", 0.5), ev.evidence("crash", 0.5))
            self.assertGreater(ev.evidence("crash", 2.0), ev.evidence("hh_closed", 2.0))
            self.assertGreater(ev.evidence("hh_closed", 0.5), ev.evidence("hh_open", 0.5))
            self.assertGreater(ev.evidence("hh_open", 1.0), ev.evidence("hh_closed", 1.0))
            attr = ev.attribute_peak(2.0)
            self.assertEqual(attr[0]["key"], "crash")
            self.assertEqual(attr[0]["pitch"], 49)
            # fixing a mislabeled kit piece is counterfactually supported
            current = [{"time": 1.0, "duration": 0.5, "pitch": 49, "velocity": 100, "channel": 9}]  # crash at hh time
            fixed = [{"time": 1.0, "duration": 0.5, "pitch": 42, "velocity": 100, "channel": 9}]
            s = evidence.score_drums(current, fixed, audio_path=pd / "audio" / "drums.wav",
                                     tempo_beats=beats, coords=coords, substem_dir=pd)
            self.assertTrue(s["substem_evidence"])
            self.assertLess(s["delta"], 0.0)
            self.assertTrue(s["improvement"], s)
            # adding a hit at the unattributed crash onset is supported too
            empty: list[dict] = []
            added = [{"time": 4.0, "duration": 0.5, "pitch": 49, "velocity": 100, "channel": 9}]
            s2 = evidence.score_drums(empty, added, audio_path=pd / "audio" / "drums.wav",
                                      tempo_beats=beats, coords=coords, substem_dir=pd)
            self.assertLess(s2["delta"], 0.0)
            self.assertTrue(s2["improvement"], s2)
            self.assertGreater(s2["penalty_detail"]["supported_changes"], 0)

    def test_drum_bar_hybrid_keeps_current_when_template_is_worse(self):
        from drumscribe.transcribe import diagnose

        class FakeEv:
            def evidence(self, key, t):
                if abs(t) < 1e-6:
                    return {"hh_closed": 1.0, "hh_open": 0.4}.get(key, 0.0)
                return {"hh_closed": 0.5, "hh_open": 1.0}.get(key, 0.0)

            def peak_near(self, t, tol=0.05):
                return 0.0

        beats = [i * 0.5 for i in range(9)]
        coords = Coords(_tempo_json(beats), start_bar=1)
        cur = [{"time": 0.0, "duration": 0.5, "pitch": 46, "velocity": 90, "channel": 9},
               {"time": 0.5, "duration": 0.5, "pitch": 46, "velocity": 90, "channel": 9}]
        template = [{"time": 0.0, "duration": 0.5, "pitch": 42, "velocity": 90, "channel": 9},
                    {"time": 0.5, "duration": 0.5, "pitch": 42, "velocity": 90, "channel": 9}]
        hybrid, changes = diagnose._drum_bar_hybrid(cur, template, coords, FakeEv())
        self.assertEqual(len(changes), 2)
        self.assertTrue(changes[0]["supported"])   # t=0 template is better
        self.assertFalse(changes[1]["supported"])  # t=0.5 current is better
        self.assertEqual([n["pitch"] for n in hybrid], [42, 46])


class RestageValidationTest(unittest.TestCase):
    def test_catalog_and_param_validation(self):
        stages = restage.STAGES
        for name in ("bass", "vocals", "chords", "drums", "drums_fine", "active", "sections", "key"):
            self.assertIn(name, stages)
        p = restage._validate_params("bass", {"fill_active_fraction": 0.5})
        self.assertEqual(p["fill_active_fraction"], 0.5)
        self.assertTrue(p["fill_active"])
        with self.assertRaises(ValueError):
            restage._validate_params("bass", {"nope": 1})
        with self.assertRaises(ValueError):
            restage._validate_params("bass", {"fill_active_fraction": 2})
        with self.assertRaises(ValueError):
            restage._validate_params("active", {"part": "piano"})
        with self.assertRaises(ValueError):
            restage._validate_params("nope", {})

    def test_key_stage_dry_run_then_apply(self):
        with tempfile.TemporaryDirectory() as d:
            pd = Path(d)
            (pd / "audio").mkdir()
            (pd / "analysis").mkdir()
            _write_harmonic(pd / "audio" / "mix.wav", [(0.0, 2.0, 261.63)], seconds=2.0)
            (pd / "analysis" / "tempo.json").write_text(json.dumps(_tempo_json([i * 0.5 for i in range(5)])),
                                                        encoding="utf-8")
            model = {"title": "T", "revision": 0, "tracks": []}
            with mock.patch.object(restage.key_mod, "detect_key", return_value=("C", 0)):
                dry = restage.run_stage(pd, model, "key", dry_run=True)
                self.assertNotIn("sidecar_writes", dry)
                self.assertEqual(dry["summary"], {"name": "C", "fifths": 0})
                applied = restage.run_stage(pd, model, "key", dry_run=False)
                self.assertEqual(applied["sidecar_writes"]["analysis/key.json"], {"name": "C", "fifths": 0})


if __name__ == "__main__":
    unittest.main()
