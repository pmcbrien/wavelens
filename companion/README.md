# Wavelens companion radios

A phone can't choose which Wi-Fi channel it listens on, can't hear 433/915 MHz or 5.8 GHz
at all, and has an antenna the size of a paperclip pointed wherever the phone happens to
be. A companion fixes all three: a second radio, with a real antenna, that does the
listening and hands the results to Wavelens over Bluetooth. The app treats what it hears
exactly like its own packets — same signatures, alerts, history, map, tails and Rule hits —
and can tell the companion which band or channels to park on.

Nothing changes about privacy: the link is BLE only, the app still has no network
permission, and nothing the companion hears leaves the phone.

| Build | Hears | Honours band/channel commands | Effort |
|---|---|---|---|
| [ESP32](esp32/) (classic ESP32, S3, C3, C6 or C5; **-U variant** / antenna socket for an external antenna; not the S2) | 2.4 GHz Wi-Fi beacons + BLE adverts · optional RX5808 → 5.8 GHz video carriers · optional CC1101 / SX1276 → rtl_433 decoders at 433 / 315 MHz (TPMS, fobs, sensors; ready-made build for ESP32-C5 + CC1101, [wiring](diagrams/c5-cc1101.svg)) **and an RSSI spectrum sweep** for the app's Spectrum / Scanner strips · optional **SA818-U / -V FM module → analog scanner** (Listen, Follow, scan list, audio to the phone) | Channels yes; 5 GHz on an ESP32-C5 only | Flash a sketch, $10–30 (+$12 per SA818) |
| [Raspberry Pi + RTL-SDR](pi/) | rtl_433 (hundreds of sub-GHz decoders) · rtl_power band sweeps below 1.7 GHz · dump1090 ADS-B aircraft · monitor-mode USB Wi-Fi via Kismet | No (relays what the tools give it) | A Python script, $60–120 |
| Pi / carputer + **HackRF** | hackrf_sweep: the whole 1 MHz–6 GHz range in about a second, every carrier labelled by band ([what it labels](#hackrf-what-the-full-sweep-labels)) — video and drone links, low aircraft, military air, toll readers, phones and sat phones, 4.9 GHz public-safety links — as "something is transmitting here" | No | Same script, +$300 |
| Carputer (any Linux box) | All of the above at once, as many radios as it has USB ports | No | Same script |
| Any SDR build + [local FCC pack](#local-fcc-license-pack--who-owns-that-carrier) | Licensed carriers named: which agency or business holds the frequency, and how far its site is | — | One script run per area |
| Arduino | Only with a BLE module (HM-10) *and* a radio module; an ESP32 does both for less | — | Not recommended; see [diagrams](diagrams/) |

**Compatibility (phones, Pis, dongles, hubs, power, what to avoid):** [HARDWARE.md](HARDWARE.md). **Shopping list for a car install:** [CAR_KIT.md](CAR_KIT.md) — Pi, two RTL-SDRs (which one does what, and why the V4 needs its own driver), antennas by band, powered hub, 12 V power, and the HackRF add-on.

Wiring and antenna diagrams: [diagrams/](diagrams/) — overview, ESP32, Pi + SDR, [Pi + HackRF + two RTL-SDRs](diagrams/pi-hackrf-2sdr.svg), carputer, Arduino, vehicle mounting.

### What the SDRs do and don't add

- **RTL-SDR** (24–1766 MHz): decoding, via `rtl_433`. It names things: a Schrader TPMS sensor, an Acurite weather station, a garage remote. Ceiling is 1.7 GHz, so no Wi-Fi, BLE or 5.8 GHz.
- **HackRF** (1 MHz–6 GHz): energy, via `hackrf_sweep`. It reaches the bands the RTL-SDR can't, but a sweep sees *carriers*, not packets: "30 dB over the floor at 5745 MHz" could be a video link or a Wi-Fi access point on channel 149. The bridge labels these honestly and the app shows them as *Possible*. It does not demodulate Wi-Fi usefully (a $15 monitor-mode adapter does that better) and cannot tell a camera's LTE modem from the phones around you. **Receive only** — the bridge never transmits, and neither should you.
- **ESP32 + CC1101 / SX1276**: a subset of rtl_433's decoders on a $5 module, tuned to one frequency at a time. The no-Pi way to hear TPMS and 433 MHz. With `HAS_SPECTRUM` the same chip also sweeps RSSI across its band (SX1276 433-variant: 410–525 MHz) for the app's spectrum strip and reports carriers as hits.
- **Motorola Type II (SmartNet / SmartZone)** on the Pi: no dsd-fme involved. The bridge's own decoder (`pi/smartnet.py`) reads the 3600-baud control channel from `rtl_fm`, and on each group grant the same dongle switches to the voice channel (analog FM) for the call and back. The Scanner tab's SCAN finds Type II control channels like any other (they are steady carriers; the trunked-sites list marks the system "Motorola Type II"), and a tap on one of the system's channels follows it. Channel plan: `--moto-band 800` (default), `800r` rebanded, `800s` splinter, `900`, or `obt:BASE:SPACING:OFFSET` for a UHF/VHF system. Encrypted-flagged and private/interconnect calls are never tuned. LTR remains unsupported (no control channel).
- **ESP32 + SA818**: an SA818-U (400–480 MHz) or SA818-V (134–174 MHz) FM receiver module on a UART, audio into the ADC, makes the ESP32 an **analog scanner**: the Scanner tab's Listen and Follow work exactly as with the Pi (same commands, same ADPCM audio over BLE), Follow steps a channel list (GMRS/FRS, MURS, marine, 2 m/70 cm simplex by default; the app can send its own) and tunes carriers the spectrum sweep finds. **No digital voice and no trunking** — P25/DMR need the Pi and dsd-fme; the ESP32 says so if asked. Wiring: module AF out → 1 µF → 10k/10k divider to 1.65 V → ADC1 pin; SQ pin → GPIO (low = open); PD and PTT tied high (receive only). Build with `-DHAS_SA818_U` / `-DHAS_SA818_V` (see `platformio.ini`, env `esp32-full` / `esp32-scanner`).
- **ADS-B** (`dump1090`, `readsb`): aircraft overhead with callsign, altitude and position in the detail view. Unclassified on purpose — an airliner is not a drone.

## HackRF: what the full sweep labels

`--hackrf-sweep` sweeps 1 MHz–6 GHz by default (`--hackrf-range 1:6000`), about one full pass a
second on a Pi 4 with 500 kHz bins. Every HackRF has a few spurs of its own (carriers it makes
itself, some very strong); find them once with the antenna unscrewed — `find_spurs.py` prints a
ready `--hackrf-mask 4770:4805,3215:3240` — and masked ranges feed the floor but are never reported. Every bin that rises 18 dB over its own rolling floor is
labelled from the US frequency allocation table. **Energy only:** a sweep shows that something is
on the air, never what it says, so every label is *Possible*, nothing is demodulated, and no radio
IDs are decoded. With a [local FCC pack](#local-fcc-license-pack--who-owns-that-carrier) loaded, a
licensed frequency gets the licensee's name instead.

| Band | Label | Category |
|---|---|---|
| 4200–4400 MHz | Radio altimeter: aircraft flying low overhead (helicopter, plane on approach, large drone) | UNKNOWN |
| 118–137 MHz · 121.5 | Aircraft or airport radio · aviation emergency frequency (ELT / guard) | UNKNOWN |
| 225–400 MHz · 243.0 | Military / government UHF (military aviation, tactical, SATCOM) · military emergency frequency | UNKNOWN |
| 978 · 1030 · 1090 MHz | ADS-B UAT · secondary radar interrogation · aircraft transponder | UNKNOWN |
| 1435–1525 · 2200–2290 · 2360–2395 MHz | Flight-test / aeronautical / federal telemetry (incl. military UAV links) | UNKNOWN |
| 5645–5849 MHz | 5.8 GHz carrier (FPV video, or Wi-Fi ch 149+) — two passes in a row | DRONE |
| 5850–5925 MHz | **Burst:** connected-vehicle radio (C-V2X roadside unit or vehicle) · **steady:** FPV video on a high channel | VEHICLE / DRONE |
| 5030–5091 MHz | Drone command-link band (aviation UAS control) — two passes | DRONE |
| 1240–1300 MHz | 1.2 GHz video or telemetry link — two passes | DRONE |
| 2025–2110 MHz | News / broadcast video link (ENG trucks, news helicopters) — two passes | CAMERA |
| 4940–4990 MHz | 4.9 GHz public-safety link (camera / video backhaul, mesh) — two passes | NETWORK |
| 902–928 MHz | **Burst:** LoRa, telemetry, meters · **steady:** toll gantry or RFID / gate reader | IOT / TRAFFIC_SENSOR |
| 300–318 · 390 · 433 · 868 · 49 · 72 MHz | Key fobs, garage remotes, TPMS, ISM sensors, baby monitors, RC models | VEHICLE / IOT / DRONE |
| 600 / 700 / 800 / 850 MHz, AWS, PCS (1850–1920), AWS-4, WCS uplinks | Phone transmitting nearby (very often your own) | PHONE |
| 1610–1626.5 · 1626.5–1660.5 MHz | Satellite phone or tracker (Globalstar / Iridium) · Inmarsat terminal transmitting | PHONE |
| 462 / 467 MHz | Walkie-talkie nearby (FRS / GMRS) | UNKNOWN |
| 799–805 · 806–815 MHz | Radio keying up nearby (700 / 800 MHz public-safety mobile, repeater input) | UNKNOWN |
| 161.975 / 162.025 · 156–162 · 160–161.6 MHz | AIS ship transponder · marine VHF · railroad radio | UNKNOWN |
| 406.0–406.1 MHz | 406 MHz distress beacon (EPIRB / PLB / ELT) | UNKNOWN |
| 144.39 · amateur bands | APRS beacon · 6 m, 2 m, 1.25 m, 70 cm, 23 cm amateur | UNKNOWN |
| Other VHF / UHF land mobile, federal VHF / UHF, 1780–1850, 4.4–4.94 GHz | Two-way radio by band · federal / military | UNKNOWN |
| 2.9–3.1 · 3.1–3.45 GHz | Ship radar · military radar (S-band) | UNKNOWN |
| 1559–1610 · 1164–1189 MHz | Possible GPS jammer (L1 or L5) — a wide rise on two passes; that band's floor rises slowly so a jammer riding with you stays visible | TOOL |
| 608–614 · 1390–1400 · 1427–1435 MHz | Hospital medical telemetry (WMTS) | IOT |

<details><summary><strong>Full band table</strong>, generated from <code>BANDS</code> in the bridge (<code>python3 companion/tools/band_table.py</code>)</summary>

<!-- bands:start (generated by companion/tools/band_table.py) -->
| Range | Reported as | Category | When |
|---|---|---|---|
| **Skipped outright** | | | |
| 2400–2500 MHz | 2.4 GHz Wi-Fi / BLE / microwave ovens |  | Not reported |
| 5150–5644 MHz | 5 GHz Wi-Fi (also airport weather radar 5600–5650) |  | Not reported |
| 5926–6000 MHz | Wi-Fi 6E |  | Not reported |
| 1215–1240 MHz | GPS L2 + long-range air-traffic radar bursts |  | Not reported |
| 1300–1390 MHz | long-range air-traffic and military radar |  | Not reported |
| 1400–1427 MHz | radio astronomy: protected, nothing should transmit |  | Not reported |
| 1–26.96 MHz | AM broadcast and HF: worldwide propagation, nothing nearby |  | Not reported |
| 27.41–30 MHz | HF (CB at 26.96–27.41 stays: a transmitter nearby) |  | Not reported |
| **Narrow, specific** | | | |
| 121.4–121.6 MHz | Aviation emergency frequency 121.5 MHz (ELT beacon or guard call) | Unclassified | Each burst over the noise floor |
| 242.9–243.1 MHz | Military aviation emergency frequency 243.0 MHz (beacon or guard call) | Unclassified | Each burst over the noise floor |
| 406–406.1 MHz | 406 MHz distress beacon (EPIRB / PLB / ELT) | Unclassified | Each burst over the noise floor |
| 161.95–162.05 MHz | AIS: ship or boat position transponder nearby | Unclassified | Each burst over the noise floor |
| 144.37–144.41 MHz | APRS 144.39 MHz: amateur position beacon | Unclassified | Each burst over the noise floor |
| 462.54–462.74 MHz | Walkie-talkie nearby (FRS / GMRS) | Unclassified | Each burst over the noise floor |
| 467.54–467.74 MHz | Walkie-talkie nearby (FRS / GMRS) | Unclassified | Each burst over the noise floor |
| 978–978.5 MHz | Aircraft ADS-B (978 MHz UAT): small plane nearby | Unclassified | Each burst over the noise floor |
| 1029.5–1030.5 MHz | Secondary radar interrogation (1030 MHz): airport or military radar nearby | Unclassified | Each burst over the noise floor |
| 1089.5–1090.5 MHz | Aircraft transponder (1090 MHz, Mode S / ADS-B) nearby | Unclassified | Each burst over the noise floor |
| 26.96–27.41 MHz | CB radio transmitting nearby (trucks, CB users) | Vehicle | Each burst over the noise floor |
| **Unlicensed Part 15 / ISM devices** | | | |
| 314–316 MHz | 315 MHz burst (TPMS, key fob) | Vehicle | Each burst over the noise floor |
| 299–319 MHz | Key fob or garage remote (300–318 MHz) | Vehicle | Each burst over the noise floor |
| 389.5–390.5 MHz | Garage remote (390 MHz) | Vehicle | Each burst over the noise floor |
| 433.05–434.79 MHz | 433 MHz ISM burst (remotes, sensors, TPMS) | IoT / sensor | Each burst over the noise floor |
| 902–928 MHz | 900 MHz ISM burst (LoRa, telemetry, meters) | IoT / sensor | Bursts as shown; a carrier still there after 3 passes becomes “Steady 900 MHz carrier: meter collector, LoRa gateway, cordless phone — or a toll / RFID reader on the road” |
| 863–870 MHz | 868 MHz ISM burst (EU LoRa, sensors) | IoT / sensor | Each burst over the noise floor |
| 49.8–49.9 MHz | 49 MHz baby monitor, toy or old cordless phone | IoT / sensor | Each burst over the noise floor |
| 72–76 MHz | 72 MHz steady carrier: radio-control model (RC aircraft), or hearing-assist / paging | Drone / video link | Only when it's on two passes in a row |
| **Video and drone links** | | | |
| 5645–5849 MHz | 5.8 GHz steady carrier: FPV video, or a busy Wi-Fi access point | Drone / video link | Only when it's on 6 passes in a row (Wi-Fi comes and goes; analog video doesn't) |
| 5850–5925 MHz | 5.9 GHz burst: connected-vehicle radio (C-V2X roadside unit or vehicle) | Vehicle | Bursts as shown; a carrier still there after 3 passes becomes “5.9 GHz steady carrier: FPV video on a high channel, or Wi-Fi ch 169–177” |
| 5030–5091 MHz | Drone command-link band (5030–5091 MHz, aviation UAS control) | Drone / video link | Only when it's on two passes in a row |
| 5091–5150 MHz | Airport surface network (AeroMACS) | Network | Each burst over the noise floor |
| 1240–1300 MHz | 1.2 GHz carrier: video or telemetry link (also ham 23 cm) | Drone / video link | Only when it's on two passes in a row |
| 2025–2110 MHz | News / broadcast video link (2 GHz: ENG trucks, news helicopters) | Camera | Only when it's on 6 passes in a row (Wi-Fi comes and goes; analog video doesn't) |
| 4940–4990 MHz | 4.9 GHz public-safety link (camera / video backhaul, mesh) | Network | Only when it's on two passes in a row |
| **Aircraft** | | | |
| 4200–4400 MHz | Radio altimeter: aircraft flying low overhead (helicopter, plane on approach, large drone) | Unclassified | Each burst over the noise floor |
| 118–137 MHz | Aircraft or airport radio (VHF air band) | Unclassified | Each burst over the noise floor |
| 108–118 MHz | Aviation navigation beacon (VOR / ILS) | Unclassified | Background: once a minute per band, never an alert |
| 960–1215 MHz | Aviation navigation (DME / TACAN beacons) | Unclassified | Background: once a minute per band, never an alert |
| 225–400 MHz | Military / government UHF: military aviation, tactical radio, SATCOM | Unclassified | Each burst over the noise floor |
| 1435–1525 MHz | Flight-test / aeronautical telemetry (L-band) | Unclassified | Each burst over the noise floor |
| 2360–2395 MHz | Flight-test / aeronautical telemetry (S-band) | Unclassified | Each burst over the noise floor |
| 2200–2290 MHz | Federal telemetry: space operations, flight test, military UAV links | Unclassified | Each burst over the noise floor |
| **Phones and satellite terminals transmitting (uplinks** | | | |
| 663–698 MHz | Phone transmitting nearby (600 MHz LTE uplink) | Phone | Each burst over the noise floor |
| 699–716 MHz | Phone transmitting nearby (700 MHz LTE uplink) | Phone | Each burst over the noise floor |
| 777–787 MHz | Phone transmitting nearby (700 MHz LTE uplink) | Phone | Each burst over the noise floor |
| 788–798 MHz | Phone or public-safety LTE (FirstNet) transmitting nearby | Phone | Each burst over the noise floor |
| 799–805 MHz | Radio keying up nearby (700 MHz public-safety mobile) | Unclassified | Each burst over the noise floor |
| 806–815 MHz | Radio keying up nearby (800 MHz repeater input) | Unclassified | Each burst over the noise floor |
| 815–824 MHz | Phone transmitting nearby (LTE band 26 uplink) | Phone | Each burst over the noise floor |
| 824–849 MHz | Phone transmitting nearby (850 MHz cellular uplink) | Phone | Each burst over the noise floor |
| 1710–1780 MHz | Phone transmitting nearby (AWS LTE uplink) | Phone | Each burst over the noise floor |
| 1850–1920 MHz | Phone transmitting nearby (PCS uplink) | Phone | Each burst over the noise floor |
| 2000–2020 MHz | Phone transmitting nearby (AWS-4 uplink) | Phone | Each burst over the noise floor |
| 2305–2315 MHz | Phone transmitting nearby (WCS uplink) | Phone | Each burst over the noise floor |
| 1610–1626.5 MHz | Satellite phone or tracker transmitting nearby (Globalstar / Iridium) | Phone | Each burst over the noise floor |
| 1626.5–1660.5 MHz | Satellite terminal transmitting nearby (Inmarsat: maritime, aviation) | Phone | Each burst over the noise floor |
| **Two-way radio, by band** | | | |
| 156–162.05 MHz | Marine VHF radio (boats, harbors) | Unclassified | Each burst over the noise floor |
| 160.2–161.6 MHz | Railroad radio | Unclassified | Each burst over the noise floor |
| 162.4–162.55 MHz | NOAA Weather Radio | Unclassified | Background: once a minute per band, never an alert |
| 162.05–174 MHz | Federal government VHF | Unclassified | Each burst over the noise floor |
| 138–144 MHz | Federal / military VHF | Unclassified | Each burst over the noise floor |
| 148–150.8 MHz | Federal / military VHF | Unclassified | Each burst over the noise floor |
| 150.8–174 MHz | VHF two-way radio (public safety, business) | Unclassified | Each burst over the noise floor |
| 144–148 MHz | Amateur radio (2 m) | Unclassified | Each burst over the noise floor |
| 219–225 MHz | Amateur radio (1.25 m) / telemetry | Unclassified | Each burst over the noise floor |
| 30–50 MHz | VHF low-band two-way radio | Unclassified | Each burst over the noise floor |
| 50–54 MHz | Amateur radio (6 m) | Unclassified | Each burst over the noise floor |
| 400–406 MHz | Weather balloon (radiosonde) or federal telemetry | Unclassified | Each burst over the noise floor |
| 406.1–420 MHz | Federal government UHF | Unclassified | Each burst over the noise floor |
| 420–450 MHz | Amateur radio (70 cm) / military radar | Unclassified | Each burst over the noise floor |
| 450–470 MHz | UHF two-way radio (public safety, business) | Unclassified | Each burst over the noise floor |
| 608–614 MHz | Hospital medical telemetry (WMTS) | IoT / sensor | Each burst over the noise floor |
| 769–775 MHz | 700 MHz public-safety radio (base / repeater) | Unclassified | Background: once a minute per band, never an alert |
| 896–902 MHz | 900 MHz business radio / private LTE | Unclassified | Each burst over the noise floor |
| 935–941 MHz | 900 MHz business radio / private LTE | Unclassified | Background: once a minute per band, never an alert |
| 1390–1400 MHz | Hospital medical telemetry (WMTS) | IoT / sensor | Each burst over the noise floor |
| 1427–1435 MHz | Hospital medical telemetry (WMTS) | IoT / sensor | Each burst over the noise floor |
| 1780–1850 MHz | Federal / military (1780–1850 MHz: tactical links, satellite control) | Unclassified | Each burst over the noise floor |
| 4400–4940 MHz | Federal / military microwave (4.4–4.94 GHz) | Unclassified | Each burst over the noise floor |
| **Radars** | | | |
| 2700–2900 MHz | Airport or weather radar (S-band) | Unclassified | Background: once a minute per band, never an alert |
| 2900–3100 MHz | Ship radar (S-band) | Unclassified | Each burst over the noise floor |
| 3100–3450 MHz | Military radar (S-band) | Unclassified | Each burst over the noise floor |
| **Background** | | | |
| 54–88 MHz | TV broadcast (VHF low) | Unclassified | Background: once a minute per band, never an alert |
| 88–108 MHz | FM broadcast | Unclassified | Background: once a minute per band, never an alert |
| 137–138 MHz | Weather / low-orbit satellite downlink | Unclassified | Background: once a minute per band, never an alert |
| 174–216 MHz | TV broadcast (VHF high) | Unclassified | Background: once a minute per band, never an alert |
| 470–608 MHz | TV broadcast (UHF) | Unclassified | Background: once a minute per band, never an alert |
| 614–652 MHz | Cell tower (600 MHz downlink) | Cell site | Background: once a minute per band, never an alert |
| 716–768 MHz | Cell tower (700 MHz downlink) | Cell site | Background: once a minute per band, never an alert |
| 851–869 MHz | 800 MHz tower output (regional, not nearby) | Unclassified | Background: once a minute per band, never an alert |
| 869–894 MHz | Cell tower (850 MHz downlink) | Cell site | Background: once a minute per band, never an alert |
| 929–932 MHz | Paging transmitter | Unclassified | Background: once a minute per band, never an alert |
| 941–960 MHz | Fixed point-to-point links / paging | Unclassified | Background: once a minute per band, never an alert |
| 1525–1559 MHz | Mobile satellite downlink (Inmarsat, Ligado) | Unclassified | Background: once a minute per band, never an alert |
| 1660.5–1710 MHz | Weather satellite / radiosonde downlink | Unclassified | Background: once a minute per band, never an alert |
| 1920–2000 MHz | Cell tower (PCS downlink) | Cell site | Background: once a minute per band, never an alert |
| 2110–2200 MHz | Cell tower (AWS downlink) | Cell site | Background: once a minute per band, never an alert |
| 2315–2345 MHz | Satellite radio (SiriusXM) and its street repeaters | Unclassified | Background: once a minute per band, never an alert |
| 2345–2360 MHz | Cell tower (WCS downlink) | Cell site | Background: once a minute per band, never an alert |
| 2496–2690 MHz | 5G (2.5 GHz band 41): tower or phone | Cell site | Background: once a minute per band, never an alert |
| 3450–3550 MHz | Cell tower (3.45 GHz 5G) | Cell site | Background: once a minute per band, never an alert |
| 3550–3700 MHz | CBRS: private LTE / 5G, fixed wireless | Network | Background: once a minute per band, never an alert |
| 3700–3980 MHz | Cell tower (C-band 5G) | Cell site | Background: once a minute per band, never an alert |
| 3980–4200 MHz | Satellite C-band downlink | Unclassified | Background: once a minute per band, never an alert |
<!-- bands:end -->

</details>

**Background**, at most once a minute per band (they're everywhere): AM / HF / FM / TV broadcast,
VOR / ILS / DME navigation beacons, NOAA Weather Radio, paging, every cell-tower downlink (600 MHz
through C-band, 2.5 GHz band 41, CBRS), satellite downlinks (Inmarsat, weather satellites,
SiriusXM) and airport / weather radar. **Skipped:** 2.4 GHz and 5 GHz Wi-Fi and Bluetooth, Wi-Fi 6E,
GPS L2 and long-range air-traffic radar (1215–1240, 1300–1390 MHz), and the radio-astronomy band
(1400–1427 MHz). Anything else is reported as "*NNN.N* MHz carrier".

**Precision.** Only a carrier's peak bin reports, placed by a parabola through the peak and its
neighbours: within about a quarter bin (446.075 reads `446.0748 ± 0.025` with 100 kHz bins; the app
shows it to the kHz). The radio's crystal error is on top: measure it once with a handheld on a known
frequency, `ppm = (known − read) / read × 1e6`, and set `--hackrf-ppm`; `rtl_test -p` gives the
RTL-SDR's, for `--rtl-ppm`.

**The first minute.** After a start (or a park change) the HackRF reports nothing for 60 s (8 s parked)
while the floor settles: its gains arrive late, so the first pass reads 30–40 dB low and everything,
GPS windows included, would look hot for minutes.

**Overload has a cause.** When bands rise together and one of them is a band where a transmitter
beside the receiver is the normal explanation (two-way radio, phone, key fob, ISM), that hit is kept
and the "4.7 GHz microwave link" and "S-band radar" that appeared with it are dropped as the
receiver's own products — even when they read stronger, which an overloaded HackRF will do. Several
fresh carriers in one band in one window (a 435–441 comb from one handheld) collapse to the
strongest, marked `smear`; a kept hit at 2×/3×/4× a stronger kept hit is dropped as its harmonic.

**Broadband bursts.** When four or more unrelated bands rise within 2.5 s, the HackRF is overloading:
a strong transmitter beside it (the phone, the Pi's own Wi-Fi) or a radar's main beam sweeping past. The
bridge keeps hits within 5 dB of the strongest (the likely cause) and anything 30 dB over its floor, drops
the rest, and sends one status line at most once a minute. Reports are held 2.5 s to judge this. Only bands
that *rose* in the last 10 s take part: a bucket hot for longer (a spur, a steady carrier) is established,
passes untouched and is not counted, so permanent spurs can't make every window look like overload. A 1 MHz
bucket hot for 3 min straight is always-on: background, once a minute. Radar hits are one entry per radar band.
Lower the gain with `--hackrf-lna 16` (and `--hackrf-vga`) if it happens often.

**Steady vs burst.** In 902–928 and 5850–5925 MHz the same band means two things, so the bridge
waits: a carrier still over the floor on three passes in a row gets the steady label (toll reader,
FPV video); one that comes and goes gets the burst label (LoRa, V2X), reported when it drops.

**What a sweep catches, and what it doesn't.** Each frequency is looked at for a few milliseconds
per pass. Continuous signals — video links, radio altimeters, toll readers, a keyed walkie-talkie —
show on every pass; short, rare bursts (a key fob, a tire sensor, a single V2X message) are mostly
missed, which is why an RTL-SDR stays parked on 315 / 433 / 915 MHz with `rtl_433`. The HackRF has
no front-end filter, so a very strong nearby tower can put a spur elsewhere in the sweep; the
rolling floor absorbs one that stays. Out of reach entirely: radar guns (10.5 / 24 / 35 GHz),
Starlink (above 10 GHz), and anything that would need decoding to tell apart — a sweep cannot tell
a fake cell tower from a real one, so the bridge never claims to.

**Parked for body cams & radios.** *More → Companion radio → Park for body cams & radios*
trades breadth for speed. An ESP32 keeps BLE on and parks Wi-Fi on channels 1 · 6 · 11 (each
revisited every 0.75 s instead of every 1 s while hopping, 1.5 s on a dual-band board), which is where body-cam and in-car-video hotspots
and the BLE advertisements of body cams and radio accessories are caught. A HackRF bridge stops the
full sweep and stays on **796–816 MHz** — 700 MHz public-safety mobile and 800 MHz repeater inputs,
where handhelds and car radios transmit — so a radio keying up nearby shows on the pass it happens
(milliseconds) rather than within a second. Energy only: it says a radio transmitted nearby, never
whose or what. Change the slice with `--hackrf-park-range 450:470` (for example, where your county's
radios are UHF). Everything else, drones and 5.8 GHz video included, goes quiet while parked.

**HackRF with a PortaPack.** A HackRF One fitted with a PortaPack running Mayhem boots into its own
menu, where it is a USB serial console rather than a HackRF, and `hackrf_sweep` finds nothing. The
bridge handles that: before each sweep, if no HackRF is on the bus but a PortaPack console is, it
sends Mayhem's `hackrf` console command and waits for the radio to come back as a HackRF — the same
as tapping *HackRF* on the screen. The console is found under `/dev/serial/by-id/`, or any `ttyACM`
from a Great Scott Gadgets device; pin it with `--portapack-port /dev/ttyACM0` if needed. It tries
at most once every 30 s, and the log says `PortaPack is in HackRF mode` when it worked.

A Pi with all three receivers: [diagrams/pi-hackrf-2sdr.svg](diagrams/pi-hackrf-2sdr.svg). Put them
on a **powered USB hub**; a Pi 4 cannot supply a HackRF and two RTL-SDRs on its own.

## Raspberry Pi: start at boot

To run the bridge headless whenever the car powers the Pi, install it as a service from `pi/`:

```
cd wavelens/companion/pi
sudo ./install-service.sh
```

It copies the bridge to `/usr/local/lib/wavelens`, installs `wavelens-bridge.service`, blacklists the
kernel TV driver that grabs RTL-SDR dongles, and starts it. Which radios it feeds is set in
`/etc/default/wavelens-bridge` — by default rtl_433 hopping 315 / 433.92 / 915 MHz; add
`--hackrf-sweep` or `--dump1090 …` to `WAVELENS_ARGS`. After editing,
`sudo systemctl restart wavelens-bridge`. Logs: `journalctl -u wavelens-bridge -f`.
Remove with `sudo ./install-service.sh --remove`. It waits for the Bluetooth adapter at boot and
restarts itself if a radio is unplugged.

### Two RTL-SDRs, older cards, and other things learned on real hardware

The full step-by-step guide, with every command, is on the website:
[wavelensapp.us/companion.html#pi-setup](https://wavelensapp.us/companion.html#pi-setup). The short version of what tends to trip people up:

- **Two dongles:** pin each by serial so they can't swap after a reboot. `rtl_test -t` lists serials
  (`No E4000 tuner found` and `PLL not locked` there are normal for R820T dongles). Decoder:
  `WAVELENS_RTL433="-d :SERIAL_A -f 433.92M -f 315M -H 15 -g 40"`; sweep:
  `WAVELENS_ARGS="--rtl-power 902M:928M:25k --rtl-power 1240M:1300M:100k --rtl-power 1559M:1610M:100k --rtl-power-device SERIAL_B --rtl-power-dwell 6"`
  — 900 MHz ISM / LoRa, 1.2 GHz video links, and the GPS band, where a strong signal is labelled a possible
  GPS jammer (that band's noise floor is kept from creeping up so a jammer riding with you stays visible).
  Several `--rtl-power` ranges take turns on one dongle (`--rtl-power-dwell`, default 15 s).
  Duplicate serials: `rtl_eeprom -d 1 -s 00000002`, then replug.
- **Whole range on two dongles:** `WAVELENS_RTL433=""` and
  `WAVELENS_ARGS="--rtl-power 24M:895M:250k@SERIAL_A --rtl-power 895M:1766M:250k@SERIAL_B"` — `@SERIAL` pins a range
  to a dongle and each dongle sweeps in parallel, a full pass of its half roughly every 14 s. Catches steady
  carriers; misses short bursts (fobs, TPMS, brief key-ups) and names nothing. Phone uplink bands are labelled as phones.
- **Antennas:** dongles sold for aircraft come with ~7 cm 1090/978 MHz antennas; use ~17 cm elements for 433 MHz.
  A control-channel hunt that finds nothing steady in the 800 band while a manual `rtl_power -f 851M:869M:12.5k`
  shows +30 dB lines is the antenna or the dongle assignment, not the band.
- **Which dongle listens:** the plain RTL2838 / R820T dongles reach 800 MHz fine on the stock driver. The
  **RTL-SDR Blog V4** (R828D) needs the rtl-sdr-blog driver (`github.com/rtlsdrblog/rtl-sdr-blog`); on the Pi OS
  `rtl-sdr` package it shows `[R82XX] PLL not locked!`, tunes wrong and `rtl_power` hangs. Until the driver is
  proven on your Pi, give the V4 the sensor job (`WAVELENS_RTL433="-d :SERIAL_V4 …"`) and a plain dongle the
  sweeps and listening (`--rtl-power …@SERIAL_PLAIN --listen-device SERIAL_PLAIN`), with `WAVELENS_AUTO=0`.
- **`rtl_433 … Could not find device with serial`** at start: that dongle isn't on the bus (`lsusb | grep 0bda`,
  `rtl_test -t`). The bridge carries on without sensors; fix the serial in `/etc/default/wavelens-bridge` or replug.
- **One program per dongle:** PiAware/dump1090 holds one. `sudo systemctl disable --now piaware dump1090-fa dump978-fa` frees them
  (serial 00000978 is usually dump978's; `usb_claim_interface error -6` means a dongle is held).
- **HackRF + PortaPack (Mayhem):** `lsusb` showing `1d50:6018` / `ttyACM0` instead of `1d50:6089` means it's in
  Mayhem's own mode; choose HackRF mode on the PortaPack screen. `Under-voltage detected!` in `dmesg` with three
  radios plugged in: use the 3 A supply or a powered hub.
- **FCC pack:** add `--fcc-pack` only once the file exists; a missing pack makes the service restart in a loop.
- **Raspbian Buster (old PiAware cards):** comment out dead third-party apt sources
  (`sudo sed -i 's|^deb .*flightaware.*|#&|' /etc/apt/sources.list /etc/apt/sources.list.d/*.list`); drop
  `--break-system-packages` from pip; build rtl_433 from source (`git clone https://github.com/merbanan/rtl_433`,
  `cmake`, `make`, `sudo make install`); don't run `apt autoremove` (it can remove `rtl-sdr`).
- **`dpkg: … files list file for package 'X' is missing final newline`:** `sudo mv /var/lib/dpkg/info/X.list ~/`,
  `sudo apt install --reinstall -y X`, `sudo dpkg --configure -a`, `sudo dpkg --audit`. Several damaged
  packages means the SD card is failing.
- **No Bluetooth (`bluetoothctl show` empty):** check for a `disable-bt` overlay in `/boot/config.txt`, that
  `bluez`, `pi-bluetooth` and `bluez-firmware` are installed, that `hciuart` and `bluetooth` are enabled, and
  `systemctl status hciuart` / `dmesg | grep -iE "hci|bluetooth|brcm"`.
- **Update:** `cd ~/wavelens && companion/pi/update.sh` — pulls, installs the bridge and `smartnet.py`, restarts the
  service and tails the journal with the sensor and spectrum lines filtered out (Ctrl-C to stop watching). If `git pull`
  says "Already up to date" but the journal shows old behaviour, the checkout has diverged:
  `git fetch origin && git reset --hard origin/main`, then `update.sh` again. The older way,
  `git pull && cd companion/pi && sudo ./install-service.sh`, still works (settings are kept). Without `core.fileMode false`, the `chmod +x` from setup counts as a local edit and blocks the pull
  (`git stash` clears it). `unrecognized arguments` in the log means the installed bridge is older than your settings:
  update, then rerun `install-service.sh`.

## A desktop client

`companion/desktop/wavelens_scanner.py` is the app's Scanner tab as a Windows / Mac / Linux window: the
frequency and talkgroup being heard, the ranked systems (double-click to tune one), the spectrum around the
channel (click to listen there), recent calls (double-click to hear only that talkgroup), the companion journal,
SCAN / STOP / HOLD / SKIP, the PUBLIC SAFETY / FIRE / EMS / OTHER filter and the hand-off time, with Listen audio
through the speakers. `pip install bleak sounddevice`, then `python wavelens_scanner.py`
(`--demo` shows the window with a scripted session and no radio). Needs tkinter — included with
python.org's installers; `apt install python3-tk` on Debian/Ubuntu.

`companion/desktop/wavelens_desktop.py` is the same protocol as a terminal client from a Windows, Mac or Linux computer:
`pip install bleak sounddevice`, run it, and it finds the nearest companion, prints hits, takes
`listen` / `follow` / `lockout` / `park` / `sq` at a prompt and plays Listen audio through the
computer's speakers (the IMA ADPCM decoder in it is the reference for the frame format above).
One central at a time: disconnect the phone first.

## More than one companion

The app holds a **main companion** (everything — listening, the scanner, spectrum, journal; the Pi) and, on
Android, up to four more (Wi-Fi / BLE sniffers: bare ESP32s, or a Pi). Pair another from More → Companion
radio → *Add a companion* → Find → *Pair*. Each extra one's `wifi` / `ble` / `rf` lines join the same pipeline,
tagged by `src`; it gets the same `mode` / `band` / `ch` / `park` commands as the main one; `listen`, `spec`,
`log` and audio are never sent to it. All reconnect on their own. A companion's own advertisement is never
adopted as another link.

**Up to five links on Android.** The app holds a main companion plus up to four more at once (Companion
screen → Add a companion), so a Pi and four Spotters can all be linked over Bluetooth for direction finding
when the Spotters aren't plugged into the Pi's USB ports. Each card says what the board is once it has said
hello: "Scanner (Raspberry Pi)", "Spotter (ESP32-S3)" or "Spotter, dual-band (ESP32-C5)". Four Spotters on the
Pi's USB need only the one link to the Pi (a powered hub is wise: see the power note below).

**The Pi is always the main one.** Each link remembers the caps from its last hello; whenever the second link
reports a better scanner (`trunk` > `listen` > `sweep`) than the main one — or the main slot is empty — the app
swaps the two pairings and reconnects. Pair them in any order; an ESP32 paired first ends up as the sniffer,
not driving the Scanner tab. The journal says `companion roles: … is now the main companion` when it happens.

### Spotters plugged into the Pi (USB)

Plug one or more Spotters into the Pi's USB ports and the bridge drives them over the cable (`spotters.py`):
it sends `{"c":"host"}` on the serial port, the board answers with `@`-prefixed protocol lines (firmware
2026.11.04.3 and later; the `@` tells them from boot text), takes commands from the cable and stops
advertising over Bluetooth. Their `wifi` / `ble` / `rf` lines reach the phone through the Pi's one Bluetooth
link, tagged `"u": "USB 1.2"` (the socket). No extra pairing, no extra Bluetooth load on the phone.

Jobs, by USB socket (kept in `/etc/wavelens/spotters.json`; change them on the phone's Companion screen or the
admin page's Spotter tab):

| Plugged in | Automatic jobs | With a Spotter also on the phone over Bluetooth |
|---|---|---|
| 1 | Wi-Fi + Bluetooth | Pi's: Wi-Fi ch 1, 6, 11 · phone's: Wi-Fi + Bluetooth, every channel |
| 2 | Bluetooth only · Wi-Fi ch 1, 6, 11 | same, plus phone's: Wi-Fi + Bluetooth, every channel |
| 3 | Bluetooth · Wi-Fi 1, 6 · Wi-Fi 11 | same, plus phone's: Wi-Fi + Bluetooth, every channel |
| 4 | Bluetooth · Wi-Fi 1 · 6 · 11 | same, plus phone's: Wi-Fi + Bluetooth, every channel |

Mixing works: one Spotter paired with the phone over Bluetooth and one plugged into the Pi is the common case —
the phone tells the Pi it holds one (`{"c":"peer","spotter":true}`); the Pi's parks on Wi-Fi 1, 6, 11 (a drive-past
camera heard within a beacon or two: about ¾ s per round instead of 3¼ s hopping all 13) and the phone's keeps
Wi-Fi + Bluetooth on every channel, so networks on 3, 9 or 13 and Bluetooth are still covered. Power: the Pi shares about 1.2 A across its USB ports (Pi 5 with the 5 A supply:
1.6 A); two RTL-SDRs plus two Spotters is about 1 A, more than that wants a powered hub. The admin page's
USB flasher asks the bridge to let go of the port (`/run/wavelens/spotter-pause`) while it flashes.
`--no-spotters` leaves USB boards alone. Tests: `python3 -m unittest companion/pi/tests/test_spotters.py`.

### Direction finding (cap `df`)

Each Spotter can be told which way its antenna faces: front, front-right, right, rear-right, rear, rear-left,
left or front-left. The setting is kept on the board (`{"c":"face"}`, firmware 2026.11.23.1) and reported in
its hello, so every app sees the same one. Set it from the phone's Companion screen (**Faces**), iOS Setup or the
desktop Find tab. Mount the Spotters at the car's edges. The car body shadowing the far side is what makes the
sides differ: omni antennas a few inches apart can't give a direction. Two Spotters give a side, four give
roughly a quadrant, and no app claims more than that.

- **Pi:** with two or more of its USB Spotters facing different ways, every hit it relays carries
  `"brg":{"deg":90,"agree":0.8,"n":2,"word":"right","sides":{"USB 1.1":-80,"USB 1.2":-55}}`. That is the
  power-weighted direction of the units that heard the device in the last 6 s. Faced units keep Bluetooth on
  beside their Wi-Fi channels (mode `both`), so a Bluetooth device has a level on every side.
- **Converge:** a Wi-Fi device is only heard by the units parked on its channel. For one worth pointing at,
  the app sends `{"c":"df","id":"b4:1e:52:12:34:56","ch":6}` and the Pi tunes every faced unit to that channel
  for 2 s (`{"c":"tune"}`). At most once per device every 6 s. A Spotter linked straight to a phone or computer
  is sent the `tune` itself.
- **Commands:** `{"c":"spotter","u":"USB 1.2","face":"front-left"}` sets a Pi-hosted unit's facing (`""` clears
  it). Each unit in the hello's `spotters` list carries `"face"`, `"df"` (its firmware can take a facing) and
  `"ghz5"`.
- **Phones and the desktop** also sum the readings they get themselves: the Pi's units (by `u`) plus a Spotter
  on the phone's or computer's own link. A Pi plus a Bluetooth Spotter on the phone count together.

### Who hears what

Nothing is handed off: every radio in the car listens, and their hits merge in the phone by address (strongest
signal wins, same device on Live and Alerts whichever radio heard it).

| | Phone | ESP32 (second companion) | Pi + RTL-SDR (main companion) |
|---|---|---|---|
| Body cams, cruiser routers, in-car video, doorbells (Wi-Fi / BLE) | yes — always, as before | yes — same frames, same signatures, same *Confirmed* / *Likely* rules | no (no Wi-Fi/BLE sniffing; its Bluetooth is the link to the phone) |
| Trackers, phones, wearables, drones (Remote ID) | yes | yes | no |
| Licensed radio: keying up, repeaters, trunked systems, the scanner | no | no | yes — the sweep, Listen, Follow, trunking, the FCC pack |
| Tyre-pressure and other 315/433/915 MHz sensors | no | no | with a third dongle (rtl_433) |
| Riding-with-you / following-you, second-pass gate (fixed vs moving) | the phone's GPS track decides, whichever radio heard the device | | |

What the ESP32 adds for body cams is **position and timing**, not a different detector: on the dash or roof with
a directional antenna it hears a camera before the phone in a pocket does; with *Park for body cams & radios*
it sits on Wi-Fi channels 1 · 6 · 11 with BLE on, so an advertisement is caught within a second instead of when
the phone's hop lands on that channel (Android sets the phone's scan schedule, and throttles it with the
screen off — the ESP32 never throttles).

## Pairing

1. Power the companion near the phone. It blinks twice, then advertises the Wavelens
   service as **Wavelens-XXXX** — XXXX is the end of its Bluetooth address, printed on
   the serial console at boot (`… advertising as Wavelens-3F2A (pair code 3F2A)`).
2. In the app: **More → Companion radio**. The screen starts looking on its own; tap
   **Find** to look again. No scan session is needed — it runs a short scan filtered to
   the Wavelens service, so the companion shows up within a second or two, strongest
   first, with its code.
3. Tap **Pair** on yours. It connects immediately; **Blink LED** flashes the board's LED
   (or the Pi's activity LED) so you know you picked the right box, and **Test link**
   shows the round-trip time.
4. That's it. From then on it connects whenever a scan runs or the screen opens, and
   after a drop it reconnects in the background (OS auto-connect with 3 s → 60 s
   backoff), so a companion powered by the car's accessory socket just comes back.
5. Pick where it listens: radio (Wi-Fi / BLE / both / other RF), Wi-Fi band, channels
   (hop or park). The choice is sent on every reconnect.

### Locking a Spotter (optional)

By default anyone in Bluetooth range can connect to a Spotter, read what it hears and send it
commands — including a firmware update. **Lock** it and it only talks to phones that have paired
with its 6-digit **passkey** (Bluetooth bonding with passkey entry, LE Secure Connections):

- The passkey is random, made on the board's first boot and kept in its flash. It is printed on the
  serial console at boot (`passkey 482913 — not locked`); ask for it again over USB with `{"c":"passkey"}`.
  The sticker of a Spotter bought from wavelensapp.us has the factory passkey, which holds only until
  the first unlock: every unlock makes a new one, and after that only the serial console has it until
  you lock again.
- Lock from the app (iPhone/iPad: **Setup → Lock this Spotter**). Over Bluetooth the lock needs a
  paired link: if the phone hasn't paired yet, the board refuses ("pair first") and the phone's pairing
  prompt asks for the current passkey; then lock again. The app shows the passkey once, the board
  restarts, and the phone carries on over its pairing. `{"c":"lock","v":true}` on the USB serial port
  locks without pairing (physical access). Each phone pairs once; up to three phones are remembered.
- Locked, an unpaired connection gets no data, and the stack refuses every command and firmware
  write until the link is encrypted and authenticated.
- **Unlock** (forgets every paired phone and makes a new passkey): from a paired phone; or
  `{"c":"unlock"}` on the USB serial port; or hold **BOOT** for 5 s while the board is running (the
  LED blinks and it restarts). Holding BOOT while powering on is the ESP32's download mode, not this.
- If a phone was forgotten on the board's side, iOS needs the old pairing removed too:
  *Settings → Bluetooth → Wavelens-XXXX → ⓘ → Forget This Device*.

Bonds need `-DCONFIG_BT_NIMBLE_NVS_PERSIST=1` (set in `platformio.ini`); an Arduino-IDE build
without it forgets paired phones at every power-up.

The link is Bluetooth only, on purpose: the app holds no INTERNET permission, and any
Wi-Fi socket — even to a box on the dash — would need one. **Not showing up?** on the
same screen covers the usual causes (held by another app, Bluetooth permission, error
133) and has a pair-by-address field.

## Line protocol

Transport: BLE GATT. The companion is the peripheral, the phone the central.

| | UUID | Direction | Properties |
|---|---|---|---|
| Service | `57617665-6c65-6e73-0100-000000000001` | | ("Wavelens" in hex) |
| TX | `57617665-6c65-6e73-0100-000000000002` | companion → phone | notify |
| RX | `57617665-6c65-6e73-0100-000000000003` | phone → companion | write, write-without-response |

Payload: UTF-8 JSON objects, **one per line, newline-terminated**. A notification may
carry part of a line or several lines; the phone reassembles on `\n`. The phone requests
an MTU of 247; assume 20-byte chunks if it fails.

### Companion → phone

```jsonc
{"t":"hello","fw":"wavelens-esp32 0.3","name":"Wavelens-3F2A","code":"3F2A","caps":["wifi","ble","rf"],
 "hw":{"radio":"SX1276","sa818u":"up","sa818v":null,"rx5808":false,"line":"SX1276 · SA818-U","missing":[]}}
{"t":"sec","lock":false,"paired":false,"id":"24DCC3A13F2A"}   // Spotter, right after every hello: lock state,
                                     // whether this link is paired, and the full Bluetooth address
// hw: what the companion found on its own bus at this connect, probed again on every hello (the phone
// pings every 15 s). The Pi bridge sends {"rtl":[{"serial":"00000978","role":"listen"},{"serial":"00001090",
// "role":"sensors"}],"hackrf":"ok"|"portapack"|"none","esp32":[...usb-serial boards...],"line":"2 RTL-SDR
// (00000978: listen, 00001090: sensors) · HackRF","missing":["RTL-SDR 00002000 (configured to listen) is
// not on the USB bus"]}. "missing" is also sent as a status and shown amber on the Companion screen;
// the journal gets a "bridge: hardware: …" line whenever the inventory changes.
{"t":"status","msg":"parked on 1 channel","band":"all","mode":"both","ch":6}

// Wi-Fi AP / hotspot (beacon or probe response). id = BSSID. ch or f (MHz); the phone derives the other.
{"t":"wifi","id":"b4:1e:52:12:34:56","n":"Flock-1a2b3c","r":-71,"ch":6,"src":"esp32","x":{"frame":"beacon"}}

// BLE advertisement. id = address; pub = public (not randomized) address.
// svc = service UUIDs (16-bit as 4 hex chars, or full 128-bit); mfg = {companyIdHex: payloadHex}
{"t":"ble","id":"c8:3f:26:aa:bb:cc","n":"Penguin-0123456789","r":-84,"pub":true,
 "svc":["fd44"],"mfg":{"09c8":"0102a1b2"},"src":"esp32"}

// Anything else: a decoded sub-GHz device, a 5.8 GHz carrier, an SDR hit.
// cat/conf are the companion's own guess (a Category name; POSSIBLE or LIKELY). The phone
// uses them only when its signature pack has no opinion, and never above Likely.
{"t":"rf","id":"Schrader/1a2b3c4d","n":"Schrader TPMS","f":315,"r":-62,
 "cat":"VEHICLE","conf":"LIKELY","src":"rtl433","x":{"pressure_kPa":"231"}}
```

Fields: `t` type (required) · `id` identifier (required; a MAC for wifi/ble) · `n` name or
SSID · `r` RSSI dBm (default −100) · `f` MHz · `ch` Wi-Fi channel · `pub` public address ·
`svc` · `mfg` · `cat`/`conf` hint · `src` which radio heard it (shown in the app as
"via …") · `x` free extras, copied into the device's detail view as-is.

Rate-limit per address on the companion (about one report per second per device is plenty).
The phone keeps RSSI history, so repeats are useful; floods are not.

```jsonc
{"t":"spec","src":"hackrf","lo":851.0,"hi":869.0,"n":184,"bin_hz":98039,"db0":-120.0,"step_db":0.5,"b":"<base64>"}
                                     // one byte per bin: dB = db0 + byte * step_db. src hackrf | rtlpower | esp32
{"t":"log","ts":1793469838,"l":"bridge: control-channel hunt: 800 MHz (sweep, 3 passes): 13 steady — …"}
```

### Phone → companion

```jsonc
{"c":"ping"}                         // reply with hello + status
{"c":"net","v":"status"}             // Pi bridge (cap "net"): this computer's Wi-Fi. Answers {"t":"net","ssid","ip",
                                     // "admin":8080} — the network it is on ("" = none), its LAN address, admin port
{"c":"net","v":"scan"}               // …the same plus "nets":[{"s":"name","sig":0-100,"sec":"WPA2"|"","on":bool}],
                                     // strongest first, one row per name, hidden ones left out, at most 12
{"c":"net","v":"join","ssid":"…","psk":"…","hidden":false,"backup":false}   // join it (psk "" = open). First a
                                     // {"t":"net","busy":"join","msg"} line, then within a minute {"t":"net",…,
                                     // "ok":bool,"msg"} in plain words. The password is never logged or sent back.
                                     // One request at a time. Off with WAVELENS_WIFI_SETUP=0. Pi 2026.12.4+:
                                     // scan / join / forget / reorder only in the first 15 min after start or
                                     // while off Wi-Fi (else ok:false and a plain-words msg); =always lifts it. "backup":true (cap
                                     // "netsaved") saves it below every other network, e.g. a phone hotspot; any
                                     // other join becomes the most preferred. This is the one command that may not
                                     // fit a write: the bridge joins pieces until the newline.
// Cap "netsaved" (Pi 2026.11.28.2+): every {"t":"net"} answer also carries "saved":[{"id":uuid,"s":"name","pri":n,
// "on":bool,"backup":bool}], most preferred first (a hotspot the Pi hosts itself is left out).
{"c":"net","v":"forget","id":"<uuid>"}            // forget a saved network; if the Pi is on it, it joins another
                                     // saved one in range. Answers with the list as it now stands, "ok" and "msg".
{"c":"net","v":"order","ids":["<uuid>",…],"backup":["<uuid>",…]}   // the whole saved list, most preferred first;
                                     // "backup" ones are joined only when none of "ids" is in range. While on a
                                     // backup the Pi looks for a preferred network every 60 s and moves back to it.
{"c":"blink","v":5}                  // identify: flash the LED for v seconds (1–30)
{"c":"name","v":"Dads-Truck"}        // rename: the name it advertises and reports in its hello, instead of
                                     // Wavelens-XXXX. 1–20 letters, digits, - or _; "" puts the default back.
                                     // Saved (flash on a Spotter, --name in /etc/default/wavelens-bridge on a
                                     // Pi), then it restarts and the phone reconnects. The pair code ("code" in
                                     // the hello) is the end of the Bluetooth address and never changes. Only
                                     // a companion whose hello caps list "rename" takes it.
{"c":"lock","v":true}                // Spotter: require pairing with the passkey (answers a sec line with the
                                     // passkey, then restarts). v false, from a paired phone: unlock + forget
                                     // every phone. Over USB only: {"c":"unlock"}, {"c":"passkey"}
{"c":"mode","v":"both"}              // wifi | ble | both | rf
{"c":"band","v":"2g"}                // 2g | 5g | all     (say so in a status if the hardware can't)
{"c":"ch","v":"hop"}                 // hop every channel of the band
{"c":"ch","v":[1,6,11]}              // or park on these
{"c":"face","v":"front-left"}        // Spotter (cap "df"): which way its antenna faces — front, front-right, right,
                                     // rear-right, rear, rear-left, left, front-left; "" or "off" clears it. Saved in
                                     // flash and sent back in the hello as "face"; off by default
{"c":"tune","ch":149,"ms":2000,"id":"b4:1e:52:12:34:56"}   // Spotter (cap "df"): a direction reading. Sniff
                                     // Wi-Fi on that one channel for ms (300–5000, default 2000) whatever the job,
                                     // then go back to it unaided. id (optional): the BSSID measured, reported every
                                     // 200 ms while tuned. Answers {"t":"tune","ok":true,"ch":149,"ms":2000} (or
                                     // "ok":false,"msg"), then {"t":"tune","done":true,"why":"time"|"cancel"|"update",
                                     // "ch":6}. {"c":"tune","v":false} ends it early. Bluetooth needs no tune
{"c":"park","v":"le"}                // body cams & radios preset (the app also sends mode/band/ch for it);
                                     // a HackRF bridge parks on 796–816 MHz. "off" = sweep everything again
{"c":"pos","lat":27.9,"lon":-82.8}   // opt-in only: the phone's fix, every 10 s, so the companion can rank
                                     // licensed sites by distance. lat null = sharing turned off; forget it.
{"c":"listen","mhz":446.075,"mode":"auto","tol":0.025}   // SDR bridge: demodulate and stream audio. mode: auto
                                     // (detect DMR/P25, else narrow FM) | fm | am | wbfm | dmr | p25 | nxdn | dstar
                                     // (digital needs dsd-fme — install-dsd.sh). tol: how far the sweep's placing
                                     // may be off (MHz); the bridge snaps to the likeliest channel within it;
{"c":"listen","v":"follow"}          // scanner: tune every fresh voice-band hit (air AM, VHF/UHF FM, CB), play it
{"c":"listen","v":"lockout","mhz":[460.6,462.5625]}   // the whole list of MHz Follow never tunes (±20 kHz);
{"c":"listen","v":"bandscan","mhz":[156.8,156.3],"mode":"fm","name":"Marine","sq":30,"ranges":[[156,163]]}
                                     // step through a band's channels (cap "bandscan"): a quiet one is left after
                                     // 1.8 s, a voice held until 3 s of silence, squelch at least 30. "ranges" (MHz)
                                     // keeps the sweep dongle to the band while the scan runs; a lockout drops those
                                     // channels, and locking out every channel ends the scan
{"c":"listen","v":"autosq","on":false}   // noise squelch on analog FM/AM (cap "autosq", on by default): static and
                                     // dead carriers are neither played nor count as heard, so a band scan moves on
{"c":"listen","v":"off"}             // until the squelch closes + 3 s or 30 s is up, then the newest waiting one
                                     // (an AUTO probe gets its 8 s undisturbed); a channel just played waits 60 s
                                     // before it's returned to. "sq": rtl_fm
                                     // squelch, changeable any time. Renew within 5 min or it stops itself.
{"c":"listen","v":"trunk","mhz":856.9625,"qpsk":true}   // follow a trunked system from this control channel
{"c":"listen","v":"trunk"}           // …or find the nearest system (hunt); see "Trunked systems" below
{"c":"listen","v":"trunkauto","on":true,"qpsk":false,"idle":5}   // may Follow take trunked systems by itself; QPSK
                                     // first?; "idle": seconds of silence before the scanner hands off (2–120, default 30;
                                     // the status echoes it as "idle")
{"c":"listen","v":"hold","on":true}      // stay on this trunked system (no idle rotation); "on":false releases
{"c":"listen","v":"skip"}                // leave this system now, go to the next strongest
{"c":"listen","v":"tglock","tg":1234}    // hear only this talkgroup (0 unlocks); "tgavoid" with "tgs":[...] mutes a list
{"c":"listen","v":"tgallow","tgs":[1234]}   // talkgroups always heard even when the category filter would mute them
{"c":"listen","v":"syslist","fav":["…"],"avoid":["…"]}   // the app's favourite and ignored systems (resent on every
                                     // connect); favourites rank first, an ignored system is never tuned (ignoring the
                                     // held one releases it). Status carries "sysfav", "sysavoid".
{"c":"listen","v":"radio","gain":0,"ppm":0}   // listening dongle gain (dB, 0 = auto, ≤50) and correction (±200 ppm),
                                     // applied to the current channel at once
{"c":"listen","v":"cats","cats":["police"]}   // category filter, from each talkgroup's tag in your talkgroup list:
                                     // police / fire / ems / other. Police only by default; [] hears everything;
                                     // a talkgroup the pack can't classify is always heard. Status carries
                                     // "cats", "hold", "tglock", "tgavoid", "system", "systems":[...], "tgs":[...].
{"c":"listen","v":"system","mhz":853.2}  // tune a ranked system by its control channel
{"c":"listen","v":"scanlist","mhz":[462.5625,155.655]}  // ESP32 analog scanner: the channels Follow steps through
{"c":"spec","on":true,"lo":851,"hi":869}   // stream the sweep's readings in this window as {"t":"spec"} frames
                                     // about once a second (≤200 bins, one byte each, 0.5 dB from -120 dB);
                                     // renew within 90 s. "on":false stops. Drawn by the Scanner / Spectrum tabs.
{"c":"spec","on":false}
{"c":"log","on":true}                // stream the bridge's own journal (its stderr: bridge lines, rtl_tcp,
                                     // dsd-fme, hackrf_sweep, smartnet) as {"t":"log","ts","l"} lines — the
                                     // last 100 first, then live; renew within 90 s. The Alerts tab shows it.
```

**Automatic radio plan.** `WAVELENS_AUTO=1` in `/etc/default/wavelens-bridge` (the default for new
installs) makes `run-bridge.sh` ask the bridge for a plan (`wavelens_bridge.py --plan`) at every start:
it counts the RTL-SDRs (`rtl_test -t`) and checks for a HackRF (`hackrf_info`) and assigns roles —
1 dongle: rtl_433 sensors; 2: the VHF/UHF/800 sweep on one and listening on the other, **no sensor decoder**
(the scanner needs both at once: the sweep is how the hunt and the rotation know what is on air while the
other dongle decodes — sharing one gave the hunt stale readings and `usb_claim_interface -6`; set
`WAVELENS_RTL433` to keep sensors and share instead); 3: + rtl_433 sensors on the third; 4: VHF and UHF sweeps on separate dongles; 5+: a 900 MHz / 1.2 GHz / GNSS sweep too; the
HackRF, when present, sweeps 1–6000 MHz. Dongles are addressed by serial when unique, else by index.
`WAVELENS_ARGS` then carries only the extras (mask, packs, name). Replug and restart to re-plan.

**Listening (SDR bridge, capability `listen`).** Listen, Follow, digital voice and trunk-tracking are in
the Play Store app (since 28 Oct). The bridge borrows an RTL-SDR — by default the first
`--rtl-power` dongle pinned with `@SERIAL`, or `--listen-device SERIAL` — pauses that sweep, runs
`rtl_fm` and sends audio on a third characteristic, `…0004` (notify): 8 kHz mono IMA ADPCM in 164-byte
frames — `seq` (u8), predictor (i16 LE), step index (u8), then 320 samples as 4-bit codes, high nibble
first — one frame per 40 ms, about 4 kB/s. Each frame carries its own start state, so a dropped frame
costs 40 ms and nothing after. `rtl_fm`'s squelch (`--listen-squelch`, default 30) keeps the link quiet
between transmissions. **Landing on the channel.** A sweep places a carrier to ±25 kHz (HackRF, 100 kHz bins) or ±3 kHz
(RTL-SDR), but radios sit on channel rasters, so the listen starts on the likeliest channel for the
reading (`snap_channel`: 12.5/6.25 kHz land mobile, 15/5 kHz on 2 m, 25 kHz air and marine, 10 kHz CB,
the FRS/GMRS list). Then it hones: on analog FM, rtl_fm's discriminator carries a DC level proportional
to the carrier's offset from the tuned frequency, measured over half a second of open squelch to ~100 Hz,
and the listen retunes to the channel that offset points at (the DC is removed before the audio goes
out). Later sweep readings of the same carrier refine it too. `--rtl-ppm` matters here: an uncorrected
dongle's crystal error (often 20–50 ppm, 10–20 kHz at 450 MHz) looks like a channel offset.

**Frequency list overlay.** `--rr-pack county.csv` (repeatable) loads a county frequency list
you supply as a CSV and names sweep hits from it: *Agency · Description (Alpha
Tag)*, on both sides of a repeater pair (the input side is "radio keying up nearby", LIKELY). Extras
carry `rr_agency`, `rr_description`, `rr_alpha`, `rr_mode`, `rr_tone`, `rr_tag`; `agency` is mapped
from the Tag column so the agency-type alerts work from it; `listen` says how to demodulate (FM, AM,
DMR, P25, NXDN) and the app's Listen uses it; trunked-site rows say so. Preferred over the FCC pack
where it has the frequency. Several lists layer: give them most local first (county, statewide, nationwide); a statewide export's County column ranks the `--rr-county` counties and "Statewide" rows ahead of other counties'. The exports are the user's own files on the Pi; nothing from them is shipped.

Two more kinds of list load with the same flag, recognised by their header:
- **Trunked sites** (`System, SID, Counties, Site Dec, Site Hex, Description, County Name, Lat, Lon, Range,
  Frequencies`): one row per site, its frequencies in the trailing cells with `c` on control channels. The
  middle columns differ by system type (P25 rows add RFSS and NAC), so each row is read from its end. The
  system type comes from the system name — "(EDACS)", "(P25)", "Capacity Plus", "Connect Plus", "(DMR)",
  "(NXDN)"; LTR / Type II sites are skipped (dsd-fme cannot follow them); a name without a type is tried as
  P25 and DMR. These give trunk lock-on its control channels, the site's coordinates and coverage, and the
  EDACS / DMR channel map in the list's own LCN order. Every listed channel also names sweep hits.
- **Talkgroups** (`System, SID, Counties, Decimal, Hex, Alpha Tag, Mode, Description, Tag, Category`): a
  followed call reads "TG 1308 · CPD Info (Law Talk) · encrypted" instead of "TG 1308" — the system being
  followed is preferred when several share a number. Mode `DE` / `TE` marks it encrypted (shown, never
  tuned). Talkgroups only; there are no radio IDs in it, and none are read from the air.

Ranking for lock-on with a sites export: control channels the sweep has heard first; then sites whose
coverage (Range, miles) includes the phone's shared position; among those, public-safety systems before
utilities and businesses, P25 before DMR before EDACS; two candidates per site so several sites get a turn.

**It finds its own radios.** With no radio named on the command line the bridge plans from the USB bus at start — whatever the serials: the first RTL-SDR decodes sensors (the bridge runs `rtl_433` itself), the next sweeps and listens, a third listens on its own, a HackRF sweeps 1–6000 MHz — and keeps watching: a dongle plugged in later is taken up (it becomes the listening dongle if none is, else the sensor dongle), a HackRF plugged in starts sweeping, an unplugged listening dongle hands off to another one present. The journal says `bridge: auto: …` / `bridge: hotplug: …`, the phone gets a status, and the hardware line shows the result.

**Backpressure, never silence.** Everything bound for the phone goes through one outbox in three classes: audio frames first, on their 40 ms clock; then control (hello, status); then bulk — sweep hits, journal lines — which is queued without limit (20,000 lines) and sent one chunk per frame gap while a call plays and flat out between calls. A long journal line can never delay an audio frame (lines go out in ≤180-byte chunks with the audio clock checked after each), and nothing in bulk is dropped short of the cap, which is logged. Spectrum frames are replaced, not queued.

**It adapts to what is plugged in.** The config names dongles by serial, but the bridge fits that plan to the radios on the USB bus at every start: a sweep or listen dongle that is missing has its job moved to a dongle that is present (a free one, else it shares — listening borrows the sweep dongle, which is how a two-dongle setup works anyway); a HackRF that is configured but absent is simply not swept with — the control-channel hunt and Follow run on the RTL-SDR sweep, and the phone's spectrum reach shrinks to what the sweep covers (`"spec":[lo,hi]` in hello). A HackRF plugged in later is picked up; one that drops off the bus is waited for with one journal line, not a restart every 3 s. The journal says what was adapted (`bridge: adapting: …`) and the hello's `hw` says what is there now.

**Digital carriers on conventional channels.** A Follow hit in a land-mobile or amateur band is tuned in `auto` mode: dsd-fme's auto-detect (P25, DMR, YSF, D-STAR) first, and only if it reports no sync for 5 s after it starts demodulating does the bridge fall back to narrow FM. If the FM audio then turns out to be a digital carrier (broadband noise at a steady level for 2 s — a DMR or Fusion repeater that was idle during the first probe), the bridge hands the channel back to dsd-fme once, for 10 s. No sync the second time means a mode nobody here decodes (NXDN, dPMR, P25 data, telemetry): the readout says "digital carrier … nothing to hear", audio stays muted and Follow moves on.

**Trunked systems — the scanner.** The app's **Scanner** tab runs this: SCAN sends `follow`, and with
`trunkauto` on (the default) the bridge behaves like a trunking scanner.

1. **Hunt.** The control-channel hunt reads the running `rtl_power` sweep on the listening dongle (no
   second `rtl_power`; two processes on one RTL-SDR left it wedged). While a hunt waits, the sweep
   concentrates on the trunking bands (851–869 is added to the dongle's sweep automatically; 769–775,
   935–940, 450–470 and 150.8–174 if configured) in short passes; after three passes of a band, carriers
   that stayed 12 dB over the band in *every* reading are steady — a control channel never stops. If no
   sweep covers a band, `rtl_power` probes it as the last resort. The journal prints
   `control-channel hunt: 800 MHz (sweep, 3 passes): 13 steady — 856.9688 (+40 dB), …`.
2. **Rank.** Steady carriers are ranked by strength; the trunked-sites list names each one and
   fixes its decoder (P25 / DMR / EDACS / Motorola Type II; LTR is skipped). One entry per site — a busy
   system keeps several carriers up, and they are one system. `systems ranked: 856.9625 (+40 dB) Pinellas
   County (Countywide Simulcast); …` lists them. Only carriers `--trunk-min-db` (default 18) over the floor
   are candidates.
3. **Lock.** Each candidate gets `dsd-fme -ft -T` with each demodulator for `TRUNK_CC_WAIT_S` (18 s):
   C4FM first, or **CQPSK first** (`-mq`) when the phone's Simulcast switch is on or the site's
   row in your list says simulcast / Phase II — a simulcast (LSM) system syncs on C4FM but its voice
   comes out chopped. The first sync is the lock (`locked onto the control channel 856.9625 MHz (P25p1,
   QPSK)`) and is cached in `/var/lib/wavelens/control-channel.json` for next time; a P25 phase 2 sync is
   a voice channel, not a control channel, and is skipped. A candidate with no sync is not retried for
   10 minutes; a cached one that fails is forgotten.
4. **Follow calls.** dsd-fme decodes the grants and retunes the dongle (through `rtl_tcp`) to each voice
   channel and back. A call is recognised from the grant *and* from the voice frames that follow it
   (LDU1/LDU2, HDU), so a long conversation is never mistaken for silence. Status carries `call`:
   **talkgroup only** ("TG 1540 · PCSO A-3 (Law Dispatch)" with a talkgroups export) — the source radio's
   unit ID is never read, kept or shown. Encrypted calls (ALG ID other than 0x80/0x00) are shown as
   "· encrypted" and decode to silence; a system whose control channel issues only encryption commands
   with no clear call for 15 s is marked encrypted and skipped.
5. **Rotate.** No call for `--trunk-idle` seconds (default 30) → the next strongest system in the ranking,
   round-robin; a system is re-tried after the others. The ranking is redone with a fresh hunt after
   15 minutes. Conventional hits (a VHF/UHF carrier in a voice band) get their turn when the system is
   quiet and Follow returns to the system afterwards; low-band (30–54 MHz) hits are tuned only when the
   licence pack names them (a HackRF's own products live there).

Manual control still exists: `{"c":"listen","v":"trunk","mhz":856.9625}` names a control channel;
`{"c":"listen","v":"trunk"}` with no frequency runs the hunt once; `{"c":"listen","v":"trunkauto","on":false}`
makes Follow conventional-only; `"qpsk":true` on either is the Simulcast switch (changing it re-locks the
current system with the other demodulator). Automatic following takes **public-safety systems only** —
never military / federal, and never business, utility or transit systems (FleetTalk, hospitals, Duke
Energy), even ones a talkgroups export covers; a tap on one of those systems' channels still follows it
by hand. List matches for a frequency shared by several systems are ranked by distance from the
phone (the sites export's Lat/Lon, with the app's *Share position* on) and then by `--rr-county`, so a
Pinellas carrier is not labelled with an Indiana utility's site that shares the frequency; a site more
than 80 km away is never auto-followed or counted as heard.

**Decoders.** P25 phase 1/2 and DMR Tier III / Cap+ / Con+ through dsd-fme (`-ft`, with a channel map
for DMR); EDACS through dsd-fme (`-fE`, ProVoice, channel map from the sites export, LCN by ascending
frequency — the usual convention, not a guarantee); **Motorola Type II / SmartNet / SmartZone through
the bridge's own decoder** (`pi/smartnet.py`: `rtl_fm` discriminator audio → 3600-baud FSK bits →
preamble, 4×19 deinterleave, parity correction, 10-bit CRC → OSWs → grants; the same dongle plays each
grant's analog voice channel and returns; `--moto-band` 800 | 800r | 800s | 900 | obt:BASE:SPACING:OFFSET).
**APCO25 decoder for trunked P25**: provision.sh builds it by default (`WAVELENS_DIGITAL_VOICE=0` skips; `pi/install-apco25.sh` does it on its own)
from `companion/apco25` into `/opt/apco25`, and the bridge then follows trunked P25 with its CQPSK demodulator instead of dsd-fme
(much cleaner on simulcast); same call fields, holds, ignores and filters. If it can't start, that listen falls
back to dsd-fme; DMR, NXDN, EDACS and conventional digital always use dsd-fme. `WAVELENS_TRUNK_DECODER=auto|op25|dsd-fme`
in `/etc/default/wavelens-bridge` (default `auto`). Its IMBE vocoder is patented in some countries; provision.sh
prints the notice, and `install-apco25.sh` run on its own asks first. LTR has no control channel to follow. Unencrypted public-safety trunked traffic is lawful to receive in
the US; check state law for a receiver in a vehicle.

**Auto mode** (a plain Listen on a carrier) starts `dsd-fme -fa`; the sync it reports ("Sync: +DMR",
"+P25p1") names the protocol. If the carrier is on and no digital sync appears within 3 s, it is analog:
the listen restarts as narrow FM. A D-STAR or NXDN sync in the 700/800/900 MHz bands is a false sync on a
data channel and is ignored. A tap on a channel your frequency list knows as part of a trunked system
follows that system instead of probing the channel. Listen refuses bands with nothing to hear (cellular,
GNSS, ADS-B) on the phone side.

**Audio path.** `rtl_tcp` (`-b 32 -n 64`: bigger USB buffers) → dsd-fme → 8 kHz PCM over UDP on localhost
(stereo for `-ft` / `-fs` / `-fa`, the two TDMA slots mixed to mono; mono for `-f1` / `-fi` / `-fE`; the
channel count is fixed by the decoder flag) → IMA ADPCM, 164-byte frames of 320 samples → BLE. The sender
runs a 40 ms frame clock with a jitter buffer: playback over the link starts after 240 ms of frames are
queued, one frame per 40 ms after that, the oldest dropped past 1.2 s of lag, JSON lines slotted between
frames. The phone pre-fills five frames before starting its DAC, inserts 40 ms of silence for each frame
the sequence numbers show was lost, and asks Android for a high-priority BLE connection while listening.
While a digital decode runs — and for the rest of a Follow session that used one — the **HackRF sweep is
paused** (`--hackrf-keep-sweeping` to leave it on): its USB stream and the parsing of 60,000 bins a pass
cost dsd-fme audio frames. The HackRF sweep itself runs in a forked worker process on a core of its own.

**Keeping the dongle healthy.** The listening dongle is shared between the sweep and the listen. A
listen refused twice with `usb_claim_interface -6` terminates whatever holds the dongle (SIGTERM, then
SIGKILL); a dongle that opens but streams nothing for 20 s is **USB-reset** through sysfs
(`authorized` 0 → 1, the software equivalent of a replug; the journal says `usb reset of RTL-SDR … done`).
A sensor dongle that is missing at start (rtl_433 exits within 20 s) no longer restart-loops the service:
the scanner carries on without sensors, and the journal says so.

A `status` line carries `"listen": {"mhz","mode","asked","detected","call","sq","follow","lockout"}`
while on (`mhz` 0 while following with nothing tuned) and `"listen": "off"` when it ends. Follow skips
always-on and background hits and broadcast. Receive only.

Unknown commands are ignored. Every command may be answered with a `status` line.

## Categories the phone understands

`ALPR`, `ACOUSTIC`, `DRONE`, `TOOL`, `LE_GEAR`, `TRACKER`, `TRAFFIC_SENSOR`, `CAMERA`,
`VEHICLE`, `PHONE`, `WEARABLE`, `IOT`, `BEACON`, `NETWORK`, `CELL_SITE`, `UNKNOWN`.

## Area — set a postcode, get the local names

A Pi companion is told where it is used once, and fetches its own local data:

```
sudo wavelens-area set US 49749          # country and postcode, any country GeoNames has a table for
sudo wavelens-area set AU 2000 --radius-km 80
sudo wavelens-area set --country DE --lat 52.52 --lon 13.40
sudo wavelens-area status | refresh | clear
```

or the app's set-up step, or the admin page's **Area** tab, or `WAVELENS_COUNTRY` / `WAVELENS_POSTCODE` on the install one-liner
(the [setup page](https://pmcbrien.github.io/wavelens/pi/) fills them in). The area is one file,
`/etc/wavelens/area.json`: country, postcode, position, radius (50 km unless you say otherwise) and the
districts in range (in the US, the state and its counties).

**From the app.** A bridge that can be told its area lists `area` in its caps and reports it in every
hello: `"area": {"set": false, "busy": false}` or `{"set": true, "country": "US", "postcode": "49749",
"place": "Cheboygan, MI", "licences": 1357, "built": "2026-11-10", …}`. The app asks once after pairing
when it is not set ("Where will you use it?") and keeps an Area row on the Companion screen. It sends
`{"c":"area","v":"set","country":"US","postcode":"49749"}` or `{"c":"area","v":"set","country":"US",
"lat":45.43,"lon":-84.6}` (the position is kept to two decimals), `"v":"refresh"` or `"v":"clear"`. The
Pi runs the same tool, sends its progress as `{"t":"area","state":"working|done|failed","msg":"…"}`, and
restarts itself to load the result; the app reconnects as after an update. The phone downloads nothing:
the Pi has to be online for this step.

What it downloads comes from the public repo's `area` release, rebuilt weekly from public sources
(`tools/area_packs.py`, `.github/workflows/area-packs.yml`):

- **Postcode tables** for about a hundred countries (GeoNames, CC BY 4.0): the postcode becomes a position.
- **Licence packs** where a country publishes its licence database. Today that is the United States (FCC):
  the packs for the states in range are cut down to the counties in range and to licensed sites inside the
  radius, and written to `/var/lib/wavelens/area/fcc-local.json`. Elsewhere the area is still set, and
  carriers are named from the country's band table (`packs/<cc>.json`) until that country has a reader here.

The bridge reads `/var/lib/wavelens/area/` at start by itself: `fcc-local.json`, and any frequency
lists you put in `rr/` (trunked sites, talkgroups, county, statewide and nationwide frequency exports are
told apart by their headers and ordered most local first; the counties in range rank a statewide export).
Nothing is listed in `WAVELENS_ARGS`. `--fcc-pack` and `--rr-pack` still work and take precedence. A
companion with no area set loads no local data. Those lists are never downloaded or published by any
of this: they are the owner's own.

## Local FCC license pack — who owns that carrier

The area setting above does this for you. The tool below is what builds the packs, and still works by hand.

Everything a HackRF or RTL-SDR hears below about 1 GHz that is not an unlicensed ISM band is
on a frequency somebody holds an FCC license for, with a name, a call sign and usually a
site. [`tools/fcc_local_pack.py`](tools/fcc_local_pack.py) pulls those out of the FCC
Universal Licensing System bulk files for one area — a state and some counties, or a radius
around a point — into a small JSON pack. Hand it to the bridge with `--fcc-pack` and a sweep
hit at 453.21 MHz comes through as

```
Licensed: <County> Sheriff's Office · WQAB123 · public safety     (LE_GEAR · Likely)
```

with the licensee, call sign, service and place in the detail view, instead of "UHF carrier". Each
licensee also gets an **agency type** from its name and radio service — Fire / rescue, EMS / ambulance,
Hospital / medical, 911 / emergency management, Law enforcement, School / campus, Airport, Port / marine,
Transit / roads, Utility, Security company, Towing, Taxi, Delivery, Federal, Local government, else
Public safety or Business — and every licensed hit leads with it: `Fire / rescue: <County> Fire Rescue ·
WQAB123`, or `EMS / ambulance radio nearby · <licensee> · WQAB124` on a repeater input. Rebuild an older
pack to get agency types.

What a licence hit claims is kept to what the record supports, so it never raises a false alarm:
a repeater **input** (station class MO) is *Likely* a radio nearby; a base / repeater **output** is
heard for miles, so *Possible* and labelled "(regional)"; a **wide sweep bin** (HackRF, 500 kHz) with
several licensees in it names none — "Licensed radio nearby · N licensees in this 500 kHz (agency
types)", *Possible* — only the RTL-SDR's 12.5 kHz sweep names one; and a licence **never asserts a
device type** the app alerts on (body cam, camera, traffic sensor, drone, tool), even from an older
pack that stored one. Low-threat hints (vehicle, IoT) are kept for list colouring. Alerts are opt-in by
agency type (app: Companion radio → *Alert when one of these keys up nearby*), and only for repeater
inputs.
The category hint comes from the licensee's name and radio service (police / sheriff →
LE gear; DOT / transit → traffic sensor; towing / taxi → vehicle; utilities → IoT; everything
else unclassified but named). Decoded `rtl_433` hits with no known model get the same
treatment on their frequency.

```
mkdir uls && cd uls && curl -O https://data.fcc.gov/download/pub/uls/complete/l_LMpriv.zip && cd ..
./tools/fcc_local_pack.py --zip uls/l_LMpriv.zip --state FL --county Pinellas --county Hillsborough -o fcc-local.json
./pi/wavelens_bridge.py --hackrf-sweep --fcc-pack fcc-local.json
```

Rebuild the pack when you move; the bulk files are refreshed weekly. With **Share my
position with the companion** on in the app (off by default), the bridge ranks licensees
sharing a frequency by the distance to their nearest licensed site and reports that distance;
the position lives only in the bridge's memory.

Repeater inputs: most licensed systems are pairs — the tower transmits on one frequency, handhelds and
mobiles transmit up to it on another. The pack keeps each frequency's FCC station class, and a hit on a
mobile (`MO…`) frequency — or anywhere in 806–815 MHz (815–849 MHz is phone uplink and is labelled as a phone) — comes through as *Radio transmitting nearby ·
<licensee> repeater input*, because a handheld on an input is only audible from close by. Tower outputs
keep the plain *Licensed:* label.

Check your state's law before sweeping public-safety bands from a vehicle; some restrict it (Florida
s. 843.16, with an exemption for licensed amateur operators).

What this does and does not tell you: a licensed public-safety frequency carrying traffic
means that agency's radios are in range — a dispatcher, a cruiser, a repeater on a tower
ten miles off — not that one is watching you. Unlicensed bands (Wi-Fi, BLE, 433 / 915 MHz
ISM, 5.8 GHz video) have no license records; the app's own signature pack covers those.

## Range and warning time, simulated

[`tools/range_sim.py`](tools/range_sim.py) is a link-budget model — log-distance path loss,
stated antenna gains, receiver sensitivities, a radio-horizon cap — with every assumption
in the file so you can change the antenna or the speed and rerun it. These are **median
ranges with line of sight in the beam**, not measurements; reliable range (nine passes in
ten) is roughly half. The Rule hits table in the app is what replaces them with real numbers.

![Simulated detection range, phone vs companion radios](diagrams/range-sim.svg)

| Target | Receiver | Median range | Warning, you at 45 mph | at 70 mph | Oncoming, both at 70 |
|---|---|---|---|---|---|
| BLE beacon on a pole (battery pack, accessory radio) | phone | 58 m | 2.2 s | 1.1 s | 0.2 s |
| BLE beacon on a pole (battery pack, accessory radio) | esp32 | 405 m | 19 s | 12 s | 5.6 s |
| Wi-Fi hotspot / AP (body cam, setup network) | phone | 231 m | 11 s | 6.7 s | 3.0 s |
| Wi-Fi hotspot / AP (body cam, setup network) | esp32 | 1.9 km | 96 s | 61 s | 30 s |
| TPMS sensor / key fob, 315-433 MHz | rtlsdr | 337 m | 16 s | 10.0 s | 4.6 s |
| Remote / sensor / LoRa node, 433-915 MHz | rtlsdr | 1.3 km | 65 s | 41 s | 20 s |
| 5.8 GHz FPV video, 200 mW, drone in the air | rx5808 | 4.7 km | 232 s | 149 s | 74 s |
| 5.8 GHz FPV video, 200 mW (HackRF sweep) | hackrf | 1.1 km | 55 s | 35 s | 16 s |
| Licensed handheld, 5 W | rtlsdr | 10 km (horizon) | regional — not a warning | | |
| Licensed mobile, 25 W | rtlsdr | 11 km (horizon) | regional — not a warning | | |
| Licensed repeater on a tower, 100 W | rtlsdr | 37 km (horizon) | regional — not a warning | | |

Medians with line of sight in the beam; reliable range is roughly half. Riding with you or following you: unlimited — the closing speed is zero. A fixed site you have passed before: 10–15 s from a 300 m history geofence at any speed, with no radio needed (planned).

What the table says in one line: a companion with a directional antenna turns a fixed pole
from "alert as you pass it" into "alert a block or two ahead," and makes sub-GHz and
5.8 GHz audible at all. It does not rescue the oncoming-at-highway-speed case; nothing
that has to hear the device first can. Road mode (first-packet alerts) gives back the
seconds the app used to spend waiting for a second packet.

## What a companion does not fix

A directional antenna adds gain where it points and loses it everywhere else. It makes a
fixed pole audible from further out and a device riding with you audible all the time; it
does not keep an oncoming car at highway speed in range any longer. The companion makes the
app hear more and hear it sooner. It does not change the physics in
[Does it work?](https://wavelensapp.us/results.html).
