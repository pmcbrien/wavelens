#!/usr/bin/env python3
"""
MPT 1327 control-channel decoder for the Wavelens bridge.

An MPT 1327 trunked system (Telstra Fleetcoms in Australia, many utilities and fleets elsewhere) carries
ordinary narrow FM voice; only its signalling is digital: 1200 bit/s FFSK on the FM audio (a '1' is one cycle
of 1200 Hz, a '0' one and a half cycles of 1800 Hz). The control channel sends 128-bit slots: a control
channel system codeword (0, the 15-bit system code, a completion sequence, 16 bits of preamble, and check
bits that are the sync word 0xC4D7) and then one 64-bit address codeword. dsd-fme has no decoder for it, so
this one reads rtl_fm's discriminator audio, recovers the bits and turns "go to channel" (GTC) messages into
voice grants: (called group, channel number, voice frequency). The bridge then retunes rtl_fm to the voice
channel for the call, the way smartnet.py's grants are used.

What it follows: speech GTCs. What it reports but the bridge does not tune: data calls. The calling unit's
number in a GTC is never printed. Nothing here transmits.

Codeword check (MPT 1327 section 3.2.3; the same as the CML/MX-COM modem chips implement): 48 information
bits, 15 check bits from the generator x^15+x^14+x^13+x^11+x^4+x^2+1 with the last one inverted, and an
even parity bit over the other 63.

Standalone test:  rtl_fm -f 415.7M -M fm -s 12k -g 40 - | python3 mpt1327.py --rate 12000 --base 415.5625
"""
import argparse
import json
import math
import struct
import sys
import time

BAUD = 1200
SYNC = 0xC4D7                # control channel; the traffic channel's SYNT (0x3B28) is its inverse
PREAMBLE = 0xAAAA
GEN = 0x6815                 # x^14+x^13+x^11+x^4+x^2+1 (x^15 implied)
PHASES = 5                   # bit clocks tried side by side; the codeword check picks the right one

# Channel number → MHz where the numbering is known: (control channel from, to, base MHz, step kHz).
# freq = base + channel × step. Telstra Fleetcoms UHF (Australia): base 415.5625, 12.5 kHz.
KNOWN_PLANS = [(403.0, 420.0, 415.5625, 12.5)]


def check16(info48: int) -> int:
    """The 16 bits that follow 48 information bits: 15 check bits (last inverted) and even parity."""
    crc = 0
    for i in range(47, -1, -1):
        bit = (info48 >> i) & 1
        top = (crc >> 14) & 1
        crc = (crc << 1) & 0x7FFF
        if top ^ bit:
            crc ^= GEN
    crc ^= 1
    parity = bin((info48 << 15) | crc).count("1") & 1
    return (crc << 1) | parity


def codeword(info48: int) -> int:
    return (info48 << 16) | check16(info48)


def codeword_ok(cw64: int) -> bool:
    return check16(cw64 >> 16) == (cw64 & 0xFFFF)


def ccsc(sys_code: int) -> int:
    """The control channel system codeword for a system code: its check bits must come out as SYNC, which
    the 16-bit completion sequence is chosen for. (Used by the tests and the --selftest signal.)"""
    for ccs in range(0x10000):
        info = ((sys_code & 0x7FFF) << 32) | (ccs << 16) | PREAMBLE
        if check16(info) == SYNC:
            return (info << 16) | SYNC
    raise ValueError("no completion sequence")


def gtc(pfix: int, ident1: int, chan: int, ident2: int, data: bool = False, n: int = 0) -> int:
    """A go-to-channel address codeword (for tests)."""
    info = (1 << 47) | ((pfix & 0x7F) << 40) | ((ident1 & 0x1FFF) << 27) | (0 << 26) | ((1 if data else 0) << 25) \
        | ((chan & 0x3FF) << 15) | ((ident2 & 0x1FFF) << 2) | (n & 3)
    return codeword(info)


def aloha(pfix: int = 0, ident1: int = 8191) -> int:
    """An ALH address codeword (for tests): bit 22 set, CAT 000, TYPE 00."""
    info = (1 << 47) | ((pfix & 0x7F) << 40) | ((ident1 & 0x1FFF) << 27) | (1 << 26)
    return codeword(info)


def parse(cw64: int) -> dict:
    """An address codeword that passed its check → what it says."""
    info = cw64 >> 16
    if not (info >> 47) & 1:
        return {"kind": "data"}                       # a data codeword (part of a longer message)
    pfix = (info >> 40) & 0x7F
    ident1 = (info >> 27) & 0x1FFF
    if not (info >> 26) & 1:
        return {"kind": "gtc", "pfix": pfix, "ident": ident1, "data": bool((info >> 25) & 1),
                "chan": (info >> 15) & 0x3FF}          # IDENT2 (the caller) is deliberately not returned
    cat, typ, func = (info >> 23) & 7, (info >> 21) & 3, (info >> 18) & 7
    name = "aloha" if (cat, typ) == (0, 0) else "other"
    return {"kind": name, "pfix": pfix, "ident": ident1, "cat": cat, "type": typ, "func": func}


def plan_for(cc_mhz: float):
    for lo, hi, base, step in KNOWN_PLANS:
        if lo <= cc_mhz <= hi:
            return base, step
    return None


def chan_mhz(chan: int, base: float, step_khz: float) -> float:
    return round(base + chan * step_khz / 1000.0, 5)


class Decoder:
    """s16 mono audio in → events out. rate must be a multiple of 1200 (12000 is plenty)."""

    def __init__(self, rate: int):
        if rate % BAUD:
            raise ValueError("rate must be a multiple of 1200")
        n = self.n = rate // BAUD
        w = 2 * math.pi / rate
        self.c1 = [math.cos(w * 1200 * i) for i in range(n)]
        self.s1 = [math.sin(w * 1200 * i) for i in range(n)]
        self.c0 = [math.cos(w * 1800 * i) for i in range(n)]
        self.s0 = [math.sin(w * 1800 * i) for i in range(n)]
        self.offs = [k * n // PHASES for k in range(PHASES)]
        self.buf = []
        self.dc = 0.0
        self.pos = 0                               # samples consumed, for de-duplicating across bit clocks
        self.reg = [0] * PHASES                    # the last 64 bits on each clock
        self.want = [0] * PHASES                   # bits still to collect for the codeword after a sync
        self.cw = [0] * PHASES
        self.sys = [None] * PHASES
        self.last = (0, -10 ** 9)
        self.syncs = self.good = self.bad = 0

    def feed(self, pcm: bytes) -> list:
        out = []
        k = len(pcm) // 2
        if not k:
            return out
        dc = self.dc
        for v in struct.unpack("<%dh" % k, pcm[:k * 2]):
            dc += (v - dc) * 0.002                  # the discriminator's DC (tuning error) would leak into 1800 Hz
            self.buf.append(v - dc)
        self.dc = dc
        n, buf = self.n, self.buf
        c1, s1, c0, s0 = self.c1, self.s1, self.c0, self.s0
        i = 0
        while len(buf) - i >= 2 * n:
            for ph in range(PHASES):
                a = i + self.offs[ph]
                seg = buf[a:a + n]
                i1 = q1 = i0 = q0 = 0.0
                for j in range(n):
                    x = seg[j]
                    i1 += x * c1[j]; q1 += x * s1[j]
                    i0 += x * c0[j]; q0 += x * s0[j]
                bit = 1 if i1 * i1 + q1 * q1 > i0 * i0 + q0 * q0 else 0
                ev = self._bit(ph, bit)
                if ev:
                    out.append(ev)
            i += n
            self.pos += n
        del buf[:i]
        return out

    def _bit(self, ph: int, bit: int):
        if self.want[ph]:
            self.cw[ph] = (self.cw[ph] << 1) | bit
            self.want[ph] -= 1
            self.reg[ph] = ((self.reg[ph] << 1) | bit) & 0xFFFFFFFFFFFFFFFF
            if self.want[ph]:
                return None
            cw = self.cw[ph]
            if self.last[0] == cw and self.pos - self.last[1] <= 2 * self.n:
                return None                         # the neighbouring bit clock read the same codeword
            if not codeword_ok(cw):
                self.bad += 1
                return None
            self.last = (cw, self.pos)
            self.good += 1
            ev = parse(cw)
            ev["sys"] = self.sys[ph]
            return ev
        reg = self.reg[ph] = ((self.reg[ph] << 1) | bit) & 0xFFFFFFFFFFFFFFFF
        if reg & 0xFFFF == SYNC and (reg >> 16) & 0xFFFF == PREAMBLE:
            self.syncs += 1
            # the 64 bits ending here are the system codeword: 0, SYS(15), completion, preamble, SYNC
            self.sys[ph] = (reg >> 48) & 0x7FFF if codeword_ok(reg) and not reg >> 63 else self.sys[ph]
            self.want[ph], self.cw[ph] = 64, 0
        return None


def ffsk(bits, rate: int = 12000, amp: float = 8000.0) -> bytes:
    """Bits → phase-continuous FFSK as s16 audio (for tests and --selftest)."""
    n = rate // BAUD
    ph, out = 0.0, []
    for b in bits:
        step = 2 * math.pi * (1200 if b else 1800) / rate
        for _ in range(n):
            out.append(int(amp * math.sin(ph)))
            ph += step
    return struct.pack("<%dh" % len(out), *out)


def bits_of(word: int, width: int = 64):
    return [(word >> i) & 1 for i in range(width - 1, -1, -1)]


def main() -> None:
    ap = argparse.ArgumentParser(description="MPT 1327 control-channel decoder: rtl_fm s16 audio on stdin → events on stdout")
    ap.add_argument("--rate", type=int, default=12000, help="sample rate of the audio on stdin (rtl_fm -s), a multiple of 1200")
    ap.add_argument("--cc", type=float, default=0.0, help="the control channel in MHz (picks a known channel plan)")
    ap.add_argument("--base", type=float, default=0.0, help="channel plan base in MHz (channel 0); overrides the known plans")
    ap.add_argument("--step", type=float, default=12.5, help="channel spacing in kHz")
    a = ap.parse_args()
    plan = (a.base, a.step) if a.base else plan_for(a.cc)
    dec = Decoder(a.rate)
    said_sys, last_stats, last_idle = None, time.time(), 0.0

    def put(d: dict) -> None:
        sys.stdout.write(json.dumps(d) + "\n")
        sys.stdout.flush()

    while True:
        pcm = sys.stdin.buffer.read(2400)
        if not pcm:
            break
        now = time.time()
        for ev in dec.feed(pcm):
            if ev.get("sys") is not None and ev["sys"] != said_sys:
                said_sys = ev["sys"]
                put({"ev": "sysid", "sysid": said_sys, "plan": list(plan) if plan else None})
            if ev["kind"] == "gtc":
                mhz = chan_mhz(ev["chan"], *plan) if plan else None
                put({"ev": "grant", "tg": ev["ident"], "pfix": ev["pfix"], "chan": ev["chan"], "mhz": mhz, "data": ev["data"]})
            elif now - last_idle > 2.0:
                last_idle = now
                put({"ev": "idle"})
        if now - last_stats > 10.0:
            last_stats = now
            put({"ev": "stats", "syncs": dec.syncs, "good": dec.good, "bad": dec.bad})


if __name__ == "__main__":
    main()
