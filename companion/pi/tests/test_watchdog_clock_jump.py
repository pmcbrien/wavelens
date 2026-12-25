"""The hang watchdog times a radio tool's silence with the monotonic clock. A Pi with no clock battery
starts with an old time and jumps forward once it reaches a time server; timed by the wall clock, that jump
looked like minutes of silence, so a working rtl_power was killed and its dongle's USB port reset.
A stand-in tool prints a line every 0.5 s, as rtl_power does once a sweep; no radio is touched.
    python3 -m unittest companion/pi/tests/test_watchdog_clock_jump.py
"""
from __future__ import annotations

import sys
import time
import unittest
from unittest import mock

from test_listen_dongle_missing import load_bridge

TOOL = f"{sys.executable} -c \"import time\nfor i in range(4):\n print(i, flush=True)\n time.sleep(0.5)\""


class ClockJump(unittest.TestCase):
    def setUp(self):
        self.b = load_bridge()
        self.b.QUICK = None

    def test_a_forward_jump_is_not_a_hang(self):
        real, stalls, lines = time.time, [], []
        start = real()
        jumped = lambda: real() + (1200.0 if real() - start > 0.6 else 0.0)   # 20 minutes, between two lines
        with mock.patch.object(self.b.time, "time", side_effect=jumped):
            self.b.run_once(TOOL, lines.append, stall_s=2.0, on_stall=lambda: stalls.append(1))
        self.assertEqual(stalls, [])
        self.assertEqual(len(lines), 4)

    def test_real_silence_is_still_a_hang(self):
        stalls = []
        self.b.run_once(f"{sys.executable} -c \"import time; time.sleep(5)\"", lambda _l: None,
                        stall_s=0.4, on_stall=lambda: stalls.append(1))
        self.assertEqual(stalls, [1])


if __name__ == "__main__":
    unittest.main()
