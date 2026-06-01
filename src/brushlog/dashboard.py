"""
Dash web dashboard for interactive brushing history.

Shows sessions as a grouped bar chart — one bar per session, grouped by day.
Multiple sessions on the same day appear side-by-side within that day's column.
A dashed red line marks the 2-minute recommended brushing target.

Run via:
    python -m brushlog dashboard
Then open http://127.0.0.1:8050/ in your browser.
"""

from __future__ import annotations

import threading
import webbrowser
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

import dash
from dash import Input, Output, dcc, html
import plotly.graph_objects as go

from .database import DB_PATH, Database

# ── Colour palette for session slots (morning, evening, …) ───────────────────

_SLOT_COLORS = ["#4C72B0", "#DD8452", "#55A868", "#C44E52", "#8172B3"]
_SLOT_NAMES  = ["Morning", "Evening", "Extra"]


# ── Constants ─────────────────────────────────────────────────────────────────

_MS_PER_DAY = 86_400_000
_BAR_WIDTH  = int(0.15 * _MS_PER_DAY)   # ~3.6 h — slim bars


# ── Figure builder ────────────────────────────────────────────────────────────

def _build_figure(
    sessions: list[dict],
    range_start: str = "",
    range_end: str = "",
) -> go.Figure:
    """Return a grouped-bar Plotly figure for *sessions*.

    *range_start* / *range_end* (ISO date strings) define the full window
    so that days with no sessions are visible and marked.
    """

    # ── Resolve date window ───────────────────────────────────────────────
    session_dates = sorted({s["start_time"][:10] for s in sessions})

    if session_dates:
        first = date.fromisoformat(range_start[:10] if range_start else session_dates[0])
        last  = date.fromisoformat(range_end[:10]   if range_end   else session_dates[-1])
    elif range_start and range_end:
        first = date.fromisoformat(range_start[:10])
        last  = date.fromisoformat(range_end[:10])
    else:
        fig = go.Figure()
        fig.update_layout(
            xaxis=dict(visible=False),
            yaxis=dict(visible=False),
            annotations=[dict(
                text="No sessions found for the selected filters.",
                xref="paper", yref="paper",
                x=0.5, y=0.5, showarrow=False,
                font=dict(size=18, color="#888"),
            )],
            plot_bgcolor="#f8f9fa",
            paper_bgcolor="white",
        )
        return fig

    # ── Group sessions by calendar day ────────────────────────────────────
    by_day: dict[str, list[dict]] = defaultdict(list)
    for s in sessions:
        by_day[s["start_time"][:10]].append(s)

    for day_sessions in by_day.values():
        day_sessions.sort(key=lambda s: s["start_time"])

    all_session_dates = sorted(by_day.keys())
    max_per_day = max((len(v) for v in by_day.values()), default=0)

    # ── All days in the range and which ones have no brushing ─────────────
    all_days: list[str] = []
    d = first
    while d <= last:
        all_days.append(d.isoformat())
        d += timedelta(days=1)

    missed_days = [d for d in all_days if d not in by_day]

    # ── One trace per "session slot" (1st of day, 2nd of day, …) ─────────
    traces: list = []
    for slot in range(max_per_day):
        xs:    list[str]   = []
        ys:    list[float] = []
        cdata: list[list]  = []

        for date_key in all_session_dates:
            day = by_day[date_key]
            if len(day) > slot:
                s   = day[slot]
                dur = s.get("duration_seconds") or 0
                m, sec = divmod(dur, 60)
                xs.append(date_key)            # ISO date → Plotly date axis
                ys.append(round(dur / 60, 3))  # minutes (decimal)
                cdata.append([
                    f"{m:02d}:{sec:02d}",                          # [0] formatted duration
                    s.get("name") or s.get("address", "Unknown"),  # [1] device
                    s.get("mode") or "–",                          # [2] mode
                    s["start_time"][11:16],                        # [3] time of day
                    s.get("source", "live"),                       # [4] source
                ])

        name  = _SLOT_NAMES[slot] if slot < len(_SLOT_NAMES) else f"Session {slot + 1}"
        color = _SLOT_COLORS[slot % len(_SLOT_COLORS)]

        traces.append(go.Bar(
            name=name,
            x=xs,
            y=ys,
            width=_BAR_WIDTH,
            customdata=cdata,
            marker_color=color,
            marker_line=dict(color="white", width=0.5),
            hovertemplate=(
                "<b>Duration: %{customdata[0]}</b><br>"
                "Device: %{customdata[1]}<br>"
                "Mode:   %{customdata[2]}<br>"
                "Time:   %{customdata[3]}<br>"
                "Source: %{customdata[4]}"
                "<extra>%{fullData.name}</extra>"
            ),
        ))

    # ── Missed-day markers — red ✕ at the baseline ────────────────────────
    if missed_days:
        traces.append(go.Scatter(
            name="No brushing",
            x=missed_days,
            y=[0] * len(missed_days),
            mode="markers",
            marker=dict(
                symbol="x",
                size=11,
                color="crimson",
                line=dict(width=2.5, color="crimson"),
            ),
            hovertemplate="<b>%{x|%b %d}</b><br>No brushing recorded<extra></extra>",
        ))

    # ── Always show every day on x-axis ──────────────────────────────────
    dtick_val: int | str = _MS_PER_DAY

    # ── Assemble figure ───────────────────────────────────────────────────
    half_day_ms = _MS_PER_DAY // 2
    fig = go.Figure(data=traces)
    fig.update_layout(
        barmode="group",
        bargroupgap=0.08,
        xaxis=dict(
            title="Date",
            type="date",
            dtick=dtick_val,
            tickformat="%b %d",
            tickangle=-40,
            # Pad half a day on each side so edge bars are fully visible
            range=[
                (first - timedelta(milliseconds=half_day_ms)).isoformat(),
                (last  + timedelta(milliseconds=half_day_ms)).isoformat(),
            ],
        ),
        yaxis=dict(
            title="Duration (min)",
            rangemode="tozero",
            gridcolor="#e9ecef",
        ),
        hovermode="closest",
        plot_bgcolor="#f8f9fa",
        paper_bgcolor="white",
        legend=dict(
            orientation="h",
            yanchor="bottom", y=1.02,
            xanchor="right",  x=1,
        ),
        margin=dict(l=60, r=20, t=50, b=80),
        font=dict(family="system-ui, sans-serif"),
    )

    # 2-minute recommended brushing duration target line
    fig.add_hline(
        y=2.0,
        line_dash="dash",
        line_color="crimson",
        line_width=1.5,
        annotation_text=" 2 min target",
        annotation_position="top right",
        annotation_font_color="crimson",
        annotation_font_size=12,
    )

    return fig


# ── App factory ───────────────────────────────────────────────────────────────

def run_dashboard(
    db_path: Optional[Path] = None,
    port: int = 8050,
    debug: bool = False,
) -> None:
    """Build and serve the Dash app. Blocks until Ctrl+C."""

    db      = Database(db_path or DB_PATH)
    devices = db.get_devices()

    # ── Device dropdown options ───────────────────────────────────────────
    device_options = [{"label": "All devices", "value": "all"}]
    for d in devices:
        device_options.append({
            "label": d["name"] or d["address"],
            "value": d["address"],
        })

    # ── Default date range: last 90 days ──────────────────────────────────
    today         = date.today()
    default_start = (today - timedelta(days=90)).isoformat()
    default_end   = today.isoformat()

    # ── Layout ────────────────────────────────────────────────────────────
    app = dash.Dash(__name__, title="BrushLog", update_title=None)

    _label_style  = {"fontWeight": "bold", "marginBottom": "4px", "display": "block"}
    _filter_style = {"marginRight": "30px", "display": "flex", "flexDirection": "column"}

    app.layout = html.Div(
        style={"fontFamily": "system-ui, sans-serif", "maxWidth": "1400px", "margin": "0 auto"},
        children=[
            html.H2("🦷 BrushLog", style={"margin": "20px 20px 14px"}),

            # ── Filter row ───────────────────────────────────────────────
            html.Div(
                style={"display": "flex", "alignItems": "flex-end", "margin": "0 20px 12px", "flexWrap": "wrap", "gap": "20px"},
                children=[
                    html.Div(style=_filter_style, children=[
                        html.Label("Device", style=_label_style),
                        dcc.Dropdown(
                            id="device-filter",
                            options=device_options,
                            value="all",
                            clearable=False,
                            style={"minWidth": "220px"},
                        ),
                    ]),
                    html.Div(style=_filter_style, children=[
                        html.Label("Date range", style=_label_style),
                        dcc.DatePickerRange(
                            id="date-range",
                            start_date=default_start,
                            end_date=default_end,
                            display_format="MMM D, YYYY",
                            style={"fontSize": "14px"},
                        ),
                    ]),
                ],
            ),

            # ── Chart ────────────────────────────────────────────────────
            dcc.Graph(
                id="session-chart",
                style={"height": "65vh", "margin": "0 10px"},
                config={
                    "displayModeBar": True,
                    "modeBarButtonsToRemove": ["lasso2d", "select2d"],
                    "toImageButtonOptions": {"filename": "brushing_history"},
                },
            ),

            html.P(
                "Hover over a bar to see session details. "
                "Red \u2715 = no brushing that day. "
                "Dashed red line = 2-minute recommended duration.",
                style={"margin": "6px 20px 20px", "color": "#888", "fontSize": "13px"},
            ),
        ],
    )

    # ── Callback ──────────────────────────────────────────────────────────

    @app.callback(
        Output("session-chart", "figure"),
        Input("device-filter", "value"),
        Input("date-range", "start_date"),
        Input("date-range", "end_date"),
    )
    def update_chart(
        device_filter: str,
        start_date: Optional[str],
        end_date: Optional[str],
    ) -> go.Figure:
        addr        = None if device_filter == "all" else device_filter
        all_sessions = db.get_all_sessions(addr)

        # Normalise date strings from the picker (may include time suffix)
        start = (start_date or "")[:10] or "0000-01-01"
        end   = (end_date   or "")[:10] or "9999-12-31"

        filtered = [
            s for s in all_sessions
            if start <= s["start_time"][:10] <= end
        ]
        return _build_figure(filtered, range_start=start, range_end=end)

    # ── Open browser automatically ────────────────────────────────────────
    url = f"http://127.0.0.1:{port}/"

    def _open_browser() -> None:
        import time
        time.sleep(1.5)
        webbrowser.open(url)

    threading.Thread(target=_open_browser, daemon=True).start()

    app.run(host="127.0.0.1", port=port, debug=debug)
