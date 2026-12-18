"""A control channel the hunt finds is followed on the licensed frequency, not on the sweep bin's 2.5 kHz grid
(a carrier licensed at 166.8375 MHz was shown and tuned as 166.8400).
    python3 -m unittest companion/pi/tests/test_cc_licensed_centre.py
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
        spec = importlib.util.spec_from_file_location("wavelens_bridge_for_lic_centre", os.path.join(HERE, "..", "wavelens_bridge.py"))
        mod = importlib.util.module_from_spec(spec)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            spec.loader.exec_module(mod)
        return mod
    finally:
        sys.argv = argv


class LicensedCentre(unittest.TestCase):
    def setUp(self):
        self.b = load_bridge()

    def with_licence(self, centre):
        def label(mhz, tol_khz):
            if centre is None or abs(centre - mhz) > tol_khz / 1000.0:
                return None
            return ("Example Utility · base / repeater (regional)", "UNKNOWN", "POSSIBLE", {"lic_mhz": f"{centre:.5f}"})
        self.b.licensed_label = label

    def test_sweep_reading_moves_to_the_licensed_channel(self):
        self.with_licence(166.8375)
        self.assertEqual(self.b.licensed_centre(166.84), 166.8375)

    def test_nothing_licensed_nearby_keeps_the_reading(self):
        self.with_licence(None)
        self.assertIsNone(self.b.licensed_centre(166.84))

    def test_a_licence_a_channel_away_is_not_taken(self):
        self.with_licence(166.8250)        # 15 kHz off: another channel, not this carrier
        self.assertIsNone(self.b.licensed_centre(166.84))

    def test_a_label_without_a_centre_is_ignored(self):
        self.b.licensed_label = lambda mhz, tol_khz: ("Somebody", "UNKNOWN", "POSSIBLE", {})
        self.assertIsNone(self.b.licensed_centre(166.84))


if __name__ == "__main__":
    unittest.main()
