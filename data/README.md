# Mapped plate readers (alpr.csv.gz)

The list of license-plate-reader (ALPR) camera locations that ships inside Wavelens.

- **Source:** cameras tagged `surveillance:type=ALPR` or `ANPR` (nodes, and ways or areas at their centre), plus surveillance nodes made by Flock that are tagged only as a generic camera or with no type, fetched at each app build. One row per position.
- **Licence:** © OpenStreetMap contributors. Available under the [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/). This file is an adapted database and is offered under the same licence.
- **Format:** gzip CSV — `lat,lon,brand,dir`. `brand` is a short maker name derived from the `manufacturer`/`brand`/`operator` tags (empty when unknown); `dir` is the mapped facing in degrees, or −1. No source identifiers are included.
- **Caveat:** these are volunteer reports, not an official inventory.
# Speed and red-light cameras (speedcams.csv.gz)

The list of fixed, average-speed and red-light camera locations in the United Kingdom, the United States and Australia that ships inside Wavelens.

- **Source:** OpenStreetMap nodes tagged `highway=speed_camera` or `enforcement=traffic_signals`, and the `device` members of `type=enforcement` relations with `enforcement=maxspeed`, `average_speed` or `traffic_signals`, inside the United Kingdom, the United States and Australia, fetched at each app build.
- **Second source, New South Wales only:** Transport for NSW's "NSW Speed Cameras" open dataset (fixed and red-light speed camera points). A point is added only where OpenStreetMap has no camera within 75 m. When the portal cannot be read at build time, the file holds OpenStreetMap rows alone.
- **Licence:** OpenStreetMap rows © OpenStreetMap contributors, available under the [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/); this file is an adapted database and is offered under the same licence. New South Wales points © State of New South Wales (Transport for NSW), Creative Commons Attribution as stated on [the dataset page](https://opendata.transport.nsw.gov.au/data/dataset/nsw-speed-cameras), unchanged apart from rounding.
- **Format:** gzip CSV — `lat,lon,kind,limit,dir`. `kind` is `F` (fixed speed), `A` (average speed) or `R` (red light); `limit` is the enforced limit in the road's own unit — mph in the UK and the US, km/h in Australia (0 when not mapped, always 0 for red light); `dir` is the mapped facing in degrees, or −1. No source identifiers are included.
- **Caveat:** mostly volunteer reports, not an official list; mobile enforcement is not included. In Australia most intersection cameras enforce both the red light and the limit and are listed as `F`.
