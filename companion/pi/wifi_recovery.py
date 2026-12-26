"""Get a Pi back on Wi-Fi when its own Wi-Fi driver has locked up (companion/pi/wifi_recovery.py).

25 Dec 2026, bench Pi 5 (brcmfmac, BCM4345/6, firmware 7.45.265): the router steered the Pi to another access
point and back five seconds later. From then on every join was refused inside the Pi, before anything went on the
air: wpa_supplicant logged "Association request to the driver failed" 202 times in two hours, with the network in
range and its password right. NetworkManager retries for ever, but retrying can't clear a stuck driver; a restart did.

This module notices that and resets the Pi's Wi-Fi, gentlest step first:

  1. reset      take the Wi-Fi interface away from NetworkManager, down, up, and give it back. A few seconds.
  2. reload     unload the brcmfmac driver and load it again, which also restarts the chip's firmware.
  3. restart    the whole Pi, once, and only when nobody is using it (see _may_reboot).

What it counts is only the driver refusing (REFUSED), never a wrong password, a router that says no, or a network
out of range: those get as far as the router, or never get as far as the driver, and a reset can't help them. Any
sign that the driver did take a request (TOOK_IT) starts the count again. While any Wi-Fi is connected it does
nothing but ask NetworkManager for the state.

What stops it looping: every step needs fresh refusals logged after the step before it; driver reloads are rationed
(repeated reloads have left this chip dead until its power was cut, openwrt/openwrt issue 23069); and the restart is
marked on disk and not allowed again until Wi-Fi has worked for hours. Where the disk forgets changes at a restart
(raspi-config's Overlay File System) the mark would be gone too, so there it never restarts. All times are
CLOCK_MONOTONIC, because a Pi with no Wi-Fi has no clock to trust.

Bluetooth is a separate part of the chip with its own driver, so the phone's link stays up through 1 and 2.
WAVELENS_WIFI_RECOVERY=0 turns all of this off, "norestart" leaves out step 3.
Everything reaches the system through small callables so the tests run anywhere. No network name is ever logged.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time

PHONE = "a phone is connected"
DRIVER = "brcmfmac"            # the Pi's built-in Wi-Fi; the only driver that is ever reloaded

# One line of `journalctl -u wpa_supplicant -o short-monotonic`. Anchored on the interface name, and network names
# only ever appear quoted later in a line, so nobody can make one of these with what they call their network.
LINE = re.compile(r"^\[\s*(\d+\.\d+)\] \S+ wpa_supplicant\[\d+\]: ([\w.-]+): (.*)$")
# The driver refused: a join, or (the same chip and firmware, raspberrypi/linux issue 7730) every scan.
REFUSED = re.compile(r"^(?:Association request to the driver failed|CTRL-EVENT-SCAN-FAILED ret=-52\b)")
# The driver took a request and an access point answered, whatever the answer was: it isn't stuck.
TOOK_IT = re.compile(r"^(?:CTRL-EVENT-CONNECTED|Associated with|CTRL-EVENT-ASSOC-REJECT|CTRL-EVENT-AUTH-REJECT"
                     r"|WPA: 4-Way Handshake failed)")


def refusals(log: str, iface: str) -> "list[float]":
    """When (monotonic seconds) the driver refused iface a request, since the last one it took."""
    out = []
    for line in log.splitlines():
        m = LINE.match(line)
        if not m or m.group(2) != iface:
            continue
        if REFUSED.match(m.group(3)):
            out.append(float(m.group(1)))
        elif TOOK_IT.match(m.group(3)):
            out = []
    return out


def parse_devices(text: str) -> "list[tuple[str, str, str]]":
    """`nmcli -t -f DEVICE,TYPE,STATE dev` -> [(name, type, state)]. Interface names have no ':' in them."""
    return [tuple(f) for f in (line.split(":", 2) for line in text.splitlines()) if len(f) == 3]


class WifiRecovery:
    """step(now) every LOOK_S. See the module text for what it does and what holds it back.
    io: run(argv, timeout) -> (rc, text), sleep, realpath, listdir, log, notify, recovered, reboot, uptime, updating,
    linked (a phone is connected), begin / end (take and give back the bridge's one-at-a-time Wi-Fi lock)."""

    LOOK_S = 30.0
    WINDOW_S = 900.0           # refusals older than this don't count …
    FRESH_S = 600.0            # … and the newest must be at most this old (NetworkManager pauses between rounds)
    FIRST_FAILS = 5            # refusals in a row, over at least FIRST_SPAN_S, before the first step
    FIRST_SPAN_S = 120.0
    ASKED_S = 300.0            # someone just tried to join from the app: AGAIN_FAILS are enough to start
    AGAIN_FAILS = 3            # refusals after a step before the next one …
    SETTLE_S = 120.0           # … and at least this long after it
    BEFORE_REBOOT_S = 300.0
    HELD_EVERY_S = 1800.0      # once every step has been tried: one more try this often
    RELOAD_GAP_S = 3600.0      # driver reloads: at most one an hour and RELOAD_MAX a day
    RELOAD_MAX = 3
    MIN_UPTIME_S = 600.0       # never restart a Pi that only just started
    REBOOT_WAIT_S = 180.0      # still running this long after asking for the restart: it isn't coming
    GOOD_S = 6 * 3600.0        # connected this long: the restart may be used again if it ever comes to that
    RUN_STATE = "/run/wavelens/wifi-recovery.json"           # gone at a restart, kept when only the bridge restarts
    REBOOT_MARK = "/var/lib/wavelens/wifi-recovery-restart"

    def __init__(self, mode: str = "1", io: "dict | None" = None, run_state: "str | None" = None,
                 reboot_mark: "str | None" = None):
        io = io or {}
        mode = (mode or "1").strip().lower()
        self.on = mode not in ("0", "no", "off", "false")
        self.may_restart = mode != "norestart"
        self.run = io.get("run", _run)
        self.sleep = io.get("sleep", time.sleep)
        self.clock = io.get("clock", time.monotonic)
        self.realpath = io.get("realpath", os.path.realpath)
        self.listdir = io.get("listdir", _listdir)
        self.log = io.get("log", lambda s: None)
        self.notify = io.get("notify", lambda s: None)
        self.recovered = io.get("recovered", lambda: None)
        self.reboot = io.get("reboot", lambda: subprocess.Popen(["systemctl", "reboot"], start_new_session=True))
        self.uptime = io.get("uptime", time.monotonic)
        self.updating = io.get("updating", lambda: False)
        self.linked = io.get("linked", lambda: False)
        self.lasting = io.get("lasting", survives_restart)
        self.begin = io.get("begin", lambda: True)
        self.end = io.get("end", lambda: None)
        self.run_state = run_state or self.RUN_STATE
        self.mark = reboot_mark or self.REBOOT_MARK
        self.asked = None                 # when a join from the app last met a refusing driver
        self.good_since = None            # connected without a break since
        self.reboot_at = None             # when the restart was asked for
        self.held = ""
        self.told = False                 # the phone was told that resetting didn't help
        # level: steps taken in this lockup. since: when it was first seen. after: when the last step ended.
        # iface: the interface it is on, chip: it is the Pi's own Wi-Fi. open: a step is under way. last: the last
        # step. reloads: when the driver was reloaded.
        self.st = {"level": 0, "since": 0.0, "after": 0.0, "iface": "", "chip": False, "open": False, "last": "",
                   "reloads": []}
        self._load()

    # -- state
    def _load(self) -> None:
        try:
            with open(self.run_state) as f:
                d = json.load(f)
            self.st = {"level": int(d["level"]), "since": float(d["since"]), "after": float(d["after"]),
                       "iface": str(d["iface"]), "chip": bool(d["chip"]), "open": bool(d["open"]),
                       "last": str(d["last"]), "reloads": [float(x) for x in d["reloads"]]}
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def _save(self, **kw) -> None:
        self.st.update(kw)
        _write_file(self.run_state, json.dumps(self.st))

    # -- looking
    def _devices(self) -> "list[tuple[str, str, str]] | None":
        rc, text = self.run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "dev"], 10.0)
        return parse_devices(text) if rc == 0 else None

    def _refusals(self, iface: str) -> "list[float]":
        rc, text = self.run(["journalctl", "-b", "-u", "wpa_supplicant", "-n", "400", "-o", "short-monotonic",
                             "--no-pager", "-q"], 10.0)
        return refusals(text, iface) if rc == 0 else []

    def _driver(self, iface: str) -> str:
        return os.path.basename(self.realpath(f"/sys/class/net/{iface}/device/driver"))

    def refusing(self) -> bool:
        """Is the driver refusing right now? For a join from the app that just failed: the reason to give, and a
        reason not to wait the whole FIRST_SPAN_S before resetting."""
        now = self.clock()
        for name, kind, state in self._devices() or []:
            if kind == "wifi" and not state.startswith("connected"):
                at = self._refusals(name)
                if at and now - at[-1] < 90.0:
                    self.asked = now
                    return True
        return False

    def resetting(self) -> bool:
        """Whether a reset is still worth waiting for: it is on, and hasn't been tried in vain already."""
        return self.on and self.st["level"] < 2

    # -- one look
    def step(self, now: float) -> "str | None":
        """Returns the step taken: "reset", "reload", "restart", or None."""
        if self.st["open"]:                       # the bridge was stopped in the middle of a step: finish it
            self._put_back(self.st["iface"])
            self._save(open=False, after=self.clock())
            return None
        if not self.on:
            return None
        if self.reboot_at is not None:
            if now - self.reboot_at < self.REBOOT_WAIT_S:
                return None
            # Accepted and then held off (a blocked shutdown). The mark stays, so it is not asked for again.
            self.reboot_at = None
            self._save(level=self.st["level"] + 1, after=now)
            self.log("wifi: the restart didn't happen; going on without it")
            return None
        devs = self._devices()
        if devs is None:
            return None                           # NetworkManager isn't answering; nothing to go on
        wifi = [(n, s) for n, k, s in devs if k == "wifi"]
        if any(s.startswith("connected") for _, s in wifi):
            self._good(now)
            return None
        self.good_since = None
        found = self._stuck(wifi, now)
        if not found or self.updating():
            return None
        iface, first = found
        level = self.st["level"]
        if level == 0:
            return self._do("reset", iface, first)
        if level >= 2:
            wired = any(k in ("ethernet", "gsm") and s.startswith("connected") for _, k, s in devs)
            why = self._may_reboot(wired)
            if not why:
                return self._restart(now)
            if why != self.held:
                self.held = why
                self.log(f"wifi: still stuck after {level} steps; not restarting the Pi: {why}")
            if not self.told:
                self.told = True
                self.notify("The Scanner's Wi-Fi is still stuck. " + (
                    "The Scanner restarts itself once no phone is connected, or unplug it for ten seconds. "
                    if why == PHONE else "When it suits you, unplug the Scanner for ten seconds and plug it back in. ")
                    + "Bluetooth and the radios work without Wi-Fi")
        return self._do("reload" if self._may_reload(now) else "reset", iface, self.st["since"])

    def _good(self, now: float) -> None:
        if self.good_since is None:
            self.good_since = now
            if self.uptime() < 900.0 and os.path.exists(self.mark):
                self.log("wifi: on Wi-Fi again after the restart for it")
        if self.st["level"]:
            self.log(f"wifi: back on Wi-Fi {now - self.st['since']:.0f} s after its driver got stuck "
                     f"({self.st['level']} step{'s' if self.st['level'] != 1 else ''}, the last one a {self.st['last'] or 'reset'})")
            self._save(level=0, since=0.0, after=now)
            self.held, self.told = "", False
            self.notify("The Scanner's Wi-Fi is back")
            self.recovered()
        if now - self.good_since >= self.GOOD_S and os.path.exists(self.mark):
            try:
                os.remove(self.mark)
            except OSError:
                pass

    def _stuck(self, wifi: "list[tuple[str, str]]", now: float) -> "tuple[str, float] | None":
        """(interface, when it began) when the next step is due, else None."""
        level, after = self.st["level"], self.st["after"]
        wait = 0.0 if level == 0 else self.SETTLE_S if level == 1 else self.BEFORE_REBOOT_S if level == 2 else self.HELD_EVERY_S
        if level and now - after < wait:
            return None
        for name, state in wifi:
            if state in ("unmanaged", "unavailable"):
                continue                          # switched off, or something else (Kismet) is using it
            at = [t for t in self._refusals(name) if t > after and (level or now - t < self.WINDOW_S)]
            if not at or now - at[-1] > self.FRESH_S:
                continue
            asked = self.asked is not None and now - self.asked < self.ASKED_S
            if level or asked:
                if len(at) >= self.AGAIN_FAILS:
                    return name, at[0]
            elif len(at) >= self.FIRST_FAILS and at[-1] - at[0] >= self.FIRST_SPAN_S:
                return name, at[0]
        # our own step left the Pi's Wi-Fi gone or dead (a reload the chip didn't come back from)
        mine = self.st["iface"]
        if level and self.st["chip"] and dict(wifi).get(mine, "unavailable") == "unavailable":
            rc, radio = self.run(["nmcli", "-t", "-f", "WIFI", "radio"], 10.0)
            if rc == 0 and radio.strip() == "enabled":
                return mine, self.st["since"]
        return None

    # -- what is allowed
    def _may_reload(self, now: float) -> bool:
        """Only the Pi's own driver, never a USB adapter's, and rationed."""
        day = [t for t in self.st["reloads"] if now - t < 86400.0]
        return self.st["chip"] and len(day) < self.RELOAD_MAX and (not day or now - day[-1] >= self.RELOAD_GAP_S)

    def _exists(self, iface: str) -> bool:
        return iface in self.listdir("/sys/class/net")

    def _may_reboot(self, wired: bool) -> str:
        """"" when the Pi may be restarted for this, else why not."""
        if not self.may_restart:
            return "WAVELENS_WIFI_RECOVERY=norestart"
        if not self.lasting(self.mark):
            return "its disk forgets changes at a restart (Overlay File System), so it could restart over and over"
        if os.path.exists(self.mark):
            return "it was already restarted for this and Wi-Fi hasn't worked for long since"
        if wired:
            return "it is online over a cable"
        if self.linked():
            return PHONE
        if self.uptime() < self.MIN_UPTIME_S:
            return "it only just started"
        return ""

    # -- the steps
    def _do(self, act: str, iface: str, since: float) -> "str | None":
        if not self.begin():
            return None                           # a join or scan from the app is running; look again next time
        try:
            devs = self._devices()
            if devs is None or any(k == "wifi" and s.startswith("connected") for _, k, s in devs):
                return None                       # it connected while we were deciding
            level = self.st["level"]
            if level == 0:
                self.log("wifi: the Pi's own Wi-Fi driver is refusing every join (not the password, not the signal)")
                self.notify("The Scanner's Wi-Fi got stuck, so it is resetting it. Bluetooth and the radios keep working")
            self._save(open=True, iface=iface, since=since,
                       chip=self._driver(iface) == DRIVER if level == 0 else self.st["chip"])
            try:
                if act == "reload":
                    self._save(reloads=(self.st["reloads"] + [self.clock()])[-10:])
                    self._reload()
                else:
                    self._reset(iface)
            finally:
                self._put_back(iface)
                self._save(open=False, level=level + 1, after=self.clock(), last=act)
        finally:
            self.end()
        return act

    def _reset(self, iface: str) -> None:
        """Out of NetworkManager's hands (which also drops wpa_supplicant's idea of it), down, and up: taking the
        interface down makes the kernel forget the half-finished connection. Not `nmcli radio wifi off`, which
        NetworkManager remembers on disk: a power cut in the middle would leave Wi-Fi off for good."""
        self.log("wifi: resetting the Wi-Fi interface")
        self.run(["nmcli", "dev", "set", iface, "managed", "no"], 15.0)
        self.sleep(1.0)
        self.run(["ip", "link", "set", iface, "down"], 15.0)
        self.sleep(2.0)

    def _reload(self) -> None:
        self.log("wifi: reloading the Wi-Fi driver")
        holders = [h for h in self.listdir(f"/sys/module/{DRIVER}/holders") if re.match(r"^\w+$", h)]
        rc, text = self.run(["modprobe", "-r"] + sorted(holders) + [DRIVER], 30.0)      # brcmfmac_wcc / _cyw first
        if rc != 0:
            self.log(f"wifi: the driver would not unload (modprobe {rc})")
        self.sleep(2.0)

    def _put_back(self, iface: str) -> None:
        """The second half of either step, safe to run at any time: driver loaded, interface up, managed."""
        if not self._exists(iface):
            if not self.st["chip"]:
                return                            # a USB adapter somebody unplugged
            self.run(["modprobe", DRIVER], 30.0)
            for _ in range(20):
                if self._exists(iface):
                    break
                self.sleep(1.0)
            else:
                self.log("wifi: the Wi-Fi chip did not come back after its driver was reloaded")
                return
        self.run(["ip", "link", "set", iface, "up"], 15.0)
        self.run(["nmcli", "dev", "set", iface, "managed", "yes"], 15.0)

    def _restart(self, now: float) -> "str | None":
        if not _write_file(self.mark, "restarted because Wi-Fi was stuck\n", sync=True):
            self.held = "can't record the restart"
            self._save(level=self.st["level"] + 1, after=now)
            self.log("wifi: still stuck; not restarting the Pi: can't record that it was done")
            return None
        self.log("wifi: resetting it didn't help; restarting the Pi once to get Wi-Fi back")
        self.notify("The Scanner's Wi-Fi is stuck: restarting the Scanner to get it back (about a minute)")
        try:
            self.reboot()
        except (OSError, subprocess.SubprocessError) as e:
            self._save(level=self.st["level"] + 1, after=now)
            self.log(f"wifi: couldn't start the restart ({type(e).__name__})")
            return None
        self.reboot_at = now
        return "restart"

    def watch(self) -> None:
        """The bridge's thread."""
        while True:
            try:
                self.step(self.clock())
            except Exception as e:                # noqa: BLE001  never take the bridge down
                self.log(f"wifi recovery: {type(e).__name__}: {e}")
            self.sleep(self.LOOK_S)


# ---------------------------------------------------------------- small IO helpers

def _run(argv: "list[str]", timeout: float) -> "tuple[int, str]":
    """(returncode, stdout). Never raises, and never waits on a child the kernel won't let die (modprobe on a hung
    chip can sit in state D, where subprocess.run's own timeout would wait for it for ever)."""
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="replace",
                             env=dict(os.environ, LC_ALL="C"), start_new_session=True)
    except OSError:
        return 127, ""
    try:
        out, _ = p.communicate(timeout=timeout)
        return p.returncode, out or ""
    except subprocess.TimeoutExpired:
        try:
            p.kill()
        except OSError:
            pass
        return 124, ""


# File systems whose changes are gone after a restart. "overlay" is raspi-config's Overlay File System.
FORGETS = ("overlay", "tmpfs", "ramfs", "aufs", "squashfs")


def survives_restart(path: str, mounts: "str | None" = None) -> bool:
    """Whether a file written at path will still be there after a restart, by the file system it lands on. False when
    that can't be told: the caller is about to rely on it."""
    if mounts is None:
        try:
            with open("/proc/self/mounts") as f:
                mounts = f.read()
        except OSError:
            return False
    path = os.path.realpath(path)
    best, kind = -1, ""
    for line in mounts.splitlines():
        f = line.split()
        if len(f) < 3:
            continue
        at = f[1].replace("\\040", " ")
        if (path == at or path.startswith(at.rstrip("/") + "/")) and len(at) >= best:       # the last mount on a place wins
            best, kind = len(at), f[2]
    return bool(kind) and kind not in FORGETS


def _listdir(path: str) -> "list[str]":
    try:
        return os.listdir(path)
    except OSError:
        return []


def _write_file(path: str, text: str, sync: bool = False) -> bool:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            f.write(text)
            if sync:
                f.flush()
                os.fsync(f.fileno())
        os.replace(tmp, path)
        return True
    except OSError:
        return False
