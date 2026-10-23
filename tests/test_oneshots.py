import unittest

import numpy as np

from drumscribe.parts.drums import oneshots as osh


def _hit(n, at, decay=0.05, amp=0.5, seed=0):
    rng = np.random.default_rng(seed)
    y = np.zeros(n, np.float32)
    k = np.arange(n - at)
    y[at:] = amp * rng.standard_normal(n - at) * np.exp(-k / (decay * osh.SR))
    return y


class OneshotsTest(unittest.TestCase):
    def test_refine_onset_finds_attack(self):
        n = osh.SR
        y = _hit(n, int(0.512 * osh.SR))
        env = osh._envelope(y)
        self.assertAlmostEqual(osh.refine_onset(env, 0.50), 0.512, delta=0.002)

    def test_envelope_does_not_drift(self):
        # 1 ms frames at 44.1 kHz are 44.1 samples; a 44-sample hop put a hit at 60 s 0.14 s late
        y = np.zeros(70 * osh.SR, np.float32)
        y[int(60.0 * osh.SR): int(60.0 * osh.SR) + 20] = 1.0
        self.assertEqual(int(np.argmax(osh._envelope(y))), 60000)

    def test_layers_by_count(self):
        cs = [osh.Cand(i, "kick", 0.0, float(i), 1.0, -40, -30, 0, False) for i in range(30)]
        self.assertEqual(len(osh.layers(cs)), 3)
        self.assertEqual(len(osh.layers(cs[:12])), 2)
        self.assertEqual(len(osh.layers(cs[:5])), 1)
        lay = osh.layers(cs)
        self.assertEqual(lay[0][0], -np.inf)
        self.assertEqual(lay[-1][1], np.inf)

    def test_render_places_and_scales(self):
        seg = np.zeros((2, 400), np.float32)
        seg[:, int(osh.PRE * osh.SR)] = 1.0
        kit = {"kick": [osh.Layer(-np.inf, np.inf, -6.0, seg, {})]}
        out = osh.render(kit, [(0.5, "kick", 0.0)], osh.SR)
        i = int(np.argmax(np.abs(out[0])))
        self.assertEqual(i, int(round(0.5 * osh.SR)))
        self.assertAlmostEqual(float(out[0, i]), 10 ** (6 / 20), places=4)

    def test_candidates_prefer_room_after(self):
        n = 3 * osh.SR
        t = [0.5, 0.62, 2.0]  # the first hit has the next one 120 ms later; the last one rings out
        y = sum(_hit(n, int(x * osh.SR), seed=i) for i, x in enumerate(t))
        st = np.stack([y, y])
        stems = {s: (st if s == "kick" else np.zeros_like(st)) for s in osh.STEMS}
        audio = osh.Audio(st, stems)
        for s, v in stems.items():
            audio.mono[s] = v.mean(0)
            audio.env[s] = osh._envelope(audio.mono[s])
        cands = osh.candidates(audio, [(x, "kick") for x in t])["kick"]
        best = min(cands, key=lambda c: c.iso)
        self.assertAlmostEqual(best.t, 2.0, delta=0.01)


if __name__ == "__main__":
    unittest.main()
