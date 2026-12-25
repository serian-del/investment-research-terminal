"""DCF · Adjustable Valuation: the terminal's cash-flow valuation of one company, with every assumption open to
change and every step from cash flow to value per share on the page."""
from __future__ import annotations

import time
from dataclasses import dataclass, replace

import pandas as pd
import streamlit as st

from invterm.analysis import valuation as va
from invterm.app import ui
from invterm.app.common import data, setup_page
from invterm.app.theme import money, pct

ANALYSIS_TTL = 15 * 60


@dataclass(frozen=True)
class Field:
    name: str        # field of DcfInputs
    label: str
    scale: float     # typed value = stored value x scale (100 for percentages, 1e-6 for millions)
    lo: float
    hi: float
    step: float
    fmt: str
    help: str


def _p(name, label, lo, hi, step, help_):
    return Field(name, label, 100.0, lo, hi, step, "%.2f", help_)


def _m(name, label, help_, lo=0.0):
    return Field(name, label, 1e-6, lo, 1e9, 100.0, "%.1f", help_)


GROUPS: list[tuple[str, list[Field]]] = [
    ("CASH FLOW", [
        _m("fcf_reported", "Free cash flow (millions)", "As reported, after interest. The latest year, or a 3-year "
           "average for cyclical companies.", lo=-1e9),
        _m("interest_paid", "Interest paid (millions)", "Added back after tax, because debt is taken off separately."),
        _m("interest_earned", "Interest earned (millions)", "Taken out after tax, because cash is added separately."),
        _p("growth", "Growth in year 1 %", -50.0, 100.0, 0.5, "Fades in a straight line toward the long-run rate."),
        Field("years", "Years forecast", 1, 1, 20, 1, "%d", "10 for fast growers, 5 for the rest."),
        _p("terminal_growth", "Long-run growth %", -5.0, 6.0, 0.25, "Growth forever after the forecast. Above the "
           "economy's own growth rate (about 2-3%) is not believable."),
    ]),
    ("DISCOUNT RATE", [
        _p("risk_free", "Government bond yield %", 0.0, 20.0, 0.25, "The 10-year yield: the return for no risk."),
        Field("beta", "Beta", 1.0, 0.0, 5.0, 0.05, "%.2f", "How much the share moves when the market moves 1%."),
        _p("equity_premium", "Extra return for shares %", 0.0, 15.0, 0.25, "What investors want on top of the "
           "government yield for holding shares (the equity risk premium)."),
        _p("cost_of_debt", "Cost of debt %", 0.0, 30.0, 0.25, "The interest rate on its debt, before tax."),
        _p("tax_rate", "Tax rate %", 0.0, 60.0, 1.0, "Interest is tax-deductible, so debt costs less after tax."),
        _p("debt_weight", "Debt share of funding %", 0.0, 100.0, 1.0, "Debt as a share of debt plus the market value "
           "of the shares."),
    ]),
    ("BALANCE SHEET", [
        _m("debt", "Total debt (millions)", "Subtracted once, from the value of the whole business."),
        _m("cash", "Cash (millions)", "Includes short-term investments. Added to the value of the business."),
        Field("shares", "Shares (millions)", 1e-6, 0.001, 1e9, 10.0, "%.1f", "Shares outstanding."),
    ]),
]
FIELDS = [f for _, fs in GROUPS for f in fs]


def _key(ticker: str, name: str) -> str:
    return f"dcf_{ticker}_{name}"


def _typed(f: Field, i: va.DcfInputs):
    """The terminal's own figure as the input box shows it, inside the box's limits."""
    x = min(max(getattr(i, f.name) * f.scale, f.lo), f.hi)
    return int(x) if f.name == "years" else float(x)


def _reset(ticker: str, base: va.DcfInputs):
    for f in FIELDS:
        st.session_state[_key(ticker, f.name)] = _typed(f, base)
    st.session_state[_key(ticker, "own_rate")] = None


def _company(ticker: str) -> dict:
    """The analysis this page starts from, kept 15 minutes per ticker (it downloads a lot)."""
    cache = st.session_state.setdefault("_dcf_cache", {})
    hit = cache.get(ticker)
    if hit and time.time() - hit["at"] < ANALYSIS_TTL:
        return hit
    from invterm.providers.markets import is_fund
    from invterm.research.analyzer import analyze

    with data() as (s, ds), st.spinner(f"Reading {ticker}'s accounts…"):
        sa = analyze(s, ds, ticker, persist=False)
        out = {"at": time.time(), "val": sa.valuation, "name": sa.name or ticker, "price": sa.price,
               "stale": sa.price_stale, "currency": sa.currency or "", "errors": sa.errors[:3],
               "fund": is_fund(sa.name)}
    if out["val"] is not None:
        cache[ticker] = out
        # new accounts mean new starting figures: drop anything typed over the old ones
        for f in FIELDS:
            st.session_state.pop(_key(ticker, f.name), None)
        st.session_state.pop(_key(ticker, "own_rate"), None)
    return out


def _assumptions(ticker: str, base: va.DcfInputs) -> tuple[va.DcfInputs, list[str]]:
    a, b = st.columns([1.4, 1], vertical_alignment="center")
    with a:
        ui.panel_head(f"ASSUMPTIONS · {base.currency}")
    b.button("Reset all", key="dcf_reset", width="stretch", on_click=_reset, args=(ticker, base),
             help="Put back the terminal's own figures.")
    new, changed = {}, []
    for title, fields in GROUPS:
        st.markdown(f"**{title}**")
        if title == "DISCOUNT RATE":
            k = _key(ticker, "own_rate")
            st.session_state.setdefault(k, None)
            r = st.number_input("Set the discount rate yourself %", 3.5, 40.0,
                                step=0.25, format="%.2f", key=k, placeholder=f"{base.discount_rate:.2%}",
                                help="Leave this blank to have the rate worked out from the boxes below.")
            if r is not None:
                new["discount_override"] = r / 100
                changed.append(f"Discount rate {base.discount_rate:.2%} → {r:.2f}%")
        cols = st.columns(2)
        for n, f in enumerate(fields):
            k, own = _key(ticker, f.name), _typed(f, base)
            st.session_state.setdefault(k, own)
            x = cols[n % 2].number_input(f.label, type(own)(f.lo), type(own)(f.hi), step=type(own)(f.step),
                                         format=f.fmt, key=k, help=f.help)
            if abs(x - own) > 1e-9 * max(1.0, abs(own)):
                new[f.name] = x if f.name == "years" else x / f.scale
                changed.append(f"{f.label} {f.fmt % own} → {f.fmt % x}")
    return replace(base, **new), changed


def _result(i: va.DcfInputs, steps: va.DcfSteps, c: dict):
    price, ccy = c["price"], c["currency"]
    bear, bull = (va.run_dcf(x).per_share for x in va.dcf_scenarios(i))
    k = st.columns(4)
    k[0].metric("Value per share", money(steps.per_share, ccy))
    k[1].metric(f"vs {money(price, ccy)}{' (stale)' if c['stale'] else ''}" if price else "vs price",
                pct((steps.per_share / price - 1) * 100) if price else "—", help="The value against the share price.")
    k[2].metric("Bear", money(max(bear, 0.0), ccy), help="Growth 5 points lower, discount rate 1 point higher.")
    k[3].metric("Bull", money(bull, ccy), help="Growth 4 points higher (30% at most), discount rate 1 point lower.")
    if steps.per_share <= 0:
        st.warning("On these assumptions the debt is worth more than the business, so the shares have no value here.")


def _steps(i: va.DcfInputs, steps: va.DcfSteps, trade_ccy: str):
    m = lambda x: money(x / 1e6, "", 0)  # noqa: E731
    left, right = st.columns(2)
    with left:
        ui.panel_head("1 · CASH FLOW BEFORE INTEREST")
        st.markdown(ui.kv([
            ("Free cash flow as reported", m(i.fcf_reported)),
            ("+ Interest paid, after tax", m(i.interest_paid * (1 - i.tax_rate))),
            ("− Interest earned, after tax", m(i.interest_earned * (1 - i.tax_rate))),
            ("Starting cash flow", f"<b>{m(i.fcf)}</b>")]), unsafe_allow_html=True)
    with right:
        ui.panel_head("2 · DISCOUNT RATE (WACC)")
        if i.discount_override is not None:
            st.markdown(ui.kv([("Discount rate, set by you", f"<b>{i.discount_rate:.2%}</b>")]), unsafe_allow_html=True)
        else:
            st.markdown(ui.kv([
                ("Cost of equity: yield + beta × premium", f"{i.cost_of_equity:.2%}"),
                ("Cost of debt, after tax", f"{i.cost_of_debt * (1 - i.tax_rate):.2%}"),
                ("Mix, shares / debt", f"{1 - i.debt_weight:.0%} / {i.debt_weight:.0%}"),
                ("Discount rate", f"<b>{i.discount_rate:.2%}</b>")]), unsafe_allow_html=True)
        if i.discount_override is None and abs(i.cost_of_equity - i.cost_of_equity_formula) > 1e-9:
            st.caption(f"The formula gives a cost of equity of {i.cost_of_equity_formula:.2%}. The terminal keeps it "
                       f"between {va.DISCOUNT_FLOOR:.0%} and {va.DISCOUNT_CAP:.0%}.")
        if i.discount_override is None and i.discount_rate > i.wacc_formula + 1e-9:
            st.caption(f"The mix gives {i.wacc_formula:.2%}. The terminal never discounts at less than "
                       f"{va.WACC_FLOOR:.0%}.")
    ui.panel_head("3 · FORECAST, IN TODAY'S MONEY", right=f"{i.currency} millions")
    df = pd.DataFrame([{"Year": str(r["year"]), "Growth": f"{r['growth']:.1%}", "Cash flow": r["cash_flow"] / 1e6,
                        "Discount factor": r["discount_factor"], "Worth today": r["present_value"] / 1e6}
                       for r in steps.rows])
    ui._ORIG_DATAFRAME(ui.styled(df, signed=[], dp={"Cash flow": 0, "Discount factor": 3, "Worth today": 0}),
                       hide_index=True, key="dcf_years", width="stretch")
    if i.terminal_growth_used < i.terminal_growth - 1e-9:
        st.caption(f"Long-run growth is held at {i.terminal_growth_used:.2%}, three points under the discount rate. "
                   "Any closer and the final value grows without limit.")
    ui.panel_head("4 · FROM THE BUSINESS TO ONE SHARE", right=f"{i.currency} millions")
    rows = [("Forecast years, worth today", m(steps.pv_forecast)),
            (f"+ All later years, worth today ({m(steps.terminal_value)} at the end of year {i.years})",
             m(steps.pv_terminal)),
            (f"Value of the business ({steps.terminal_share:.0%} of it from the later years)", f"<b>{m(steps.enterprise_value)}</b>"),
            ("− Debt", m(i.debt)), ("+ Cash", m(i.cash)),
            ("Value of the shares", f"<b>{m(steps.equity_value)}</b>"),
            ("÷ Shares (millions)", f"{i.shares / 1e6:,.1f}")]
    if i.fx != 1.0:
        rows.append((f"× Exchange rate, {i.currency} to {trade_ccy}", f"{i.fx:.4f}"))
    rows.append(("Value per share", f"<b>{money(steps.per_share, trade_ccy)}</b>"))
    st.markdown(ui.kv(rows), unsafe_allow_html=True)


def _headline(val: va.ValuationSummary, ccy: str):
    used = [m for m in val.methods if m.applicable and m.value_per_share]
    if not used:
        return
    parts = " and ".join(f"{m.method} {money(m.value_per_share, ccy)}" for m in used)
    how = "the middle of " + parts if len(used) > 1 else "from this method alone"
    st.caption(f"The terminal's own fair value, used in scores and reports, is {money(val.fair_value, ccy)}, {how}. "
               "What you change here does not alter it and is not saved.")


def render():
    from invterm.app.navigation import known_tickers
    from invterm.providers.markets import is_plausible_ticker
    from invterm.terminal import commands as cmd

    setup_page("Adjustable Valuation")
    a, b = st.columns([2, 5], vertical_alignment="bottom")
    raw = a.text_input("Ticker (Yahoo symbol: AAPL, SHEL.L, ASML.AS)",
                       value=st.session_state.get("des_ticker") or "", key="dcf_input")
    ticker = cmd.resolve_ticker(raw, known_tickers()) if raw.strip() else ""
    if not ticker:
        st.info("Type a company's ticker above, or type e.g. `AAPL DCF` in the command bar.")
        return
    if not is_plausible_ticker(ticker):
        st.warning(f"“{raw}” does not look like a ticker.")
        return
    st.session_state["des_ticker"] = ticker
    c = _company(ticker)
    val = c["val"]
    b.markdown(f'<h3 style="margin:0">{ui.esc(c["name"])}</h3>', unsafe_allow_html=True)
    if c["fund"]:
        st.info("This is a fund. A cash-flow valuation needs one company's accounts.")
        return
    if val is None:
        st.warning(f"No accounts found for {ticker}. " + "; ".join(c["errors"]))
        return
    own = val.methods[0]
    if val.dcf_inputs is None:
        st.info("; ".join(own.notes) or "This company cannot be valued from its cash flow.")
        _headline(val, c["currency"])
        return
    left, right = st.columns([1, 1.7], gap="medium")
    with left:
        i, changed = _assumptions(ticker, val.dcf_inputs)
    with right:
        ui.panel_head("RESULT · a model estimate, not a verified value",
                      right=f"{len(changed)} changed" if changed else "the terminal's own assumptions")
        if i.fcf <= 0:
            st.warning("Cash flow before interest is zero or negative, so there is nothing to value this way.")
            return
        steps = va.run_dcf(i)
        _result(i, steps, c)
        if changed:
            st.caption("Changed: " + " · ".join(changed) + f". On the terminal's own assumptions the value is "
                       f"{money(own.value_per_share, c['currency'])}.")
        _steps(i, steps, c["currency"])
        if own.notes:
            st.caption("Worth knowing: " + "; ".join(own.notes) + ".")
        _headline(val, c["currency"])
