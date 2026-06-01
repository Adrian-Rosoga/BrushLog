"""
Per-device brushing session tracker.

Detects session start/stop from the stream of ToothbrushData snapshots and
writes structured records to the database in real time.

A session starts when a device transitions to state 'running' (is_brushing=True).
A session ends when the device transitions away from 'running'.

Events logged within a session:
  • 'pressure' – whenever the pressure value changes
  • 'sector'   – whenever the active sector changes (only while brushing)
  • 'mode'     – whenever the brushing mode changes
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from .database import Database
from .protocol import ToothbrushData


@dataclass
class ActiveSession:
    session_id: int
    device_id: int
    start_time: datetime
    mode: str
    sectors_seen: set[str] = field(default_factory=set)
    high_pressure_count: int = 0
    last_data: Optional[ToothbrushData] = None


class SessionManager:
    """
    Stateful tracker for all active brushing sessions.

    One instance should be shared for the lifetime of the monitoring run.
    """

    def __init__(self, db: Database) -> None:
        self._db = db
        self._active: dict[str, ActiveSession] = {}   # BT address → session
        self._device_ids: dict[str, int] = {}         # BT address → DB id

    # ── Public interface ─────────────────────────────────────────────────────

    def process(self, data: ToothbrushData) -> Optional[dict]:
        """
        Feed one advertisement snapshot into the tracker.

        Returns a summary dict when a session has just *ended*, or None.
        The summary contains: session_id, address, name, duration,
        mode, sectors_cleaned.
        """
        device_id = self._get_device_id(data)
        address   = data.address
        active    = self._active.get(address)

        if data.is_brushing:
            if active is None:
                active = self._begin_session(device_id, data)
            self._record_events(active, data)
            active.last_data = data
        else:
            if active is not None:
                return self._end_session(active, data)

        return None

    def get_active(self) -> dict[str, ActiveSession]:
        """Return a snapshot of all currently active sessions keyed by address."""
        return dict(self._active)

    # ── Internals ────────────────────────────────────────────────────────────

    def _get_device_id(self, data: ToothbrushData) -> int:
        if data.address not in self._device_ids:
            dev_id = self._db.upsert_device(data.address, data.name, data.model)
            self._device_ids[data.address] = dev_id
        return self._device_ids[data.address]

    def _begin_session(self, device_id: int, data: ToothbrushData) -> ActiveSession:
        session_id = self._db.start_session(device_id, data.timestamp, data.mode)
        session = ActiveSession(
            session_id=session_id,
            device_id=device_id,
            start_time=data.timestamp,
            mode=data.mode,
        )
        self._active[data.address] = session
        return session

    def _record_events(self, active: ActiveSession, data: ToothbrushData) -> None:
        prev = active.last_data

        # Pressure change
        if prev is None or prev.pressure != data.pressure:
            self._db.add_event(
                active.session_id,
                data.timestamp,
                "pressure",
                data.pressure,
                data.brush_time_seconds,
            )
            if data.pressure == "high":
                active.high_pressure_count += 1

        # Sector change (only while actively brushing)
        if data.sector not in ("no sector",):
            if prev is None or prev.sector != data.sector:
                self._db.add_event(
                    active.session_id,
                    data.timestamp,
                    "sector",
                    data.sector,
                    data.brush_time_seconds,
                )
                active.sectors_seen.add(data.sector)

        # Mode change
        if prev is None or prev.mode != data.mode:
            self._db.add_event(
                active.session_id,
                data.timestamp,
                "mode",
                data.mode,
                data.brush_time_seconds,
            )

    def _end_session(
        self, active: ActiveSession, data: ToothbrushData
    ) -> dict:
        end_time = data.timestamp
        duration = max(0, int((end_time - active.start_time).total_seconds()))

        self._db.end_session(
            session_id=active.session_id,
            end_time=end_time,
            duration=duration,
            high_pressure_events=active.high_pressure_count,
            sectors_cleaned=len(active.sectors_seen),
        )

        summary = {
            "session_id": active.session_id,
            "address":    data.address,
            "name":       data.name,
            "duration":   duration,
            "mode":       active.mode,
            "sectors":    len(active.sectors_seen),
        }
        del self._active[data.address]
        return summary
