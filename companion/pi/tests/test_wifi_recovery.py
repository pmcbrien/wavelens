"""A stuck Wi-Fi driver (wifi_recovery.py): what counts as stuck, the steps in order, and everything that must stop
them. A fake Pi with a fake clock: nmcli, journalctl, ip, modprobe and the restart are all pretend, and the network
names are invented. Nothing on this machine's network is touched.

    python3 -m unittest companion/pi/tests/test_wifi_recovery.py
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import wifi_recovery as wr  # noqa: E402

REFUSE = ["wlan0: Trying to associate with 02:00:00:00:00:01 (SSID='Example Home' freq=5745 MHz)",
          "wlan0: Association request to the driver failed",
          'wlan0: CTRL-EVENT-SSID-TEMP-DISABLED id=0 ssid="Example Home" auth_failures=1 duration=10 reason=CONN_FAILED']
WRONG_PASSWORD = ["wlan0: Associated with 02:00:00:00:00:01",
                  "wlan0: WPA: 4-Way Handshake failed - pre-shared key may be incorrect",
                  'wlan0: CTRL-EVENT-SSID-TEMP-DISABLED id=0 ssid="Example Home" auth_failures=3 duration=30 reason=WRONG_KEY']
ROUTER_SAYS_NO = ["wlan0: Trying to associate with 02:00:00:00:00:01 (SSID='Example Home' freq=5745 MHz)",
                  "wlan0: CTRL-EVENT-ASSOC-REJECT bssid=02:00:00:00:00:01 status_code=16"]
SCAN_FAILED = ["wlan0: CTRL-EVENT-SCAN-FAILED ret=-52"]


class FakePi:
    """fault: the lines wpa_supplicant logs at each try (None: it connects). cure: the step that clears the fault."""

    def __init__(self, tmp, fault=REFUSE, cure="", driver="brcmfmac", mode="1", every=39.0):
        self.tmp, self.fault, self.cure, self.driver, self.every = tmp, fault, cure, driver, every
        self.t, self.boot_at, self.next_try = 1000.0, 0.0, 1000.0
        self.journal, self.calls, self.logs, self.said = [], [], [], []
        self.exists, self.loaded, self.managed, self.up = True, True, True, True
        self.connected = fault is None
        self.wired = self.phone = self.update = self.busy = self.radio_off = False
        self.comes_back = True          # the chip answers after its driver is loaded again
        self.lasting = True             # the disk keeps the restart mark
        self.held_off = False           # the restart is accepted and then never happens
        self.reboots = self.recovered = 0
        self.mode = mode
        self.start()

    def start(self):
        """Start (or restart) the bridge."""
        self.w = wr.WifiRecovery(self.mode, {
            "run": self.run, "sleep": self.sleep, "clock": lambda: self.t - self.boot_at,
            "realpath": self.realpath, "listdir": self.listdir, "log": self.logs.append, "notify": self.said.append,
            "recovered": self.on_recovered, "reboot": self.reboot, "uptime": lambda: self.t - self.boot_at,
            "updating": lambda: self.update, "linked": lambda: self.phone, "begin": lambda: not self.busy,
            "lasting": lambda path: self.lasting,
        }, run_state=os.path.join(self.tmp, "run", "state.json"), reboot_mark=os.path.join(self.tmp, "lib", "mark"))

    def on_recovered(self):
        self.recovered += 1

    def realpath(self, p):
        return f"/sys/bus/x/drivers/{self.driver}" if p.endswith("/device/driver") and self.exists else p

    def listdir(self, p):
        if p == "/sys/class/net":
            return ["lo", "eth0"] + (["wlan0"] if self.exists else [])
        if p == "/sys/module/brcmfmac/holders":
            return ["brcmfmac_wcc"] if self.loaded else []
        return []

    def sleep(self, s):
        self.pass_time(s)

    def pass_time(self, s):
        end = self.t + s
        while self.next_try <= end:
            self.t = max(self.t, self.next_try)
            self.next_try += self.every
            if self.exists and self.managed and self.up and not self.connected and not self.radio_off:
                if self.fault is None:
                    self.connected = True
                    self.note(["wlan0: CTRL-EVENT-CONNECTED - Connection to 02:00:00:00:00:01 completed [id=0 id_str=]"])
                else:
                    self.note(self.fault)
        self.t = end

    def note(self, lines):
        self.journal += [f"[{self.t - self.boot_at:12.6f}] pi wpa_supplicant[900]: {x}" for x in lines]

    def did(self, step):
        if self.cure == step:
            self.fault = None

    def state(self):
        return ("unmanaged" if not self.managed else "unavailable" if self.radio_off else
                "connected" if self.connected else "disconnected")

    def run(self, argv, timeout):
        a = " ".join(argv)
        if a == "nmcli -t -f DEVICE,TYPE,STATE dev":
            rows = ["eth0:ethernet:" + ("connected" if self.wired else "unavailable"), "lo:loopback:connected (externally)",
                    "p2p-dev-wlan0:wifi-p2p:disconnected"]
            return 0, "\n".join(([f"wlan0:wifi:{self.state()}"] if self.exists else []) + rows)
        if a == "nmcli -t -f WIFI radio":
            return 0, "disabled" if self.radio_off else "enabled"
        if argv[0] == "journalctl":
            return 0, "\n".join(self.journal[-400:])
        self.calls.append(a)
        if a == "nmcli dev set wlan0 managed no":
            self.managed = self.connected = False
        elif a == "nmcli dev set wlan0 managed yes":
            self.managed = True
        elif a == "ip link set wlan0 down":
            self.up = False
            self.did("reset")
        elif a == "ip link set wlan0 up":
            self.up = True
        elif argv[:2] == ["modprobe", "-r"]:
            self.loaded = self.exists = self.connected = False
            self.did("reload")
        elif a == "modprobe brcmfmac":
            self.loaded, self.exists = True, self.comes_back
        else:
            raise AssertionError("unexpected command: " + a)
        return 0, ""

    def reboot(self):
        self.reboots += 1

    def power_cycle(self):
        """What the restart does: a new boot, monotonic time from zero, /run empty."""
        self.did("restart")
        self.boot_at = self.t
        self.t += 40.0
        self.next_try = self.t
        self.journal, self.connected, self.exists, self.loaded = [], False, True, True
        for path in [os.path.join(self.tmp, "run", "state.json")] + ([] if self.lasting else [os.path.join(self.tmp, "lib", "mark")]):
            if os.path.exists(path):
                os.remove(path)
        self.start()

    def watch(self, seconds):
        """The bridge's thread for this long, restarts included. Returns the steps taken: [(time, step)]."""
        out, end = [], self.t + seconds
        while self.t < end:
            act = self.w.step(self.t - self.boot_at)
            if act:
                out.append((self.t, act))
            if act == "restart" and not self.held_off:
                self.power_cycle()
            self.pass_time(30.0)
        return out


class WifiRecoveryTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = d.name

    def pi(self, **kw):
        return FakePi(self.tmp, **kw)

    @staticmethod
    def names(steps):
        return [s for _, s in steps]

    # -- what counts
    def test_refusals_since_the_driver_last_took_a_request(self):
        def log(*lines):
            return "\n".join(f"[{i * 10:12.6f}] pi wpa_supplicant[9]: {x}" for i, x in enumerate(lines, 1))
        bad = REFUSE[1]
        self.assertEqual(wr.refusals(log(bad, bad), "wlan0"), [10.0, 20.0])
        self.assertEqual(wr.refusals(log(bad, "wlan0: CTRL-EVENT-CONNECTED - Connection to x", bad), "wlan0"), [30.0])
        self.assertEqual(wr.refusals(log(bad, *WRONG_PASSWORD), "wlan0"), [])
        self.assertEqual(wr.refusals(log(bad.replace("wlan0", "wlan1")), "wlan0"), [])
        self.assertEqual(wr.refusals(log("wlan0: CTRL-EVENT-SCAN-FAILED ret=-16 retry=1"), "wlan0"), [])     # just busy

    def test_a_network_name_cannot_fake_a_refusal(self):
        name = "wlan0: Association request to the driver failed"
        log = f"[   10.000000] pi wpa_supplicant[9]: wlan0: Trying to associate with 02:00:00:00:00:01 (SSID='{name}' freq=2412 MHz)"
        self.assertEqual(wr.refusals(log, "wlan0"), [])

    # -- leaving Wi-Fi alone
    def test_never_touches_wifi_that_works(self):
        p = self.pi(fault=None)
        self.assertEqual(p.watch(86400), [])
        self.assertEqual((p.calls, p.said, p.logs), ([], [], []))

    def test_wrong_password_router_refusal_and_out_of_range_are_not_stuck(self):
        for fault in (WRONG_PASSWORD, ROUTER_SAYS_NO, []):
            p = self.pi(fault=fault)
            self.assertEqual(p.watch(6 * 3600), [], fault)
            self.assertEqual(p.calls, [], fault)

    def test_a_few_refusals_that_pass_by_themselves(self):
        p = self.pi()
        p.watch(100)
        p.fault = None
        self.assertEqual(p.watch(3600), [])
        self.assertEqual(p.calls, [])

    def test_wifi_switched_off_or_used_by_something_else(self):
        for attr, value in (("radio_off", True), ("managed", False)):
            p = self.pi()
            p.pass_time(300)                             # plenty of refusals already in the journal
            setattr(p, attr, value)
            self.assertEqual(p.watch(3600), [], attr)
            self.assertEqual(p.calls, [], attr)

    # -- the steps
    def test_a_reset_is_enough(self):
        p = self.pi(cure="reset")
        steps = p.watch(3600)
        self.assertEqual(self.names(steps), ["reset"])
        self.assertLess(steps[0][0] - 1000.0, 300.0)      # noticed within five minutes
        self.assertTrue(p.connected)
        self.assertEqual(p.recovered, 1)
        self.assertIn("got stuck", p.said[0])
        self.assertEqual(p.said[-1], "The Scanner's Wi-Fi is back")
        self.assertEqual(p.calls, ["nmcli dev set wlan0 managed no", "ip link set wlan0 down",
                                   "ip link set wlan0 up", "nmcli dev set wlan0 managed yes"])

    def test_then_the_driver_is_reloaded(self):
        p = self.pi(cure="reload")
        self.assertEqual(self.names(p.watch(3600)), ["reset", "reload"])
        self.assertTrue(p.connected)
        self.assertIn("modprobe -r brcmfmac_wcc brcmfmac", p.calls)        # what holds the driver goes first
        self.assertEqual(p.reboots, 0)

    def test_then_the_pi_restarts_once(self):
        p = self.pi(cure="restart")
        steps = p.watch(2 * 3600)
        self.assertEqual(self.names(steps), ["reset", "reload", "restart"])
        self.assertLess(steps[-1][0] - 1000.0, 1200.0)
        self.assertTrue(p.connected)
        self.assertIn("wifi: on Wi-Fi again after the restart for it", p.logs)

    def test_every_scan_failing_counts_too(self):
        p = self.pi(fault=SCAN_FAILED, cure="reload", every=120.0)
        self.assertEqual(self.names(p.watch(2 * 3600)), ["reset", "reload"])

    def test_a_step_needs_fresh_refusals_since_the_one_before(self):
        """Reset, and then the car drove off: nothing is in range, so nothing more is known to be wrong."""
        p = self.pi()
        self.assertEqual(self.names(p.watch(300)), ["reset"])
        p.fault = []
        p.journal = [x for x in p.journal if float(x[1:13]) <= p.w.st["after"]]
        self.assertEqual(p.watch(86400), [])

    def test_no_network_name_in_the_journal_or_on_the_phone(self):
        p = self.pi()
        p.watch(3 * 3600)
        self.assertNotIn("Example Home", " ".join(p.logs + p.said))

    # -- never looping
    def test_nothing_helps_for_a_week(self):
        p = self.pi()
        steps = p.watch(7 * 86400)
        self.assertEqual(p.reboots, 1)                                     # one restart, ever
        at = [t for t, s in steps if s == "reload"]
        self.assertTrue(all(b - a >= 3600 for a, b in zip(at, at[1:]) if b - p.boot_at > 86400))
        for t in at:
            self.assertLessEqual(len([x for x in at if t <= x < t + 86000 and x > p.boot_at]), 3)
        resets = [t for t, s in steps if t > p.boot_at + 3600]
        self.assertTrue(all(b - a >= 1800 for a, b in zip(resets, resets[1:])))
        self.assertEqual(sum("unplug" in s for s in p.said), 1)            # said once, not every half hour

    def test_locks_up_again_and_again_after_each_restart(self):
        """The worst case: a restart always helps, and it locks up again an hour later, for days."""
        p = self.pi(cure="restart")
        for _ in range(48):
            p.watch(3600)
            p.fault, p.connected = REFUSE, False
        self.assertEqual(p.reboots, 1)                                     # Wi-Fi never worked for six hours

    def test_the_restart_may_be_used_again_after_six_good_hours(self):
        p = self.pi(cure="restart")
        p.watch(8 * 3600)
        p.fault, p.connected = REFUSE, False
        p.watch(2 * 3600)
        self.assertEqual(p.reboots, 2)
        self.assertTrue(p.connected)

    def test_never_restarts_where_the_disk_forgets(self):
        """raspi-config's Overlay File System: the mark would be gone after the restart, and the next one would follow
        20 minutes later, for ever (QA review, 26 Dec 2026)."""
        p = self.pi()
        p.lasting = False
        steps = p.watch(86400)
        self.assertEqual(p.reboots, 0)
        self.assertEqual(self.names(steps)[:2], ["reset", "reload"])       # the resets still run
        self.assertTrue(any("Overlay File System" in s for s in p.logs))
        self.assertEqual(sum("unplug" in s for s in p.said), 1)

    def test_which_disks_forget(self):
        plain = "/dev/mmcblk0p2 / ext4 rw 0 0\ntmpfs /run tmpfs rw 0 0\n/dev/mmcblk0p1 /boot/firmware vfat rw 0 0\n"
        overlay = "overlayroot / overlay rw,lowerdir=/x,upperdir=/y 0 0\n/dev/mmcblk0p2 /media/root-ro ext4 ro 0 0\n"
        mark = wr.WifiRecovery.REBOOT_MARK
        self.assertTrue(wr.survives_restart(mark, plain))
        self.assertFalse(wr.survives_restart("/run/x", plain))
        self.assertTrue(wr.survives_restart("/running/x", plain))          # not under /run
        self.assertFalse(wr.survives_restart(mark, overlay))
        self.assertTrue(wr.survives_restart(mark, overlay + "/dev/sda1 /var/lib/wavelens ext4 rw 0 0\n"))
        self.assertFalse(wr.survives_restart(mark, plain + "overlay / overlay rw 0 0\n"))       # mounted over it
        self.assertFalse(wr.survives_restart(mark, ""))                    # can't tell: don't rely on it

    def test_a_restart_that_is_held_off_does_not_stop_the_resets(self):
        p = self.pi()
        p.held_off = True
        steps = self.names(p.watch(6 * 3600))
        self.assertEqual(steps[:3], ["reset", "reload", "restart"])
        self.assertEqual(p.reboots, 1)                                     # asked for once, not every half hour
        self.assertIn("reset", steps[3:])
        self.assertIn("wifi: the restart didn't happen; going on without it", p.logs)

    def test_a_restart_that_cannot_be_recorded_does_not_happen(self):
        p = self.pi()
        with open(os.path.join(self.tmp, "lib"), "w") as f:
            f.write("a file where the folder should be")
        self.assertNotIn("restart", self.names(p.watch(86400)))
        self.assertEqual(p.reboots, 0)

    # -- when not to restart
    def test_not_with_a_phone_connected_then_once_it_has_gone(self):
        p = self.pi(cure="restart")
        p.phone = True
        self.assertNotIn("restart", self.names(p.watch(3 * 3600)))
        self.assertTrue(any("once no phone is connected" in s for s in p.said))
        p.phone = False
        self.assertIn("restart", self.names(p.watch(3600)))

    def test_not_when_online_over_a_cable_or_switched_off(self):
        p = self.pi()
        p.wired = True
        self.assertNotIn("restart", self.names(p.watch(86400)))
        p = self.pi(mode="norestart")
        self.assertNotIn("restart", self.names(p.watch(86400)))

    def test_switched_off_altogether(self):
        p = self.pi(mode="0")
        self.assertEqual(p.watch(86400), [])
        self.assertEqual(p.calls, [])

    def test_waits_for_an_update_and_for_a_join_from_the_app(self):
        for attr in ("update", "busy"):
            p = self.pi(cure="reset")
            setattr(p, attr, True)
            self.assertEqual(p.watch(3600), [], attr)
            self.assertEqual((p.calls, p.said), ([], []), attr)
            setattr(p, attr, False)
            self.assertEqual(self.names(p.watch(600)), ["reset"], attr)

    # -- awkward moments
    def test_connects_between_the_look_and_the_step(self):
        p = self.pi()
        p.watch(140)
        real, looks = p.run, []

        def run(argv, timeout):
            if argv[-1] == "dev" and p.w._refusals("wlan0"):
                looks.append(1)
                if len(looks) == 2:
                    p.connected = True
            return real(argv, timeout)
        p.pass_time(120)
        p.w.run = run
        self.assertIsNone(p.w.step(p.t))
        self.assertEqual(len(looks), 2)
        self.assertEqual(p.calls, [])

    def test_bridge_stopped_in_the_middle_of_a_step(self):
        """Killed after the interface was taken away: the next bridge gives it back first."""
        p = self.pi(cure="reset")
        real = p.sleep

        def die(s):
            if not p.managed:
                raise KeyboardInterrupt
            real(s)
        p.w.sleep = die
        p.w._put_back = lambda iface: (_ for _ in ()).throw(KeyboardInterrupt)     # and no time to clean up
        with self.assertRaises(KeyboardInterrupt):
            p.watch(3600)
        self.assertFalse(p.managed)
        p.start()
        p.watch(60)
        self.assertTrue(p.managed and p.up)

    def test_chip_does_not_come_back_after_a_reload(self):
        """openwrt/openwrt issue 23069: straight on to the restart, with no more reloads of a dead chip."""
        p = self.pi()
        p.comes_back = False
        steps = p.watch(1500)
        self.assertEqual(self.names(steps)[:3], ["reset", "reload", "restart"])

    def test_usb_adapter_is_reset_but_its_driver_is_left_alone(self):
        p = self.pi(driver="mt76x2u")
        p.phone = True
        self.assertEqual(set(self.names(p.watch(6 * 3600))), {"reset"})
        self.assertFalse(any("modprobe" in c for c in p.calls))
        p.exists = False                                                   # and pulling it out isn't a fault
        p.phone = False
        self.assertEqual(p.watch(6 * 3600), [])

    def test_a_failed_join_from_the_app_brings_the_reset_forward(self):
        p = self.pi(cure="reset")
        p.pass_time(100)                                                   # three refusals, not yet two minutes
        self.assertIsNone(p.w.step(p.t))
        self.assertTrue(p.w.refusing())
        self.assertEqual(p.w.step(p.t), "reset")

    def test_refusing_is_only_about_now(self):
        p = self.pi()
        p.watch(100)
        p.fault = []                                                       # out of range since
        p.pass_time(200)
        self.assertFalse(p.w.refusing())
        self.assertFalse(self.pi(fault=WRONG_PASSWORD).w.refusing())


if __name__ == "__main__":
    unittest.main()
