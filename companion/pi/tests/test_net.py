"""Wi-Fi setup from the phone ({"c":"net"}): what the bridge makes of nmcli's output, what it refuses before
nmcli is ever run, and that a password never reaches the journal or the phone. nmcli is faked; invented
network names; nothing on this machine's network is touched. Standard library only:
    python3 -m unittest companion/pi/tests/test_net.py
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))

SCAN = "\n".join([
    "*:Example Home:78:WPA2",
    " :Example Home:41:WPA2",                 # a second access point of the same network, weaker
    " :Cafe\\: Guest:55:",                    # a colon in the name, open network
    " ::60:WPA2",                             # hidden: no name, left out
    " :Back\\\\Slash:30:WPA1 WPA2",
    " :Example-5G:90:WPA3",
])
PASSWORD = "correct-horse-battery"


def load_bridge():
    argv, sys.argv = sys.argv, ["bridge"]
    try:
        spec = importlib.util.spec_from_file_location("wavelens_bridge_for_net_test", os.path.join(HERE, "..", "wavelens_bridge.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.argv = argv


class NetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.b = load_bridge()

    def setUp(self):
        b = self.b
        self.sent, self.calls = [], []
        self.join_rc, self.join_out = 0, "Device 'wlan0' successfully activated."
        self.saved = (b.emit, b._nm, b.net_current, b.hello, b.shutil.which, b.NET_ON, b.NET_JOIN_GAP_S)
        b.emit = self.sent.append
        b.hello = lambda: None
        b.shutil.which = lambda name: "/usr/bin/" + name
        b.net_current = lambda: {"ssid": "Example Home", "ip": "192.0.2.10"}
        b.NET_ON, b.NET_JOIN_GAP_S = True, 0.0
        b.NET["busy"], b.NET["last_join"] = "", 0.0

        self.saved_rescan = b.NET_RESCAN_WAIT_S
        b.NET_RESCAN_WAIT_S = 0.0
        self.profiles = []          # net_saved rows for the explicit-join fallback

        def fake_nm(args, timeout=20.0):
            self.calls.append(list(args))
            if "list" in args and "SSID,SECURITY" in args:
                return 0, "\n".join(":".join(l.split(":")[1:2] + l.split(":")[3:]) for l in SCAN.splitlines())
            if "list" in args:
                return 0, SCAN
            if "connect" in args:
                return self.join_rc, self.join_out
            if args[:2] == ["con", "add"]:
                return 0, "Connection 'x' (0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0) successfully added."
            return 0, ""
        b._nm = fake_nm

    def tearDown(self):
        b = self.b
        b.NET_RESCAN_WAIT_S = self.saved_rescan
        b.emit, b._nm, b.net_current, b.hello, b.shutil.which, b.NET_ON, b.NET_JOIN_GAP_S = self.saved

    def run_cmd(self, cmd):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.b.net_command(cmd)
            for _ in range(200):
                if not self.b.NET["busy"]:
                    break
                time.sleep(0.01)
        self.assertEqual(self.b.NET["busy"], "", "the request never finished")
        return err.getvalue()

    def test_scan_is_one_row_per_network_strongest_first(self):
        rows = self.b.net_parse_scan(SCAN)
        self.assertEqual([r["s"] for r in rows], ["Example Home", "Example-5G", "Cafe: Guest", "Back\\Slash"])
        self.assertEqual(rows[0], {"s": "Example Home", "sig": 78, "sec": "WPA2", "on": True})
        self.assertEqual(rows[2]["sec"], "")                       # open
        self.assertEqual(rows[3]["sec"], "WPA1 WPA2")

    def test_key_mgmt_missing_joins_with_security_set_outright(self):
        """17 Dec 2026: nmcli's 'connect' gave "802-11-wireless-security.key-mgmt: property is missing"."""
        b = self.b
        self.join_rc, self.join_out = 4, ("Error: 802-11-wireless-security.key-mgmt: property is missing.")
        saved_ns = b.net_saved
        self.addCleanup(setattr, b, "net_saved", saved_ns)
        b.net_saved = lambda: self.profiles
        err = self.run_cmd({"c": "net", "v": "join", "ssid": "Example-5G", "psk": PASSWORD})
        add = next(c for c in self.calls if c[:2] == ["con", "add"])
        self.assertIn("sae", add)                      # Example-5G scans as WPA3 only
        self.assertEqual(add[add.index("ssid") + 1], "Example-5G")
        up = next(c for c in self.calls if "up" in c)
        self.assertIn("0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0", up)
        self.assertTrue(self.sent[-1]["ok"])
        self.assertNotIn(PASSWORD, err)

    def test_key_mgmt_missing_fixes_a_leftover_profile(self):
        b = self.b
        self.join_rc, self.join_out = 4, "Error: 802-11-wireless-security.key-mgmt: property is missing."
        saved_ns = b.net_saved
        self.addCleanup(setattr, b, "net_saved", saved_ns)
        self.profiles = [{"id": "11111111-2222-3333-4444-555555555555", "s": "Example-5G", "pri": 0, "on": False, "backup": False}]
        b.net_saved = lambda: self.profiles
        self.run_cmd({"c": "net", "v": "join", "ssid": "Example-5G", "psk": PASSWORD})
        self.assertFalse(any(c[:2] == ["con", "add"] for c in self.calls))
        mod = next(c for c in self.calls if c[:2] == ["con", "modify"])
        self.assertEqual(mod[3], "11111111-2222-3333-4444-555555555555")
        self.assertIn("sae", mod)

    def test_key_mgmt_for_scan_security(self):
        km = self.b.net_key_mgmt
        self.assertEqual(km("WPA2"), "wpa-psk")
        self.assertEqual(km("WPA2 WPA3"), "wpa-psk")
        self.assertEqual(km("WPA3"), "sae")
        self.assertEqual(km(""), "wpa-psk")

    def test_scan_is_capped(self):
        many = "\n".join(f" :Net {i:02d}:{i}:WPA2" for i in range(40))
        self.assertEqual(len(self.b.net_parse_scan(many)), self.b.NET_MAX)

    def test_changes_closed_after_the_setup_window(self):
        """4 Dec review #2: after the first 15 minutes a Pi on Wi-Fi refuses Wi-Fi changes from Bluetooth."""
        b = self.b
        start = b.START_AT
        self.addCleanup(setattr, b, "START_AT", start)
        b.START_AT = time.time() - 3600
        for v in ("scan", "join", "forget", "order"):
            self.sent.clear()
            self.run_cmd({"c": "net", "v": v, "ssid": "Other", "psk": PASSWORD, "id": "x", "ids": []})
            self.assertFalse(self.sent[-1]["ok"], v)
            self.assertTrue(self.sent[-1].get("locked"), v)
        self.assertFalse(any("connect" in c or "delete" in c for c in self.calls))
        self.sent.clear()
        self.run_cmd({"c": "net", "v": "status"})          # status still answers, without the saved list
        self.assertEqual((self.sent[-1]["ssid"], self.sent[-1]["saved"]), ("Example Home", []))

    def test_open_while_not_on_wifi(self):
        b = self.b
        start = b.START_AT
        self.addCleanup(setattr, b, "START_AT", start)
        b.START_AT = time.time() - 3600
        b.net_current = lambda: {"ssid": "", "ip": ""}
        self.run_cmd({"c": "net", "v": "scan"})
        self.assertNotIn("locked", self.sent[-1])
        self.assertEqual(len(self.sent[-1]["nets"]), 4)

    def test_always_keeps_it_open(self):
        b = self.b
        start, always = b.START_AT, b.NET_ALWAYS
        self.addCleanup(setattr, b, "START_AT", start)
        self.addCleanup(setattr, b, "NET_ALWAYS", always)
        b.START_AT, b.NET_ALWAYS = time.time() - 3600, True
        self.assertTrue(b.net_window_open())

    def test_scan_command_reports_current_network_and_list(self):
        self.run_cmd({"c": "net", "v": "scan"})
        doc = self.sent[-1]
        self.assertEqual((doc["t"], doc["ssid"], doc["ip"]), ("net", "Example Home", "192.0.2.10"))
        self.assertEqual(len(doc["nets"]), 4)

    def test_join_passes_name_and_password_as_separate_arguments(self):
        self.run_cmd({"c": "net", "v": "join", "ssid": "Example Home", "psk": PASSWORD})
        join = next(c for c in self.calls if "connect" in c)
        self.assertEqual(join[join.index("connect") + 1:], ["Example Home", "password", PASSWORD])
        self.assertTrue(self.sent[-1]["ok"])
        self.assertIn("Joined Example Home", self.sent[-1]["msg"])

    def test_open_and_hidden_networks(self):
        self.run_cmd({"c": "net", "v": "join", "ssid": "Cafe: Guest", "psk": "", "hidden": True})
        join = next(c for c in self.calls if "connect" in c)
        self.assertEqual(join[join.index("connect") + 1:], ["Cafe: Guest", "hidden", "yes"])

    def test_password_never_reaches_the_journal_or_the_phone(self):
        self.join_rc = 4
        self.join_out = f"Error: 802-11-wireless-security.psk: '{PASSWORD}' is not valid. Secrets were required."
        journal = self.run_cmd({"c": "net", "v": "join", "ssid": "Example Home", "psk": PASSWORD})
        self.assertNotIn(PASSWORD, journal)
        self.assertNotIn(PASSWORD, repr(self.sent))
        self.assertFalse(self.sent[-1]["ok"])
        self.assertIn("check the password", self.sent[-1]["msg"])

    def test_network_out_of_range(self):
        self.join_rc, self.join_out = 10, "Error: No network with SSID 'Example Far' found."
        self.run_cmd({"c": "net", "v": "join", "ssid": "Example Far", "psk": PASSWORD})
        self.assertIn("can't see Example Far", self.sent[-1]["msg"])

    def test_bad_input_is_refused_before_nmcli_runs(self):
        for ssid, psk in (("", PASSWORD), ("x" * 33, PASSWORD), ("Example Home", "short"), ("Example Home", "p" * 65),
                          ("--ask", PASSWORD), ("Example\nHome", PASSWORD), (["a"], PASSWORD), ("Example Home", 12345678)):
            self.calls.clear()
            self.run_cmd({"c": "net", "v": "join", "ssid": ssid, "psk": psk})
            self.assertFalse(self.sent[-1]["ok"], (ssid, psk))
            self.assertFalse(any("connect" in c for c in self.calls), (ssid, psk))

    def test_one_request_at_a_time(self):
        self.b.NET["busy"] = "join"
        try:
            self.b.net_command({"c": "net", "v": "scan"})
            self.assertEqual(self.sent[-1]["busy"], "join")
            self.assertEqual(self.calls, [])
        finally:
            self.b.NET["busy"] = ""

    def test_a_stuck_driver_is_not_called_out_of_range(self):
        """25 Dec 2026: the Pi's driver refused every join, and the phone said the network couldn't be found."""
        b = self.b
        self.join_rc, self.join_out = 4, "Error: Connection activation failed: The Wi-Fi network could not be found"
        saved = (b.WIFI.refusing, b.WIFI.on)
        self.addCleanup(lambda: (setattr(b.WIFI, "refusing", saved[0]), setattr(b.WIFI, "on", saved[1])))
        b.WIFI.refusing = lambda: True
        self.run_cmd({"c": "net", "v": "join", "ssid": "Example Home", "psk": PASSWORD})
        self.assertFalse(self.sent[-1]["ok"])
        self.assertIn("own Wi-Fi is stuck", self.sent[-1]["msg"])
        self.assertIn("resetting its Wi-Fi", self.sent[-1]["msg"])
        b.WIFI.on = False
        self.run_cmd({"c": "net", "v": "join", "ssid": "Example Home", "psk": PASSWORD})
        self.assertIn("Unplug the Scanner", self.sent[-1]["msg"])
        b.WIFI.refusing = lambda: False
        self.run_cmd({"c": "net", "v": "join", "ssid": "Example Home", "psk": PASSWORD})
        self.assertNotIn("stuck", self.sent[-1]["msg"])

    def test_a_reset_and_a_join_never_run_together(self):
        b = self.b
        self.assertTrue(b._wifi_begin())
        self.assertFalse(b._wifi_begin())
        b.net_command({"c": "net", "v": "join", "ssid": "Example Home", "psk": PASSWORD})
        self.assertEqual(self.sent[-1]["busy"], "reset")
        self.assertEqual(self.calls, [])
        b._wifi_end()
        self.assertEqual(b.NET["busy"], "")

    def test_switched_off(self):
        self.b.NET_ON = False
        self.run_cmd({"c": "net", "v": "join", "ssid": "Example Home", "psk": PASSWORD})
        self.assertFalse(self.sent[-1]["ok"])
        self.assertEqual(self.calls, [])
        self.assertFalse(self.b.net_available())

    def test_no_networkmanager(self):
        self.b.shutil.which = lambda name: None
        self.run_cmd({"c": "net", "v": "scan"})
        self.assertIn("NetworkManager", self.sent[-1]["msg"])
        self.assertEqual(self.calls, [])

    def test_unknown_request(self):
        self.run_cmd({"c": "net", "v": "rename", "ssid": "Example Home"})
        self.assertFalse(self.sent[-1]["ok"])
        self.assertEqual(self.calls, [])


HOME, CAFE, HOT, AP = ("11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222",
                       "33333333-3333-4333-8333-333333333333", "44444444-4444-4444-8444-444444444444")


class SavedNetworksTest(unittest.TestCase):
    """Saved networks ({"v":"forget"}, {"v":"order"}, backups, moving off a backup). A fake NetworkManager
    keeps the profiles: uuid -> [ssid, mode, priority, active]."""

    @classmethod
    def setUpClass(cls):
        cls.b = load_bridge()

    def setUp(self):
        b = self.b
        self.sent, self.calls = [], []
        self.db = {HOME: ["Example Home", "infrastructure", 0, False], CAFE: ["Cafe: Guest", "infrastructure", 0, False],
                   HOT: ["Pat's Phone", "infrastructure", -10, True], AP: ["Wavelens-Setup", "ap", 0, False]}
        self.visible = "*:Pat's Phone:70:WPA2\n :Example Home:80:WPA2"
        self.up_rc = 0
        self.saved_attrs = (b.emit, b._nm, b.net_current, b.hello, b.shutil.which, b.NET_ON)
        b.emit, b.hello = self.sent.append, (lambda: None)
        b.shutil.which = lambda name: "/usr/bin/" + name
        b.net_current = lambda: {"ssid": next((v[0] for v in self.db.values() if v[3]), ""), "ip": "192.0.2.10"}
        b.NET_ON = True
        b.NET["busy"], b.NET["last_join"] = "", 0.0
        b.NET_WATCH["cool"], b.NET_WATCH["ticks"] = {}, 0

        def esc(x):
            return x.replace("\\", "\\\\").replace(":", "\\:")

        def fake_nm(args, timeout=20.0):
            self.calls.append(list(args))
            if args[:5] == ["-t", "-f", "UUID,TYPE,AUTOCONNECT-PRIORITY,ACTIVE", "con", "show"]:
                rows = [f"{u}:802-11-wireless:{v[2]}:{'yes' if v[3] else 'no'}" for u, v in self.db.items()]
                return 0, "\n".join(rows + ["99999999-9999-4999-8999-999999999999:802-3-ethernet:-999:no"])
            if args[:3] == ["-t", "-g", "802-11-wireless.ssid,802-11-wireless.mode"]:
                v = self.db.get(args[-1])
                return (0, f"{esc(v[0])}\n{v[1]}") if v else (10, "no such connection")
            if args[:2] == ["con", "modify"]:
                self.db[args[3]][2] = int(args[5]); return 0, ""
            if args[:2] == ["con", "delete"]:
                self.db.pop(args[3]); return 0, ""
            if "up" in args:
                if self.up_rc == 0:
                    for v in self.db.values():
                        v[3] = False
                    self.db[args[-1]][3] = True
                return self.up_rc, ""
            if "list" in args:
                return 0, self.visible
            return 0, ""
        b._nm = fake_nm

    def tearDown(self):
        b = self.b
        b.emit, b._nm, b.net_current, b.hello, b.shutil.which, b.NET_ON = self.saved_attrs

    def run_cmd(self, cmd):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.b.net_command(cmd)
            for _ in range(300):
                if not self.b.NET["busy"]:
                    break
                time.sleep(0.01)
        self.assertEqual(self.b.NET["busy"], "")
        return err.getvalue()

    def test_saved_list_most_preferred_first_without_the_pis_own_hotspot(self):
        self.db[CAFE][2] = 90
        rows = self.b.net_saved()
        self.assertEqual([r["s"] for r in rows], ["Cafe: Guest", "Example Home", "Pat's Phone"])
        self.assertEqual([r["backup"] for r in rows], [False, False, True])
        self.assertTrue(rows[2]["on"])
        self.assertNotIn(AP, [r["id"] for r in rows])

    def test_status_carries_the_saved_list(self):
        self.run_cmd({"c": "net", "v": "status"})
        self.assertEqual(len(self.sent[-1]["saved"]), 3)

    def test_order_sets_priorities_and_backups(self):
        self.run_cmd({"c": "net", "v": "order", "ids": [CAFE, HOME], "backup": [HOT]})
        self.assertTrue(self.sent[-1]["ok"])
        self.assertEqual((self.db[CAFE][2], self.db[HOME][2], self.db[HOT][2]), (100, 90, -10))
        self.run_cmd({"c": "net", "v": "order", "ids": [HOT], "backup": [CAFE, HOME]})
        self.assertEqual((self.db[HOT][2], self.db[CAFE][2], self.db[HOME][2]), (100, -10, -20))
        self.assertEqual([r["s"] for r in self.sent[-1]["saved"]], ["Pat's Phone", "Cafe: Guest", "Example Home"])

    def test_order_refuses_unknown_or_repeated_ids(self):
        for bad in ({"ids": [HOME, HOME]}, {"ids": ["55555555-5555-4555-8555-555555555555"]}, {"ids": [AP]},
                    {"ids": "not a list"}, {"ids": [HOME], "backup": [3]}):
            self.calls.clear()
            self.run_cmd({"c": "net", "v": "order", **bad})
            self.assertFalse(self.sent[-1]["ok"], bad)
            self.assertFalse(any(c[:2] == ["con", "modify"] for c in self.calls), bad)

    def test_forget(self):
        self.run_cmd({"c": "net", "v": "forget", "id": CAFE})
        self.assertTrue(self.sent[-1]["ok"])
        self.assertNotIn(CAFE, self.db)
        self.assertNotIn(CAFE, [r["id"] for r in self.sent[-1]["saved"]])

    def test_forgetting_the_network_in_use_says_so(self):
        self.run_cmd({"c": "net", "v": "forget", "id": HOT})
        self.assertIn("Bluetooth still works", self.sent[-1]["msg"])

    def test_forget_refuses_what_isnt_saved(self):
        for bad in ("55555555-5555-4555-8555-555555555555", AP, "--help", None, 7):
            self.calls.clear()
            self.run_cmd({"c": "net", "v": "forget", "id": bad})
            self.assertFalse(self.sent[-1]["ok"])
            self.assertFalse(any(c[:2] == ["con", "delete"] for c in self.calls))

    def test_joining_a_backup_and_a_preferred_network(self):
        b = self.b
        self.db[HOME][2] = 100
        self.db[HOT][3] = False
        self.db[CAFE][3] = True
        with contextlib.redirect_stderr(io.StringIO()):
            note = b.net_place_new("Cafe: Guest", backup=False)
        self.assertEqual((note, self.db[CAFE][2]), ("", 110))          # the one just chosen goes to the top
        note = b.net_place_new("Cafe: Guest", backup=True)
        self.assertIn("backup", note)
        self.assertEqual(self.db[CAFE][2], -20)                        # below the backup already there

    def test_moves_off_the_backup_when_home_is_back(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            moved = self.b.net_watch_step(1000.0)
        self.assertEqual(moved, "Example Home")
        self.assertTrue(self.db[HOME][3])
        self.assertIn("Back on Example Home", self.sent[-1]["msg"])
        self.assertNotIn("Example Home", err.getvalue())                # network names stay out of the journal

    def test_stays_on_the_backup_when_home_is_weak_or_absent(self):
        self.visible = "*:Pat's Phone:70:WPA2\n :Example Home:20:WPA2"
        self.assertIsNone(self.b.net_watch_step(1000.0))
        self.visible = "*:Pat's Phone:70:WPA2"
        self.assertIsNone(self.b.net_watch_step(1060.0))
        self.assertTrue(self.db[HOT][3])

    def test_a_failed_move_cools_down(self):
        self.up_rc = 4
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(self.b.net_watch_step(1000.0))
        ups = sum("up" in c for c in self.calls)
        self.assertIsNone(self.b.net_watch_step(1060.0))
        self.assertEqual(sum("up" in c for c in self.calls), ups)       # not retried inside ten minutes

    def test_does_nothing_on_a_preferred_network(self):
        self.db[HOT][3], self.db[HOME][3] = False, True
        self.assertIsNone(self.b.net_watch_step(1000.0))
        self.assertFalse(any("list" in c for c in self.calls))


class RxLinesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.b = load_bridge()

    def test_one_write_one_command(self):
        rx = self.b.RxLines()
        self.assertEqual(rx.feed(b'{"c":"ping"}'), {"c": "ping"})          # no newline: older apps
        self.assertEqual(rx.feed(b'{"c":"ping"}\n'), {"c": "ping"})

    def test_a_command_split_across_writes(self):
        line = ('{"c":"net","v":"join","ssid":"' + "s" * 32 + '","psk":"' + "p" * 63 + '"}\n').encode()
        rx, got = self.b.RxLines(), []
        for i in range(0, len(line), 20):                                  # the smallest MTU a phone may be left with
            got.append(rx.feed(line[i:i + 20], now=100.0))
        self.assertTrue(all(g is None for g in got[:-1]))
        self.assertEqual(got[-1]["psk"], "p" * 63)

    def test_a_stale_half_does_not_spoil_the_next_command(self):
        rx = self.b.RxLines()
        self.assertIsNone(rx.feed(b'{"c":"net","v":"jo', now=10.0))
        self.assertEqual(rx.feed(b'{"c":"ping"}\n', now=20.0), {"c": "ping"})

    def test_rubbish_is_dropped(self):
        rx = self.b.RxLines()
        self.assertIsNone(rx.feed(b"not json\n"))
        self.assertIsNone(rx.feed(b"[1,2]\n"))
        self.assertIsNone(rx.feed(b"x" * 5000))
        self.assertEqual(rx.feed(b'{"c":"ping"}\n'), {"c": "ping"})


if __name__ == "__main__":
    unittest.main()
