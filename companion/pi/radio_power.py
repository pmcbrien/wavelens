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
              cycle where a hub can switch power. Backs off, waits for good power, never gives up.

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
          3. power-cycle the hub with uhubctl — only where a hub can switch port power (not a Pi 5's own)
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
        stuck = set(self.stuck(self.root, self.read))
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
            if state in PORT_FINE:
                # something works on that port: a different device, or this one under a new path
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

    def _reset_controller(self, sn: str, port: str) -> "str | None":
        """Unbind and rebind the xHCI controller the port hangs off. A Pi 5 has two, one per pair of
        ports; with a dongle in each pair this resets only the stuck one's. Skipped when anything else
        (a working dongle, a Spotter, a HackRF, a keyboard) is on that controller."""
        ctrl = controller_of(port, self.root, self.realpath)
        if not ctrl:
            return None
        buses = [os.path.basename(p)[3:] for p in glob.glob(self.root + "/usb*")
                 if os.path.dirname(self.realpath(p)) == ctrl]
        others = [os.path.basename(d) for b in buses for d in glob.glob(f"{self.root}/{b}-*")
                  if ":" not in os.path.basename(d)]
        if others:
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
