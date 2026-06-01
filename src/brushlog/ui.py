"""
Rich terminal live display for the monitor command.

Shows a live-updating table of every detected Oral-B device with their
current state, plus a rolling list of recently completed sessions.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from rich import box
from rich.columns import Columns
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .protocol import ToothbrushData
from .session import ActiveSession

console = Console()


class LiveDisplay:
    """
    Wraps a ``rich.live.Live`` context and renders two tables:

    1. **Live devices** – one row per known Oral-B device.
    2. **Recent sessions** – the last 8 completed sessions.
    """

    def __init__(self) -> None:
        self._devices: dict[str, ToothbrushData] = {}        # address → latest data
        self._actives: dict[str, ActiveSession] = {}         # address → active session
        self._recent: list[dict] = []                        # completed session summaries
        self._live: Optional[Live] = None
        self._start = datetime.now()

    # ── Public API ────────────────────────────────────────────────────────────

    def update_device(
        self,
        data: ToothbrushData,
        active_session: Optional[ActiveSession] = None,
    ) -> None:
        self._devices[data.address] = data
        if active_session is not None:
            self._actives[data.address] = active_session
        elif data.address in self._actives and not data.is_brushing:
            del self._actives[data.address]

    def add_completed_session(self, summary: dict) -> None:
        self._recent.insert(0, summary)
        self._recent = self._recent[:8]

    def refresh(self) -> None:
        if self._live is not None:
            self._live.update(self._render())

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def start(self) -> None:
        self._live = Live(
            self._render(),
            refresh_per_second=2,
            console=console,
            transient=False,
        )
        self._live.__enter__()

    def stop(self) -> None:
        if self._live is not None:
            self._live.__exit__(None, None, None)
            self._live = None

    # ── Rendering ─────────────────────────────────────────────────────────────

    def _render(self):
        elapsed = datetime.now() - self._start
        h, rem = divmod(int(elapsed.total_seconds()), 3600)
        m, s   = divmod(rem, 60)

        header = Text(
            f" BrushLog  │  monitoring {len(self._devices)} device(s)"
            f"  │  uptime {h:02d}:{m:02d}:{s:02d} ",
            style="bold white on dark_blue",
            justify="center",
        )

        parts = [header, "", self._device_table()]

        if self._recent:
            parts += ["", self._recent_table()]

        return Group(*parts)

    def _device_table(self) -> Table:
        t = Table(
            box=box.ROUNDED,
            expand=True,
            show_header=True,
            header_style="bold cyan",
        )
        t.add_column("Device",    style="cyan",  no_wrap=True, min_width=22)
        t.add_column("Model",     style="dim",   min_width=18)
        t.add_column("State",     min_width=12)
        t.add_column("Mode",      min_width=12)
        t.add_column("Pressure",  min_width=10)
        t.add_column("Session",   justify="right", min_width=8)
        t.add_column("Sector",    min_width=10)
        t.add_column("RSSI",      justify="right", min_width=6)

        if not self._devices:
            t.add_row(
                "[dim italic]Scanning — no Oral-B devices found yet…[/dim italic]",
                "", "", "", "", "", "", "",
            )
            return t

        for addr, data in sorted(self._devices.items()):
            state_txt  = _state_text(data)
            press_txt  = _pressure_text(data)
            time_txt   = data.brush_time_str if data.is_brushing else "[dim]–[/dim]"
            sector_txt = data.sector        if data.is_brushing else "[dim]–[/dim]"

            t.add_row(
                data.name,
                data.model,
                state_txt,
                data.mode,
                press_txt,
                time_txt,
                sector_txt,
                str(data.rssi),
            )

        return t

    def _recent_table(self) -> Table:
        t = Table(
            title="[bold]Recently Completed Sessions[/bold]",
            box=box.SIMPLE_HEAVY,
            header_style="bold",
        )
        t.add_column("Device")
        t.add_column("Duration",   justify="right")
        t.add_column("Mode")
        t.add_column("Sectors",    justify="right")

        for s in self._recent:
            mins, secs = divmod(int(s["duration"]), 60)
            dur_style = "green" if mins >= 2 else "yellow"
            t.add_row(
                str(s.get("name", s["address"])),
                f"[{dur_style}]{mins:02d}:{secs:02d}[/{dur_style}]",
                str(s.get("mode", "")),
                str(s.get("sectors", 0)),
            )
        return t


# ── Text helpers ─────────────────────────────────────────────────────────────

def _state_text(data: ToothbrushData) -> str:
    if data.is_brushing:
        return "[bold green]brushing[/bold green]"
    state = data.state
    if state == "charging":
        return "[yellow]charging[/yellow]"
    if state in ("idle", "off"):
        return f"[dim]{state}[/dim]"
    return state


def _pressure_text(data: ToothbrushData) -> str:
    p = data.pressure
    if p == "high":
        return "[bold red]high[/bold red]"
    if p == "normal":
        return "[green]normal[/green]"
    return f"[dim]{p}[/dim]"
