"""
Brushing history analyser and chart generator.

Requires pandas and matplotlib (already listed in requirements.txt).
Charts are saved to ~/.brushlog/charts/ unless overridden.

Generated files
───────────────
duration_over_time.png    – brushing duration per session, per device
sessions_per_day.png      – daily session count, per device
pressure_distribution.png – normal vs high pressure events, per device
mode_usage.png            – mode breakdown as a pie/bar chart, per device
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from .database import Database

_CHART_DIR = Path.home() / ".brushlog" / "charts"


def analyze(
    db: Database,
    device_address: Optional[str] = None,
    days: int = 30,
    output_dir: Optional[Path] = None,
) -> None:
    """
    Print a summary table to the terminal and save charts to *output_dir*.
    """
    try:
        import pandas as pd
    except ImportError:
        print("pandas is required for analysis.  Run:  pip install pandas matplotlib")
        return

    from rich import box
    from rich.console import Console
    from rich.table import Table

    console = Console()

    sessions = db.get_all_sessions(device_address)
    if not sessions:
        console.print("[yellow]No completed sessions found.[/yellow]")
        return

    import pandas as pd  # noqa: F811 — keep import local for robustness
    from datetime import datetime, timedelta

    df = pd.DataFrame(sessions)
    df["start_time"] = pd.to_datetime(df["start_time"])
    df["end_time"]   = pd.to_datetime(df["end_time"])
    df["date"]       = df["start_time"].dt.date
    df["duration_min"] = df["duration_seconds"].fillna(0) / 60

    cutoff = datetime.now() - timedelta(days=days)
    df = df[df["start_time"] >= cutoff]

    if df.empty:
        console.print(f"[yellow]No sessions in the last {days} days.[/yellow]")
        return

    console.print(f"\n[bold cyan]── Brushing Analysis — Last {days} Days ──[/bold cyan]\n")

    for (addr, name), group in df.groupby(["address", "name"]):
        table = Table(
            title=f"[bold]{name}[/bold]  [dim]{addr}[/dim]",
            box=box.ROUNDED,
            show_header=True,
        )
        table.add_column("Metric",  style="cyan",  min_width=28)
        table.add_column("Value",   style="green", justify="right")

        sessions_per_day = group.groupby("date").size()
        avg_daily = sessions_per_day.mean()
        days_with_2plus = (sessions_per_day >= 2).sum()
        total_days = sessions_per_day.shape[0]

        dominant_mode = (
            group["mode"].mode().iloc[0] if not group["mode"].mode().empty else "N/A"
        )

        table.add_row("Total sessions",            str(len(group)))
        table.add_row("Avg duration",              f"{group['duration_min'].mean():.1f} min")
        table.add_row("Longest session",           f"{group['duration_min'].max():.1f} min")
        table.add_row("Total brushing time",       f"{group['duration_min'].sum():.1f} min")
        table.add_row("Avg sessions / day",        f"{avg_daily:.1f}")
        table.add_row("Days with ≥ 2 sessions",    f"{days_with_2plus} / {total_days}")
        table.add_row("Avg sectors cleaned",       f"{group['sectors_cleaned'].mean():.1f}")
        table.add_row("Total high-pressure events",str(int(group["high_pressure_events"].sum())))
        table.add_row("Most-used mode",            dominant_mode)

        console.print(table)
        console.print()

    # ── Charts ────────────────────────────────────────────────────────────────
    out = output_dir or _CHART_DIR
    out.mkdir(parents=True, exist_ok=True)

    try:
        import matplotlib
        matplotlib.use("Agg")          # non-interactive backend, safe everywhere

        _chart_duration(df, out)
        _chart_sessions_per_day(df, out)
        _chart_pressure(df, out, db)
        _chart_modes(df, out)

        console.print(f"[dim]Charts saved → {out}[/dim]")
    except ImportError:
        console.print("[yellow]matplotlib not installed — skipping charts.[/yellow]")


# ── Individual chart functions ────────────────────────────────────────────────

def _chart_duration(df, out: Path) -> None:
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates

    fig, ax = plt.subplots(figsize=(12, 5))
    for (addr, name), grp in df.groupby(["address", "name"]):
        g = grp.sort_values("start_time")
        ax.plot(
            g["start_time"], g["duration_min"],
            marker="o", linewidth=1.5, markersize=5, label=name,
        )
    ax.axhline(2, color="green", linestyle="--", linewidth=1, alpha=0.7, label="2 min target")
    ax.set_xlabel("Date")
    ax.set_ylabel("Duration (minutes)")
    ax.set_title("Brushing Duration Over Time")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d"))
    ax.xaxis.set_major_locator(mdates.AutoDateLocator())
    fig.autofmt_xdate()
    ax.legend()
    ax.grid(True, alpha=0.25)
    plt.tight_layout()
    plt.savefig(out / "duration_over_time.png", dpi=150)
    plt.close(fig)


def _chart_sessions_per_day(df, out: Path) -> None:
    import matplotlib.pyplot as plt
    import pandas as pd

    fig, ax = plt.subplots(figsize=(12, 5))
    devices = df.groupby(["address", "name"])
    n = len(devices)
    width = 0.8 / max(n, 1)

    for i, ((addr, name), grp) in enumerate(devices):
        daily = grp.groupby("date").size().reset_index(name="count")
        daily["date"] = pd.to_datetime(daily["date"])
        offset = (i - n / 2 + 0.5) * width
        ax.bar(
            daily["date"] + pd.Timedelta(days=offset),
            daily["count"],
            width=width * 0.85,
            label=name,
            alpha=0.85,
        )

    ax.axhline(2, color="green", linestyle="--", linewidth=1, alpha=0.7, label="2× / day")
    ax.set_xlabel("Date")
    ax.set_ylabel("Sessions")
    ax.set_title("Daily Brushing Sessions")
    ax.legend()
    ax.grid(True, alpha=0.25, axis="y")
    plt.tight_layout()
    plt.savefig(out / "sessions_per_day.png", dpi=150)
    plt.close(fig)


def _chart_pressure(df, out: Path, db: Database) -> None:
    import matplotlib.pyplot as plt

    # Aggregate pressure events per device
    pressure: dict[str, dict[str, int]] = {}
    for _, row in df.iterrows():
        dev_name = str(row["name"])
        if dev_name not in pressure:
            pressure[dev_name] = {"normal": 0, "high": 0, "other": 0}
        for evt in db.get_session_events(int(row["id"])):
            if evt["event_type"] == "pressure":
                v = evt["value"]
                if v == "high":
                    pressure[dev_name]["high"] += 1
                elif v == "normal":
                    pressure[dev_name]["normal"] += 1
                else:
                    pressure[dev_name]["other"] += 1

    if not any(sum(v.values()) for v in pressure.values()):
        return

    names   = list(pressure.keys())
    normal  = [pressure[n]["normal"] for n in names]
    high    = [pressure[n]["high"]   for n in names]
    other   = [pressure[n]["other"]  for n in names]
    x       = range(len(names))

    fig, ax = plt.subplots(figsize=(max(6, len(names) * 2), 5))
    ax.bar(x, normal, label="Normal",  color="steelblue", alpha=0.85)
    ax.bar(x, high,   bottom=normal,   label="High",   color="salmon",    alpha=0.85)
    ax.bar(x, other,  bottom=[n + h for n, h in zip(normal, high)],
           label="Other", color="gold", alpha=0.85)
    ax.set_xticks(list(x))
    ax.set_xticklabels(names, rotation=15, ha="right")
    ax.set_ylabel("Event count")
    ax.set_title("Pressure Distribution by Device")
    ax.legend()
    ax.grid(True, alpha=0.25, axis="y")
    plt.tight_layout()
    plt.savefig(out / "pressure_distribution.png", dpi=150)
    plt.close(fig)


def _chart_modes(df, out: Path) -> None:
    import matplotlib.pyplot as plt

    devices = list(df.groupby(["address", "name"]))
    if not devices:
        return

    n_devs = len(devices)
    fig, axes = plt.subplots(1, n_devs, figsize=(5 * n_devs, 5), squeeze=False)

    for ax, ((addr, name), grp) in zip(axes[0], devices):
        mode_counts = grp["mode"].value_counts()
        ax.pie(
            mode_counts.values,
            labels=mode_counts.index,
            autopct="%1.0f%%",
            startangle=90,
        )
        ax.set_title(name)

    fig.suptitle("Mode Usage Distribution", fontsize=14, fontweight="bold")
    plt.tight_layout()
    plt.savefig(out / "mode_usage.png", dpi=150)
    plt.close(fig)
