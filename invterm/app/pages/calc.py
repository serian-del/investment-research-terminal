"""CALC · Calculators: bond price and yield (YAS) and option value (OVME). Pure maths on the numbers you type."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from invterm.app import ui
from invterm.app.common import page_title
from invterm.app.views import switch
from invterm.terminal import calc as C

VIEWS = ["Bond yield", "Option value"]


def bond():
    ui.panel_head("BOND PRICE AND YIELD <YAS>", right="per 100 of face value")
    c = st.columns(5)
    coupon = c[0].number_input("Coupon % a year", 0.0, 30.0, 4.25, 0.125, key="yas_cpn")
    years = c[1].number_input("Years to maturity", 0.05, 100.0, 10.0, 0.25, key="yas_yrs")
    freq = c[2].selectbox("Coupons a year", [2, 1, 4], key="yas_freq",
                          help="UK gilts and US Treasuries pay twice a year; most euro bonds once.")
    mode = c[3].selectbox("I know the", ["Price", "Yield"], key="yas_mode")
    val = c[4].number_input("Clean price" if mode == "Price" else "Yield %", -5.0 if mode == "Yield" else 1.0,
                            500.0, 98.50 if mode == "Price" else 4.50, 0.05, key=f"yas_val_{mode}")
    try:
        r = C.bond_analytics(coupon, years, freq=freq, **({"clean_price": val} if mode == "Price"
                                                          else {"yield_pct": val}))
    except ValueError as exc:
        st.warning(str(exc))
        return
    k = st.columns(5)
    k[0].metric("Yield to maturity", f"{r.yield_pct:.3f}%")
    k[1].metric("Clean price", f"{r.price:,.3f}")
    k[2].metric("Running yield", f"{r.current_yield_pct:.2f}%", help="The coupon divided by the price.")
    k[3].metric("Duration", f"{r.modified:.2f}", help="Percent fall in price for a one-point rise in yield.")
    k[4].metric("Convexity", f"{r.convexity:.1f}")
    rows = []
    for bump in (-2, -1, -0.5, 0, 0.5, 1, 2):
        y = r.yield_pct + bump
        px = C.bond_price(coupon, years, y, freq) - C.accrued(coupon, years, freq)
        rows.append({"If yields move": f"{bump:+.1f} pts", "Yield %": y, "Price": px,
                     "Price change %": (px / r.price - 1) * 100})
    ui.panel_head("WHAT A MOVE IN YIELDS DOES TO THE PRICE")
    ui._ORIG_DATAFRAME(ui.styled(pd.DataFrame(rows), signed=["Price change %"], dp={"Yield %": 3, "Price": 3}),
                       hide_index=True, key="yas_tbl")
    st.caption(f"Held to maturity this bond pays {r.total_coupons:,.2f} in coupons plus 100 back per {r.price:,.2f} "
               "paid. The longer the duration, the more the price falls when rates rise. Day counts are simplified "
               "(equal periods), so a broker's figure can differ in the third decimal.")


def option():
    from invterm.terminal import security as sec

    ui.panel_head("OPTION VALUE <OVME> · Black-Scholes", right="one share; a US contract covers 100")
    a = st.columns([1.4, 1, 1, 1, 1, 1])
    tkr = a[0].text_input("Ticker (optional, fills in the price)", key="ovme_tkr",
                          value=st.session_state.get("des_ticker") or "").strip().upper()
    spot0 = 100.0
    if tkr:
        q = sec.live_quote(tkr)
        if q.get("price"):
            spot0 = float(q["price"])
    kind = a[1].selectbox("Type", ["Call", "Put"], key="ovme_kind")
    spot = a[2].number_input("Share price", 0.01, 1e6, round(spot0, 2), key=f"ovme_spot_{tkr}")
    strike = a[3].number_input("Strike", 0.01, 1e6, float(round(spot0 * 1.05)) or 1.0, key=f"ovme_k_{tkr}")
    days = a[4].number_input("Days to expiry", 1, 2000, 45, key="ovme_days")
    vol = a[5].number_input("Volatility % a year", 1.0, 400.0, 45.0, 1.0, key="ovme_vol",
                            help="The Options tab of any US share shows the market's own figure.")
    b = st.columns([1, 1, 1.4, 2.6])
    rate = b[0].number_input("Interest rate %", 0.0, 25.0, 4.0, 0.25, key="ovme_r")
    div = b[1].number_input("Dividend yield %", 0.0, 25.0, 0.0, 0.1, key="ovme_q")
    mkt = b[2].number_input("Market price of the option (optional)", 0.0, 1e6, 0.0, key="ovme_mkt",
                            help="Fill this in to see the volatility the market is using.")
    r = C.black_scholes(spot, strike, days, vol, rate, div, kind)
    k = st.columns(6)
    k[0].metric("Model value", f"{r.price:,.2f}", f"{r.price * 100:,.0f} per contract", delta_color="off",
                delta_arrow="off")
    k[1].metric("Delta", f"{r.delta:+.2f}", help="Change in the option for a 1.00 move in the share.")
    k[2].metric("Lost each day", f"{r.theta_day:+.3f}", help="Time decay: what a day passing costs the holder.")
    k[3].metric("Per vol point", f"{r.vega_pt:+.3f}", help="Change in value if volatility rises one point.")
    k[4].metric("Chance in the money", f"{r.prob_itm:.0%}", help="The model's probability, not a forecast.")
    k[5].metric("Breakeven at expiry", f"{r.breakeven:,.2f}", f"{(r.breakeven / spot - 1) * 100:+.1f}% from here",
                delta_color="off", delta_arrow="off")
    if mkt > 0:
        iv = C.implied_vol(mkt, spot, strike, days, rate, div, kind)
        st.info(f"A market price of {mkt:,.2f} means the market is using a volatility of {iv:.1f}%."
                if iv else "No volatility explains that price (it is below what the option is already worth).")
    premium = mkt if mkt > 0 else r.price
    pay = pd.DataFrame(C.payoff_table(spot, strike, premium, kind)).rename(columns={
        "share_move_pct": "Share move %", "share_price": "Share price", "option_value": "Option worth",
        "profit": "Profit per contract", "return_pct": "Return %"})
    ui.panel_head(f"AT EXPIRY · one contract bought at {premium:,.2f}")
    ui._ORIG_DATAFRAME(ui.styled(pay, signed=["Share move %", "Profit per contract", "Return %"],
                                 dp={"Share move %": 0, "Return %": 0}), hide_index=True, key="ovme_pay")
    st.caption("The most a bought option can lose is what was paid for it, and most options bought far out of the "
               "money expire worthless. The model assumes exercise only at expiry and steady volatility; US share "
               "options can be exercised early, so real prices run slightly higher. This is "
               "for reading the market: nothing here places a trade.")


def render():
    ui.apply_theme()
    page_title("Calculators")
    view = switch("calc", VIEWS)
    {"Bond yield": bond, "Option value": option}[view]()
