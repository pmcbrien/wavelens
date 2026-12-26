"""Keeping the RTL-SDRs on USB (radio_power.py): power hold, staggered starts, backoff, bus settle, rescue.

    python3 -m unittest companion/pi/tests/test_radio_power.py
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import radio_power as rp  # noqa: E402


class PowerTest(unittest.TestCase):
    def test_dip_holds_low_then_ends(self):
        v = {"now": False}
        p = rp.Power(hold_s=30, reader=lambda: v["now"])
        self.assertIsNone(p.poll(0))
        v["now"] = True
        self.assertEqual(p.poll(10), "low")
        v["now"] = False
        self.assertIsNone(p.poll(20))               # still inside the hold
        self.assertTrue(p.low(39))
        self.assertEqual(p.poll(41), "ok")

    def test_repeated_dips_double_the_hold(self):
        v = {"now": True}
        p = rp.Power(hold_s=30, max_hold_s=100, reader=lambda: v["now"])
        p.poll(0); v["now"] = False; p.poll(31)     # first spell: 30 s
        v["now"] = True; p.poll(60)                 # again within 10 min: 60 s
        self.assertEqual(p.hold, 60)
        v["now"] = False; p.poll(121); v["now"] = True; p.poll(130)
        self.assertEqual(p.hold, 100)               # capped
        self.assertEqual(p.dips, 3)

    def test_ok_for_waits_after_a_dip(self):
        v = {"now": True}
        p = rp.Power(hold_s=30, reader=lambda: v["now"])
        self.assertTrue(p.ok_for(10, 0))            # never dipped
        p.poll(0)
        self.assertFalse(p.ok_for(10, 35))
        self.assertTrue(p.ok_for(10, 41))

    def test_reads_pi5_hwmon(self):
        files = {"/sys/class/hwmon/hwmon3/name": "rpi_volt\n", "/sys/class/hwmon/hwmon3/in0_lcrit_alarm": "1\n"}
        orig = rp.glob.glob
        rp.glob.glob = lambda pat: ["/sys/class/hwmon/hwmon3"] if "hwmon" in pat else orig(pat)
        try:
            self.assertTrue(rp.read_undervoltage(read=files.get, run=lambda *a: None))
        finally:
            rp.glob.glob = orig

    def test_reads_get_throttled_bit0(self):
        orig = rp.glob.glob
        rp.glob.glob = lambda pat: [] if "hwmon" in pat else orig(pat)
        try:
            self.assertTrue(rp.read_undervoltage(read=lambda p: None, run=lambda a, t: "throttled=0x50005\n"))
            self.assertFalse(rp.read_undervoltage(read=lambda p: None, run=lambda a, t: "throttled=0x50000\n"))
            self.assertIsNone(rp.read_undervoltage(read=lambda p: None, run=lambda a, t: None))
        finally:
            rp.glob.glob = orig


class GateTest(unittest.TestCase):
    def make(self, low=False):
        clock = {"t": 100.0}
        slept = []

        def sleep(s):
            slept.append(round(s, 2)); clock["t"] += s
        power = rp.Power(reader=lambda: None)
        if low:
            power.low_until = 1e9
        return rp.StartGate(power, gap_s=2.5, low_gap_s=6.0, sleep=sleep, clock=lambda: clock["t"]), clock, slept

    def test_second_dongle_waits_its_turn(self):
        g, clock, slept = self.make()
        g.wait("A")
        clock["t"] += 1.0
        g.wait("B")
        self.assertEqual(slept, [1.5])

    def test_same_dongle_restart_is_not_delayed(self):
        g, clock, slept = self.make()
        g.wait("A"); g.wait("A")
        self.assertEqual(slept, [])

    def test_low_power_widens_the_gap(self):
        g, clock, slept = self.make(low=True)
        g.wait("A"); g.wait("B")
        self.assertEqual(slept, [6.0])

    def test_device_of(self):
        self.assertEqual(rp.device_of("rtl_power -f 150M:174M:12.5k -d 28984051 -i 1 -"), "28984051")
        self.assertEqual(rp.device_of("rtl_433 -F json -d :47126640 -f 433.92M"), "47126640")
        self.assertEqual(rp.device_of("python3 rx.py --args rtl=47126640 -S 960000"), "47126640")
        self.assertEqual(rp.device_of("rtl_fm -f 155M -"), "")


class BackoffTest(unittest.TestCase):
    def test_grows_and_resets(self):
        b = rp.Backoff()
        self.assertEqual([b.after("A", 0.3) for _ in range(7)], [1, 2, 4, 8, 16, 30, 30])
        self.assertEqual(b.after("A", 15.0), 0.0)
        self.assertEqual(b.after("A", 0.3), 1)
        self.assertEqual(b.after("B", 0.3), 1)      # per dongle


class SettleTest(unittest.TestCase):
    def test_waits_for_a_late_dongle(self):
        clock = {"t": 0.0}
        seq = [{"A": "1-5"}] * 4 + [{"A": "1-6", "B": "3-4"}] * 30

        def snap():
            return seq[min(int(clock["t"] * 2), len(seq) - 1)]

        def sleep(s):
            clock["t"] += s
        self.assertTrue(rp.settle(snap, quiet_s=4, timeout_s=20, sleep=sleep, clock=lambda: clock["t"]))
        self.assertGreaterEqual(clock["t"], 6.0)    # did not plan with the first, half-enumerated view

    def test_gives_up_on_a_bus_that_keeps_changing(self):
        clock = {"t": 0.0}

        def sleep(s):
            clock["t"] += s
        self.assertFalse(rp.settle(lambda: {"A": str(clock["t"])}, quiet_s=4, timeout_s=10, sleep=sleep, clock=lambda: clock["t"]))


# /proc/self/mountinfo of a Pi running from its SD card, and of one running from a USB SSD
SD_ROOT = ("21 1 179:2 / / rw,noatime shared:1 - ext4 /dev/mmcblk0p2 rw\n"
           "30 21 179:1 / /boot/firmware rw,relatime shared:9 - vfat /dev/mmcblk0p1 rw\n"
           "25 21 0:23 / /run rw,nosuid shared:2 - tmpfs tmpfs rw\n")
SSD_ROOT = SD_ROOT.replace("179:", "8:").replace("mmcblk0p", "sda")


class FakeSys:
    """A tiny /sys/bus/usb/devices for the rescue: two controllers, a dongle on each, a port state per port."""

    def __init__(self):
        self.dir = tempfile.mkdtemp()
        self.plat = os.path.join(self.dir, "platform")
        self.root = os.path.join(self.dir, "devices")
        os.makedirs(self.root)
        self.writes = []
        self.state = {"1-1": "configured", "3-1": "configured"}
        self.files = {"/proc/self/mountinfo": SD_ROOT,       # absolute paths outside this fake sysfs
                      "/proc/self/mounts": "/dev/mmcblk0p2 / ext4 rw,noatime 0 0\n"}
        for ctrl, buses in (("xhci-hcd.0", (1, 2)), ("xhci-hcd.1", (3, 4))):
            cdir = os.path.join(self.plat, ctrl)
            os.makedirs(os.path.join(self.plat, "driver"), exist_ok=True)
            for b in buses:
                os.makedirs(os.path.join(cdir, f"usb{b}"))
                os.symlink(os.path.join(cdir, f"usb{b}"), os.path.join(self.root, f"usb{b}"))
            os.symlink(os.path.join(self.plat, "driver"), os.path.join(cdir, "driver"))
        self.plug("1-1", "47126640")
        self.plug("3-1", "28984051")

    def plug(self, port, sn):
        d = os.path.join(self.root, port)
        os.makedirs(d, exist_ok=True)
        for k, v in (("idVendor", "0bda"), ("idProduct", "2838"), ("serial", sn)):
            with open(os.path.join(d, k), "w") as f:
                f.write(v + "\n")
        self.state[port] = "configured"

    def plug_other(self, port, vid, pid, cls="00"):
        """Something that is not an RTL-SDR."""
        d = os.path.join(self.root, port)
        os.makedirs(d, exist_ok=True)
        for k, v in (("idVendor", vid), ("idProduct", pid), ("bDeviceClass", cls)):
            with open(os.path.join(d, k), "w") as f:
                f.write(v + "\n")
        self.state[port] = "configured"

    def boot_from_ssd(self, port):
        """The Pi runs from a USB SSD on port."""
        self.plug_other(port, "0781", "5581")
        self.files["/proc/self/mountinfo"] = SSD_ROOT
        for part in ("sda1", "sda2"):
            self.files[f"/sys/class/block/{part}/dev"] = "8:%s\n" % part[-1]

    def drop_ssd(self, port, state):
        """The SSD falls off the bus while it is mounted: the mounts stay, its block devices go."""
        self.unplug(port, state)
        for part in ("sda1", "sda2"):
            del self.files[f"/sys/class/block/{part}/dev"]

    def unplug(self, port, state):
        import shutil
        shutil.rmtree(os.path.join(self.root, port))
        self.state[port] = state

    def read(self, path):
        if path.endswith("/state"):
            for port, st in self.state.items():
                if path == rp.port_sysfs(port, self.root) + "/state":
                    return st + "\n"
            return None
        if path.startswith(("/proc/", "/sys/")):
            return self.files.get(path)
        try:
            with open(path) as f:
                return f.read()
        except OSError:
            return None

    def write(self, path, value):
        self.writes.append((path.replace(self.dir, ""), value))
        return True

    def io(self, logs):
        return {"read": self.read, "write": self.write, "run": lambda a, t: "", "sleep": lambda s: None,
                "realpath": os.path.realpath, "log": logs.append}


class RescueTest(unittest.TestCase):
    def setUp(self):
        self.fs = FakeSys()
        self.logs = []
        self.r = rp.PortRescue(None, self.fs.io(self.logs), root=self.fs.root, uhubctl=False)
        self.r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 0)

    def test_rtl_ports_and_paths(self):
        self.assertEqual(rp.rtl_ports(self.fs.root, self.fs.read), {"47126640": "1-1", "28984051": "3-1"})
        self.assertTrue(rp.port_sysfs("3-1", "/s").endswith("/usb3/3-0:1.0/usb3-port1"))
        self.assertTrue(rp.port_sysfs("1-1.2", "/s").endswith("/1-1/1-1:1.0/1-1-port2"))
        self.assertTrue(rp.controller_of("3-1", self.fs.root).endswith("xhci-hcd.1"))

    def test_keeps_dongles_awake(self):
        self.assertTrue(any(p.endswith("/1-1/power/control") and v == "on" for p, v in self.fs.writes))
        self.assertTrue(any(p.endswith("/3-1/power/control") and v == "on" for p, v in self.fs.writes))

    def test_hung_dongle_gets_the_ladder(self):
        self.fs.unplug("3-1", "powered")            # connected but never enumerated: the bench failure
        self.r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 1)
        self.assertEqual(self.r.step(5), [])        # not yet: give the kernel its own retries first
        self.assertEqual(self.r.step(12), ["relink 3-1"])
        self.assertEqual(self.r.step(20), [])       # backing off
        self.assertEqual(self.r.step(45), ["reset xhci-hcd.1"])
        names = [v for p, v in self.fs.writes if p.endswith(("/unbind", "/bind"))]
        self.assertEqual(names, ["xhci-hcd.1", "xhci-hcd.1"])
        self.assertFalse(self.r.exhausted())        # the bridge's reboot waits for the rungs here
        self.assertEqual(self.r.step(170), ["relink 3-1"])     # no switchable hub: rung 3 falls back to re-link
        self.assertTrue(self.r.exhausted())         # all tried and it is still gone: the reboot may have its turn
        self.fs.plug("3-1", "28984051")
        self.assertEqual(self.r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 200), ["28984051"])
        self.assertEqual(self.r.gone, {})
        self.assertFalse(self.r.exhausted())
        self.assertIn("is back", self.logs[-1])

    def test_never_resets_a_controller_a_working_device_shares(self):
        self.fs.plug("3-2", "99999999")             # a second dongle on the same controller, working
        self.r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 0)
        self.fs.unplug("3-1", "powered")
        self.r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 1)
        self.r.step(12)
        self.assertEqual(self.r.step(45), ["relink 3-1"])      # not a controller reset
        self.assertFalse(any(p.endswith("/unbind") for p, _ in self.fs.writes))

    def test_unplugged_dongle_gets_only_a_light_relink(self):
        self.fs.unplug("3-1", "not attached")
        self.r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 1)
        self.assertEqual(self.r.step(12), ["relink 3-1"])
        self.assertEqual(self.r.step(60), [])
        self.assertEqual(self.r.step(320), ["relink 3-1"])
        self.assertFalse(any(p.endswith("/unbind") for p, _ in self.fs.writes))

    def test_waits_for_good_power(self):
        v = {"now": True}
        power = rp.Power(hold_s=30, reader=lambda: v["now"])
        r = rp.PortRescue(power, self.fs.io(self.logs), root=self.fs.root, uhubctl=False)
        r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 0)
        self.fs.unplug("3-1", "powered")
        r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 1)
        power.poll(1)
        self.assertEqual(r.step(12), [])            # under-voltage: a rescue now only fails again
        v["now"] = False
        self.assertEqual(r.step(35), [])            # hold still on
        self.assertEqual(r.step(42), ["relink 3-1"])  # ten good seconds after the hold

    def test_finds_a_stuck_port_it_never_saw_a_dongle_on(self):
        # the bench case: the dongle dropped before the bridge started, so no serial was ever remembered
        logs = []
        io = self.fs.io(logs)
        io["stuck"] = lambda root, read: ["3-1"]
        self.fs.unplug("3-1", "default")
        r = rp.PortRescue(None, io, root=self.fs.root, uhubctl=False)
        r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 0)
        self.assertIn("@3-1", r.gone)
        self.assertEqual(r.step(12), ["relink 3-1"])
        r.stuck = lambda root, read: []                       # the port is free again
        r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 20)
        self.assertEqual(r.gone, {})
        self.assertTrue(any("no longer stuck" in l for l in logs))
        for t in (22, 24, 26):                                # it used to come back as "gone" and be logged
            r.remember(rp.rtl_ports(self.fs.root, self.fs.read), t)     # as freed again every two seconds
        self.assertEqual(r.gone, {})
        self.assertEqual(sum("no longer stuck" in l for l in logs), 1)

    def test_stuck_ports_reads_port_states(self):
        d = tempfile.mkdtemp()
        for port, st in (("usb3/3-0:1.0/usb3-port1", "default"), ("usb3/3-0:1.0/usb3-port2", "not attached"),
                         ("usb1/1-0:1.0/usb1-port1", "configured"), ("1-1/1-1:1.0/1-1-port3", "powered")):
            os.makedirs(os.path.join(d, port))
            with open(os.path.join(d, port, "state"), "w") as f:
                f.write(st + "\n")
        self.assertEqual(sorted(rp.stuck_ports(d)), ["1-1.3", "3-1"])

    def test_port_writes_run_in_the_background_one_at_a_time(self):
        jobs = []
        io = self.fs.io(self.logs)
        io["bg"] = jobs.append
        r = rp.PortRescue(None, io, root=self.fs.root, uhubctl=False)
        r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 0)
        self.fs.unplug("3-1", "powered")
        r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 1)
        before = len(self.fs.writes)
        self.assertEqual(r.step(12), ["relink 3-1"])
        self.assertEqual(len(self.fs.writes), before)          # nothing written on the caller's thread
        self.assertEqual(r.step(45), [])                       # the last step hasn't finished: wait
        jobs.pop()()
        self.assertTrue(self.fs.writes[-1][0].endswith("usb3-port1/disable"))
        self.assertEqual(r.step(45), ["reset xhci-hcd.1"])

    def test_tells_the_phone_once_when_software_cant_help(self):
        said = []
        io = self.fs.io(self.logs)
        io["notify"] = said.append
        r = rp.PortRescue(None, io, root=self.fs.root, uhubctl=False)
        r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 0)
        self.fs.unplug("3-1", "powered")
        r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 1)
        t = 12
        for _ in range(5):
            r.step(t); t = r.gone["28984051"]["next"]
        self.assertEqual(len(said), 1)
        self.assertIn("Unplug it", said[0])

    def test_uhubctl_only_for_external_hubs(self):
        pi5 = ("Current status for hub 3 [1d6b:0002 Linux xhci-hcd xHCI Host Controller xhci-hcd.1, USB 2.00, 2 ports, ppps]\n"
               "  Port 1: 0503 power highspeed enable connect [0bda:2838 Nooelec NESDR SMArt v5 28984051]\n")
        hub = pi5 + "Current status for hub 1-1 [2109:2817 VIA Labs USB2.0 Hub, USB 2.10, 4 ports, ppps]\n"
        for out, want in ((pi5, False), (hub, True), ("No compatible devices detected!\n", False), (None, False)):
            io = self.fs.io(self.logs); io["run"] = lambda a, t, out=out: out
            self.assertEqual(rp.PortRescue(None, io, root=self.fs.root).uhubctl_ok(), want)

    PI5_PINS = ("41: a2    pu | hi // SD_CDET_N/GPIO41 = input\n"
                "42: a2    pd | hi // USB_VBUS_EN/GPIO42 = VBUS_EN1\n"
                "43: a2    pu | hi // USB_OC_N/GPIO43 = VBUS_OC1\n")

    def pi5(self, pins=None, said=None):
        """A rescue on a Pi 5: pinctrl knows the USB power pin. Returns it and the commands it runs."""
        ran = []
        io = self.fs.io(self.logs)
        io["run"] = lambda a, t: (ran.append(a), (pins or self.PI5_PINS) if a == ["pinctrl", "get"] else "")[1]
        if said is not None:
            io["notify"] = said.append
        r = rp.PortRescue(None, io, root=self.fs.root, uhubctl=False)
        r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 0)
        return r, ran

    def ladder(self, r, n=12):
        """The hung dongle stays gone for n steps; returns what the rescue did."""
        t, acts = 12, []
        for _ in range(n):
            acts += r.step(t)
            t = r.gone["28984051"]["next"]
        return acts

    def cuts(self, ran):
        return [a for a in ran if a[:2] == ["pinctrl", "set"] or (a[0] == "uhubctl" and "-a" in a)]

    def test_pi5_never_cuts_power_to_a_usb_boot_drive(self):
        """Review of 26 Dec 2026: the power pin feeds every socket, so the drive the Pi runs from went off too."""
        said = []
        self.fs.boot_from_ssd("2-1")
        r, ran = self.pi5(said=said)
        self.fs.unplug("3-1", "powered")
        r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 1)
        acts = self.ladder(r)
        self.assertEqual(self.cuts(ran), [])
        self.assertEqual(acts[:3], ["relink 3-1", "reset xhci-hcd.1", "relink 3-1"])   # its controller has nothing else on it
        self.assertEqual(len(said), 1)              # the phone is still told to replug
        r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 9999)
        self.assertTrue(r.exhausted())              # and the reboot, an orderly one, may have its turn

    def test_pi5_never_cuts_power_with_anything_but_dongles_on_usb(self):
        for name, vid, pid in (("network adapter", "0bda", "8153"), ("Spotter", "303a", "1001"),
                               ("HackRF", "1d50", "6089"), ("keyboard", "046d", "c31c")):
            with self.subTest(name):
                self.setUp()
                self.fs.plug_other("1-2", vid, pid)
                r, ran = self.pi5()
                self.fs.unplug("3-1", "powered")
                r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 1)
                self.ladder(r)
                self.assertEqual(self.cuts(ran), [])

    def test_pi5_never_cuts_power_while_a_mounted_drive_is_off_the_bus(self):
        """The boot drive itself dropped off: nothing on USB shows it, only the mount without a block device."""
        self.fs.boot_from_ssd("2-1")
        r, ran = self.pi5()
        self.fs.unplug("3-1", "powered")
        self.fs.drop_ssd("2-1", "not attached")
        r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 1)
        self.ladder(r)
        self.assertEqual(self.cuts(ran), [])
        self.assertFalse(any(p.endswith("/unbind") for p, _ in self.fs.writes))

    def test_a_dongle_behind_a_hub_still_gets_its_power_cycle(self):
        self.fs.unplug("3-1", "not attached")
        self.fs.plug_other("1-1", "2109", "3431", cls="09")
        self.fs.plug("1-1.2", "28984051")
        r, ran = self.pi5()
        r._uhubctl = True
        self.fs.unplug("1-1.2", "powered")
        r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 1)
        self.assertEqual(self.ladder(r, 3), ["relink 1-1.2", "relink 1-1.2", "cycle 1-1.2"])

    def test_pi4_hub_power_cycle_spares_a_drive_on_the_other_bus(self):
        """A Pi 4's four sockets share one power switch: the dongle is on hub 1-1, a USB 3 drive on bus 2."""
        self.fs.unplug("3-1", "not attached")
        self.fs.plug_other("1-1", "2109", "3431", cls="09")
        self.fs.plug("1-1.2", "28984051")
        self.fs.boot_from_ssd("2-1")
        r, ran = self.pi5()
        r._uhubctl = True
        self.fs.unplug("1-1.2", "powered")
        r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 1)
        self.assertEqual(set(self.ladder(r)), {"relink 1-1.2"})
        self.assertEqual(sum("not cutting USB power" in s and "0781:5581" in s for s in self.logs), 1)   # said once
        self.assertEqual(self.cuts(ran), [])

    def test_a_drive_the_kernel_is_resetting_is_not_a_stuck_dongle(self):
        """While the kernel resets a drive (or its hub) the port says "default", like a hung dongle's: no re-link."""
        for cls in ("00", "09"):
            with self.subTest(cls):
                self.setUp()
                self.fs.plug_other("2-1", "0781", "5581", cls=cls)
                io = self.fs.io(self.logs)
                io["stuck"] = lambda root, read: ["2-1"]
                r = rp.PortRescue(None, io, root=self.fs.root, uhubctl=False)
                r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 0)
                self.fs.state["2-1"] = "default"
                r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 1)
                self.assertEqual(r.gone, {})
                self.assertEqual(r.step(60), [])

    def test_a_drive_on_the_dongles_old_port_is_left_alone(self):
        self.fs.unplug("3-1", "not attached")
        self.fs.plug_other("3-1", "0781", "5581")
        self.fs.state["3-1"] = "default"
        self.r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 1)
        self.assertEqual(self.r.step(60), [])

    def test_unreadable_mounts_mean_no_cut(self):
        del self.fs.files["/proc/self/mountinfo"]
        self.assertTrue(rp.power_cut_blocked(self.fs.root, self.fs.read))

    def test_root_without_an_initramfs(self):
        self.fs.files["/proc/self/mountinfo"] = "21 1 8:2 / / rw shared:1 - ext4 /dev/root rw\n"
        self.assertTrue(rp.mounted_drive_lost(self.fs.read))
        self.fs.files["/sys/dev/block/8:2/dev"] = "8:2\n"
        self.assertFalse(rp.mounted_drive_lost(self.fs.read))

    def test_tells_once_after_the_ladder_and_keeps_trying(self):
        self.fs.unplug("3-1", "powered")
        self.r.remember(rp.rtl_ports(self.fs.root, self.fs.read), 1)
        t = 12
        for _ in range(4):
            self.assertTrue(self.r.step(t)); t = self.r.gone["28984051"]["next"]
        self.assertEqual(sum("has not come back" in l for l in self.logs), 1)
        self.assertTrue(self.r.step(t))             # every 15 min from here, for good


class BootRecoveryTest(unittest.TestCase):
    """A car start: the supply sags while the engine cranks and a dongle fails to enumerate at power-on."""

    KLOG = ("usb 3-1: new high-speed USB device number 2 using xhci-hcd\n"
            "usb usb3-port1: Cannot enable. Maybe the USB cable is bad?\n" * 4)

    def setUp(self):
        self.fs = FakeSys()
        self.fs.unplug("3-1", "not attached")            # 28984051 never came up
        self.t = {"now": 1000.0}
        self.logs, self.told, self.reboots = [], [], []
        self.stamp = os.path.join(tempfile.mkdtemp(), "usb-boot-recovery.json")
        self.comes_back = True
        self.uptime, self.env, self.updating = 40.0, {}, False
        self.klog = self.KLOG

    def write(self, path, value):
        self.fs.writes.append((path.replace(self.fs.dir, ""), value))
        if path.endswith("/bind") and self.comes_back:   # the reset brings the dongle back
            self.fs.plug("3-1", "28984051")
        return True

    def sleep(self, s):
        self.t["now"] += s

    def rec(self, power=None):
        io = {"read": self.fs.read, "write": self.write, "run": lambda a, t: self.klog, "sleep": self.sleep,
              "clock": lambda: self.t["now"], "wall": lambda: self.t["now"] + 1.7e9, "realpath": os.path.realpath,
              "log": self.logs.append, "notify": self.told.append, "reboot": lambda: self.reboots.append(1),
              "uptime": lambda: self.uptime, "updating": lambda: self.updating,
              "env": lambda k, d=None: self.env.get(k, d),
              "known": lambda present: set(present) | {"47126640", "28984051"}}
        return rp.BootRecovery(power, io, root=self.fs.root, stamp=self.stamp)

    def resets(self):
        return [w for w in self.fs.writes if w[0].endswith(("/unbind", "/bind"))]

    def test_controller_reset_brings_it_back(self):
        self.assertEqual(self.rec().run(), "recovered")
        self.assertEqual(self.resets(), [("/platform/driver/unbind", "xhci-hcd.1"), ("/platform/driver/bind", "xhci-hcd.1")])
        self.assertEqual(self.reboots, [])
        self.assertTrue(any("back after the controller reset" in s for s in self.logs))

    def test_reboots_once_then_never_loops(self):
        self.comes_back = False
        self.assertEqual(self.rec().run(), "rebooting")
        self.assertEqual(len(self.reboots), 1)
        self.t["now"] += 60                               # the boot the reboot leads to: still missing
        self.assertEqual(self.rec().run(), "held: this start was already the reboot for it")
        self.assertEqual(len(self.reboots), 1)
        self.assertTrue(self.told and "Unplug it" in self.told[-1])

    def test_stops_rebooting_for_a_dead_dongle(self):
        self.comes_back = False
        for _ in range(2):                                # two car starts a few hours apart, neither reboot helped
            self.assertEqual(self.rec().run(), "rebooting")
            self.t["now"] += 60
            self.rec().run()
            self.t["now"] += 4 * 3600
        out = self.rec().run()
        self.assertTrue(out.startswith("held: 2 reboots in a row"), out)
        self.assertEqual(len(self.reboots), 2)
        self.fs.plug("3-1", "28984051")                   # replugged: counting starts afresh
        self.assertEqual(self.rec().run(), "all here")
        self.fs.unplug("3-1", "not attached")
        self.assertEqual(self.rec().run(), "rebooting")

    def test_a_good_recovery_reboot_does_not_block_the_next_start(self):
        self.comes_back = False
        self.assertEqual(self.rec().run(), "rebooting")
        self.fs.plug("3-1", "28984051")                   # the reboot worked
        self.t["now"] += 60
        self.assertEqual(self.rec().run(), "all here")
        self.fs.unplug("3-1", "not attached")             # a quick stop and start ten minutes later: same again
        self.t["now"] += 600
        self.assertEqual(self.rec().run(), "rebooting")

    def test_unplugged_on_purpose_does_nothing(self):
        self.klog = "usb 1-1: new high-speed USB device number 2 using xhci-hcd\n"
        self.assertEqual(self.rec().run(), "no USB errors")
        self.assertEqual(self.resets(), [])
        self.assertEqual(self.reboots, [])

    def test_only_right_after_power_on(self):
        self.uptime = 900.0                               # the bridge restarted later (an update): not a cold start
        self.assertEqual(self.rec().run(), "late")
        self.assertEqual(self.fs.writes, [])

    def test_all_here(self):
        self.fs.plug("3-1", "28984051")
        self.assertEqual(self.rec().run(), "all here")

    def test_reboot_can_be_turned_off_and_waits_for_updates(self):
        self.comes_back = False
        self.env["WAVELENS_USB_REBOOT"] = "0"
        self.assertEqual(self.rec().run(), "held: WAVELENS_USB_REBOOT=0")
        self.env.clear()
        self.updating = True
        self.assertEqual(self.rec().run(), "held: an update is being installed")
        self.assertEqual(self.reboots, [])
        self.assertEqual(len(self.resets()), 4)           # the controller reset was still tried each time

    def test_waits_for_steady_power(self):
        class P:
            def __init__(s, until): s.until = until
            def ok_for(s, secs, now=None): return now >= s.until
            def low(s, now=None): return now < s.until
        wall0 = self.t["now"] + 1.7e9
        self.assertEqual(self.rec(P(wall0 + 12)).run(), "recovered")
        self.assertGreaterEqual(self.t["now"] + 1.7e9, wall0 + 12)    # it slept until the supply was steady

    def test_never_resets_the_controller_a_boot_drive_is_on(self):
        """A Pi 4 has one controller for all its sockets: unbinding it took the drive away from the running Pi."""
        self.fs.boot_from_ssd("4-1")                      # the same controller as 3-1
        self.assertEqual(self.rec().run(), "rebooting")   # an orderly reboot instead
        self.assertEqual(self.resets(), [])
        self.assertTrue(any("not resetting" in s and "0781:5581" in s for s in self.logs))

    def test_resets_a_controller_the_boot_drive_is_not_on(self):
        self.fs.boot_from_ssd("2-1")
        self.assertEqual(self.rec().run(), "recovered")
        self.assertEqual({v for _, v in self.resets()}, {"xhci-hcd.1"})

    def test_a_working_dongle_does_not_stop_the_reset(self):
        self.fs.plug("3-2", "99999999")                   # a reboot would drop it for longer
        self.assertEqual(self.rec().run(), "recovered")

    def test_no_reset_while_a_mounted_drive_is_off_the_bus(self):
        self.fs.boot_from_ssd("2-1")
        self.fs.drop_ssd("2-1", "not attached")
        self.rec().run()
        self.assertEqual(self.resets(), [])

    def test_enum_failed_ports(self):
        klog = ("usb 1-2: device not accepting address 7, error -71\n"
                "usb 1-2: device descriptor read/64, error -110\n"
                "usb usb3-port2: Cannot enable. Maybe the USB cable is bad?\n"
                "usb usb3-port2: unable to enumerate USB device\n"
                "usb 1-1-port3: Cannot enable. Maybe the USB cable is bad?\n"
                "usb 1-1-port3: attempt power cycle\n"
                "usb 3-1: device not accepting address 9, error -71\n")      # once only: a blip, not a failure
        self.assertEqual(rp.enum_failed_ports(klog), ["1-1.3", "1-2", "3-2"])

    def test_no_clock_does_not_loop(self):
        """A Pi with no battery clock boots with an old wall time: the recovery reboot's start must still hold."""
        self.comes_back = False
        self.assertEqual(self.rec().run(), "rebooting")
        self.t["now"] -= 1.7e9                            # wall time back near 1970 on the next start
        self.assertEqual(self.rec().run(), "held: this start was already the reboot for it")
        self.assertEqual(len(self.reboots), 1)

    def test_no_reboot_where_the_disk_forgets_the_stamp(self):
        """raspi-config's Overlay File System, which the setup guide recommends in a car: the stamp is gone after the
        reboot, so every start would reboot again."""
        self.comes_back = False
        self.fs.files["/proc/self/mounts"] = ("/dev/mmcblk0p2 /media/root-ro ext4 ro 0 0\n"
                                              "overlayroot / overlay rw,lowerdir=/media/root-ro 0 0\n")
        self.assertIn("Overlay", self.rec().run())
        self.assertEqual(self.reboots, [])
        self.assertTrue(self.told and "Unplug it" in self.told[-1])
        self.assertEqual(len(self.resets()), 2)           # the controller reset is still tried

    def test_survives_restart(self):
        def on(mounts, path="/var/lib/wavelens/x.json"):
            return rp.survives_restart(path, lambda p: mounts)
        root = "/dev/mmcblk0p2 / ext4 rw 0 0\n"
        self.assertTrue(on(root))
        self.assertFalse(on("overlayroot / overlay rw 0 0\n"))
        self.assertTrue(on("overlayroot / overlay rw 0 0\n/dev/sda3 /var/lib/wavelens ext4 rw 0 0\n"))
        self.assertFalse(on(root + "tmpfs /var/lib tmpfs rw 0 0\n"))
        self.assertFalse(on(None))

    def test_dongle_moved_away_and_a_flaky_drive_came_up(self):
        """28984051 now lives on another computer; the drive on port 3-2 needed a second try, and is fine or is
        being reset by the kernel right now."""
        self.klog = "usb 3-2: device descriptor read/64, error -71\n" * 2
        self.fs.plug_other("3-2", "0781", "5581")
        for state in ("configured", "default"):
            self.fs.state["3-2"] = state
            self.assertEqual(self.rec().run(), "no USB errors")
        self.assertEqual(self.resets(), [])
        self.assertEqual(self.reboots, [])


if __name__ == "__main__":
    unittest.main()
