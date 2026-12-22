"""First-launch onboarding: asks for the portfolio in small steps. Nothing is assumed."""
from __future__ import annotations

import streamlit as st

from invterm.app.common import banner, db, setup_page
from invterm.app.pages.portfolio import import_widget, manual_entry_form
from invterm.defaults import SUPPORTED_CURRENCIES
from invterm.portfolio import service as ps

STEPS = ["Totals", "Holdings", "Check values", "Timeframes & theses", "Objectives", "Done"]


def render():
    setup_page("Welcome: portfolio onboarding")
    with db() as s:
        prof = ps.get_profile(s)
        step = min(prof.onboarding_step, len(STEPS) - 1)
    st.progress((step + 1) / len(STEPS), text=f"Step {step + 1} of {len(STEPS)}: {STEPS[step]}")
    banner("This terminal never assumes how much you have. Everything below is what you tell it, and you can "
           "change any of it later in Holdings & Import or Settings. It never connects to Revolut or places trades.")
    {0: _totals, 1: _holdings, 2: _check_values, 3: _theses, 4: _objectives, 5: _done}[step]()


def _advance(to: int | None = None):
    with db() as s:
        p = ps.get_profile(s)
        p.onboarding_step = to if to is not None else p.onboarding_step + 1
        if p.onboarding_step >= len(STEPS) - 1:
            p.onboarding_completed = True
    st.rerun()


def _totals():
    st.subheader("1 · Total portfolio value and available cash")
    st.caption("As shown in your Revolut app. Leave a field at 0 if you'd rather not say yet.")
    with db() as s:
        existing = {(c.account, c.currency): c.amount for c in ps.cash_balances(s)}
        accounts = ps.known_accounts(s)
    if existing:
        st.info("Cash already recorded: " + "; ".join(f"{a} {c} {v:,.2f}" for (a, c), v in existing.items())
                + ". Entering an amount below replaces the figure for that account and currency; it is never added on top.")
    with st.form("totals"):
        c1, c2 = st.columns(2)
        total = c1.number_input("Total portfolio value (incl. cash)", min_value=0.0, step=100.0, format="%.2f")
        tccy = c2.selectbox("Currency", SUPPORTED_CURRENCIES[:3])
        st.markdown("**Available cash** (per account and currency held at your broker)")
        acct = st.selectbox("Account", accounts, help="Which broker account holds this cash, e.g. your ISA.")
        cash = {}
        cols = st.columns(3)
        for col, ccy in zip(cols, ["GBP", "USD", "EUR"]):
            cash[ccy] = col.number_input(f"Cash {ccy}", min_value=0.0, step=50.0, format="%.2f",
                                         value=float(existing.get((accounts[0], ccy), 0.0)))
        if st.form_submit_button("Save and continue", type="primary"):
            with db() as s:
                ps.update_profile(s, declared_total_value=total or None, declared_total_currency=tccy)
                for ccy, amt in cash.items():
                    if amt or (acct, ccy) in existing:
                        ps.set_cash(s, ccy, amt, account=acct)
            _advance()


def _holdings():
    st.subheader("2 · Current holdings")
    st.caption("Upload a Revolut statement or holdings CSV/Excel, or add holdings one by one. "
               "You will see a preview with every problem found before anything is saved.")
    t1, t2 = st.tabs(["Upload a file", "Add manually"])
    with t1:
        import_widget(key="onb")
    with t2:
        manual_entry_form(key="onb")
    with db() as s:
        n = len(ps.active_holdings(s))
    st.info(f"{n} holding(s) recorded so far.")
    c1, c2 = st.columns([1, 5])
    if c1.button("Continue", type="primary", disabled=n == 0):
        _advance()
    if c2.button("I hold no shares yet"):
        _advance(4)


def _check_values():
    from invterm.app.common import data, money
    from invterm.portfolio.valuation import value_portfolio

    st.subheader("3 · Check current market values")
    st.caption("Compare each value with your Revolut app. Differences usually mean a wrong share count, "
               "a ticker on the wrong exchange, or prices in pence.")
    with data() as (s, ds):
        v = value_portfolio(s, ds)
    if len(v.holdings):
        df = v.holdings[["ticker", "shares", "avg_price", "currency", "price", "market_value",
                         "declared_market_value", "price_source"]].copy()
        st.dataframe(df, hide_index=True, width="stretch")
        st.metric("Holdings value (GBP)", money(v.invested_base, "GBP"))
    for i in v.issues:
        banner(i, "stale")
    if st.button("Values look right", type="primary"):
        _advance()


def _theses():
    st.subheader("4 · Timeframe and thesis for each holding")
    st.caption("Why you own it and for how long. The thesis is what later analysis checks against.")
    with db() as s:
        hs = [(h.id, h.ticker, h.timeframe, h.thesis) for h in ps.active_holdings(s)]
    with st.form("theses"):
        vals = {}
        for hid, t, tf, th in hs:
            c1, c2 = st.columns([1, 3])
            opts = ["Not set", "Swing (days–weeks)", "Medium (months)", "Long-term (years)"]
            vals[hid] = (c1.selectbox(t, opts, index=opts.index(tf) if tf in opts else 0, key=f"tf{hid}"),
                         c2.text_area(f"Thesis for {t}", value=th or "", key=f"th{hid}", height=70))
        if st.form_submit_button("Save and continue", type="primary"):
            with db() as s:
                for h in ps.active_holdings(s):
                    tf, th = vals[h.id]
                    h.timeframe = None if tf == "Not set" else tf
                    h.thesis = th or None
            _advance()


def _objectives():
    st.subheader("5 · Objectives and extra capital")
    with st.form("obj"):
        obj = st.text_area("What are you trying to achieve?", placeholder="e.g. grow capital over 10 years, "
                           "with a smaller swing-trading sleeve")
        c1, c2 = st.columns(2)
        extra = c1.number_input("Additional capital you could add (0 if none)", min_value=0.0, step=100.0)
        ccy = c2.selectbox("Currency", ["GBP", "USD", "EUR"])
        risk = st.select_slider("Risk appetite", ["Cautious", "Balanced", "Growth", "Aggressive"], value="Aggressive")
        if st.form_submit_button("Finish", type="primary"):
            with db() as s:
                ps.update_profile(s, objectives=obj or None, additional_capital=extra, additional_capital_currency=ccy,
                                  risk_appetite=risk)
            _advance()


def _done():
    st.success("Onboarding complete. Your portfolio is saved locally and persists between sessions.")
    st.caption("Open Holdings & Import from the sidebar to see it.")
    if st.button("Restart onboarding"):
        _advance(0)

