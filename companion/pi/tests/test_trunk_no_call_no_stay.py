"""No call, no stay. A trunked "lock" is only a decoder sync; what proves a system is a call on it.
Bench, 18 Dec 2026: an unlisted, steady 160.0050 MHz carrier (+12 dB) synced once, was reported as locked and
saved as the control channel that worked, and held the scanner for 45 minutes without a call, while the system
that had been carrying calls (864.0000, +15 dB) was never tried because it was under the +18 dB rotation floor.
No radio is touched.
    python3 -m unittest companion/pi/tests/test_trunk_no_call_no_stay.py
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
        spec = importlib.util.spec_from_file_location("wavelens_bridge_for_no_call_test", os.path.join(HERE, "..", "wavelens_bridge.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.argv = argv


class Proc:
    ctrl_at = 0.0
    enc_cmds = 0


class NoCallNoStay(unittest.TestCase):
    def setUp(self):
        b = self.b = load_bridge()
        self.now = time.time()
        self.tuned, self.said, self.stopped, self.forgot, self.saved = [], [], [], [], []
        b.RR = None
        b.listen_status = lambda msg, *a, **k: self.said.append(msg)
        b.listen_stop = lambda why, *a, **k: self.stopped.append(why)
        b.trunk_prep = lambda mhz, mode: None
        b.follow_next = lambda now: False
        b.trunk_resume = lambda: False
        b.cc_save = lambda mhz, mode, system: self.saved.append(mhz)
        real_forget = b.cc_forget
        b.cc_load = lambda: None

        def forget(mhz):
            self.forgot.append(mhz)
            real_forget(mhz)
        b.cc_forget = forget

        def start(mhz, mode, sq, tol=0.05):
            self.tuned.append(mhz)
            b.LISTEN["mhz"], b.LISTEN["mode"] = mhz, mode
        b.listen_start = start
        b.HUNT.update({"on": False})
        for k in ("hold", "cats", "called", "silent"):
            b.TRUNK.pop(k, None)
        b.TRUNK["sys_avoid"] = set()
        self.proc = Proc()
        b.LISTEN.update({"follow": True, "follow_until": self.now + 600, "proc": self.proc, "mode": "trunk",
                         "mhz": 160.005, "detected": "P25p1", "call": "", "sq": 0, "req": (160.005, "trunk", 0),
                         "chan_at": self.now - 50, "locked_at": self.now - 50, "call_at": self.now - 50,
                         "tuned_at": self.now - 50, "last_audio": 0.0})
        self.rank([(864.0, 15.0), (160.005, 12.0)])

    def rank(self, found):
        self.b.TRUNK["ranked"] = [{"mhz": m, "lvl": l, "modes": ["trunk", "trunkq"], "failed_at": 0.0, "ok": False,
                                   "name": "", "public": True} for m, l in found]
        self.b.TRUNK["ranked_at"] = self.now

    def test_silent_lock_goes_to_the_weaker_system(self):
        self.b._follow_tick(self.now)
        self.assertEqual(self.tuned, [864.0])                       # under the +18 dB floor, and still the better bet
        self.assertIn(160.005, self.forgot)                         # not the control channel to come back to
        self.assertGreater(self.b.trunk_silent_at(160.005), 0.0)    # no calls, no control traffic: hunts skip it too

    def test_before_the_time_is_up_it_waits(self):
        self.b.LISTEN.update({"chan_at": self.now - 10, "locked_at": self.now - 10, "call_at": self.now - 10})
        self.b._follow_tick(self.now)
        self.assertEqual(self.tuned, [])
        self.assertEqual(self.stopped, [])

    def test_silent_lock_with_nowhere_to_go_is_dropped(self):
        self.rank([(160.005, 12.0)])
        self.b._follow_tick(self.now)
        self.assertEqual(self.tuned, [])
        self.assertTrue(self.stopped, "a bare sync with no calls and no control traffic kept the dongle")

    def test_quiet_real_control_channel_alone_is_kept(self):
        self.rank([(160.005, 12.0)])
        self.proc.ctrl_at = self.now - 1                            # TSBKs are being decoded
        self.b._follow_tick(self.now)
        self.assertEqual(self.stopped, [])
        self.assertEqual(self.b.trunk_silent_at(160.005), 0.0)
        self.assertTrue(any("staying" in m for m in self.said))

    def test_quiet_real_control_channel_still_gives_way(self):
        self.proc.ctrl_at = self.now - 1
        self.b._follow_tick(self.now)
        self.assertEqual(self.tuned, [864.0])
        self.assertEqual(self.b.trunk_silent_at(160.005), 0.0)      # a real system: the next hunt may try it again

    def test_a_system_that_has_carried_a_call_is_not_judged_this_way(self):
        self.b.trunk_mark_called(160.005, "trunk", self.now - 40)
        self.assertEqual(self.saved, [160.005])                     # the first call is what saves it
        self.b._follow_tick(self.now)
        self.assertEqual(self.tuned, [])                            # 864.0 is under the floor: stays, as before
        self.assertEqual(self.stopped, [])
        self.assertTrue(any("only system nearby" in m for m in self.said))

    def test_hold_is_respected(self):
        self.b.TRUNK["hold"] = True
        self.b._follow_tick(self.now)
        self.assertEqual(self.tuned, [])
        self.assertEqual(self.stopped, [])

    def test_hunt_passes_over_a_silent_carrier(self):
        b = self.b
        tries = []
        b.sweep_covers = lambda lo, hi: True
        b.sweep_steady = lambda lo, hi, now: ([(864.0, 15.0)], 8) if lo == 851.0 else ([(160.005, 19.0)], 8) if lo == 150.8 else ([], 8)
        b.trunk_try = lambda t, what: tries.extend(t)
        b.free_dongle = lambda *a, **k: None
        b.LISTEN.update({"proc": None, "detected": ""})
        b.TRUNK.setdefault("silent", {})[b.trunk_key(160.005)] = time.time()
        b.cc_hunt([])
        self.assertTrue(tries)
        self.assertTrue(all(abs(m - 160.005) > 0.01 for m, _ in tries), tries)
        self.assertTrue(any(abs(r["mhz"] - 160.005) < 0.01 for r in b.TRUNK["ranked"]))   # still listed for the app


if __name__ == "__main__":
    unittest.main()


class TypeTwoAndMptCallsCount(NoCallNoStay):
    """Type II and MPT 1327 run through serve_smartnet, which never marked a call: Follow left a busy system
    after 30 s, and "no call, no stay" passed it over for ten minutes. Made-up frequencies and talkgroups."""

    def follow_on(self, mode):
        self.b.LISTEN.update({"mode": mode, "mhz": 160.005, "detected": "MPT" if mode == "trunkp" else "MOTO",
                              "req": (160.005, mode, 0), "call_at": 0.0})

    def test_a_grant_keeps_follow_on_a_busy_system(self):
        for mode in ("trunkm", "trunkp"):
            with self.subTest(mode=mode):
                self.b.TRUNK.pop("called", None)
                self.tuned.clear()
                self.follow_on(mode)
                self.b.smartnet_busy(160.005, self.now - 5)
                self.b._follow_tick(self.now)
                self.assertEqual(self.tuned, [])
                self.assertEqual(self.stopped, [])
                self.assertTrue(self.b.trunk_called(160.005))

    def test_without_a_grant_it_still_moves_on(self):
        self.follow_on("trunkm")
        self.b._follow_tick(self.now)
        self.assertEqual(self.tuned, [864.0])

    def test_serve_smartnet_marks_the_grant(self):
        b = self.b
        grant = os.pipe()
        os.write(grant[1], b'{"ev": "grant", "tg": 1234, "mhz": 451.5}\n')
        os.close(grant[1])
        done = os.pipe()
        os.close(done[1])
        silent = os.pipe()
        os.close(silent[1])
        outs = [os.fdopen(grant[0], "rb"), os.fdopen(done[0], "rb")]

        class Fake:
            def __init__(self, out=None):
                self.stdout = out

        def start_tool(cmd, gen, **kw):
            return Fake(os.fdopen(os.dup(silent[0]), "rb")) if "-s 16000" in cmd else Fake()
        b.start_tool = start_tool
        b.stop_tools = lambda procs: None
        b.locked_out = lambda mhz: False
        b.log_line = lambda text: None
        real_popen = b.subprocess.Popen
        b.subprocess.Popen = lambda *a, **k: Fake(outs.pop(0))
        try:
            b.LISTEN.update({"gen": 7, "until": time.time() + 60, "follow": False, "mode": "trunkm", "call_at": 0.0,
                             "dev": "", "ppm": 0, "gain": 30})
            start = time.time()
            b.serve_smartnet(160.005, 0, 7)
        finally:
            b.subprocess.Popen = real_popen
            os.close(silent[0])
        self.assertGreaterEqual(b.LISTEN["call_at"], start)
        self.assertTrue(b.trunk_called(160.005))
