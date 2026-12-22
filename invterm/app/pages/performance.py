"""Performance Analytics: actual portfolio vs benchmarks, risk, and trade results.
Hypothetical results are shown in their own section and never blended in."""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import streamlit as st

from invterm.app import charts, ui
from invterm.app.common import banner, data, db, setup_page
from invterm.portfolio import performance as perf
from invterm.portfolio.analysis import portfolio_limits
from invterm.portfolio.valuation import value_portfolio
from invterm.risk.portfolio_risk import analyse_portfolio


def render():
    setup_page("Performance Analytics")
    c = st.columns([3, 1])
    if c[1].button("Update benchmarks & snapshot", help="Downloads benchmark history and records today's value."):
        with data() as (s, ds), st.spinner("Updating…"):
            out = perf.update_benchmarks(s, ds)
            v = value_portfolio(s, ds)
            if v.total_base:
                perf.take_snapshot(s, v)
        st.success("; ".join(f"{k}: {v_}" for k, v_ in out.items()))

    with data() as (s, ds):
        v = value_portfolio(s, ds)
        if v.total_base and perf.benchmark_frame(s).empty and not st.session_state.get("_bench_tried"):
            st.session_state["_bench_tried"] = True  # first visit: fetch the benchmarks once, without being asked
            with st.spinner("Downloading benchmark history (first time only)…"):
                perf.update_benchmarks(s, ds)
        snaps = perf.snapshot_series(s)
        twr, twr_label, twr_notes = perf.portfolio_track(s)
        actual = len(twr) + 1 >= perf.MIN_SNAPSHOTS
        cmp = perf.benchmark_comparison(s, ds, v) if v.total_base else pd.DataFrame()
        bf = perf.benchmark_frame(s, date.today() - timedelta(days=370))
        bt = perf.current_holdings_backtest(v, ds) if not actual and v.total_base else pd.Series(dtype=float)
        local_bf = perf.benchmark_frame(s, date.today() - timedelta(days=380), in_base=False)
        spx = local_bf["S&P 500"].dropna() if "S&P 500" in local_bf else None
        if spx is not None:
            spx.index = pd.to_datetime(spx.index)
        risk = analyse_portfolio(v, ds, portfolio_limits(s), benchmark=spx) if v.total_base else None

    if v.total_base:
        _report_card(v)

    st.subheader("Portfolio vs benchmarks")
    local = list(bf.attrs.get("local", [])) if len(bf) else []
    if cmp.empty:
        st.info("Record holdings and press Update to compare against the S&P 500, NASDAQ-100, FTSE 100, MSCI World "
                "and STOXX 600.")
    else:
        if not actual:
            banner(f"Only {len(snaps)} daily snapshot(s) so far. Until there are {perf.MIN_SNAPSHOTS}, the portfolio "
                   "line is a HYPOTHETICAL backtest of today's holdings (as if held all year, no trades).", "info")
        ui.table(cmp, pct=list(cmp.columns), signed=list(cmp.columns), index=True, pct_scale=100)
        st.caption("All returns in GBP, dividends reinvested, at each day's own exchange rate"
                   + (f" (except {', '.join(local)}: local currency, press Update to convert)." if local else ".")
                   + (" Your return is time-weighted from the positions in each daily snapshot, so deposits and "
                      "withdrawals do not count as gains or losses." if actual else ""))
        for n in twr_notes:
            st.caption(n)
    if len(bf):
        norm = bf.ffill().dropna(how="all")
        norm = norm / norm.bfill().iloc[0] - 1
        if actual:
            t = twr.copy()
            t.index = pd.to_datetime(t.index)
            t = t[t.index >= pd.Timestamp(norm.index[0])]
            if len(t):  # rebased to the start of the chart window so every line starts at 0
                first = twr[[pd.Timestamp(d) < pd.Timestamp(norm.index[0]) for d in twr.index]]
                base_level = 1 + (first.iloc[-1] if len(first) else 0.0)
                norm["Portfolio (actual)"] = ((1 + t) / base_level - 1).reindex(pd.to_datetime(norm.index)).ffill().values
        elif len(bt):
            b = bt / bt.iloc[0] - 1
            b.index = pd.to_datetime(b.index).date
            norm["Current holdings (hypothetical)"] = b.reindex(norm.index).ffill()
        st.plotly_chart(charts.lines(norm, "Cumulative return, last 12 months (GBP)", pct=True), width="stretch")
    if len(snaps) >= 2:
        st.plotly_chart(charts.lines(snaps[["total", "invested", "cash"]], "Recorded portfolio value (GBP)",
                                     money=True), width="stretch")

    st.subheader("Risk")
    if risk is None or not risk.exposures:
        st.caption("No holdings to analyse.")
    else:
        k = st.columns(4)
        year = ("portfolio", {"view": "Performance", "range": "1Y"})
        ui.tile("Volatility (ann.)", f"{risk.volatility_annual:.1%}" if risk.volatility_annual else "—",
                key="pr_vol", container=k[0], open=year)
        ui.tile("1-day VaR 95%", f"£{risk.var_95_1d:,.0f}" if risk.var_95_1d else "—", key="pr_var",
                container=k[1], goto="risk")
        ui.tile("Max drawdown 1y", f"{risk.max_drawdown_1y:.1%}" if risk.max_drawdown_1y is not None else "—",
                key="pr_dd", container=k[2], open=year)
        ui.tile("Beta", f"{risk.beta:.2f}" if risk.beta is not None else "—", key="pr_beta", container=k[3],
                open=year)
        for cc in risk.concentration:
            banner(cc["message"], "warn")
        g = st.columns(2)
        lim = portfolio_limits_cached()
        g[0].plotly_chart(charts.hbar(risk.exposures.get("sector", {}), "Sector exposure (funds looked through)",
                                      limit=lim.get("max_sector_pct")), width="stretch")
        g[1].plotly_chart(charts.hbar(risk.exposures.get("region", {}), "Geography (funds looked through)",
                                      limit=lim.get("max_country_pct")), width="stretch")
        if risk.correlation is not None and len(risk.correlation) > 1:
            st.plotly_chart(charts.heatmap(risk.correlation), width="stretch")
        slow = [x for x in (risk.liquidity or []) if (x.get("days_to_exit_at_10pct_adv") or 0) >= 0.1]
        if slow:
            st.dataframe(pd.DataFrame(slow), hide_index=True,
                         column_config={"ticker": "Ticker", "days_to_exit_at_10pct_adv": st.column_config.NumberColumn(
                             "Days to sell at 10% of avg daily volume", format="%.2f")})
        elif risk.liquidity:
            st.caption("Liquidity: every holding could be sold within a day at under 10% of its average daily volume.")
        for n in risk.notes:
            st.caption(n)
        st.caption("Crash replays, what-if shocks and risk with currency moves included are on Portfolio Risk (RISK).")

    st.caption("Results of your own trades (win rate, average win and loss, by strategy) are on the Trade Journal "
               "(TRAD), and the test of the swing rules that matches the live setups is on the Swing Desk (SWNG), "
               "Backtest tab.")
    with st.expander("Strategy lab: test the swing rules on past prices with your own settings"):
        backtest_section()


def portfolio_limits_cached() -> dict:
    with db() as s:
        return portfolio_limits(s)


def backtest_section():
    """Simulated strategy test. Results stay here, separate from your actual and hypothetical trades."""
    from datetime import date as _d

    from invterm.backtest.engine import CostModel, RiskParams, SwingParams
    from invterm.backtest.service import recent_runs, run_and_store
    from invterm.portfolio.analysis import portfolio_limits
    from invterm.research.screener import load_screen

    st.caption("Tests the swing rules on past prices: signals at the close, fills at the next open, costs charged, "
               "1% risk per trade and the 15% position cap. Walk-forward picks parameters on one window and tests "
               "them on the next, unseen one. Simulated results never mix with your actual or tracked trades.")
    with db() as s:
        df, _ = load_screen(s)
        lim = portfolio_limits(s)
        from invterm.portfolio.service import active_holdings

        held = [h.ticker for h in active_holdings(s)]
    default = ", ".join((held + list(df["ticker"].head(15)) if len(df) else held)[:20]) or "AAPL, MSFT, GOOGL"
    with st.form("bt"):
        tickers = st.text_area("Tickers", value=default, help="Comma separated. Include names that later fell or "
                                                              "were delisted where you can, to limit survivorship bias.")
        c = st.columns(4)
        start = c[0].date_input("Start", value=_d(_d.today().year - 3, 1, 1))
        end = c[1].date_input("End", value=_d.today())
        cap = c[2].number_input("Simulation capital (£)", min_value=100.0, value=10_000.0, step=500.0,
                                help="A hypothetical amount for the simulation only.")
        mode = c[3].selectbox("Mode", ["single", "walk_forward"],
                              format_func={"single": "Single run", "walk_forward": "Walk-forward"}.get)
        c = st.columns(4)
        comm = c[0].number_input("Commission per order (£)", min_value=0.0, value=0.0, step=0.5)
        comm_pct = c[1].number_input("Commission %", min_value=0.0, value=0.0, step=0.05, format="%.2f")
        spread = c[2].number_input("Spread + slippage (bps/side)", min_value=0.0, value=10.0, step=1.0)
        fxfee = c[3].number_input("FX fee % (non-GBP)", min_value=0.0, value=0.25, step=0.05, format="%.2f")
        c = st.columns(4)
        lb = c[0].selectbox("Breakout lookback", [20, 55], index=0)
        stopm = c[1].selectbox("Stop (×ATR)", [2.0, 2.5, 3.0], index=0)
        tgt = c[2].selectbox("Target (R)", [2.0, 2.5, 3.0], index=1)
        mx = c[3].number_input("Max open positions", min_value=1, max_value=20, value=6)
        go = st.form_submit_button("Run backtest", type="primary")
    if go:
        tl = [x.strip().upper() for x in tickers.replace("\n", ",").split(",") if x.strip()]
        costs = CostModel(commission_fixed=comm, commission_pct=comm_pct / 100, half_spread_bps=spread / 2,
                          slippage_bps=spread / 2, fx_fee_pct=fxfee / 100)
        risk = RiskParams(risk_pct=lim["max_risk_per_trade_pct"], max_position_pct=lim["max_single_stock_pct"],
                          max_open=int(mx))
        try:
            with data() as (s, ds), st.spinner("Running…"):
                row, res, _ = run_and_store(s, ds, tl, start, end, cap, mode,
                                            SwingParams(breakout_lookback=lb, atr_stop_mult=stopm, target_r=tgt),
                                            risk, costs)
                st.session_state["bt_run"] = row.id
        except ValueError as exc:
            st.error(str(exc))
    with db() as s:
        runs = recent_runs(s, 15)
        sel = st.session_state.get("bt_run") or (runs[0].id if runs else None)
        run = next((r for r in runs if r.id == sel), None)
        if runs:
            sel = st.selectbox("Stored runs", [r.id for r in runs], index=[r.id for r in runs].index(sel),
                               format_func=lambda i: next(f"#{r.id} {r.created_at:%Y-%m-%d %H:%M} {r.kind} "
                                                          f"{r.params.get('start')}→{r.params.get('end')}"
                                                          for r in runs if r.id == i))
            run = next(r for r in runs if r.id == sel)
        if run is None:
            st.caption("No backtests yet.")
            return
        stats, eq, trades, folds, notes = run.stats, run.equity, run.trades, run.folds, run.notes or []
    for n in notes:
        banner(n, "sample" if n.startswith("SAMPLE") or "SURVIVORSHIP" in n else "info")
    k = st.columns(7)
    for col, (lab, key, fmt) in zip(k, [("Total return", "total_return_pct", "{:+.1f}%"), ("CAGR", "cagr_pct", "{:+.1f}%"),
                                        ("Max drawdown", "max_drawdown_pct", "{:.1f}%"), ("Sharpe", "sharpe", "{:.2f}"),
                                        ("Trades", "trades", "{:.0f}"), ("Win rate", "win_rate_pct", "{:.0f}%"),
                                        ("Costs paid", "costs_paid", "£{:,.0f}")]):
        val = stats.get(key)
        col.metric(lab, fmt.format(val) if val is not None else "—")
    if stats.get("benchmark_return_pct") is not None:
        st.caption(f"S&P 500 (SPY, buy and hold, no costs) over the same window: {stats['benchmark_return_pct']:+.1f}%. "
                   f"Average exposure {stats.get('avg_exposure_pct', 0):.0f}% invested.")
    if eq:
        e = pd.Series(eq)
        e.index = pd.to_datetime(e.index)
        st.plotly_chart(charts.lines(e.to_frame("Strategy equity (simulated)"), "Equity curve"), width="stretch")
    if folds:
        st.markdown("**Walk-forward folds** (parameters chosen on train, measured on test)")
        st.dataframe(pd.DataFrame([{"train": f["train"], "test": f["test"], **f["params"],
                                    "in-sample Sharpe": f["in_sample"].get("sharpe"),
                                    "out-of-sample return %": f["out_of_sample"].get("total_return_pct"),
                                    "out-of-sample trades": f["out_of_sample"].get("trades")} for f in folds]),
                     hide_index=True, width="stretch")
    if trades:
        st.markdown("**Simulated trades**")
        st.dataframe(pd.DataFrame(trades), hide_index=True, width="stretch", height=320)


# --------------------------------------------------------------------------- report card
VERDICT_PILL = {"ahead": "sb", "behind": "s", "mixed": "r", "in line": "h", "no data": "h"}


def _verdict_pill(verdict: str) -> str:
    from invterm.app.common import esc

    kind = next((v_ for k, v_ in VERDICT_PILL.items() if verdict.startswith(k)), "h")
    return f'<span class="pill pill-{kind}">{esc(verdict.upper())}</span>'


def _card_tile(col, row, base):
    from invterm.app.common import esc

    if row is None or row.you is None:
        col.markdown("—")
        return
    basis = {"actual": "your actual return", "actual (part)": f"your actual return, {row.note}",
             "hypothetical": "hypothetical: today's holdings, as if held then"}.get(row.basis, "")
    rows = [("You", f"{row.you * 100:+.2f}%")]
    for n, b in row.benchmarks.items():
        d = row.diff(n)
        rows.append((n, "n/a" if b is None else f"{b * 100:+.2f}%" + ("" if d is None else f"  (you {d:+.2f} pp)")))
    col.markdown(f"**{esc(row.label)}** &nbsp; {_verdict_pill(row.verdict)}", unsafe_allow_html=True)
    col.markdown(ui.kv(rows), unsafe_allow_html=True)
    col.caption(basis)


def _report_card(v):
    import plotly.graph_objects as go

    from invterm.app.theme import AMBER, INFO, MUTED
    from invterm.portfolio import report_card as rc

    st.subheader("Monthly report card")
    try:
        with data() as (s, ds), st.spinner("Marking the report card…"):
            card = rc.build_report_card(s, ds, v)
    except Exception as exc:  # noqa: BLE001 - the rest of the page still works
        st.caption(f"Report card unavailable right now: {type(exc).__name__}: {str(exc)[:120]}")
        return
    if not card.rows or all(r.you is None for r in card.rows):
        st.caption("Not enough price history yet for a report card.")
        return
    c = st.columns(3)
    _card_tile(c[0], card.latest, card.base)
    _card_tile(c[1], card.last_complete(), card.base)
    if card.since_start is not None and card.since_start.you is not None:
        _card_tile(c[2], card.since_start, card.base)
        gaps = [(n, rc.money_gap(v.total_base, card.since_start.you, b)) for n, b in card.since_start.benchmarks.items()]
        gaps = [(n, g) for n, g in gaps if g is not None]
        if gaps:
            c[2].caption("Against the same money in each fund, roughly: " + "; ".join(
                f"{n} {'+' if g >= 0 else '-'}£{abs(g):,.2f}" for n, g in gaps) + ".")
    else:
        c[2].markdown("**Since your record started**")
        c[2].caption("Your actual record begins with the first daily snapshot. The daily job records one each "
                     "evening; from then on the card uses what you really earned.")
    df = rc.card_frame(card)
    months = df[df["period"] != "Since your record started"]
    fig = go.Figure()
    for col_name, colour in [("you %", AMBER)] + [(f"{n} %", cl) for n, cl in zip(rc.CARD_BENCHMARKS, (INFO, MUTED))]:
        if col_name in months:
            fig.add_bar(x=months["period"].str.replace(" so far", "*"), y=months[col_name],
                        name=col_name.replace(" %", "").replace("you", "You"), marker_color=colour)
    charts._layout(fig, height=280)
    fig.update_layout(barmode="group", bargap=0.25, yaxis_ticksuffix="%", margin=dict(t=20))
    st.plotly_chart(fig, width="stretch", key="card_bars")
    show = df.rename(columns={"period": "Period", "you %": "You %", "verdict": "Verdict", "measured": "Measured"})
    pct_cols = [c_ for c_ in show.columns if c_.endswith("%")]
    pp_cols = [c_ for c_ in show.columns if c_.endswith("(pp)")]
    ui.table(show.set_index("Period"), pct=pct_cols, signed=pct_cols + pp_cols, dp={c_: 2 for c_ in pct_cols + pp_cols},
             index=True, column_config={"Verdict": st.column_config.TextColumn(width="medium"),
                                        "Measured": st.column_config.TextColumn(width="medium")})
    if len(card.attribution):
        st.markdown(f"**What moved it: {card.latest.label}**")
        attr = card.attribution.rename(columns={"ticker": "Ticker", "name": "Name", "return %": "Return %",
                                                "weight %": "Share of portfolio %", "added (pp)": "Added (pp)"})
        ui.table(attr, pct=["Return %", "Share of portfolio %"], signed=["Return %", "Added (pp)"],
                 dp={"Return %": 2, "Share of portfolio %": 1, "Added (pp)": 2})
        st.caption("Each holding's return in pounds over the period, its share of the portfolio at the start, and "
                   "the percentage points it added or took away. Based on today's holdings.")
    for n in card.notes:
        st.caption(n)
