"""Swing Trading: the swing pot, today's setups, open trades, the journal, the profit sweep and the backtest.

Research and alerts only. This page records what you did at Revolut; it cannot place an order.
"""
from __future__ import annotations

from datetime import date

import pandas as pd
import streamlit as st

from invterm.app import charts, ui
from invterm.app.common import age_text, banner, data, db, research_picker, setup_page
from invterm.app.widgets import sizing_calculator
from invterm.research.screener import load_screen
from invterm.swing import book as B
from invterm.trades import service as ts

SCREEN_COLS = ["ticker", "name", "price", "currency", "swing_score", "swing_label", "trend", "rsi14", "volume_ratio",
               "swing_entry_low", "swing_entry_high", "swing_stop", "swing_target", "swing_rr"]


def _age(iso) -> str:
    return age_text(pd.Timestamp(iso)) if iso else "never"


def render():
    setup_page("Swing Trading")
    with data() as (s, ds):
        from invterm.portfolio.valuation import value_portfolio

        bk = B.get_book(s)
        val = value_portfolio(s, ds)
        pot = B.pot_status(s, val, bk)
        bt = B.latest_backtest(s)
        sweep = B.sweep_status(s, bk)
        setups, meta = B.latest_setups(s)
        trades = ts.trades_frame(s, "actual")
        stats = B.journal_stats(s)
        plans = {t: B.held_plan(s, ds, t, bk, val) for t in bk["swing_tickers"]
                 if len(val.holdings) and t in set(val.holdings["ticker"])}
    st.caption(f"{bk['pot_pct']:g}% of your money is the swing pot, the rest stays in your long-term "
               f"funds. Each trade risks {bk['risk_per_trade_pct']:g}% of the pot, with at most {bk['max_open']} open at "
               "once. The app finds setups and alerts you; you place every trade yourself at Revolut.")
    m = st.columns(5)
    m[0].metric("Swing pot", f"£{pot.pot_size:,.0f}", f"{bk['pot_pct']:g}% of £{pot.total_portfolio:,.0f}", delta_color="off")
    m[1].metric("In swing positions", f"£{pot.in_positions:,.0f}")
    m[2].metric("Cash free to trade", f"£{pot.free:,.0f}")
    m[3].metric("Risk per trade", f"£{pot.risk_per_trade:,.0f}", f"{bk['risk_per_trade_pct']:g}% of the pot", delta_color="off")
    m[4].metric("Open trades", f"{pot.open_count} of {bk['max_open']}", f"{pot.slots} free", delta_color="off")
    for n in pot.notes:
        banner(n, "info")
    banner("What the rules did in the past: " + B.expectation_line(bt)
           + " Past results are not a promise; expect losing months.", "info")

    tabs = st.tabs(["Today's setups", "My swing trades", "Journal & profit sweep", "Backtest", "More ideas",
                    "Sizing", "Settings"])
    with tabs[0]:
        _setups(setups, meta, pot, bk)
    with tabs[1]:
        _my_trades(trades, plans, bk)
    with tabs[2]:
        _journal(trades, stats, sweep, bk)
    with tabs[3]:
        _backtest(bt, bk)
    with tabs[4]:
        _ideas()
    with tabs[5]:
        with data() as (s, ds):
            sizing_calculator("sw_size", s, ds, timeframe="swing")
    with tabs[6]:
        _settings(bk)


def _setups(df: pd.DataFrame, meta: dict, pot, bk: dict):
    c1, c2 = st.columns([1.2, 4])
    if c1.button("Scan for setups now", type="primary", width="stretch", key="sw_scan"):
        bar = st.progress(0.0, "Starting…")
        with data() as (s, ds):
            from invterm.portfolio.valuation import value_portfolio

            p = B.pot_status(s, value_portfolio(s, ds), bk)
            df = B.scan_setups(s, ds, bk, p, progress=lambda i, n, t: bar.progress(min(i / max(n, 1), 1.0), t))
            meta = {"run_at": pd.Timestamp.now("UTC").isoformat(), "checked": len(B.swing_universe(s, bk))}
        bar.empty()
    c2.caption(f"Last scan {_age(meta.get('run_at'))} · {meta.get('checked', 0)} shares checked · runs every evening "
               "and the best ones are sent to your phone")
    if not len(df):
        banner("No setup today. No trade is a valid outcome: the rules only fire a few times a month.", "info")
        return
    st.caption("A setup fires on today's close. The plan is to buy near the entry at the next open, set the stop at once, "
               "and sell at the target or the stop. These are exactly the rules the backtest measures.")
    fresh = df[~df["already_in_book"]] if "already_in_book" in df else df
    out = pd.DataFrame({
        "ticker": fresh["ticker"], "setup": fresh["setup"], "ccy": fresh["currency"], "entry": fresh["entry"],
        "stop": fresh["stop"], "target": fresh["target"], "reward:risk": fresh["rr"], "stop distance %": -fresh["risk_pct"],
        "plan size £": fresh.get("size_plan_cost_gbp"), "plan risk £": fresh.get("size_plan_risk_gbp"),
        "can buy now £": fresh.get("size_cost_gbp"), "limited by": fresh.get("size_binding"), "costs % (in+out)": fresh["cost_round_trip_pct"],
        "daily swing %": fresh["atr_pct"], "earnings soon": fresh["earnings"].fillna("")})
    ui.grid(ui.styled(out, signed=["stop distance %"], dp={"plan size £": 0, "plan risk £": 0, "can buy now £": 0, "reward:risk": 1}), key="sw_setups",
            height=min(36 * (len(out) + 1) + 4, 460))
    if pot.slots == 0:
        banner("All your trade slots are in use. Wait for one to close before taking a new setup.", "stale")
    elif pot.free < 20:
        banner("These setups can't be bought yet: the pot has no free cash.", "stale")
    if (fresh["earnings"].notna()).any():
        st.caption("Earnings soon: results can gap the price straight through a stop. Skipping these is the safer choice.")
    with st.expander("Record a setup you bought"):
        with st.form("sw_open", clear_on_submit=True):
            a, b, c, d = st.columns(4)
            t = a.selectbox("Ticker", list(fresh["ticker"]))
            sh = b.number_input("Shares bought", min_value=0.0, format="%.4f")
            px = c.number_input("Price paid", min_value=0.0, format="%.4f")
            fee = d.number_input("Fee", min_value=0.0, format="%.2f")
            if st.form_submit_button("Record swing trade") and sh > 0 and px > 0:
                r = fresh[fresh["ticker"] == t].iloc[0]
                with data() as (s, ds):
                    try:
                        risk = r["entry"] - r["stop"]
                        ts.open_trade(s, "actual", t, "swing", date.today(), px, sh, r["currency"], stop=px - risk,
                                      target=px + bk["rules"]["target_r"] * risk, fees=fee,
                                      entry_fx_to_base=B._fx(ds, r["currency"]), thesis=f"{r['setup']} setup")
                        st.success(f"Recorded {t}. Stop and target alerts are now active.")
                    except ts.TradeError as exc:
                        st.error(str(exc))


def _my_trades(trades: pd.DataFrame, plans: dict, bk: dict):
    op = trades[(trades["status"] == "OPEN") & (trades["strategy"] == "swing")] if len(trades) else trades
    for tick, p in plans.items():
        if p is None:
            continue
        st.subheader(f"{tick} swing plan")
        k = st.columns(5)
        k[0].metric("Price", f"{p['price']:,.2f} {p['currency']}")
        k[1].metric("Stop", f"{p['stop']:,.2f}", f"{p['stop_pct']:+.1f}%", delta_color="off")
        k[2].metric("Take half at", f"{p['target_1']:,.2f}")
        k[3].metric("Your average", f"{p['breakeven']:,.2f}" if p["breakeven"] else "—")
        k[4].metric("At risk to the stop", f"£{p['risk_gbp']:,.0f}",
                    f"budget £{p['risk_budget_gbp']:,.0f}" if p["risk_budget_gbp"] else None, delta_color="off")
        st.markdown("\n".join(f"- {x}" for x in p["steps"]))
        if not p["adopted"]:
            if st.button(f"Start tracking {tick} as a swing trade (turns on stop and target alerts)", key=f"adopt_{tick}"):
                with data() as (s, ds):
                    try:
                        B.adopt_holding(s, ds, tick, bk)
                        st.success(f"{tick} is now tracked. You'll get a phone alert at the stop or the target.")
                        st.rerun()
                    except ts.TradeError as exc:
                        st.error(str(exc))
    st.subheader(f"Open swing trades ({len(op)})")
    if not len(op):
        st.caption("None yet.")
        return
    show = op[["id", "ticker", "entry_date", "entry_price", "shares", "currency", "stop", "initial_stop", "target",
               "hold_days"]].rename(columns={"entry_price": "entry", "initial_stop": "first stop", "hold_days": "days held"})
    ui.grid(ui.styled(show, signed=[], dp={"id": 0, "shares": 4, "days held": 0}), key="sw_open_trades")
    with st.expander("Record a sale or raise a stop"):
        with st.form("sw_manage", clear_on_submit=True):
            a, b, c, d = st.columns(4)
            tid = a.selectbox("Trade", list(op["id"]), format_func=lambda i: f"#{i} {op[op['id'] == i]['ticker'].iloc[0]}")
            act = b.selectbox("Action", ["Sold", "Raise stop"])
            px = c.number_input("Sale price / new stop", min_value=0.0, format="%.4f")
            why = d.text_input("Reason", "target")
            if st.form_submit_button("Save") and px > 0:
                from invterm.db import models as mdl

                with data() as (s, ds):
                    t = s.get(mdl.ActualTrade, int(tid))
                    try:
                        if act == "Sold":
                            ts.close_trade(s, t, date.today(), px, why, exit_fx_to_base=B._fx(ds, t.currency))
                        else:
                            ts.move_stop(s, t, px, why)
                        st.success("Saved.")
                        st.rerun()
                    except ts.TradeError as exc:
                        st.error(str(exc))


def _journal(trades: pd.DataFrame, stats: dict, sweep: dict, bk: dict):
    st.subheader("Profit sweep to the ISA")
    st.caption(f"{sweep['sweep_pct']:g}% of the swing profit you bank goes to your ISA's long-term funds (non-US first, to "
               "spread your money). The rest stays in the pot so it grows. Losses are netted off first.")
    k = st.columns(4)
    k[0].metric("Banked swing profit", f"£{sweep['realised_gbp']:+,.2f}")
    k[1].metric("Earmarked for the ISA", f"£{sweep['earmarked_gbp']:,.2f}")
    k[2].metric("Moved so far", f"£{sweep['swept_gbp']:,.2f}")
    k[3].metric("Due now", f"£{sweep['due_gbp']:,.2f}")
    for n in sweep["notes"]:
        banner(n, "info")
    with st.form("sw_sweep", clear_on_submit=True):
        a, b, c = st.columns([1, 2, 1])
        amt = a.number_input("Amount moved to the ISA (£)", min_value=0.0, format="%.2f")
        note = b.text_input("What you bought with it", "")
        if c.form_submit_button("Record") and amt > 0:
            with db() as s:
                B.record_sweep(s, amt, note)
            st.rerun()
    st.subheader("Journal")
    k = st.columns(5)
    k[0].metric("Closed trades", stats["n_closed"])
    k[1].metric("Winners", f"{stats['win_rate']:.0f}%" if stats["win_rate"] is not None else "—")
    k[2].metric("Average per trade", f"{stats['expectancy_r']:+.2f}R" if stats["expectancy_r"] is not None else "—")
    k[3].metric("Profit factor", f"{stats['profit_factor']:.2f}" if stats["profit_factor"] else "—")
    k[4].metric("Net result", f"£{stats['net_pl_gbp']:+,.2f}")
    for n in stats["notes"]:
        st.caption(n.capitalize() + ".")
    if stats["by_month"]:
        st.dataframe(ui.styled(pd.DataFrame(stats["by_month"]), signed=["net_pl_gbp"], dp={"trades": 0, "wins": 0}),
                     hide_index=True, width="stretch")
    cl = trades[(trades["status"] == "CLOSED") & (trades["strategy"] == "swing")] if len(trades) else trades
    if len(cl):
        show = cl[["ticker", "entry_date", "exit_date", "entry_price", "exit_price", "shares", "currency", "pl_base",
                   "return_pct", "r_multiple", "exit_reason"]].rename(columns={"pl_base": "P/L £", "r_multiple": "R"})
        ui.grid(ui.styled(show, signed=["P/L £", "return_pct", "R"], dp={"shares": 4}), key="sw_closed")


def _backtest(bt: dict | None, bk: dict):
    st.caption("The same rules that produce today's setups, run over the past: a signal on one day's close is bought at "
               "the next day's open (no peeking ahead), with Revolut-style commission, currency fee, spread and UK stamp "
               "duty taken off every trade.")
    c1, c2 = st.columns([1.2, 4])
    years = c2.slider("Years to test", 1.0, 6.0, 3.0, 0.5, key="sw_bt_years", label_visibility="collapsed")
    if c1.button("Run the backtest", type="primary", width="stretch", key="sw_bt_run"):
        with st.spinner("Downloading prices and simulating. A few minutes the first time…"):
            with data() as (s, ds):
                try:
                    bt = B.run_book_backtest(s, ds, years, bk)
                except ValueError as exc:
                    st.error(str(exc))
    if not bt:
        st.info("No backtest yet. Press **Run the backtest**.")
        return
    stt, raw = bt["stats"], bt["before_costs"]
    st.caption(f"Run {_age(bt['run_at'])} · {bt['start']} to {bt['end']} · {bt['tickers']} shares · £{bt['capital']:,.0f} pot")
    k = st.columns(6)
    k[0].metric("Trades", stt.get("trades", 0))
    k[1].metric("Winners", f"{stt.get('win_rate_pct', 0):.0f}%")
    k[2].metric("Average per trade", f"{stt.get('expectancy_r', 0):+.2f}R")
    k[3].metric("Return a year", f"{stt.get('cagr_pct', 0):+.1f}%")
    k[4].metric("Worst drop", f"{stt.get('max_drawdown_pct', 0):.0f}%")
    k[5].metric("S&P 500, same period", f"{stt['benchmark_return_pct']:+.0f}%" if stt.get("benchmark_return_pct") is not None else "—",
                f"swing total {stt.get('total_return_pct', 0):+.0f}%", delta_color="off")
    st.caption(f"Costs took £{stt.get('costs_paid', 0):,.0f}: {raw.get('total_return_pct', 0):+.1f}% before costs, "
               f"{stt.get('total_return_pct', 0):+.1f}% after. Average hold {stt.get('avg_hold_days', 0)} trading days, "
               f"in the market {stt.get('avg_exposure_pct', 0):.0f}% of the time.")
    eq = pd.Series(bt["equity"], dtype=float)
    eq.index = pd.to_datetime(eq.index)
    frame = pd.DataFrame({"Swing rules": eq})
    if bt.get("benchmark"):
        b = pd.Series(bt["benchmark"], dtype=float)
        b.index = pd.to_datetime(b.index)
        frame["S&P 500 (buy and hold)"] = b.reindex(frame.index, method="ffill")
    st.plotly_chart(charts.lines(frame, "£ pot over the test"), width="stretch", key="sw_bt_chart")
    rows = [{"period": h, "trades": v.get("trades", 0), "winners %": v.get("win_rate_pct"),
             "avg R": v.get("expectancy_r"), "total return %": v.get("total_return_pct"),
             "worst drop %": v.get("max_drawdown_pct")} for h, v in bt["halves"].items()]
    st.markdown("**Does it hold up in both halves?**")
    st.dataframe(ui.styled(pd.DataFrame(rows), signed=["total return %", "avg R", "worst drop %"], dp={"trades": 0}),
                 hide_index=True, width="stretch")
    if bt["by_setup"]:
        st.dataframe(ui.styled(pd.DataFrame(bt["by_setup"]), signed=["avg_r"], dp={"trades": 0}), hide_index=True,
                     width="stretch")
    for n in bt["notes"]:
        st.caption(n)


def _ideas():
    st.caption("Scored ideas from the wider screener (trend, momentum, relative strength, volume). Looser than the "
               "setups tab and not backtested as a set: use them as a watchlist, not as signals.")
    with db() as s:
        df, meta = load_screen(s)
    if df.empty or "swing_score" not in df:
        st.info("No scan yet. Run one on the Screener page.")
        return
    d = df[df["swing_score"].notna()].sort_values("swing_score", ascending=False)
    d = d[d["swing_rr"].fillna(0) >= 2].head(40)
    st.caption(f"Scan {age_text(meta.get('run_at'))}. Top {len(d)} with reward:risk of 2 or more.")
    ui.grid(ui.styled(d[[c for c in SCREEN_COLS if c in d]], signed=[], dp={"swing_score": 0, "rsi14": 0, "volume_ratio": 1}),
            key="sw_ideas", height=460)
    research_picker(d, "sw")


def _settings(bk: dict):
    st.caption("Everything about the swing plan is yours to change. Bigger numbers mean bigger wins and bigger losses.")
    with st.form("sw_settings"):
        a, b, c = st.columns(3)
        pot = a.slider("Swing pot, % of all your money", 0, 100, int(bk["pot_pct"]), 5)
        risk = b.slider("Risk per trade, % of the pot", 0.5, 5.0, float(bk["risk_per_trade_pct"]), 0.5)
        mx = c.slider("Most trades open at once", 1, 10, int(bk["max_open"]))
        a, b, c = st.columns(3)
        sweep = a.slider("Share of banked profit for the ISA, %", 0, 100, int(bk["sweep_pct"]), 5)
        cap = b.slider("Most of the pot in one trade, %", 10, 100, int(bk["max_position_pct"]), 5)
        vol = c.toggle("Include fast movers (volatile shares)", value=bool(bk["allow_volatile"]))
        a, b, c = st.columns(3)
        tick = a.text_input("Holdings in the swing book", ", ".join(bk["swing_tickers"]))
        regions = b.multiselect("Markets", ["US", "UK", "EU"], default=[r for r in bk["regions"] if r in ("US", "UK", "EU")])
        push = c.toggle("Send new setups to my phone each evening", value=bool(bk["push_setups"]))
        a, b, c = st.columns(3)
        com = a.number_input("Revolut commission %", 0.0, 2.0, float(bk["costs"]["commission_pct"]), 0.01)
        fxf = b.number_input("Currency fee % (US/EU shares)", 0.0, 2.0, float(bk["costs"]["fx_fee_pct"]), 0.01)
        tgt = c.number_input("Target, multiples of risk", 1.0, 6.0, float(bk["rules"]["target_r"]), 0.5)
        if st.form_submit_button("Save settings", type="primary"):
            with db() as s:
                try:
                    B.update_book(s, pot_pct=float(pot), risk_per_trade_pct=float(risk), max_open=mx,
                                  sweep_pct=float(sweep), max_position_pct=float(cap), allow_volatile=vol,
                                  swing_tickers=tick, regions=regions or ["US", "UK"], push_setups=push,
                                  costs={"commission_pct": com, "fx_fee_pct": fxf}, rules={"target_r": tgt})
                    st.success("Saved. Re-run the backtest to see what the new settings did in the past.")
                except ValueError as exc:
                    st.error(str(exc))
            st.rerun()
    if bk["risk_per_trade_pct"] * bk["max_open"] > 10:
        banner(f"If every open trade hit its stop on the same day the pot would lose about "
               f"{bk['risk_per_trade_pct'] * bk['max_open']:.0f}%.", "stale")
