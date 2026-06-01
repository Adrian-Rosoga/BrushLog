"""
SQLite persistence layer.

All session data is stored in:
    %USERPROFILE%/.brushlog/brushing.db   (Windows)
    ~/.brushlog/brushing.db                (Linux/macOS)

Schema
──────
devices
    id          INTEGER PK
    address     TEXT UNIQUE   – Bluetooth MAC address
    name        TEXT
    model       TEXT
    first_seen  TEXT          – ISO-8601
    last_seen   TEXT          – ISO-8601

sessions
    id                   INTEGER PK
    device_id            INTEGER → devices.id
    start_time           TEXT    – ISO-8601
    end_time             TEXT    – ISO-8601 (NULL while active)
    duration_seconds     INTEGER
    mode                 TEXT
    high_pressure_events INTEGER
    sectors_cleaned      INTEGER

events
    id                INTEGER PK
    session_id        INTEGER → sessions.id
    timestamp         TEXT    – ISO-8601
    event_type        TEXT    – 'pressure' | 'sector' | 'mode' | 'state'
    value             TEXT
    brush_time_seconds INTEGER
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Optional

DB_PATH = Path.home() / ".brushlog" / "brushing.db"


class Database:
    def __init__(self, path: Path = DB_PATH) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._setup()

    # ── Schema ───────────────────────────────────────────────────────────────

    def _setup(self) -> None:
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS devices (
                id         INTEGER PRIMARY KEY,
                address    TEXT UNIQUE NOT NULL,
                name       TEXT NOT NULL DEFAULT '',
                model      TEXT NOT NULL DEFAULT '',
                first_seen TEXT NOT NULL,
                last_seen  TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sessions (
                id                   INTEGER PRIMARY KEY,
                device_id            INTEGER NOT NULL REFERENCES devices(id),
                start_time           TEXT NOT NULL,
                end_time             TEXT,
                duration_seconds     INTEGER,
                mode                 TEXT NOT NULL DEFAULT '',
                high_pressure_events INTEGER NOT NULL DEFAULT 0,
                sectors_cleaned      INTEGER NOT NULL DEFAULT 0,
                source               TEXT NOT NULL DEFAULT 'live'
            );

            CREATE INDEX IF NOT EXISTS idx_sessions_device
                ON sessions(device_id);
            CREATE INDEX IF NOT EXISTS idx_sessions_start
                ON sessions(start_time);

            CREATE TABLE IF NOT EXISTS events (
                id                 INTEGER PRIMARY KEY,
                session_id         INTEGER NOT NULL REFERENCES sessions(id),
                timestamp          TEXT NOT NULL,
                event_type         TEXT NOT NULL,
                value              TEXT NOT NULL,
                brush_time_seconds INTEGER NOT NULL DEFAULT 0
            );

            CREATE INDEX IF NOT EXISTS idx_events_session
                ON events(session_id);
        """)
        self._conn.commit()
        # Migrate: add 'source' column if this is an older database
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(sessions)").fetchall()}
        if "source" not in cols:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN source TEXT NOT NULL DEFAULT 'live'")
            self._conn.commit()

    # ── Devices ──────────────────────────────────────────────────────────────

    def upsert_device(self, address: str, name: str, model: str) -> int:
        """Insert or update a device row; returns its primary key."""
        now = datetime.now().isoformat()
        self._conn.execute(
            """
            INSERT INTO devices (address, name, model, first_seen, last_seen)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(address) DO UPDATE SET
                name      = excluded.name,
                model     = excluded.model,
                last_seen = excluded.last_seen
            """,
            (address, name, model, now, now),
        )
        self._conn.commit()
        row = self._conn.execute(
            "SELECT id FROM devices WHERE address = ?", (address,)
        ).fetchone()
        return int(row["id"])

    def get_devices(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM devices ORDER BY last_seen DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    # ── Sessions ─────────────────────────────────────────────────────────────

    def session_exists(self, device_id: int, start_time: datetime) -> bool:
        """Return True if a session with this device_id + start_time is already stored."""
        row = self._conn.execute(
            "SELECT 1 FROM sessions WHERE device_id = ? AND start_time = ? LIMIT 1",
            (device_id, start_time.isoformat()),
        ).fetchone()
        return row is not None

    def start_session(
        self, device_id: int, start_time: datetime, mode: str, source: str = "live"
    ) -> int:
        """Open a new session row; returns its primary key."""
        cur = self._conn.execute(
            "INSERT INTO sessions (device_id, start_time, mode, source) VALUES (?, ?, ?, ?)",
            (device_id, start_time.isoformat(), mode, source),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def end_session(
        self,
        session_id: int,
        end_time: datetime,
        duration: int,
        high_pressure_events: int,
        sectors_cleaned: int,
        source: Optional[str] = None,
    ) -> None:
        """Close an open session with final statistics."""
        if source is not None:
            self._conn.execute(
                """
                UPDATE sessions
                   SET end_time             = ?,
                       duration_seconds     = ?,
                       high_pressure_events = ?,
                       sectors_cleaned      = ?,
                       source               = ?
                 WHERE id = ?
                """,
                (end_time.isoformat(), duration, high_pressure_events, sectors_cleaned, source, session_id),
            )
        else:
            self._conn.execute(
                """
                UPDATE sessions
                   SET end_time             = ?,
                       duration_seconds     = ?,
                       high_pressure_events = ?,
                       sectors_cleaned      = ?
                 WHERE id = ?
                """,
                (end_time.isoformat(), duration, high_pressure_events, sectors_cleaned, session_id),
            )
        self._conn.commit()

    def get_all_sessions(self, device_address: Optional[str] = None) -> list[dict]:
        """
        Return completed sessions, optionally filtered by device address.
        Joins devices to include name, model, and address columns.
        """
        sql = """
            SELECT s.id,
                   s.device_id,
                   s.start_time,
                   s.end_time,
                   s.duration_seconds,
                   s.mode,
                   s.high_pressure_events,
                   s.sectors_cleaned,
                   s.source,
                   d.address,
                   d.name,
                   d.model
              FROM sessions s
              JOIN devices   d ON s.device_id = d.id
             WHERE s.end_time IS NOT NULL
        """
        params: list = []
        if device_address:
            sql += " AND d.address = ?"
            params.append(device_address)
        sql += " ORDER BY s.start_time DESC"
        return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    # ── Events ────────────────────────────────────────────────────────────────

    def add_event(
        self,
        session_id: int,
        timestamp: datetime,
        event_type: str,
        value: str,
        brush_time_seconds: int,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO events (session_id, timestamp, event_type, value, brush_time_seconds)
            VALUES (?, ?, ?, ?, ?)
            """,
            (session_id, timestamp.isoformat(), event_type, value, brush_time_seconds),
        )
        self._conn.commit()

    def get_session_events(self, session_id: int) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM events WHERE session_id = ? ORDER BY timestamp",
            (session_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *_) -> None:
        self.close()
