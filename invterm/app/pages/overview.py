"""My Portfolio (OVER): what the portfolio is worth, what moved it today and how it is spread.

Market-wide views live on their own pages (Markets, News, Calendar, Screener), so they are not repeated here.
"""
from __future__ import annotations

import pandas as pd
import streamlit as st

from invterm.app import charts, ui
from invterm.app.common import age_text, banner, data, money, pct, setup_page
from invterm.portfolio.service import is_onboarded
from invterm.portfolio.valuation import PortfolioValuation, value_portfolio
from invterm.risk.portfolio_risk import exposures


def movers_frame(v: PortfolioValuation) -> pd.DataFrame:
    """Holdings ordered by how much each moved the portfolio today (largest move first, up or down)."""
    h = v.holdings
    if not len(h):
        return pd.DataFrame()
    out = pd.DataFrame({
        "ticker": h["ticker"], "name": h["name"], "value_£": h["value_base"], "weight_%": h["allocation_pct"],
        "day_%": h["day_change_pct"], "day_£": h["day_change_base"], "return_%": h["return_pct"],
        "p/l_£": h["pl_base"]})
    return out.sort_values("day_£", key=lambda x: x.abs(), ascending=False, na_position="last").reset_index(drop=True)


def _one_minute(s, v) -> dict | None:
    """What moved the portfolio today and why, from data already stored (never a reason for the page to fail)."""
    try:
        from invterm.terminal.daily_summary import build_summary
        from invterm.terminal.monitor import latest_snapshot

        snap = latest_snapshot(s)
        board = pd.DataFrame(snap.rows) if snap is not None and snap.rows else pd.DataFrame()
        return build_summary(s, v, board)
    except Exception:  # noqa: BLE001
        return None


def render():
    setup_page("My Portfolio")
    with data() as (s, ds):
        onboarded = is_onboarded(s)
        v = value_portfolio(s, ds)
        today = _one_minute(s, v)
    if not onboarded:
        banner("Onboarding isn't finished: totals, holdings and goals are needed before portfolio figures mean "
               "anything. Type ONB in the command bar to finish it.", "info")
    _alerts()
    base = v.base_currency
    c = st.columns(6)
    ui.tile("Portfolio value", money(v.total_base, base), key="ov_total", container=c[0],
            open=("portfolio", {"view": "Performance"}))
    ui.tile("Today", money(v.day_change_base, base), pct(v.day_change_pct, 2) if v.day_change_pct is not None else None,
            key="ov_today", container=c[1], open=("portfolio", {"view": "Today"}))
    ui.tile("Total return", money(v.unrealised_pl_base, base),
            pct(v.unrealised_pct, 2) if v.unrealised_pct is not None else None, key="ov_gain", container=c[2],
            open=("portfolio", {"view": "Since you bought"}))
    ui.tile("Available cash", money(v.cash_base, base),
            f"{v.cash_pct:.1f}% of total" if v.cash_pct is not None else None, delta_color="off", key="ov_cash",
            container=c[3], open=("portfolio", {"view": "Accounts & cash"}))
    ui.tile("Realised P/L", money(v.realised_pl_base, base) if v.realised_pl_base is not None else "—",
            key="ov_real", container=c[4], goto="trades")
    ui.tile("Holdings", f"{len(v.holdings)}", key="ov_n", container=c[5], goto="portfolio")
    st.caption("Click a tile for the detail behind it: the chart over time, what moved it, each account. Total "
               "return is the gain or loss on what you hold now against what it cost; realised P/L is what you made "
               "or lost on shares you have sold (from your Revolut statements and the Trade Journal).")
    if today:
        st.markdown('<div class="am" style="margin:.5rem 0 .15rem">Your day in one minute</div>'
                    + "".join(f'<div style="margin:.1rem 0">{ui.esc(x)}</div>' for x in today["sentences"]),
                    unsafe_allow_html=True)
        st.caption("Built from today's prices, the market board and the stored headlines. The same summary, with "
                   "percentages only, goes to your phone each weekday evening.")
    bits = []
    if v.priced_at is not None:
        bits.append(f"Prices as of {age_text(v.priced_at)}")
    for ccy, f in v.fx_used.items():
        if f.get("rate") and ccy != base:
            src = {"ecb_frankfurter": "ECB", "yahoo": "Yahoo", "sample": "SAMPLE"}.get(f.get("source"), f.get("source", "?"))
            bits.append(f"{ccy}→{base} {f['rate']:.4f} ({src} rate of {f.get('date', '?')})")
    if len(v.holdings) and v.holdings["stale"].any():
        bits.append(f"{int(v.holdings['stale'].sum())} stale price(s)")
    if bits:
        st.caption(" · ".join(bits))
    for i in v.issues[:5]:
        banner(i, "stale")

    if len(v.holdings):
        ex = exposures(v.holdings, v.total_base, v.cash_base)
        left, right = st.columns([1.7, 1])
        with left:
            st.subheader("Holdings, biggest move today first")
            ui.table(movers_frame(v), pct=["weight_%", "day_%", "return_%"], signed=["day_%", "day_£", "return_%", "p/l_£"],
                     money={"value_£": "£", "day_£": "£", "p/l_£": "£"}, dp={"weight_%": 1, "day_%": 2, "return_%": 1},
                     key="ov_movers", width="stretch",
                     column_config={"ticker": "Ticker", "name": st.column_config.TextColumn("Holding", width="medium"),
                                    "value_£": "Value", "weight_%": "Weight",
                                    "day_%": "Today %", "day_£": "Today £", "return_%": "Return", "p/l_£": "P/L"})
        with right:
            alloc = {r["ticker"]: r["allocation_pct"] for _, r in v.holdings.iterrows()
                     if r["allocation_pct"] == r["allocation_pct"]}
            if ex["cash"]["Cash"] >= 0.05:
                alloc["Cash"] = ex["cash"]["Cash"]
            st.plotly_chart(charts.donut(alloc, "Allocation", height=280), width="stretch")
        g = st.columns(3)
        g[0].plotly_chart(charts.hbar(ex.get("sector", {}), "Sector exposure (funds looked through)", height=250),
                          width="stretch")
        g[1].plotly_chart(charts.hbar(ex.get("region", {}), "Geography", height=250), width="stretch")
        g[2].plotly_chart(charts.hbar(ex.get("currency", {}), "Trading currency", height=250), width="stretch")


def _alerts():
    from invterm.alerts.engine import acknowledge, open_alerts
    from invterm.app.common import db

    with db() as s:
        rows = [(a.id, a.severity, a.created_at, a.message) for a in open_alerts(s, 20)]
    if not rows:
        return
    icon = {"critical": "🛑", "warning": "⚠️", "info": "ℹ️"}
    with st.expander(f"Alerts ({len(rows)} open)", expanded=any(r[1] != "info" for r in rows)):
        for rid, sev, ts_, msg in rows:
            st.markdown(f"{icon.get(sev, '')} **{ts_:%d %b}** {ui.esc(msg)}")
        if st.button("Mark all as read"):
            with db() as s:
                acknowledge(s, [r[0] for r in rows])
            st.rerun()
