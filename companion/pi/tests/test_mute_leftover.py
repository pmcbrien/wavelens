"""A muted trunked call does not mute what is tuned next. Bench, 25 and 26 Dec 2026: with only police calls
chosen, Weather was pressed while a muted EMS call was on the air, and it stayed silent although rtl_fm was
playing it: the mute of the call was kept, and only the end of a trunked call ever cleared it.
The listener itself runs here, on fake tools; no radio is touched.
    python3 -m unittest companion/pi/tests/test_mute_leftover.py
"""
from __future__ import annotations

import importlib.util
import math
import os
import socket
import struct
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))

CC, WEATHER = 851.0125, 162.45
UNWANTED, WANTED = 100, 200


def load_bridge():
    argv, sys.argv = sys.argv, ["bridge"]
    try:
        spec = importlib.util.spec_from_file_location("wavelens_bridge_for_mute_test", os.path.join(HERE, "..", "wavelens_bridge.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.argv = argv


def tone(rate: int, seconds: float) -> bytes:
    return b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * 600 * i / rate))) for i in range(int(rate * seconds)))


class Paced:
    """stdout of rtl_fm: audio for as long as the tool runs, in real time."""
    def __init__(self, tool):
        self.tool = tool

    def read(self, n):
        if self.tool.done.wait(0.02):
            return b""
        return (tone(16000, 0.5) * 4)[:n]


class Tool:
    def __init__(self, cmd):
        self.cmd, self.done = cmd, threading.Event()
        self.args, self.err_tail, self.err_log = [], ["listening on port"], []
        self.call, self.call_at, self.sync, self.sync_at = "", 0.0, "", 0.0
        self.stdout = Paced(self)

    def poll(self):
        return 0 if self.done.is_set() else None


class MuteLeftover(unittest.TestCase):
    def setUp(self):
        b = self.b = load_bridge()
        self.tools = []

        def start_tool(cmd, gen, **kw):
            self.tools.append(Tool(cmd))
            return self.tools[-1]
        b.start_tool = start_tool
        b.stop_tools = lambda procs: [q.done.set() for q in procs]
        b.kill_strays = lambda: None
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as free:
            free.bind(("127.0.0.1", 0))
            b.DSD_UDP_PORT = free.getsockname()[1]
        b.op25_wanted = lambda mode: False
        b.listen_wait_dongle = lambda gen: True
        b.listen_status = lambda msg, *a, **k: None
        b.trunk_mark_called = lambda *a, **k: None
        b.RR = b.OWN = None
        b.TRUNK.update(cats=set(), tg_lock=0, tg_avoid={UNWANTED}, tg_allow=set(), cc_at=0.0)
        b.LISTEN.update(dev="", follow=False, pages=False)
        b.SCAN["on"] = False
        threading.Thread(target=b.listen_worker, daemon=True).start()
        self.addCleanup(self.until, lambda: b.LISTEN["proc"] is None)
        self.addCleanup(b.listen_stop)

    def until(self, what, seconds=8.0):
        end = time.time() + seconds
        while time.time() < end:
            if what():
                return True
            time.sleep(0.02)
        return False

    def frames(self, seconds=0.6):
        """Audio frames sent to the phone in this long."""
        while not self.b.aout.empty():
            self.b.aout.get_nowait()
        time.sleep(seconds)
        return self.b.aout.qsize()

    def tune(self, mhz, mode):
        b, before = self.b, len(self.tools)
        b.listen_start(mhz, mode, 30, 0.0)
        self.playing(before)

    def playing(self, before):
        self.assertTrue(self.until(lambda: len(self.tools) > before and self.b.LISTEN["proc"] is self.tools[-1]))

    def trunk(self):
        self.tune(CC, "trunk")

    def call(self, tg):
        """The decoder follows a call: its log says so, and its audio keeps coming."""
        d = self.tools[-1]
        d.call, d.call_at = f"TG {tg}", time.time()

        def talk():
            pcm = tone(8000, 0.02)
            both = b"".join(pcm[i:i + 2] * 2 for i in range(0, len(pcm), 2))      # dsd-fme's two TDMA slots
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                while d.call == f"TG {tg}" and not d.done.wait(0.02):
                    s.sendto(both, ("127.0.0.1", self.b.DSD_UDP_PORT))
        threading.Thread(target=talk, daemon=True).start()
        self.assertTrue(self.until(lambda: self.b.LISTEN["call"].startswith(f"TG {tg}")))

    def test_weather_plays_after_a_muted_call(self):
        self.trunk()
        self.call(UNWANTED)
        self.assertIn("muted", self.b.LISTEN["call"])
        self.assertEqual(self.frames(), 0)
        self.tune(WEATHER, "fm")
        self.assertGreater(self.frames(), 0)

    def test_unwanted_calls_stay_muted_back_on_the_system(self):
        self.trunk()
        self.call(UNWANTED)
        self.tune(WEATHER, "fm")
        self.assertGreater(self.frames(), 0)
        self.trunk()
        self.call(UNWANTED)
        self.assertEqual(self.frames(), 0)
        self.call(WANTED)
        self.assertGreater(self.frames(), 0)
        self.call(UNWANTED)
        self.assertEqual(self.frames(), 0)

    def test_the_old_call_is_not_shown_on_the_new_channel(self):
        # The watch looks at a call every half second: one look can still be under way when the channel changes.
        b, looking, go = self.b, threading.Event(), threading.Event()
        real = b.tg_category

        def slow(tg):
            looking.set()
            go.wait(5)
            return real(tg)
        self.trunk()
        b.tg_category = slow
        d = self.tools[-1]
        d.call, d.call_at = f"TG {UNWANTED}", time.time()
        self.assertTrue(looking.wait(5))
        self.tune(WEATHER, "fm")
        go.set()
        self.assertGreater(self.frames(1.0), 0)
        self.assertEqual(b.LISTEN["call"], "")


if __name__ == "__main__":
    unittest.main()
