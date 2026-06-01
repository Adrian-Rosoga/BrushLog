"""
Active GATT downloader — connects to an Oral-B toothbrush and pulls the brushing
history stored in its internal flash memory.

Protocol reference:
  https://github.com/wise86-android/OralBlue_python/blob/master/Protocol.md

The toothbrush stores up to:
  • 20 sessions  — protocol version 1 (older Triumph / Smart D36)
  • 30 sessions  — protocol versions 2, 3, 4 (Genius, newer Smart, IO Series)

How to retrieve a session
──────────────────────────
  1. Write [0x02, <index>] to CHARACTERISTIC_CONTROL  (selects the session)
  2. Read  CHARACTERISTIC_SESSION_INFO                 (16-byte record)

Session record format (16 bytes)
─────────────────────────────────
  [0:4]  start_time      uint32 le  seconds since 2000-01-01
  [4:6]  duration        uint16 le  seconds
  [6]    event_count     uint8
  [7]    mode            uint8      (same codes as advertisement byte)
  [8:10] time_pressure   uint16 le  seconds under high pressure
                                    (protocol v4: unit is 1/10 s)
  [10]   pressure_warns  uint8      number of pressure warning events
  [11]   battery_end     uint8      battery % at session end

  Protocol v1 only:
  [12:16] last_charge    uint32 le  seconds since 2000-01-01

  Protocol v2/3/4:
  [12:14] sector_info    uint16 le  bits 15-13 = # sectors,  bits 12-0 = target time
  [14:16] session_meta   uint16 le  bits 15-13 = user id,    bits 12-0 = session id

A record whose start_time == 0 is an empty/unused slot — skip it.
"""

from __future__ import annotations

import asyncio
import logging
import struct
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Optional

from bleak import BleakClient, BleakScanner
from bleak.backends.device import BLEDevice

from .protocol import (
    CHARACTERISTIC_BATTERY,
    CHARACTERISTIC_CONTROL,
    CHARACTERISTIC_MODEL,
    CHARACTERISTIC_SESSION_INFO,
    MAX_SESSIONS_V1,
    MAX_SESSIONS_V234,
    ORALB_EPOCH_OFFSET,
    ORALB_MANUFACTURER_ID,
    SMART_SERIES_MODES,
    IO_SERIES_MODES,
    _MODEL_REGISTRY,
)

logger = logging.getLogger(__name__)

# Callback type for progress reporting: (current, total, session_or_none)
ProgressCallback = Callable[[int, int, Optional["DownloadedSession"]], None]


# ── Data class ────────────────────────────────────────────────────────────────

@dataclass
class DownloadedSession:
    """One brushing session as read directly from the toothbrush flash memory."""

    index: int                      # slot index (0-based) on the device
    start_time: datetime            # UTC
    duration_seconds: int
    mode: str
    time_under_pressure_seconds: float   # seconds (fractional for protocol v4)
    pressure_warnings: int
    battery_end_pct: int
    # protocol v2/3/4 extras
    num_sectors: Optional[int] = None
    session_id: Optional[int]  = None
    user_id: Optional[int]     = None
    # device context
    device_address: str = ""
    device_name:    str = ""
    device_model:   str = ""
    protocol_version: int = 0

    @property
    def duration_str(self) -> str:
        mins, secs = divmod(self.duration_seconds, 60)
        return f"{mins:02d}:{secs:02d}"


# ── Parsing helpers ───────────────────────────────────────────────────────────

def _oralb_ts_to_dt(raw_seconds: int) -> datetime:
    """Convert a toothbrush timestamp (seconds since 2000-01-01) to a UTC datetime."""
    unix_ts = raw_seconds + ORALB_EPOCH_OFFSET
    return datetime.fromtimestamp(unix_ts, tz=timezone.utc).replace(tzinfo=None)


def _parse_session_record(
    data: bytes,
    index: int,
    protocol_version: int,
    model_id: int,
    device_address: str,
    device_name: str,
    device_model: str,
) -> Optional[DownloadedSession]:
    """
    Parse a 16-byte session record.
    Returns None for empty slots (start_time == 0) or too-short payloads.
    """
    if len(data) < 16:
        logger.debug("Session %d: short payload (%d bytes) — skip", index, len(data))
        return None

    start_raw, duration, event_count, mode_code = struct.unpack_from("<IHBB", data, 0)

    if start_raw == 0:
        return None   # empty slot

    time_pressure_raw = struct.unpack_from("<H", data, 8)[0]
    pressure_warns    = data[10]
    battery_end       = data[11]

    # Decode time under pressure (v4 uses 1/10 s units)
    time_pressure = time_pressure_raw / 10.0 if protocol_version == 4 else float(time_pressure_raw)

    # Decode extra fields
    num_sectors: Optional[int] = None
    session_id:  Optional[int] = None
    user_id:     Optional[int] = None

    if protocol_version >= 2:
        sector_word, meta_word = struct.unpack_from("<HH", data, 12)
        num_sectors = (sector_word >> 13) & 0x07
        # target_time = sector_word & 0x1FFF  (not stored for now)
        user_id    = (meta_word >> 13) & 0x07
        session_id =  meta_word & 0x1FFF

    # Resolve mode string
    _, modes = _MODEL_REGISTRY.get(model_id, ("Unknown", SMART_SERIES_MODES))
    mode_str = modes.get(mode_code, f"unknown ({mode_code:#04x})")

    return DownloadedSession(
        index=index,
        start_time=_oralb_ts_to_dt(start_raw),
        duration_seconds=duration,
        mode=mode_str,
        time_under_pressure_seconds=time_pressure,
        pressure_warnings=pressure_warns,
        battery_end_pct=battery_end,
        num_sectors=num_sectors,
        session_id=session_id,
        user_id=user_id,
        device_address=device_address,
        device_name=device_name,
        device_model=device_model,
        protocol_version=protocol_version,
    )


# ── Scanner helper ────────────────────────────────────────────────────────────

async def discover_oralb_devices(timeout: float = 10.0) -> list[BLEDevice]:
    """
    Scan for BLE devices and return those advertising with the Oral-B manufacturer ID.
    """
    logger.debug("Scanning for Oral-B devices (%.0fs)…", timeout)
    found: dict[str, BLEDevice] = {}

    def _cb(device: BLEDevice, adv) -> None:
        if ORALB_MANUFACTURER_ID in (adv.manufacturer_data or {}):
            found[device.address] = device

    scanner = BleakScanner(detection_callback=_cb)
    await scanner.start()
    await asyncio.sleep(timeout)
    await scanner.stop()
    return list(found.values())


# ── Downloader ────────────────────────────────────────────────────────────────

class HistoryDownloader:
    """
    Downloads the on-device session history from one Oral-B toothbrush.

    The toothbrush must be *idle* (not actively brushing) and in BLE range.
    The download takes 5-20 seconds depending on number of stored sessions.
    """

    def __init__(
        self,
        device: BLEDevice,
        on_progress: Optional[ProgressCallback] = None,
    ) -> None:
        self._device      = device
        self._on_progress = on_progress

    async def download(self) -> list[DownloadedSession]:
        """
        Connect to the device and download all stored sessions.
        Returns a list of DownloadedSession objects (newest-first order).
        """
        address = self._device.address
        name    = self._device.name or f"Oral-B {address[-5:]}"

        logger.info("Connecting to %s (%s)…", name, address)

        async with BleakClient(self._device, timeout=20.0) as client:
            # ── 1. Read model / protocol version ──────────────────────────
            model_raw = await client.read_gatt_char(CHARACTERISTIC_MODEL)
            model_id        = model_raw[0]
            protocol_version = model_raw[1] if len(model_raw) >= 2 else 1
            fw_version       = model_raw[2] if len(model_raw) >= 3 else 0

            model_name, _ = _MODEL_REGISTRY.get(model_id, ("Unknown", SMART_SERIES_MODES))
            logger.info(
                "Device: %s  model_id=%d  protocol=%d  fw=%d",
                model_name, model_id, protocol_version, fw_version,
            )

            max_sessions = MAX_SESSIONS_V1 if protocol_version == 1 else MAX_SESSIONS_V234

            # ── 2. Read battery (informational) ──────────────────────────
            battery_pct: Optional[int] = None
            try:
                batt_raw  = await client.read_gatt_char(CHARACTERISTIC_BATTERY)
                battery_pct = batt_raw[0]
            except Exception:
                pass

            # ── 3. Download each session slot ─────────────────────────────
            sessions: list[DownloadedSession] = []

            for idx in range(max_sessions):
                try:
                    # Select session at this index
                    await client.write_gatt_char(
                        CHARACTERISTIC_CONTROL,
                        bytes([0x02, idx]),
                        response=True,
                    )
                    # Small delay to let the firmware prepare the data
                    await asyncio.sleep(0.05)

                    raw = await client.read_gatt_char(CHARACTERISTIC_SESSION_INFO)

                    session = _parse_session_record(
                        data=bytes(raw),
                        index=idx,
                        protocol_version=protocol_version,
                        model_id=model_id,
                        device_address=address,
                        device_name=name,
                        device_model=model_name,
                    )

                    if self._on_progress:
                        self._on_progress(idx + 1, max_sessions, session)

                    if session is not None:
                        sessions.append(session)
                        logger.debug(
                            "  [%02d] %s  %s  %s  bat=%s%%",
                            idx,
                            session.start_time.strftime("%Y-%m-%d %H:%M"),
                            session.duration_str,
                            session.mode,
                            battery_pct,
                        )
                    else:
                        logger.debug("  [%02d] empty slot", idx)

                except Exception as exc:
                    logger.warning("Failed to read session %d: %s", idx, exc)
                    if self._on_progress:
                        self._on_progress(idx + 1, max_sessions, None)

        # Return sessions sorted newest-first
        sessions.sort(key=lambda s: s.start_time, reverse=True)
        return sessions


# ── Database import ───────────────────────────────────────────────────────────

def import_sessions_to_db(
    sessions: list[DownloadedSession],
    db,
) -> tuple[int, int]:
    """
    Save downloaded sessions to the database.
    Returns (imported_count, skipped_count).
    Sessions that already exist (same device + start_time) are skipped.
    """
    imported = 0
    skipped  = 0

    for s in sessions:
        device_id = db.upsert_device(s.device_address, s.device_name, s.device_model)

        # Check for an existing session with the same device + start time
        if db.session_exists(device_id, s.start_time):
            skipped += 1
            continue

        session_db_id = db.start_session(device_id, s.start_time, s.mode)
        db.end_session(
            session_id=session_db_id,
            end_time=datetime.fromtimestamp(
                s.start_time.timestamp() + s.duration_seconds
            ),
            duration=s.duration_seconds,
            high_pressure_events=s.pressure_warnings,
            sectors_cleaned=s.num_sectors or 0,
            source="download",
        )
        imported += 1

    return imported, skipped
