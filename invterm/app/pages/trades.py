"""Trade Tracker: actual and hypothetical trades in separate books, never combined.

This page records trades you made (or paper trades). It cannot place orders.
"""
from __future__ import annotations

from datetime import date

import streamlit as st

from invterm.app.common import banner, db, setup_page
from invterm.trades import service as ts

COLS = {
    "entry_price": st.column_config.NumberColumn("Entry", format="%.4f"),
    "exit_price": st.column_config.NumberColumn("Exit", format="%.4f"),
    "stop": st.column_config.NumberColumn("Stop", format="%.4f"),
    "initial_stop": st.column_config.NumberColumn("Initial stop", format="%.4f"),
    "target": st.column_config.NumberColumn("Target", format="%.4f"),
    "pl": st.column_config.NumberColumn("P/L (native)", format="%.2f"),
    "return_pct": st.column_config.NumberColumn("Return", format="%.2f%%"),
    "r_multiple": st.column_config.NumberColumn("R", format="%.2f"),
}


def render():
    setup_page("Trade Tracker")
    st.caption("Actual trades are the ones you placed with your broker. Hypothetical trades are paper trades and "
               "auto-tracked recommendations. The two books are stored and reported separately.")
    t_act, t_hyp = st.tabs(["Actual trades", "Hypothetical trades"])
    with t_act:
        _book("actual")
    with t_hyp:
        _book("hypothetical")


def _book(kind: str):
    with db() as s:
        df = ts.trades_frame(s, kind)
    open_, closed = (df[df["status"] == "OPEN"], df[df["status"] == "CLOSED"]) if len(df) else (df, df)
    st.markdown(f"**Open ({len(open_)})**")
    if len(open_):
        st.dataframe(open_[["id", "ticker", "strategy", "market", "entry_date", "entry_price", "shares", "currency",
                            "stop", "initial_stop", "target", "hold_days", "stop_loosened", "thesis"]],
                     hide_index=True, width="stretch", column_config=COLS)
    st.markdown(f"**Closed ({len(closed)})**")
    if len(closed):
        st.dataframe(closed[["id", "ticker", "strategy", "market", "entry_date", "exit_date", "entry_price",
                             "exit_price", "shares", "currency", "pl", "return_pct", "r_multiple", "exit_reason",
                             "stop_loosened"]], hide_index=True, width="stretch", column_config=COLS)

    a, b, c = st.columns(3)
    with a.expander("Record a new trade", expanded=False):
        with st.form(f"new_{kind}", clear_on_submit=True):
            t = st.text_input("Ticker (Yahoo symbol)")
            strat = st.selectbox("Strategy", ["swing", "long_term"])
            d = st.date_input("Entry date", value=date.today())
            px = st.number_input("Entry price (trading currency)", min_value=0.0, format="%.4f")
            sh = st.number_input("Shares", min_value=0.0, format="%.6f")
            ccy = st.selectbox("Currency", ["GBP", "USD", "EUR", "CHF", "SEK", "DKK", "NOK"])
            stop = st.number_input("Stop-loss (set before entry)", min_value=0.0, format="%.4f")
            tgt = st.number_input("Target", min_value=0.0, format="%.4f")
            fees = st.number_input("Fees", min_value=0.0, format="%.2f")
            fx = st.number_input("FX to GBP at entry (optional)", min_value=0.0, format="%.6f")
            th = st.text_area("Thesis and what would invalidate it")
            if st.form_submit_button("Save trade"):
                try:
                    with db() as s:
                        ts.open_trade(s, kind, t, strat, d, px, sh, ccy, stop or None, tgt or None, fees, fx or None,
                                      th or None)
                    st.rerun()
                except ts.TradeError as exc:
                    st.error(str(exc))
    if len(open_):
        ids = list(open_["id"])
        label = lambda i: f"#{i} {open_.loc[open_['id'] == i, 'ticker'].iloc[0]}"  # noqa: E731
        with b.expander("Move a stop"):
            with st.form(f"stop_{kind}"):
                tid = st.selectbox("Trade", ids, format_func=label)
                new = st.number_input("New stop", min_value=0.0, format="%.4f")
                why = st.text_input("Reason (required if moving the stop further away)")
                st.caption("Tightening is always allowed. Loosening needs a reason, can't go below the initial "
                           "stop, and is counted in the statistics.")
                if st.form_submit_button("Update stop"):
                    try:
                        with db() as s:
                            ts.move_stop(s, s.get(ts.KINDS[kind], tid), new, why)
                        st.rerun()
                    except ts.TradeError as exc:
                        st.error(str(exc))
        with c.expander("Close a trade"):
            with st.form(f"close_{kind}"):
                tid = st.selectbox("Trade", ids, format_func=label, key=f"cl_{kind}")
                d = st.date_input("Exit date", value=date.today())
                px = st.number_input("Exit price", min_value=0.0, format="%.4f")
                reason = st.selectbox("Reason", ["stop hit", "target hit", "trailing stop", "time stop",
                                                 "thesis broken", "rebalance", "other"])
                fx = st.number_input("FX to GBP at exit (optional)", min_value=0.0, format="%.6f")
                fees = st.number_input("Exit fees", min_value=0.0, format="%.2f")
                if st.form_submit_button("Close trade"):
                    try:
                        with db() as s:
                            ts.close_trade(s, s.get(ts.KINDS[kind], tid), d, px, reason, fx or None, fees)
                        st.rerun()
                    except ts.TradeError as exc:
                        st.error(str(exc))
    st.divider()
    st.markdown(f"**{kind.title()} trade statistics**")
    stats = ts.trade_stats(df, kind)
    k = st.columns(7)
    k[0].metric("Closed", stats.n_closed)
    k[1].metric("Win rate", f"{stats.win_rate:.0f}%" if stats.win_rate is not None else "—")
    k[2].metric("Avg win", f"{stats.avg_win_pct:+.1f}%" if stats.avg_win_pct is not None else "—")
    k[3].metric("Avg loss", f"{stats.avg_loss_pct:+.1f}%" if stats.avg_loss_pct is not None else "—")
    k[4].metric("Profit factor", f"{stats.profit_factor:.2f}" if stats.profit_factor is not None else "—")
    k[5].metric("Avg hold", f"{stats.avg_hold_days:.0f} d" if stats.avg_hold_days is not None else "—")
    k[6].metric("Max drawdown", f"{stats.max_drawdown_pct:.1f}%" if stats.max_drawdown_pct is not None else "—")
    if stats.stops_loosened:
        banner(f"Stops were moved further away {stats.stops_loosened} time(s). Check this isn't avoiding losses.",
               "stale")
    for n in stats.notes:
        st.caption(n)
    g = st.columns(3)
    for col, (title, frame) in zip(g, (("By strategy", stats.by_strategy), ("By market", stats.by_market),
                                       ("By score at entry", stats.by_score))):
        if frame is not None and len(frame):
            col.markdown(f"*{title}*")
            col.dataframe(frame, width="stretch")
