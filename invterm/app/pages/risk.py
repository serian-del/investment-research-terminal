"""RISK · Portfolio Risk: how much a bad day can cost, what past crashes would do to today's holdings, and
what-if shocks you set yourself."""
from __future__ import annotations

import time

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from invterm.app import charts, ui
from invterm.app.common import data, money, page_title
from invterm.app.theme import DOWN, UP
from invterm.app.views import switch
from invterm.risk import var as V

VIEWS = ["Value at risk", "Crash replays", "What-if shocks"]
TTL = 30 * 60


def _load(force: bool = False) -> dict:
    hit = st.session_state.get("_risk_cache")
    if hit and not force and time.time() - hit["at"] < TTL:
        return hit
    from invterm.portfolio.valuation import value_portfolio

    with st.spinner("Loading price history back to 2007 (slow the first time, quick after)…"), data() as (s, ds):
        v = value_portfolio(s, ds)
        pos = V.positions_from(v.holdings)
        prices, fx = V.load_prices(ds, pos) if pos else ({}, None)
        from invterm.terminal import security as sec

        for p in pos:  # a holding typed in by hand has no sector stored: ask the quote source once
            if not p.fund and not p.sector:
                p.sector = (sec.info(p.ticker) or {}).get("sector") or ""
        base = v.base_currency
        cash = float(v.cash_base or 0)
    rets = V.returns_frame(prices, pos, fx)
    out = {"at": time.time(), "pos": pos, "prices": prices, "fx": fx, "rets": rets, "base": base, "cash": cash,
           "report": V.var_report(rets, pos), "betas": V.betas(rets, prices.get(V.MARKET))}
    st.session_state["_risk_cache"] = out
    return out


def value_at_risk(d: dict):
    rep, base = d["report"], d["base"]
    if not rep.var:
        for n in rep.notes:
            st.info(n)
        return
    k = st.columns(5)
    ui.tile("Bad day (1 in 20)", money(rep.var[(95, 1)], base, 0),
            f"{rep.var[(95, 1)] / rep.covered:.1%} of holdings", key="risk_var95", container=k[0],
            open=("riskdays", {}), delta_color="off", delta_arrow="off",
            help="1-day value at risk at 95%: on 19 days out of 20 the loss was smaller than this. Click for "
                 "the worst days themselves.")
    ui.tile("Very bad day (1 in 100)", money(rep.var[(99, 1)], base, 0),
            f"{rep.var[(99, 1)] / rep.covered:.1%} of holdings", key="risk_var99", container=k[1],
            open=("riskdays", {}), delta_color="off", delta_arrow="off")
    k[2].metric("Bad fortnight (1 in 20)", money(rep.var[(95, 10)], base, 0), "10 trading days", delta_color="off",
                delta_arrow="off")
    k[3].metric("Average of the worst days", money(rep.shortfall[95], base, 0), "beyond the 1-in-20 line",
                delta_color="off", delta_arrow="off",
                help="Expected shortfall: when the bad day comes, this is the typical size of it.")
    k[4].metric("Yearly swing", f"{rep.volatility:.0%}" if rep.volatility else "—", "volatility", delta_color="off",
                delta_arrow="off")
    left, right = st.columns([1.5, 1])
    with left:
        ui.panel_head("TODAY'S HOLDINGS ON EVERY PAST DAY · profit or loss in pounds")
        pnl = rep.pnl
        fig = go.Figure(go.Histogram(x=pnl, nbinsx=60, marker_color=charts.ACCENT, opacity=0.85,
                                     hovertemplate="%{x}<br>%{y} days<extra></extra>"))
        for conf, col in ((95, ui.AMBER), (99, DOWN)):
            fig.add_vline(x=-rep.var[(conf, 1)], line=dict(color=col, dash="dot", width=1.4),
                          annotation_text=f"1 in {100 // (100 - conf)}", annotation_font_color=col)
        charts._layout(fig, 320, legend=False)
        fig.update_layout(hovermode="closest", bargap=0.02)
        fig.update_xaxes(tickprefix="£")
        st.plotly_chart(fig, width="stretch", key="risk_hist")
        w, b = rep.worst_day, rep.best_day
        if st.button("Show the worst days, holding by holding", key="risk_days_btn"):
            ui.request_open("riskdays", {})
            st.rerun()
        st.caption(f"Worst day in the sample: {w[0]:%d %b %Y}, {money(w[1], base, 0)}. Best: {b[0]:%d %b %Y}, "
                   f"{money(b[1], base, 0)}. A bell-curve estimate of the 1-in-20 day gives "
                   f"{money(rep.normal_var95, base, 0)}; real markets have fatter tails than that.")
    with right:
        ui.panel_head("WHERE THE RISK COMES FROM", right="click a row")
        c = rep.contributions.rename(columns={"ticker": "Ticker", "value": "Value £", "weight_pct": "Share of money %",
                                              "risk_pct": "Share of risk %", "volatility_pct": "Yearly swing %"})
        ui.grid(ui.styled(c, signed=[], dp={"Value £": 0, "Share of money %": 0, "Share of risk %": 0,
                                            "Yearly swing %": 0}), key="risk_contrib", kind="security",
                ticker_col="Ticker")
        top = rep.contributions.iloc[0]
        if top["risk_pct"] and top["risk_pct"] > top["weight_pct"] * 1.25:
            st.caption(f"{top['ticker']} is {top['weight_pct']:.0f}% of the money but {top['risk_pct']:.0f}% of the "
                       "risk: it moves more, and more often with everything else, than its size suggests.")
    for n in rep.notes:
        st.caption(n)


def crash_replays(d: dict):
    summary, detail = V.stress_table(d["pos"], d["prices"], d["fx"])
    base = d["base"]
    ui.panel_head("PAST CRASHES APPLIED TO WHAT YOU HOLD TODAY", right="in pounds · click a row for the replay")
    if not len(summary) or not len(detail):
        st.info("No price history reaches back far enough to replay these events.")
        return
    d_ = summary.dropna(subset=["pct"]).iloc[::-1]
    fig = go.Figure(go.Bar(x=d_["pct"], y=d_["event"], orientation="h",
                           marker_color=[DOWN if v < 0 else UP for v in d_["pct"]],
                           text=[f"{v:+.1f}%  ·  {money(p, base, 0)}" for v, p in zip(d_["pct"], d_["pounds"])],
                           textposition="inside", insidetextanchor="end", textfont=dict(color="#111", size=12),
                           hovertemplate="%{y}: %{x:+.1f}%<extra></extra>"))
    charts._layout(fig, 260, legend=False)
    fig.update_layout(hovermode="closest", bargap=0.3)
    fig.update_xaxes(ticksuffix="%")
    st.plotly_chart(fig, width="stretch", key="risk_stress_fig")
    out = pd.DataFrame({"Event": summary["event"], "From": summary["from"].map(lambda x: f"{x:%d %b %Y}"),
                        "To": summary["to"].map(lambda x: f"{x:%d %b %Y}"), "What happened": summary["what"],
                        "Your holdings %": summary["pct"], "In pounds": summary["pounds"],
                        "Pound vs dollar %": summary["pound_vs_dollar_pct"],
                        "Measured with a stand-in": summary["stand_ins"]})
    ui.grid(ui.styled(out, signed=["Your holdings %", "In pounds", "Pound vs dollar %"],
                      dp={"In pounds": 0, "Your holdings %": 1, "Pound vs dollar %": 1}),
            key="risk_stress_tbl", kind="crash", payloads=[{"event": e} for e in summary["event"]],
            column_config={"What happened": st.column_config.TextColumn(width="large")})
    st.caption("Click a crash to follow today's holdings through it day by day, holding by holding, and to see "
               "how long the recovery took.")
    worst = summary.loc[summary["pounds"].idxmin()]
    st.caption(f"The worst of these for today's holdings is the {worst['event'].lower()}: "
               f"{money(worst['pounds'], base, 0)} ({worst['pct']:+.0f}%). A fund that did not exist at the time "
               "is measured with the index it tracks. When shares fall the pound often falls too, which cushions "
               "dollar assets for a UK investor; that is included. Cash is left out. The next crash will not look "
               "like any of these.")


def what_if(d: dict):
    base, pos = d["base"], d["pos"]
    names = [s.name for s in V.SCENARIOS] + ["My own"]
    pick = st.segmented_control("Scenario", names, default=names[0], key="risk_scn",
                                label_visibility="collapsed") or names[0]
    if pick == "My own":
        c = st.columns(3)
        mk = c[0].slider("World shares %", -60, 40, -20, key="risk_mk")
        fx = c[1].slider("Pound against the dollar %", -25, 25, 0, key="risk_fx",
                         help="Plus means a stronger pound, which lowers the value of dollar assets in pounds.")
        tech = c[2].slider("Technology shares you hold directly %", -80, 60, -20, key="risk_tech")
        sc = V.Scenario("My own", mk, fx, {"Technology": tech}, "Your own numbers")
    else:
        sc = next(s for s in V.SCENARIOS if s.name == pick)
    res = V.shock(pos, sc, d["betas"])
    total = float(res["now"].sum())
    loss = float(res["pounds"].sum())
    k = st.columns(4)
    k[0].metric("Holdings now", money(total, base, 0))
    k[1].metric("After the shock", money(total + loss, base, 0), f"{loss / total:+.1%}" if total else None)
    k[2].metric("Change in pounds", money(loss, base, 0))
    k[3].metric("Cash (unchanged)", money(d["cash"], base, 0))
    ui.panel_head(f"{sc.name.upper()} · {sc.what}", right="click a row")
    out = res.rename(columns={"ticker": "Ticker", "now": "Now £", "price_move_pct": "Price move %", "how": "Why",
                              "dollar_share_pct": "In dollars %", "after": "After £", "pounds": "Change £"})
    ui.grid(ui.styled(out, signed=["Price move %", "Change £"],
                      dp={"Now £": 0, "After £": 0, "Change £": 0, "Price move %": 0, "In dollars %": 0}),
            key="risk_shock_tbl", kind="security", ticker_col="Ticker")
    st.caption("A fund follows the market one for one. A single share moves by its own sensitivity to the market "
               "over the last three years (the Why column shows it), unless the scenario names "
               "its sector. \"In dollars\" is how much of the holding is priced in dollars underneath: a "
               "London-listed S&P 500 fund is quoted in pounds but is 100% dollar assets. These are rules of thumb, "
               "not forecasts.")


def render():
    ui.apply_theme()
    page_title("Portfolio Risk")
    a, b = st.columns([6, 1], vertical_alignment="center")
    with a:
        view = switch("risk", VIEWS)
    force = b.button("Reload prices", key="risk_reload", width="stretch")
    d = _load(force)
    if not d["pos"]:
        st.info("No priced holdings yet. Add holdings on Holdings & Import (HOLD) and this page fills in.")
        return
    {"Value at risk": value_at_risk, "Crash replays": crash_replays, "What-if shocks": what_if}[view](d)
