"""core/audiofile.py: a song's audio as WAV, FLAC or AAC (.m4a, a slimmed library for a server)."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from drumscribe.core import audiofile

SR = 44100


def click_track(seconds=3.0) -> np.ndarray:
    """Stereo silence with a short burst at 1.000 s: where it lands after decoding shows any offset."""
    y = np.zeros((int(seconds * SR), 2), np.float32)
    n = int(1.0 * SR)
    y[n:n + 200] = np.sin(np.arange(200) * 2 * np.pi * 2000 / SR)[:, None] * 0.8
    return y


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class Formats(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        sf.write(self.dir / "a_(bass)_X.wav", click_track(), SR)
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.dir / "a_(bass)_X.wav"), "-c:a", "aac", "-b:a", "160k",
                        str(self.dir / "b_(guitar)_X.m4a")], check=True)
        sf.write(self.dir / "c.flac", click_track(), SR)

    def test_find_and_glob(self):
        self.assertEqual(audiofile.find(self.dir / "c"), self.dir / "c.flac")
        self.assertIsNone(audiofile.find(self.dir / "nope"))
        shutil.copy(self.dir / "c.flac", self.dir / "a_(bass)_X.m4a")  # two of a name: WAV first
        (self.dir / "._b_(guitar)_X.m4a").write_bytes(b"\0\5\x16\7")  # macOS' sidecar from a copy elsewhere
        names = [p.name for p in audiofile.glob(self.dir)]
        self.assertEqual(names, ["a_(bass)_X.wav", "b_(guitar)_X.m4a", "c.flac"])

    def test_m4a_lines_up_with_the_original(self):
        y, sr = audiofile.read(self.dir / "b_(guitar)_X.m4a")
        self.assertEqual((sr, y.shape[1]), (SR, 2))
        self.assertAlmostEqual(audiofile.duration(self.dir / "b_(guitar)_X.m4a"), 3.0, delta=0.03)
        onset = int(np.argmax(np.abs(y[:, 0]) > 0.2))
        self.assertLess(abs(onset - SR), 0.002 * SR)  # the encoder's priming is dropped: < 2 ms off
        self.assertEqual(audiofile.read(self.dir / "c.flac")[0].shape, click_track().shape)

    def test_stems_found_in_any_format(self):
        from drumscribe.core import song

        d = self.dir / "song"
        (d / "stems.BS-Roformer-SW").mkdir(parents=True)
        shutil.copy(self.dir / "b_(guitar)_X.m4a", d / "stems.BS-Roformer-SW" / "s_(guitar)_BS-Roformer-SW.m4a")
        shutil.copy(self.dir / "b_(guitar)_X.m4a", d / "drums.BS-Roformer-SW.m4a")
        shutil.copy(self.dir / "b_(guitar)_X.m4a", d / "source.m4a")
        src = song.audio_sources(d)
        self.assertEqual(sorted(src), ["drums", "guitar", "mix"])
        self.assertEqual(src["mix"].name, "source.m4a")
        self.assertAlmostEqual(song.audio_seconds(d), 3.0, delta=0.03)


if __name__ == "__main__":
    unittest.main()
