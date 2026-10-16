import tempfile
import unittest
from pathlib import Path

import numpy as np
import pretty_midi

from drumscribe.events import Hit, Transcription
from drumscribe.export import write_midi
from drumscribe.grid import fit_constant_grid
from drumscribe.quantize import Bar, Beat, quantize


def song(period=60 / 205, duration=90):
    rng = np.random.default_rng(12)
    beats = np.arange(0.08, duration, period)
    hits = [Hit(float(t + rng.normal(0, .006)), "kick" if i % 2 == 0 else "snare", 90, .8)
            for i, t in enumerate(beats)]
    return Transcription("synthetic", hits, beats.tolist(), beats[::4].tolist())


class GridTests(unittest.TestCase):
    def test_missing_beats_and_tracker_phase_error(self):
        tr = song()
        true_beats = np.array(tr.beats)
        # Lost tracker beats, quantized frames and a systematic tracking delay.
        tr.beats = (np.round((true_beats + .025) / .02) * .02).tolist()
        del tr.beats[100:113]
        fit = fit_constant_grid(tr)
        self.assertTrue(fit.accepted)
        self.assertAlmostEqual(60 / fit.period, 205, delta=.03)
        bars = quantize(tr)
        starts = np.array([bar.beats[0].start for bar in bars if len(bar.beats) == 4])
        distance = np.abs((starts - .08 + 2 * fit.period) % (4 * fit.period) - 2 * fit.period)
        self.assertLess(float(np.max(distance)), .005)

    def test_changing_tempo_falls_back(self):
        tr = song()
        beats = np.cumsum(np.linspace(.29, .38, 280))
        tr.beats = beats.tolist()
        tr.downbeats = beats[::4].tolist()
        tr.hits = [Hit(float(t), "kick" if i % 2 else "snare", 90, .8) for i, t in enumerate(beats)]
        fit = fit_constant_grid(tr)
        self.assertTrue(fit is None or not fit.accepted)
        self.assertEqual(quantize(tr), quantize(tr, grid_mode="tracked"))

    def test_sparse_evidence_falls_back(self):
        tr = song(duration=5)
        self.assertIsNone(fit_constant_grid(tr))
        self.assertEqual(quantize(tr), quantize(tr, grid_mode="tracked"))

    def test_early_hit_and_midi_audio_alignment(self):
        tr = Transcription("x", [Hit(.01, "kick", 90, .8), Hit(.7, "snare", 90, .8)],
                           [.2, .7, 1.2, 1.7], [.2])
        bars = quantize(tr, grid_mode="tracked")
        self.assertTrue(all(s >= 0 for bar in bars for b in bar.beats for s in b.slots))
        expected = sorted(b.start + s / b.subdiv * (b.end - b.start)
                          for bar in bars for b in bar.beats for s, cell in b.slots.items()
                          for _ in cell if b.start + s / b.subdiv * (b.end - b.start) >= 0)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "test.mid"
            write_midi(bars, p)
            actual = sorted(n.start for i in pretty_midi.PrettyMIDI(str(p)).instruments for n in i.notes)
        np.testing.assert_allclose(actual, expected, atol=.001)

    def test_midi_positive_origin_and_tempo_changes(self):
        bars = [Bar([Beat(.2, .7, slots={0: {"kick": 90}}),
                     Beat(.7, 1.1, slots={0: {"snare": 90}}),
                     Beat(1.1, 1.5, slots={0: {"kick": 90}})])]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "test.mid"
            write_midi(bars, p)
            actual = sorted(n.start for i in pretty_midi.PrettyMIDI(str(p)).instruments for n in i.notes)
        np.testing.assert_allclose(actual, [.2, .7, 1.1], atol=.001)

    def test_negative_snap_is_not_lost(self):
        bars = [Bar([Beat(-.01, .49, slots={0: {"kick": 90}})])]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "test.mid"
            write_midi(bars, p)
            notes = pretty_midi.PrettyMIDI(str(p)).instruments[0].notes
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0].start, 0)

    def test_invalid_beats(self):
        tr = song()
        for beats in ([], [0], [0, 0], [0, float("nan")]):
            tr.beats = beats
            with self.assertRaisesRegex(ValueError, "strictly increasing"):
                quantize(tr)


if __name__ == "__main__":
    unittest.main()
