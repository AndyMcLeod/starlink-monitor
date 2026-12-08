# Starlink Dish Monitor

A standalone Python GUI dashboard for monitoring a Starlink dish in real time.
It connects directly to the dish's **local gRPC API** — no Starlink app, SpaceX
login, or internet account required. Dish data stays on your LAN; the only internet
lookups are public ones (see the Disclaimer).

![Main window](docs/screenshot-main.png)

The detail window adds the dish's own obstruction map, its outage list, pointing
guidance, update and self-test status, service and settings, and an optional
"likely satellite" estimate. (Screenshots: a Starlink Mini on firmware
2026.11.18, December 2026; the dish ID, router ID, coordinates and IP are masked.)

![Detail window](docs/screenshot-detail.png)

---

## Features

**Main window**
- Live metric cards with sparklines: ping latency, packet loss, download, upload,
  obstruction %
- Throughput history chart (download + upload overlaid, 20-minute window)
  with a **100-sample moving-boxcar mean** for each stream
- **Status panel:** currently-obstructed + obstruction fraction, **signal quality**
  (the dish's 0–100% figure + whether it is above the noise floor), **active alerts**,
  boresight azimuth/elevation (0–360°), **pointing** (how far the panel is from the
  direction the dish wants), **power draw** (watts), GPS fix (valid + sat count),
  Ethernet speed, uptime, firmware
- **Alerts** gathers everything the dish flags: its alert bits (thermal throttle,
  water detected, slow Ethernet, heating, ...), an outage in progress and its cause,
  a service disablement (no active account, roam restricted, ...), download/upload
  rate limits, persistently low signal, moving fast, stow. Blue = informational
  (heating, power-save idle, install pending), yellow = warning, red = serious
  (thermal shutdown, water, stuck motors, no Ethernet link, outage, disablement).
- **Location panel** (two columns):
  - *Ground (IP)* — approximate ground-station/PoP location from public IP geolocation
  - *Dish (GPS)* — live dish position from an NMEA GPS receiver or manually-set coordinates
  - Haversine distance between dish and ground station
  - COM-port selector (auto-detect, remembers last port) and Connect / Set-Manual controls
  - **Live 5-line NMEA feed** — the raw serial sentences, auto-scrolling
- Every displayed value is selectable and copyable (Ctrl+C)
- Window text scales with window size; resize freely. Both windows open sized and
  placed to fit above the taskbar, shrinking on a small screen

**Detail window**
- **Satellite sky map** — a top-down, dish-centered map (coastlines + state/country
  borders + lat/lon grid) that plots every Starlink satellite's sub-point, moving
  in real time as they're re-propagated each poll. The likely satellite is
  highlighted with a line to the dish and its boresight offset. Fixed scale
  (~450 km left/right) with a 200 km reference ring, a boresight bearing line, and
  a north indicator. (Borders come from a cached Natural Earth GeoJSON, refreshed
  every 30 days; falls back to a grid if offline.)
- **Obstruction map** — the dish's own map (`dish_get_obstruction_map`, refreshed
  every minute): each sky cell a satellite has crossed, colored clear / reduced
  signal / blocked, with a count of cells observed and how many showed reduced
  signal. It is drawn as the dish sends it, **in the dish's frame**: the center (+)
  is the panel normal and the edge is 80° off-axis. The dish does not say which way
  the image's "up" points on the compass, and the live data could not yet pin it
  (four of the eight possible orientations fit the first 10 minutes), so no compass
  is drawn. On a boat this is the useful frame anyway: the mast and radar stay put
  relative to the panel as the hull turns. The map fills in as satellites pass and
  resets when the dish reboots.
- **Dish info** — hardware and firmware, the **live schema check** (see "How it
  works"), **software update** state (idle / fetching 86% / reboot required ·
  reboot ready ...), the **hardware self-test** result (passed, or the failing
  subsystems), uptime with boot count, cumulative session data usage, and **tilt
  from vertical as the dish measures it**
- **Extended info** — GPS fix + satellite count, country, **mount** (fixed panel or
  motorized), boresight and the dish's desired boresight, **pointing**: how far the
  panel is from the desired direction and, for a fixed panel, what to set — e.g.
  `18°: face 55° tilt 22°` means turn the panel to face azimuth 55° and tilt it 22°
  from vertical — attitude uncertainty, likely satellite, router
- **Service & settings** (read-only) — class of service and mobility class
  (e.g. consumer · mobile), metered or not and any rate limit, power draw and source
  (USB-C / battery when the dish reports one), battery charge, snow-melt mode, the
  dish's update-reboot hour, auto-off timers (no signal / loss of external power),
  and power-save schedule. The dashboard only reads these; it never changes the dish.
- **Recent outages** — every outage in the dish's history, newest first: local
  time, cause (booting, sky search, no downlink, obstructed, ...) and duration,
  with a total
- Ready-states indicator — each dish subsystem bring-up flag (CADY, SCP, L1/L2,
  XPHY, AAP, RF) with a status dot and a plain-language description. These flags
  are undocumented, and a Starlink Mini passes traffic with CADY off, so a flag that
  is off while the link is up shows gray "Off"; red "Down" only when the link is
  down too.
- **Likely satellite estimate** — *on by default* (toggle via the checkbox in the
  Satellite Sky Map panel). Downloads the public Starlink TLE catalog from CelesTrak,
  propagates every satellite with SGP4, and reports whichever currently sits
  closest to the dish's reported boresight, with the angular offset (Δ). Needs a
  dish GPS fix (or manual coordinates) plus the `sgp4` + `numpy` packages; if
  those are missing it just shows a hint and the rest of the app is unaffected.
  The estimate is **phase-locked to the dish's beam-handoff schedule**: Starlink
  re-selects the serving satellite on a fixed 15 s grid anchored at :12/:27/:42/:57
  past each minute and holds that choice for the whole window, so the estimator
  re-matches once per window on that same phase (not on a free-running timer) and
  shows a live "next handoff in N s" countdown to when the dish may switch. It is
  still a best-guess — several satellites can share a look-angle, and the dish
  never reveals the real satellite ID.
  **On a fixed panel (the Mini, the Gen3 Standard) treat it as a rough guess at
  best.** The boresight there is only the direction the panel faces; the beam is
  steered electronically, tens of degrees off it. The logs bear this out: the
  nearest satellite sat a median 7.5° (Aug 17) to 9.7° (Dec 7) from the boresight,
  not the ~1° an earlier version of this README claimed. On a fixed panel the panel
  label reads "Δ off panel normal (a guess)" and the match is not colored good/bad.

**Data logging**
- Every poll is appended to a CSV in `data/`, one file per UTC day
  (`data/starlink_YYYY-MM-DD.csv`), covering throughput, latency, loss,
  obstruction (fraction + currently-obstructed), pointing, tilt, signal vs noise
  floor, GPS fix, desired boresight, the likely-satellite match, and — since the
  December 2026 update — `signal_quality` (0–1), `power_w`, `pointing_err_deg`,
  `alerts` (semicolon-separated), `outage` (cause, when in one) and `sw_update`.
- A change of columns starts a new file for the day (`..._2.csv`), so one file
  never mixes layouts.
- **`tilt_deg` before the December 2026 update is 180° minus the real tilt** (e.g.
  157.9 for a panel tilted 22.1°): the old formula took the angle from the
  orientation quaternion to straight *down*. It is now the dish's own
  `tilt_angle_deg`. `boresight_az_deg` is logged raw, as the dish sends it
  (−180…180; the panels show 0–360).

---

## Quick start

1. **Connect to your dish.** Join the Starlink Wi-Fi or plug into the router so the
   dish gateway `192.168.100.1` is reachable. Verify with `ping 192.168.100.1`.
2. **Install Python 3.9+** (developed and tested with **Python 3.11 on Windows 11**;
   the GUI uses `tkinter`, which ships with the standard python.org installer).
3. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```
4. **(Optional) Plug in a USB GPS** receiver that emits NMEA 0183 at 9600 baud and
   note its COM port.
5. **Run it:**
   ```bash
   python starlink_dashboard.py
   ```
6. The main window and a detail window open together. Closing the detail window
   just hides it; closing the main window exits the app.

No `protoc` step is needed — the protobuf schema is embedded in the script and
compiled automatically on first run.

> **Moving to a new Windows machine (Python not installed)?** Follow
> [docs/INSTALL-Windows.md](docs/INSTALL-Windows.md) — it covers both running the
> packaged `.exe` (no Python) and setting up from source.

---

## Building a Windows executable

You can ship the dashboard as a standalone `.exe` that runs on a Windows 11 machine
with no Python install. `build_exe.py` wraps PyInstaller and handles the one wrinkle
of freezing this app: the embedded protobuf is normally compiled at first run by
invoking `python -m grpc_tools.protoc`, which a frozen exe cannot do. The build
pre-compiles the schema and bundles it; the app detects it is frozen and imports the
bundled modules instead (see the `FROZEN` branch of `ensure_proto_compiled`).

```bash
pip install pyinstaller
python build_exe.py            # -> dist/StarlinkMonitor.exe  (single windowed exe, ~38 MB)
python build_exe.py --console  # keep a console window for startup/debug output
python build_exe.py --onedir   # a folder build (faster launch; no per-run unpack)
```

Notes:
- **Writable files live next to the exe.** On first run the app creates `data/`
  (daily CSV logs, TLE + border caches, `crash.log`) and `location.json` in the
  same folder as `StarlinkMonitor.exe` — not in a temp dir. Put the exe somewhere
  writable (not `C:\Program Files`).
- **The windowed exe has no console.** Its startup messages and any error go to
  `data/console.log` and `data/crash.log`; read those first when something looks
  wrong.
- **Testing a fresh copy?** Copy `data/starlink_tle.txt` along with it. An empty
  `data/` downloads the satellite catalog from CelesTrak, which refuses a repeat
  download of the same data within about two hours (HTTP 403).
- **One-file vs one-dir.** The single `.exe` is simplest to hand off but unpacks to
  `%TEMP%` on every launch, which is slow from a memory card; `--onedir` (distribute
  the whole `dist/StarlinkMonitor/` folder, e.g. zipped) launches faster.
- Build with the **same Python** you run the app with, so the frozen build matches
  the tested environment. The optional `sgp4`/`numpy`/`Pillow` packages are bundled
  automatically when present, so the satellite sky map works in the exe.
- **The icon** (the exe file, both windows and the taskbar) is
  `assets/starlink_monitor.ico`, drawn by `python assets/make_icon.py` (needs
  Pillow; 16–256 px, each size drawn on its own). To change it, edit the drawing,
  re-run the script, then rebuild.

---

## Rebuilding the papers' Word files

`docs/` holds a [case study](docs/starlink-monitor-case-study.md) and a
[one-page summary](docs/starlink-monitor-summary.md) on how this tool was built. Each
`.md` is the source; the `.docx` beside it is built from it. After editing a `.md`:

```bash
pip install python-docx
python build_docs.py           # rebuilds both .docx in docs/
```

The build is deterministic: unchanged Markdown gives a byte-identical `.docx`, so git
shows a `.docx` as changed only when its text or figure changed. Don't edit a `.docx`
by hand; the next build overwrites it.

---

## Requirements

| Component | Notes |
|---|---|
| Python 3.9+ | `tkinter` included; tested on 3.11 |
| `grpcio`, `grpcio-tools` | gRPC client + runtime proto compilation |
| `grpcio-reflection` | the live schema check on connect (without it: version-string fallback) |
| `pyserial` | NMEA GPS over a serial COM port |
| `sgp4`, `numpy` *(optional)* | only for the "Likely satellite" TLE estimate |
| A Starlink dish | reachable at `192.168.100.1` over Ethernet or Wi-Fi |
| A USB GPS *(optional)* | any NMEA-0183 receiver as a serial COM port |

All of the above install via `pip install -r requirements.txt`.

---

## Configuration

Edit the constants at the top of `starlink_dashboard.py`:

| Constant | Default | Description |
|---|---|---|
| `DISH_HOST` | `192.168.100.1:9200` | Dish gRPC endpoint |
| `POLL_INTERVAL` | `2` | Status poll interval (seconds) |
| `HISTORY_LEN` | `600` | Sparkline buffer (600 pts × 2 s = 20 min) |
| `HIST_POINTS` | `600` | Throughput-history buffer (20 min) |
| `BOXCAR_N` | `100` | Sample window for the throughput moving mean |
| `HANDOFF_PERIOD` | `15` | Beam-handoff window length the estimator matches on |
| `HANDOFF_OFFSET` | `12` | Seconds past the minute the 15 s handoff grid is anchored to |
| `HISTORY_EVERY` | `10` | Seconds between `get_history` reads (power draw, outage list) |
| `MAP_EVERY` | `60` | Seconds between obstruction-map reads (~60 KB each) |
| `DIAG_EVERY` | `60` | Seconds between `get_diagnostics` reads (self-test) |
| `GPS_PORT` | `COM10` | Default serial port for the GPS receiver |
| `GPS_BAUD` | `9600` | GPS baud rate |

The selected GPS port and any manually-entered dish coordinates are saved to
`location.json` (gitignored) and restored on next launch. Telemetry logs in
`data/` are also gitignored.

---

## How it works (build notes)

- **Transport.** The dish exposes an unauthenticated gRPC service on port 9200
  (`192.168.100.1:9200`). The client calls `Device.Handle` with `get_status` every
  poll, `get_history` every 10 s, and `dish_get_obstruction_map` and
  `get_diagnostics` every minute. Each slower request is guarded on its own, so one
  failing never stalls the status poll; one the dish refuses (`PERMISSION_DENIED` /
  `UNIMPLEMENTED`) is not asked again until the next reconnect. **The dashboard
  only reads** — it never sends a request that changes the dish.
- **What this dish answers** (Starlink Mini `mini1_pez_proto1`, fw
  `2026.11.18.mr91617.1`, read-only requests): `get_device_info`, `get_status`,
  `get_history`, `dish_get_obstruction_map`, `dish_get_config`, `get_diagnostics`.
  Refused: `get_location` ("disabled due to policy"), `dish_get_context`,
  `dish_get_data`, `dish_get_emc`, `time`, `dish_get_rssi_scan_result`.
  Unimplemented: the router-side requests (`get_network_interfaces`,
  `get_radio_stats`, `get_ping`, ...) and the transceiver/GNSS/speedtest ones.
- **Schema.** The protobuf definitions live as a `PROTO_SRC` string inside
  `starlink_dashboard.py` and are compiled at runtime with `grpcio-tools` into a
  temp directory — so updating a field is a one-line edit, no build step.
- **The schema is taken from the dish's own gRPC server reflection** — now on
  firmware `2026.11.18.mr91617.1` (a Starlink Mini), first on `2026.08.10.cr84226`.
  The dish answers `grpc.reflection`, so the exact field numbers come straight from
  it. Only the subset the app uses is transcribed; names and numbers match the dish.
- **Live schema check.** On every (re)connect the app fetches the dish's schema by
  reflection and checks every field it reads — 146 of them on this firmware —
  walking from `Request`/`Response` through each message it uses: same number, same
  name, same wire type, same repeated-ness. Dish Info shows **"146 fields match
  dish"**, or **"N field(s) moved"** with a banner naming them. A firmware update
  reboots the dish, which forces a reconnect, so a new build is always checked.
  This replaces trusting the `KNOWN_FIRMWARE` string, which is now only the fallback
  when reflection is unavailable. (Proved against a deliberately broken copy of the
  proto: a moved number, a renamed field and a changed type were all named.)
- **Corrections in the December 2026 update** (Starlink Mini, fw 2026.11.18):
  - **Tilt was 180° minus the real tilt.** The old formula,
    `acos(w²−x²−y²+z²)` on `ned2dish_quaternion`, is the angle between the dish's
    +Z axis and NED *down*; but +Z is the panel normal and points *up* (verified:
    rotating +Z by the quaternion lands exactly on the reported boresight). The
    dish reports the tilt itself (`alignment_stats.tilt_angle_deg`), which the app
    now shows. August's logs read 159° / 176°; the panel was tilted 21° / 4°.
  - **Boresight azimuth comes back in −180…180** (e.g. −58° = 302°). The panels
    show 0–360.
  - **History arrays are ring buffers.** Sample *k* is at index *k* mod 900 and
    `current` counts samples since boot. The sparklines were seeded in index order,
    which scrambled them once the buffer wrapped (after 15 min of uptime) and
    included unwritten zeros after a reboot. `ring_ordered()` fixes both.
  - **Outage times are GPS-epoch nanoseconds** (the event log beside them is Unix
    time; the same boot outage reads exactly 18 s — the leap seconds — apart).
- **Corrections the first reflection dump revealed** (August; the old wire-decode had these
  wrong, and several panels were showing the wrong field):
  - `obstruction_stats` is field **1004**, not 1015 — and its real metric is
    **`fraction_obstructed`** (0–1), not a non-existent "event count". Field **1015
    is `gps_stats`**, which the app had been reading as obstruction.
  - The numeric **"SNR" was `alignment_stats.tilt_angle_deg`** (dish tilt), not
    signal-to-noise. Numeric SNR is deprecated on this firmware; the real signal
    health is the boolean **`is_snr_above_noise_floor`** (1018). The SNR card is now
    an **Obstruction %** metric, and the status panel shows the signal flag.
  - `pop_ping_drop_rate` is **1003** (the app read 1006, which does not exist).
  - `ready_states` bit numbers were **off by one** (cady is 1, not 2).
  - Field **1028 is `initialization_duration_seconds`**, not per-sector data — so
    the old "Per-Sector Map" card and the sky-map obstruction overlay were removed.
  - History field **1010 is `power_in`** (watts drawn by the dish; ~10–35 W on the
    Mini), not SNR. It now feeds the Power rows.
  - Boresight **1011/1012 are (azimuth, elevation)**. Reflection confirms it. (The
    claim made here then, that the boresight "sits ~1° from a real satellite", is
    not borne out by the logs — see the Likely satellite caveat above.)
- **GPS position** (lat/lon) needs the `get_location` request, which returns
  `PERMISSION_DENIED` unless enabled on the dish. GPS **fix status** (valid, sat
  count, filter convergence) is always available via `gps_stats`.
- **GPS.** NMEA sentences are read on a background thread; `$xxGGA` gives fix
  quality + satellite count, `$xxRMC` gives the A/V status, and `*GSV` provides the
  in-view count. A fix auto-populates the dish coordinates.
- **IP geolocation** (via `ip-api.com`) resolves to the Starlink ground
  station / PoP, not the dish's physical location — this is expected.
- **Firmware check.** The Dish Info firmware row is green when the live schema
  check passes, whatever the version. If a field moved it turns orange with a
  banner naming the fields — **the dashboard keeps running**. Only when the check
  could not run does it fall back to comparing the version with `KNOWN_FIRMWARE`.

## Updating for a new firmware

The live schema check does the old steps 1–2 for you on every connect: a firmware
bump that moves nothing needs no action at all. If the Schema row says
**"N field(s) moved"**:

1. **Read the banner** (and the console, which lists every moved field). Only the
   readings from those fields are suspect.
2. **Dump the dish's schema** by reflection (`grpc_reflection`,
   `file_containing_symbol="SpaceX.API.Device.Device"` plus its dependencies) and
   look up the moved fields. This is how `PROTO_SRC` was built. (Raw wire-decoding
   still works as a fallback if reflection is ever disabled.)
3. **Edit one place.** All field numbers live in the `PROTO_SRC` string near the
   top of `starlink_dashboard.py`. The proto is recompiled at runtime on next
   launch, so there is no build step (rebuild the exe if you use it).
4. **Relaunch:** the Schema row should read "N fields match dish". Bump
   `KNOWN_FIRMWARE` to the new build so the fallback matches too.

---

## Disclaimer

This tool reads only from your own dish on your local network; it never contacts
SpaceX servers and never changes the dish. Its only internet requests are public
lookups: IP geolocation (`ip-api.com`), the Starlink orbital elements (CelesTrak,
at most every 8 hours) and the Natural Earth borders (from GitHub, at most every 30
days). Field numbers come
from the dish's own reflection and are checked on every connect, but a firmware
update can still move them. Use at your own risk.
