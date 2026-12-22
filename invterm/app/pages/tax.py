"""Tax view for taxable (non-ISA) accounts: gains, dividends, Bed & ISA."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from invterm.app.common import banner, data, money, setup_page


def render():
    from invterm.portfolio.valuation import value_portfolio
    from invterm.tax.cgt import bed_and_isa, compute_cgt, unrealised_taxable

    setup_page("Tax (General Investment account)")
    banner("Estimates to help you plan, using HMRC's share-matching rules (same day, 30 days, Section 104 pool). "
           "Not tax advice: check gov.uk or an adviser before acting. ISA holdings are tax-free and not shown.", "info")
    with data() as (s, ds):
        v = value_portfolio(s, ds)
        rep = compute_cgt(s, ds)
        un = unrealised_taxable(s, ds, v, rep)
        bi = bed_and_isa(s, ds, v, rep)
    st.subheader("If you sold today")
    if un.empty:
        st.info("No holdings outside an ISA.")
    else:
        st.dataframe(un.rename(columns={"value_gbp": "value £", "cost_gbp": "cost £", "gain_gbp": "gain/loss £",
                                        "cost_basis": "cost figure from"}), hide_index=True, width="stretch")
    st.subheader(f"Bed & ISA ({bi['tax_year']})")
    c = st.columns(3)
    c[0].metric("ISA allowance left", money(bi["isa_remaining"], "GBP"))
    c[1].metric("Gains exempt amount left", money(bi["exempt_left"], "GBP"), help=f"Annual exempt amount {money(bi['exempt_amount'], 'GBP', 0)}")
    c[2].metric("Days to 5 April", f"{bi['days_left']}")
    if bi["lines"]:
        st.dataframe(pd.DataFrame(bi["lines"]).rename(columns={"move_gbp": "could move £", "realises_gbp": "gain/loss realised £"}),
                     hide_index=True, width="stretch")
    st.caption(bi["how"])
    st.subheader("Gains and dividends by tax year")
    if rep.by_year.empty:
        st.info("No sales or dividends recorded in taxable accounts. Import your Revolut statements (Holdings & Import → "
                "Statement inbox) to fill this in.")
    else:
        st.dataframe(rep.by_year, hide_index=True, width="stretch")
        st.caption("Tax shown at the basic and higher rates because your income band isn't known here.")
    if rep.disposals:
        st.markdown("**Sales**")
        st.dataframe(pd.DataFrame([vars(d) for d in rep.disposals]), hide_index=True, width="stretch")
    if rep.pools:
        st.markdown("**Section 104 pools (from your transactions)**")
        st.dataframe(pd.DataFrame([{"ticker": k, **p} for k, p in rep.pools.items()]), hide_index=True)
    for n in rep.notes:
        st.caption("• " + n)
