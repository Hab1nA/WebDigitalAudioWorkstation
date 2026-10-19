import unittest

import numpy as np

from drumscribe.ui.server import PEAKS_PER_SEC, waveform_peaks


class WaveformPeaksTests(unittest.TestCase):
    def test_peaks_stay_on_time_at_any_sample_rate(self):
        # 44.1 kHz is not a whole number of samples per peak (220.5): a click at 60 s must still land at frame 60 * 200
        for sr in (44100, 48000, 22050):
            y = np.zeros(sr * 62, np.float32)
            y[sr * 60] = 1.0
            pk = waveform_peaks(y, sr)
            self.assertEqual(len(pk), 62 * PEAKS_PER_SEC)
            self.assertEqual(int(np.argmax(pk[:, 1])), 60 * PEAKS_PER_SEC, sr)
