# Mapped plate readers (alpr.csv.gz)

The list of license-plate-reader (ALPR) camera locations that ships inside Wavelens.

- **Source:** cameras tagged `surveillance:type=ALPR` or `ANPR` (nodes, and ways or areas at their centre), plus surveillance nodes made by Flock that are tagged only as a generic camera or with no type, fetched at each app build. One row per position.
- **Licence:** © OpenStreetMap contributors. Available under the [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/). This file is an adapted database and is offered under the same licence.
- **Format:** gzip CSV — `lat,lon,brand,dir`. `brand` is a short maker name derived from the `manufacturer`/`brand`/`operator` tags (empty when unknown); `dir` is the mapped facing in degrees, or −1. No source identifiers are included.
- **Caveat:** these are volunteer reports, not an official inventory.
# Speed and red-light cameras (speedcams.csv.gz)

The list of fixed, average-speed and red-light camera locations in the United Kingdom and the United States that ships inside Wavelens.

- **Source:** OpenStreetMap nodes tagged `highway=speed_camera` or `enforcement=traffic_signals`, and the `device` members of `type=enforcement` relations with `enforcement=maxspeed`, `average_speed` or `traffic_signals`, inside the United Kingdom and the United States, fetched at each app build.
- **Licence:** © OpenStreetMap contributors. Available under the [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/). This file is an adapted database and is offered under the same licence.
- **Format:** gzip CSV — `lat,lon,kind,limit,dir`. `kind` is `F` (fixed speed), `A` (average speed) or `R` (red light); `limit` is the enforced limit in mph (0 when not mapped, always 0 for red light); `dir` is the mapped facing in degrees, or −1. No source identifiers are included.
- **Caveat:** volunteer reports, not an official list; mobile enforcement is not included.
