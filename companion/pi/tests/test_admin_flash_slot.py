"""Admin page, Spotter USB flash: a plain app image is checked against the board's own partition table before
esptool writes it, and a C5 whose first slot is the C5 + CC1101 size gets that build. Uses a fake esptool that
serves an invented partition table; nothing touches real hardware. Standard library only:
    python3 -m unittest companion/pi/tests/test_admin_flash_slot.py
"""
from __future__ import annotations

import os
import stat
import struct
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))

import wavelens_admin as admin  # noqa: E402


def table(slot: int, ota: bool = True) -> bytes:
    """A partition table like min_spiffs (0x1E0000) or ota_nofs (0x1F0000), padded with 0xFF."""
    def ent(ptype, sub, off, size, name):
        return b"\xaa\x50" + struct.pack("<BBII", ptype, sub, off, size) + name.ljust(16, b"\0") + b"\0" * 4
    rows = [ent(1, 2, 0x9000, 0x5000, b"nvs")]
    if ota:
        rows += [ent(1, 0, 0xE000, 0x2000, b"otadata"), ent(0, 0x10, 0x10000, slot, b"app0"),
                 ent(0, 0x11, 0x10000 + slot, slot, b"app1")]
    else:
        rows += [ent(0, 0x00, 0x10000, slot, b"factory")]
    return b"".join(rows) + b"\xff" * (0xC00 - 32 * len(rows))


FAKE_ESPTOOL = r'''#!/bin/sh
# prints a chip, serves $TABLE for read_flash, logs write_flash
for a in "$@"; do case "$a" in
  chip_id) echo "Chip is ESP32-C5 (QFN32)"; exit 0;;
  read_flash) out=""; for b in "$@"; do out="$b"; done; cp "$TABLE" "$out"; exit 0;;
  write_flash) echo "WROTE $*" >> "$LOG"; exit 0;;
esac; done
exit 0
'''


class SlotTests(unittest.TestCase):
    def test_ota0_size(self):
        self.assertEqual(admin.ota0_size(table(0x1E0000)), 0x1E0000)
        self.assertEqual(admin.ota0_size(table(0x1F0000)), 0x1F0000)
        self.assertEqual(admin.ota0_size(table(0x300000, ota=False)), 0x300000)   # huge_app: the factory app
        self.assertIsNone(admin.ota0_size(b"\xff" * 0xC00))                        # blank board

    def _files(self, slot, size):
        d = tempfile.mkdtemp()
        t, img = os.path.join(d, "pt.bin"), os.path.join(d, "app.bin")
        with open(t, "wb") as f:
            f.write(table(slot) if slot else b"\xff" * 0xC00)
        with open(img, "wb") as f:
            f.write(b"\0" * size)
        return t, img

    def test_check_slot(self):
        self.assertEqual(admin.check_slot(*self._files(0x1E0000, 1_968_192)), 3)   # the 24 Nov boot loop
        self.assertEqual(admin.check_slot(*self._files(0x1F0000, 1_968_192)), 0)
        self.assertEqual(admin.check_slot(*self._files(0x1E0000, 1_432_864)), 0)   # plain C5 on min_spiffs
        self.assertEqual(admin.check_slot(*self._files(None, 1_000)), 3)           # no table


class InstalledPickTests(unittest.TestCase):
    """Runs the same shell the flash job builds for "installed firmware", with a fake esptool."""

    def run_pick(self, slot):
        d = tempfile.mkdtemp()
        tool = os.path.join(d, "esptool")
        with open(tool, "w") as f:
            f.write(FAKE_ESPTOOL)
        os.chmod(tool, os.stat(tool).st_mode | stat.S_IEXEC)
        tab, log = os.path.join(d, "pt.bin"), os.path.join(d, "log")
        with open(tab, "wb") as f:
            f.write(table(slot))
        fw = os.path.join(d, "fw")
        os.makedirs(fw)
        for name, size in (("esp32c5", 1_432_864), ("esp32c5-cc1101", 1_968_192)):
            with open(os.path.join(fw, f"wavelens-{name}.bin"), "wb") as f:
                f.write(b"\0" * size)
        src = open(admin.__file__).read()
        start = src.index("pick = ('c=$(")
        end = src.index("'k=${c%%-*};", start)
        end = src.index("')", end) + 2
        ns = {}
        exec(src[start:end].strip(), ns)
        env = dict(os.environ, P="/dev/null", D=fw, PY=sys.executable, ADMIN=admin.__file__,
                   CC=str(admin.CC1101_SLOT), OTA="", TABLE=tab, LOG=log)
        r = subprocess.run(["/bin/sh", "-c", ns["pick"], "pick", tool], env=env, capture_output=True, text=True)
        wrote = open(log).read() if os.path.exists(log) else ""
        return r.returncode, r.stdout, wrote

    def test_cc1101_board_gets_cc1101_build(self):
        rc, out, wrote = self.run_pick(0x1F0000)
        self.assertEqual(rc, 0, out)
        self.assertIn("wavelens-esp32c5-cc1101.bin", wrote)
        self.assertIn("--chip esp32c5 ", wrote)

    def test_plain_c5_board_gets_plain_build(self):
        rc, out, wrote = self.run_pick(0x1E0000)
        self.assertEqual(rc, 0, out)
        self.assertIn("wavelens-esp32c5.bin", wrote)


class UploadTests(unittest.TestCase):
    """The upload path's shell (a plain .bin at 0x10000): refused on a board whose slot is too small."""

    def run_app(self, slot, size):
        d = tempfile.mkdtemp()
        tool = os.path.join(d, "esptool")
        with open(tool, "w") as f:
            f.write(FAKE_ESPTOOL)
        os.chmod(tool, os.stat(tool).st_mode | stat.S_IEXEC)
        tab, log, img = os.path.join(d, "pt.bin"), os.path.join(d, "log"), os.path.join(d, "up.bin")
        with open(tab, "wb") as f:
            f.write(table(slot))
        with open(img, "wb") as f:
            f.write(b"\0" * size)
        src = open(admin.__file__).read()
        start = src.index("app = ('T=$(mktemp);")
        end = src.index("')", src.index("write_flash $OTA 0x10000 \"$F\"", start)) + 2
        ns = {}
        exec(src[start:end].strip(), ns)
        env = dict(os.environ, P="/dev/null", F=img, PY=sys.executable, ADMIN=admin.__file__, OTA="", TABLE=tab, LOG=log)
        r = subprocess.run(["/bin/sh", "-c", ns["app"], "app", tool], env=env, capture_output=True, text=True)
        return r.returncode, r.stdout, os.path.exists(log)

    def test_too_big_refused_and_nothing_written(self):
        rc, out, wrote = self.run_app(0x1E0000, 1_968_192)
        self.assertEqual(rc, 3)
        self.assertIn("browser flasher", out)
        self.assertFalse(wrote)

    def test_fits_written(self):
        rc, out, wrote = self.run_app(0x1F0000, 1_968_192)
        self.assertEqual(rc, 0, out)
        self.assertTrue(wrote)


if __name__ == "__main__":
    unittest.main()
