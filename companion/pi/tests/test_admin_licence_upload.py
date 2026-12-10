"""Admin page, Area tab: uploading the owner's licence pack (an Australian ACMA pack, say). The file is checked,
stored whole or not at all, preferred by the bridge over the downloaded records, left alone by an area change,
and the whole thing is driven once over HTTP. Invented data only; systemctl is faked. Standard library only:
    python3 -m unittest companion/pi/tests/test_admin_licence_upload.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))

import area  # noqa: E402
import wavelens_admin as admin  # noqa: E402

# invented licensees on invented sites (Coral Sea), out of frequency order on purpose
PACK = {"format": "wavelens-fcc-local/1", "source": "Based on Australian Communications and Media Authority information",
        "area": {"country": "AU", "postcode": "0000", "radius_km": 50.0},
        "entries": [
            {"mhz": 467.5125, "mhz_hi": None, "bw_khz": 12.5, "call": "VKZ001", "name": "Example Regional Council",
             "service_label": "Land Mobile", "class": "MO", "input": True, "cat": "UNKNOWN", "agency": "Local government",
             "place": "Example Hill", "sites": [[-16.5, 150.5]]},
            {"mhz": 458.0125, "mhz_hi": None, "bw_khz": 12.5, "call": "VKZ001", "name": "Example Regional Council",
             "service_label": "Land Mobile", "class": "FB", "cat": "UNKNOWN", "agency": "Local government",
             "place": "Example Hill", "sites": [[-16.5, 150.5]]},
            {"mhz": "not a number", "call": "X", "name": "dropped"}]}


class LicenceUpload(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = (admin.AREA_DIR, admin.RR_DIR, admin.run)
        admin.AREA_DIR = os.path.join(self.tmp.name, "area")
        admin.RR_DIR = os.path.join(admin.AREA_DIR, "rr")
        admin.run = lambda argv, timeout=20, stdin_text=None: (0, "")

    def tearDown(self):
        admin.AREA_DIR, admin.RR_DIR, admin.run = self.saved
        self.tmp.cleanup()

    def test_stored_sorted_and_the_bridge_prefers_it(self):
        ok, msg = admin.lic_save("licences-au-0000.json", json.dumps(PACK).encode())
        self.assertTrue(ok, msg)
        self.assertIn("2 licensed frequencies", msg)
        stored = json.load(open(admin.lic_path()))
        self.assertEqual([e["mhz"] for e in stored["entries"]], [458.0125, 467.5125])
        self.assertTrue(stored["entries"][1]["input"])
        # a downloaded pack is there too: the owner's upload wins
        with open(os.path.join(admin.AREA_DIR, "fcc-local.json"), "w") as f:
            json.dump({"entries": [{"mhz": 151.0, "call": "W", "name": "x"}]}, f)
        found = area.inputs_for_bridge(admin.AREA_DIR, os.path.join(self.tmp.name, "area.json"))
        self.assertEqual(found["fcc"], admin.lic_path())
        info = admin.lic_info()
        self.assertEqual((info["entries"], info["licensees"]), (2, 1))
        self.assertIn("AU", info["area"])

    def test_the_bridge_loads_what_was_stored(self):
        admin.lic_save("p.json", json.dumps(PACK).encode())
        import importlib.util
        spec = importlib.util.spec_from_file_location("bridge_for_test", os.path.join(HERE, "..", "wavelens_bridge.py"))
        saved_argv = sys.argv
        sys.argv = ["bridge"]
        try:
            b = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(b)
        finally:
            sys.argv = saved_argv
        pack = b.FccPack(admin.lic_path())
        self.assertEqual(pack.keys, sorted(pack.keys))
        self.assertTrue(b.is_input(pack.entries[1]))

    def test_refused_and_nothing_left_behind(self):
        for data in (b"", b"not json", b"[1, 2]", json.dumps({"entries": []}).encode(),
                     json.dumps({"entries": [{"mhz": "x"}]}).encode()):
            ok, _ = admin.lic_save("bad.json", data)
            self.assertFalse(ok, data)
        self.assertFalse(os.path.exists(admin.lic_path()))
        if os.path.isdir(admin.AREA_DIR):
            self.assertEqual([n for n in os.listdir(admin.AREA_DIR) if n.startswith(".lic-")], [])

    def test_remove(self):
        admin.lic_save("p.json", json.dumps(PACK).encode())
        self.assertTrue(admin.lic_delete()[0])
        self.assertIsNone(admin.lic_info())
        self.assertFalse(admin.lic_delete()[0])

    def test_an_area_change_leaves_it_alone(self):
        admin.lic_save("p.json", json.dumps(PACK).encode())
        a = {"country": "AU", "postcode": "0000", "lat": -16.5, "lon": 150.5, "radius_km": 50, "regions": {}}
        area.apply(a, {"licences": []}, area_dir=admin.AREA_DIR, area_file=os.path.join(self.tmp.name, "area.json"))
        self.assertTrue(os.path.exists(admin.lic_path()))


if __name__ == "__main__":
    unittest.main()
