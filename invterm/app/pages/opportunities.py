"""Investment Opportunities: ranked ideas with entry, target, R/R, confidence, and
how each would fit the current portfolio."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from invterm.app.common import age_text, banner, data, db, research_picker, setup_page
from invterm.app.widgets import OPP_COLS, opportunities_frame, sizing_calculator
from invterm.research.screener import latest_screen_table


def render():
    setup_page("Investment Opportunities")
    with db() as s:
        table = latest_screen_table(s)
    if table.empty:
        st.info("No analysed stocks yet. Run a scan on the Screener (SCRN).")
        return
    c = st.columns(4)
    strat = c[0].radio("Strategy", ["Both", "Long-term", "Swing"], horizontal=True)
    labels = c[1].multiselect("Labels", ["STRONG BUY", "BUY", "HOLD"], default=["STRONG BUY", "BUY"])
    conf = c[2].multiselect("Confidence", ["high", "medium", "low"], default=["high", "medium"])
    held = c[3].toggle("Include stocks I hold", value=False)
    frames = []
    if strat in ("Both", "Long-term"):
        frames.append(opportunities_frame(table, "long_term", held, tuple(labels)))
    if strat in ("Both", "Swing"):
        frames.append(opportunities_frame(table, "swing", held, tuple(labels)))
    df = pd.concat([f for f in frames if len(f)]) if any(len(f) for f in frames) else pd.DataFrame()
    if len(df) and conf:
        df = df[df["confidence"].isin(conf)]
    if df.empty:
        banner("Nothing currently meets these criteria. Holding cash is preferable to forcing a trade.", "info")
        return
    df = df.sort_values("score", ascending=False).reset_index(drop=True)
    with db() as s:
        from sqlalchemy import func, select

        from invterm.db import models as m
        uni = s.scalar(select(func.count()).select_from(m.Security).where(m.Security.in_universe.is_(True))) or 0
    if uni and len(table) < uni * 0.9:
        banner(f"Ranked from {len(table)} of {uni} stocks analysed so far. Run more scans on the Screener (SCRN) "
               "(each one covers the stocks not looked at for longest) to rank the whole universe.", "info")
    df.insert(0, "rank", range(1, len(df) + 1))
    st.caption(f"Ranked by score, then confidence. Based on analyses up to {age_text(table['as_of'].max())}; "
               "prices are as of each analysis. Labels are research classifications, not instructions.")
    if table.get("sample_data", pd.Series(dtype=bool)).fillna(False).any():
        banner("Some scores come from SAMPLE DATA and are not real assessments.", "sample")
    st.dataframe(df, hide_index=True, width="stretch", column_config={"rank": "#", **OPP_COLS}, height=480)
    research_picker(df, "opp")

    st.subheader("Fit with my portfolio")
    pick = st.selectbox("Idea", [f"{r.ticker} · {r.strategy}" for r in df.itertuples()], key="opp_fit")
    row = df.iloc[[f"{r.ticker} · {r.strategy}" for r in df.itertuples()].index(pick)]
    _fit(row)


def _fit(row):
    from invterm.portfolio.analysis import portfolio_limits
    from invterm.portfolio.valuation import value_portfolio
    from invterm.risk.portfolio_risk import candidate_impact

    ticker = row["ticker"]
    lo_hi = str(row["entry_range"]).split("–")
    entry = None
    try:
        entry = (float(lo_hi[0].replace(",", "")) + float(lo_hi[1].replace(",", ""))) / 2
    except (ValueError, IndexError):
        entry = row["price"]
    with data() as (s, ds):
        res = sizing_calculator("opp_size", s, ds, ticker, entry, row["stop"], row["target"], row["currency"],
                                row["sector"], "swing" if row["strategy"] == "Swing" else "long_term")
        v = value_portfolio(s, ds)
        if not v.total_base or res is None or not getattr(res, "ok", False):
            return
        table = latest_screen_table(s)
        held = table[table.get("held", False) == True] if len(table) else table  # noqa: E712
        pre = "lt" if row["strategy"] == "Long-term" else "swing"
        held_scores = {r["ticker"]: {"score": r.get(f"{pre}_score"), "label": r.get(f"{pre}_label"),
                                     "rr": r.get(f"{pre}_rr")} for _, r in held.iterrows()}
        sec = row["sector"]
        imp = candidate_impact(v, ds, ticker, res.capital_required, sec, None, row["currency"], row["score"],
                               row["rr"], held_scores, portfolio_limits(s))
    c = st.columns(4)
    c[0].metric("Verdict", imp.verdict)
    c[1].metric("Weight after", f"{imp.weight_after_pct:.1f}%")
    c[2].metric("Sector after", f"{imp.sector_after_pct:.1f}%" if imp.sector_after_pct else "—")
    c[3].metric("Volatility", f"{imp.vol_before:.1%} → {imp.vol_after:.1%}" if imp.vol_before and imp.vol_after else "—")
    if imp.max_corr_with_holdings is not None:
        st.caption(f"Highest correlation with a holding: {imp.most_correlated_with} (ρ={imp.max_corr_with_holdings:.2f})")
    for b in imp.breaches:
        banner(b, "stale")
    for cmp in imp.comparison:
        banner(cmp["message"], "info")
