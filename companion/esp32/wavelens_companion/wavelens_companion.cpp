/*
 * Wavelens companion — ESP32 firmware
 *
 * A second radio for the Wavelens Android and iPhone/iPad apps. The ESP32 sniffs Wi-Fi management frames
 * (beacons, probe responses) and BLE advertisements, and pushes every hit to the phone as
 * one JSON line over a BLE GATT notify characteristic. The phone can tell it which Wi-Fi
 * channels to park on. Optionally: an RX5808 5.8 GHz receiver sweeps for analog video carriers
 * (FPV / older camera links); a CC1101 / SX1276 decodes 433/315 MHz sensors and, with HAS_SPECTRUM,
 * draws the app's spectrum and reports carriers; an SA818 FM module makes it an analog scanner for
 * the app's Scanner tab (Listen, Follow, scan list, audio over BLE). What it cannot do is digital
 * voice or trunking — that is the Raspberry Pi bridge. Nothing here ever touches the internet.
 *
 * Protocol: see ../../README.md (newline-delimited JSON, service 57617665-6c65-6e73-0100-…).
 *
 * Boards: ESP32-WROOM-32U / ESP32-S3-WROOM-1U / ESP32-C3 — the "U" variants have a u.FL
 * antenna connector, which is the whole point if you want a directional antenna. Classic
 * ESP32 / S3 / C3 are 2.4 GHz only; the 5 GHz band command is honoured only on an ESP32-C5.
 *
 * Libraries (Arduino IDE → Library Manager):
 *   - NimBLE-Arduino 2.x  (h2zero)
 *   - rtl_433_ESP (NorthernMan54) + RadioLib + ArduinoJson, only with HAS_SUBGHZ. rtl_433_ESP is
 *     configured by build flags (-DRF_SX1276 or -DRF_CC1101 and the module's pins), so it is a
 *     PlatformIO build; the platformio.ini next to this file has a working example.
 * Board package: esp32 by Espressif 3.x. Partition scheme: anything with ≥ 1.5 MB app.
 *
 * Status: written against the NimBLE 2.x and ESP-IDF 5 APIs as documented; not yet
 * compiled on hardware by the author. Expect to fix a signature or two on first build.
 */

#include <Arduino.h>
#include <NimBLEDevice.h>
#include <WiFi.h>
#include <algorithm>
#include "esp_wifi.h"
#include "esp_mac.h"
#include "soc/soc_caps.h"
#include <Update.h>
#include "freertos/semphr.h"
#include <Preferences.h>
#include "hop_plan.h"

static void candAdd(float mhz);               // a carrier the spectrum sweep found: Follow may tune it (SA818)
static void subghzInit();

// ------------------------------------------------------------------ config

#ifndef WL_VERSION
#define WL_VERSION  "dev"        // platformio.ini injects companion/VERSION; Arduino IDE builds say "dev"
#endif
#define FW_NAME     "wavelens-esp32 " WL_VERSION
#ifndef WL_BUILD
#define WL_BUILD    "local"      // version.py injects the commit; only the boot line prints it
#endif
// Status LED. digitalWrite() on RGB_BUILTIN drives an addressable (WS2812) LED as a NeoPixel; that is only
// right where the boards this image goes on really have one. The one esp32c3 image is built for the
// C3-DevKitM-1 (whose variant defines RGB_BUILTIN, a WS2812 on GPIO 8) but mostly lands on C3 SuperMini-class
// boards, where GPIO 8 is a plain blue LED, active low: NeoPixel pulses only made it flicker. So the C3 drives
// GPIO 8 as a plain LED (on the DevKitM-1's WS2812 that just stays dark); the S3 / C5 / C6 dev kits keep their
// RGB LED. Your own board: -DLED_PIN=<gpio> (add -DLED_ACTIVE_LOW if it lights on LOW), or -DLED_PIN=-1 for none.
#ifndef LED_PIN
  #if defined(CONFIG_IDF_TARGET_ESP32C3)
    #define LED_PIN 8
    #ifndef LED_ACTIVE_LOW
      #define LED_ACTIVE_LOW
    #endif
  #elif defined(RGB_BUILTIN)
    #define LED_PIN RGB_BUILTIN  // S3 / C5 / C6 dev kits: an addressable RGB LED; the Arduino core drives it with digitalWrite
  #else
    #define LED_PIN 2            // on-board LED on most DevKit boards; set -1 if yours has none
  #endif
#endif
#ifdef LED_ACTIVE_LOW
  #define LED_ON  LOW
  #define LED_OFF HIGH
#else
  #define LED_ON  HIGH
  #define LED_OFF LOW
#endif
// Which image this is ("esp32", "esp32s3", "esp32c3", "esp32c5", "esp32c6"): sent in the hello so the phone
// and the Pi only ever push this board the matching update. A build with a module fitted names itself apart
// (-DWL_CHIP="esp32c5-cc1101"), so a plain C5 image, which has no CC1101 code, is never offered to it.
#ifndef WL_CHIP
#define WL_CHIP     CONFIG_IDF_TARGET
#endif
#define SVC_UUID    "57617665-6c65-6e73-0100-000000000001"
#define TX_UUID     "57617665-6c65-6e73-0100-000000000002"
#define RX_UUID     "57617665-6c65-6e73-0100-000000000003"
#define AU_UUID     "57617665-6c65-6e73-0100-000000000004"   // audio frames while listening (same as the Pi bridge)
#define OTA_UUID    "57617665-6c65-6e73-0100-000000000005"   // firmware update: raw .bin chunks from the phone (see otaCommand)

// #define HAS_RX5808           // uncomment if an RX5808 5.8 GHz module is wired (see below)
// #define HAS_SUBGHZ           // uncomment for a CC1101 / SX1276 sub-GHz receiver via the rtl_433_ESP library (see below)
// #define HAS_SPECTRUM         // uncomment for RSSI spectrum sweeps on that same SX1276 / CC1101 (RadioLib; see below)
// #define HAS_SA818_U          // uncomment for an SA818-U / DRA818U 400–480 MHz FM receiver module (analog scanner; see below)
// #define HAS_SA818_V          // uncomment for an SA818-V / DRA818V 134–174 MHz module (a second UART; both can be fitted)

// SA818 wiring (classic ESP32 pins; change for your board). The module's audio out goes through a
// 1 µF capacitor into a 10k/10k divider to a 1.65 V midpoint, then into the ADC pin. SQ is the module's
// squelch-detect output: low while a carrier is open. PD (power down) and PTT are tied high (receive only).
#define SA818U_TX    17         // ESP32 → module RXD
#define SA818U_RX    16         // module TXD → ESP32
#define SA818U_SQ    4          // module SQ → ESP32 (input, active low)
#define SA818U_AUDIO 36         // ADC1_CH0 (VP): module AF out via the divider
#define SA818V_TX    25
#define SA818V_RX    26
#define SA818V_SQ    27
#define SA818V_AUDIO 39         // ADC1_CH3 (VN)

// Spectrum reach of the sub-GHz chip (HAS_SPECTRUM): SX1276 433-variant 410–525; 868/915-variant 862–1020;
// CC1101 300–348 / 387–464 / 779–928 (give it the one range you care about).
#ifndef SPEC_LO
#define SPEC_LO 410.0
#endif
#ifndef SPEC_HI
#define SPEC_HI 525.0
#endif
#define _STR2(x) #x
#define _STR(x) _STR2(x)
#ifdef HAS_SPECTRUM
#define SPEC_RANGE_STR _STR(SPEC_LO) "," _STR(SPEC_HI)
#else
#define SPEC_RANGE_STR ""
#endif
#define RX5808_DATA  23         // RX5808 CH1 (SPI data)
#define RX5808_LE    22         // RX5808 CH2 (latch enable)
#define RX5808_CLK   21         // RX5808 CH3 (SPI clock)
#define RX5808_RSSI  34         // RX5808 RSSI, analog, through a 10k/10k divider if > 3.3 V

static const uint32_t HOP_MS        = 250;    // dwell per channel when hopping
static const uint32_t WIFI_RATE_MS  = 1500;   // per-BSSID report rate
static const uint32_t BLE_RATE_MS   = 1000;   // per-address report rate
static const int      RSSI_FLOOR    = -100;   // report everything; the phone decides

// ------------------------------------------------------------------ state

enum Mode { M_BOTH, M_WIFI, M_BLE, M_RF };
static Mode     mode = M_BOTH;
static char     band[8] = "all";
static bool     hopping = true;
static char     devName[24] = "Wavelens-0000";   // "Wavelens-" + last 4 hex of the BT address, or the owner's own name (see nameCommand)
static char     pairCode[5] = "0000";
static uint32_t blinkUntil = 0;
static uint8_t  chList[48];   // 13 at 2.4 GHz + 25 at 5 GHz on a C5
static uint8_t  chCount = 0;
static uint8_t  chIdx = 0;
static HopPlan  hopPlan;      // hopping: the common channels more often than the rest (hop_plan.h)
static uint32_t lastHop = 0;
static uint8_t  curCh = 1;

// Direction finding (cap "df"). The owner says which side of the car (or room) this Spotter's antenna faces;
// kept in flash and sent in every hello, so whoever coordinates several Spotters (the Pi, else the phone or
// the desktop app) can turn their signal strengths into an arrow. "" = not set: the board takes no part in a
// bearing. Names match the desktop app's mounts. See faceCommand.
static const char* const FACES[] = {"front", "front-right", "right", "rear-right", "rear", "rear-left", "left", "front-left"};
static char     face[12] = "";
// A converge: the coordinator moves every Spotter with a facing to one Wi-Fi channel for a moment, so they all
// measure the same device at the same time, then each goes back to its own job on its own. tuneUntil 0 = not
// tuned. While tuned the board sniffs Wi-Fi even in Bluetooth-only mode, and reports the device asked for
// faster than the normal per-BSSID rate, so the coordinator gets several readings to take a median of.
static volatile uint32_t tuneUntil = 0;
static uint8_t           tuneCh = 0;
static uint8_t           tuneId[6];
static volatile bool     tuneHasId = false;
static const uint32_t    TUNE_MIN_MS = 300, TUNE_MAX_MS = 5000, TUNE_DEF_MS = 2000;
static const uint32_t    TUNE_RATE_MS = 200;   // per-BSSID report rate for the device being measured

static const uint8_t CH_24[] = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13};
#if SOC_WIFI_SUPPORT_5G
// ESP32-C5: the 20 MHz 5 GHz channels (UNII-1 to UNII-3); the country setting limits what is legal to send,
// and this firmware only listens.
static const uint8_t CH_5[] = {36, 40, 44, 48, 52, 56, 60, 64, 100, 104, 108, 112, 116, 120, 124, 128,
                               132, 136, 140, 144, 149, 153, 157, 161, 165};
#endif

static NimBLEServer*         server = nullptr;
static NimBLECharacteristic* txChar = nullptr;
static NimBLECharacteristic* rxChar = nullptr;
static volatile bool         linked = false;
static uint16_t              cpHandle = 0xFFFF;   // the phone's connection handle (0xFFFF = none)

// Lock (opt-in, off by default). Locked, the board only talks to a phone that has paired with its 6-digit
// passkey: the system pairing prompt appears on first connect, the bond is kept in flash, and an unpaired
// connection gets no data and every command / firmware write is refused. The passkey is random, made on
// first boot and kept in NVS; it is printed on the serial console at boot and told to the phone once, when
// the phone locks the board. Unlock: {"c":"lock","v":false} from a paired phone, {"c":"unlock"} on the USB
// serial port, or hold BOOT for 5 s — each forgets every paired phone and makes a new passkey.
#ifndef RESET_BTN_PIN
  #if defined(CONFIG_IDF_TARGET_ESP32C3) || defined(CONFIG_IDF_TARGET_ESP32C6)
    #define RESET_BTN_PIN 9      // BOOT on C3 / C6 boards (C3 SuperMini, XIAO, DevKits)
  #elif defined(CONFIG_IDF_TARGET_ESP32C5)
    #define RESET_BTN_PIN 28     // BOOT on the C5-DevKitC-1
  #else
    #define RESET_BTN_PIN 0      // BOOT on classic ESP32 / S3 DevKit boards
  #endif
#endif                           // -DRESET_BTN_PIN=-1 disables the 5-s hold
static bool          locked = false;
static uint32_t      passkey = 0;
static volatile bool secured = false;   // this connection is encrypted, authenticated and bonded
static char          btId[13] = "";     // full BT address, sent in the sec line so the phone knows this board
static volatile uint32_t rebootAt = 0;  // a lock change reboots once the reply has gone out (0 = none)
static uint16_t              mtu = 23;
// Hosted: plugged into a Wavelens Pi over USB. The Pi said {"c":"host"} on the serial port; lines then go out
// on Serial with an '@' in front (so the Pi tells them from boot and debug text), commands come in on Serial,
// and the board stops advertising over Bluetooth so the phone doesn't see a second Spotter to pair.
static volatile bool         usbHost = false;
// Which port the Pi is on. CDC-on-boot builds (C3 / C5 / C6) make Serial the chip's own USB, but a dev kit with
// two connectors (C5-DevKitC-1) also has one through a USB-UART bridge to UART0. A Pi on that one got no answer
// (UART0 was never started) and showed "waiting for the board" forever. Both ports take commands now, and the
// '@' lines go back on the one the Pi's {"c":"host"} came in on. Classic ESP32 / S3 builds: Serial is UART0.
#if ARDUINO_USB_CDC_ON_BOOT
  #define HOST_PORT2 Serial0
#endif
static Stream* hostPort = &Serial;

// Output ring: the Wi-Fi callback runs in the Wi-Fi task, so lines are queued and
// drained from loop() where it is safe to notify.
#define QN 24
#define QL 544   // the longest line is the hello: see HELLO_WORST below (the compiler checks it fits)
static char     q[QN][QL];
static volatile uint8_t qh = 0, qt = 0;

// Two producers (the Wi-Fi task and the NimBLE host task) write this ring, so the head moves under a lock.
static portMUX_TYPE qMux = portMUX_INITIALIZER_UNLOCKED;
// Slots BLE may not use: in a busy street BLE adverts arrive far faster than Wi-Fi beacons and used to fill
// the ring, so beacons (the only Wi-Fi an iPhone ever sees) were the lines that got dropped.
#define Q_BLE_RESERVE 8

static bool enqueue(const char* s, uint8_t reserve = 0) {
  bool ok = false;
  portENTER_CRITICAL(&qMux);
  uint8_t used = (uint8_t)((qh + QN - qt) % QN);
  if (used + 1 + reserve < QN) {              // otherwise full (for this kind of line): drop; the next packet will come
    strncpy(q[qh], s, QL - 1); q[qh][QL - 1] = 0;
    qh = (qh + 1) % QN;
    ok = true;
  }
  portEXIT_CRITICAL(&qMux);
  return ok;
}

// The ring's only consumer: called from loop() and nowhere else. A second caller (the OTA "end" handler, which
// runs in the NimBLE host task) could send a slot twice or skip one while both moved qt.
static void drain() {
  while (qt != qh) {
    if (usbHost) {
      const char* s = q[qt];
      size_t len = strlen(s);
      hostPort->write('@');
      hostPort->write((const uint8_t*)s, len);
      if (len == 0 || s[len - 1] != '\n') hostPort->write('\n');
    }
    if (linked && txChar && (!locked || secured)) {   // locked: nothing for a phone that hasn't paired
      const char* s = q[qt];
      size_t len = strlen(s);
      size_t chunk = mtu > 3 ? mtu - 3 : 20;
      for (size_t i = 0; i < len; i += chunk) {
        size_t n = min(chunk, len - i);
        txChar->setValue((const uint8_t*)(s + i), n);
        txChar->notify();
        delay(2);
      }
    }
    qt = (qt + 1) % QN;
  }
}

// Per-address rate limit so a chatty beacon does not flood the link.
struct Seen { uint8_t mac[6]; uint32_t t; };
static Seen seenW[96], seenB[96];

static bool rateOk(Seen* tbl, const uint8_t* mac, uint32_t now, uint32_t minMs) {
  int freeSlot = -1, oldest = 0;
  for (int i = 0; i < 96; i++) {
    if (tbl[i].t == 0) { if (freeSlot < 0) freeSlot = i; continue; }
    if (memcmp(tbl[i].mac, mac, 6) == 0) {
      if (now - tbl[i].t < minMs) return false;
      tbl[i].t = now; return true;
    }
    if (tbl[i].t < tbl[oldest].t) oldest = i;
  }
  int s = freeSlot >= 0 ? freeSlot : oldest;
  memcpy(tbl[s].mac, mac, 6); tbl[s].t = now;
  return true;
}

// Minimal JSON string escape into dst (ASCII only; anything else becomes '?').
static void jesc(const uint8_t* s, size_t n, char* dst, size_t cap) {
  size_t j = 0;
  for (size_t i = 0; i < n && j + 2 < cap; i++) {
    uint8_t c = s[i];
    if (c == '"' || c == '\\') { dst[j++] = '\\'; dst[j++] = c; }
    else if (c < 0x20 || c > 0x7e) dst[j++] = '?';
    else dst[j++] = c;
  }
  dst[j] = 0;
}

static void macStr(const uint8_t* m, char* out) {
  snprintf(out, 18, "%02x:%02x:%02x:%02x:%02x:%02x", m[0], m[1], m[2], m[3], m[4], m[5]);
}

static void status(const char* msg) {
  char line[QL];
  snprintf(line, sizeof line, "{\"t\":\"status\",\"msg\":\"%s\",\"band\":\"%s\",\"mode\":\"%s\",\"ch\":%d}\n",
           msg, band, mode == M_BOTH ? "both" : mode == M_WIFI ? "wifi" : mode == M_BLE ? "ble" : "rf", curCh);
  enqueue(line);
}

static void hwJson(char* out, size_t cap);   // defined with the radio modules below

// Buffer sizes for the hello, checked at compile time. HW_WORST / HELLO_WORST spell out the longest line each
// can produce, every field at its maximum at once (more than any one build can: e.g. both the sub-GHz name and
// "no sub-GHz radio"; both SA818s fitted and silent, -DHAS_SA818_U -DHAS_SA818_V). '·' is 2 bytes in UTF-8 and
// '—' 3. An SA818 that is fitted but silent used to push hw past its old 160 bytes, so the hello lost its tail
// — "}\n" included — and the phone never parsed it.
#define HW_CAP 256
#define HW_WORST "{\"radio\":\"CC1101\",\"radioUp\":false,\"sa818u\":\"fitted\",\"sa818v\":\"fitted\",\"rx5808\":false," \
                 "\"line\":\"no sub-GHz radio · SA818-U (silent) · SA818-V (silent) · RX5808 — " \
                 "SA818-U not answering; SA818-V not answering; \",\"missing\":[\"radio module not answering\"]}"
static_assert(sizeof(HW_WORST) <= HW_CAP, "hwJson() can overflow its buffer: raise HW_CAP");
// devName is at most 23 characters, pairCode 4, the chip name ("esp32c5", …) 7.
#define HELLO_WORST "{\"t\":\"hello\",\"fw\":\"" FW_NAME "\",\"ver\":\"" WL_VERSION "\",\"chip\":\"esp32c5\"," \
                    "\"name\":\"XXXXXXXXXXXXXXXXXXXXXXX\",\"code\":\"XXXX\"," \
                    "\"caps\":[\"wifi\",\"ble\",\"ota\",\"host\",\"rename\",\"df\",\"5g\",\"rf\",\"subghz\",\"sweep\",\"listen\",\"scan\"]," \
                    "\"spec\":[" SPEC_RANGE_STR "]" ",\"face\":\"front-right\"" ",\"hw\":" HW_WORST "}\n"
static_assert(sizeof(HELLO_WORST) <= QL, "the hello can be longer than a queue line: raise QL");
// The sec line that follows every hello, and the one-off sec line with the passkey a lock answers with. btId is
// 12 hex digits; the passkey is kept to 100000..999999, so "%06lu" is always 6.
#define SEC_CAP 128
#define SEC_WORST    "{\"t\":\"sec\",\"lock\":false,\"paired\":false,\"id\":\"XXXXXXXXXXXX\"}\n"
#define SEC_PK_WORST "{\"t\":\"sec\",\"lock\":true,\"paired\":false,\"id\":\"XXXXXXXXXXXX\",\"passkey\":\"999999\",\"reboot\":true}\n"
static_assert(sizeof(SEC_WORST) <= SEC_CAP && sizeof(SEC_PK_WORST) <= SEC_CAP, "a sec line can overflow its buffer: raise SEC_CAP");
static_assert(SEC_CAP <= QL, "a sec line can be longer than a queue line: raise QL");

static void hello() {
  char hw[HW_CAP];
  hwJson(hw, sizeof hw);
  char fc[24] = "";                             // ,"face":"front-right" only once the owner has set one
  if (face[0]) snprintf(fc, sizeof fc, ",\"face\":\"%s\"", face);
  char line[QL];
  snprintf(line, sizeof line,
           "{\"t\":\"hello\",\"fw\":\"%s\",\"ver\":\"%s\",\"chip\":\"%s\",\"name\":\"%s\",\"code\":\"%s\",\"caps\":[\"wifi\",\"ble\",\"ota\",\"host\",\"rename\",\"df\"%s%s%s%s%s]%s%s,\"hw\":%s}\n",
           FW_NAME, WL_VERSION, WL_CHIP, devName, pairCode,
#if SOC_WIFI_SUPPORT_5G
           ",\"5g\"",
#else
           "",
#endif
#if defined(HAS_RX5808) || defined(HAS_SPECTRUM)
           ",\"rf\"",
#else
           "",
#endif
#ifdef HAS_SUBGHZ
           ",\"subghz\"",
#else
           "",
#endif
#ifdef HAS_SPECTRUM
           ",\"sweep\"",       // the phone's Spectrum / Scanner strips ask with {"c":"spec"}
#else
           "",
#endif
#if defined(HAS_SA818_U) || defined(HAS_SA818_V)
           ",\"listen\",\"scan\"",   // analog FM only: no "trunk" (the Pi bridge advertises that)
#else
           "",
#endif
#ifdef HAS_SPECTRUM
           ",\"spec\":[" SPEC_RANGE_STR "]"   // the sweep's reach in MHz, so the app picks windows it can draw
#else
           ""
#endif
           , fc, hw);
  enqueue(line);
  // Security state on its own line: the hello is already near QL on a fully fitted board, and apps that
  // don't know "sec" ignore it. "id" is the full Bluetooth address, so a phone that lost the board from its
  // cache can tell it from another board that copied the name.
  char sec[SEC_CAP];
  snprintf(sec, sizeof sec, "{\"t\":\"sec\",\"lock\":%s,\"paired\":%s,\"id\":\"%s\"}\n",
           locked ? "true" : "false", secured ? "true" : "false", btId);
  enqueue(sec);
}

// ------------------------------------------------------------------ Wi-Fi sniffer

static void setChannel(uint8_t ch) {
  curCh = ch;
  esp_err_t e = esp_wifi_set_channel(ch, WIFI_SECOND_CHAN_NONE);
  static bool told = false;                     // once: the hopper calls this every HOP_MS
  if (e != ESP_OK && !told) { told = true; Serial.printf("wifi: set channel %u failed: %s\n", ch, esp_err_to_name(e)); }
}

// A channel this chip can tune: 2.4 GHz everywhere, 5 GHz only where the SoC has it (C5).
static bool chOk(int n) {
  for (uint8_t c : CH_24) if (c == n) return true;
#if SOC_WIFI_SUPPORT_5G
  for (uint8_t c : CH_5) if (c == n) return true;
#endif
  return false;
}

static void applyChannels() {
  if (hopping || chCount == 0) {
    // hop: every channel for the band. 5 GHz exists only on an ESP32-C5; everything else is 2.4 GHz.
    chCount = 0;
    if (strcmp(band, "5g") != 0) { memcpy(chList, CH_24, sizeof CH_24); chCount = sizeof CH_24; }
#if SOC_WIFI_SUPPORT_5G
    if (strcmp(band, "2g") != 0) { memcpy(chList + chCount, CH_5, sizeof CH_5); chCount += sizeof CH_5; }
#endif
    if (chCount == 0) { memcpy(chList, CH_24, sizeof CH_24); chCount = sizeof CH_24; }
  }
  chIdx = 0;
  hopPlan.build(chList, chCount);
  if (!tuneUntil) setChannel(chList[0]);        // tuned: the new plan starts when the tune ends
}

// Tuned for a direction reading: Wi-Fi is heard whatever the mode (RF mode refuses a tune; see tuneCommand).
static inline bool wifiWanted() { return mode == M_BOTH || mode == M_WIFI || tuneUntil != 0; }

static void IRAM_ATTR sniff(void* buf, wifi_promiscuous_pkt_type_t type) {
  if (!wifiWanted()) return;                  // Bluetooth-only / RF-only: no Wi-Fi lines (applyMode also stops promiscuous)
  if (type != WIFI_PKT_MGMT) return;
  const wifi_promiscuous_pkt_t* p = (const wifi_promiscuous_pkt_t*)buf;
  const uint8_t* f = p->payload;
  int len = p->rx_ctrl.sig_len;
  if (len < 36) return;
  uint8_t subtype = (f[0] >> 4) & 0x0F;
  // 8 = beacon, 5 = probe response: both are an AP or hotspot announcing itself.
  if (subtype != 8 && subtype != 5) return;
  const uint8_t* bssid = f + 16;              // addr3
  uint32_t now = millis();
  // The device being measured for a bearing is reported every TUNE_RATE_MS; everything else at the usual rate.
  bool measured = tuneUntil && (!tuneHasId || memcmp(bssid, tuneId, 6) == 0);
  if (!rateOk(seenW, bssid, now, measured ? TUNE_RATE_MS : WIFI_RATE_MS)) return;

  // SSID: tagged parameters start after the 24-byte header + 12 bytes of fixed fields.
  char ssid[66] = "";
  int i = 36;
  while (i + 2 <= len) {
    uint8_t tag = f[i], tl = f[i + 1];
    if (i + 2 + tl > len) break;
    if (tag == 0) { jesc(f + i + 2, tl > 32 ? 32 : tl, ssid, sizeof ssid); break; }
    i += 2 + tl;
  }
  char mac[18]; macStr(bssid, mac);
  char line[QL];
  snprintf(line, sizeof line,
           "{\"t\":\"wifi\",\"id\":\"%s\",\"n\":\"%s\",\"r\":%d,\"ch\":%d,\"src\":\"esp32\",\"x\":{\"frame\":\"%s\"}}\n",
           mac, ssid, p->rx_ctrl.rssi, p->rx_ctrl.channel, subtype == 8 ? "beacon" : "probe-resp");
  enqueue(line);
}

static void wifiStart() {
  // STA mode starts the Wi-Fi driver, which the sniffer needs running. Never WiFi.disconnect(true): its "wifioff"
  // argument stops the driver again (enableSTA(false) / STA.end() in both Arduino cores), and every promiscuous
  // and channel call after it failed silently, so the Spotter sent no Wi-Fi lines at all. Android hid that
  // because the phone scans Wi-Fi itself; an iPhone or iPad has only the Spotter.
  WiFi.mode(WIFI_MODE_STA);
  WiFi.disconnect(false);                         // drop any association; keep the driver up
#if SOC_WIFI_SUPPORT_5G
  esp_wifi_set_band_mode(WIFI_BAND_MODE_AUTO);   // let set_channel reach 5 GHz channels
#endif
  esp_wifi_set_promiscuous(false);
  wifi_promiscuous_filter_t filt = { .filter_mask = WIFI_PROMIS_FILTER_MASK_MGMT };
  esp_wifi_set_promiscuous_filter(&filt);
  esp_wifi_set_promiscuous_rx_cb(&sniff);
  esp_err_t e = esp_wifi_set_promiscuous(wifiWanted());
  if (e != ESP_OK) Serial.printf("wifi: sniffer did not start: %s\n", esp_err_to_name(e));
  applyChannels();
}

static void wifiStop() { esp_wifi_set_promiscuous(false); }

static void tuneEnd(const char* why) {
  if (!tuneUntil) return;
  tuneUntil = 0; tuneHasId = false;
  esp_wifi_set_promiscuous(wifiWanted());     // a Bluetooth-only board stops sniffing again
  if (chCount) { if (chIdx >= chCount) chIdx = 0; setChannel(chList[chIdx]); }
  lastHop = millis();
  char line[96];
  snprintf(line, sizeof line, "{\"t\":\"tune\",\"done\":true,\"why\":\"%s\",\"ch\":%d}\n", why, curCh);
  enqueue(line);
}

static void wifiTick(uint32_t now) {
  if (tuneUntil) {                              // a direction reading: stay put, then go back on our own
    if ((int32_t)(now - tuneUntil) >= 0) tuneEnd("time");
    return;
  }
  if (mode == M_BLE || mode == M_RF) return;
  if (chCount <= 1) return;
  if (now - lastHop < HOP_MS) return;
  lastHop = now;
  if (hopping) {                                // weighted: 1, 6, 11 and the 5 GHz primaries come round far sooner
    uint8_t c = hopPlan.next();
    if (c) { setChannel(c); return; }
  }
  chIdx = (chIdx + 1) % chCount;                // a list the owner parked it on: walked in order
  setChannel(chList[chIdx]);
}

// ------------------------------------------------------------------ BLE scanner (relay)

class ScanCB : public NimBLEScanCallbacks {
  void onResult(const NimBLEAdvertisedDevice* d) override {
    if (mode == M_WIFI || mode == M_RF) return;
    uint32_t now = millis();
    const uint8_t* raw = d->getAddress().getBase()->val;      // NimBLE keeps it little-endian
    uint8_t mac[6]; for (int i = 0; i < 6; i++) mac[i] = raw[5 - i];
    if (!rateOk(seenB, mac, now, BLE_RATE_MS)) return;
    if (d->getRSSI() < RSSI_FLOOR) return;

    char name[66] = "";
    std::string nm = d->getName();
    if (!nm.empty()) jesc((const uint8_t*)nm.data(), nm.size(), name, sizeof name);

    char svc[160] = "";
    int sc = d->getServiceUUIDCount();
    for (int i = 0; i < sc && i < 4; i++) {
      std::string u = d->getServiceUUID(i).toString();
      size_t used = strlen(svc);
      snprintf(svc + used, sizeof svc - used, "%s\"%s\"", i ? "," : "", u.c_str());
    }

    char mfg[80] = "";
    std::string md = d->getManufacturerData();
    if (md.size() >= 2) {
      uint16_t cid = (uint8_t)md[0] | ((uint8_t)md[1] << 8);
      char hex[48]; size_t j = 0;
      for (size_t i = 2; i < md.size() && j + 2 < sizeof hex; i++) { snprintf(hex + j, 3, "%02x", (uint8_t)md[i]); j += 2; }
      hex[j] = 0;
      snprintf(mfg, sizeof mfg, "\"%04x\":\"%s\"", cid, hex);
    }

    char ms[18]; macStr(mac, ms);
    char line[QL];
    snprintf(line, sizeof line,
             "{\"t\":\"ble\",\"id\":\"%s\",\"n\":\"%s\",\"r\":%d,\"pub\":%s,\"svc\":[%s],\"mfg\":{%s},\"src\":\"esp32\"}\n",
             ms, name, d->getRSSI(), d->getAddress().getType() == BLE_ADDR_PUBLIC ? "true" : "false", svc, mfg);
    enqueue(line, Q_BLE_RESERVE);
  }
};
static ScanCB scanCb;

static void bleScanStart() {
  NimBLEScan* s = NimBLEDevice::getScan();
  s->setScanCallbacks(&scanCb, false);
  s->setActiveScan(true);
  s->setInterval(100);
  // Wi-Fi and Bluetooth share one 2.4 GHz radio. A 99% scan window left the Wi-Fi sniffer almost no air time,
  // which an Android phone hides (it scans Wi-Fi itself) but an iPhone, which only has the Spotter, does not.
  // 60% is what the single-core chips already used and they hear Wi-Fi fine.
  s->setWindow(60);
  s->setMaxResults(0);           // do not store; we stream
  s->setDuplicateFilter(false);  // repeats are the point: RSSI over time
  if (mode == M_WIFI || mode == M_RF) return;   // Wi-Fi-only / RF-only: the radio is all the sniffer's
  s->start(0, false, true);      // forever
}

// "Wi-Fi only" used to keep the BLE scan running and just discard the results, so it never gave the sniffer
// the radio back. Start or stop the scan to match the mode.
// Same for Wi-Fi: Bluetooth-only mode used to keep the sniffer streaming Wi-Fi lines.
static void applyMode() {
  NimBLEScan* s = NimBLEDevice::getScan();
  bool want = !(mode == M_WIFI || mode == M_RF);
  // Bluetooth-only: no Wi-Fi sniffer to leave air time for, so Bluetooth listens (almost) all the time, as it
  // did before the sniffer shared the radio. Otherwise 60% (see bleScanStart).
  static uint16_t bleWindow = 60;
  uint16_t w = mode == M_BLE ? 99 : 60;
  if (w != bleWindow) {
    bleWindow = w;
    if (s->isScanning()) s->stop();
    s->setWindow(w);
  }
  if (want && !s->isScanning()) s->start(0, false, true);
  else if (!want && s->isScanning()) s->stop();
  esp_wifi_set_promiscuous(wifiWanted());
}

// ------------------------------------------------------------------ RX5808 5.8 GHz sweep (optional)

#ifdef HAS_RX5808
static void rxWriteBit(bool b) {
  digitalWrite(RX5808_DATA, b); delayMicroseconds(2);
  digitalWrite(RX5808_CLK, 1);  delayMicroseconds(2);
  digitalWrite(RX5808_CLK, 0);  delayMicroseconds(2);
}
static void rxSetFreq(uint16_t mhz) {
  // Register 0x1: N (7 bits) and A (5 bits) from the synthesizer formula f = 2*(32N + A) + 479.
  uint16_t n = (mhz - 479) / 2;
  uint16_t reg = ((n / 32) << 7) | (n % 32);
  digitalWrite(RX5808_LE, 0);
  for (int i = 0; i < 4; i++) rxWriteBit((1 >> i) & 1);       // address 0x1
  rxWriteBit(1);                                             // write
  for (int i = 0; i < 20; i++) rxWriteBit((reg >> i) & 1);  // 20 data bits, LSB first
  digitalWrite(RX5808_LE, 1); delayMicroseconds(2);
  digitalWrite(RX5808_LE, 0);
}
static uint16_t sweepMhz = 5645; static uint32_t lastSweep = 0; static int sweepRaw = 0;
static void rfInit() {
  pinMode(RX5808_DATA, OUTPUT); pinMode(RX5808_LE, OUTPUT); pinMode(RX5808_CLK, OUTPUT);
  digitalWrite(RX5808_LE, 0); digitalWrite(RX5808_CLK, 0);
  rxSetFreq(sweepMhz);
}
static void rfTick(uint32_t now) {
  if (mode != M_BOTH && mode != M_RF) return;
  if (now - lastSweep < 40) return;             // the PLL needs ~30 ms to settle
  lastSweep = now;
  int raw = analogRead(RX5808_RSSI);            // 0..4095
  // Rough: the RX5808 RSSI line sits ~0.5 V quiet and ~1.1 V on a strong carrier.
  int dbm = map(constrain(raw, 600, 1400), 600, 1400, -95, -35);
  if (dbm > -75) {
    char line[QL];
    snprintf(line, sizeof line,
             "{\"t\":\"rf\",\"id\":\"5g8/%u\",\"n\":\"5.8 GHz video carrier\",\"f\":%u,\"r\":%d,"
             "\"cat\":\"DRONE\",\"conf\":\"POSSIBLE\",\"src\":\"rx5808\",\"x\":{\"raw\":%d}}\n",
             sweepMhz, sweepMhz, dbm, raw);
    enqueue(line);
  }
  sweepMhz += 5; if (sweepMhz > 5945) sweepMhz = 5645;
  rxSetFreq(sweepMhz);
}
#else
static void rfInit() {}
static void rfTick(uint32_t) {}
#endif

// ------------------------------------------------------------------ sub-GHz via rtl_433_ESP (optional)
//
// A CC1101 or SX1276/SX1278 module gives the ESP32 a good part of what rtl_433 decodes on a
// Pi — TPMS, key fobs, weather and door sensors — on 433.92 or 315 MHz (one at a time; the
// receiver is tuned, not swept). rtl_433_ESP hands back the same JSON rtl_433 would; this
// turns it into a Wavelens rf line. Pins and the radio type come from build flags, see
// platformio.ini.

#ifdef HAS_SUBGHZ
// A CC1101 in async direct mode sends its data on GDO0 only (RadioLib leaves GDO2 high-impedance). Reading
// GDO2 needs CC1101_DATA_ON_GDO2, or the receiver pin floats: no decodes, and its noise storms the edge
// interrupt (on a single-core C3 / C5 / C6 that starves the Bluetooth link).
#if defined(RF_CC1101) && defined(RF_MODULE_GDO0) && (RF_MODULE_RECEIVER_GPIO != RF_MODULE_GDO0) && !defined(CC1101_DATA_ON_GDO2)
#error "CC1101 receiver pin is not GDO0: add -DCC1101_DATA_ON_GDO2 or set RF_MODULE_RECEIVER_GPIO to the GDO0 pin"
#endif
#include <rtl_433_ESP.h>
#ifndef SUBGHZ_MHZ
#define SUBGHZ_MHZ 433.92
#endif
static rtl_433_ESP subghz;
static char subghzBuf[1024];

static void subghzCb(char* json) {
  // Pull model / id / rssi out of rtl_433's JSON with string ops; no parser needed for three fields.
  char model[40] = "rtl_433"; char id[32] = ""; int rssi = -70;
  const char* m = strstr(json, "\"model\":\""); if (m) { m += 9; size_t n = strcspn(m, "\""); if (n >= sizeof model) n = sizeof model - 1; memcpy(model, m, n); model[n] = 0; }
  const char* i = strstr(json, "\"id\":");       if (i) { i += 5; while (*i == ' ' || *i == '"') i++; size_t n = strcspn(i, ",}\""); if (n >= sizeof id) n = sizeof id - 1; memcpy(id, i, n); id[n] = 0; }
  const char* r = strstr(json, "\"rssi\":");     if (r) rssi = atoi(r + 7);
  bool tpms = strcasestr(model, "tpms") != nullptr || strstr(json, "pressure") != nullptr;
  char mj[48]; jesc((const uint8_t*)model, strlen(model), mj, sizeof mj);
  char line[QL];
  snprintf(line, sizeof line,
           "{\"t\":\"rf\",\"id\":\"%s/%s\",\"n\":\"%s\",\"f\":%d,\"r\":%d,\"cat\":\"%s\",\"conf\":\"LIKELY\",\"src\":\"rtl433esp\"}\n",
           mj, id, mj, (int)SUBGHZ_MHZ, rssi, tpms ? "VEHICLE" : "IOT");
  enqueue(line);
}

// SUBGHZ_GATE_ISR: only take the receiver pin's edge interrupt while a signal is on air.
// rtl_433_ESP keeps that interrupt on all the time. A CC1101 in async mode puts sliced noise on the pin
// whenever nothing is transmitting, so the handler runs tens of thousands of times a second for nothing. A
// dual-core chip absorbs that; on a single-core C3 / C5 / C6 it takes the core away from Bluetooth (a phone
// connected, got no data, and the link dropped after 40 s with "LL response timeout"). The library's receiver
// task already reads the chip's RSSI every tick and opens a capture when it crosses its threshold, so this
// task watches the same two numbers and unmasks the pin for just that long. The library is left untouched:
// the handler stays attached, only the pin's interrupt is masked. Cost: the first millisecond or two of a
// burst is missed, and the library's pre-trigger history has nothing to record (build with
// PRETRIGGER_ENABLED=0). Sensors repeat their frame, so decodes survive that.
#ifdef SUBGHZ_GATE_ISR
#include <driver/gpio.h>
#define SUBGHZ_GATE_HOLD_MS 60     // the library bridges 40 ms dropouts inside a signal; stay open past that
#define SUBGHZ_GATE_MAX_MS  3000   // a carrier that never ends (or a wrong threshold) must not bring the storm back
static volatile bool subghzRx = false;             // the decoders own the chip (false while a sweep has it)
static void subghzGateTask(void*) {
  bool open = false, lockout = false;
  uint32_t lastHot = 0, openedAt = 0;
  for (;;) {
    vTaskDelay(1);
    if (!subghzRx) { open = false; lockout = false; continue; }   // enable / disableReceiver own the pin
    uint32_t now = millis();
    bool hot = rtl_433_ESP::currentRssi > rtl_433_ESP::rssiThreshold;
    if (hot) lastHot = now; else lockout = false;
    if (!open && hot && !lockout) {
      gpio_intr_enable((gpio_num_t)RF_MODULE_RECEIVER_GPIO); open = true; openedAt = now;
    } else if (open && (now - lastHot > SUBGHZ_GATE_HOLD_MS || now - openedAt > SUBGHZ_GATE_MAX_MS)) {
      gpio_intr_disable((gpio_num_t)RF_MODULE_RECEIVER_GPIO); open = false;
      lockout = hot;                                // still hot after the cap: wait for it to end first
    }
  }
}
#endif

static void subghzPause() {                         // hand the chip to something else (the spectrum sweep)
#ifdef SUBGHZ_GATE_ISR
  subghzRx = false;
#endif
  subghz.disableReceiver();
}

static void subghzInit() {
  subghz.initReceiver(RF_MODULE_RECEIVER_GPIO, SUBGHZ_MHZ);
  subghz.setCallback(subghzCb, subghzBuf, sizeof subghzBuf);
  subghz.enableReceiver();
#ifdef SUBGHZ_GATE_ISR
  gpio_intr_disable((gpio_num_t)RF_MODULE_RECEIVER_GPIO);   // attached by enableReceiver; masked until a signal
  subghzRx = true;
  static TaskHandle_t gate = nullptr;
  if (!gate) xTaskCreate(subghzGateTask, "subghz_gate", 2048, nullptr, 2, &gate);   // same priority as the library's receiver task
  Serial.println("subghz: edge interrupt gated on signal");   // tells this build apart in a serial log
#endif
}
static void subghzTick() { if (mode == M_BOTH || mode == M_RF) subghz.loop(); }
#else
static void subghzInit() {}
static void subghzTick() {}
#endif

// ------------------------------------------------------------------ spectrum from the sub-GHz chip (optional)
//
// The same SX1276 / CC1101 that decodes sensors can read RSSI at any frequency it tunes. While the
// phone's Spectrum or Scanner screen asks ({"c":"spec","on":true,"lo":440,"hi":470}), decoding pauses
// and the chip steps across the window — up to 200 points, at least 25 kHz apart — and sends the same
// {"t":"spec"} frame the Pi bridge does (one byte per bin, 0.5 dB from -120). Carriers 15 dB over the
// sweep's median are reported as rf hits with exact_mhz, so Follow (with an SA818 fitted) can tune
// them. Reach: SX1276 433-variant 410–525 MHz; SX1276 868/915-variant 862–1020; CC1101 300–348 /
// 387–464 / 779–928. Set SPEC_LO / SPEC_HI for your module. Decoding resumes when the phone stops asking.

#ifdef HAS_SPECTRUM
#include <RadioLib.h>
#ifndef SPEC_BINS_MAX
#define SPEC_BINS_MAX 200
#endif
#ifdef RF_CC1101
static CC1101 specRadio = new Module(RF_MODULE_CS, RF_MODULE_GDO0, RADIOLIB_NC);
#else
static SX1276 specRadio = new Module(RF_MODULE_CS, RF_MODULE_DIO0, RF_MODULE_RST, RF_MODULE_DIO1);
#endif
static bool     specOn = false, specRadioUp = false;
static uint32_t specUntil = 0;
static float    specLo = SPEC_LO, specHi = SPEC_HI;
static uint16_t specN = 0, specIdx = 0;
static int8_t   specDb[SPEC_BINS_MAX];
static float    specFloor[SPEC_BINS_MAX];          // slow floor per bin, for the hit report
static bool     specFloorInit = false;
static uint32_t specLastHit[SPEC_BINS_MAX / 8 + 1];

static const char B64[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

static void specStart(float lo, float hi) {
  if (lo < SPEC_LO) lo = SPEC_LO;
  if (hi > SPEC_HI) hi = SPEC_HI;
  if (hi - lo < 0.1f) return;
  float span = hi - lo;
  uint16_t n = (uint16_t)(span / 0.025f);        // no finer than 25 kHz
  if (n > SPEC_BINS_MAX) n = SPEC_BINS_MAX;
  if (n < 8) n = 8;
  if (lo != specLo || hi != specHi || n != specN) specFloorInit = false;
  specLo = lo; specHi = hi; specN = n; specIdx = 0;
  if (!specRadioUp) {
#ifdef HAS_SUBGHZ
    subghzPause();                              // the chip is ours while the sweep runs
#endif
#ifdef RF_CC1101
    int st = specRadio.begin();
#else
    int st = specRadio.beginFSK();               // FSK mode: plain RSSI, no LoRa framing
#endif
    specRadioUp = st == RADIOLIB_ERR_NONE;
    if (!specRadioUp) { status("spectrum: radio init failed"); return; }
    specRadio.setBitRate(1.2);                   // narrow: RSSI of a 25 kHz slice
#ifndef RF_CC1101
    specRadio.setRxBandwidth(25.0);
#else
    specRadio.setRxBandwidth(58.0);
#endif
  }
  specOn = true;
  specUntil = millis() + 90000UL;
}

static void specStop() {
  specOn = false;
  if (specRadioUp) {
    specRadio.standby();
    specRadioUp = false;
#ifdef HAS_SUBGHZ
    subghzInit();                                // hand the chip back to the sensor decoders
#endif
  }
}

static void specEmit() {
  // one frame: lo, hi, n, bin_hz, base64 of n bytes
  static char b64[(SPEC_BINS_MAX + 2) / 3 * 4 + 1];
  size_t j = 0;
  for (uint16_t i = 0; i < specN; i += 3) {
    uint8_t a = (uint8_t)((specDb[i] + 120) * 2);
    uint8_t b = i + 1 < specN ? (uint8_t)((specDb[i + 1] + 120) * 2) : 0;
    uint8_t c = i + 2 < specN ? (uint8_t)((specDb[i + 2] + 120) * 2) : 0;
    uint32_t v = ((uint32_t)a << 16) | ((uint32_t)b << 8) | c;
    b64[j++] = B64[(v >> 18) & 63]; b64[j++] = B64[(v >> 12) & 63];
    b64[j++] = i + 1 < specN ? B64[(v >> 6) & 63] : '=';
    b64[j++] = i + 2 < specN ? B64[v & 63] : '=';
  }
  b64[j] = 0;
  char line[QL + 300];
  int binHz = (int)((specHi - specLo) * 1e6f / specN);
  snprintf(line, sizeof line,
           "{\"t\":\"spec\",\"src\":\"esp32\",\"lo\":%.3f,\"hi\":%.3f,\"n\":%u,\"bin_hz\":%d,\"db0\":-120.0,\"step_db\":0.5,\"b\":\"%s\"}\n",
           specLo, specHi, specN, binHz, b64);
  // longer than QL: send straight, chunked
  if (linked && txChar) {
    size_t len = strlen(line), chunk = mtu > 3 ? mtu - 3 : 20;
    for (size_t i = 0; i < len; i += chunk) {
      size_t n = min(chunk, len - i);
      txChar->setValue((const uint8_t*)(line + i), n);
      txChar->notify();
      delay(2);
    }
  }
  // hits: 15 dB over the floor, local peak, not reported in the last 20 s
  if (specFloorInit) {
    float sorted[SPEC_BINS_MAX]; for (uint16_t i = 0; i < specN; i++) sorted[i] = specDb[i];
    std::sort(sorted, sorted + specN);
    float med = sorted[specN / 2];
    uint32_t now = millis();
    for (uint16_t i = 1; i + 1 < specN; i++) {
      float over = specDb[i] - max(specFloor[i], med);
      if (over < 15 || specDb[i] < specDb[i - 1] || specDb[i] <= specDb[i + 1]) continue;
      if (now - specLastHit[i] < 20000UL) continue;
      specLastHit[i] = now;
      float mhz = specLo + (specHi - specLo) * (i + 0.5f) / specN;
      candAdd(mhz);
      char hit[QL];
      snprintf(hit, sizeof hit,
               "{\"t\":\"rf\",\"id\":\"esp32/%d\",\"n\":\"Carrier at %.3f MHz\",\"f\":%d,\"r\":%d,\"cat\":\"UNKNOWN\",\"conf\":\"POSSIBLE\",\"src\":\"esp32\","
               "\"x\":{\"over_floor_db\":\"%.0f\",\"bin_hz\":\"%d\",\"exact_mhz\":\"%.4f \xc2\xb1 %.4f\"}}\n",
               (int)mhz, mhz, (int)mhz, (int)specDb[i], over, binHz, mhz, binHz / 2e6f);
      enqueue(hit);
    }
  }
}

static void specTick(uint32_t now) {
  if (!specOn) return;
  if ((int32_t)(specUntil - now) < 0) { specStop(); return; }
  if (!specRadioUp) return;
  // a few points per tick so Wi-Fi/BLE sniffing keeps its share of the loop
  for (int k = 0; k < 8 && specIdx < specN; k++, specIdx++) {
    float mhz = specLo + (specHi - specLo) * (specIdx + 0.5f) / specN;
    specRadio.setFrequency(mhz);
    specRadio.startReceive();
    delayMicroseconds(600);                      // let the AGC settle
#ifdef RF_CC1101
    float db = specRadio.getRSSI();
#else
    float db = specRadio.getRSSI(false);         // current, not last-packet
#endif
    if (db < -120) db = -120; if (db > 7) db = 7;
    specDb[specIdx] = (int8_t)db;
    if (!specFloorInit) specFloor[specIdx] = db;
    else specFloor[specIdx] += (db - specFloor[specIdx]) * (db > specFloor[specIdx] ? 0.02f : 0.2f);
  }
  if (specIdx >= specN) {
    specEmit();
    specFloorInit = true;
    specIdx = 0;
  }
}
#else
static void specStart(float, float) { status("no spectrum sweep on this companion (build with HAS_SPECTRUM)"); }
static void specStop() {}
static void specTick(uint32_t) {}
#endif

// ------------------------------------------------------------------ SA818 analog scanner (optional)
//
// An SA818-U (400–480 MHz) and/or SA818-V (134–174 MHz) FM receiver module on a UART makes the ESP32 a
// conventional analog scanner for the app's Scanner tab, with the same JSON commands and the same audio
// link as the Pi bridge: {"c":"listen","mhz":462.5625,"mode":"fm","sq":30} tunes and plays, "follow"
// runs the scan loop (step a channel list, stop where the squelch opens, hang 3 s, move on; hits from
// the spectrum sweep are tuned as they come), "lockout" is honoured, "off" stops. Audio: the module's
// AF out is sampled at 8 kHz on the ADC and sent as IMA ADPCM, 164-byte frames of 320 samples, only
// while the squelch is open. Trunked systems need the Pi: "trunk" / "trunkauto" get a status saying so.
// Receive only: PTT is never driven.

#if defined(HAS_SA818_U) || defined(HAS_SA818_V)
#include <driver/adc.h>
struct Sa818 { HardwareSerial* ser; int txPin, rxPin, sqPin, adcPin; float lo, hi; bool up; };
#ifdef HAS_SA818_U
static Sa818 saU = { &Serial1, SA818U_TX, SA818U_RX, SA818U_SQ, SA818U_AUDIO, 400.0f, 480.0f, false };
#endif
#ifdef HAS_SA818_V
static Sa818 saV = { &Serial2, SA818V_TX, SA818V_RX, SA818V_SQ, SA818V_AUDIO, 134.0f, 174.0f, false };
#endif

#endif  // SA818 declarations; the scanner itself continues below hwJson()

// What this board actually has, as probed at boot — sent in every hello so the phone can say "SA818-U
// not answering" instead of a Listen that silently does nothing. "fitted" = compiled in; "up" = answered.
// Built for every board (a bare ESP32 reports no modules), so it sits outside the SA818 block.
static void hwJson(char* out, size_t cap) {
  const char* sx =
#if defined(HAS_SPECTRUM) || defined(HAS_SUBGHZ)
  #ifdef RF_CC1101
      "CC1101";
  #else
      "SX1276";
  #endif
#else
      "";
#endif
  bool sxUp =
#ifdef HAS_SPECTRUM
      specRadioUp;
#else
      false;
#endif
  int n = snprintf(out, cap, "{\"radio\":\"%s\",\"radioUp\":%s,\"sa818u\":%s,\"sa818v\":%s,\"rx5808\":%s,\"line\":\"",
                   sx, sxUp ? "true" : "false",
#ifdef HAS_SA818_U
                   saU.up ? "\"up\"" : "\"fitted\"",
#else
                   "null",
#endif
#ifdef HAS_SA818_V
                   saV.up ? "\"up\"" : "\"fitted\"",
#else
                   "null",
#endif
#ifdef HAS_RX5808
                   "true"
#else
                   "false"
#endif
  );
  // the human line, and what's missing
  char miss[80] = "";
#ifdef HAS_SA818_U
  if (!saU.up) strlcat(miss, "SA818-U not answering; ", sizeof miss);
#endif
#ifdef HAS_SA818_V
  if (!saV.up) strlcat(miss, "SA818-V not answering; ", sizeof miss);
#endif
  if (n < (int)cap)
    snprintf(out + n, cap - n, "%s%s%s%s%s%s\",\"missing\":%s}",
             sx[0] ? sx : "no sub-GHz radio",
#ifdef HAS_SA818_U
             saU.up ? " · SA818-U" : " · SA818-U (silent)",
#else
             "",
#endif
#ifdef HAS_SA818_V
             saV.up ? " · SA818-V" : " · SA818-V (silent)",
#else
             "",
#endif
#ifdef HAS_RX5808
             " · RX5808",
#else
             "",
#endif
             miss[0] ? " — " : "", miss,
             miss[0] ? "[\"radio module not answering\"]" : "[]");
}

#if defined(HAS_SA818_U) || defined(HAS_SA818_V)
static Sa818* saFor(float mhz) {
#ifdef HAS_SA818_U
  if (saU.up && mhz >= saU.lo && mhz <= saU.hi) return &saU;
#endif
#ifdef HAS_SA818_V
  if (saV.up && mhz >= saV.lo && mhz <= saV.hi) return &saV;
#endif
  return nullptr;
}

static NimBLECharacteristic* auChar = nullptr;
static volatile bool auOn = false;

static bool saCmd(Sa818& m, const char* cmd, char* reply, size_t cap, uint32_t waitMs = 600) {
  while (m.ser->available()) m.ser->read();
  m.ser->print(cmd); m.ser->print("\r\n");
  uint32_t t0 = millis(); size_t n = 0; reply[0] = 0;
  while (millis() - t0 < waitMs) {
    while (m.ser->available()) {
      char c = m.ser->read();
      if (c == '\n') { reply[n] = 0; return n > 0; }
      if (c != '\r' && n + 1 < cap) reply[n++] = c;
    }
    delay(1);
  }
  reply[n] = 0;
  return n > 0;
}

static bool saInitOne(Sa818& m) {
  m.ser->begin(9600, SERIAL_8N1, m.rxPin, m.txPin);
  pinMode(m.sqPin, INPUT_PULLUP);
  char r[40];
  m.up = saCmd(m, "AT+DMOCONNECT", r, sizeof r) && strstr(r, "DMOCONNECT:0");
  if (m.up) { saCmd(m, "AT+DMOSETVOLUME=6", r, sizeof r); saCmd(m, "AT+SETFILTER=0,0,0", r, sizeof r); }
  Serial.printf("SA818 %.0f-%.0f MHz: %s\n", m.lo, m.hi, m.up ? "ok" : "not responding");
  return m.up;
}

// IMA ADPCM encoder state (the DVI tables; identical to the Pi bridge and the app's decoder)
static const int16_t IMA_STEP[89] = {7,8,9,10,11,12,13,14,16,17,19,21,23,25,28,31,34,37,41,45,50,55,60,66,73,80,88,97,107,118,130,143,157,173,190,209,230,253,279,307,337,371,408,449,494,544,598,658,724,796,876,963,1060,1166,1282,1411,1552,1707,1878,2066,2272,2499,2749,3024,3327,3660,4026,4428,4871,5358,5894,6484,7132,7845,8630,9493,10442,11487,12635,13899,15289,16818,18500,20350,22385,24623,27086,29794,32767};
static const int8_t  IMA_INDEX[8] = {-1,-1,-1,-1,2,4,6,8};
static int16_t imaPred = 0; static int8_t imaIdx = 0; static uint8_t auSeq = 0;

static void imaFrame(const int16_t* pcm, int n, uint8_t* out) {
  out[0] = auSeq++; out[1] = (uint8_t)(imaPred & 0xFF); out[2] = (uint8_t)((imaPred >> 8) & 0xFF); out[3] = (uint8_t)imaIdx;
  int pred = imaPred, idx = imaIdx; int o = 4; bool high = true; uint8_t byte = 0;
  for (int i = 0; i < n; i++) {
    int step = IMA_STEP[idx], diff = pcm[i] - pred, code = 0;
    if (diff < 0) { code = 8; diff = -diff; }
    int d = step >> 3;
    if (diff >= step) { code |= 4; diff -= step; d += step; }
    step >>= 1; if (diff >= step) { code |= 2; diff -= step; d += step; }
    step >>= 1; if (diff >= step) { code |= 1; d += step; }
    pred += (code & 8) ? -d : d;
    if (pred < -32768) pred = -32768; if (pred > 32767) pred = 32767;
    idx += IMA_INDEX[code & 7]; if (idx < 0) idx = 0; if (idx > 88) idx = 88;
    if (high) byte = code << 4; else out[o++] = byte | code;
    high = !high;
  }
  imaPred = pred; imaIdx = idx;
}

// Listen / Follow state, mirroring the Pi bridge's status fields
static bool     lsOn = false, lsFollow = false;
static float    lsMhz = 0;
static int      lsSq = 4;                        // SA818 squelch 0..8; the app's 0..1000 is scaled onto it
static Sa818*   lsMod = nullptr;
static uint32_t lsTunedAt = 0, lsLastOpen = 0, lsChanAt = 0, lsFollowUntil = 0, lsUntil = 0;
static float    lockout[64]; static uint8_t lockoutN = 0;
// scan list: defaults (NOAA weather is not here: constant carrier; GMRS/FRS, MURS, marine 16/9, 2 m / 70 cm simplex)
static float    scanList[96] = {462.5625f,462.5875f,462.6125f,462.6375f,462.6625f,462.6875f,462.7125f,462.550f,462.575f,462.600f,462.625f,462.650f,462.675f,462.700f,462.725f,
                                 467.5625f,467.5875f,467.6125f,467.6375f,467.6625f,467.6875f,467.7125f,446.000f,446.500f,
                                 151.820f,151.880f,151.940f,154.570f,154.600f,156.800f,156.450f,146.520f,151.625f,154.570f};
static uint8_t  scanN = 34, scanIdx = 0;
static uint32_t scanLastStep = 0;
// candidates from the spectrum sweep / phone hits: (mhz, when)
static float    candMhz[16]; static uint32_t candAt[16]; static uint8_t candN = 0;
static float    recent[16]; static uint32_t recentAt[16]; static uint8_t recentN = 0;   // just played: cooldown

static bool lockedOut(float mhz) { for (uint8_t i = 0; i < lockoutN; i++) if (fabsf(lockout[i] - mhz) <= 0.02f) return true; return false; }

static void lsStatus(const char* msg) {
  char line[QL];
  snprintf(line, sizeof line,
           "{\"t\":\"status\",\"msg\":\"%s\",\"band\":\"%s\",\"mode\":\"%s\",\"listen\":%s",
           msg, band, mode == M_BOTH ? "both" : mode == M_WIFI ? "wifi" : mode == M_BLE ? "ble" : "rf",
           (lsOn || lsFollow) ? "{" : "\"off\"}\n");
  if (lsOn || lsFollow) {
    size_t u = strlen(line);
    snprintf(line + u, sizeof line - u, "\"mhz\":%.4f,\"mode\":\"%s\",\"asked\":\"fm\",\"detected\":\"%s\",\"call\":\"\",\"sq\":%d,\"follow\":%s,\"lockout\":[]}}\n",
             lsOn ? lsMhz : 0.0f, lsOn ? "fm" : "", lsOn ? "FM" : "", lsSq * 125, lsFollow ? "true" : "false");
  }
  enqueue(line);
}

static bool saTune(float mhz) {
  Sa818* m = saFor(mhz);
  if (!m) return false;
  char cmd[80], r[40];
  // AT+DMOSETGROUP=bw(0=12.5k),tx,rx,ctcss_tx,sq,ctcss_rx — receive frequency is what matters; tx is never keyed
  snprintf(cmd, sizeof cmd, "AT+DMOSETGROUP=0,%.4f,%.4f,0000,%d,0000", mhz, mhz, lsSq);
  if (!saCmd(*m, cmd, r, sizeof r) || !strstr(r, "DMOSETGROUP:0")) return false;
  lsMod = m; lsMhz = mhz; lsOn = true;
  lsTunedAt = lsChanAt = millis(); lsUntil = millis() + 300000UL;
  imaPred = 0; imaIdx = 0;
  return true;
}

static void lsStop(const char* why) {
  lsOn = false; lsMod = nullptr; lsMhz = 0;
  lsStatus(why);
}

static bool sqOpen() { return lsMod && digitalRead(lsMod->sqPin) == LOW; }

// Audio: 320 samples at 8 kHz per frame, read from the ADC on a 125 µs tick. Classic ESP32: analogRead is
// ~10 µs, fine from the main loop at this rate when the loop() delay is removed while listening.
static int16_t pcm[320]; static int pcmN = 0; static uint32_t nextSampleUs = 0;

static void audioTick() {
  if (!lsOn || !auOn || !lsMod) return;
  uint32_t nowUs = micros();
  while ((int32_t)(nowUs - nextSampleUs) >= 0 && pcmN < 320) {
    int raw = analogRead(lsMod->adcPin);          // 0..4095 around the 1.65 V midpoint
    pcm[pcmN++] = (int16_t)((raw - 2048) * 16);
    nextSampleUs += 125;
    nowUs = micros();
  }
  if (pcmN >= 320) {
    pcmN = 0;
    if (sqOpen()) {
      lsLastOpen = millis();
      uint8_t frame[164];
      imaFrame(pcm, 320, frame);
      if (auChar) { auChar->setValue(frame, sizeof frame); auChar->notify(); }
    }
  }
}

static void candAdd(float mhz) {
  if (lockedOut(mhz) || !saFor(mhz)) return;
  for (uint8_t i = 0; i < candN; i++) if (fabsf(candMhz[i] - mhz) < 0.02f) { candAt[i] = millis(); return; }
  if (candN < 16) { candMhz[candN] = mhz; candAt[candN++] = millis(); }
}

static bool recentlyPlayed(float mhz, uint32_t now) {
  for (uint8_t i = 0; i < recentN; i++) if (fabsf(recent[i] - mhz) < 0.02f && now - recentAt[i] < 60000UL) return true;
  return false;
}

static void followLeave(uint32_t now) {
  if (lsOn) {
    uint8_t slot = recentN < 16 ? recentN++ : 0;
    uint32_t oldest = 0; if (recentN >= 16) for (uint8_t i = 1; i < 16; i++) if (recentAt[i] < recentAt[oldest]) oldest = i;
    if (recentN >= 16) slot = oldest;
    recent[slot] = lsMhz; recentAt[slot] = now;
  }
  lsOn = false; lsMod = nullptr; lsMhz = 0;
}

static void followTick(uint32_t now) {
  if (!lsFollow) return;
  if ((int32_t)(lsFollowUntil - now) < 0) { lsFollow = false; lsStop("follow ended (no renewal from the app)"); return; }
  if (lsOn) {
    // stay while the squelch is open (+3 s hang); 30 s max; then the next thing
    bool busy = now - lsTunedAt < 4000UL || now - lsLastOpen < 3000UL;
    if (busy && now - lsChanAt < 30000UL) return;
    char m[64]; snprintf(m, sizeof m, "follow: %.4f MHz quiet; scanning", lsMhz);
    followLeave(now);
    lsStatus(m);
  }
  // 1. a fresh candidate from the spectrum sweep or the phone, newest first
  for (int i = candN - 1; i >= 0; i--) {
    if (now - candAt[i] > 60000UL) { candN--; for (int j = i; j < candN; j++) { candMhz[j] = candMhz[j + 1]; candAt[j] = candAt[j + 1]; } continue; }
    if (recentlyPlayed(candMhz[i], now)) continue;
    if (saTune(candMhz[i])) { char m[64]; snprintf(m, sizeof m, "follow: tuned %.4f MHz (carrier)", lsMhz); lsStatus(m); return; }
  }
  // 2. the scan list: the module's S+ check answers in ~100 ms; one channel per step
  if (scanN == 0 || now - scanLastStep < 120) return;
  scanLastStep = now;
  for (uint8_t tries = 0; tries < scanN; tries++) {
    scanIdx = (scanIdx + 1) % scanN;
    float f = scanList[scanIdx];
    Sa818* m = saFor(f);
    if (!m || lockedOut(f) || recentlyPlayed(f, now)) continue;
    char cmd[32], r[24];
    snprintf(cmd, sizeof cmd, "S+%.4f", f);
    if (saCmd(*m, cmd, r, sizeof r, 300) && strstr(r, "S=0")) {        // S=0: a signal is there
      if (saTune(f)) { char ms[64]; snprintf(ms, sizeof ms, "follow: %.4f MHz active", f); lsStatus(ms); }
    }
    break;                                       // one check per tick keeps BLE and Wi-Fi responsive
  }
}

static void listenInit() {
#ifdef HAS_SA818_U
  saInitOne(saU);
#endif
#ifdef HAS_SA818_V
  saInitOne(saV);
#endif
  analogReadResolution(12);
}

static void listenTick(uint32_t now) {
  if (lsOn && !lsFollow && (int32_t)(lsUntil - now) < 0) lsStop("timed out (5 min); tap Listen again to continue");
  followTick(now);
  audioTick();
}

// JSON helpers for the listen commands (the tiny parser style used below)
static bool jsonNum(const char* line, const char* key, float* out) {
  char k[24]; snprintf(k, sizeof k, "\"%s\":", key);
  const char* p = strstr(line, k); if (!p) return false;
  *out = atof(p + strlen(k)); return true;
}

static void listenCommand(const char* line, const char* v) {
  float f;
  if (v && !strncmp(v, "\"off\"", 5)) { lsFollow = false; lsStop("listening stopped"); return; }
  if (v && !strncmp(v, "\"follow\"", 8)) {
    if (jsonNum(line, "sq", &f)) lsSq = constrain((int)(f / 125.0f), 0, 8);
    bool fresh = !lsFollow;
    lsFollow = true; lsFollowUntil = millis() + 15UL * 60000UL;
    if (fresh) lsStatus("following: scanning the channel list and tuning carriers as they come (analog FM)");
    return;
  }
  if (v && !strncmp(v, "\"lockout\"", 9)) {
    lockoutN = 0;
    const char* b = strchr(line, '['); if (b) { const char* p = b + 1; while (*p && *p != ']' && lockoutN < 64) { while (*p == ' ' || *p == ',') p++; if (*p == ']') break; lockout[lockoutN++] = atof(p); while (*p && *p != ',' && *p != ']') p++; } }
    if (lsOn && lockedOut(lsMhz)) { followLeave(millis()); lsStatus("locked out; scanning"); } else lsStatus("lockout list noted");
    return;
  }
  if (v && (!strncmp(v, "\"trunk\"", 7) || !strncmp(v, "\"trunkauto\"", 11))) {
    lsStatus("trunked systems need the Raspberry Pi companion (dsd-fme); this one is an analog scanner");
    return;
  }
  if (v && !strncmp(v, "\"scanlist\"", 10)) {
    scanN = 0;
    const char* b = strchr(line, '['); if (b) { const char* p = b + 1; while (*p && *p != ']' && scanN < 96) { while (*p == ' ' || *p == ',') p++; if (*p == ']') break; scanList[scanN++] = atof(p); while (*p && *p != ',' && *p != ']') p++; } }
    char m[48]; snprintf(m, sizeof m, "scan list: %u channels", scanN); lsStatus(m);
    return;
  }
  if (!jsonNum(line, "mhz", &f)) return;
  if (jsonNum(line, "sq", &f) ) { float s = f; lsSq = constrain((int)(s / 125.0f), 0, 8); jsonNum(line, "mhz", &f); }
  if (!saFor(f)) {
    char m[96]; snprintf(m, sizeof m, "%.4f MHz is outside this companion's receiver (%s)", f,
#if defined(HAS_SA818_U) && defined(HAS_SA818_V)
             "134-174 and 400-480 MHz");
#elif defined(HAS_SA818_U)
             "400-480 MHz");
#else
             "134-174 MHz");
#endif
    lsStatus(m); return;
  }
  lsFollow = false;
  if (saTune(f)) { char m[64]; snprintf(m, sizeof m, "listening on %.4f MHz (FM)", f); lsStatus(m); }
  else lsStatus("the receiver module did not accept that frequency");
}
#else
static NimBLECharacteristic* auChar = nullptr;
static volatile bool auOn = false;
static void listenInit() {}
static void listenTick(uint32_t) {}
static void candAdd(float) {}
static void listenCommand(const char*, const char*) {
  status("no receiver to listen with on this companion (fit an SA818 module, or use the Raspberry Pi bridge)");
}
#endif

// ------------------------------------------------------------------ firmware update over BLE (OTA)
//
// The phone app carries the current Spotter firmware inside it (so it needs no network of its own) and
// pushes it here:  {"c":"ota","v":"begin","size":N}  → we stop sniffing, open the other OTA partition and
// answer {"t":"ota","st":"ready","win":W}. The phone then writes raw chunks to OTA_UUID (≤ MTU-3 bytes each,
// write-without-response) and waits for {"t":"ota","st":"ack","got":N} after every W bytes before sending
// the next window — that is the flow control, so a slow flash never overruns the link. {"c":"ota","v":"end"}
// verifies the image, answers {"t":"ota","st":"done"} and reboots into it; "abort" throws it away.
// Needs an OTA partition table (platformio.ini: min_spiffs.csv — two 1.9 MB app slots on a 4 MB module).
// The bootloader keeps the old image until the new one has booted, so a bad flash is not a brick.

static const uint32_t OTA_WIN = 16384;
static bool     otaOn = false;
static uint32_t otaSize = 0, otaGot = 0, otaAcked = 0;
static volatile uint32_t otaRebootAt = 0;   // non-zero: the update is verified; loop() sends "done", then restarts
// An update the phone stops feeding — it disconnected, or the app was closed mid-transfer — must not leave the
// Spotter deaf (sniffing stopped) with a half-written slot open until someone power-cycles it. onDisconnect
// asks loop() to abort it; loop() also gives up after OTA_IDLE_MS without a chunk.
static const uint32_t OTA_IDLE_MS = 30000;
static volatile bool     otaAbortReq = false;
static volatile uint32_t otaLastData = 0;
static NimBLECharacteristic* otaChar = nullptr;
// Update.* is not thread-safe: chunks are written in the NimBLE host task while loop() can abandon the update
// (and a USB "ota" command runs in loop()). Every Update call holds this, so an abort never lands mid-write.
static SemaphoreHandle_t otaMx = nullptr;

static void otaStatus(const char* st, const char* extra = "") {
  char line[QL];
  snprintf(line, sizeof line, "{\"t\":\"ota\",\"st\":\"%s\",\"got\":%u,\"size\":%u,\"win\":%u%s}\n", st, otaGot, otaSize, OTA_WIN, extra);
  enqueue(line);
}

static void otaStop(bool resume) {
  otaOn = false;
  if (resume) { wifiStart(); bleScanStart(); }
}

static void otaCommand(const char* line, const char* v) {
  if (v && !strncmp(v, "\"begin\"", 7)) {
    const char* sz = strstr(line, "\"size\":");
    otaSize = sz ? strtoul(sz + 7, nullptr, 10) : 0;
    if (!otaSize) { otaStatus("error", ",\"msg\":\"no size\""); return; }
    if (Update.isRunning()) Update.abort();
    tuneEnd("update");                                      // no direction reading during an update
    wifiStop(); NimBLEDevice::getScan()->stop();           // the radio is for the update now
    if (!Update.begin(otaSize)) {
      char ex[96]; snprintf(ex, sizeof ex, ",\"msg\":\"cannot start: %s (no OTA partition?)\"", Update.errorString());
      otaStatus("error", ex); otaStop(true); return;
    }
    otaGot = otaAcked = 0; otaAbortReq = false; otaLastData = millis();
    otaOn = true;
    Serial.printf("ota: begin, %u bytes\n", otaSize);
    otaStatus("ready");
    return;
  }
  if (v && !strncmp(v, "\"end\"", 5)) {
    if (!otaOn) { otaStatus("error", ",\"msg\":\"not started\""); return; }
    bool ok = otaGot == otaSize && Update.end(true);
    if (ok) {
      Serial.println("ota: done, rebooting");
      otaStop(false); otaStatus("done");
      otaRebootAt = millis() + 400;           // loop() drains "done" to the phone first (drain has one caller)
      if (!otaRebootAt) otaRebootAt = 1;
    } else {
      char ex[96]; snprintf(ex, sizeof ex, ",\"msg\":\"%s (%u of %u bytes)\"", Update.errorString(), otaGot, otaSize);
      Update.abort(); otaStop(true); otaStatus("error", ex);
    }
    return;
  }
  if (v && !strncmp(v, "\"abort\"", 7)) {
    if (otaOn) Update.abort();
    otaStop(true); otaStatus("aborted");
    return;
  }
  if (v && !strncmp(v, "\"status\"", 8)) { otaStatus(otaOn ? "running" : "idle"); return; }
  status("ota: begin | end | abort | status");
}

class OtaCB : public NimBLECharacteristicCallbacks {
  void onWrite(NimBLECharacteristic* ch, NimBLEConnInfo&) override {
    if (!otaOn || (locked && !secured)) return;   // locked: an unpaired link writes no firmware
    xSemaphoreTake(otaMx, portMAX_DELAY);
    if (!otaOn || otaAbortReq) { xSemaphoreGive(otaMx); return; }   // loop() abandoned it while we waited
    otaLastData = millis();
    std::string v = ch->getValue();
    size_t n = Update.write((uint8_t*)v.data(), v.size());
    otaGot += n;
    if (n != v.size()) {
      char ex[96]; snprintf(ex, sizeof ex, ",\"msg\":\"write failed: %s\"", Update.errorString());
      Update.abort(); otaStop(true); otaStatus("error", ex); xSemaphoreGive(otaMx); return;
    }
    if (otaGot - otaAcked >= OTA_WIN || otaGot >= otaSize) { otaAcked = otaGot; otaStatus("ack"); }
    xSemaphoreGive(otaMx);
  }
};
static OtaCB otaCb;

// ------------------------------------------------------------------ commands from the phone

// A command line from the phone. The longest real one is a channel list, which on a C5 (2.4 + 5 GHz) can run
// to ~870 B as the app writes it: past the old 256 B, so it was cut and the tail run as a command. 1024 B, the
// same as the USB line buffer; a longer line is dropped whole (cmdOver) rather than cut.
static char cmdBuf[1024]; static size_t cmdLen = 0; static bool cmdOver = false;

// ------------------------------------------------------------------ lock / passkey

static void secLoad() {
  Preferences p;
  p.begin("wavelens", false);
  locked = p.getBool("lock", false);
  passkey = p.getUInt("pk", 0);
  if (passkey < 100000 || passkey > 999999) {          // first boot (or after an unlock): a new random one
    passkey = 100000 + esp_random() % 900000;
    p.putUInt("pk", passkey);
  }
  p.end();
}

static void secSave(bool lock, bool newPasskey) {
  Preferences p;
  p.begin("wavelens", false);
  p.putBool("lock", lock);
  if (newPasskey) p.putUInt("pk", 100000 + esp_random() % 900000);
  p.end();
}

// Unlock and forget: every paired phone has to pair again, and the old passkey stops working.
static void secReset(const char* why) {
  NimBLEDevice::deleteAllBonds();
  secSave(false, true);
  Serial.printf("lock: unlocked (%s); paired phones forgotten, new passkey on next boot\n", why);
  status("unlocked; restarting");
  rebootAt = millis() + 1200; if (!rebootAt) rebootAt = 1;
}

static volatile uint32_t lockPendingUntil = 0;   // a Bluetooth lock from an unpaired phone, waiting for a BOOT press

static void doLock() {
  lockPendingUntil = 0;
  // Told once, on the link that asked for the lock, so the person can write it down before the reboot.
  // Queued before anything is saved: a full ring would otherwise reboot it locked with the passkey unseen.
  char line[SEC_CAP];
  snprintf(line, sizeof line, "{\"t\":\"sec\",\"lock\":true,\"paired\":false,\"id\":\"%s\",\"passkey\":\"%06lu\",\"reboot\":true}\n",
           btId, (unsigned long)passkey);
  if (!enqueue(line)) { Serial.println("lock: queue full, not locked"); status("busy, try again"); return; }
  secSave(true, false);
  Serial.printf("lock: locked; passkey %06lu; restarting\n", (unsigned long)passkey);
  status("locked; restarting");
  rebootAt = millis() + 1500; if (!rebootAt) rebootAt = 1;
}

static void lockCommand(const char* v, bool usb) {
  bool on = v && !strncmp(v, "true", 4);
  if (on) {
    if (locked) { status("already locked"); return; }
    // A paired (passkey-authenticated) link or USB locks at once. Any other phone could be a stranger's, so
    // the lock waits for someone at the board to press BOOT: a phone in range alone can't lock it.
    if (usb || secured) { doLock(); return; }
    lockPendingUntil = millis() + 30000; if (!lockPendingUntil) lockPendingUntil = 1;
    Serial.println("lock: asked by an unpaired phone; press BOOT within 30 s to confirm");
    status("press BOOT on the board within 30 s to lock");
  } else {
    lockPendingUntil = 0;
    if (!locked) { status("not locked"); return; }
    secReset("asked by a paired phone");
  }
}

// ------------------------------------------------------------------ the owner's name for the board
//
// {"c":"name","v":"Dads-Truck"} renames the board: the name it advertises and reports in its hello. Kept in
// flash, so it survives power cycles and firmware updates; {"c":"name","v":""} goes back to "Wavelens-XXXX".
// 1-20 characters, letters, digits, '-' and '_' only (the same rule as the Pi bridge's --name): that fits the
// 31-byte scan response and needs no JSON escaping. The pair code never changes: it is the end of the Bluetooth
// address, and the hello carries it whatever the name is. Accepted from whoever may send commands at all: any
// phone while the board is unlocked, only a paired phone once it is locked, and always over USB.

static bool nameOk(const char* s, size_t n) {
  if (n < 1 || n > 20) return false;
  for (size_t i = 0; i < n; i++) {
    char ch = s[i];
    if (!((ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9') || ch == '-' || ch == '_')) return false;
  }
  return true;
}

// Called from setup() after devName holds the default: a saved name, if there is a good one, replaces it.
static void nameLoad() {
  Preferences p;
  p.begin("wavelens", false);
  char saved[sizeof devName] = "";
  if (p.isKey("name")) p.getString("name", saved, sizeof saved);
  p.end();
  if (nameOk(saved, strlen(saved))) strcpy(devName, saved);
}

// v points just past "v": in the command line. The new name is advertised from the next boot, so the board
// restarts (a second or two; the phone reconnects on its own), the same way a lock change does.
static void nameCommand(const char* v) {
  if (otaOn) { status("busy updating; rename after the update"); return; }
  char want[sizeof devName] = "";
  size_t n = 0;
  bool bad = false;
  if (v) {
    while (*v == ' ') v++;
    if (*v == '"') {
      for (v++; *v && *v != '"'; v++) { if (n < sizeof want - 1) want[n++] = *v; else bad = true; }
      want[n] = 0;
    } else if (strncmp(v, "null", 4)) bad = true;       // a number, a list: not a name
  }
  if (bad || (n && !nameOk(want, n))) { status("name must be 1-20 letters, digits, - or _"); return; }
  Preferences p;
  p.begin("wavelens", false);
  if (n) p.putString("name", want); else p.remove("name");
  p.end();
  if (n) Serial.printf("name: now %s (was %s); restarting\n", want, devName);
  else   Serial.printf("name: back to Wavelens-%s (was %s); restarting\n", pairCode, devName);
  status(n ? "renamed; restarting" : "name reset; restarting");
  rebootAt = millis() + 1200; if (!rebootAt) rebootAt = 1;
}

// ------------------------------------------------------------------ direction finding (cap "df")
//
// {"c":"face","v":"front-left"} says which way this Spotter's antenna faces: front, front-right, right,
// rear-right, rear, rear-left, left or front-left ("back…" is taken for "rear…"); "" or "off" clears it. Kept
// in flash (no restart) and answered with a fresh hello, so the coordinator sees the change at once. One
// Spotter only ever gives hotter / colder; two or more with a facing give a rough bearing (about a quadrant
// with four), worked out by the coordinator from their signal strengths, never here.
//
// {"c":"tune","ch":149,"ms":2000,"id":"b4:1e:52:12:34:56"} parks the Wi-Fi sniffer on one channel for ms
// (300-5000, default 2000), whatever the board's job, then puts the job back by itself, so a coordinator that
// drops off mid-reading never leaves a board stuck. id (optional) is the BSSID being measured: reported every
// 200 ms instead of every 1.5 s while tuned. Answers {"t":"tune","ok":true,"ch":149,"ms":2000} at the start
// (or "ok":false with a msg), and {"t":"tune","done":true,"why":"time"|"cancel"|"update","ch":6} when it is
// back on its own plan. A new tune replaces one running; {"c":"tune","v":false} ends it early. Bluetooth
// needs no tune: advertisements are on channels 37/38/39 for every board already.

static const char* faceFind(const char* s, size_t n) {
  char w[12];
  if (n == 0 || n >= sizeof w) return nullptr;
  for (size_t i = 0; i < n; i++) w[i] = (char)tolower((unsigned char)s[i]);
  w[n] = 0;
  if (!strncmp(w, "back", 4)) { char t[12]; snprintf(t, sizeof t, "rear%s", w + 4); strcpy(w, t); }
  for (const char* f : FACES) if (!strcmp(w, f)) return f;
  return nullptr;
}

static void faceLoad() {
  Preferences p;
  p.begin("wavelens", false);
  char saved[sizeof face] = "";
  if (p.isKey("face")) p.getString("face", saved, sizeof saved);
  p.end();
  const char* f = faceFind(saved, strlen(saved));
  strcpy(face, f ? f : "");
}

static void faceCommand(const char* v) {
  char want[16] = ""; size_t n = 0; bool bad = false;
  if (v) {
    while (*v == ' ') v++;
    if (*v == '"') {
      for (v++; *v && *v != '"'; v++) { if (n < sizeof want - 1) want[n++] = *v; else bad = true; }
      want[n] = 0;
    } else if (strncmp(v, "null", 4) && strncmp(v, "false", 5)) bad = true;
  }
  const char* f = nullptr;
  bool clear = !bad && (n == 0 || !strcmp(want, "off"));
  if (!clear) f = bad ? nullptr : faceFind(want, n);
  if (!clear && !f) { status("face must be front, front-right, right, rear-right, rear, rear-left, left, front-left or off"); return; }
  Preferences p;
  p.begin("wavelens", false);
  if (clear) p.remove("face"); else p.putString("face", f);
  p.end();
  strcpy(face, clear ? "" : f);
  Serial.printf("face: %s\n", face[0] ? face : "not set");
  hello();
  status(face[0] ? "facing set" : "facing cleared");
}

static bool parseMac(const char* s, uint8_t out[6]) {
  unsigned b[6];
  if (sscanf(s, "%2x:%2x:%2x:%2x:%2x:%2x", &b[0], &b[1], &b[2], &b[3], &b[4], &b[5]) != 6) return false;
  for (int i = 0; i < 6; i++) out[i] = (uint8_t)b[i];
  return true;
}

static void tuneReply(bool ok, int ch, uint32_t ms, const char* msg) {
  char line[128];
  if (ok) snprintf(line, sizeof line, "{\"t\":\"tune\",\"ok\":true,\"ch\":%d,\"ms\":%lu}\n", ch, (unsigned long)ms);
  else    snprintf(line, sizeof line, "{\"t\":\"tune\",\"ok\":false,\"ch\":%d,\"msg\":\"%s\"}\n", ch, msg);
  enqueue(line);
}

static void tuneCommand(const char* line) {
  if (strstr(line, "\"v\":false")) { tuneEnd("cancel"); return; }
  const char* pc = strstr(line, "\"ch\":");
  int ch = pc ? atoi(pc + 5) : 0;
  if (otaOn) { tuneReply(false, ch, 0, "busy updating"); return; }
  if (mode == M_RF) { tuneReply(false, ch, 0, "in RF mode"); return; }
  if (!chOk(ch)) { tuneReply(false, ch, 0, "channel not on this chip"); return; }
  const char* pm = strstr(line, "\"ms\":");
  long ms = pm ? atol(pm + 5) : (long)TUNE_DEF_MS;
  if (ms < (long)TUNE_MIN_MS) ms = TUNE_MIN_MS;
  if (ms > (long)TUNE_MAX_MS) ms = TUNE_MAX_MS;
  uint8_t id[6]; bool hasId = false;
  const char* pi = strstr(line, "\"id\":\"");
  if (pi) hasId = parseMac(pi + 6, id);
  tuneHasId = false;                            // the sniffer may be reading tuneId right now
  if (hasId) memcpy(tuneId, id, 6);
  tuneHasId = hasId;
  tuneCh = (uint8_t)ch;
  bool wasSniffing = wifiWanted();
  uint32_t until = millis() + (uint32_t)ms; tuneUntil = until ? until : 1;
  if (!wasSniffing) esp_wifi_set_promiscuous(true);
  setChannel(tuneCh);
  tuneReply(true, ch, (uint32_t)ms, "");
}

// usb: the line came in on the serial port (physical access), not over Bluetooth.
static void applyCommand(const char* line, bool usb = false) {
  // Tiny parser: enough for {"c":"band","v":"2g"} / {"c":"ch","v":[1,6,11]} / {"c":"mode","v":"ble"} / {"c":"ping"}
  const char* c = strstr(line, "\"c\":\"");
  if (!c) return;
  c += 5;
  if (!strncmp(c, "ping", 4)) { hello(); status("ok"); return; }
  if (!strncmp(c, "lock", 4)) { const char* lv = strstr(line, "\"v\":"); lockCommand(lv ? lv + 4 : nullptr, usb); return; }
  if (!strncmp(c, "blink", 5)) {
    const char* bv = strstr(line, "\"v\":");
    int secs = bv ? atoi(bv + 4) : 5; if (secs < 1 || secs > 30) secs = 5;
    blinkUntil = millis() + secs * 1000UL;
    Serial.printf("identify: blinking for %d s (code %s)\n", secs, pairCode);
    status("blinking");
    return;
  }
  const char* v = strstr(line, "\"v\":");
  if (!strncmp(c, "name\"", 5)) { nameCommand(v ? v + 4 : nullptr); return; }
  if (!strncmp(c, "face\"", 5)) { faceCommand(v ? v + 4 : nullptr); return; }
  if (!strncmp(c, "tune\"", 5)) { tuneCommand(line); return; }
  if (!strncmp(c, "ota", 3)) {                 // see otaMx: this can run in loop() (USB) or the NimBLE task
    xSemaphoreTake(otaMx, portMAX_DELAY); otaCommand(line, v ? v + 4 : nullptr); xSemaphoreGive(otaMx);
    return;
  }
  if (!strncmp(c, "listen", 6)) { listenCommand(line, v ? v + 4 : nullptr); return; }
  if (!strncmp(c, "spec", 4)) {
    if (strstr(line, "\"on\":false")) { specStop(); return; }
    float lo = 0, hi = 0;
    const char* pl = strstr(line, "\"lo\":"); const char* ph = strstr(line, "\"hi\":");
    if (pl) lo = atof(pl + 5); if (ph) hi = atof(ph + 5);
    specStart(lo, hi);
    return;
  }
  if (!strncmp(c, "pages", 5) || !strncmp(c, "log", 3) || !strncmp(c, "park", 4) || !strncmp(c, "pos", 3)) return;   // Pi-bridge features: ignored quietly
  if (!v) return;
  v += 4;
  if (!strncmp(c, "mode", 4)) {
    Mode m = M_BOTH;
    if (strstr(v, "wifi")) m = M_WIFI; else if (strstr(v, "ble")) m = M_BLE; else if (strstr(v, "\"rf\"")) m = M_RF;
    if (m == M_RF) tuneEnd("cancel");            // RF mode gives the radio to the sweep: no Wi-Fi reading
    mode = m;
    if (!otaOn) applyMode();
    status("mode set");
  } else if (!strncmp(c, "band", 4)) {
    if (strstr(v, "5g")) strcpy(band, "5g"); else if (strstr(v, "2g")) strcpy(band, "2g"); else strcpy(band, "all");
    // 5 GHz is only real on an ESP32-C5; everything else keeps sniffing 2.4 GHz and says so.
    if (hopping) applyChannels();
#if SOC_WIFI_SUPPORT_5G
    status("band set");
#else
    status(strcmp(band, "5g") == 0 ? "5 GHz requested; this chip is 2.4 GHz only" : "band set");
#endif
  } else if (!strncmp(c, "ch", 2)) {
    if (strstr(v, "hop")) { hopping = true; applyChannels(); status("hopping"); return; }
    const char* b = strchr(v, '[');
    if (!b) return;
    chCount = 0; hopping = false;
    int skipped = 0;                            // e.g. 5 GHz channels sent to a 2.4 GHz-only chip
    const char* p = b + 1;
    while (*p && *p != ']' && chCount < sizeof chList) {
      while (*p == ' ' || *p == ',') p++;
      int n = atoi(p); if (chOk(n)) chList[chCount++] = (uint8_t)n; else if (n) skipped++;
      while (*p && *p != ',' && *p != ']') p++;
    }
    if (chCount == 0) hopping = true;
    applyChannels();
    char m[64];
    if (hopping) snprintf(m, sizeof m, "hopping%s", skipped ? " (channels not on this chip)" : "");
    else snprintf(m, sizeof m, "parked on %d channel%s%s", chCount, chCount == 1 ? "" : "s",
                  skipped ? " (some not on this chip)" : "");
    status(m);
  }
}

class RxCB : public NimBLECharacteristicCallbacks {
  void onWrite(NimBLECharacteristic* ch, NimBLEConnInfo&) override {
    if (locked && !secured) return;             // the stack already asks for encryption; belt and braces
    std::string v = ch->getValue();
    for (char b : v) {
      if (b == '\n') {
        cmdBuf[cmdLen] = 0;
        if (!cmdOver) applyCommand(cmdBuf);
        else Serial.println("cmd: line longer than 1023 bytes dropped");
        cmdLen = 0; cmdOver = false;
      }
      else if (cmdOver) continue;                     // skip the rest of an over-long line
      else if (cmdLen < sizeof cmdBuf - 1) cmdBuf[cmdLen++] = b;
      else { cmdOver = true; cmdLen = 0; }
    }
  }
};
static RxCB rxCb;

class AuCB : public NimBLECharacteristicCallbacks {
  void onSubscribe(NimBLECharacteristic*, NimBLEConnInfo&, uint16_t subValue) override { auOn = subValue != 0; }
};
static AuCB auCb;

// Why a link ended, for the serial log: NimBLE reports HCI reasons as 0x200 + the HCI code.
static const char* discReason(int r) {
  switch (r & 0xFF) {
    case 0x08: return "supervision timeout (radio starved or out of range)";
    case 0x13: return "phone closed the link";
    case 0x16: return "board closed the link";
    case 0x3B: return "unacceptable connection parameters";
    case 0x3D: return "MIC failure (pairing mismatch)";
    case 0x3E: return "failed to establish";
    case 0x22: return "LL response timeout";
    case 0x05: return "authentication failure";
    default:   return "other";
  }
}

// iPhones open a link with a sub-second supervision timeout and keep it unless the board asks for another.
// The Spotter shares one radio between the BLE scan, the Wi-Fi sniffer (hopping every HOP_MS) and this link,
// so a short stall drops an iPhone while an Android phone (5-20 s timeout) rides through it. Ask for values
// inside Apple's accessory rules: interval 30-50 ms (min >= 15 ms, max >= min + 15 ms), no latency,
// 5 s timeout (2-6 s, and > 3 x max interval x (latency + 1)).
static const uint16_t CP_MIN = 24, CP_MAX = 40, CP_LAT = 0, CP_TO = 500;   // 1.25 ms, 1.25 ms, events, 10 ms
static uint32_t cpAskAt = 0;   // cpHandle (the link's handle) is declared with `linked`: the lock uses it too

class ServerCB : public NimBLEServerCallbacks {
  void onConnect(NimBLEServer*, NimBLEConnInfo& ci) override {
    linked = true; secured = false;
    Serial.printf("ble: connected %s, interval %.2f ms, latency %u, timeout %u ms\n",
                  ci.getAddress().toString().c_str(), ci.getConnInterval() * 1.25f,
                  ci.getConnLatency(), ci.getConnTimeout() * 10u);
    cpHandle = ci.getConnHandle();
    cpAskAt = millis() + 1500;                  // ask after the phone has settled (loop() sends it)
    if (locked) NimBLEDevice::startSecurity(ci.getConnHandle());   // the phone shows its pairing prompt (or re-uses the bond)
    else hello();
  }
  void onConnParamsUpdate(NimBLEConnInfo& ci) override {
    Serial.printf("ble: params now interval %.2f ms, latency %u, timeout %u ms\n",
                  ci.getConnInterval() * 1.25f, ci.getConnLatency(), ci.getConnTimeout() * 10u);
  }
  uint32_t onPassKeyDisplay() override { return passkey; }
  void onAuthenticationComplete(NimBLEConnInfo& ci) override {
    secured = ci.isEncrypted() && ci.isAuthenticated() && ci.isBonded();
    Serial.printf("ble: security encrypted=%d authenticated=%d bonded=%d\n",
                  ci.isEncrypted(), ci.isAuthenticated(), ci.isBonded());
    if (locked && !secured) {                   // wrong passkey, or a phone that would only do Just Works
      Serial.println("lock: pairing failed or not authenticated; disconnecting");
      server->disconnect(ci.getConnHandle());
      return;
    }
    if (locked) hello();                        // the first thing a paired phone hears
  }
  void onDisconnect(NimBLEServer*, NimBLEConnInfo& ci, int reason) override {
    Serial.printf("ble: disconnected %s, reason 0x%03X %s\n",
                  ci.getAddress().toString().c_str(), reason, discReason(reason));
    linked = false; secured = false; mtu = 23; cpAskAt = 0; cpHandle = 0xFFFF;
    if (otaOn) otaAbortReq = true;                     // the update came over this link: loop() throws it away
    if (!usbHost) NimBLEDevice::startAdvertising();   // a Pi-hosted board stays off the phone's list
  }
  void onMTUChange(uint16_t m, NimBLEConnInfo&) override { mtu = m; Serial.printf("ble: mtu %u\n", m); }
};
static ServerCB serverCb;

// ------------------------------------------------------------------ commands from the Pi over USB

// One line buffer per port (a channel list for a parked radio can be long); over: the line overflowed, so it
// is dropped whole at its '\n'.
struct LineIn { char buf[1024]; size_t len; bool over; };
static LineIn serIn;
#ifdef HOST_PORT2
static LineIn ser2In;
#endif

static void serialTick(Stream& port, LineIn& in) {
  char* serBuf = in.buf;
  while (port.available() > 0) {
    int b = port.read();
    if (b < 0) break;
    if (b == '\r') continue;
    if (b != '\n') {
      if (in.over) continue;
      if (in.len < sizeof in.buf - 1) serBuf[in.len++] = (char)b; else { in.over = true; in.len = 0; }
      continue;
    }
    serBuf[in.len] = 0;
    if (in.over) { in.over = false; in.len = 0; continue; }
    if (in.len && serBuf[0] == '{') {
      if (strstr(serBuf, "\"c\":\"host\"")) {
        hostPort = &port;                       // answer on the port the Pi is on
        if (!usbHost) {
          usbHost = true;
          if (!linked) NimBLEDevice::stopAdvertising();
          port.println("host: driven by the Pi over USB");
        }
        hello();
        status("hosted by the Pi over USB");
      } else if (strstr(serBuf, "\"c\":\"unlock\"")) {
        secReset("asked over USB");             // physical access: the recovery path
      } else if (strstr(serBuf, "\"c\":\"passkey\"")) {
        port.printf("passkey %06lu (%s)\n", (unsigned long)passkey, locked ? "locked" : "not locked");
      } else if (strstr(serBuf, "\"c\":\"unhost\"")) {
        usbHost = false;
        NimBLEDevice::startAdvertising();
        port.println("host: released; advertising again");
      } else {
        applyCommand(serBuf, true);
      }
    }
    in.len = 0;
  }
}

// ------------------------------------------------------------------ setup / loop

static void ledTick(uint32_t now) {
  if (LED_PIN < 0) return;
  bool on = (int32_t)(blinkUntil - now) > 0 && ((now / 150) & 1);
  digitalWrite(LED_PIN, on ? LED_ON : LED_OFF);
}

void setup() {
  Serial.begin(115200);
#ifdef HOST_PORT2
  HOST_PORT2.begin(115200);                    // the bridge port, at the speed the Pi opens it with
#endif
  if (LED_PIN >= 0) { pinMode(LED_PIN, OUTPUT); for (int i = 0; i < 2; i++) { digitalWrite(LED_PIN, LED_ON); delay(120); digitalWrite(LED_PIN, LED_OFF); delay(120); } }
  // Name and pair code from the Bluetooth MAC, so two boards in one car are told apart.
  uint8_t mac[6]; esp_read_mac(mac, ESP_MAC_BT);
  snprintf(pairCode, sizeof pairCode, "%02X%02X", mac[4], mac[5]);
  snprintf(devName, sizeof devName, "Wavelens-%s", pairCode);
  snprintf(btId, sizeof btId, "%02X%02X%02X%02X%02X%02X", mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
  secLoad();
  nameLoad();                                  // the owner's own name, if they gave it one
  faceLoad();                                  // which way the antenna faces, for direction finding
  otaMx = xSemaphoreCreateMutex();             // before the BLE server: OtaCB / RxCB take it
  if (RESET_BTN_PIN >= 0) pinMode(RESET_BTN_PIN, INPUT_PULLUP);
  NimBLEDevice::init(devName);
  NimBLEDevice::setMTU(247);
  // Pairing is always offered with a passkey (bond, MITM protection, LE Secure Connections); it is only
  // *required* when the board is locked. Unlocked, a phone that never pairs works exactly as before.
  NimBLEDevice::setSecurityAuth(true, true, true);
  NimBLEDevice::setSecurityIOCap(BLE_HS_IO_DISPLAY_ONLY);
  NimBLEDevice::setSecurityPasskey(passkey);
  server = NimBLEDevice::createServer();
  server->setCallbacks(&serverCb);
  NimBLEService* svc = server->createService(SVC_UUID);
  // Locked: writes need an encrypted, authenticated link, so an unpaired phone's write is refused by the
  // stack itself (and the phone's OS puts up its pairing prompt).
  const uint32_t wsec = locked ? (NIMBLE_PROPERTY::WRITE_ENC | NIMBLE_PROPERTY::WRITE_AUTHEN) : 0;
  txChar = svc->createCharacteristic(TX_UUID, NIMBLE_PROPERTY::NOTIFY);
  rxChar = svc->createCharacteristic(RX_UUID, NIMBLE_PROPERTY::WRITE | NIMBLE_PROPERTY::WRITE_NR | wsec);
  rxChar->setCallbacks(&rxCb);
  auChar = svc->createCharacteristic(AU_UUID, NIMBLE_PROPERTY::NOTIFY);
  auChar->setCallbacks(&auCb);
  otaChar = svc->createCharacteristic(OTA_UUID, NIMBLE_PROPERTY::WRITE | NIMBLE_PROPERTY::WRITE_NR | wsec);
  otaChar->setCallbacks(&otaCb);
  svc->start();
  NimBLEAdvertising* adv = NimBLEDevice::getAdvertising();
  adv->addServiceUUID(SVC_UUID);
  // 128-bit UUID + flags fill most of the 31-byte advert; the name rides in the scan response.
  NimBLEAdvertisementData sr;
  sr.setName(devName);
  adv->setScanResponseData(sr);
  adv->start();

  wifiStart();
  bleScanStart();
  rfInit();
  subghzInit();
  listenInit();
  Serial.printf("%s (build " WL_BUILD ", " WL_CHIP ") up; advertising as %s  (pair code %s)\n", FW_NAME, devName, pairCode);
  Serial.printf("passkey %06lu — %s\n", (unsigned long)passkey,
                locked ? "locked: phones must pair with it" : "not locked (lock it from the app)");
}

// Hold BOOT for 5 s while running: unlock and forget every paired phone. (Holding it while powering on is
// the ROM's download mode instead, so this only counts after boot.)
static void resetBtnTick(uint32_t now) {
  static uint32_t downSince = 0;
  if (RESET_BTN_PIN < 0) return;
  if (lockPendingUntil && (int32_t)(now - lockPendingUntil) >= 0) {
    lockPendingUntil = 0; Serial.println("lock: no BOOT press in 30 s; not locked"); status("lock cancelled: BOOT not pressed");
  }
  if (digitalRead(RESET_BTN_PIN) != LOW) { downSince = 0; return; }
  if (!downSince) { downSince = now ? now : 1; return; }
  // A pending lock: a short press (debounced) confirms it. rebootAt is then set, so the 5 s unlock can't follow.
  if (lockPendingUntil && now - downSince >= 50 && !rebootAt) { blinkUntil = now + 1500; doLock(); return; }
  if (now - downSince >= 5000 && !rebootAt) {
    blinkUntil = now + 1500;
    secReset("BOOT held 5 s");
  }
}

void loop() {
  uint32_t now = millis();
  // A lock change (lock, unlock, BOOT held 5 s): the reply has had its time to go out; restart into the new
  // state. Checked first and in OTA too, so an unlock always wins over an update in progress.
  if (rebootAt && (int32_t)(now - rebootAt) >= 0) { drain(); delay(100); ESP.restart(); }
  resetBtnTick(now);
  if (cpAskAt && linked && (int32_t)(now - cpAskAt) >= 0) {   // see CP_* above ServerCB
    cpAskAt = 0;
    if (server && cpHandle != 0xFFFF) {
      server->updateConnParams(cpHandle, CP_MIN, CP_MAX, CP_LAT, CP_TO);
      Serial.printf("ble: asked for interval %.2f-%.2f ms, timeout %u ms\n", CP_MIN * 1.25f, CP_MAX * 1.25f, CP_TO * 10u);
    }
  }
  if (otaRebootAt) {                            // a verified update: tell the phone, then boot into it
    drain();
    if ((int32_t)(now - otaRebootAt) >= 0) { delay(100); ESP.restart(); }
    delay(2); return;
  }
  if (otaOn) {                                  // firmware coming in: nothing else touches the radio
    bool gone = otaAbortReq;
    if (gone || (int32_t)(now - otaLastData) > (int32_t)OTA_IDLE_MS) {
      otaAbortReq = false;
      otaOn = false;                            // first, so a late chunk is ignored rather than written
      xSemaphoreTake(otaMx, portMAX_DELAY); Update.abort(); xSemaphoreGive(otaMx);   // waits out a write in progress
      Serial.printf("ota: abandoned (%s) after %u of %u bytes; the old firmware stays\n",
                    gone ? "phone disconnected" : "no data for 30 s", otaGot, otaSize);
      otaStop(true);
      otaStatus("aborted", gone ? ",\"msg\":\"phone disconnected\"" : ",\"msg\":\"no data for 30 s\"");
    } else {
      ledTick(now); drain(); delay(2); return;
    }
  }
  serialTick(Serial, serIn);
#ifdef HOST_PORT2
  serialTick(HOST_PORT2, ser2In);
#endif
  wifiTick(now);
  rfTick(now);
  subghzTick();
  specTick(now);
  listenTick(now);
  ledTick(now);
  drain();
#if defined(HAS_SA818_U) || defined(HAS_SA818_V)
  if (!lsOn) delay(5);                          // while listening the ADC sampler needs the loop to spin
#else
  delay(5);
#endif
}
