"""FXC · Currencies & Crypto: every major currency against every other, forward estimates for the pound, and
the largest crypto coins."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from invterm.app import ui
from invterm.app.common import db, page_title
from invterm.app.theme import DOWN, UP
from invterm.app.views import nothing, switch
from invterm.terminal import world as W

VIEWS = ["Currency crosses", "Pound forwards", "Crypto"]
SPANS = {"Day": "prev", "Week": "week", "Year": "year"}


def _shade(v):
    if v is None or v != v:
        return ""
    a = min(abs(v) / 2.5, 1.0) * 0.55
    return f"background-color: rgba({'61,220,132' if v > 0 else '255,92,92'},{a:.2f})"


def _open_pair(base: str, quote: str):
    if base and quote and base != quote:
        ui.request_open("security", f"{base}{quote}=X")
        st.rerun()


def _cell_table(sty, key: str, rows: list[str]):
    """A cross table whose cells open that pair. Old versions of Streamlit can only pick whole rows; there a
    row opens the pair against the pound (or the dollar, for the pound's own row)."""
    n = st.session_state.setdefault("_grid_nonce", {}).get(key, 0)
    try:
        ev = ui._ORIG_DATAFRAME(sty, key=f"{key}__{n}", on_select="rerun", selection_mode="single-cell")
    except Exception:  # noqa: BLE001 - a Streamlit without cell selection
        ev = ui._ORIG_DATAFRAME(sty, key=f"{key}__{n}", on_select="rerun", selection_mode="single-row")
    sel = getattr(ev, "selection", None)
    cells = list(getattr(sel, "cells", None) or [])
    picked = list(getattr(sel, "rows", None) or [])
    if cells:
        r, col = cells[0][0], str(cells[0][1])
        st.session_state["_grid_nonce"][key] = n + 1
        if r < len(rows) and col in rows:
            _open_pair(rows[r], col)
        st.rerun()
    elif picked:
        st.session_state["_grid_nonce"][key] = n + 1
        if picked[0] < len(rows):
            _open_pair(rows[picked[0]], "USD" if rows[picked[0]] == "GBP" else "GBP")
        st.rerun()


def crosses():
    snap = W.fx_snapshot()
    if not snap:
        nothing("currency rates", "Yahoo Finance")
        return
    span = st.segmented_control("Change over", list(SPANS), default="Day", key="fxc_span",
                                label_visibility="collapsed") or "Day"
    rates = W.cross_matrix(snap["now"])
    chg = W.cross_changes(snap["now"], snap[SPANS[span]])
    ui.panel_head("CURRENCY CROSS TABLE <FXC> · one unit of the row buys this many of the column",
                  right=f"as of {pd.Timestamp(snap['as_of']):%d %b} · click a rate for its chart")
    fmt = {c: (lambda x, c=c: "—" if x is None or x != x else f"{x:,.2f}" if x >= 20 else f"{x:,.4f}")
           for c in rates.columns}
    sty = rates.style.format(fmt, na_rep="—").apply(lambda _: chg.reindex_like(rates).map(_shade), axis=None)
    _cell_table(sty, "fxc_rates", list(rates.index))
    ui.panel_head(f"CHANGE OVER THE {span.upper()} · % · green means the row currency rose")
    _cell_table(chg.style.format(lambda x: "—" if x is None or x != x else f"{x:+.2f}%", na_rep="—")
                .map(lambda v: "" if v is None or v != v else f"color: {UP if v > 0 else DOWN}"),
                "fxc_chg", list(chg.index))
    gbp = chg.loc["GBP"].dropna() if "GBP" in chg.index else pd.Series(dtype=float)
    if len(gbp):
        up, dn = gbp.idxmax(), gbp.idxmin()
        st.caption(f"The pound over the {span.lower()}: strongest against {up} ({gbp[up]:+.2f}%), weakest against "
                   f"{dn} ({gbp[dn]:+.2f}%). A stronger pound lowers the value in pounds of your US holdings. "
                   "Source: Yahoo Finance, unofficial; weekend rates are Friday's close.")


def forwards():
    from invterm.terminal.macro import macro_table

    snap = W.fx_snapshot()
    with db() as s:
        mt = macro_table(s)
    rate = {r["key"]: r["value"] for r in mt.to_dict("records")} if len(mt) else {}
    if not snap:
        nothing("currency rates", "Yahoo Finance")
        return
    pairs = [("GBP", "USD", "uk_bank_rate", "us_fed_funds"), ("GBP", "EUR", "uk_bank_rate", "ez_depo"),
             ("EUR", "USD", "ez_depo", "us_fed_funds")]
    if any(rate.get(k) is None or rate.get(k) != rate.get(k) for k in ("uk_bank_rate", "us_fed_funds", "ez_depo")):
        st.caption("Forwards need the three central-bank rates, which are not stored yet.")
        if st.button("Fetch the policy rates now", key="fxc_macro"):
            from invterm.terminal.macro import refresh_macro

            with st.spinner("Fetching FRED, Bank of England and ONS…"), db() as s:
                refresh_macro(s)
            st.rerun()
        return
    cols = st.columns(len(pairs))
    for col, (base, quote, rb, rq) in zip(cols, pairs):
        with col:
            b, q = rate.get(rb), rate.get(rq)
            spot = snap["now"].get(base, 0) / snap["now"].get(quote, 1) if snap["now"].get(quote) else None
            ui.panel_head(f"{base}/{quote} FORWARDS", right=f"spot {spot:.4f}" if spot else "")
            if spot and st.button(f"Open the {base}/{quote} chart", key=f"fwd_open_{base}{quote}", width="stretch"):
                _open_pair(base, quote)
            if not spot:
                st.caption("No rate for this pair right now.")
                continue
            f = W.forward_points(spot, float(b), float(q))
            out = f.rename(columns={"tenor": "Tenor", "forward": "Forward", "points": "Points",
                                    "vs_spot_pct": "vs spot %"})
            ui._ORIG_DATAFRAME(ui.styled(out, signed=["Points", "vs spot %"], dp={"Forward": 4, "Points": 1}),
                               hide_index=True, key=f"fwd_{base}{quote}")
            st.caption(f"{base} rate {b:.2f}%, {quote} rate {q:.2f}%.")
    st.caption("A forward is the rate you can lock in today for a later date. It is set by the gap between the two "
               "interest rates, not by a view on where the currency will go. These are estimates from central-bank "
               "policy rates; a dealer's quote will differ by a few points.")


def crypto():
    df = W.crypto_board("gbp")
    ui.panel_head("CRYPTO BOARD <CRYP> · largest coins, priced in pounds", right="click a row for the chart")
    if not len(df):
        nothing("crypto prices", "CoinGecko")
        return
    out = pd.DataFrame({"#": df["rank"], "Coin": df["coin"], "Ticker": df["ticker"], "Price £": df["price"],
                        "24h %": df["chg_24h"], "7d %": df["chg_7d"], "30d %": df["chg_30d"],
                        "Market value": df["market_cap"].map(ui.big), "Traded 24h": df["volume_24h"].map(ui.big),
                        "From record %": df["from_high"]})
    ui.grid(ui.styled(out, signed=["24h %", "7d %", "30d %", "From record %"], dp={"#": 0}), key="cryp_tbl",
            kind="security", ticker_col="Ticker", height=620)
    st.caption("Crypto trades around the clock and moves several times as much as shares. Coins held on Revolut "
               "are not covered by the ISA or by UK investor protection. Source: CoinGecko, free tier.")


def render():
    ui.apply_theme()
    page_title("Currencies & Crypto")
    view = switch("fxc", VIEWS)
    {"Currency crosses": crosses, "Pound forwards": forwards, "Crypto": crypto}[view]()
