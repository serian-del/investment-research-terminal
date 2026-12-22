"""Stock Screener: run a scan over the universe and filter the stored results."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from invterm.app.common import age_text, banner, data, db, research_picker, setup_page
from invterm.research.screener import (ScreenFilters, add_to_universe, apply_filters, load_screen, run_screen)

SIGNALS = {"breakout": "Breakout", "pullback": "Pullback in uptrend", "oversold": "Oversold (RSI<30)",
           "unusual_volume": "Unusual volume"}
STYLES = ["Quality compounder", "Growth", "Value", "Dividend", "Momentum", "Turnaround", "Small-cap growth"]

COLS = {
    "ticker": "Ticker", "name": "Company", "region": "Region", "country": "Country", "exchange": "Exch",
    "sector": "Sector", "price": st.column_config.NumberColumn("Price", format="%.2f"), "currency": "Ccy",
    "mcap": "Mkt cap £",
    "lt_score": st.column_config.ProgressColumn("LT score", min_value=0, max_value=100, format="%.0f"),
    "lt_label": "LT label", "lt_confidence": "LT conf.",
    "swing_score": st.column_config.ProgressColumn("Swing score", min_value=0, max_value=100, format="%.0f"),
    "swing_label": "Swing label", "valuation_label": "Valuation",
    "upside": st.column_config.NumberColumn("Model upside", format="percent"),
    "trailing_pe": st.column_config.NumberColumn("P/E", format="%.1f"),
    "ev_to_ebitda": st.column_config.NumberColumn("EV/EBITDA", format="%.1f"),
    "fcf_yield": st.column_config.NumberColumn("FCF yld", format="percent"),
    "revenue_cagr_3y": st.column_config.NumberColumn("Rev CAGR 3y", format="percent"),
    "roic": st.column_config.NumberColumn("ROIC", format="percent"),
    "dividend_yield": st.column_config.NumberColumn("Div yld", format="percent"),
    "rsi14": st.column_config.NumberColumn("RSI", format="%.0f"), "trend": "Trend",
    "ret_3m": st.column_config.NumberColumn("3m", format="percent"), "styles": "Styles",
}


def _compact(v):
    if v is None or v != v:
        return "—"
    for d, s_ in ((1e12, "tn"), (1e9, "bn"), (1e6, "m")):
        if abs(v) >= d:
            return f"£{v / d:,.1f}{s_}"
    return f"£{v:,.0f}"


def _run_scan(limit: int | None, extra: list[str]):
    with data() as (s, ds):
        for t in extra:
            add_to_universe(s, t)
        bar = st.progress(0.0, "starting…")

        def prog(i, n, t):
            bar.progress((i + 1) / max(n, 1), f"[{i + 1}/{n}] {t}")

        res = run_screen(s, ds, limit=limit, progress=prog)
    bar.empty()
    st.success(f"Analysed {res.analysed}: kept {len(res.rows)}, excluded {len(res.excluded)}, errors {len(res.errors)}.")


VIEWS = ["My scored scan", "Live market screen"]
CAPS = {"Any size": (0, 0), "Small (under 2bn)": (0.3, 2), "Mid (2 to 10bn)": (2, 10), "Large (10 to 100bn)": (10, 100),
        "Giant (over 100bn)": (100, 0)}


def live_screen():
    """EQS: filter a whole market on live figures. Quicker and wider than the scored scan, with no scores."""
    from invterm.app import ui
    from invterm.terminal import equity_plus as eq

    with st.form("eqs_form"):
        a = st.columns([1.4, 2.4, 1.4, 1.6])
        region = a[0].selectbox("Market", list(eq.EQS_REGIONS), index=1, key="eqs_region")
        sectors = a[1].multiselect("Sectors", eq.EQS_SECTORS, key="eqs_sectors", placeholder="All sectors")
        cap = a[2].selectbox("Company size (market value)", list(CAPS), index=3, key="eqs_cap")
        sort = a[3].selectbox("Order", list(eq.EQS_SORTS), key="eqs_sort")
        b = st.columns(5)
        max_pe = b[0].number_input("Max P/E (0 = any)", 0.0, 500.0, 0.0, key="eqs_pe")
        min_yield = b[1].number_input("Min dividend yield %", 0.0, 30.0, 0.0, key="eqs_yield")
        min_growth = b[2].number_input("Min sales growth %", 0.0, 500.0, 0.0, key="eqs_growth")
        min_roe = b[3].number_input("Min return on equity %", 0.0, 200.0, 0.0, key="eqs_roe")
        move = b[4].selectbox("Today", ["Any move", "Up 3% or more", "Down 3% or more"], key="eqs_move")
        st.form_submit_button("Run screen", type="primary")
    lo, hi = CAPS[cap]
    crit = eq.eqs_criteria(eq.EQS_REGIONS[region], sectors, lo, hi, max_pe, min_yield, min_growth, min_roe,
                           3.0 if move.startswith("Up") else None, -3.0 if move.startswith("Down") else None)
    with st.spinner("Screening the market…"):
        df = eq.eqs(eq.freeze(crit), sort)
    df = eq.home_lines(df, eq.EQS_REGIONS[region])
    ui.panel_head(f"LIVE MARKET SCREEN <EQS> · {region} · {len(df)} shown", right="click a row for the detail window")
    if not len(df):
        st.info("Nothing matches (or Yahoo's screener did not answer). Loosen a filter and run it again.")
        return
    out = pd.DataFrame({"Ticker": df["ticker"], "Name": df["name"], "Price": df["price"], "Ccy": df["ccy"],
                        "Day %": df["day_pct"], "Market value": df["market_cap"].map(ui.big), "P/E": df["pe"],
                        "Fwd P/E": df["fwd_pe"], "Yield %": df["div_yield"], "1y %": df["yr_pct"],
                        "From high %": df["from_high_pct"], "Analysts": df["rating"]})
    ui.grid(ui.styled(out, signed=["Day %", "1y %", "From high %"], dp={"P/E": 1, "Fwd P/E": 1}), key="eqs_tbl",
            kind="security", ticker_col="Ticker", height=600)
    st.download_button("Download CSV", df.to_csv(index=False).encode(), "live_screen.csv", "text/csv", key="eqs_csv")
    st.caption("Figures are Yahoo's own, live or 15 minutes behind, and are not checked by the terminal: use this "
               "to find names, then open one (or type its ticker and DES) for the scored view. London prices are "
               "in pence. Up to 100 matches are fetched.")


def render():
    setup_page("Stock Screener")
    from invterm.app.views import switch

    if switch("screener", VIEWS) == "Live market screen":
        live_screen()
        return
    with st.expander("Run a scan", expanded=False):
        st.caption("Analyses each stock in the universe (US, UK, Europe seed list plus anything you add) and stores "
                   "the scores in history. A full scan of ~300 names takes several minutes on free data sources.")
        c = st.columns([1, 2, 1])
        lim = c[0].number_input("Limit (0 = all)", min_value=0, value=40, step=10,
                                 help="A limited scan takes your holdings and watchlist first, then the stocks not "
                                      "scanned for longest, spread across US, UK and Europe. Run it again to cover more.")
        extra = c[1].text_input("Add tickers to the universe (comma separated, Yahoo symbols e.g. BARC.L, SAP.DE)")
        if c[2].button("Run scan now", type="primary", width="stretch"):
            _run_scan(int(lim) or None, [x.strip().upper() for x in extra.split(",") if x.strip()])

    with db() as s:
        df, meta = load_screen(s)
    if df.empty:
        st.info("No scan results stored yet. Run a scan above (or `invterm screen`).")
        return
    st.caption(f"Last scan {age_text(meta.get('run_at'))}; {len(df)} stocks passed the liquidity/data filters, "
               f"{len(meta.get('excluded', []))} excluded. Prices are as of each stock's analysis time.")

    with st.form("filters"):
        r1 = st.columns(4)
        opt = lambda c: sorted(x for x in df.get(c, pd.Series(dtype=str)).dropna().unique())  # noqa: E731
        regions = r1[0].multiselect("Region", opt("region"))
        countries = r1[1].multiselect("Country", opt("country"))
        exchanges = r1[2].multiselect("Exchange", opt("exchange"))
        sectors = r1[3].multiselect("Sector", opt("sector"))
        r2 = st.columns(4)
        mcap = r2[0].selectbox("Market cap (GBP)", ["Any", "Small (< £2bn)", "Mid (£2–10bn)", "Large (> £10bn)"])
        max_pe = r2[1].number_input("Max P/E (0 = any)", min_value=0.0, value=0.0)
        max_ev = r2[2].number_input("Max EV/EBITDA (0 = any)", min_value=0.0, value=0.0)
        min_fcf = r2[3].number_input("Min FCF yield % (0 = any)", min_value=0.0, value=0.0)
        r3 = st.columns(4)
        min_growth = r3[0].number_input("Min revenue CAGR 3y %", value=0.0, help="0 = any")
        min_roic = r3[1].number_input("Min ROIC %", value=0.0, help="0 = any")
        min_div = r3[2].number_input("Min dividend yield %", min_value=0.0, value=0.0)
        text = r3[3].text_input("Search name / ticker / industry")
        r4 = st.columns(4)
        strategy = r4[0].selectbox("Strategy", ["Any", "Long-term", "Swing"])
        min_score = r4[1].slider("Min score (for the chosen strategy)", 0, 100, 0)
        rsi = r4[2].slider("RSI range", 0, 100, (0, 100))
        above = r4[3].selectbox("vs 200-day average", ["Any", "Above", "Below"])
        r5 = st.columns(3)
        trend = r5[0].multiselect("Trend", opt("trend"))
        sig = r5[1].multiselect("Technical signals", list(SIGNALS), format_func=SIGNALS.get)
        styles = r5[2].multiselect("Style", STYLES)
        st.form_submit_button("Apply filters", type="primary")

    lo_hi = {"Small (< £2bn)": (None, 2e9), "Mid (£2–10bn)": (2e9, 1e10), "Large (> £10bn)": (1e10, None)}
    mlo, mhi = lo_hi.get(mcap, (None, None))
    f = ScreenFilters(
        regions=regions or None, countries=countries or None, exchanges=exchanges or None, sectors=sectors or None,
        min_mcap_gbp=mlo, max_mcap_gbp=mhi, max_pe=max_pe or None, max_ev_ebitda=max_ev or None,
        min_fcf_yield=min_fcf / 100 if min_fcf else None, min_revenue_growth=min_growth / 100 if min_growth else None,
        min_roic=min_roic / 100 if min_roic else None, min_dividend_yield=min_div / 100 if min_div else None,
        min_lt_score=min_score if strategy == "Long-term" and min_score else None,
        min_swing_score=min_score if strategy == "Swing" and min_score else None,
        trend=trend or None, rsi_range=rsi if rsi != (0, 100) else None,
        above_sma200={"Above": True, "Below": False}.get(above), signals=sig or None, styles=styles or None,
        text=text or None)
    for col in ("industry", "name", "styles"):
        if col not in df:
            df[col] = None
    out = apply_filters(df, f)
    out["mcap"] = out.get("market_cap_gbp", pd.Series(dtype=float)).apply(_compact)
    sort = "swing_score" if strategy == "Swing" else "lt_score"
    if sort in out:
        out = out.sort_values(sort, ascending=False)
    if out.get("price_stale", pd.Series(dtype=bool)).fillna(False).any():
        banner("Some prices were stale at analysis time (marked in the research page).", "stale")
    st.markdown(f"**{len(out)}** of {len(df)} match")
    show = [c for c in COLS if c in out]
    st.dataframe(out[show], hide_index=True, width="stretch", column_config=COLS, height=520)
    research_picker(out, "scr")
    st.download_button("Download CSV", out.to_csv(index=False).encode(), "screen.csv", "text/csv")
    if meta.get("excluded"):
        with st.expander(f"Excluded ({len(meta['excluded'])}) and why"):
            st.dataframe(pd.DataFrame(meta["excluded"]), hide_index=True, width="stretch")
    if meta.get("errors"):
        with st.expander(f"Errors ({len(meta['errors'])})"):
            st.code("\n".join(meta["errors"][:100]))
