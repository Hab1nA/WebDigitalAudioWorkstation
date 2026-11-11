"""Adding a song from the library page: files are checked and decoded at upload (drumscribe.ingest)."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf

from drumscribe.core import ingest

HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def tone(seconds: float, sr: int = 44100, channels: int = 2, amp: float = 0.3) -> np.ndarray:
    t = np.arange(int(seconds * sr)) / sr
    y = amp * np.sin(2 * np.pi * 220 * t) * (1 + 0.5 * np.sin(2 * np.pi * 2 * t))
    return np.repeat(y[:, None], channels, axis=1) if channels > 1 else y


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg / ffprobe")
class NewSongTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.work = self.tmp / "work"
        self.patch = mock.patch.object(ingest.paths, "WORK", self.work)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        shutil.rmtree(self.tmp)

    def file(self, name: str, y: np.ndarray, sr: int = 44100) -> Path:
        p = self.tmp / name
        sf.write(p, y, sr)
        return p

    def encode(self, src: Path, name: str, *args: str) -> Path:
        out = self.tmp / name
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(src), *args, str(out)], check=True)
        return out

    def test_wav_becomes_source_flac_with_song_json(self):
        song = ingest.new_song(self.file("a.wav", tone(8)), "My Song.wav")
        d = self.work / song["id"]
        self.assertTrue(song["id"].startswith("My Song-"))
        info = sf.info(d / ingest.SOURCE)
        self.assertEqual((info.samplerate, info.channels), (44100, 2))
        self.assertAlmostEqual(info.duration, 8, places=2)
        self.assertEqual(json.loads((d / ingest.SONG_JSON).read_text())["original_name"], "My Song.wav")
        self.assertEqual((d / "title.txt").read_text().strip(), "My Song")
        self.assertFalse((self.work / "_incoming" / song["id"]).exists())

    def test_formats_the_pipeline_could_not_read(self):
        wav = self.file("a.wav", tone(8))
        for name, args in [("a.m4a", ["-c:a", "aac"]), ("a.aiff", []), ("a.mp3", [])]:
            song = ingest.new_song(self.encode(wav, name, *args), name)
            info = sf.info(self.work / song["id"] / ingest.SOURCE)
            self.assertEqual((info.samplerate, info.channels), (44100, 2), name)
            self.assertAlmostEqual(info.duration, 8, delta=0.1, msg=name)

    def test_mono_and_other_rates(self):
        song = ingest.new_song(self.file("m.wav", tone(6, sr=96000, channels=1), sr=96000), "m.wav")
        info = sf.info(self.work / song["id"] / ingest.SOURCE)
        self.assertEqual((info.samplerate, info.channels), (44100, 2))
        self.assertEqual(song["source"]["sample_rate"], 96000)

    def test_same_file_name_twice_gives_two_songs(self):
        a = ingest.new_song(self.file("x.wav", tone(6)), "01.wav")
        b = ingest.new_song(self.file("y.wav", tone(6)), "01.wav")
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual(len(list(self.work.iterdir())), 3)  # two songs + _incoming

    def test_refused_files_leave_nothing_behind(self):
        bad = self.tmp / "bad.mp3"
        bad.write_bytes(np.random.default_rng(0).integers(0, 256, 200_000, dtype=np.uint8).tobytes())
        tiny = self.tmp / "tiny.m4a"
        tiny.write_bytes(b"hello")
        cases = {"损坏": bad, "读不出": tiny, "太短": self.file("s.wav", tone(2)),
                 "静音": self.file("z.wav", np.zeros((44100 * 10, 2)))}
        for msg, path in cases.items():  # random bytes named .mp3 pass ffprobe, then fail to decode
            with self.assertRaises(ingest.IngestError) as cm:
                ingest.new_song(path, path.name)
            self.assertIn(msg, str(cm.exception))
        songs = [d for d in self.work.iterdir() if not d.name.startswith("_")] if self.work.exists() else []
        self.assertEqual(songs, [])
        self.assertEqual(list((self.work / "_incoming").iterdir()) if (self.work / "_incoming").exists() else [], [])

    def test_too_long(self):
        with mock.patch.object(ingest, "MAX_MINUTES", 0.1):
            with self.assertRaises(ingest.IngestError) as cm:
                ingest.new_song(self.file("l.wav", tone(10)), "l.wav")
        self.assertIn("太长", str(cm.exception))

    def test_low_disk_space(self):
        with mock.patch.object(ingest, "MIN_FREE_GB", 10**9):
            with self.assertRaises(ingest.IngestError) as cm:
                ingest.new_song(self.file("d.wav", tone(6)), "d.wav")
        self.assertIn("磁盘空间不足", str(cm.exception))

    def test_cover_art_is_ignored(self):
        wav = self.file("a.wav", tone(6))
        png = self.tmp / "cover.png"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=64x64",
                        "-frames:v", "1", str(png)], check=True)
        mp3 = self.tmp / "art.mp3"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(wav), "-i", str(png), "-map", "0:a",
                        "-map", "1:v", "-c:v", "copy", "-disposition:v", "attached_pic", str(mp3)], check=True)
        song = ingest.new_song(mp3, "art.mp3")
        self.assertAlmostEqual(sf.info(self.work / song["id"] / ingest.SOURCE).duration, 6, delta=0.1)


class SlugTest(unittest.TestCase):
    def test_slug(self):
        self.assertEqual(ingest.slug("weird #name ?%&+ 50%_(live)"), "weird name &+ 50 _(live)")
        self.assertEqual(ingest.slug("_hidden"), "hidden")
        self.assertEqual(ingest.slug("..//"), "song")
        self.assertEqual(ingest.slug("「ねえ、言っちゃうよ。」"), "「ねえ、言っちゃうよ。」")
        self.assertLessEqual(len(ingest.slug("x" * 300)), 60)


if __name__ == "__main__":
    unittest.main()
