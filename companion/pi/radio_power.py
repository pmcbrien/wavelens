"""Keep the RTL-SDR dongles on USB, especially on a weak supply (companion/pi/radio_power.py).

A Pi 5 with two RTL-SDRs straight in its ports loses one of them when the supply sags or both tuners
power up in the same instant: the dongle drops off the bus, the kernel retries (error -71 / -110) and
gives up, and only a replug brought it back. This module is the bridge's answer, in four parts:

  Power       watches for under-voltage (Pi 5 hwmon rpi_volt, else vcgencmd get_throttled) and holds a
              "low" state for a while after each dip, longer when dips keep coming.
  StartGate   never lets two different dongles start streaming within a few seconds of each other (more
              when power is low), so their tuners' inrush never lands on the supply together.
  settle()    at start, waits until the USB bus stops changing before the radios are planned and opened.
  PortRescue  a dongle that left the bus is brought back the ways a Pi 5 can actually do it: re-link its
              port, then reset its USB controller when no working dongle shares it, then a hub power
              cycle where a hub can switch power. Backs off, waits for good power, never gives up. Power
              is only ever cut when RTL-SDRs are all there is on USB: never with a drive (the Pi may run from
              it), a network adapter, a Spotter or anything else plugged in (power_cut_blocked).
  BootRecovery  a dongle that failed to come up at power-on (a car start: the supply sags while it cranks)
              is never seen by PortRescue and the bridge's reboot waits ten minutes after a boot. Right
              after a cold start, when a known dongle is missing and the kernel logged its port failing,
              reset that USB controller (unless something that isn't an RTL-SDR is on it), and if that
              doesn't bring it back, reboot once.

Backoff keeps a tool that fails at once (its dongle gone) from being restarted every second for hours.
Everything here takes its file and command access through small callables so the tests run anywhere.
Receive only: nothing here transmits.
"""
from __future__ import annotations

import glob
import os
import re
import subprocess
import threading
import time

RTL_IDS = (("0bda", "2838"), ("0bda", "2832"))


# ---------------------------------------------------------------- power

def read_undervoltage(read=None, run=None) -> "bool | None":
    """True while the supply is under-voltage right now, False when it is fine, None when this board
    can't tell. Pi 5: /sys/class/hwmon/*/in0_lcrit_alarm of "rpi_volt". Older Pis: get_throttled bit 0."""
    read = read or _read
    for h in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        if (read(h + "/name") or "").strip() == "rpi_volt":
            v = (read(h + "/in0_lcrit_alarm") or "").strip()
            if v in ("0", "1"):
                return v == "1"
    run = run or _run
    out = run(["vcgencmd", "get_throttled"], 2.0) or ""
    if "throttled=" in out:
        try:
            return bool(int(out.split("=", 1)[1].strip(), 16) & 0x1)
        except ValueError:
            return None
    return None


class Power:
    """Under-voltage, smoothed. low() stays True for hold_s after the last dip; a dip within ten minutes
    of the previous low spell doubles the hold (up to max_hold_s), so a supply that keeps sagging keeps
    the load shed instead of flapping it back on every 30 s."""

    def __init__(self, hold_s: float = 30.0, max_hold_s: float = 600.0, reader=read_undervoltage):
        self.hold_s, self.max_hold_s, self.reader = hold_s, max_hold_s, reader
        self.hold = hold_s
        self.low_until = 0.0
        self.last_dip: "float | None" = None
        self.dips = 0                 # dips seen since start (for the log and the app)
        self.known = None             # None until the board has answered once
        self._was_low = False

    def poll(self, now: float) -> "str | None":
        """Read once. Returns "low" when a low spell starts, "ok" when it ends, else None."""
        v = self.reader()
        if v is not None:
            self.known = True
        if v:
            if not self.low(now):
                self.dips += 1
                if self.last_dip is not None and now - self.last_dip < 600.0:
                    self.hold = min(self.max_hold_s, self.hold * 2)
                else:
                    self.hold = self.hold_s
            self.last_dip = now
            self.low_until = now + self.hold
        low = self.low(now)
        if low != self._was_low:
            self._was_low = low
            return "low" if low else "ok"
        return None

    def low(self, now: "float | None" = None) -> bool:
        return (time.time() if now is None else now) < self.low_until

    def ok_for(self, s: float, now: "float | None" = None) -> bool:
        """Power has been fine for at least s seconds (a rescue during a dip only fails)."""
        now = time.time() if now is None else now
        return self.last_dip is None or now >= self.low_until + s


class StartGate:
    """Stagger radio starts: a dongle may start streaming only gap_s after a *different* dongle did
    (low_gap_s while power is low). Restarting the same dongle is not delayed: its own tuner is
    already powered. Thread-safe; waits are capped so a stuck clock can't hold a radio for ever."""

    def __init__(self, power: "Power | None" = None, gap_s: float = 2.5, low_gap_s: float = 6.0,
                 sleep=time.sleep, clock=time.time):
        self.power, self.gap_s, self.low_gap_s = power, gap_s, low_gap_s
        self.sleep, self.clock = sleep, clock
        self.lock = threading.Lock()
        self.last_dev, self.last_at = None, 0.0

    def wait(self, dev: str) -> float:
        """Block until dev may start; returns how long it waited."""
        dev = str(dev or "0")
        with self.lock:
            now = self.clock()
            gap = self.low_gap_s if (self.power and self.power.low(now)) else self.gap_s
            waited = 0.0
            if self.last_dev is not None and dev != self.last_dev:
                waited = max(0.0, min(gap, self.last_at + gap - now))
                if waited:
                    self.sleep(waited)
            self.last_dev, self.last_at = dev, self.clock()
            return waited


def device_of(cmd: str) -> str:
    """The dongle a radio command line names: rtl_* -d X / -d :X, OP25 --args rtl=X. "" if none."""
    parts = cmd.split()
    for i, p in enumerate(parts):
        if p == "-d" and i + 1 < len(parts):
            return parts[i + 1].lstrip(":")
        if p.startswith("rtl="):
            return p[4:]
        if "rtl=" in p and p.startswith("--args="):
            return p.split("rtl=", 1)[1].split(",")[0]
    return ""


class Backoff:
    """Per-dongle delay after a tool that exited at once (its dongle missing or not opening): 1, 2, 4 …
    up to 30 s; one run that lasts quick_s or more resets it."""

    def __init__(self, quick_s: float = 3.0, first_s: float = 1.0, max_s: float = 30.0):
        self.quick_s, self.first_s, self.max_s = quick_s, first_s, max_s
        self.cur: "dict[str, float]" = {}

    def after(self, key: str, ran_s: float) -> float:
        if ran_s >= self.quick_s:
            self.cur.pop(key, None)
            return 0.0
        d = self.cur.get(key, 0.0)
        d = self.first_s if d == 0.0 else min(self.max_s, d * 2)
        self.cur[key] = d
        return d


# ---------------------------------------------------------------- the bus

def rtl_ports(root: str = "/sys/bus/usb/devices", read=None) -> "dict[str, str]":
    """Serial -> sysfs port path ("3-1", "1-1.2") of each RTL-SDR on the bus now. Nothing is opened."""
    read = read or _read
    out = {}
    for d in sorted(glob.glob(root + "/*")):
        name = os.path.basename(d)
        if ":" in name or name.startswith("usb"):
            continue
        ids = ((read(d + "/idVendor") or "").strip(), (read(d + "/idProduct") or "").strip())
        if ids not in RTL_IDS:
            continue
        sn = (read(d + "/serial") or "").strip()
        out[sn or name] = name
    return out


def settle(snapshot, quiet_s: float = 4.0, timeout_s: float = 20.0, sleep=time.sleep, clock=time.time) -> bool:
    """Wait until snapshot() (e.g. serial -> bus address) is unchanged for quiet_s, at most timeout_s.
    At a cold start the dongles are still enumerating, and one that fails its first try (error -71)
    comes back a second later at a new address; planning and opening before that loses it."""
    start = clock()
    last, since = snapshot(), clock()
    while clock() - start < timeout_s:
        sleep(0.5)
        now = snapshot()
        if now != last:
            last, since = now, clock()
        elif clock() - since >= quiet_s:
            return True
    return False


def port_sysfs(port: str, root: str = "/sys/bus/usb/devices") -> "str | None":
    """The hub-port directory of a device path: "3-1" -> .../usb3/3-0:1.0/usb3-port1,
    "1-1.2" -> .../1-1/1-1:1.0/1-1-port2. Its "state" says what the port sees, "disable" re-links it."""
    try:
        bus, chain = port.split("-", 1)
    except ValueError:
        return None
    if "." in chain:
        parent, num = port.rsplit(".", 1)
        return f"{root}/{parent}/{parent}:1.0/{parent}-port{num}"
    return f"{root}/usb{bus}/{bus}-0:1.0/usb{bus}-port{chain}"


def controller_of(port: str, root: str = "/sys/bus/usb/devices", realpath=os.path.realpath) -> "str | None":
    """The USB controller (platform device dir) a port path hangs off: dirname of usbN's real path."""
    bus = port.split("-", 1)[0]
    p = realpath(f"{root}/usb{bus}")
    return os.path.dirname(p) if p and os.path.basename(p) == f"usb{bus}" else None


def controller_buses(ctrl: str, root: str = "/sys/bus/usb/devices", realpath=os.path.realpath) -> "list[str]":
    """The bus numbers ("1", "2") a USB controller drives: a USB 2 and a USB 3 one for the same sockets."""
    return [os.path.basename(p)[3:] for p in sorted(glob.glob(root + "/usb*"))
            if os.path.dirname(realpath(p)) == ctrl]


# ---------------------------------------------------------------- what a reset or a power cut would take down

def foreign_device(port: str, root: str = "/sys/bus/usb/devices", read=None, hubs: bool = False) -> str:
    """The "vid:pid" of the device on port when it is neither an RTL-SDR nor a hub (hubs=True: hubs count too),
    else "". One whose ids can't be read counts ("?"): not knowing what it is is no reason to cut it off."""
    read = read or _read
    d = f"{root}/{port}"
    if not os.path.isdir(d):
        return ""
    vid, pid = (read(d + "/idVendor") or "").strip(), (read(d + "/idProduct") or "").strip()
    if (vid, pid) in RTL_IDS or (not hubs and (read(d + "/bDeviceClass") or "").strip() == "09"):
        return ""
    return f"{vid}:{pid}" if vid else "?"


def usb_bystanders(root: str = "/sys/bus/usb/devices", read=None, buses: "list[str] | None" = None) -> "list[str]":
    """Everything on USB that is not an RTL-SDR or a hub, as "2-1 (0781:5581)": a drive, a network adapter, a
    Spotter, a HackRF, a keyboard. Only on the given buses when buses is set. Nothing is opened."""
    out = []
    for d in sorted(glob.glob(root + "/*-*")):
        port = os.path.basename(d)
        if ":" in port or (buses is not None and port.split("-", 1)[0] not in buses):
            continue
        what = foreign_device(port, root, read)
        if what:
            out.append(f"{port} ({what})")
    return out


def mounted_drive_lost(read=None) -> bool:
    """A mounted disk the kernel no longer has a block device for: a USB drive that dropped off the bus or is
    being reset, so usb_bystanders() can't see it. True as well when the mounts can't be read. /dev/root (a
    root mounted without an initramfs) is looked up by its device number."""
    read = read or _read
    mounts = read("/proc/self/mountinfo")
    if not mounts:
        return True
    for line in mounts.splitlines():
        left, _, right = line.partition(" - ")
        f, src = left.split(), right.split()
        if len(f) < 3 or len(src) < 2:
            continue
        if re.match(r"/dev/sd[a-z]+\d*$", src[1]):
            node = f"/sys/class/block/{src[1][5:]}/dev"
        elif src[1] == "/dev/root":
            node = f"/sys/dev/block/{f[2]}/dev"
        else:
            continue
        if read(node) is None:
            return True
    return False


# File systems whose changes are gone after a restart. "overlay" is raspi-config's Overlay File System, which the
# setup guide recommends for a Pi in a car.
FORGETS = ("overlay", "tmpfs", "ramfs", "aufs", "squashfs")


def survives_restart(path: str, read=None) -> bool:
    """Whether a file written at path is still there after a restart, by the file system it lands on. A reboot that
    is only allowed once must not be started where its mark is lost: every start would reboot again. False when it
    can't be told."""
    path, best, kind = os.path.realpath(path), -1, ""
    for line in ((read or _read)("/proc/self/mounts") or "").splitlines():
        f = line.split()
        if len(f) < 3:
            continue
        at = f[1].replace("\\040", " ")
        if (path == at or path.startswith(at.rstrip("/") + "/")) and len(at) >= best:    # the last mount on a place wins
            best, kind = len(at), f[2]
    return bool(kind) and kind not in FORGETS


def power_cut_blocked(root: str = "/sys/bus/usb/devices", read=None) -> str:
    """Why USB power must not be cut now, or "" when RTL-SDRs (and hubs) are all it would reach. Looks at the
    whole of USB, not one hub: a Pi 4 and a Pi 5 switch all their sockets together whatever their hubs claim
    (a Pi 4 dongle is on hub 1-1, a USB 3 drive beside it on hub 2), and so do many cheap hubs."""
    others = usb_bystanders(root, read)
    if others:
        return "something else is on USB: " + ", ".join(others)
    if mounted_drive_lost(read):
        return "a mounted drive may be on USB"
    return ""


# A port in one of these states has nothing stuck on it: either a working device or an empty socket.
PORT_FINE = ("configured", "suspended")
PORT_EMPTY = ("not attached", "")


def stuck_ports(root: str = "/sys/bus/usb/devices", read=None) -> "list[str]":
    """Device paths ("3-1", "1-1.2") of ports where something is plugged in but never finished enumerating
    (state "default", "powered", "addressed" …): a hung dongle, whether or not the bridge ever saw it."""
    read = read or _read
    out = []
    for d in sorted(glob.glob(root + "/usb*/*-0:1.0/usb*-port*") + glob.glob(root + "/*-*/*:1.0/*-port*")):
        st = (read(d + "/state") or "").strip()
        if st in PORT_FINE or st in PORT_EMPTY:
            continue
        name = os.path.basename(d)                     # usb3-port1 | 1-1-port2
        hub, num = name.rsplit("-port", 1)
        out.append(f"{hub[3:]}-{num}" if hub.startswith("usb") else f"{hub}.{num}")
    return out


class PortRescue:
    """Bring back RTL-SDRs that dropped off the bus. Call remember() with what is present (rtl_ports()),
    then step(now) every few seconds. For each dongle that was seen and is now gone:

      - its port still sees something (state not "not attached"): the dongle is hung. Rungs, in order,
        each one at a growing interval (10 s, 30 s, 2, 5, then every 15 min):
          1. re-link the port (sysfs disable 1 -> 0): the hub resets the link, like a replug of data
          2. reset its USB controller (driver unbind/bind) — only when no dongle that works shares it
          3. power-cycle the hub with uhubctl — only where a hub can switch port power (not a Pi 5's own), and
             never while anything but RTL-SDRs is on USB (power_cut_blocked): a re-link instead
      - its port is empty ("not attached"): someone unplugged it, or it is too dead to show; one
        re-link every 5 min, nothing heavier.

    No rung runs while power is low (it would only fail again); the clock waits for ten good seconds.
    io: dict of callables (read, write, run, sleep, realpath, log) — real ones by default."""

    LADDER_S = (10.0, 30.0, 120.0, 300.0)
    EVERY_S = 900.0
    EMPTY_EVERY_S = 300.0

    def __init__(self, power: "Power | None" = None, io: "dict | None" = None,
                 root: str = "/sys/bus/usb/devices", uhubctl: "bool | None" = None):
        io = io or {}
        self.read = io.get("read", _read)
        self.write = io.get("write", _write)
        self.run = io.get("run", _run)
        self.sleep = io.get("sleep", time.sleep)
        self.realpath = io.get("realpath", os.path.realpath)
        self.log = io.get("log", lambda s: None)
        self.notify = io.get("notify", lambda s: None)     # once per stuck dongle: a line for the phone
        self.stuck = io.get("stuck", stuck_ports)
        self.bg = io.get("bg", None)                       # run(fn) for port writes that can block (None: inline)
        self.pending = False
        self.power, self.root = power, root
        self._uhubctl = uhubctl                  # None: probe once, the first time it is needed
        self.seen: "dict[str, str]" = {}         # serial -> port, for every dongle ever present
        self.present: "set[str]" = set()
        self.gone: "dict[str, dict]" = {}        # serial -> {"since", "tries", "next", "told"}

    # -- bookkeeping
    def remember(self, ports: "dict[str, str]", now: float) -> "list[str]":
        """Record what is on the bus. Returns the serials that came back since the last call."""
        back = [sn for sn in ports if sn in self.gone]
        for sn in back:
            g = self.gone.pop(sn)
            self.log(f"usb: RTL-SDR {sn} is back on {ports[sn]} after {now - g['since']:.0f} s"
                     + (f" ({g['tries']} rescue step{'s' if g['tries'] != 1 else ''})" if g["tries"] else ""))
        for sn in set(self.seen) - set(ports):
            if sn not in self.gone and not sn.startswith("@"):      # "@port" entries are stuck ports, not dongles
                self.gone[sn] = {"since": now, "tries": 0, "next": now + self.LADDER_S[0], "told": False}
        for sn, port in ports.items():
            if self.seen.get(sn) != port or sn not in self.present:
                # never let the kernel autosuspend a dongle: an idle RTL-SDR that has to resume on a
                # weak supply is one that fails to (error -71); a few mA is the price
                self.write(f"{self.root}/{port}/power/control", "on")
        self.seen.update(ports)
        self.present = set(ports)
        # a port stuck mid-enumeration that no remembered dongle accounts for (it dropped before we started)
        taken = {self.seen.get(sn) for sn in self.gone if not sn.startswith("@")}
        # (not a port whose device is still there and isn't a dongle: a drive, or the hub it is on, looks the same
        # while the kernel resets it, and a re-link would drop it)
        stuck = {p for p in self.stuck(self.root, self.read) if not foreign_device(p, self.root, self.read, hubs=True)}
        for port in stuck - taken - set(ports.values()):
            key = "@" + port
            if key not in self.gone:
                self.seen[key] = port
                self.gone[key] = {"since": now, "tries": 0, "next": now + self.LADDER_S[0], "told": False}
                self.log(f"usb: something on {port} is plugged in but not answering (port says {self.port_state(port) or '?'})")
        for key in [k for k in self.gone if k.startswith("@") and self.seen[k] not in stuck]:
            g = self.gone.pop(key)
            self.log(f"usb: {self.seen.pop(key)} is no longer stuck after {now - g['since']:.0f} s")
        return back

    def exhausted(self) -> bool:
        """A dongle is still gone after every rung here was tried (re-link, controller reset, hub power): the
        bridge's last resort, rebooting the Pi (usb_rescue / usb_reboot), may now have its turn."""
        return any(g["tries"] >= 3 for g in self.gone.values())

    def port_state(self, port: str) -> str:
        d = port_sysfs(port, self.root)
        return (self.read(d + "/state") or "").strip() if d else ""

    def uhubctl_ok(self) -> bool:
        """Is there an external hub (not the Pi's own root ports) that uhubctl can switch? Asked once (5 s),
        cached. Root ports are never cycled: a Pi 5 switches all four together, which would drop the
        working dongle too, and uhubctl's status read could block 30 s while a dongle was stuck."""
        if self._uhubctl is None:
            out = self.run(["uhubctl"], 5.0) or ""
            self._uhubctl = bool(re.search(r"Current status for hub \d+-[\d.]+ .*ppps", out))
            self.log("usb: " + ("a hub with switchable port power is present (uhubctl)" if self._uhubctl
                                else "no external hub can switch port power; rescue uses port re-link and controller reset"))
        return self._uhubctl

    # -- the work
    def step(self, now: float) -> "list[str]":
        """One look; returns the actions taken (for the tests and the log)."""
        acts = []
        if self.pending:
            return acts                                  # the last rescue step is still running (a port write can block a minute)
        if self.power is not None and not self.power.ok_for(10.0, now):
            return acts
        for sn, g in sorted(self.gone.items()):
            if now < g["next"]:
                continue
            port = self.seen.get(sn, "")
            state = self.port_state(port)
            if state in PORT_FINE or foreign_device(port, self.root, self.read, hubs=True):
                # that port has something else on it now: a different device, or this one under a new path
                g["next"] = now + self.EVERY_S
                continue
            g["tries"] += 1
            if state in PORT_EMPTY:
                acts.append(self._relink(sn, port))
                g["next"] = now + self.EMPTY_EVERY_S
                continue
            rung = (g["tries"] - 1) % 3
            act = None
            if rung == 1:
                act = self._reset_controller(sn, port)
            elif rung == 2 and "." in port and self.uhubctl_ok():
                if self._may_cut(sn, g):
                    act = self._hub_cycle(sn, port)
            acts.append(act or self._relink(sn, port))
            i = g["tries"]
            g["next"] = now + (self.LADDER_S[i] if i < len(self.LADDER_S) else self.EVERY_S)
            if i == 2 and not g["told"]:
                g["told"] = True
                self.notify(f"A radio on USB port {port} stopped responding and resetting it from software didn't help. "
                            "Unplug it and plug it back in (or power the Pi off and on). A short USB extension or a "
                            "powered hub stops this happening")
            if i == len(self.LADDER_S):
                self.log(f"usb: {_who(sn)} has not come back on {port} after {i} tries; still trying every "
                         f"{self.EVERY_S / 60:.0f} min. Unplugging and replugging it, a shorter or thicker cable, a "
                         f"powered USB hub or a 5 V 5 A supply fixes this for good")
        return acts

    def _later(self, fn) -> None:
        """Run a port write that may block (the kernel holds the port while it retries a hung device; on the
        bench Pi 5 one write took over a minute) without holding up the caller."""
        if self.bg is None:
            fn(); return
        self.pending = True

        def run():
            try:
                fn()
            finally:
                self.pending = False
        self.bg(run)

    def _relink(self, sn: str, port: str) -> str:
        d = port_sysfs(port, self.root)
        if not d:
            return f"relink {port} failed"

        def go():
            if self.write(d + "/disable", "1"):
                self.sleep(1.0)
                self.write(d + "/disable", "0")
        self._later(go)
        self.log(f"usb: {_who(sn)} missing from {port} (port says {self.port_state(port) or '?'}): re-linking the port")
        return f"relink {port}"

    def _may_cut(self, sn: str, g: dict) -> bool:
        """Whether USB power may be cut for sn now; says why not once per dongle."""
        why = power_cut_blocked(self.root, self.read)
        if why and not g.get("spared"):
            g["spared"] = True
            self.log(f"usb: not cutting USB power to free {_who(sn)}: {why}")
        return not why

    def _reset_controller(self, sn: str, port: str) -> "str | None":
        """Unbind and rebind the xHCI controller the port hangs off. A Pi 5 has two, one per pair of
        ports; with a dongle in each pair this resets only the stuck one's. Skipped when anything else
        (a working dongle, a Spotter, a HackRF, a keyboard) is on that controller."""
        ctrl = controller_of(port, self.root, self.realpath)
        if not ctrl:
            return None
        others = [os.path.basename(d) for b in controller_buses(ctrl, self.root, self.realpath)
                  for d in glob.glob(f"{self.root}/{b}-*") if ":" not in os.path.basename(d)]
        if others or mounted_drive_lost(self.read):
            return None
        drv = self.realpath(ctrl + "/driver")
        name = os.path.basename(ctrl)
        if not drv:
            return None

        def go():
            if self.write(drv + "/unbind", name):
                self.sleep(2.0)
                self.write(drv + "/bind", name)
        self._later(go)
        self.log(f"usb: {_who(sn)} stuck on {port}: resetting its USB controller {name} (nothing else is on it)")
        return f"reset {name}"

    def _hub_cycle(self, sn: str, port: str) -> "str | None":
        hub = port.rsplit(".", 1)[0] if "." in port else None
        if not hub:
            return None                          # a root port: uhubctl can't switch those on a Pi
        num = port.rsplit(".", 1)[1]
        self.run(["uhubctl", "-l", hub, "-p", num, "-a", "off"], 6.0)
        self.sleep(3.0)
        self.run(["uhubctl", "-l", hub, "-p", num, "-a", "on"], 6.0)
        self.log(f"usb: {_who(sn)} stuck on {port}: power-cycled hub {hub} port {num}")
        return f"cycle {hub}.{num}"


# ---------------------------------------------------------------- right after power-on

# What the kernel logs while a port has a device on it that will not enumerate (Pi 5): "usb 1-2: device not
# accepting address 7, error -71", "usb 3-2: device descriptor read/64, error -110", "usb usb1-port2: Cannot
# enable. Maybe the USB cable is bad?", "usb usb1-port2: unable to enumerate USB device". An empty port logs none.
ENUM_FAIL = re.compile(
    r"usb (\d+-[\d.]+): (?:device not accepting address|device descriptor read|Device not responding)"
    r"|usb usb(\d+)-port([\d.]+): (?:Cannot enable|unable to enumerate|attempt power cycle)"
    r"|usb (\d+-[\d.]+)-port([\d.]+): (?:Cannot enable|unable to enumerate|attempt power cycle)")


def enum_failed_ports(klog: str, min_lines: int = 2) -> "list[str]":
    """Device paths ("1-2", "1-1.3") the kernel failed to enumerate at least min_lines times in klog."""
    counts: "dict[str, int]" = {}
    for line in klog.splitlines():
        m = ENUM_FAIL.search(line)
        if not m:
            continue
        if m.group(1):
            port = m.group(1)
        elif m.group(2):
            port = f"{m.group(2)}-{m.group(3)}"
        else:
            port = f"{m.group(4)}.{m.group(5)}"
        counts[port] = counts.get(port, 0) + 1
    return sorted(p for p, n in counts.items() if n >= min_lines)


class BootRecovery:
    """Once, right after the Pi powers on. A dongle that the kernel failed to enumerate during boot (in a car the
    12 V supply sags while the engine cranks, and a Pi 5 on a supply that can't prove 5 A gives all its USB ports
    600 mA between them) stays off the bus: the kernel gives up on the port and logs nothing more, PortRescue
    never saw the dongle, and the bridge's reboot waits ten minutes after a boot so it can't loop. Until now only
    a manual reboot brought it back.

    run(): if a dongle this Pi has had (known(), kept on disk) is missing and the kernel logged a port failing to
    enumerate this boot (an unplugged dongle logs nothing, so one taken out on purpose never triggers this):
      1. wait for the supply to be steady (up to a minute),
      2. reset the USB controller(s) those ports are on (driver unbind / bind: the same re-enumeration a
         reboot does, a few seconds), then let the bus settle. Not a controller with anything but RTL-SDRs on
         it: a Pi 4 has one for all its sockets, and unbinding it takes a USB boot drive away from the running
         system. A dongle that works may be on it: the reboot this saves would drop that one for longer,
      3. still missing: reboot once. The boot that reboot leads to never reboots again (STAMP's "pending"), and
         after FAILS_MAX recovery reboots in a row that didn't help (the dongle or its port is dead) it only says
         to replug, until every known dongle is seen again. Never during an update, with WAVELENS_USB_REBOOT=0,
         or where the disk forgets the stamp at a restart (Overlay File System): that would reboot at every start.
    io: read, write, run, sleep, clock, realpath, log, notify, reboot, uptime, updating, env, ports, known, wall."""

    BOOT_WINDOW_S = 300.0      # only within five minutes of power-on: a bridge restarted later is not a cold start
    POWER_WAIT_S = 60.0
    REBOOT_GAP_S = 1800.0      # a recovery reboot's "pending" mark counts for the boot within this long after it
    FAILS_MAX = 2              # recovery reboots in a row that didn't bring the dongle back: stop rebooting for it
    STAMP = "/var/lib/wavelens/usb-boot-recovery.json"

    def __init__(self, power: "Power | None" = None, io: "dict | None" = None,
                 root: str = "/sys/bus/usb/devices", stamp: "str | None" = None):
        io = io or {}
        self.power, self.root = power, root
        self.stamp = stamp or self.STAMP
        self.read = io.get("read", _read)
        self.write = io.get("write", _write)
        self.run_cmd = io.get("run", _run)
        self.sleep = io.get("sleep", time.sleep)
        self.clock = io.get("clock", time.monotonic)
        self.wall = io.get("wall", time.time)
        self.realpath = io.get("realpath", os.path.realpath)
        self.log = io.get("log", lambda s: None)
        self.notify = io.get("notify", lambda s: None)
        self.reboot = io.get("reboot", lambda: subprocess.Popen(["systemctl", "reboot"], start_new_session=True))
        self.uptime = io.get("uptime", _uptime)
        self.updating = io.get("updating", lambda: False)
        self.env = io.get("env", os.environ.get)
        self.ports = io.get("ports", lambda: rtl_ports(self.root, self.read))
        self.known = io.get("known", lambda present: set(present))

    # -- the stamp: {"at": wall time of the last recovery reboot, "pending": that reboot's boot hasn't looked yet,
    #    "fails": recovery reboots in a row that didn't help, "missing": the dongles they were for}
    def _stamp(self) -> dict:
        import json
        try:
            with open(self.stamp) as f:
                d = json.load(f)
            return {"at": float(d.get("at", 0)), "pending": bool(d.get("pending", False)),
                    "fails": int(d.get("fails", 0)), "missing": [str(x) for x in d.get("missing", [])]}
        except (OSError, ValueError, AttributeError, TypeError):
            return {"at": 0.0, "pending": False, "fails": 0, "missing": []}

    def _save(self, **kw) -> bool:
        import json
        d = self._stamp()
        d.update(kw)
        try:
            os.makedirs(os.path.dirname(self.stamp), exist_ok=True)
            tmp = self.stamp + ".tmp"
            with open(tmp, "w") as f:
                json.dump(d, f)
            os.replace(tmp, self.stamp)
            return True
        except OSError:
            return False

    def _working(self, port: str) -> bool:
        """Whether something is plugged in and up on port now. A port that failed at first and then came up
        (another device, or one that only needed a second try) is no sign of a missing dongle: a dongle moved to
        another computer plus a flaky drive must not reset the controller or reboot the Pi."""
        d = port_sysfs(port, self.root)
        return bool(foreign_device(port, self.root, self.read, hubs=True)
                    or (d and (self.read(d + "/state") or "").strip() in PORT_FINE))

    def _missing(self) -> "tuple[dict, set]":
        present = self.ports()
        return present, set(self.known(set(present))) - set(present)

    def run(self) -> str:
        """Returns what happened: "late", "all here", "no USB errors", "recovered", "rebooting" or "held: <why>"."""
        up = self.uptime()
        if up is None or up > self.BOOT_WINDOW_S:
            return "late"
        st = self._stamp()
        wall = self.wall()
        # this boot is the recovery reboot's (and the Pi wasn't left off for a long time in between)
        # A Pi with no battery clock (and no network yet) can boot with a wall time earlier than the stamp, so a
        # clock that went backwards counts as this same boot too: otherwise every start would reboot again.
        after_reboot = st["pending"] and wall - st["at"] < self.REBOOT_GAP_S
        present, missing = self._missing()
        if not missing:
            if st["pending"] or st["fails"] or st["missing"]:
                self._save(pending=False, fails=0, missing=[])    # every dongle is here: start counting afresh
            return "all here"
        klog = self.run_cmd(["journalctl", "-k", "-b", "-o", "cat", "--no-pager"], 10.0) or ""
        on = set(present.values())
        failing = [p for p in enum_failed_ports(klog) if p not in on and not self._working(p)]
        failing += [p for p in stuck_ports(self.root, self.read)
                    if p not in failing and p not in on and not self._working(p)]
        if not failing:
            if st["pending"]:
                self._save(pending=False)
            self.log(f"usb: at power-on RTL-SDR {', '.join(sorted(missing))} is not on USB and no port failed to "
                     "come up: it isn't plugged in, so nothing to do")
            return "no USB errors"
        self.log(f"usb: at power-on RTL-SDR {', '.join(sorted(missing))} didn't come up (the kernel gave up on USB "
                 f"port {', '.join(failing)}); trying to bring it back")
        # 1. a steady supply first: a reset during the dip just fails again (power_watch keeps Power current)
        t0 = self.clock()
        while self.power is not None and not self.power.ok_for(5.0, self.wall()) and self.clock() - t0 < self.POWER_WAIT_S:
            self.sleep(1.0)
        if self.power is not None and self.power.low(self.wall()):
            self.log("usb: the supply is still under-voltage; trying anyway")
        # 2. reset each controller a failing port is on (a Pi 5 has two: ports 1-x and 3-x)
        done = []
        for port in failing:
            ctrl = controller_of(port, self.root, self.realpath)
            if not ctrl or ctrl in done:
                continue
            drv = self.realpath(ctrl + "/driver")
            name = os.path.basename(ctrl)
            others = usb_bystanders(self.root, self.read, controller_buses(ctrl, self.root, self.realpath))
            if others or mounted_drive_lost(self.read):
                self.log(f"usb: not resetting USB controller {name}: "
                         + (f"something else is on it: {', '.join(others)}" if others else "a mounted drive may be on it"))
                continue
            if drv and self.write(drv + "/unbind", name):
                self.sleep(2.0)
                self.write(drv + "/bind", name)
                done.append(ctrl)
                self.log(f"usb: reset USB controller {name}")
        if done:
            settle(self.ports, quiet_s=4.0, timeout_s=20.0, sleep=self.sleep, clock=self.clock)
            present, still = self._missing()
            if not still:
                self.log(f"usb: RTL-SDR {', '.join(sorted(missing))} is back after the controller reset")
                if st["pending"] or st["fails"] or st["missing"]:
                    self._save(pending=False, fails=0, missing=[])
                return "recovered"
            missing = still
        # 3. the reboot, once
        replug = ("A radio didn't come up when the Pi started. Unplug it and plug it back in, or power the Pi off "
                  "and on. In a car, a 5 V 5 A supply or a powered USB hub stops this happening")

        def hold(why: str) -> str:
            self.log(f"usb: RTL-SDR {', '.join(sorted(missing))} still missing after power-on; not rebooting: {why}")
            self.notify(replug)
            return "held: " + why
        if after_reboot:
            self._save(pending=False, fails=st["fails"] + 1, missing=sorted(missing))
            return hold("this start was already the reboot for it")
        if st["pending"]:
            self._save(pending=False)
        if (self.env("WAVELENS_USB_REBOOT", "1") or "1").strip() == "0":
            return hold("WAVELENS_USB_REBOOT=0")
        if st["fails"] >= self.FAILS_MAX and set(st["missing"]) & missing:
            return hold(f"{st['fails']} reboots in a row didn't bring it back; it needs a replug or a new dongle")
        if self.updating():
            return hold("an update is being installed")
        if not survives_restart(self.stamp, self.read):
            return hold("its disk forgets changes at a restart (Overlay File System), so it could reboot over and over")
        if not self._save(at=wall, pending=True, missing=sorted(missing)):
            return hold("can't record the reboot")
        self.log(f"usb: RTL-SDR {', '.join(sorted(missing))} still missing; rebooting the Pi once to bring it back")
        try:
            os.sync()
        except (OSError, AttributeError):
            pass
        try:
            self.reboot()
        except (OSError, subprocess.SubprocessError) as e:
            self._save(pending=False, at=st["at"])
            return hold(f"couldn't start the reboot ({e})")
        return "rebooting"


def _uptime() -> "float | None":
    try:
        with open("/proc/uptime") as f:
            return float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


# ---------------------------------------------------------------- small IO helpers

def _who(key: str) -> str:
    return "the device" if key.startswith("@") else f"RTL-SDR {key}"


def _read(path: str) -> "str | None":
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def _write(path: str, value: str) -> bool:
    try:
        with open(path, "w") as f:
            f.write(value)
        return True
    except OSError:
        return False


def _run(argv: "list[str]", timeout: float) -> "str | None":
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.TimeoutExpired):
        return None
