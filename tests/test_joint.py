import sys
import unittest
from pathlib import Path

import numpy as np
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments" / "oneshots"))
import joint  # noqa: E402

SR = joint.SR


def _model(onset, n, mode="hits"):
    rng = np.random.default_rng(0)
    h = (rng.standard_normal(4000) * np.exp(-np.arange(4000) / 400)).astype(np.float32)
    init = np.ones((len(onset), 1), np.float32)
    return joint.StemModel(np.zeros(n, np.float32), {"snare": h}, np.asarray(onset, float), init,
                           np.full(len(onset), 0.001), mode, learn_mask=False), h


class JointTest(unittest.TestCase):
    def test_render_places_sample_at_integer_position(self):
        n = 3 * SR
        at = 20000
        m, h = _model([(at / SR) + joint.osh.PRE], n)
        with torch.no_grad():
            x = m.render([0], n).numpy()[0]
        ref = m.waves().detach().numpy()[0][: len(h)]
        np.testing.assert_allclose(x[at: at + len(h)], ref, atol=1e-4)

    def test_late_fractional_position_survives(self):
        # 250 s into a song float32 has 1-sample spacing: a 0.4-sample offset must still move the render
        t = 250.0
        n = int(252 * SR)
        m, _ = _model([t], n)
        c0 = int(249 * SR)
        with torch.no_grad():
            x0 = m.render([c0], SR)
            m.u[:] = float(np.arctanh(0.4 / (0.001 * SR)))
            x1 = m.render([c0], SR)
        self.assertGreater(float(torch.linalg.norm(x1 - x0) / torch.linalg.norm(x0)), 0.05)

    def test_frozen_rows_do_not_move(self):
        n = 6 * SR
        onset = [1.0, 2.0, 3.0, 4.0]
        m, h = _model(onset, n)
        with torch.no_grad():
            m.Y = m.render([0], n)[0] * 1.5
        frozen = torch.tensor([True, False, True, False])
        joint.fit_full(m, [(0, n)], 3, [{"params": [m.u, m.s], "lr": 0.05}], joint.gain_prior_on(~frozen),
                       tile=6.0, phase=False, sub=1, frozen=[(m.u, frozen), (m.s, frozen)])
        self.assertTrue(torch.all(m.s[frozen] == 0) and torch.all(m.u[frozen] == 0))
        self.assertTrue(torch.all(m.s[~frozen] != 0))

    def test_whole_block_tiles(self):
        reg = [(0, int(8 * SR)), (int(24 * SR), int(32 * SR))]
        self.assertEqual(joint.tiles_of(reg, None, 8.0), reg)


if __name__ == "__main__":
    unittest.main()
