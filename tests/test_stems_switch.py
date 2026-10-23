"""A song whose stems were re-separated with another algorithm (steps.py): the drum part finds the new drum stem,
and per-hit feature caches computed from the old one are not reused."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from drumscribe.core import song, steps
from drumscribe.parts.drums import revision, samples
from drumscribe.parts.drums.events import Hit, Transcription

SR = 44100


def clicks(seconds: float, period: float, freq: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    y = rng.normal(0, 0.002, int(seconds * SR))
    for t in np.arange(0.5, seconds - 0.5, period):
        i = int(t * SR)
        n = np.arange(int(0.08 * SR))
        y[i:i + len(n)] += 0.5 * np.sin(2 * np.pi * freq * n / SR) * np.exp(-n / (0.02 * SR))
    return np.stack([y, y], 1)


class StemsSwitchTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        sf.write(self.dir / "source.flac", clicks(20, 0.25, 3000, 0), SR)
        self.times = [0.5 + 0.25 * k for k in range(70)]
        hits = [Hit(t, "hihat", 90, 0.8, "hh_closed") for t in self.times]
        self.write_stems("htdemucs_6s", 6000)
        Transcription(str(self.dir / "source.flac"), hits, self.times[::2], self.times[::8]).save(
            self.dir / "transcription.htdemucs_6s.json")
        (self.dir / "steps.json").write_text(json.dumps({"settings": {"drums": True}, "steps": {
            "beats": {"algo": "beat_this", "done": 1.0, "inputs": {}},
            "stems": {"algo": "htdemucs_6s", "done": 2.0, "inputs": {}},
            "drums": {"algo": "adtof", "done": 3.0, "inputs": {"stems": 2.0}}}}))

    def tearDown(self):
        shutil.rmtree(self.dir)

    def write_stems(self, tag: str, freq: float) -> None:
        sf.write(self.dir / f"drums.{tag}.wav", clicks(20, 0.25, freq, 1), SR)

    def test_teaching_uses_the_current_drum_stem(self):
        self.assertEqual(song.drum_stem(self.dir).name, "drums.htdemucs_6s.wav")
        for t in self.times[:6]:  # three taught samples per label: the song model trains on the drum stem
            revision.push(self.dir, {"op": "label", "t": t, "family": "hihat", "label": "hh_open" if t < 1.2 else "hh_closed", "teach": True})
        tr, info, _ = revision.apply(self.dir, Transcription.load(self.dir / "transcription.htdemucs_6s.json"))
        self.assertEqual(len(tr.hits), 70)
        cached = np.load(self.dir / "samples_cache.npz")
        self.assertTrue(str(cached["stem"]).startswith("drums.htdemucs_6s.wav:"))

    def test_cache_from_another_stem_is_not_reused(self):
        F_old = samples.features_at(self.dir, self.times[:10])
        # re-separated with the default algorithm: a different drum stem
        (self.dir / "drums.htdemucs_6s.wav").unlink()
        self.write_stems("BS-Roformer-SW", 1500)
        d = json.loads((self.dir / "steps.json").read_text())
        d["steps"]["stems"] = {"algo": "bs_roformer_sw", "done": 4.0, "inputs": {}}
        (self.dir / "steps.json").write_text(json.dumps(d))
        self.assertEqual(steps.stem_tag(self.dir), "BS-Roformer-SW")
        F_new = samples.features_at(self.dir, self.times[:10])
        self.assertFalse(np.allclose(F_old, F_new))
        self.assertTrue(str(np.load(self.dir / "samples_cache.npz")["stem"]).startswith("drums.BS-Roformer-SW.wav:"))


if __name__ == "__main__":
    unittest.main()
