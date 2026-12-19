import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from drumscribe.transcribe.drum_features import load_track_features
from drumscribe.transcribe.drum_models import (
    ONSET_CLASSES,
    DrumOnsetModel,
    constrain_active,
)


def _pulse(sr: int, t0: float, seconds: float, freq: float, amp: float = 0.5, decay: float = 25.0) -> np.ndarray:
    n = int(sr * (t0 + seconds) + 1)
    y = np.zeros(n, dtype=np.float32)
    i0 = int(t0 * sr)
    L = int(seconds * sr)
    tt = np.arange(L) / sr
    y[i0:i0 + L] += (amp * np.sin(2 * np.pi * freq * tt) * np.exp(-tt * decay)).astype(np.float32)
    return y


class DrumFeaturesTest(unittest.TestCase):
    def test_feature_contract_and_dominance(self):
        sr = 44100
        rng = np.random.default_rng(0)
        n = int(sr * 3.0)
        hh = np.zeros(n, np.float32)
        ride = np.zeros(n, np.float32)
        crash = np.zeros(n, np.float32)
        kick = np.zeros(n, np.float32)
        for t in (0.5, 1.0, 1.5, 2.0):
            i = int(t * sr)
            L = int(0.08 * sr)
            hh[i:i + L] += (0.2 * rng.standard_normal(L) * np.exp(-np.arange(L) / sr * 40)).astype(np.float32)
        i = int(1.0 * sr)
        ride[i:i + int(0.4 * sr)] += _pulse(sr, 0.0, 0.4, 320.0, 0.3, 5.0)[:min(int(0.4 * sr), n - i)]
        kp = _pulse(sr, 0.5, 0.2, 55.0, 0.8, 20.0)
        kick[:len(kp)] = kp[:n]
        full = kick + hh + ride + crash
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            wav = root / "drums.wav"
            sf.write(wav, full, sr)
            paths = {}
            for name, arr in (("kick", kick), ("hh", hh), ("ride", ride), ("crash", crash),
                              ("snare", np.zeros(n, np.float32)), ("toms", np.zeros(n, np.float32))):
                p = root / f"{name}.wav"
                sf.write(p, arr, sr)
                paths[name] = p
            ctx = load_track_features(wav, paths)
            self.assertEqual(len(ctx.feature_names), 563)
            X = ctx.features([0.5, 1.0, 1.5])
            self.assertEqual(X.shape, (3, len(ctx.feature_names)))
            self.assertTrue(np.isfinite(X).all())
            # per-substem + full spectral shape / timbre + sequence context features exist
            for name in ("spec_hh_b0_w0", "spec_hh_b0_w2", "tim_ride_cent_w0",
                         "tim_kick_flat_w2", "fulltim_cent_w0", "fulltim_flat_w2"):
                self.assertIn(name, ctx.feature_names)
            self.assertTrue(np.isfinite(X[:, ctx.feature_names.index("spec_hh_b0_w2")]).all())
            # substems sum to full: the common scale stays ~1 (no per-stem amplification)
            self.assertAlmostEqual(ctx.sub_scale, 1.0, delta=0.15)
            j = ctx.feature_names.index("fdom_hh_w0_level")
            self.assertGreater(X[0, j], X[1, j])  # hi-hat dominates at 0.5, ride at 1.0

    def test_missing_substems_fill_zeros(self):
        sr = 44100
        with tempfile.TemporaryDirectory() as d:
            wav = Path(d) / "drums.wav"
            sf.write(wav, _pulse(sr, 0.2, 0.2, 80.0)[:sr], sr)
            ctx = load_track_features(wav, {})
            X = ctx.features([0.2])
            self.assertEqual(X.shape, (1, len(ctx.feature_names)))
            self.assertTrue(np.isfinite(X).all())
            self.assertEqual(ctx.sub_available, [])


class OnsetModelTest(unittest.TestCase):
    def test_constrain_active_playability(self):
        p = {c: 0.0 for c in ONSET_CLASSES}
        p.update({"kick": 0.9, "hh_closed": 0.9, "hh_open": 0.7, "snare": 0.95,
                  "snare_ghost": 0.9, "crash": 0.6, "ride": 0.5})
        thr = {c: 0.5 for c in ONSET_CLASSES}
        active = constrain_active(p, thr)
        self.assertIn("kick", active)
        self.assertIn("snare", active)
        self.assertIn("hh_closed", active)
        self.assertNotIn("hh_open", active)
        self.assertNotIn("snare_ghost", active)
        self.assertLessEqual(len([c for c in active if c in
                                  {"snare", "cross_stick", "hh_closed", "ride", "crash",
                                   "tom_high", "tom_mid", "tom_low"}]), 2)

    def test_bundle_roundtrip(self):
        from sklearn.linear_model import LogisticRegression

        X = np.array([[0.0, 0.0], [1.0, 1.0], [0.2, 0.1], [0.9, 0.8]])
        y = np.array([0, 1, 0, 1])
        m = LogisticRegression().fit(X, y)
        model = DrumOnsetModel(classes=("kick", "snare"), models=[m, None],
                               thresholds={"kick": 0.5, "snare": 0.5}, feature_names=("a", "b"))
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.joblib"
            model.save(p)
            got = DrumOnsetModel.load(p)
            self.assertIsNotNone(got)
            P = got.predict_proba(X)
            self.assertEqual(P.shape, (4, 2))
            self.assertEqual(int(np.argmax(P[:, 0])), 1)

    def test_bundle_feature_masks(self):
        from sklearn.linear_model import LogisticRegression

        X = np.array([[0.0, 1.0, 0.0], [1.0, 0.0, 1.0], [0.1, 0.9, 0.1], [0.9, 0.1, 0.8]])
        y = np.array([1, 0, 1, 0])
        m = LogisticRegression().fit(X[:, [1]], y)
        model = DrumOnsetModel(classes=("kick", "snare"), models=[m, None],
                               thresholds={"kick": 0.5, "snare": 0.5},
                               feature_names=("a", "b", "c"), feature_masks={"kick": (1,)})
        P = model.predict_proba(X)
        self.assertEqual(P.shape, (4, 2))
        self.assertAlmostEqual(float(P[0, 0]), float(m.predict_proba(X[:1, [1]])[0, 1]), places=6)
        self.assertTrue(np.all(P[:, 1] == 0.0))
        # two class-specific masks round-trip through joblib (kick + snare)
        m2 = LogisticRegression().fit(X[:, [0]], 1 - y)
        both = DrumOnsetModel(classes=("kick", "snare"), models=[m, m2],
                              thresholds={"kick": 0.5, "snare": 0.5},
                              feature_names=("a", "b", "c"),
                              feature_masks={"kick": (1,), "snare": (0,)})
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.joblib"
            both.save(p)
            got = DrumOnsetModel.load(p)
            self.assertEqual(set(got.feature_masks or {}), {"kick", "snare"})
            Q = got.predict_proba(X)
            self.assertAlmostEqual(float(Q[0, 1]), float(m2.predict_proba(X[:1, [0]])[0, 1]), places=6)
            self.assertAlmostEqual(float(Q[0, 0]), float(m.predict_proba(X[:1, [1]])[0, 1]), places=6)


if __name__ == "__main__":
    unittest.main()
