"""The control-channel hunt leaves alone a steady carrier that RadioReference lists as an analog conventional
channel (a Queensland police repeater, say): it is a channel to listen to, not a P25/DMR control channel.
    python3 -m unittest companion/pi/tests/test_cc_analog.py
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))


def load_bridge():
    argv, sys.argv = sys.argv, ["bridge"]
    try:
        spec = importlib.util.spec_from_file_location("wavelens_bridge_for_cc_analog", os.path.join(HERE, "..", "wavelens_bridge.py"))
        mod = importlib.util.module_from_spec(spec)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            spec.loader.exec_module(mod)
        return mod
    finally:
        sys.argv = argv


class FakeRR:
    """lookup() as the overlay gives it: [(distance, side, row)] near mhz."""
    def __init__(self, rows):
        self.rows = rows                     # [(mhz, row)]

    def lookup(self, mhz, tol_khz):
        half = tol_khz / 1000.0
        return [(abs(f - mhz), "out", r) for f, r in self.rows if abs(f - mhz) <= half]


class HuntSkipsAnalog(unittest.TestCase):
    def setUp(self):
        self.b = load_bridge()
        self.b.TRUNK.pop("analog_told", None)

    def test_listed_analog_repeater_is_dropped_even_a_few_khz_off(self):
        self.b.RR = FakeRR([(469.825, {"Mode": "FMN", "Description": "Neutral analog repeater"}),
                            (469.000, {"Mode": "P25", "Description": "Neutral digital channel"})])
        with contextlib.redirect_stderr(io.StringIO()) as err:
            kept = self.b.cc_drop_analog([(469.8188, 24.0), (469.0, 30.0), (166.84, 22.0)])
        self.assertEqual([m for m, _ in kept], [469.0, 166.84])
        self.assertIn("listed analog channel", err.getvalue())

    def test_trunked_site_rows_are_not_treated_as_analog(self):
        self.b.RR = FakeRR([(419.725, {"Mode": "FM", "_site": True, "Description": "Neutral site"})])
        with contextlib.redirect_stderr(io.StringIO()):
            kept = self.b.cc_drop_analog([(419.725, 30.0)])
        self.assertEqual(kept, [(419.725, 30.0)])

    def test_no_overlay_keeps_everything(self):
        self.b.RR = None
        self.assertEqual(self.b.cc_drop_analog([(469.8, 20.0)]), [(469.8, 20.0)])


if __name__ == "__main__":
    unittest.main()
