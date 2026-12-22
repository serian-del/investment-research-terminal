"""Long-Term Investments: quality, growth and valuation ranking; long-term holdings review."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from invterm.app.common import age_text, banner, data, db, research_picker, setup_page
from invterm.research.screener import load_screen

COLS = {
    "ticker": "Ticker", "name": "Company", "sector": "Sector", "region": "Region",
    "price": st.column_config.NumberColumn("Price", format="%.2f"), "currency": "Ccy",
    "lt_score": st.column_config.ProgressColumn("Score", min_value=0, max_value=100, format="%.0f"),
    "lt_label": "Label", "lt_confidence": "Conf.", "valuation_label": "Valuation",
    "fair_value": st.column_config.NumberColumn("Fair value", format="%.2f"),
    "upside": st.column_config.NumberColumn("Upside", format="percent"),
    "lt_entry_low": st.column_config.NumberColumn("Entry lo", format="%.2f"),
    "lt_entry_high": st.column_config.NumberColumn("Entry hi", format="%.2f"),
    "lt_target": st.column_config.NumberColumn("Target", format="%.2f"),
    "roic": st.column_config.NumberColumn("ROIC", format="percent"),
    "revenue_cagr_3y": st.column_config.NumberColumn("Rev CAGR", format="percent"),
    "operating_margin": st.column_config.NumberColumn("Op margin", format="percent"),
    "fcf_yield": st.column_config.NumberColumn("FCF yld", format="percent"),
    "net_debt_to_ebitda": st.column_config.NumberColumn("ND/EBITDA", format="%.1f"),
    "dividend_yield": st.column_config.NumberColumn("Div yld", format="percent"), "styles": "Styles",
}


def render():
    setup_page("Long-Term Investments")
    st.caption("Ranked on financial quality, growth, valuation, moat, balance sheet, management, outlook and "
               "dividends. Short-term weakness alone never turns a long-term holding into a sell.")
    t1, t2 = st.tabs(["Ideas", "My long-term holdings"])
    with t1:
        with db() as s:
            df, meta = load_screen(s)
        if df.empty or "lt_score" not in df:
            st.info("No scan yet. Run one on the Screener (SCRN).")
        else:
            c = st.columns(3)
            only_under = c[0].toggle("Model says undervalued", value=False)
            min_conf = c[1].selectbox("Minimum confidence", ["low", "medium", "high"], index=1)
            styles = c[2].multiselect("Style", ["Quality compounder", "Growth", "Value", "Dividend", "Turnaround"])
            d = df[df["lt_score"].notna()].copy()
            rank = {"low": 0, "medium": 1, "high": 2}
            d = d[d["lt_confidence"].map(rank).fillna(0) >= rank[min_conf]]
            if only_under:
                d = d[d["upside"].fillna(-1) > 0.15]
            if styles:
                d = d[d["styles"].fillna("").apply(lambda x: any(s_ in x for s_ in styles))]
            d = d.sort_values("lt_score", ascending=False)
            st.caption(f"Scan {age_text(meta.get('run_at'))}. Fair values are model estimates with stated "
                       "assumptions (see each research page), not market prices.")
            st.dataframe(d[[c for c in COLS if c in d]], hide_index=True, width="stretch", column_config=COLS,
                         height=480)
            research_picker(d, "lt")
    with t2:
        if st.button("Review my holdings now", help="Re-analyses each holding (uses the network)."):
            from invterm.portfolio.review import run_portfolio_review

            with data() as (s, ds), st.spinner("Reviewing holdings…"):
                rv = run_portfolio_review(s, ds)
            st.session_state["lt_review"] = [
                {"ticker": r.ticker, "strategy": r.strategy, "action": r.action, "score": r.score, "label": r.label,
                 "confidence": r.confidence, "change": r.score_change, "flags": "; ".join(r.flags),
                 "alternatives": ", ".join(r.better_alternatives), "why": "; ".join(r.reasons)} for r in rv.reviews]
            st.session_state["lt_cash"] = (rv.cash.target_cash_pct, rv.cash.current_cash_pct, rv.cash.reasons)
        rows = st.session_state.get("lt_review")
        if rows:
            d = pd.DataFrame(rows)
            st.dataframe(d, hide_index=True, width="stretch",
                         column_config={"score": st.column_config.NumberColumn("Score", format="%.0f"),
                                        "change": st.column_config.NumberColumn("Δ since first", format="%+.0f")})
            tgt, cur, why = st.session_state["lt_cash"]
            banner(f"Suggested cash {tgt:.0f}% (now {cur:.0f}%): " + "; ".join(why), "info")
            st.caption("ADD / HOLD / TRIM / EXIT / REVIEW are portfolio actions for positions you hold. They are "
                       "suggestions to consider, never orders.")
        else:
            st.caption("Press the button to review each holding against its strategy.")
