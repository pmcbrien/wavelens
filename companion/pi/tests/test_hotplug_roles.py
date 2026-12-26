"""Hotplug roles: a listening dongle that drops off USB and comes back gets listening back, and with
two dongles a returning one is never handed to rtl_433. Made-up serials; no radio is touched.
    python3 -m unittest companion/pi/tests/test_hotplug_roles.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import tempfile
import time
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))


def load_bridge():
    argv, sys.argv = sys.argv, ["bridge"]
    try:
        spec = importlib.util.spec_from_file_location("wavelens_bridge_for_hotplug_test", os.path.join(HERE, "..", "wavelens_bridge.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.argv = argv


LISTEN_SN, SWEEP_SN = "00000001", "00000002"


class HotplugRoles(unittest.TestCase):
    def setUp(self):
        b = self.b = load_bridge()
        b.emit = lambda *a, **k: None
        b.hello = lambda *a, **k: None
        self.resolved = []
        b.listen_resolve = lambda mode, why, mhz=None: self.resolved.append(why)
        b.AUTO.update({"on": True, "known": {LISTEN_SN, SWEEP_SN}, "hackrf": False, "args": None, "rtl433": None, "listen_home": None})
        b.LISTEN["dev"] = LISTEN_SN
        b.LISTEN["req"] = (856.9625, "p25", 0)
        b.LISTEN["mode"] = "p25"

    def test_listening_returns_to_its_dongle(self):
        b = self.b
        b.hotplug_step({SWEEP_SN}, False)
        self.assertEqual(b.LISTEN["dev"], SWEEP_SN)          # moved while it was gone
        b.hotplug_step({SWEEP_SN, LISTEN_SN}, False)
        self.assertEqual(b.LISTEN["dev"], LISTEN_SN)         # and back when it returns
        self.assertEqual(self.resolved, ["the listening dongle is back"])
        self.assertIsNone(b.AUTO.get("rtl433"))

    def test_two_dongles_never_start_sensors(self):
        b = self.b
        b.LISTEN["dev"] = LISTEN_SN
        b.AUTO["known"] = {LISTEN_SN}
        b.hotplug_step({LISTEN_SN, SWEEP_SN}, False)        # a second dongle appears while one listens
        self.assertIsNone(b.AUTO.get("rtl433"))

    def test_nothing_left_then_back(self):
        b = self.b
        b.AUTO["known"] = {LISTEN_SN}
        b.hotplug_step(set(), False)
        b.hotplug_step({LISTEN_SN}, False)
        self.assertEqual(b.LISTEN["dev"], LISTEN_SN)
        self.assertIsNone(b.AUTO.get("listen_home"))


HUNG = """Current status for hub 3 [1d6b:0002 xHCI Host Controller, USB 2.00, 2 ports, ppps]
  Port 1: 0503 power highspeed enable connect [0bda:2838 Radio 00000002]
  Port 2: 0100 power
Current status for hub 1 [1d6b:0002 xHCI Host Controller, USB 2.00, 2 ports, ppps]
  Port 1: 0503 power highspeed enable connect []
  Port 2: 0100 power
"""
UNPLUGGED = HUNG.replace("0503 power highspeed enable connect []", "0100 power")


# What a Pi 5 kernel logged with a radio on port 3-2 that would not enumerate (1 Dec 2026).
KLOG_HUNG = """usb 3-2: new high-speed USB device number 113 using xhci-hcd
xhci-hcd xhci-hcd.1: Timeout while waiting for setup device command
usb 3-2: device not accepting address 113, error -62
usb 3-2: device descriptor read/64, error -110
usb 3-2: device descriptor read/64, error -110
usb usb3-port2: attempt power cycle
usb usb3-port2: Cannot enable. Maybe the USB cable is bad?
"""
# A dongle pulled out on purpose: one disconnect, nothing failing.
KLOG_UNPLUGGED = "usb 3-2: USB disconnect, device number 2\n"
GONE = {"00000002"}


class UsbRescue(unittest.TestCase):
    def setUp(self):
        b = self.b = load_bridge()
        b.emit = lambda *a, **k: None
        b.op25_unbench = lambda *a, **k: None
        for target, name, fake in ((b.time, "sleep", lambda s: None), (b.shutil, "which", lambda name: "/usr/sbin/" + name)):
            p = mock.patch.object(target, name, fake)   # shared modules: undo after each test
            p.start(); self.addCleanup(p.stop)
        b.USB_RESCUE.update({"seen_at": 0.0, "stuck_since": 0.0, "tries": [], "gave_up": False,
                             "rebooting": False, "held": "", "radios": None, "ports": []})
        self.cmds = []
        self.reboots = []
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.stamp = os.path.join(self.tmp, "usb-reboot.json")
        real = b.usb_reboot
        self.updating = False
        b.usb_reboot = lambda now, failing, **k: real(now, failing, uptime=k.get("uptime", 3600.0), stamp=self.stamp,
                                                      reboot=k.get("reboot") or (lambda: self.reboots.append(now)),
                                                      updating=lambda: self.updating, lasting=k.get("lasting", True))

    def run_(self, cmd):
        self.cmds.append(cmd)
        return ""

    def rescue(self, t, status=HUNG, klog=KLOG_HUNG, switchable=True, missing=GONE, blocked=""):
        return self.b.usb_rescue(t, status, self.run_, klog=klog, switchable=switchable, missing=missing, blocked=blocked)

    def test_hung_port_found_unplugged_ignored(self):
        self.assertEqual(self.b.usb_stuck_hubs(HUNG), ["1"])
        self.assertEqual(self.b.usb_stuck_hubs(UNPLUGGED), [])
        self.assertEqual(self.b.usb_enum_failing(KLOG_HUNG), ["3-2"])
        self.assertEqual(self.b.usb_enum_failing(KLOG_UNPLUGGED), [])

    def test_cycles_after_ten_seconds_then_rate_limits(self):
        self.assertFalse(self.rescue(1000.0))          # first sight: wait
        self.assertFalse(self.rescue(1005.0))          # not 10 s yet
        self.assertTrue(self.rescue(1011.0))           # power-cycle every hub
        self.assertEqual(self.cmds, ["uhubctl -l 3 -a off", "uhubctl -l 1 -a off", "uhubctl -l 3 -a on", "uhubctl -l 1 -a on"])
        self.rescue(1020.0)
        self.assertFalse(self.rescue(1040.0))          # within the two-minute gap
        self.assertTrue(self.rescue(1200.0))
        self.assertEqual(self.reboots, [])

    def test_never_power_cycles_with_a_drive_on_usb(self):
        """The cycle switches every hub off: a USB drive the Pi runs from must not be on one. Reboot instead."""
        why = "something else is on USB: 2-1 (0781:5581)"
        for t in (1000.0, 1011.0, 1060.0, 1110.0):
            self.assertFalse(self.rescue(t, blocked=why))
        self.assertTrue(self.rescue(1121.0, blocked=why))
        self.assertEqual(self.cmds, [])
        self.assertEqual(self.reboots, [1121.0])

    def test_asks_what_else_is_on_usb_before_a_power_cycle(self):
        with mock.patch.object(self.b.radio_power, "power_cut_blocked", lambda: "a mounted drive may be on USB"):
            self.rescue(1000.0, blocked=None)
            self.assertFalse(self.rescue(1011.0, blocked=None))
        self.assertEqual(self.cmds, [])

    def test_gives_up_on_power_cycles_then_reboots(self):
        t = 1000.0
        for _ in range(3):
            self.rescue(t); t += 11
            self.assertTrue(self.rescue(t)); t += 200
        self.rescue(t); t += 11
        self.assertTrue(self.rescue(t))                # three cycles didn't free it: reboot
        self.assertTrue(self.b.USB_RESCUE["gave_up"])
        self.assertEqual(len(self.reboots), 1)

    def test_unplugged_radio_never_acts(self):
        for t in (1000.0, 1020.0, 1400.0):
            self.assertFalse(self.rescue(t, UNPLUGGED, KLOG_UNPLUGGED))
        self.assertEqual(self.cmds, [])
        self.assertEqual(self.reboots, [])

    def test_no_radio_missing_never_acts(self):
        """Some other USB device failing to enumerate is not a radio problem."""
        for t in (1000.0, 1200.0, 1400.0):
            self.assertFalse(self.rescue(t, missing=set()))
        self.assertEqual(self.reboots, [])

    def test_bare_pi5_never_calls_uhubctl_and_reboots_after_two_minutes(self):
        for t in (1000.0, 1011.0, 1060.0, 1110.0):
            self.assertFalse(self.rescue(t, switchable=False))
        self.assertTrue(self.rescue(1121.0, switchable=False))
        self.assertEqual(self.cmds, [])                # no uhubctl on root hubs
        self.assertEqual(self.reboots, [1121.0])
        self.assertFalse(self.rescue(1200.0, switchable=False))   # only once

    def test_recovery_resets_the_clock(self):
        self.rescue(1000.0, switchable=False)
        self.rescue(1100.0, switchable=False, klog="", missing=set())   # came back
        self.assertFalse(self.rescue(1150.0, switchable=False))
        self.assertFalse(self.rescue(1230.0, switchable=False))   # only 80 s stuck this time
        self.assertEqual(self.reboots, [])

    def test_kernel_going_quiet_is_not_recovery(self):
        """1 Dec 2026, 22:54: the kernel gave up on port 3-2 after a few seconds and logged nothing more;
        the radio stayed gone, and the empty 60 s log window used to reset the clock, so it never rebooted."""
        self.rescue(1000.0, switchable=False)
        self.assertFalse(self.rescue(1011.0, switchable=False))
        for t in (1060.0, 1090.0, 1110.0):
            self.assertFalse(self.rescue(t, switchable=False, klog=""))
        self.assertTrue(self.rescue(1121.0, switchable=False, klog=""))
        self.assertEqual(self.reboots, [1121.0])

    def test_quiet_kernel_with_nothing_stuck_never_acts(self):
        for t in (1000.0, 1200.0):
            self.assertFalse(self.rescue(t, switchable=False, klog=""))
        self.assertEqual(self.reboots, [])

    def test_reboot_at_most_once_in_six_hours(self):
        with open(self.stamp, "w") as f:
            json.dump({"at": time.time() - 3600}, f)
        self.rescue(1000.0, switchable=False)
        self.assertFalse(self.rescue(1200.0, switchable=False))
        self.assertEqual(self.reboots, [])
        self.assertIn("six hours", self.b.USB_RESCUE["held"])

    def test_reboot_needs_ten_minutes_of_uptime(self):
        b = self.b
        self.assertFalse(b.usb_reboot(1000.0, ["3-2"], uptime=120.0))
        self.assertEqual(self.reboots, [])

    def test_no_reboot_during_an_update(self):
        self.updating = True
        self.assertFalse(self.b.usb_reboot(1000.0, ["3-2"]))
        self.assertEqual(self.reboots, [])
        self.assertIn("update", self.b.USB_RESCUE["held"])
        self.assertFalse(os.path.exists(self.stamp))

    def test_no_reboot_where_the_disk_forgets_it(self):
        """With the Overlay File System the six-hour mark is gone after the reboot: it would reboot over and over."""
        self.assertFalse(self.b.usb_reboot(1000.0, ["3-2"], lasting=False))
        self.assertEqual(self.reboots, [])
        self.assertIn("Overlay", self.b.USB_RESCUE["held"])

    def test_failed_reboot_leaves_rescue_on(self):
        def boom():
            raise OSError("no systemctl")
        self.assertFalse(self.b.usb_reboot(1000.0, ["3-2"], reboot=boom))
        self.assertFalse(self.b.USB_RESCUE["rebooting"])
        self.assertFalse(os.path.exists(self.stamp))      # so the next try isn't blocked for six hours

    def test_update_lock_held_means_running(self):
        import fcntl
        lock = os.path.join(self.tmp, "update.lock")
        self.assertFalse(self.b.update_running(lock, unit_active=lambda: False))    # no file: nothing running
        with open(lock, "w") as f:
            self.assertFalse(self.b.update_running(lock, unit_active=lambda: False))  # file left behind: not running
            fcntl.flock(f, fcntl.LOCK_EX)
            self.assertTrue(self.b.update_running(lock, unit_active=lambda: False))
        self.assertTrue(self.b.update_running(lock, unit_active=lambda: True))

    def test_reboot_can_be_turned_off(self):
        with mock.patch.dict(os.environ, {"WAVELENS_USB_REBOOT": "0"}):
            self.rescue(1000.0, switchable=False)
            self.assertFalse(self.rescue(1200.0, switchable=False))
        self.assertEqual(self.reboots, [])

    def test_known_radios_survive_a_bridge_restart(self):
        """A radio that hung before the bridge (re)started is still known to be missing."""
        b = self.b
        path = os.path.join(self.tmp, "usb-radios.json")
        self.assertEqual(b.usb_known_radios({"00000001", "00000002"}, path, wall=1000.0), {"00000001", "00000002"})
        b.USB_RESCUE["radios"] = None                  # bridge restarted; sweep dongle already hung
        self.assertEqual(b.usb_known_radios({"00000001"}, path, wall=2000.0) - {"00000001"}, {"00000002"})
        b.USB_RESCUE["radios"] = None                  # a month later it was taken out for good: forgotten
        self.assertEqual(b.usb_known_radios({"00000001"}, path, wall=1000.0 + 31 * 86400), {"00000001"})

    def test_helper_that_hangs_does_not_block(self):
        t0 = time.monotonic()
        self.assertEqual(self.b.usb_helper("sleep 30", timeout=0.5), "")
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(self.b.usb_helper("echo hi").strip(), "hi")

    def test_switchable_hub_detection(self):
        root = os.path.join(self.tmp, "devices")
        for name, cls in (("usb3", "09"), ("3-2", "00"), ("3-0:1.0", "09")):
            os.makedirs(os.path.join(root, name))
            open(os.path.join(root, name, "bDeviceClass"), "w").write(cls + "\n")
        self.assertFalse(self.b.usb_switchable_hub(root))      # bare Pi 5: root hubs only
        os.makedirs(os.path.join(root, "1-1"))
        open(os.path.join(root, "1-1", "bDeviceClass"), "w").write("09\n")
        self.assertTrue(self.b.usb_switchable_hub(root))       # an external hub


if __name__ == "__main__":
    unittest.main()


class FlappingDongle(unittest.TestCase):
    """4 Dec 2026, bench Pi 5: the only dongle left dropped off USB each time something started receiving on it.
    rtl_433, the sweep and the listener all had it, and each restart made it drop again: 133 times in two hours."""

    @classmethod
    def setUpClass(cls):
        cls.b = load_bridge()

    def test_rtl433_keeps_off_the_listening_dongle(self):
        b = self.b
        self.assertTrue(b.rtl433_must_yield("47126640", "47126640", set()))
        self.assertTrue(b.rtl433_must_yield("47126640", "", {"47126640"}))
        self.assertFalse(b.rtl433_must_yield("47126640", "28984051", {"28984051"}))
        self.assertFalse(b.rtl433_must_yield("", "", set()))

    def test_rtl433_slows_down_when_it_keeps_dying(self):
        b = self.b
        self.assertEqual([b.rtl433_retry_s(n) for n in range(0, 8)], [5, 5, 10, 20, 40, 80, 120, 120])

    def test_rare_drops_restart_at_once(self):
        b = self.b
        self.assertEqual(b.flap_hold([1000.0], 1000.0, 0), (0.0, 0))
        self.assertEqual(b.flap_hold([1000.0, 1050.0], 1050.0, 0), (0.0, 0))
        self.assertEqual(b.flap_hold([1000.0, 1200.0, 1400.0], 1400.0, 0), (0.0, 0))     # spread out: not a run

    def test_a_run_of_drops_is_left_alone_longer_each_time(self):
        b = self.b
        times, level, holds, t = [], 0, [], 1000.0
        for _ in range(8):
            times.append(t)
            hold, level = b.flap_hold(times, t, level)
            holds.append(hold)
            t += 10 + hold
        self.assertEqual(holds[:2], [0.0, 0.0])
        self.assertEqual(holds[2], 30.0)                       # the third drop inside 90 s: hold off
        self.assertTrue(all(h in (0.0, 30.0, 60.0, 120.0, 300.0) for h in holds))
        self.assertEqual(max(holds), sorted(holds)[-1])
        self.assertGreaterEqual(level, 1)

    def test_quiet_spell_resets_the_level(self):
        b = self.b
        hold, level = b.flap_hold([0.0, 10.0, 20.0, 5000.0], 5000.0, 3)
        self.assertEqual((hold, level), (0.0, 0))


class DecoderRestartRace(unittest.TestCase):
    """5 Dec 2026, bench Pi: a decoder restart met the control-channel search's measurement on the same dongle."""

    @classmethod
    def setUpClass(cls):
        cls.b = load_bridge()

    def test_busy_dongle_is_recognised(self):
        b = self.b
        self.assertTrue(b.dongle_busy(["Using device #1 Example SDR SN: 00000001", "usb_claim_interface error -6"]))
        self.assertTrue(b.dongle_busy(["Device or resource busy"]))
        self.assertFalse(b.dongle_busy(["AttributeError: 'NoneType' object has no attribute 'get_gain_names'"]))
        self.assertFalse(b.dongle_busy([]))

    def test_decoder_waits_out_the_search_measurement(self):
        b = self.b
        gen = b.LISTEN["gen"]
        t = {"now": 100.0, "sleeps": 0}

        def sleep(s):
            t["now"] += s
            t["sleeps"] += 1
            if t["sleeps"] == 6:
                b.HUNT["probing"] = None             # the measurement finished
        b.HUNT["probing"] = ("hunt", 0)
        try:
            self.assertAlmostEqual(b.hunt_probe_wait(gen, sleep, lambda: t["now"]), 3.0)
            self.assertEqual(b.hunt_probe_wait(gen, sleep, lambda: t["now"]), 0.0)      # nothing to wait for
            b.HUNT["probing"] = ("hunt", 0)                                              # one that never ends
            t["sleeps"] = 100
            self.assertGreaterEqual(b.hunt_probe_wait(gen, sleep, lambda: t["now"]), b.HUNT_PROBE_WAIT_S)
        finally:
            b.HUNT["probing"] = None

    def test_sweep_free_flicker_is_not_logged(self):
        b = self.b
        a = "2 RTL-SDR (00000001: listen, 00000002: sweep) · no HackRF"
        f = "2 RTL-SDR (00000001: listen, 00000002: free) · no HackRF"
        self.assertEqual(b.hw_line_say(None, a, None, 0.0), (True, None))        # the first line is always said
        self.assertEqual(b.hw_line_say(a, a, None, 15.0), (False, None))
        say, pend = b.hw_line_say(a, f, None, 30.0)                              # between two sweeps
        self.assertFalse(say)
        self.assertEqual(b.hw_line_say(a, a, pend, 45.0), (False, None))         # sweeping again: nothing said
        say, pend = b.hw_line_say(a, f, None, 60.0)
        self.assertFalse(b.hw_line_say(a, f, pend, 75.0)[0])
        self.assertTrue(b.hw_line_say(a, f, pend, 121.0)[0])                     # free for a minute: that is news

    def test_a_real_hardware_change_is_logged_at_once(self):
        b = self.b
        a = "2 RTL-SDR (00000001: listen, 00000002: sweep) · no HackRF"
        gone = "1 RTL-SDR (00000001: listen) · no HackRF"
        role = "2 RTL-SDR (00000001: listen, 00000002: sensors) · no HackRF"
        self.assertTrue(b.hw_line_say(a, gone, None, 10.0)[0])
        self.assertTrue(b.hw_line_say(a, role, None, 10.0)[0])


class LateDongleReplan(unittest.TestCase):
    """A dongle the start-up plan never saw (a car start: the bridge planned before USB came back) gets the
    plan redone by a restart, once the bus has held still for one look, and at most every two minutes."""

    def setUp(self):
        b = self.b = load_bridge()
        b.emit = lambda *a, **k: None
        b.hello = lambda *a, **k: None
        b.update_running = lambda: False
        self.dir = tempfile.mkdtemp()
        self.stamp = os.path.join(self.dir, "replan.json")
        self.restarts = []
        b.replan_restart = lambda late: self.restarts.append(sorted(late))
        b.REPLAN_STAMP = self.stamp
        b.AUTO.update({"on": True, "known": set(), "planned": set(), "planned_n": 0, "grew": None,
                       "hackrf": False, "args": None, "rtl433": None, "listen_home": None})
        b.LISTEN["dev"] = ""
        b.usb_rtl_serials = lambda: sorted(self.bus)
        self.bus = set()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def look(self, *sns):
        self.bus = set(sns)
        self.b.hotplug_step(set(sns), False)

    def test_no_dongles_at_start_then_two_restart_once(self):
        self.look(LISTEN_SN)                         # first one up: wait
        self.look(LISTEN_SN, SWEEP_SN)               # the second: the bus changed, wait again
        self.assertEqual(self.restarts, [])
        self.assertEqual(self.b.LISTEN["dev"], "")   # no half-plan (listen without its worker) meanwhile
        self.look(LISTEN_SN, SWEEP_SN)               # same on two looks: re-plan
        self.assertEqual(self.restarts, [[LISTEN_SN, SWEEP_SN]])

    def test_one_planned_second_late(self):
        b = self.b
        b.AUTO.update({"known": {LISTEN_SN}, "planned": {LISTEN_SN}, "planned_n": 1})
        self.look(LISTEN_SN, SWEEP_SN)
        self.look(LISTEN_SN, SWEEP_SN)
        self.assertEqual(self.restarts, [[SWEEP_SN]])

    def test_rate_limited(self):
        with open(self.stamp, "w") as f:
            json.dump({"at": time.time() - 30}, f)
        self.look(LISTEN_SN)
        self.look(LISTEN_SN)
        self.assertEqual(self.restarts, [])

    def test_planned_dongle_returning_is_not_a_replan(self):
        b = self.b
        b.AUTO.update({"known": {LISTEN_SN, SWEEP_SN}, "planned": {LISTEN_SN, SWEEP_SN}, "planned_n": 2})
        b.LISTEN["dev"] = LISTEN_SN
        self.look(SWEEP_SN)
        self.look(LISTEN_SN, SWEEP_SN)
        self.look(LISTEN_SN, SWEEP_SN)
        self.assertEqual(self.restarts, [])
        self.assertEqual(b.LISTEN["dev"], LISTEN_SN)

    def test_late_twin_with_the_same_serial(self):
        b = self.b
        b.AUTO.update({"known": {LISTEN_SN}, "planned": {LISTEN_SN}, "planned_n": 1})
        b.usb_rtl_serials = lambda: [LISTEN_SN, LISTEN_SN]     # two cheap dongles, both 00000001
        b.hotplug_step({LISTEN_SN}, False)
        b.hotplug_step({LISTEN_SN}, False)
        self.assertEqual(self.restarts, [[LISTEN_SN]])

    def test_not_while_updating(self):
        self.b.update_running = lambda: True
        self.look(LISTEN_SN)
        self.look(LISTEN_SN)
        self.assertEqual(self.restarts, [])

    def test_manual_config_never_replans(self):
        self.b.AUTO["planned"] = None
        self.look(LISTEN_SN)
        self.look(LISTEN_SN)
        self.assertEqual(self.restarts, [])
