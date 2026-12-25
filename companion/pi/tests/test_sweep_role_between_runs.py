"""A sweeping dongle between two rtl_power runs still reports "sweep", not "free": the admin page's Status
drew it amber ("idle") for those few seconds every pass. Made-up serials and a fake USB tree; no radio is touched.
    python3 -m unittest companion/pi/tests/test_sweep_role_between_runs.py
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from unittest import mock

from test_listen_dongle_missing import load_bridge

SWEEP_SN, SPARE_SN = "00000001", "00005945"


class SweepRole(unittest.TestCase):
    def setUp(self):
        self.b = load_bridge()
        self.tmp = tempfile.TemporaryDirectory()
        self.devs = []
        for i, sn in enumerate((SWEEP_SN, SPARE_SN)):
            d = os.path.join(self.tmp.name, f"3-1.{i + 1}")
            os.makedirs(d)
            for name, val in (("idVendor", "0bda"), ("idProduct", "2838"), ("serial", sn)):
                with open(os.path.join(d, name), "w") as f:
                    f.write(val + "\n")
            self.devs.append(d)
        self.b.SWEEP_DEVS.clear()
        self.b.SWEEP_DEVS.add(SWEEP_SN)
        self.b.LISTEN["dev"] = ""

    def tearDown(self):
        self.tmp.cleanup()

    def roles(self, running: str):
        done = subprocess.CompletedProcess([], 0, stdout=running, stderr="")
        with mock.patch.object(self.b.glob, "glob", return_value=list(self.devs)), \
                mock.patch.object(self.b.subprocess, "run", return_value=done), \
                mock.patch.object(self.b, "portapack_tty", return_value=""):
            return {r["serial"]: r["role"] for r in self.b.hw_inventory()["rtl"]}

    def test_sweeper_between_runs_is_still_sweeping(self):
        self.assertEqual(self.roles(""), {SWEEP_SN: "sweep", SPARE_SN: "free"})

    def test_sweeper_while_running(self):
        self.assertEqual(self.roles(f"123 rtl_power -d {SWEEP_SN} -f 70M:88M:12.5k\n"), {SWEEP_SN: "sweep", SPARE_SN: "free"})

    def test_a_dongle_with_another_job_keeps_it(self):
        self.assertEqual(self.roles(f"124 rtl_fm -d {SWEEP_SN}\n")[SWEEP_SN], "listen")


if __name__ == "__main__":
    unittest.main()
