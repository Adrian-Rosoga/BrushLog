"""
CLI entry point.

Commands
────────
  monitor        Scan for Oral-B toothbrushes and record sessions in real time.
  download       Connect and download the full session history stored on the brush.
  dashboard      Open the interactive web dashboard in your browser.
  analyze        Print statistics and generate charts from recorded history.
  history        Show a table of past brushing sessions.
  list-devices   List all Oral-B devices seen so far.

Usage examples
──────────────
  python -m brushlog monitor
  python -m brushlog download
  python -m brushlog download --device AA:BB:CC:DD:EE:FF
  python -m brushlog dashboard
  python -m brushlog analyze --days 14
  python -m brushlog analyze --device AA:BB:CC:DD:EE:FF
  python -m brushlog history --limit 50
  python -m brushlog list-devices
"""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path
from typing import Optional

import click
from rich.console import Console
from rich import box
from rich.table import Table

console = Console()


# ── CLI group ─────────────────────────────────────────────────────────────────

@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.option("--verbose", "-v", is_flag=True, help="Enable debug logging.")
def cli(verbose: bool) -> None:
    """BrushLog — monitor and analyse brushing sessions."""
    if verbose:
        logging.basicConfig(
            level=logging.DEBUG,
            format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        )
    else:
        logging.basicConfig(level=logging.WARNING)


# ── monitor ───────────────────────────────────────────────────────────────────

@cli.command()
@click.option(
    "--duration", "-d",
    default=0,
    metavar="SECONDS",
    help="Stop after this many seconds. 0 means run until Ctrl+C (default).",
)
def monitor(duration: int) -> None:
    """
    Scan for Oral-B toothbrushes and record every brushing session.

    Passively listens to BLE advertisements — no pairing or app required.
    Supports any number of brushes simultaneously.
    Data is saved to ~/.toothbrush_checker/brushing.db.
    """
    try:
        asyncio.run(_monitor_async(duration))
    except KeyboardInterrupt:
        pass


# ── analyze ───────────────────────────────────────────────────────────────────

@cli.command()
@click.option("--device",  "-d", default=None, metavar="ADDRESS",
              help="Limit to one device (Bluetooth MAC address).")
@click.option("--days",         default=30,   metavar="N",
              help="Number of past days to include (default: 30).")
@click.option("--output", "-o", default=None, type=click.Path(),
              help="Directory for chart images (default: ~/.toothbrush_checker/charts).")
def analyze(device: Optional[str], days: int, output: Optional[str]) -> None:
    """
    Print brushing statistics and save charts to disk.

    Charts generated:
      • duration_over_time.png
      • sessions_per_day.png
      • pressure_distribution.png
      • mode_usage.png
    """
    from .analyzer import analyze as run_analyze
    from .database import Database

    with Database() as db:
        out_path = Path(output) if output else None
        run_analyze(db, device_address=device, days=days, output_dir=out_path)


# ── history ───────────────────────────────────────────────────────────────────

@cli.command()
@click.option("--device", "-d", default=None, metavar="ADDRESS",
              help="Filter by Bluetooth MAC address.")
@click.option("--limit",  "-n", default=20,   metavar="N",
              help="Maximum number of sessions to display (default: 20).")
def history(device: Optional[str], limit: int) -> None:
    """Show a table of completed brushing sessions."""
    from .database import Database

    with Database() as db:
        sessions = db.get_all_sessions(device)[:limit]

    if not sessions:
        console.print("[yellow]No sessions found.[/yellow]")
        return

    t = Table(title="Brushing Session History", box=box.ROUNDED)
    t.add_column("ID",      justify="right", style="dim")
    t.add_column("Device",  style="cyan")
    t.add_column("Start",   min_width=16)
    t.add_column("Duration", justify="right")
    t.add_column("Mode")
    t.add_column("⬆ Pressure", justify="right")
    t.add_column("Sectors",   justify="right")
    t.add_column("Source",    style="dim")

    for s in sessions:
        dur = s.get("duration_seconds") or 0
        mins, secs = divmod(dur, 60)
        dur_style = "green" if mins >= 2 else "yellow"
        source = s.get("source") or "live"
        source_txt = "[dim]live[/dim]" if source == "live" else "[cyan]download[/cyan]"
        t.add_row(
            str(s["id"]),
            s["name"],
            s["start_time"][:16],
            f"[{dur_style}]{mins:02d}:{secs:02d}[/{dur_style}]",
            s.get("mode") or "–",
            str(s.get("high_pressure_events", 0)),
            str(s.get("sectors_cleaned", 0)),
            source_txt,
        )

    console.print(t)


# ── download ──────────────────────────────────────────────────────────────────

@cli.command()
@click.option(
    "--device", "-d",
    default=None,
    metavar="ADDRESS",
    help="Bluetooth MAC address of the toothbrush to download from. "
         "If omitted, all Oral-B devices found nearby are downloaded.",
)
@click.option(
    "--scan-time", "-s",
    default=10,
    metavar="SECONDS",
    help="How long to scan for nearby brushes when no address is given (default: 10).",
)
def download(device: Optional[str], scan_time: int) -> None:
    """
    Connect to one or more Oral-B toothbrushes and download their stored history.

    The toothbrush stores up to 20 or 30 past brushing sessions in its flash
    memory. This command connects directly via GATT, reads every session slot,
    and saves new sessions to the database — skipping any that were already
    recorded by the monitor command.

    The brush must be nearby and idle (not currently brushing).
    Turn it on briefly to make it discoverable, then run this command.
    """
    try:
        asyncio.run(_download_async(device, scan_time))
    except KeyboardInterrupt:
        console.print("\n[yellow]Download cancelled.[/yellow]")


async def _download_async(address: Optional[str], scan_time: int) -> None:
    from bleak import BleakScanner
    from bleak.backends.device import BLEDevice

    from .database import Database
    from .downloader import HistoryDownloader, discover_oralb_devices, import_sessions_to_db

    from rich.progress import (
        BarColumn, MofNCompleteColumn, Progress, SpinnerColumn,
        TaskProgressColumn, TextColumn, TimeElapsedColumn,
    )

    db = Database()

    # ── Find target device(s) ─────────────────────────────────────────────
    if address:
        console.print(f"\nConnecting to [cyan]{address}[/cyan]…")
        device_obj = await BleakScanner.find_device_by_address(address, timeout=10.0)
        if device_obj is None:
            console.print(
                f"[red]Device [bold]{address}[/bold] not found. "
                "Make sure the toothbrush is on and nearby.[/red]"
            )
            return
        targets = [device_obj]
    else:
        console.print(
            f"\nScanning for Oral-B devices for [cyan]{scan_time}s[/cyan]… "
            "[dim](turn your toothbrush on)[/dim]"
        )
        targets = await discover_oralb_devices(timeout=float(scan_time))
        if not targets:
            console.print(
                "[red]No Oral-B devices found.[/red]\n"
                "[dim]Make sure the toothbrush is powered on and within BLE range.[/dim]"
            )
            return
        console.print(f"Found [bold]{len(targets)}[/bold] device(s).\n")

    # ── Download from each device ─────────────────────────────────────────
    total_imported = 0
    total_skipped  = 0

    for dev in targets:
        dev_name = dev.name or f"Oral-B {dev.address[-5:]}"
        console.print(f"[bold cyan]── {dev_name}[/bold cyan]  [dim]{dev.address}[/dim]")

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TaskProgressColumn(),
            TimeElapsedColumn(),
            console=console,
            transient=True,
        ) as progress:
            task = progress.add_task("Reading sessions…", total=None)

            def on_progress(current: int, total: int, session) -> None:
                progress.update(task, completed=current, total=total)
                if session:
                    progress.update(
                        task,
                        description=f"[{current}/{total}] "
                        f"{session.start_time.strftime('%Y-%m-%d')} · "
                        f"{session.duration_str} · {session.mode}",
                    )

            downloader = HistoryDownloader(dev, on_progress=on_progress)
            try:
                sessions = await downloader.download()
            except Exception as exc:
                console.print(f"  [red]Error: {exc}[/red]")
                continue

        imported, skipped = import_sessions_to_db(sessions, db)
        total_imported += imported
        total_skipped  += skipped

        console.print(
            f"  [green]✓[/green] {len(sessions)} sessions on device  │  "
            f"[green]{imported} new[/green] saved  │  "
            f"[dim]{skipped} already in database[/dim]\n"
        )

    db.close()
    console.print(
        f"[bold green]Done.[/bold green]  "
        f"Saved [bold]{total_imported}[/bold] new session(s) to "
        f"[dim]{db.path}[/dim]"
    )
    if total_imported > 0:
        console.print(
            "\nRun [bold]python -m toothbrush_checker history[/bold] "
            "to view them, or [bold]analyze[/bold] to generate charts."
        )


# ── dashboard ────────────────────────────────────────────────────────────────

@cli.command()
@click.option(
    "--db",
    default=None,
    type=click.Path(exists=True, dir_okay=False),
    metavar="PATH",
    help="Path to an alternative database file.",
)
@click.option(
    "--port", "-p",
    default=8050,
    metavar="PORT",
    help="Port to run the dashboard on (default: 8050).",
)
@click.option("--debug", is_flag=True, hidden=True)
def dashboard(db: Optional[str], port: int, debug: bool) -> None:
    """
    Open the interactive web dashboard in your browser.

    Displays brushing sessions as a grouped bar chart — one bar per session,
    grouped by day. Multiple sessions on the same day appear side-by-side.
    Hover over a bar to see duration, device, mode, and source.
    A dashed red line marks the 2-minute recommended brushing target.

    Filter by device and date range using the controls at the top.
    Press Ctrl+C in this terminal to stop the server.
    """
    from .dashboard import run_dashboard

    console.print(f"[green]Dashboard running at http://127.0.0.1:{port}/[/green]")
    console.print("[dim]Opening browser… Press Ctrl+C to stop.[/dim]\n")
    run_dashboard(db_path=Path(db) if db else None, port=port, debug=debug)


# ── list-devices ──────────────────────────────────────────────────────────────

@cli.command("list-devices")
def list_devices() -> None:
    """List every Oral-B device recorded in the database."""
    from .database import Database

    with Database() as db:
        devices = db.get_devices()

    if not devices:
        console.print(
            "[yellow]No devices recorded yet. "
            "Run [bold]toothbrush-checker monitor[/bold] first.[/yellow]"
        )
        return

    t = Table(title="Known Oral-B Devices", box=box.ROUNDED)
    t.add_column("ID",         justify="right", style="dim")
    t.add_column("Address",    style="cyan")
    t.add_column("Name")
    t.add_column("Model")
    t.add_column("First Seen", style="dim")
    t.add_column("Last Seen",  style="dim")

    for d in devices:
        t.add_row(
            str(d["id"]),
            d["address"],
            d["name"],
            d["model"],
            d["first_seen"][:16],
            d["last_seen"][:16],
        )

    console.print(t)


# ── Async monitor implementation ──────────────────────────────────────────────

async def _monitor_async(duration: int) -> None:
    from .database import Database
    from .scanner import ToothbrushScanner
    from .session import SessionManager
    from .ui import LiveDisplay

    db          = Database()
    display     = LiveDisplay()
    session_mgr = SessionManager(db)

    def on_data(data) -> None:
        completed = session_mgr.process(data)
        actives   = session_mgr.get_active()
        display.update_device(data, actives.get(data.address))
        if completed:
            display.add_completed_session(completed)
        display.refresh()

    scanner = ToothbrushScanner(on_data=on_data)

    console.print(
        "\n[bold cyan]Oral-B Toothbrush Checker[/bold cyan] — "
        "scanning for devices…  [dim]Ctrl+C to stop[/dim]\n"
    )

    display.start()

    try:
        await scanner.start()
        if duration > 0:
            await asyncio.sleep(duration)
        else:
            # Keep running until the user presses Ctrl+C.
            while True:
                await asyncio.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        await scanner.stop()
        display.stop()
        db.close()
        console.print("\n[bold green]Monitoring stopped. All data saved.[/bold green]")
        console.print(
            f"[dim]Database: {db.path}[/dim]"
        )


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    cli()
