"""Audio file telemetry and WAV slice export tests."""
from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from drumscribe.core import audio_metrics


class AudioMetricsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def _write(self, name: str, y: np.ndarray, sr: int = 44100, subtype: str = "PCM_16") -> Path:
        path = self.dir / name
        sf.write(str(path), y, sr, subtype=subtype)
        return path

    def _sine(self, seconds: float = 2.0, sr: int = 44100, freq: float = 440.0, amp: float = 0.5):
        t = np.arange(round(seconds * sr), dtype=np.float32) / sr
        return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)

    def test_stereo_tone_metrics(self):
        left = self._sine(amp=0.5)
        right = left * 0.5
        path = self._write("stereo.wav", np.stack([left, right], axis=1))
        m = audio_metrics.inspect_audio(path, segment_seconds=0.5)
        self.assertEqual(m["sample_rate"], 44100)
        self.assertEqual(m["channels"], 2)
        self.assertAlmostEqual(m["seconds"], 2.0, places=2)
        self.assertEqual(m["slice_seconds"], [0.0, 2.0])
        peak_db = 20 * math.log10(0.5)
        rms_db = 20 * math.log10(math.sqrt((0.5 ** 2 + 0.25 ** 2) / 4))
        self.assertAlmostEqual(m["peak_dbfs"], peak_db, places=1)
        self.assertAlmostEqual(m["rms_dbfs"], rms_db, places=1)
        self.assertAlmostEqual(m["crest_factor_db"], peak_db - rms_db, places=1)
        self.assertEqual(m["clipped_samples"], 0)
        self.assertAlmostEqual(m["active_span_seconds"][0], 0.0, places=2)
        self.assertAlmostEqual(m["active_span_seconds"][1], 2.0, places=1)
        stereo = m["stereo"]
        self.assertAlmostEqual(stereo["lr_balance_db"], 20 * math.log10(0.5), places=1)
        self.assertAlmostEqual(stereo["phase_correlation"], 1.0, places=3)
        self.assertAlmostEqual(stereo["stereo_width"], 0.25, places=2)
        bands = m["spectrum_bands"]
        self.assertEqual(len(bands), 6)
        self.assertGreater(bands["low_mid_250_500hz"]["energy_pct"], 80.0)
        self.assertEqual(len(m["segments"]), 4)
        self.assertAlmostEqual(m["segments"][0]["start_s"], 0.0, places=2)
        self.assertAlmostEqual(m["segments"][0]["end_s"], 0.5, places=2)

    def test_mono_silent_and_clipped(self):
        mono = self._write("mono.wav", self._sine())
        m = audio_metrics.inspect_audio(mono)
        self.assertNotIn("stereo", m)
        self.assertEqual(m["channels"], 1)

        silent = self._write("silent.wav", np.zeros(4410, dtype=np.float32))
        s = audio_metrics.inspect_audio(silent)
        self.assertIsNone(s["peak_dbfs"])
        self.assertIsNone(s["rms_dbfs"])
        self.assertIsNone(s["crest_factor_db"])
        self.assertIsNone(s["active_span_seconds"])
        self.assertEqual(s["clipped_samples"], 0)

        loud = self._write("loud.wav", self._sine(amp=1.2), subtype="FLOAT")
        c = audio_metrics.inspect_audio(loud)
        self.assertGreater(c["clipped_samples"], 0)
        self.assertGreater(c["peak_dbfs"], 0.0)

    def test_slice_range_and_validation(self):
        path = self._write("tone.wav", self._sine(seconds=4.0))
        m = audio_metrics.inspect_audio(path, start_seconds=1.0, end_seconds=2.5, segment_seconds=0.5)
        self.assertAlmostEqual(m["seconds"], 1.5, places=2)
        self.assertEqual(m["frames"], round(1.5 * 44100))
        self.assertEqual(m["slice_seconds"], [1.0, 2.5])
        self.assertAlmostEqual(m["active_span_seconds"][0], 1.0, places=2)
        self.assertAlmostEqual(m["active_span_seconds"][1], 2.5, places=1)
        self.assertGreaterEqual(m["segments"][0]["start_s"], 1.0)

        capped = audio_metrics.inspect_audio(path, segment_seconds=0.5, max_segments=2)
        self.assertEqual(len(capped["segments"]), 2)
        no_segments = audio_metrics.inspect_audio(path, segment_seconds=0)
        self.assertEqual(no_segments["segments"], [])

        for kwargs in ({"start_seconds": -1}, {"start_seconds": 2, "end_seconds": 2},
                       {"start_seconds": 4.0, "end_seconds": 5.0}, {"start_seconds": True},
                       {"start_seconds": float("nan")}):
            with self.assertRaises(ValueError):
                audio_metrics.inspect_audio(path, **kwargs)

    def test_write_wav_slice(self):
        left = self._sine(seconds=4.0, amp=0.5)
        right = left * 0.25
        src = self._write("src.wav", np.stack([left, right], axis=1))
        dst = self.dir / "out" / "slice.wav"
        info = audio_metrics.write_wav_slice(src, dst, start_seconds=1.0, end_seconds=2.5)
        self.assertEqual(info, {"duration": 1.5, "sample_rate": 44100, "channels": 2, "frames": 66150})
        y, sr = sf.read(str(dst), always_2d=True)
        self.assertEqual(sr, 44100)
        self.assertEqual(y.shape, (66150, 2))
        self.assertTrue(np.all(np.abs(y[:, 0]) <= 0.51))
        self.assertEqual([p.name for p in dst.parent.iterdir()], ["slice.wav"])

        mono_src = self._write("mono_src.wav", self._sine())
        mono_dst = self.dir / "mono_slice.wav"
        mono_info = audio_metrics.write_wav_slice(mono_src, mono_dst, start_seconds=0.0, end_seconds=10.0)
        self.assertEqual(mono_info["channels"], 1)
        self.assertAlmostEqual(mono_info["duration"], 2.0, places=2)

        with self.assertRaises(ValueError):
            audio_metrics.write_wav_slice(src, dst, start_seconds=1.0, end_seconds=1.0)
        with self.assertRaises(ValueError):
            audio_metrics.write_wav_slice(self.dir / "missing.wav", dst)


if __name__ == "__main__":
    unittest.main()
