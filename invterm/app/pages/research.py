"""Research Reports: the 27-point report for any stock, with charts, sizing and history.

Reports are stored each time a stock is analysed; older reports stay as they were.
"""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import streamlit as st
from sqlalchemy import select

from invterm.app import charts
from invterm.app.common import banner, data, db, pill, setup_page
from invterm.app.widgets import sizing_calculator
from invterm.db import models as m


def _history(s, ticker: str) -> list[m.ResearchReport]:
    return list(s.scalars(select(m.ResearchReport).where(m.ResearchReport.ticker == ticker)
                          .order_by(m.ResearchReport.created_at.desc()).limit(30)))


def render():
    setup_page("Research Reports")
    c = st.columns([2, 1, 1, 1])
    default = st.session_state.get("research_ticker") or st.query_params.get("ticker", "")
    ticker = c[0].text_input("Ticker (Yahoo symbol: AAPL, SHEL.L, ASML.AS, SAP.DE)", value=default).upper().strip()
    strat_opt = {"Best fit": None, "Long-term": "long_term", "Swing": "swing"}
    pre = {v: k for k, v in strat_opt.items()}.get(st.session_state.get("research_strategy"), "Best fit")
    strat = strat_opt[c[1].selectbox("Strategy", list(strat_opt), index=list(strat_opt).index(pre))]
    go = c[2].button("Analyse now", type="primary", width="stretch", disabled=not ticker,
                     help="Fetches fresh data, scores the stock and stores a new report.")
    if not ticker:
        with db() as s:
            recent = s.execute(select(m.ResearchReport.ticker, m.ResearchReport.strategy, m.ResearchReport.created_at)
                               .order_by(m.ResearchReport.created_at.desc()).limit(25)).all()
        if recent:
            st.markdown("**Recent reports**")
            rdf = pd.DataFrame(recent, columns=["ticker", "strategy", "created"])
            st.dataframe(rdf, hide_index=True, width="stretch")
            pick = st.selectbox("Open", list(dict.fromkeys(rdf["ticker"])))
            if st.button("Open report"):
                st.session_state["research_ticker"] = pick
                st.rerun()
        else:
            st.info("Enter a ticker and press Analyse now.")
        return
    st.session_state["research_ticker"] = ticker

    if go:
        from invterm.portfolio.service import active_holdings
        from invterm.research.analyzer import analyze
        from invterm.research.report import save_report

        with data() as (s, ds), st.spinner(f"Analysing {ticker}…"):
            sa = analyze(s, ds, ticker, held_tickers={h.ticker for h in active_holdings(s)})
            if sa.price is None and sa.fm is None:
                st.error(f"No data found for {ticker}: " + "; ".join(sa.errors[:3]))
                return
            for st_ in ("long_term", "swing"):
                if (sa.lt_score if st_ == "long_term" else sa.swing_score) is not None:
                    save_report(s, sa, st_)
    with db() as s:
        hist = _history(s, ticker)
        reports = [(h.id, h.created_at, h.strategy, h.report, h.markdown) for h in hist]
    if not reports:
        st.info(f"No stored report for {ticker}. Press Analyse now.")
        return
    best = None
    if strat:
        best = next((r for r in reports if r[2] == strat), None)
    if best is None:  # most recent run, best-scoring strategy
        latest_t = reports[0][1]
        same = [r for r in reports if abs((r[1] - latest_t).total_seconds()) < 300]
        best = max(same, key=lambda r: r[3].get("score") or -1)
    rid, created, rstrat, rep, md = best
    _render_report(rep, created)
    _chart_and_tools(ticker, rep)
    with st.expander(f"Report history ({len(reports)})"):
        hdf = pd.DataFrame([{"id": r[0], "created": r[1], "strategy": r[2], "label": r[3].get("label"),
                             "score": r[3].get("score"), "confidence": r[3].get("confidence")} for r in reports])
        st.dataframe(hdf, hide_index=True, width="stretch")
        st.caption("Earlier reports are kept exactly as written, so past calls can be checked against outcomes.")
    st.download_button("Download report (Markdown)", md.encode(), f"{ticker}_{rstrat}_{created:%Y%m%d}.md",
                       "text/markdown")


def _render_report(rep: dict, created):
    if rep.get("sample_data"):
        banner("SAMPLE DATA: synthetic report, not for decisions.", "sample")
    if rep.get("price_stale"):
        banner("Live price unavailable when this report was made: the last verified price and time are shown.",
               "stale")
    h = st.columns([3, 1, 1, 1])
    h[0].markdown(f"### {rep['ticker']} · {rep.get('name') or ''}")
    h[1].markdown(pill(rep.get("label")) + f" <span class='muted'>{rep['strategy'].replace('_', '-')}</span>",
                  unsafe_allow_html=True)
    h[2].metric("Score", f"{rep['score']:.0f}/100" if rep.get("score") is not None else "—")
    h[3].metric("Confidence", rep.get("confidence") or "—")
    st.caption(f"Report created {created:%Y-%m-%d %H:%M} UTC. {rep['disclaimer']}")
    a, b = st.columns(2)
    a.markdown("**Why it could work**\n" + "\n".join(f"- {x}" for x in rep["attractive"][:6]) if rep["attractive"]
               else "**Why it could work**\n- no strong positives identified")
    b.markdown("**Why it could fail**\n" + "\n".join(f"- {x}" for x in rep["could_fail"][:6]) if rep["could_fail"]
               else "**Why it could fail**\n- none identified (treat with caution)")
    secs = rep["sections"]
    groups = [("Snapshot", range(0, 6)), ("Analysis", range(6, 9)), ("Scenarios", range(9, 14)),
              ("Plan", range(14, 22)), ("Risks & evidence", range(22, 27))]
    tabs = st.tabs([g for g, _ in groups])
    for tab, (_, idx) in zip(tabs, groups):
        with tab:
            for i in idx:
                sct = secs[i]
                body = sct["body"]
                st.markdown(f"**{sct['n']}. {sct['title']}**")
                if isinstance(body, list):
                    st.markdown("\n".join(f"- {x}" for x in body))
                else:
                    st.markdown(str(body))


def _chart_and_tools(ticker: str, rep: dict):
    from invterm.research.levels import long_term_levels  # noqa: F401 (keeps import graph explicit)

    with data() as (s, ds):
        df, prov, _ = ds.get_history(ticker, start=date.today() - timedelta(days=730), refresh=False)
        rec = s.scalars(select(m.Recommendation).where(m.Recommendation.ticker == ticker,
                                                       m.Recommendation.strategy == rep["strategy"],
                                                       m.Recommendation.portfolio_action.is_(None))
                        .order_by(m.Recommendation.created_at.desc()).limit(1)).first()
        score = s.scalars(select(m.StockScore).where(m.StockScore.ticker == ticker,
                                                     m.StockScore.strategy == rep["strategy"])
                          .order_by(m.StockScore.scored_at.desc()).limit(1)).first()
        levels = {"entry_low": rec.entry_low, "entry_high": rec.entry_high, "stop": rec.stop,
                  "target": rec.target} if rec else {}
        lv_meta = (rec.id, rec.price_at_rec, rec.currency, rec.score) if rec else None
        cats = score.categories if score else {}
        sec = s.get(m.Security, ticker)
        sector = sec.sector if sec else None
    g = st.columns([3, 1])
    if len(df):
        g[0].plotly_chart(charts.price_chart(df, f"{ticker} daily ({prov.source if prov else 'stored'})", levels),
                          width="stretch")
    else:
        g[0].caption("No stored price history (analyse first).")
    if cats:
        g[1].plotly_chart(charts.score_bars(cats, height=460), width="stretch")

    t1, t2 = st.tabs(["Position sizing", "Track this idea"])
    with t1:
        with data() as (s, ds):
            mid = (levels["entry_low"] + levels["entry_high"]) / 2 if levels.get("entry_low") and levels.get("entry_high") else None
            if lv_meta and levels.get("stop") and (mid is None or levels["stop"] >= mid):
                mid = lv_meta[1]  # stop is a review level below today's price: size from the current price
            sizing_calculator("rs_size", s, ds, ticker, mid, levels.get("stop"), levels.get("target"),
                              lv_meta[2] if lv_meta else None, sector, rep["strategy"])
    with t2:
        from invterm.research import watchlists as wlmod
        from invterm.trades import service as ts

        with db() as s:
            lists = {w.name: w.id for w in s.scalars(select(m.Watchlist))}
        c = st.columns([2, 1])
        wl = c[0].selectbox("Watchlist", list(lists))
        if c[1].button("Add to watchlist", width="stretch"):
            with db() as s:
                wlmod.add_item(s, s.get(m.Watchlist, lists[wl]), ticker, price=lv_meta[1] if lv_meta else None)
            st.success(f"Added {ticker} to {wl}.")
        if lv_meta and levels.get("stop"):
            st.caption("A hypothetical trade follows this recommendation as a paper position, so its outcome can be "
                       "measured. It never affects your actual portfolio figures.")
            if st.button("Track as hypothetical trade at the recommendation price"):
                with db() as s:
                    try:
                        entry = lv_meta[1]
                        ts.open_trade(s, "hypothetical", ticker, rep["strategy"], date.today(), entry,
                                      round(1000 / entry, 6) if entry else 1, lv_meta[2] or "USD",
                                      levels["stop"] if levels["stop"] < entry else None, levels.get("target"),
                                      thesis="; ".join(rep["attractive"][:3]), recommendation_id=lv_meta[0],
                                      score_at_entry=lv_meta[3], origin="manual")
                        st.success("Hypothetical trade recorded (notional 1,000 in trading currency).")
                    except ts.TradeError as exc:
                        st.error(str(exc))
