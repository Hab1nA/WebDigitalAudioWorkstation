"""The song's tempo map (tempo.py): bars over the whole song, with or without drums."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from drumscribe.parts.drums import revision
from drumscribe.core import tempo
from drumscribe.parts.drums.events import Hit


def tracker_beats(bpm: float, seconds: float, offset: float = 0.3, seed: int = 0, drift: float = 0.0, meter: int = 4):
    """Beat This!-like beats: on 20 ms frames, with a few missed and one extra beat; downbeats every 4."""
    rng = np.random.default_rng(seed)
    period = 60 / bpm
    t = offset + np.arange(int((seconds - offset) / period)) * period
    t = t + drift * t ** 2 / (2 * seconds)  # tempo drifting by `drift` over the song
    downbeats = t[::meter].tolist()
    keep = rng.random(len(t)) > 0.03
    t = np.sort(np.concatenate([t[keep], [t[10] + period / 3]]))
    q = np.round(t / 0.02) * 0.02
    return np.unique(q).tolist(), (np.round(np.asarray(downbeats) / 0.02) * 0.02).tolist()


class FitFromBeatsTest(unittest.TestCase):
    def test_constant_tempo_is_found(self):
        for bpm in (87, 142, 182, 230):
            beats, _ = tracker_beats(bpm, 200, seed=bpm)
            fit = tempo.fit_from_beats(beats)
            self.assertTrue(fit.accepted, bpm)
            self.assertAlmostEqual(60 / fit.period, bpm, delta=bpm * 2e-4)
            # phase: the true grid (offset 0.3) minus the tracker lag correction
            k = np.round((0.3 - fit.offset) / fit.period)
            self.assertAlmostEqual(fit.offset + k * fit.period, 0.3 - tempo.TRACKER_LAG, delta=0.006)

    def test_drifting_tempo_is_rejected(self):
        for drift in (0.01, 0.02, 0.03):
            beats, _ = tracker_beats(140, 200, drift=drift)
            self.assertFalse(tempo.fit_from_beats(beats).accepted, drift)

    def test_too_short(self):
        self.assertIsNone(tempo.fit_from_beats(tracker_beats(120, 10)[0]))


class MeterTest(unittest.TestCase):
    def test_detects_3_and_4(self):
        rng = np.random.default_rng(1)
        for meter in (3, 4):
            beats, downbeats = tracker_beats(120, 120, meter=meter)
            downbeats = [d if rng.random() > 0.3 else d + rng.integers(1, 3) * 0.5 for d in downbeats]  # tracker slips
            tm = tempo.build(beats, downbeats, [], end=120)
            self.assertEqual(tm.beats_per_bar, meter)
            self.assertTrue(all(len(b["beats"]) == meter for b in tm.bar_list()[1:-1]))

    def test_too_few_downbeats_means_4(self):
        self.assertEqual(tempo.detect_meter([0.5 * i for i in range(20)], [0.0, 1.5]), 4)

    def test_set_by_hand(self):
        beats, downbeats = tracker_beats(120, 60)
        self.assertEqual(tempo.build(beats, downbeats, [], end=60, beats_per_bar=6).beats_per_bar, 6)


class BuildTest(unittest.TestCase):
    def test_without_drums_covers_the_song(self):
        beats, downbeats = tracker_beats(120, 100)
        tm = tempo.build(beats, downbeats, [], end=103.0)
        self.assertEqual(tm.mode, "constant-beats")
        self.assertAlmostEqual(tm.bpm, 120, delta=0.1)
        self.assertLessEqual(tm.beats[0], 0)
        self.assertGreater(tm.beats[-1], 103)
        bars = tm.bar_list()
        # bar lines on the tracker's downbeats (minus the lag correction)
        self.assertTrue(any(abs(b["start"] - (downbeats[3] - tempo.TRACKER_LAG)) < 0.03 for b in bars))
        self.assertTrue(all(len(b["beats"]) == 4 for b in bars[1:-1]))

    def test_pickup_bar(self):
        tm = tempo.TempoMap(beats=[0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5], phase=2)
        self.assertEqual([len(b["beats"]) for b in tm.bar_list()], [2, 4, 1])
        self.assertEqual(tm.bar_list()[1]["end"], 3.0)

    def test_with_drums_uses_the_kick_snare_fit(self):
        beats, downbeats = tracker_beats(150, 100, offset=0.25)
        period = 0.4
        hits = [Hit(0.2 + k * period / 2, "kick" if k % 4 == 0 else "snare", 100, 0.9) for k in range(400)]
        tm = tempo.build(beats, downbeats, hits, end=100.0)
        self.assertEqual(tm.mode, "constant")
        self.assertAlmostEqual(tm.bpm, 150, delta=0.05)
        k = np.round((0.2 - tm.beats[0]) / period)
        self.assertAlmostEqual(tm.beats[0] + k * period, 0.2, delta=0.002)  # on the drums, no lag correction

    def test_no_beats(self):
        self.assertEqual(tempo.build([], [], [], end=60).bar_list(), [])


class SongWithoutDrumsTest(unittest.TestCase):
    """A song that only has its beats (still importing, or no drums at all) opens with bars and takes x2 edits."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        sf.write(self.dir / "source.flac", np.zeros((44100 * 60, 2)) + 0.01, 44100)
        beats, downbeats = tracker_beats(100, 58)
        tempo.save_beats(self.dir / tempo.BEATS_JSON, beats, downbeats)

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_payload_and_tempo_edits(self):
        from drumscribe.ui import data

        p = data.song_payload(self.dir)
        self.assertFalse(p["has_drums"])
        self.assertEqual((p["hits"], p["notes"]), ([], []))
        self.assertAlmostEqual(p["grid"]["bpm"], 100, delta=0.1)
        self.assertGreater(p["bars"][-1]["end"], 60)
        n = len(p["bars"])
        revision.push(self.dir, {"op": "grid", "scale": 2, "bar_shift": 0})
        p2 = data.song_payload(self.dir)
        self.assertAlmostEqual(p2["grid"]["bpm"], 200, delta=0.2)
        self.assertAlmostEqual(len(p2["bars"]), 2 * n, delta=2)
        self.assertEqual(json.loads((self.dir / "tempo_edits.json").read_text())["head"], 1)  # shared by all versions

    def test_meter_set_by_hand(self):
        from drumscribe.ui import data

        self.assertEqual(data.song_payload(self.dir)["grid"]["beats_per_bar"], 4)
        revision.push(self.dir, {"op": "grid", "scale": 1, "bar_shift": 0, "meter": 3})
        p = data.song_payload(self.dir)
        self.assertEqual((p["grid"]["meter"], p["grid"]["beats_per_bar"]), (3, 3))
        self.assertTrue(all(len(b["beats"]) == 3 for b in p["bars"][1:-1]))


if __name__ == "__main__":
    unittest.main()
