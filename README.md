# 🦷 BrushLog

**BrushLog** is a Python tool that connects to Oral-B electric toothbrushes over Bluetooth Low Energy (BLE), records every brushing session automatically, downloads the history stored on the brush, and lets you explore it through an interactive web dashboard.

No app, no cloud account, no pairing required.

---

## Features

- **Passive monitoring** — listens for BLE advertisements in the background; records session start/end, mode, pressure events, and sectors cleaned for any number of brushes simultaneously
- **On-device history download** — connects directly via GATT and pulls up to 30 past sessions stored in the toothbrush's flash memory
- **Interactive dashboard** — Plotly/Dash web UI with a grouped bar chart (one bar per session, grouped by day), hover tooltips, a 2-minute target line, red ✕ markers for days with no brushing, and filters by device and date range
- **Statistics & charts** — generates duration trends, sessions-per-day, pressure distribution, and mode usage charts as PNG files
- **Multi-device** — tracks any number of Oral-B brushes at once, each identified by Bluetooth MAC address
- **Local-first** — all data stays on your machine in a SQLite database at `~/.brushlog/brushing.db`

---

## Requirements

- Python 3.11+
- Windows, macOS, or Linux with Bluetooth LE support
- An Oral-B electric toothbrush (tested on Genius D701; should work with any BLE-enabled Oral-B)

---

## Installation

```bash
git clone https://github.com/your-username/brushlog.git
cd brushlog
python -m venv .venv

# Windows
.\.venv\Scripts\activate

# macOS / Linux
source .venv/bin/activate

pip install -e .
```

---

## Usage

### Monitor in real time

Passively listens for BLE advertisements. Turn your toothbrush on and it will be detected automatically.

```bash
python -m brushlog monitor
```

Stop with **Ctrl+C**. Sessions are saved to the database automatically.

---

### Download history from the brush

Connects directly to the toothbrush and pulls all sessions stored on the device (up to 30).

```bash
# Auto-detect all nearby Oral-B brushes
python -m brushlog download

# Target a specific brush by address
python -m brushlog download --device AA:BB:CC:DD:EE:FF

# Control how long to scan (default: 10 s)
python -m brushlog download --scan-time 15
```

The brush must be powered on and within BLE range. Sessions already in the database are skipped.

---

### Open the dashboard

Starts a local web server and opens the browser automatically.

```bash
python -m brushlog dashboard
```

Navigate to **http://127.0.0.1:8050/** if the browser doesn't open. Press **Ctrl+C** to stop.

**Dashboard features:**
- Grouped bar chart — multiple sessions on the same day appear side-by-side
- Hover over any bar to see duration (`MM:SS`), device, mode, time of day, and source
- Dashed red line at the 2-minute recommended brushing duration
- Red ✕ markers on days with no brushing recorded
- Real calendar spacing — gaps are visible, missing days are not skipped
- Filter by device and date range

---

### View history in the terminal

```bash
python -m brushlog history
python -m brushlog history --limit 50
python -m brushlog history --device AA:BB:CC:DD:EE:FF
```

---

### Generate statistics and charts

```bash
python -m brushlog analyze
python -m brushlog analyze --days 14
python -m brushlog analyze --device AA:BB:CC:DD:EE:FF
```

Charts are saved to `~/.brushlog/charts/`:
- `duration_over_time.png`
- `sessions_per_day.png`
- `pressure_distribution.png`
- `mode_usage.png`

---

### List known devices

```bash
python -m brushlog list-devices
```

---

## Data storage

| Location | Content |
|---|---|
| `~/.brushlog/brushing.db` | SQLite database — all sessions, events, devices |
| `~/.brushlog/charts/` | PNG chart images from the `analyze` command |

Sessions from passive monitoring are stored with `source = 'live'`; sessions pulled from the device are stored with `source = 'download'`. Duplicates are detected by device + start timestamp and skipped automatically.

---

## Implementation details

### Project structure

```
src/brushlog/
├── __main__.py     CLI entry point (Click)
├── protocol.py     BLE protocol constants, advertisement parser
├── scanner.py      Passive BLE scanner (BleakScanner)
├── downloader.py   Active GATT history download
├── session.py      Per-device session state machine
├── database.py     SQLite persistence layer
├── analyzer.py     Statistics + matplotlib charts
├── dashboard.py    Plotly/Dash web dashboard
└── ui.py           Rich live display for the monitor command
```

### BLE protocol

Oral-B brushes broadcast manufacturer-specific BLE advertisements with manufacturer ID `0x00DC`. The 9–11 byte payload encodes:

| Byte(s) | Field |
|---|---|
| 0 | Protocol version (1–4) |
| 1 | Model ID |
| 3 | State (idle / brushing / charging / …) |
| 4 | Pressure (normal / high) |
| 5–6 | Brush timer (minutes, seconds) |
| 7 | Brushing mode (daily clean, sensitive, whitening, …) |
| 8 | Current sector (1–8) |
| 9–10 | Sector timer / total sectors (protocol v2+) |

On-device session history is read over GATT by writing a slot index to the **Control characteristic** (`a0f0ff06-…`) and reading back a 16-byte record from the **Session Info characteristic** (`a0f0ff07-…`). Each record contains start timestamp, duration, mode, pressure events, and sectors cleaned. The timestamp is seconds since 2000-01-01 (not Unix epoch).

Protocol v1 stores up to 20 sessions; v2/3/4 store up to 30.

### Stack

| Layer | Library |
|---|---|
| BLE scanning & GATT | [bleak](https://github.com/hbldh/bleak) ≥ 0.22 |
| CLI | [Click](https://click.palletsprojects.com/) ≥ 8.1 |
| Terminal display | [Rich](https://github.com/Textualize/rich) ≥ 13.7 |
| Web dashboard | [Dash](https://dash.plotly.com/) ≥ 2.17 + [Plotly](https://plotly.com/python/) |
| Charts (static) | [matplotlib](https://matplotlib.org/) ≥ 3.8 |
| Data wrangling | [pandas](https://pandas.pydata.org/) ≥ 2.1 |
| Database | SQLite (stdlib) |

### Database schema

```sql
devices  (id, address, name, model, first_seen, last_seen)
sessions (id, device_id, start_time, end_time, duration_seconds,
          mode, high_pressure_events, sectors_cleaned, source)
events   (id, session_id, timestamp, event_type, value, brush_time_seconds)
```

The `events` table stores fine-grained in-session events (pressure spikes, sector changes, mode changes) captured during live monitoring.
