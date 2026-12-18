"""The listen's hung-dongle watch: a reader blocked on a dongle that sends nothing uses no CPU."""
import os
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from test_hotplug_roles import load_bridge  # noqa: E402


class ListenStall(unittest.TestCase):
    def setUp(self):
        self.b = load_bridge()
        self.b.LISTEN_RESETS.clear()

    def test_hung_needs_two_looks(self):
        self.assertFalse(self.b.listen_reader_hung(None, 100))
        self.assertFalse(self.b.listen_reader_hung(100, None))

    def test_idle_reader_is_hung_busy_is_not(self):
        self.assertTrue(self.b.listen_reader_hung(100, 101))
        self.assertFalse(self.b.listen_reader_hung(100, 160))

    def test_cpu_ticks_of_a_real_process(self):
        busy = subprocess.Popen([sys.executable, "-c", "while True: pass"])
        idle = subprocess.Popen(["sleep", "30"])
        try:
            b0, i0 = self.b.proc_cpu_ticks(busy.pid), self.b.proc_cpu_ticks(idle.pid)
            time.sleep(1.0)
            b1, i1 = self.b.proc_cpu_ticks(busy.pid), self.b.proc_cpu_ticks(idle.pid)
            self.assertFalse(self.b.listen_reader_hung(b0, b1))
            self.assertTrue(self.b.listen_reader_hung(i0, i1))
        finally:
            busy.kill(); idle.kill(); busy.wait(); idle.wait()
        self.assertIsNone(self.b.proc_cpu_ticks(busy.pid))

    def test_reader_is_the_tool_on_the_dongle(self):
        class P:
            def __init__(self, *args):
                self.args = list(args)
        fm, tcp, dsd = P("rtl_fm", "-f", "155M"), P("rtl_tcp", "-a"), P("dsd-fme", "-i")
        self.assertIs(self.b.dongle_reader([fm]), fm)
        self.assertIs(self.b.dongle_reader([tcp, dsd]), tcp)
        op25 = P("python3", "rx.py", "--args", "rtl=00000001")
        self.assertIs(self.b.dongle_reader([op25]), op25)
        self.assertIsNone(self.b.dongle_reader([dsd]))
        self.assertEqual(self.b.reader_min_ticks(op25), self.b.OP25_STALL_TICKS)
        self.assertEqual(self.b.reader_min_ticks(fm), self.b.LISTEN_STALL_TICKS)

    def test_op25_poll_traffic_alone_is_hung(self):
        # a hung APCO25 still answers its HTTP poll: a few ticks, well under a streaming flowgraph's hundreds
        self.assertTrue(self.b.listen_reader_hung(1000, 1012, self.b.OP25_STALL_TICKS))
        self.assertFalse(self.b.listen_reader_hung(1000, 1600, self.b.OP25_STALL_TICKS))

    def test_reset_rate_limit(self):
        t = 1000.0
        self.assertTrue(all(self.b.listen_reset_allowed(t + i) for i in range(3)))
        self.assertFalse(self.b.listen_reset_allowed(t + 10))
        self.assertTrue(self.b.listen_reset_allowed(t + 700))


if __name__ == "__main__":
    unittest.main()
