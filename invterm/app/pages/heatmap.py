"""HMAP · Sector and theme heatmaps: which parts of the market are leading, today and over the week."""
from __future__ import annotations


import streamlit as st

from invterm.app import ui
from invterm.app.common import page_title
from invterm.app.pages import launchpad as L
from invterm.terminal import heatmap as H
from invterm.terminal.universe import HEATMAPS


def render():
    ui.apply_theme()
    page_title("Sector & theme heatmaps")
    df, group = L.heat_panel("hmap", 430, list(HEATMAPS))
    if not len(df):
        return
    span = st.session_state.get("hmap_heat_p") or "Day"
    col = "chg_pct" if span == "Day" else "wk_pct"
    top, bottom = H.leaders(df, col, 3)
    if len(top):
        fmt = lambda d: ", ".join(f"{r['label']} {r[col]:+.1f}%" for r in d.to_dict("records"))  # noqa: E731
        st.markdown(f'<div class="hint">Leading: <span class="up">{ui.esc(fmt(top))}</span> · Lagging: '
                    f'<span class="dn">{ui.esc(fmt(bottom))}</span></div>', unsafe_allow_html=True)
    out = df.rename(columns={"label": "Name", "ticker": "Ticker", "last": "Last", "chg_pct": "Day %",
                             "wk_pct": "Week %", "as_of": "Price date"})[
        ["Name", "Ticker", "Last", "Day %", "Week %", "Price date"]].sort_values(
        "Day %" if span == "Day" else "Week %", ascending=False)
    ui.panel_head("CLICK A ROW FOR THE CHART, NEWS AND DETAILS")
    ui.grid(ui.styled(out, signed=["Day %", "Week %"]), key=f"hmap_tbl_{group}", kind="security",
            ticker_col="Ticker", height=min(760, 35 * len(out) + 40))
    st.caption("Sectors are shown through the fund that tracks each one (US: SPDR sector funds; Europe: iShares "
               "STOXX Europe 600 sector funds on Xetra; themes: US-listed theme funds). Week is the last five "
               "trading sessions. Source: Yahoo Finance, unofficial.")
