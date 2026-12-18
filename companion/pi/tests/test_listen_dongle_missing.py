"""The listening dongle not on USB: the Pi says which one and what else could listen, waits instead of
starting decoders on nothing (APCO25 crashed with 'NoneType' get_gain_names), and the app can move
listening to another dongle. Also: all-digit serials are checked on the bus before a sweep starts.
Made-up serials; no radio is touched.
    python3 -m unittest companion/pi/tests/test_listen_dongle_missing.py
"""
from __future__ import annotations

import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))


def load_bridge():
    argv, sys.argv = sys.argv, ["bridge"]
    try:
        spec = importlib.util.spec_from_file_location("wavelens_bridge_for_dongle_test",
                                                      os.path.join(HERE, "..", "wavelens_bridge.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.argv = argv


LISTEN_SN, SWEEP_SN, SPARE_SN = "00004051", "00000001", "00005945"


class OnBus(unittest.TestCase):
    def setUp(self):
        self.b = load_bridge()

    def test_all_digit_serial_is_a_serial(self):
        self.assertFalse(self.b.rtl_on_bus("97685945", ["00000001"]))
        self.assertTrue(self.b.rtl_on_bus("97685945", ["97685945"]))
        self.assertFalse(self.b.rtl_on_bus("00000001", []))

    def test_short_number_is_an_index(self):
        self.assertTrue(self.b.rtl_on_bus("1", ["a", "b"]))
        self.assertFalse(self.b.rtl_on_bus("2", ["a", "b"]))
        self.assertFalse(self.b.rtl_on_bus("0", []))

    def test_no_device_means_any(self):
        self.assertTrue(self.b.rtl_on_bus("", ["x"]))
        self.assertFalse(self.b.rtl_on_bus("", []))

    def test_dongle_gone_lines(self):
        self.assertTrue(self.b.dongle_gone(["AttributeError: 'NoneType' object has no attribute 'get_gain_names'"]))
        self.assertTrue(self.b.dongle_gone(["No supported devices found."]))
        self.assertFalse(self.b.dongle_gone(["usb_claim_interface error -6"]))


class MissingListenDongle(unittest.TestCase):
    def setUp(self):
        b = self.b = load_bridge()
        self.sent = []
        b.emit = self.sent.append
        b.hello = lambda *a, **k: None
        b.LISTEN["dev"] = LISTEN_SN
        b.SWEEP_DEVS.clear()
        b.SWEEP_DEVS.add(SWEEP_SN)
        b.AUTO["rtl433"] = None
        b.AUTO["listen_home"] = None

    def test_info_names_the_missing_one_and_the_others(self):
        info = self.b.listen_dongle_info([SWEEP_SN, SPARE_SN])
        self.assertEqual(info["missing"], LISTEN_SN)
        self.assertEqual(info["others"], [{"serial": SWEEP_SN, "role": "sweep"}, {"serial": SPARE_SN, "role": "free"}])
        self.assertIsNone(self.b.listen_dongle_info([LISTEN_SN, SWEEP_SN]))

    def test_waits_says_once_and_goes_on_when_it_returns(self):
        b = self.b
        gen = b.LISTEN["gen"]
        looks = iter([[SWEEP_SN], [SWEEP_SN], [SWEEP_SN], [SWEEP_SN, LISTEN_SN]])
        slept = []
        self.assertTrue(b.listen_wait_dongle(gen, look=lambda: next(looks), sleep=slept.append))
        said = [m for m in self.sent if m.get("dongle")]
        self.assertEqual(len(said), 1)                       # said once, not every two seconds
        self.assertEqual(said[0]["listen"], "off")
        self.assertEqual(said[0]["dongle"]["missing"], LISTEN_SN)
        self.assertIn("…4051", said[0]["msg"])
        self.assertEqual(len(slept), 3)

    def test_no_other_dongle_says_how_to_fix(self):
        b = self.b
        gen = b.LISTEN["gen"]
        looks = iter([[], [LISTEN_SN]])
        b.listen_wait_dongle(gen, look=lambda: next(looks), sleep=lambda s: None)
        msg = next(m for m in self.sent if m.get("dongle"))
        self.assertEqual(msg["dongle"]["others"], [])
        self.assertIn("powered hub", msg["msg"])

    def test_replaced_listen_stops_waiting(self):
        b = self.b
        gen = b.LISTEN["gen"]

        def sleep(_):
            b.LISTEN["gen"] += 1                              # the app asked for something else
        self.assertFalse(b.listen_wait_dongle(gen, look=lambda: [SWEEP_SN], sleep=sleep))

    def test_present_dongle_does_not_wait(self):
        b = self.b
        self.assertTrue(b.listen_wait_dongle(b.LISTEN["gen"], look=lambda: [LISTEN_SN], sleep=self.fail))
        self.assertEqual(self.sent, [])

    def test_move_to_another_dongle(self):
        b = self.b
        b.LISTEN["req"] = (155.0, "fm", 30)
        gen = b.LISTEN["gen"]
        msg = b.listen_move(SPARE_SN, [SWEEP_SN, SPARE_SN])
        self.assertEqual(b.LISTEN["dev"], SPARE_SN)
        self.assertEqual(b.AUTO["listen_home"], LISTEN_SN)   # gets listening back when it returns
        self.assertGreater(b.LISTEN["gen"], gen)             # the waiting listen starts again on the new one
        self.assertIn("…5945", msg)
        b.LISTEN["req"] = None

    def test_move_refuses_a_dongle_not_on_usb(self):
        b = self.b
        msg = b.listen_move("12345678", [SWEEP_SN])
        self.assertEqual(b.LISTEN["dev"], LISTEN_SN)
        self.assertIn("nothing changed", msg)

    def test_caps_say_the_app_can_move_it(self):
        self.assertIn("listendev", self.b.CAPS)


if __name__ == "__main__":
    unittest.main()
