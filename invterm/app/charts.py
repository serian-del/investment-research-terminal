"""Plotly figures in the terminal's dark style."""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go

from invterm.app.theme import AMBER, AMBER2, BG, DOWN, GRID, INFO, MUTED, PANEL, SERIES, TEXT, UP  # noqa: F401

ACCENT = INFO  # neutral data colour (bars, entry zones); amber stays reserved for identity and "yours"


def _layout(fig: go.Figure, height: int = 360, title: str | None = None, legend: bool = True) -> go.Figure:
    """The one chart frame: panel background, hairline grid, amber title, values on a unified hover line."""
    fig.update_layout(
        template="plotly_dark", paper_bgcolor=PANEL, plot_bgcolor=PANEL, height=height,
        margin=dict(l=8, r=8, t=36 if title else 10, b=8), font=dict(color=TEXT, size=12),
        title=dict(text=title, font=dict(size=13, color=AMBER2), x=0.01) if title else None,
        showlegend=legend, legend=dict(orientation="h", yanchor="bottom", y=1.0, x=1, xanchor="right",
                                       font=dict(size=11)),
        hovermode="x unified", hoverlabel=dict(bgcolor=BG, bordercolor=GRID, font=dict(color=TEXT, size=12)))
    fig.update_xaxes(gridcolor=GRID, zeroline=False, showspikes=True, spikecolor=MUTED, spikethickness=1)
    fig.update_yaxes(gridcolor=GRID, zeroline=False)
    return fig


def price_chart(df: pd.DataFrame, title: str = "", levels: dict | None = None, sma=(50, 200),
                support: list[float] | None = None, resistance: list[float] | None = None,
                height: int = 460) -> go.Figure:
    """Candles + volume, moving averages and the planned entry/stop/target lines."""
    from plotly.subplots import make_subplots

    d = df.tail(400)
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.78, 0.22], vertical_spacing=0.02)
    fig.add_trace(go.Candlestick(x=d.index, open=d["open"], high=d["high"], low=d["low"], close=d["close"],
                                 increasing_line_color=UP, decreasing_line_color=DOWN, name="Price",
                                 showlegend=False), row=1, col=1)
    for i, n in enumerate(sma):
        if len(df) >= n:
            fig.add_trace(go.Scatter(x=d.index, y=df["close"].rolling(n).mean().reindex(d.index), name=f"SMA{n}",
                                     line=dict(width=1.3, color=SERIES[(i + 2) % len(SERIES)])), row=1, col=1)
    colors = (d["close"] >= d["open"]).map({True: UP, False: DOWN})
    fig.add_trace(go.Bar(x=d.index, y=d["volume"], marker_color=colors, name="Volume", showlegend=False,
                         opacity=0.6), row=2, col=1)
    lo, hi = float(d["low"].min()), float(d["high"].max())
    near = lambda x: x is not None and lo * 0.75 <= x <= hi * 1.3  # noqa: E731
    off = []
    for lv in [x for x in (support or [])[:3] if near(x)]:
        fig.add_hline(y=lv, line=dict(color=UP, width=1, dash="dot"), opacity=0.5, row=1, col=1)
    for lv in [x for x in (resistance or [])[:3] if near(x)]:
        fig.add_hline(y=lv, line=dict(color=DOWN, width=1, dash="dot"), opacity=0.5, row=1, col=1)
    lv = levels or {}
    if lv.get("entry_low") and lv.get("entry_high"):
        if near(lv["entry_low"]) and near(lv["entry_high"]):
            fig.add_hrect(y0=lv["entry_low"], y1=lv["entry_high"], fillcolor=ACCENT, opacity=0.12, line_width=0,
                          annotation_text="entry range", annotation_position="top left", row=1, col=1)
            lo, hi = min(lo, lv["entry_low"]), max(hi, lv["entry_high"])
        else:
            off.append(f"entry {lv['entry_low']:,.2f}–{lv['entry_high']:,.2f}")
    for key, col, name in (("stop", DOWN, "stop"), ("target", UP, "target")):
        if lv.get(key):
            if near(lv[key]):
                fig.add_hline(y=lv[key], line=dict(color=col, width=1.4, dash="dash"), annotation_text=name,
                              annotation_position="right", row=1, col=1)
                lo, hi = min(lo, lv[key]), max(hi, lv[key])
            else:
                off.append(f"{name} {lv[key]:,.2f}")
    pad = (hi - lo) * 0.05
    fig.update_yaxes(range=[lo - pad, hi + pad], row=1, col=1)
    if off:
        title = f"{title}  ·  off-chart: {', '.join(off)}"
    fig.update_xaxes(rangeslider_visible=False, rangebreaks=[dict(bounds=["sat", "mon"])])
    return _layout(fig, height, title)


def donut(values: dict, title: str, height: int = 300) -> go.Figure:
    items = sorted([(k, v) for k, v in values.items() if v and v > 0], key=lambda x: -x[1])
    tot = sum(v for _, v in items) or 1
    fig = go.Figure(go.Pie(labels=[k for k, _ in items], values=[v for _, v in items], hole=0.62, sort=False,
                           marker=dict(colors=SERIES, line=dict(color=PANEL, width=2)),
                           text=[f"{v / tot:.0%}" if v / tot >= 0.06 else "" for _, v in items], textinfo="text",
                           textposition="inside", hovertemplate="%{label}: %{value:.1f}%<extra></extra>"))
    _layout(fig, height, title)
    fig.update_layout(legend=dict(orientation="h", x=0.5, xanchor="center", y=-0.02, yanchor="top", font=dict(size=10)),
                      margin=dict(l=4, r=4, t=36, b=4), hovermode="closest")
    return fig


def hbar(values: dict, title: str, height: int = 300, pct: bool = True, limit: float | None = None) -> go.Figure:
    """Ranked horizontal bars with the value written on each bar (a limit line turns breaches red)."""
    items = sorted(((k, v) for k, v in values.items() if v is not None and v == v), key=lambda x: x[1])
    suffix = "%" if pct else ""
    fig = go.Figure(go.Bar(x=[v for _, v in items], y=[k for k, _ in items], orientation="h",
                           marker_color=[MUTED if k == "Unknown" else DOWN if (limit and v > limit) else ACCENT
                                         for k, v in items],
                           text=[f"{v:.1f}{suffix}" for _, v in items], textposition="outside",
                           textfont=dict(size=11, color=TEXT), cliponaxis=False,
                           hovertemplate="%{y}: %{x:.1f}" + suffix + "<extra></extra>"))
    if limit:
        fig.add_vline(x=limit, line=dict(color=DOWN, dash="dot", width=1), annotation_text=f"limit {limit:.0f}%",
                      annotation_font_color=DOWN)
    fig.update_layout(hovermode="closest", bargap=0.35)
    top = max([v for _, v in items] + [limit or 0, 1e-9])
    fig.update_xaxes(ticksuffix=suffix, range=[min(0, min([v for _, v in items] + [0])), top * 1.18])
    return _layout(fig, height, title, legend=False)


def lines(df: pd.DataFrame, title: str, height: int = 340, pct: bool = False, money: bool = False) -> go.Figure:
    """Time series. `pct`: values are fractions shown as percentages with a zero line; `money`: GBP amounts.
    A column whose name starts with "Portfolio" or "Current holdings" is yours: amber and heavier."""
    fig = go.Figure()
    others = [c for c in SERIES if c != AMBER]
    k = 0
    for c in df.columns:
        mine = str(c).startswith(("Portfolio", "Current holdings", "Strategy", "total"))
        colour = AMBER if mine else others[k % len(others)]
        k += 0 if mine else 1
        hover = "%{y:+.1%}" if pct else ("£%{y:,.2f}" if money else "%{y:,.2f}")
        fig.add_trace(go.Scatter(x=df.index, y=df[c], name=str(c), line=dict(width=2.4 if mine else 1.4, color=colour),
                                 hovertemplate=hover))
    if pct:
        fig.update_yaxes(tickformat="+.0%")
        fig.add_hline(y=0, line=dict(color=MUTED, width=1))
    elif money:
        fig.update_yaxes(tickprefix="£", tickformat=",.0f")
    _layout(fig, height, title)
    # legend in its own strip between the title and the plot: it never squeezes or overlaps the lines
    fig.update_layout(legend=dict(orientation="h", x=0, xanchor="left", y=1.02, yanchor="bottom", font=dict(size=11)),
                      margin=dict(l=8, r=8, t=70 if len(df.columns) > 1 else 36, b=8),
                      title=dict(y=0.97, yanchor="top"), showlegend=len(df.columns) > 1)
    fig.update_yaxes(side="right")
    return fig


def score_bars(categories: dict, title: str = "Category scores", height: int = 280) -> go.Figure:
    names, vals, cols = [], [], []
    for k, v in categories.items():
        if not v.get("relevant", True):
            continue
        names.append(k.replace("_", " "))
        s = v.get("score")
        vals.append(s if s is not None else 0)
        cols.append(MUTED if s is None else (UP if s >= 70 else ACCENT if s >= 50 else DOWN))
    fig = go.Figure(go.Bar(x=vals, y=names, orientation="h", marker_color=cols,
                           hovertemplate="%{y}: %{x:.0f}/100<extra></extra>"))
    fig.update_xaxes(range=[0, 100])
    fig.update_layout(hovermode="closest")
    return _layout(fig, height, title, legend=False)


def heatmap(corr: pd.DataFrame, title: str = "Correlation (weekly returns, last year)", height: int = 380) -> go.Figure:
    """Correlation matrix read like a table: same order down and across, 1.00 on the diagonal.
    Red = move against each other, grey = unrelated, blue = move together."""
    fig = go.Figure(go.Heatmap(z=corr.values, x=list(corr.columns), y=list(corr.index), zmin=-1, zmax=1,
                               colorscale=[[0, DOWN], [0.5, PANEL], [1, INFO]], text=corr.round(2).values,
                               texttemplate="%{text:.2f}", textfont=dict(color=TEXT, size=12), xgap=2, ygap=2,
                               colorbar=dict(thickness=10, tickvals=[-1, 0, 1], outlinewidth=0),
                               hovertemplate="%{y} / %{x}: %{z:.2f}<extra></extra>"))
    fig.update_layout(hovermode="closest")
    fig.update_yaxes(autorange="reversed")
    return _layout(fig, min(height, 120 + 48 * len(corr)), title, legend=False)
