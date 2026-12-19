import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from drumscribe.parts.drums.events import Hit
from drumscribe.transcribe import drums_fine
from drumscribe.transcribe.drum_models import ONSET_CLASSES


class _FakeCtx:
    feature_names = ["id", "sub_snare_w0_rise", "sub_hh_w0_rise", "band_0_w0_rise",
                     "sub_crash_w0_rise", "sub_hh_gap"]

    def __init__(self, rows):
        self.rows = rows
        self.feature_names = list(_FakeCtx.feature_names)

    def features(self, times):
        return np.array([self.rows[round(float(t), 2)] for t in times], dtype=np.float32)


class _FakeModel:
    classes = ONSET_CLASSES
    feature_names = tuple(_FakeCtx.feature_names)
    thresholds = {c: 0.5 for c in ONSET_CLASSES}

    def __init__(self, probs_by_row):
        self._probs = probs_by_row

    def predict_proba(self, X):
        out = np.zeros((len(X), len(self.classes)), dtype=float)
        for i, row in enumerate(X):
            key = int(round(float(row[0])))
            for c, p in self._probs.get(key, {}).items():
                out[i, self.classes.index(c)] = p
        return out


class OnsetRefineTest(unittest.TestCase):
    def test_candidate_model_constraints_gates_and_offset(self):
        # group ids at times: 0.51 (group raw 0.50 + offset .01), 1.01, 2.01
        rows = {
            0.51: [0, 20.0, 2.0, 10.0, 0.0, 30.0],    # loud valid group, kick + hh_open + crash
            1.01: [1, -2.0, 15.0, 10.0, 0.0, 30.0],   # weak snare rise but hh attack -> kept
            2.01: [2, -3.0, -1.0, -2.0, -5.0, 30.0],  # no attack at all -> empty gate drop
            3.01: [3, -2.0, -2.0, 5.0, 30.0, 30.0],   # crash rescue: moderate p + strong crash rise
            4.01: [4, -2.0, 10.0, 5.0, 0.0, 3.0],     # hh_open rescue: sustained gap + moderate p
        }
        probs = {
            0: {"kick": 0.95, "hh_open": 0.95, "hh_closed": 0.8, "crash": 0.9},
            1: {"snare_ghost": 0.99},
            2: {"hh_closed": 0.95},
            3: {"crash": 0.30},
            4: {"hh_closed": 0.6, "hh_open": 0.15},
        }
        cand_hits = [
            Hit(0.50, "kick", 100, 0.8, None), Hit(0.50, "hihat", 90, 0.7, None),
            Hit(0.50, "cymbal", 80, 0.6, None),
            Hit(1.00, "snare", 80, 0.5, None),
            Hit(2.00, "hihat", 70, 0.4, None),
            Hit(3.00, "cymbal", 70, 0.4, None),
            Hit(4.00, "hihat", 70, 0.4, None),
        ]
        paths = {k: Path(f"{k}.wav") for k in ("kick", "snare", "toms", "hh", "ride", "crash")}
        with mock.patch("drumscribe.transcribe.drum_features.load_track_features",
                        return_value=_FakeCtx(rows)), \
             mock.patch("drumscribe.parts.drums.transcribe.pick_hits", return_value=cand_hits):
            out, rep = drums_fine.refine_hits_with_model(
                [], paths, Path("drums.wav"), model=_FakeModel(probs), act=np.zeros((4, 5)))
        self.assertEqual(rep["candidates"], 5)
        self.assertEqual(rep["empty_gate_drops"], 1)
        self.assertEqual(rep["ghost_gate_drops"], 0)
        # 0.50-group: one hi-hat state (hh_open probability higher), at most two hands incl crash
        by_key = {(round(h.time, 2), h.fine or h.inst) for h in out}
        self.assertIn((0.51, "kick"), by_key)
        self.assertIn((0.51, "hh_open"), by_key)
        self.assertIn((0.51, "crash"), by_key)
        self.assertNotIn((0.51, "hh_closed"), by_key)
        # weak-snare ghost with another attack present is kept; silent group dropped
        self.assertIn((1.01, "snare_ghost"), by_key)
        self.assertFalse(any(abs(h.time - 2.01) < 0.02 for h in out))
        # moderate crash probability rescued by a strong crash-substem attack rise
        self.assertIn((3.01, "crash"), by_key)
        # moderate open-hat probability rescued by small gap, replacing co-predicted closed hat
        self.assertIn((4.01, "hh_open"), by_key)
        self.assertNotIn((4.01, "hh_closed"), by_key)

    def test_context_disambiguation_swaps(self):
        times = [0.51, 1.01, 2.01, 3.01, 4.01, 5.01, 6.01]
        rows = {t: [i, 12.0, 12.0, 12.0, 0.0, 30.0] for i, t in enumerate(times)}
        probs = {
            0: {"crash": 0.9, "ride": 0.35},         # crash -> ride (ride below its threshold)
            1: {"crash": 0.9, "ride": 0.6},          # both active -> drop crash, keep ride
            2: {"tom_mid": 0.9, "tom_low": 0.22},    # tom_mid -> tom_low
            3: {"snare": 0.9, "snare_ghost": 0.45},  # snare -> snare_ghost
            4: {"crash": 0.9, "ride": 0.2},          # no plausible ride -> keep crash
            5: {"tom_mid": 0.9, "tom_low": 0.1},     # keep tom_mid
            6: {"snare": 0.9, "snare_ghost": 0.3},   # keep snare
        }
        cand_hits = [Hit(t - 0.01, "kick", 90, 0.8, None) for t in times]
        paths = {k: Path(f"{k}.wav") for k in ("kick", "snare", "toms", "hh", "ride", "crash")}
        with mock.patch("drumscribe.transcribe.drum_features.load_track_features",
                        return_value=_FakeCtx(rows)), \
             mock.patch("drumscribe.parts.drums.transcribe.pick_hits", return_value=cand_hits):
            out, _ = drums_fine.refine_hits_with_model(
                [], paths, Path("drums.wav"), model=_FakeModel(probs), act=np.zeros((8, 5)))
        by_key = {(round(h.time, 2), h.fine or h.inst) for h in out}
        self.assertIn((0.51, "ride"), by_key)
        self.assertNotIn((0.51, "crash"), by_key)
        self.assertIn((1.01, "ride"), by_key)
        self.assertNotIn((1.01, "crash"), by_key)
        self.assertIn((2.01, "tom_low"), by_key)
        self.assertNotIn((2.01, "tom_mid"), by_key)
        self.assertIn((3.01, "snare_ghost"), by_key)
        self.assertNotIn((3.01, "snare"), by_key)
        self.assertIn((4.01, "crash"), by_key)
        self.assertIn((5.01, "tom_mid"), by_key)
        self.assertIn((6.01, "snare"), by_key)

    def test_duplicate_hit_suppression(self):
        times = [0.51, 0.54, 0.57, 1.01, 1.04, 2.01]
        rows = {t: [i, 12.0, 12.0, 12.0, 0.0, 30.0] for i, t in enumerate(times)}
        probs = {
            0: {"snare": 0.9},
            1: {"snare": 0.6},  # 30 ms after 0.51, lower confidence -> suppressed
            2: {"snare": 0.8},  # 60 ms after 0.51 -> kept
            3: {"snare": 0.6},
            4: {"snare": 0.9},  # 30 ms after 1.01, higher confidence -> replaces it
            5: {"kick": 0.9},
        }
        cand_hits = [Hit(t - 0.01, "kick", 90, 0.8, None) for t in times]
        paths = {k: Path(f"{k}.wav") for k in ("kick", "snare", "toms", "hh", "ride", "crash")}
        with mock.patch("drumscribe.transcribe.drum_features.load_track_features",
                        return_value=_FakeCtx(rows)), \
             mock.patch("drumscribe.parts.drums.transcribe.pick_hits", return_value=cand_hits):
            out, rep = drums_fine.refine_hits_with_model(
                [], paths, Path("drums.wav"), model=_FakeModel(probs), act=np.zeros((7, 5)))
        by_key = {(round(h.time, 2), h.fine or h.inst) for h in out}
        self.assertIn((0.51, "snare"), by_key)
        self.assertNotIn((0.54, "snare"), by_key)
        self.assertIn((0.57, "snare"), by_key)
        self.assertNotIn((1.01, "snare"), by_key)
        self.assertIn((1.04, "snare"), by_key)
        self.assertIn((2.01, "kick"), by_key)
        self.assertEqual(rep["duplicate_suppressed"], 2)


if __name__ == "__main__":
    unittest.main()


class LabelFineEmptyHitsTest(unittest.TestCase):
    def test_empty_hits_still_runs_onset_model(self):
        fake_paths = {k: Path(f"{k}.wav") for k in ("kick", "snare", "toms", "hh", "ride", "crash")}
        fake_new = [Hit(1.0, "kick", 100, 0.9, None)]
        hits = []
        with mock.patch.object(drums_fine, "substem_paths", return_value=fake_paths), \
             mock.patch("drumscribe.transcribe.drum_models.DrumOnsetModel.load", return_value=object()), \
             mock.patch.object(drums_fine, "refine_hits_with_model",
                               return_value=(fake_new, {"counts": {"kick": 1}})) as refine:
            rep = drums_fine.label_fine(hits, Path("drums.wav"), None, Path("out"), use_mvsep=False)
        refine.assert_called_once()
        self.assertEqual(hits, fake_new)
        self.assertEqual(rep["labeled"], 1)
        self.assertEqual(rep["counts"], {"kick": 1})
