# Wavelens packs

Community-made packs for [Wavelens](https://wavelensapp.us). A pack is one JSON file with the settings for where you drive: units (km/h or mph), extra device rules, rules to switch off locally, and the band names a companion radio (Raspberry Pi bridge) uses.

The app ships one built-in pack (US settings) and uses it by default. Anyone can make a pack for their country and share the file; people choose which one they use.

## Using a pack

- **Phone:** put the `.json` file on the phone, then in Wavelens open **More → Signature packs → Import pack** and pick it. The app shows what the pack contains before anything changes. Switch back to *Built-in* on the same screen at any time. Wavelens never downloads anything itself.
- **Companion Pi:** copy the same file to `/etc/wavelens/packs/` and restart the bridge (`sudo systemctl restart wavelens-bridge`). The phone tells the bridge which pack is in use when it connects.

**Follow the laws where you drive.** Detecting some devices is an offence in some places (for example, radar and speed-camera detectors are banned in many countries and states). A pack must switch off rules for anything that is unlawful to detect where it applies, and say so in its `notes`. Packs that try to detect speed-measuring devices where that is prohibited are not accepted here.

## Making a pack

1. Copy `TEMPLATE.json` to `<cc>.json`, where `<cc>` is the two-letter ISO country code in lower case (`nz.json`).
2. Fill it in (format below). Start with `"status": "testing"`.
3. Check it: `python3 packs/validate.py nz.json --signatures path/to/signatures.json` (the `--signatures` part is optional; it checks that `disable_rules` names real rules). The app runs the same checks on import.
4. Open a pull request with the file and, in the description, where each band and identifier comes from.

### Format 1

```json
{
  "kind": "wavelens-country",
  "format": 1,
  "country": "NZ",
  "name": "New Zealand",
  "pack_version": 1,
  "pack_date": "2026-11-02",
  "status": "testing",
  "maintainers": ["your name or handle"],
  "summary": "One or two sentences shown before someone installs it.",
  "units": "metric",
  "scanner_idle": null,
  "rules": [],
  "disable_rules": [],
  "notes": ["Shown under the pack on the phone: what is different, what you checked about local law."],
  "legal": ["Required. What the law in this country says about receiving radio, scanners in vehicles and detectors. The app shows it before the Scanner's first use and on the packs screen."],
  "companion": {
    "drop_us_bands": true,
    "rtl433_args": "-f 433.92M -f 868M -H 30 -g 40",
    "bands": [
      {"lo": 476.4, "hi": 477.42, "name": "UHF CB radio nearby", "cat": "VEHICLE", "kind": ""}
    ]
  }
}
```

| Field | Meaning |
|---|---|
| `units` | `metric` (km/h, road mode from 25 km/h) or `imperial` |
| `scanner_idle` | `null`, or `[lo, hi]` MHz shown on the Scanner tab when nothing is tuned |
| `weather_mhz` | Optional. This country's continuous weather-radio channels in MHz, for the Scanner tab's Weather button. Leave it out where there is no such service |
| `rules` | Device rules in the same format as the app's signature pack. Add `"regions": ["NZ"]`. A `source` note (where the identifier comes from) is optional. OUI rules need `"publicAddr": true` and only 6-hex IEEE MA-L assignments; check the registrant really is that company |
| `disable_rules` | Ids of built-in rules to switch off in this pack (unlawful or meaningless there) |
| `companion.drop_us_bands` | Forget the band names that come from the US allocation table, so an unnamed frequency shows as a plain carrier, not a wrong US label |
| `companion.bands` | `lo`/`hi` in MHz, `name` shown on the phone, `cat` a device category, `kind` `""` (report), `persist`, `bg` (background, once a minute) or `video`; optional `steady` `{name, cat}` for a carrier that stays on. First match wins, before the built-in table |
| `companion.rtl433_args` | rtl_433 frequency flags for tyre sensors and remotes in that country |
| `companion.sweeps` | optional: the ranges a Raspberry Pi's RTL-SDRs sweep, `{"vhf": ["144M:174M:12.5k"], "uhf": ["403M:430M:12.5k"], "ism": [...]}` (24–1766 MHz). Left out: the United States ranges |
| `companion.cc_bands` | optional: where the scanner looks for trunked control channels, most likely band first, `[{"lo": 403, "hi": 430, "name": "400 MHz"}]` |
| `companion.follow_bands` | optional: the voice bands the scanner's Follow may tune, `[{"lo": 476.4, "hi": 477.42, "mode": "auto"}]` (`am` or `auto`). Leave out bands that are data only (key fobs, telemetry) |

Categories: ALPR, ACOUSTIC, DRONE, TOOL, LE_GEAR, TRACKER, TRAFFIC_SENSOR, CAMERA, FLEET, VEHICLE, PHONE, WEARABLE, IOT, BEACON, NETWORK, CELL_SITE, UNKNOWN.

### Good sources

- Bands: the country's national spectrum plan (the regulator's frequency allocation table), and mobile operators' published band plans.
- Identifiers: the IEEE OUI registry and Bluetooth SIG assigned numbers. Name or SSID patterns from field observation are fine with `"verified": false` and a note saying where they were seen.
- Everything is a hint. A vendor prefix means *this maker's hardware is nearby*, never a confirmed device.

## Codes packs (desktop app): radio codes that follow the department

The desktop app's Log tags a transmission by the codes said in it (`[CRASH]`, `[DOMESTIC]`). Ten-codes and signals mean different things in different departments, so a **codes pack** gives each department its own. It is a separate JSON file (`"kind": "wavelens-codes"`); `CODES-TEMPLATE.json` is one to copy.

- **Using one:** put the file in the `codes` folder next to the app's settings (Windows: `%APPDATA%\Wavelens\codes\`; Mac and Linux: `~/.config/Wavelens/codes/`) and start the app again.
- **`departments`:** each has a `name`, and `match`: words that pick it out of a talkgroup's or system's name (`"sheriff"`, `"city pd"`). A word found in the talkgroup's name counts before one found in the system's name, because many departments share one county system.
- **`ten`**, **`signal`**, **`code`:** the number and the tag it gets (`"10-50": "TRAFFIC STOP"`, `"34": "DOMESTIC"`). An empty tag means "known, and not worth a tag". `ten` also covers a department that says "X-fifty" for 10-50; `signal` is "Signal 34"; `code` is "Code 10".
- A transmission from a department in a pack is tagged from that department's codes only. One that matches no department gets the common ten-code meanings.
- Your own `10-NN = TAG` lines in the corrections file (Log tab → Corrections…) still come first.

Say in `notes` where each list comes from and when you checked it. Most published lists are old or unofficial.
