"""
Oral-B BLE advertisement protocol constants and parser.

Protocol reference:
  https://github.com/Bluetooth-Devices/oralb-ble
  https://github.com/wise86-android/OralBlue_python/blob/master/Protocol.md

Oral-B toothbrushes broadcast BLE advertisements with manufacturer-specific data
under company ID 0x00DC (Braun GmbH). The payload is 9 or 11 bytes:

  Byte 0  – protocol version
  Byte 1  – model identifier
  Byte 2  – reserved
  Byte 3  – state  (2=idle, 3=running/brushing, 4=charging, …)
  Byte 4  – pressure flags
  Byte 5  – brush-time minutes
  Byte 6  – brush-time seconds
  Byte 7  – mode
  Byte 8  – sector code
  Byte 9  – sector timer        (only in 11-byte payload)
  Byte 10 – number of sectors   (only in 11-byte payload)

Active GATT connection gives access to battery level and confirmed pressure via
dedicated characteristics on service a0f0ff00-5047-4d53-8208-4f72616c2d42.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

# ── Manufacturer ID ─────────────────────────────────────────────────────────
ORALB_MANUFACTURER_ID: int = 0x00DC  # Braun GmbH

# ── GATT characteristic UUIDs ────────────────────────────────────────────────
CHARACTERISTIC_BATTERY       = "a0f0ff05-5047-4d53-8208-4f72616c2d42"
CHARACTERISTIC_PRESSURE      = "a0f0ff0b-5047-4d53-8208-4f72616c2d42"
CHARACTERISTIC_MODEL         = "a0f0ff02-5047-4d53-8208-4f72616c2d42"
CHARACTERISTIC_STATUS        = "a0f0ff04-5047-4d53-8208-4f72616c2d42"
CHARACTERISTIC_BRUSHTIME     = "a0f0ff08-5047-4d53-8208-4f72616c2d42"
CHARACTERISTIC_SECTOR        = "a0f0ff09-5047-4d53-8208-4f72616c2d42"
# Session history (active GATT connection required)
CHARACTERISTIC_CONTROL       = "a0f0ff21-5047-4d53-8208-4f72616c2d42"
CHARACTERISTIC_SESSION_INFO  = "a0f0ff29-5047-4d53-8208-4f72616c2d42"
CHARACTERISTIC_USER_ID       = "a0f0ff03-5047-4d53-8208-4f72616c2d42"
CHARACTERISTIC_CURRENT_TIME  = "a0f0ff22-5047-4d53-8208-4f72616c2d42"

# Epoch used by the toothbrush firmware (seconds since 2000-01-01 00:00:00 UTC)
ORALB_EPOCH_OFFSET: int = 946_684_800  # unix timestamp of 2000-01-01

# Max sessions stored on device per protocol version
MAX_SESSIONS_V1:   int = 20
MAX_SESSIONS_V234: int = 30

# ── State map ────────────────────────────────────────────────────────────────
STATES: dict[int, str] = {
    0:   "unknown",
    1:   "initializing",
    2:   "idle",
    3:   "running",
    4:   "charging",
    5:   "setup",
    6:   "flight menu",
    8:   "selection menu",
    9:   "off",
    113: "final test",
    114: "pcb test",
    115: "sleeping",
    116: "transport",
}

# ── Pressure map ─────────────────────────────────────────────────────────────
PRESSURE: dict[int, str] = {
    0:   "normal",
    16:  "normal",
    32:  "normal",
    48:  "normal",
    50:  "normal",
    54:  "button pressed",
    56:  "power button pressed",
    58:  "power button pressed",
    80:  "normal",
    82:  "normal",
    86:  "button pressed",
    90:  "power button pressed",
    114: "normal",
    118: "button pressed",
    122: "power button pressed",
    144: "high",
    146: "high",
    150: "button pressed",
    154: "power button pressed",
    178: "high",
    182: "button pressed",
    186: "power button pressed",
    192: "high",
    240: "high",
    242: "high",
}

# ── Sector map ───────────────────────────────────────────────────────────────
SECTOR_MAP: dict[int, str] = {
    1:  "sector 1",
    9:  "sector 1",
    2:  "sector 2",
    10: "sector 2",
    3:  "sector 3",
    11: "sector 3",
    19: "sector 3",
    27: "sector 3",
    4:  "sector 4",
    7:  "sector 4",
    15: "sector 4",
    31: "sector 4",
    39: "sector 4",
    41: "success",
    42: "success",
    43: "success",
    47: "success",
    55: "success",
}

# ── Brushing modes ───────────────────────────────────────────────────────────
SMART_SERIES_MODES: dict[int, str] = {
    0:   "off",
    1:   "daily clean",
    2:   "sensitive",
    3:   "massage",
    4:   "whitening",
    5:   "deep clean",
    6:   "tongue cleaning",
    7:   "turbo",
    255: "unknown",
}

IO_SERIES_MODES: dict[int, str] = {
    0: "daily clean",
    1: "sensitive",
    2: "gum care",
    3: "whiten",
    4: "intense",
    5: "super sensitive",
    6: "tongue cleaning",
    8: "settings",
    9: "off",
}

# ── Model registry ───────────────────────────────────────────────────────────
# Maps byte-1 model ID → (display name, mode dict)
_MODEL_REGISTRY: dict[int, tuple[str, dict[int, str]]] = {
    # D36 (Triumph / Professional Care)
    0: ("Triumph D36", SMART_SERIES_MODES),
    1: ("Triumph D36", SMART_SERIES_MODES),
    2: ("Triumph D36", SMART_SERIES_MODES),
    # D701 (Genius)
    32: ("Genius D701", SMART_SERIES_MODES),
    33: ("Genius D701", SMART_SERIES_MODES),
    34: ("Genius D701", SMART_SERIES_MODES),
    # D700 (Smart / Pro Series)
    39: ("Smart Series D700", SMART_SERIES_MODES),
    40: ("Smart Series D700", SMART_SERIES_MODES),
    41: ("Smart Series D700", SMART_SERIES_MODES),
    # IO Series (SONOS)
    48: ("IO Series",   IO_SERIES_MODES),
    49: ("IO Series",   IO_SERIES_MODES),
    50: ("IO Series",   IO_SERIES_MODES),
    52: ("IO Series 4", IO_SERIES_MODES),
    53: ("IO Series 5", IO_SERIES_MODES),
    54: ("IO Series",   IO_SERIES_MODES),
    # D21 (Smart Series – older)
    64: ("Smart Series D21", SMART_SERIES_MODES),
    65: ("Smart Series D21", SMART_SERIES_MODES),
    66: ("Smart Series D21", SMART_SERIES_MODES),
    67: ("Smart Series D21", SMART_SERIES_MODES),
    68: ("Smart Series D21", SMART_SERIES_MODES),
    69: ("Smart Series D21", SMART_SERIES_MODES),
    70: ("Smart Series D21", SMART_SERIES_MODES),
    # D601 (Pro)
    80: ("Pro Series D601", SMART_SERIES_MODES),
    81: ("Pro Series D601", SMART_SERIES_MODES),
    82: ("Pro Series D601", SMART_SERIES_MODES),
    83: ("Pro Series D601", SMART_SERIES_MODES),
    84: ("Pro Series D601", SMART_SERIES_MODES),
    85: ("Pro Series D601", SMART_SERIES_MODES),
    86: ("Pro Series D601", SMART_SERIES_MODES),
    87: ("Pro Series D601", SMART_SERIES_MODES),
    # D706 (Genius X)
    112: ("Genius X D706", SMART_SERIES_MODES),
    113: ("Genius X D706", SMART_SERIES_MODES),
    114: ("Genius X D706", SMART_SERIES_MODES),
    117: ("Genius X D706", SMART_SERIES_MODES),
    118: ("Genius X D706", SMART_SERIES_MODES),
    119: ("Genius X D706", SMART_SERIES_MODES),
}


# ── Data classes ─────────────────────────────────────────────────────────────

@dataclass
class ToothbrushData:
    """Decoded snapshot from a single BLE advertisement."""

    address: str
    name: str
    model: str
    state: str
    pressure: str
    mode: str
    brush_time_seconds: int
    sector: str
    sector_timer: Optional[int]
    num_sectors: Optional[int]
    is_brushing: bool
    timestamp: datetime = field(default_factory=datetime.now)
    rssi: int = 0

    @property
    def brush_time_str(self) -> str:
        mins, secs = divmod(self.brush_time_seconds, 60)
        return f"{mins:02d}:{secs:02d}"


# ── Parser ───────────────────────────────────────────────────────────────────

def parse_advertisement(
    address: str,
    name: str,
    rssi: int,
    manufacturer_data: dict[int, bytes],
) -> Optional[ToothbrushData]:
    """
    Parse raw BLE manufacturer data into a ToothbrushData snapshot.

    Returns None if the advertisement does not contain valid Oral-B data.
    """
    raw = manufacturer_data.get(ORALB_MANUFACTURER_ID)
    if raw is None or len(raw) not in (9, 11):
        return None

    model_id   = raw[1]
    state_code = raw[3]
    press_code = raw[4]
    time_sec   = raw[5] * 60 + raw[6]
    mode_code  = raw[7]
    sector_code = raw[8]

    sector_timer = raw[9]  if len(raw) >= 11 else None
    num_sectors  = raw[10] if len(raw) >= 11 else None

    model_name, modes = _MODEL_REGISTRY.get(model_id, ("Unknown", SMART_SERIES_MODES))

    state    = STATES.get(state_code, f"unknown ({state_code})")
    pressure = PRESSURE.get(press_code, f"unknown ({press_code})")
    mode     = modes.get(mode_code, f"unknown ({mode_code})")

    # Only report sector when actively brushing; otherwise suppress stale value.
    if state_code == 3:
        sector = SECTOR_MAP.get(sector_code, f"code {sector_code}")
    else:
        sector = "no sector"

    display_name = name.strip() if name.strip() else f"Oral-B {address[-5:]}"

    return ToothbrushData(
        address=address,
        name=display_name,
        model=model_name,
        state=state,
        pressure=pressure,
        mode=mode,
        brush_time_seconds=time_sec,
        sector=sector,
        sector_timer=sector_timer,
        num_sectors=num_sectors,
        is_brushing=(state_code == 3),
        timestamp=datetime.now(),
        rssi=rssi,
    )
