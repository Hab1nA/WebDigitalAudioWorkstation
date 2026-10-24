"""core/device.py: DRUMSCRIBE_DEVICE and what each kind of model runs on."""

import contextlib
import io
import os
import unittest
from types import SimpleNamespace
from unittest import mock

import torch

from drumscribe.core import device as dv


def _env(value):
    env = {k: v for k, v in os.environ.items() if k != "DRUMSCRIBE_DEVICE"}
    if value is not None:
        env["DRUMSCRIBE_DEVICE"] = value
    return mock.patch.dict(os.environ, env, clear=True)


class DeviceTest(unittest.TestCase):
    def pick(self, value, cuda=False, mps=False):
        with _env(value), mock.patch.object(torch.cuda, "is_available", return_value=cuda), \
                mock.patch.object(torch.backends.mps, "is_available", return_value=mps), \
                contextlib.redirect_stderr(io.StringIO()):
            return dv.device(), dv.light_device()

    def test_auto(self):
        self.assertEqual(self.pick(None, mps=True), ("mps", "cpu"))  # Apple Silicon: as before
        self.assertEqual(self.pick(None, cuda=True), ("cuda", "cuda"))
        self.assertEqual(self.pick(None), ("cpu", "cpu"))
        self.assertEqual(self.pick("bogus", mps=True), ("mps", "cpu"))

    def test_override(self):
        self.assertEqual(self.pick("cpu", mps=True), ("cpu", "cpu"))
        self.assertEqual(self.pick("CPU", cuda=True), ("cpu", "cpu"))
        self.assertEqual(self.pick("mps", mps=True), ("mps", "cpu"))
        self.assertEqual(self.pick("cuda", mps=True), ("cpu", "cpu"))  # not available: CPU

    def test_separator(self):
        sep = SimpleNamespace(torch_device=torch.device("mps"), torch_device_mps=torch.device("mps"),
                              onnx_execution_provider=["CoreMLExecutionProvider"])
        with mock.patch.object(dv, "device", return_value="mps"):
            dv.apply_to_separator(sep)
        self.assertEqual(sep.onnx_execution_provider, ["CoreMLExecutionProvider"])  # its own choice is left alone
        with mock.patch.object(dv, "device", return_value="cpu"):
            dv.apply_to_separator(sep)
        self.assertEqual((sep.torch_device.type, sep.torch_device_mps, sep.onnx_execution_provider),
                         ("cpu", None, ["CPUExecutionProvider"]))


if __name__ == "__main__":
    unittest.main()
