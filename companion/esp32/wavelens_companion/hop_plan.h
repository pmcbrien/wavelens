// Which Wi-Fi channel to listen on next while hopping. Plain C++ (no Arduino), so it can be tested on a PC.
//
// A flat walk over every channel visited each one once per 3.25 s at 2.4 GHz and once per 9.5 s on a
// dual-band board, so a router passing at road speed was often heard late (Dec 2026). Access points sit
// almost entirely on 1, 6 and 11 at 2.4 GHz and on the non-DFS channels at 5 GHz, so each round listens to
// all the 2.4 GHz primaries, two of the 5 GHz primaries and one of the remaining channels:
//   2.4 GHz board: 1, 6, 11 every 1 s; any other channel every 10 s.
//   dual band:     1, 6, 11 every 1.5 s; a 5 GHz primary every 6 s; any other channel every 40 s.
#pragma once
#include <stdint.h>

struct HopPlan {
  uint8_t p24[3], n24 = 0;      // 1, 6, 11 that are in the list
  uint8_t p5[8], n5 = 0;        // 36-48 and 149-161 that are in the list
  uint8_t rest[48], nRest = 0;  // everything else
  uint8_t i5 = 0, iRest = 0, slot = 0;

  static bool in(const uint8_t* set, uint8_t n, uint8_t c) { for (uint8_t i = 0; i < n; i++) if (set[i] == c) return true; return false; }

  void build(const uint8_t* list, uint8_t count) {
    static const uint8_t A[] = {1, 6, 11}, B[] = {36, 40, 44, 48, 149, 153, 157, 161};
    n24 = n5 = nRest = i5 = iRest = slot = 0;
    for (uint8_t i = 0; i < count && i < 48; i++) {
      uint8_t c = list[i];
      if (in(A, sizeof A, c)) { if (n24 < 3) p24[n24++] = c; }
      else if (in(B, sizeof B, c)) { if (n5 < 8) p5[n5++] = c; }
      else rest[nRest++] = c;
    }
  }

  uint8_t roundLen() const { return n24 + (n5 >= 2 ? 2 : n5) + (nRest ? 1 : 0); }

  // The next channel; 0 when the list is empty.
  uint8_t next() {
    uint8_t len = roundLen();
    if (!len) return 0;
    uint8_t s = slot;
    slot = (uint8_t)((slot + 1) % len);
    if (s < n24) return p24[s];
    s -= n24;
    uint8_t five = n5 >= 2 ? 2 : n5;
    if (s < five) { uint8_t c = p5[i5]; i5 = (uint8_t)((i5 + 1) % n5); return c; }
    uint8_t c = rest[iRest]; iRest = (uint8_t)((iRest + 1) % nRest); return c;
  }
};
