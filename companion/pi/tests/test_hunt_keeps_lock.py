"""A control-channel hunt must not drop a system the listening decoder is synced to just because the sweep's
dongle didn't see it as steady. Bench Pi, 17 Dec 2026: synced and busy on 172.8025, the VHF sweep saw only an
unlisted 160.0000 (+19 dB), and the hunt moved listening onto 160.0000. No radio is touched.
    python3 -m unittest companion/pi/tests/test_hunt_keeps_lock.py
"""
from __future__ import annotations

import importlib.util
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))


def load_bridge():
    argv, sys.argv = sys.argv, ["bridge"]
    try:
        spec = importlib.util.spec_from_file_location("wavelens_bridge_for_hunt_lock_test", os.path.join(HERE, "..", "wavelens_bridge.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.argv = argv


class HuntKeepsLock(unittest.TestCase):
    def setUp(self):
        b = self.b = load_bridge()
        self.tries = []
        b.RR = None
        b.sweep_covers = lambda lo, hi: True                                 # every band swept: nothing to probe
        b.sweep_steady = lambda lo, hi, now: ([(160.0, 19.0)], 8) if lo == 150.8 else ([], 8)
        b.listen_status = lambda *a, **k: None
        b.trunk_try = lambda tries, what: self.tries.extend(tries)
        b.free_dongle = lambda *a, **k: None
        b.TRUNK.pop("cats", None)
        b.LISTEN.update({"proc": object(), "mode": "trunk", "mhz": 172.8025, "detected": "P25",
                         "call_at": time.time(), "dev": ""})

    def test_synced_system_stays_first(self):
        self.b.cc_hunt([])
        self.assertTrue(self.tries, "the hunt tried nothing")
        self.assertAlmostEqual(self.tries[0][0], 172.8025, places=4)

    def test_without_sync_the_sweep_decides(self):
        self.b.LISTEN["detected"] = ""
        self.b.LISTEN["call_at"] = 0.0
        self.b.cc_hunt([])
        self.assertTrue(self.tries)
        self.assertAlmostEqual(self.tries[0][0], 160.0, places=4)


if __name__ == "__main__":
    unittest.main()
