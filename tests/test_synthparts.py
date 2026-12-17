"""Checks for the song-specific synth instrument and split."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np

from drumscribe.transcribe import synthparts as sp


def _sine(notes, seconds=3.0, sr=sp.SR):
    y = np.zeros((int(seconds * sr), 2), np.float32)
    for start, dur, pitch in notes:
        t = np.arange(int(dur * sr)) / sr
        a = 0.2 * np.sin(2 * np.pi * sp.librosa.midi_to_hz(pitch) * t)
        i = int(start * sr)
        y[i:i + len(a)] += np.stack([a, a], 1)[:len(y) - i]
    return y


class SynthPartsTest(unittest.TestCase):
    def test_single_timbre_split_is_identity(self):
        y = _sine([(0.0, 3.0, 57)], seconds=3.0)
        notes = [sp.SynthNote(0.0, 3.0, 57, 100, cluster=0)]
        timbres = {0: sp.Timbre(0, "A", "#fff", note_ids=[0])}
        layers, residual = sp.split_by_timbre(y, notes, timbres, sr=sp.SR, chunk_s=1.0)
        self.assertGreater(np.corrcoef(layers[0].mean(1), y.mean(1))[0, 1], 0.995)
        self.assertLess(np.sqrt(np.mean(residual ** 2)), 0.10 * np.sqrt(np.mean(y ** 2)))

    def test_two_overlapping_timbres_are_separated(self):
        sr = sp.SR
        seconds = 6.0
        mix = np.zeros((int(seconds * sr), 2), np.float32)
        stems = {"saw": mix.copy(), "square": mix.copy()}
        notes, kinds = [], []
        for i, p in enumerate([64, 67, 69, 71]):
            a = sp._additive(p, 1.2, kind="saw")
            i0 = int(i * 1.4 * sr)
            mix[i0:i0 + len(a)] += a[:len(mix) - i0]
            stems["saw"][i0:i0 + len(a)] += a[:len(mix) - i0]
            notes.append(sp.SynthNote(i * 1.4, i * 1.4 + 1.2, p, 100, cluster=0))
            kinds.append("saw")
        for i, p in enumerate([48, 52, 55, 48, 52, 55, 48, 52]):
            a = sp._additive(p, 0.35, kind="square")
            i0 = int((1.0 + i * 0.55) * sr)
            mix[i0:i0 + len(a)] += a[:len(mix) - i0]
            stems["square"][i0:i0 + len(a)] += a[:len(mix) - i0]
            notes.append(sp.SynthNote(1.0 + i * 0.55, 1.0 + i * 0.55 + 0.35, p, 90, cluster=1))
            kinds.append("square")
        timbres = {0: sp.Timbre(0, "Saw", "#fff", note_ids=[i for i, k in enumerate(kinds) if k == "saw"]),
                   1: sp.Timbre(1, "Square", "#fff", note_ids=[i for i, k in enumerate(kinds) if k == "square"])}
        layers, residual = sp.split_by_timbre(mix, notes, timbres, sr=sr)
        for cid, kind in ((0, "saw"), (1, "square")):
            m = sp.metrics(layers[cid], stems[kind], sr)
            self.assertGreater(m["si_sdr_db"], 3.0, (kind, m))
            self.assertLess(m["shape_db"], 8.0, (kind, m))
        null_db = 20 * np.log10((np.sqrt(np.mean(residual ** 2)) + 1e-12) /
                                (np.sqrt(np.mean(mix ** 2)) + 1e-12))
        self.assertLess(null_db, -15.0)

    def test_sfz_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sr = sp.SR
            audio = _sine([(0.0, 0.5, 60)], seconds=0.5, sr=sr)
            timbres = {0: sp.Timbre(0, "Lead 1", "#fff", note_ids=[0], zones=[
                sp.Zone(60, 100, audio, sr, loop=(1000, 3000)),
                sp.Zone(64, 100, audio, sr, loop=None),
            ])}
            manifest = sp.export_sfz(timbres, root, name="test")
            text = (root / "Lead_1.sfz").read_text(encoding="utf-8")
            self.assertEqual(text.count("<region>"), 2)
            self.assertIn("pitch_keycenter=60", text)
            self.assertIn("loop_mode=loop_continuous", text)
            self.assertEqual(len(manifest["timbres"][0]["zones"]), 2)
            self.assertTrue((root / "samples" / manifest["timbres"][0]["zones"][0]["sample"]).exists())


if __name__ == "__main__":
    unittest.main()
