"""A channel on the owner's own list (the Frequencies tab) can mark a trunked system's control channel: P25,
DMR or MPT 1327. The control-channel hunt then tries a steady carrier there as that kind of system, named
from the list, even with no RadioReference row for it; the police / fire / EMS filter counts such a system as
public unless the owner says who uses it; and Follow lets a control channel on trial have its time.
Invented channels and systems; no radio is touched.
    python3 -m unittest companion/pi/tests/test_own_control_channels.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))

import freqdb  # noqa: E402


def load_bridge():
    argv, sys.argv = sys.argv, ["bridge"]
    try:
        spec = importlib.util.spec_from_file_location("wavelens_bridge_for_own_cc", os.path.join(HERE, "..", "wavelens_bridge.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.argv = argv


def chan(mhz, name, mode, service=""):
    return {"id": f"{int(mhz * 1e4):012x}"[-12:], "name": name, "freq_hz": int(round(mhz * 1e6)), "input_hz": None,
            "mode": mode, "service": service}


class FakeOwn:
    """Stands in for freqdb.Lookup with the owner's channels."""

    def __init__(self, chans):
        self.chans = chans

    def near(self, f_mhz, tol_khz=12.5):
        half = max(tol_khz, 12.5) / 2000.0 + 0.004
        return sorted(((abs(c["freq_hz"] / 1e6 - f_mhz), "output", c) for c in self.chans
                       if abs(c["freq_hz"] / 1e6 - f_mhz) <= half), key=lambda h: h[0])

    def controls(self):
        return sorted((c["freq_hz"] / 1e6, freqdb.CONTROL_MODES[c["mode"]], c) for c in self.chans
                      if c["mode"] in freqdb.CONTROL_MODES)

    def locked(self, f_mhz):
        return False

    def label(self, f_mhz, tol_khz=12.5):
        return None


class FakeRR:
    """A RadioReference export with one local trunked site: a utility's P25 system (not public safety)."""

    def __init__(self, ctrl_mhz):
        self.row = {"System Name": "Example Water Authority", "Agency/Category": "Example Water Authority",
                    "Description": "Hilltop", "Mode": "P25", "_sid": "9001", "_freqs": [(ctrl_mhz, "c")], "_rank": 0}
        self.controls = [(ctrl_mhz, True, self.row)]
        self.sites = [self.row]
        self.talkgroups = {}

    def control_at(self, mhz, tol_mhz=0.0065):
        for f, primary, row in self.controls:
            if abs(f - mhz) <= tol_mhz:
                return f, primary, row
        return None

    def site_at(self, mhz, tol_mhz=0.0065):
        return None

    def lookup(self, mhz, tol_khz):
        return []

    def _near(self, row):
        return 1.0                       # every site is close by


class Base(unittest.TestCase):
    STEADY = {}

    def setUp(self):
        b = self.b = load_bridge()
        self.tries = []
        b.RR = None
        b.CC_BANDS[:] = [("403M:430M:12.5k", 403.0, 430.0, "400 MHz"), ("450M:470M:12.5k", 450.0, 470.0, "UHF"),
                         ("150.8M:174M:12.5k", 150.8, 174.0, "VHF")]
        b.sweep_covers = lambda lo, hi: True
        b.sweep_steady = lambda lo, hi, now: ([c for c in self.STEADY.get("all", []) if lo <= c[0] < hi], 8)
        b.listen_status = lambda *a, **k: None
        b.trunk_try = lambda tries, what: self.tries.extend(tries)
        b.free_dongle = lambda *a, **k: None
        b.cc_load = lambda: None
        b.TRUNK["cats"] = set()
        b.TRUNK["sys_fav"], b.TRUNK["sys_avoid"] = set(), set()
        b.LISTEN.update({"proc": None, "mode": "", "mhz": 0.0, "detected": "", "call_at": 0.0, "dev": ""})
        b.OWN = FakeOwn([chan(416.2375, "Example Fleet MPT", "mpt1327"),
                         chan(421.1125, "Example Shire P25", "p25cc"),
                         chan(424.5000, "Example Mine DMR", "dmrcc", service="Business"),
                         chan(467.1000, "Example simplex", "fm")])

    def ranked(self, mhz):
        return next((r for r in self.b.TRUNK["ranked"] if abs(r["mhz"] - mhz) < 0.0005), None)


class HeardOnTheOwnersList(Base):
    # the sweep reads the carriers a little off their channels, as it does
    STEADY = {"all": [(416.2363, 15.0), (421.1131, 14.0), (163.5125, 30.0), (424.4990, 13.0)]}

    def test_mpt1327_channel_is_tried_as_mpt_at_its_exact_frequency(self):
        self.b.cc_hunt([])
        self.assertIn((416.2375, "trunkp"), self.tries)
        r = self.ranked(416.2375)
        self.assertIsNotNone(r)
        self.assertEqual(r["modes"], ["trunkp"])
        self.assertTrue(r["own"])

    def test_p25_and_dmr_channels_get_their_own_modes(self):
        self.b.cc_hunt([])
        self.assertEqual(self.ranked(421.1125)["modes"], ["trunk", "trunkq"])
        self.assertEqual(self.ranked(424.5)["modes"], ["trunkd"])

    def test_owners_control_channels_go_ahead_of_carriers_that_are_only_steady(self):
        self.b.cc_hunt([])
        own_at = [i for i, t in enumerate(self.tries) if t[0] in (416.2375, 421.1125, 424.5)]
        other_at = [i for i, t in enumerate(self.tries) if abs(t[0] - 163.5125) < 0.001]
        self.assertTrue(own_at and other_at)
        self.assertLess(max(own_at), min(other_at))

    def test_a_favourite_still_leads(self):
        self.b.TRUNK["sys_fav"] = {"163.5125"}
        self.b.cc_hunt([])
        self.assertAlmostEqual(self.tries[0][0], 163.5125, places=3)

    def test_shown_and_named_from_the_list(self):
        self.b.cc_hunt([])
        names = {s["mhz"]: s["name"] for s in self.b.systems_for_status()}
        self.assertEqual(names[416.2375], "Example Fleet MPT")
        # kept by frequency, so a rename on the Frequencies tab keeps a star or an ignore
        self.assertEqual(self.b.sys_key(self.ranked(416.2375)), "416.2375")

    def test_trunk_prep_names_the_system_and_clears_a_stale_map(self):
        self.b.TRUNK["map"] = "/tmp/some-other-system.csv"
        self.b.trunk_prep(424.5, "trunkd")
        self.assertEqual(self.b.TRUNK["system"], "Example Mine DMR")
        self.assertEqual(self.b.TRUNK["map"], "")

    def test_an_ignored_one_is_not_tried(self):
        self.b.TRUNK["sys_avoid"] = {"416.2375"}
        self.b.cc_hunt([])
        self.assertNotIn(416.2375, [t[0] for t in self.tries])

    def test_cc_place_snaps_to_the_owners_channel(self):
        self.assertEqual(self.b.cc_place(416.2361), 416.2375)
        self.assertEqual(self.b.cc_place(467.1003), 467.1)       # an FM channel on the list is not a control channel


class CategoryFilter(Base):
    STEADY = {"all": [(416.2363, 15.0), (421.1131, 14.0), (424.4990, 13.0), (426.3125, 25.0)]}

    def setUp(self):
        super().setUp()
        self.b.RR = FakeRR(426.3125)          # a listed local utility system, heard strongest
        self.b.TRUNK["cats"] = {"police"}

    def test_own_systems_are_not_dropped_for_a_listed_local_one(self):
        self.b.cc_hunt([])
        self.assertIsNotNone(self.ranked(416.2375))
        self.assertIsNotNone(self.ranked(421.1125))

    def test_unset_who_uses_it_counts_as_public_like_an_unlisted_system(self):
        self.b.cc_hunt([])
        self.assertTrue(self.ranked(416.2375)["public"])
        self.assertTrue(self.b.cand_public(416.2375))
        self.assertTrue(self.b.system_public(None))
        tried = {t[0] for t in self.tries}
        self.assertIn(416.2375, tried)
        self.assertIn(421.1125, tried)

    def test_who_uses_it_business_is_left_out_under_police(self):
        self.b.cc_hunt([])
        self.assertFalse(self.ranked(424.5)["public"])
        tried = {t[0] for t in self.tries}
        self.assertNotIn(424.5, tried)
        self.assertNotIn(426.3125, tried)       # the listed utility, as before

    def test_every_talkgroup_tries_them_all(self):
        self.b.TRUNK["cats"] = set()
        self.b.cc_hunt([])
        tried = {t[0] for t in self.tries}
        self.assertTrue({416.2375, 421.1125, 424.5, 426.3125} <= tried)

    def test_the_owners_word_beats_a_listed_analog_channel(self):
        self.b.rr_listed_analog = lambda m: {"Mode": "FM", "Description": "listed repeater"}
        kept = self.b.cc_drop_analog([(416.2375, 15.0), (467.1, 20.0)])
        self.assertEqual(kept, [(416.2375, 15.0)])


class NothingSteady(Base):
    STEADY = {"all": []}

    def test_the_owners_control_channels_are_tried_anyway(self):
        self.b.cc_hunt([])
        self.assertIn((416.2375, "trunkp"), self.tries)
        self.assertIn((421.1125, "trunk"), self.tries)
        self.assertIn((424.5, "trunkd"), self.tries)
        self.assertNotIn(467.1, [t[0] for t in self.tries])

    def test_under_police_only_the_public_ones(self):
        self.b.TRUNK["cats"] = {"police"}
        self.b.cc_hunt([])
        tried = {t[0] for t in self.tries}
        self.assertIn(416.2375, tried)
        self.assertNotIn(424.5, tried)


class FollowLetsATryFinish(Base):
    def setUp(self):
        super().setUp()
        b = self.b
        now = time.time()
        # asked for 15 s ago, decoder up 9 s ago (the dongle hand-over took 6): past the probe guard, inside the try
        b.LISTEN.update({"proc": object(), "mode": "trunkp", "mhz": 416.2375, "detected": "",
                         "tuned_at": now - 9.0, "last_audio": now - 60.0, "chan_at": now - 15.0, "call_at": 0.0})
        b.TRUNK["cc_at"] = now - 15.0

    def test_a_candidate_on_trial_keeps_the_dongle(self):
        self.assertTrue(self.b.follow_busy(time.time()))

    def test_not_forever(self):
        self.b.TRUNK["cc_at"] = time.time() - self.b.TRUNK_CC_TRY_S - 1
        self.b.LISTEN["chan_at"] = self.b.LISTEN["tuned_at"] = time.time() - self.b.TRUNK_CC_TRY_S - 1
        self.assertFalse(self.b.follow_busy(time.time()))

    def test_follow_never_plays_a_listed_control_channel(self):
        b = self.b
        b.LISTEN.update({"proc": None, "req": None, "follow": True})
        b.TRUNK["cc_at"] = 0.0
        went = []
        b.listen_start = lambda *a, **k: went.append(a)
        b.follow_hit({"f": 416.2375, "x": {"exact_mhz": "416.2375", "own_control": "MPT 1327 trunked control channel"}})
        self.assertEqual(went, [])


class FreqdbMarksControlChannels(unittest.TestCase):
    def test_modes_and_aliases(self):
        for typed, want in (("mpt1327", "mpt1327"), ("MPT 1327", "mpt1327"), ("MPT-1327", "mpt1327"),
                            ("p25cc", "p25cc"), ("P25 control channel", "p25cc"), ("DMR CC", "dmrcc")):
            ch = freqdb.clean_channel({"name": "x", "freq_hz": "416.2375", "mode": typed})
            self.assertEqual(ch["mode"], want, typed)
        self.assertIn("mpt1327", freqdb.SCHEMA["properties"]["channels"]["items"]["properties"]["mode"]["enum"])
        for m in freqdb.CONTROL_MODES:
            self.assertIn(m, freqdb.MODES)
            self.assertIn(m, freqdb.MODE_NAMES)

    def test_csv_and_json_keep_the_mark(self):
        chans = [freqdb.clean_channel({"name": "Example Fleet MPT", "freq_hz": "416.2375", "mode": "mpt1327"}),
                 freqdb.clean_channel({"name": "Example Shire P25", "freq_hz": "421.1125", "mode": "p25cc"})]
        for fmt in ("csv", "wavelens"):
            got = freqdb.parse_import(freqdb.export(chans, fmt).encode("utf-8"))
            self.assertEqual([c["mode"] for c in got["channels"]], ["mpt1327", "p25cc"], fmt)
        chirp = freqdb.export(chans, "chirp")
        self.assertIn(",P25,", chirp)

    def test_lookup_lists_them_and_labels_them(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "frequencies.json")
            chans = [freqdb.clean_channel({"name": "Example Fleet MPT", "freq_hz": "416.2375", "mode": "mpt1327"}),
                     freqdb.clean_channel({"name": "Example simplex", "freq_hz": "467.1", "mode": "fm"})]
            with open(path, "w") as f:
                json.dump({"format": freqdb.FORMAT, "revision": 1, "channels": chans}, f)
            look = freqdb.Lookup(path)
            got = look.controls()
            self.assertEqual([(round(m, 4), k, c["name"]) for m, k, c in got], [(416.2375, "mpt", "Example Fleet MPT")])
            self.assertIn("own_control", look.label(416.2375)[3])
            self.assertNotIn("own_control", look.label(467.1)[3])


if __name__ == "__main__":
    unittest.main()


class ExportKeepsTheLookupName(Base):
    """A system the export knows, renamed on the Frequencies tab: talkgroups are still looked up by the export's
    name (QA, 20 Dec 2026), while the owner's name is the one shown. Invented systems."""

    def setUp(self):
        super().setUp()
        self.b.RR = FakeRR(426.3125)
        self.b.OWN.chans.append(chan(426.3125, "My water system", "p25cc"))

    def test_lookup_name_stays_the_exports(self):
        self.b.trunk_prep(426.3125, "trunk")
        self.assertEqual(self.b.TRUNK["system"], "Example Water Authority")
        self.assertEqual(self.b.TRUNK["label"], "My water system")

    def test_only_the_owners_list_knows_it(self):
        self.b.RR = None
        self.b.trunk_prep(416.2375, "trunkp")
        self.assertEqual(self.b.TRUNK["system"], "Example Fleet MPT")
        self.assertEqual(self.b.TRUNK["label"], "Example Fleet MPT")
