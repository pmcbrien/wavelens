"""MPT 1327 decoder: codeword check, message fields, and FFSK audio in → grants out."""
import os
import random
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import mpt1327 as M  # noqa: E402

SYS = 0x2A51
CCSC = M.ccsc(SYS)


def slots(*addr):
    bits = [1, 0] * 16
    for cw in addr:
        bits += M.bits_of(CCSC) + M.bits_of(cw)
    return bits + [1, 0] * 8


def noisy(pcm: bytes, sigma: float, seed: int = 7, dc: int = 0) -> bytes:
    r = random.Random(seed)
    n = len(pcm) // 2
    v = struct.unpack("<%dh" % n, pcm)
    return struct.pack("<%dh" % n, *[max(-32768, min(32767, int(x + r.gauss(0, sigma)) + dc)) for x in v])


class Codeword(unittest.TestCase):
    def test_system_codeword_ends_in_sync_and_checks(self):
        self.assertEqual(CCSC & 0xFFFF, M.SYNC)
        self.assertEqual((CCSC >> 16) & 0xFFFF, M.PREAMBLE)
        self.assertEqual((CCSC >> 48) & 0x7FFF, SYS)
        self.assertTrue(M.codeword_ok(CCSC))

    def test_any_single_or_double_bit_error_is_caught(self):
        cw = M.gtc(12, 345, 21, 99)
        self.assertTrue(M.codeword_ok(cw))
        for i in range(64):
            self.assertFalse(M.codeword_ok(cw ^ (1 << i)), i)
            self.assertFalse(M.codeword_ok(cw ^ (1 << i) ^ (1 << ((i + 7) % 64))), i)

    def test_gtc_fields_and_no_caller(self):
        ev = M.parse(M.gtc(12, 345, 21, 99))
        self.assertEqual((ev["kind"], ev["pfix"], ev["ident"], ev["chan"], ev["data"]), ("gtc", 12, 345, 21, False))
        self.assertNotIn(99, ev.values())            # the calling unit is not reported
        self.assertTrue(M.parse(M.gtc(1, 2, 3, 4, data=True))["data"])
        self.assertEqual(M.parse(M.aloha())["kind"], "aloha")

    def test_fleetcoms_channel_plan(self):
        base, step = M.plan_for(416.2)
        self.assertAlmostEqual(M.chan_mhz(1, base, step), 415.575, places=4)
        self.assertAlmostEqual(M.chan_mhz(51, base, step), 416.2, places=4)
        self.assertIsNone(M.plan_for(163.5))


class Audio(unittest.TestCase):
    def decode(self, pcm, rate=12000, chunk=2400):
        d = M.Decoder(rate)
        out = []
        for i in range(0, len(pcm), chunk):
            out += d.feed(pcm[i:i + chunk])
        return d, out

    def test_clean_signal(self):
        d, out = self.decode(M.ffsk(slots(M.aloha(), M.gtc(12, 345, 21, 99), M.aloha())))
        self.assertEqual([e["kind"] for e in out], ["aloha", "gtc", "aloha"])
        self.assertEqual(out[1]["chan"], 21)
        self.assertEqual(out[1]["sys"], SYS)

    def test_noise_dc_offset_and_odd_chunks(self):
        bits = [0, 1, 1] + slots(*[M.gtc(3, 100 + i, 40 + i, 7) for i in range(12)])   # start off the bit grid
        pcm = noisy(M.ffsk(bits), sigma=2500.0, dc=3000)
        pcm = b"\x10\x00" * 37 + pcm                # and off the sample grid
        d, out = self.decode(pcm, chunk=1001 * 2)
        got = [e["chan"] for e in out if e["kind"] == "gtc"]
        self.assertGreaterEqual(len(got), 11)
        self.assertEqual(got, sorted(set(got)))      # each codeword once, in order
        self.assertTrue(set(got) <= set(range(40, 52)))

    def test_24k_rate(self):
        d, out = self.decode(M.ffsk(slots(M.gtc(1, 2, 3, 4)), rate=24000), rate=24000)
        self.assertEqual([e["chan"] for e in out], [3])

    def test_noise_alone_gives_nothing(self):
        r = random.Random(1)
        pcm = struct.pack("<24000h", *[int(r.gauss(0, 6000)) for _ in range(24000)])
        d, out = self.decode(pcm)
        self.assertEqual(out, [])

    def test_rate_must_fit_the_baud(self):
        with self.assertRaises(ValueError):
            M.Decoder(16000)


if __name__ == "__main__":
    unittest.main()
