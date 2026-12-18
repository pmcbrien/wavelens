"""AM where voice is AM, and MPT 1327 systems routed to the bridge's own decoder."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from test_hotplug_roles import load_bridge  # noqa: E402


class AmWhereAm(unittest.TestCase):
    def setUp(self):
        self.b = load_bridge()

    def test_airband_is_am_whatever_was_asked(self):
        for asked in ("fm", "fmn", "auto", ""):
            self.assertEqual(self.b.am_where_am(128.9, asked), "am", asked)
        self.assertEqual(self.b.am_where_am(128.9, "am"), "am")

    def test_other_bands_keep_their_mode(self):
        self.assertEqual(self.b.am_where_am(156.8, "fm"), "fm")
        self.assertEqual(self.b.am_where_am(156.8, "auto"), "auto")
        self.assertEqual(self.b.am_where_am(137.1, "fm"), "fm")     # weather satellites, just above the airband
        self.assertEqual(self.b.am_where_am(128.9, "p25"), "p25")   # an explicit digital ask is not second-guessed

    def test_military_air_only_on_auto(self):
        self.assertEqual(self.b.am_where_am(243.0, "auto"), "am")
        self.assertEqual(self.b.am_where_am(243.0, "fm"), "fm")

    def test_listen_start_applies_it(self):
        b = self.b
        b.LISTEN["req"] = None
        b.listen_start(128.9, "fm", 30)
        self.assertEqual(b.LISTEN["mode"], "am")
        b.LISTEN["req"] = None


class MptRouting(unittest.TestCase):
    def setUp(self):
        self.b = load_bridge()

    def test_kind_and_mode(self):
        b = self.b
        self.assertEqual(b.trunk_kind("MPT-1327 Standard"), "mpt")
        self.assertEqual(b.trunk_kind("MPT1327"), "mpt")
        self.assertEqual(b.trunk_modes("mpt"), ["trunkp"])
        self.assertIn("trunkp", b.TRUNK_MODES)
        self.assertTrue(b.cc_sync_ok("MPT", "trunkp"))
        self.assertFalse(b.cc_sync_ok("MOTO", "trunkp"))
        self.assertEqual(b.trunk_kind("Motorola Type II SmartZone"), "moto")

    def test_decoder_file_ships_beside_the_bridge(self):
        here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
        self.assertTrue(os.path.exists(os.path.join(here, "mpt1327.py")))


if __name__ == "__main__":
    unittest.main()
