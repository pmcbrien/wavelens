"""A system renamed on the Frequencies tab shows that name in the app's Systems nearby, and keeps its
favourite or ignore (those go by the system's listed name, not the shown one). Invented channels; no radio.
    python3 -m unittest companion/pi/tests/test_own_system_names.py
"""
from __future__ import annotations

import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))


def load_bridge():
    argv, sys.argv = sys.argv, ["bridge"]
    try:
        spec = importlib.util.spec_from_file_location("wavelens_bridge_for_own_names", os.path.join(HERE, "..", "wavelens_bridge.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.argv = argv


class FakeOwn:
    """Stands in for freqdb.Lookup: the owner's channels as (MHz, side, channel)."""

    def __init__(self, rows):
        self.rows = rows

    def near(self, f_mhz, tol_khz=12.5):
        half = max(tol_khz, 12.5) / 2000.0 + 0.004
        return sorted(((abs(m - f_mhz), side, c) for m, side, c in self.rows if abs(m - f_mhz) <= half),
                      key=lambda h: h[0])


def row(mhz, lvl, name=""):
    return {"mhz": mhz, "lvl": lvl, "modes": ["p25"], "failed_at": 0.0, "ok": True, "name": name, "public": True}


class OwnSystemNames(unittest.TestCase):
    def setUp(self):
        self.b = load_bridge()
        self.b.OWN = FakeOwn([(161.0125, "output", {"name": "Example Water control"}),
                              (450.5000, "input", {"name": "Example Repeater input"})])
        self.b.TRUNK["ranked"] = [row(161.0125, 30, "EXAMPLE UTILITIES (Hilltop)"), row(162.5000, 20), row(450.5, 10)]
        self.b.TRUNK["sys_fav"], self.b.TRUNK["sys_avoid"] = set(), set()

    def test_own_name_wins_over_the_export(self):
        names = [s["name"] for s in self.b.systems_for_status()]
        self.assertEqual(names[0], "Example Water control")

    def test_unlisted_frequency_keeps_its_old_name(self):
        self.assertEqual(self.b.systems_for_status()[1]["name"], "")

    def test_only_the_output_side_names_a_system(self):
        self.assertEqual(self.b.systems_for_status()[2]["name"], "")

    def test_a_channel_a_step_away_does_not_name_it(self):
        self.assertEqual(self.b.own_system_name(161.0250), "")

    def test_rename_keeps_the_ignore(self):
        self.b.TRUNK["sys_avoid"] = {"example utilities (hilltop)"}
        first = self.b.systems_for_status()[0]
        self.assertEqual(first["key"], "example utilities (hilltop)")
        self.assertTrue(first["avoid"])

    def test_no_list_no_change(self):
        self.b.OWN = None
        self.assertEqual(self.b.systems_for_status()[0]["name"], "EXAMPLE UTILITIES (Hilltop)")


if __name__ == "__main__":
    unittest.main()
