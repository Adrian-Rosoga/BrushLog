"""
BLE scanner that listens for Oral-B advertisement broadcasts from multiple devices
simultaneously, without establishing a persistent connection.

Oral-B toothbrushes (Smart, Genius, IO Series) emit BLE advertisements every
few hundred milliseconds during use. We parse those advertisements passively;
no pairing or bonding is required for the basic monitoring data.

An optional active GATT poll (battery level) can be triggered on demand.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Callable, Optional

from bleak import BleakClient, BleakScanner
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from .protocol import (
    CHARACTERISTIC_BATTERY,
    CHARACTERISTIC_PRESSURE,
    ORALB_MANUFACTURER_ID,
    ToothbrushData,
    parse_advertisement,
)

logger = logging.getLogger(__name__)

# Callback type: receives a fully-parsed ToothbrushData snapshot
DataCallback = Callable[[ToothbrushData], None]


class ToothbrushScanner:
    """
    Passive multi-device BLE scanner for Oral-B toothbrushes.

    Usage::

        async def on_data(data: ToothbrushData) -> None:
            print(data)

        scanner = ToothbrushScanner(on_data=on_data)
        await scanner.start()
        await asyncio.sleep(60)
        await scanner.stop()
    """

    def __init__(self, on_data: DataCallback) -> None:
        self._on_data = on_data
        self._scanner: Optional[BleakScanner] = None
        self._running = False

    # ── Internal detection callback ──────────────────────────────────────────

    def _detection_callback(
        self, device: BLEDevice, advertisement: AdvertisementData
    ) -> None:
        """Called by bleak for every BLE advertisement received."""
        if ORALB_MANUFACTURER_ID not in advertisement.manufacturer_data:
            return

        data = parse_advertisement(
            address=device.address,
            name=device.name or advertisement.local_name or "",
            rssi=advertisement.rssi if advertisement.rssi is not None else 0,
            manufacturer_data=advertisement.manufacturer_data,
        )

        if data is not None:
            try:
                self._on_data(data)
            except Exception:
                logger.exception("Error in on_data callback for %s", device.address)

    # ── Lifecycle ────────────────────────────────────────────────────────────

    async def start(self) -> None:
        """Start passive BLE scanning."""
        if self._running:
            return
        self._scanner = BleakScanner(detection_callback=self._detection_callback)
        await self._scanner.start()
        self._running = True
        logger.info("BLE scanner started")

    async def stop(self) -> None:
        """Stop BLE scanning."""
        self._running = False
        if self._scanner is not None:
            await self._scanner.stop()
            self._scanner = None
        logger.info("BLE scanner stopped")

    # ── Active GATT poll ─────────────────────────────────────────────────────

    async def poll_battery(self, device: BLEDevice) -> Optional[int]:
        """
        Connect to *device* and read its battery percentage.

        Returns the percentage (0-100) or None on failure.
        This temporarily connects to the toothbrush; the connection is closed
        immediately after the read.
        """
        try:
            async with BleakClient(device, timeout=10.0) as client:
                raw = await client.read_gatt_char(CHARACTERISTIC_BATTERY)
                return int(raw[0]) if raw else None
        except Exception as exc:
            logger.warning("Battery poll failed for %s: %s", device.address, exc)
            return None

    async def poll_active_pressure(self, device: BLEDevice) -> Optional[str]:
        """
        Connect to *device* and read the pressure sensor via GATT.

        Returns 'low', 'normal', or 'high', or None on failure.
        """
        _PRESSURE_MAP = {0: "low", 1: "normal", 2: "high"}
        try:
            async with BleakClient(device, timeout=10.0) as client:
                raw = await client.read_gatt_char(CHARACTERISTIC_PRESSURE)
                return _PRESSURE_MAP.get(raw[0], f"unknown ({raw[0]})") if raw else None
        except Exception as exc:
            logger.warning("Pressure poll failed for %s: %s", device.address, exc)
            return None
