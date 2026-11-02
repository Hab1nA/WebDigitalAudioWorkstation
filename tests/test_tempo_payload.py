"""A partial final drum bar must not cut a hole in the song's practice beat map."""
import copy
import unittest

from drumscribe.ui.data import _bars_with_subdivisions


class PracticeBeatMapTest(unittest.TestCase):
    def test_partial_drum_bar_keeps_every_tempo_beat_and_boundary(self):
        for meter in (3, 4, 5, 7):
            for remaining in range(1, meter):
                with self.subTest(meter=meter, drum_beats=remaining):
                    tempo = [{"start": i * meter, "end": (i + 1) * meter,
                              "beats": list(range(i * meter, (i + 1) * meter))}
                             for i in range(3)]
                    drums = [dict(tempo[0], subdivs=[4] * meter),
                             {"start": meter, "end": meter + remaining,
                              "beats": list(range(meter, meter + remaining)),
                              "subdivs": [3] * remaining}]
                    original = copy.deepcopy((tempo, drums))
                    bars = _bars_with_subdivisions(tempo, drums)
                    self.assertEqual([t for b in bars for t in b["beats"]], list(range(3 * meter)))
                    self.assertEqual([(b["start"], b["end"]) for b in bars],
                                     [(b["start"], b["end"]) for b in tempo])
                    self.assertEqual(bars[0]["subdivs"], [4] * meter)
                    self.assertEqual(bars[1]["subdivs"], [3] * remaining + [0] * (meter - remaining))
                    self.assertEqual(bars[2], tempo[2])
                    self.assertEqual((tempo, drums), original)

    def test_no_drums_and_pickup_keep_the_original_grid(self):
        bars = [{"start": -0.5, "end": 0, "beats": [-0.5]},
                {"start": 0, "end": 2, "beats": [0, 0.5, 1, 1.5]}]
        self.assertEqual(_bars_with_subdivisions(bars, []), bars)
        self.assertEqual(_bars_with_subdivisions([], []), [])
