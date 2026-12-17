"""Checks for the transcription cleanup/melody helpers."""

from __future__ import annotations

import unittest

import numpy as np

from drumscribe.transcribe import transcribe as tr


class TranscribeTest(unittest.TestCase):
    def test_merge_fragments(self):
        notes = np.array([[0.0, 0.2, 60, 0.5], [0.21, 0.4, 60, 0.4], [0.42, 0.6, 60, 0.3]], float)
        merged = tr.merge_fragments(notes, [], gap=0.08, onset_guard=0.05)
        self.assertEqual(len(merged), 1)
        self.assertAlmostEqual(merged[0, 1], 0.6)
        # a real onset in the gap prevents the merge
        kept = tr.merge_fragments(notes, [0.42], gap=0.08, onset_guard=0.05)
        self.assertEqual(len(kept), 2)

    def test_remove_octave_ghost(self):
        notes = np.array([[0.0, 0.5, 60, 0.8], [0.0, 0.2, 72, 0.3]], float)  # quiet octave ghost
        out = tr.remove_ghosts(notes)
        self.assertEqual(len(out), 1)
        self.assertEqual(int(out[0, 2]), 60)
        # equal-strength octave at the same onset is a real chord tone
        notes2 = np.array([[0.0, 0.5, 60, 0.8], [0.0, 0.5, 72, 0.8]], float)
        self.assertEqual(len(tr.remove_ghosts(notes2)), 2)

    def test_melody_viterbi_one_note_per_onset(self):
        notes = np.array([
            [0.0, 0.5, 60, 0.8], [0.0, 0.4, 48, 0.7],
            [0.5, 1.0, 62, 0.6], [0.5, 0.9, 50, 0.7],
            [1.0, 1.5, 64, 0.7],
        ], float)
        mel = tr.melody_viterbi(notes)
        self.assertEqual(len(mel), 3)
        self.assertEqual([int(x[2]) for x in mel], [60, 62, 64])
        self.assertAlmostEqual(mel[0, 1], 0.5)  # trimmed at the next onset

    def test_regularize_quantizes_to_grid(self):
        notes = np.array([[0.03, 0.28, 60, 0.8], [0.26, 0.51, 64, 0.7], [0.51, 0.76, 67, 0.7]], float)
        out = tr.regularize_melody(notes, grid=0.125, min_ioi=0.1)
        self.assertEqual(len(out), 3)
        for n in out:
            self.assertAlmostEqual((n[0] / 0.125) % 1.0, 0.0, places=6)


if __name__ == "__main__":
    unittest.main()
