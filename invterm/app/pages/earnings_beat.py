"""Earnings Beat Screen (BEAT): US companies reporting soon, ranked by how likely they are to beat the analysts'
estimate, with how the shares usually move on the day and a check of how well the odds have worked before.
Market-wide: what you own is only marked (★), never used to choose or rank what is shown."""
from __future__ import annotations

from datetime import date

import pandas as pd
import streamlit as st

from invterm.app import ui
from invterm.app.common import setup_page

SIZES = {"Giants (over $100bn)": 100e9, "Large (over $10bn)": 10e9, "Mid and up (over $2bn)": 2e9}
SHOW = ["Every company", "Likely beat", "Leans beat or better", "Leans miss"]


def _screen(days: int, min_cap: float):
    from invterm.research import earnings_beat as eb
    from invterm.terminal import market_calendar as mc

    bar = st.progress(0.0, "Loading the earnings calendar…")

    def prog(i, n, t):
        bar.progress(i / max(n, 1), f"Checking past reports [{i}/{n}] {t}")

    sc = eb.run(mc.earnings_calendar(days, date.today()), min_cap, progress=prog)
    bar.empty()
    return sc


def render():
    setup_page("Earnings Beat Screen")
    st.caption("Companies reporting in the next few weeks, ranked by how likely they are to report profit above "
               "what analysts expect. The odds come from each company's own beat record and where analysts have "
               "moved their estimate in the last month. Research only, not advice: a beat does not mean the "
               "shares will rise.")
    c = st.columns([2.6, 1.6, 2.4])
    size = c[0].segmented_control("Company size", list(SIZES), default="Mid and up (over $2bn)",
                                  key="beat_size") or "Mid and up (over $2bn)"
    days = c[1].segmented_control("Trading days ahead", [5, 10, 20], default=10, key="beat_days") or 10
    show = c[2].selectbox("Show", SHOW, key="beat_show")
    sc = _screen(int(days), SIZES[size])
    df = sc.rows
    if not len(df):
        st.info(sc.note or "Neither Yahoo's nor Nasdaq's earnings calendar answered. Try again in a few minutes.")
        return

    held = set(st.session_state.get("_held") or [])
    k = st.columns(4)
    k[0].metric("Companies screened", len(df), f"reporting in the next {int(days)} trading days", delta_color="off",
                delta_arrow="off")
    likely = df[df["label"] == "Likely beat"]
    k[1].metric("Rated likely to beat", len(likely), "odds of 80% or more", delta_color="off", delta_arrow="off")
    top = df.head(1).to_dict("records")[0]
    ui.tile("Highest odds", f"{top['ticker']} · {top['odds']:.0%}", f"reports {top['date']:%a %d %b}, {top['session']}",
            delta_color="off", delta_arrow="off", key="beat_top", container=k[2],
            open=("security", top["ticker"], "Key dates"))
    ab = sc.after_beat
    k[3].metric("Shares rose after a beat", f"{ab['rose']:.0%}" if ab else "—",
                f"of {ab['beats']} past beats, next day" if ab else "no price history", delta_color="off",
                delta_arrow="off", help="Across every company on this screen, the last 8 reports each. A beat is "
                "often expected already, so it moves the price far less reliably than it sounds.")

    if show == "Likely beat":
        df = df[df["label"] == "Likely beat"]
    elif show == "Leans beat or better":
        df = df[df["label"].isin(["Likely beat", "Leans beat"])]
    elif show == "Leans miss":
        df = df[df["label"] == "Leans miss"]

    ui.panel_head(f"MOST LIKELY TO BEAT · US-listed · {size.lower()}", right="click a row for the company's dates")
    if not len(df):
        st.info("No company in this window fits that choice.")
    else:
        out = pd.DataFrame({
            "Odds": df["odds"] * 100, "Rating": df["label"], "Ticker": df["ticker"], "Company": df["company"],
            "Reports": df["date"].map(lambda d: f"{d:%a %d %b}"), "Time": df["session"],
            "Record": df["record"], "Last 4": df["last4"], "Usual surprise": df["avg_surprise"],
            "Estimate 30d": df["est_change_30d"].round(3) + 0.0, "Revisions 30d": df["revisions"],
            "Usual move": df["usual_move"], "After a beat": df["beat_move"], "Rose after beat": df["up_after_beat"],
            "Size $": df["market_cap"].map(ui.big), "Why": df["why"],
            "Yours": df["ticker"].map(lambda t: "★" if t in held else "")})
        ui.grid(out, key=f"beat_tbl_{size}_{days}_{show}", kind="mixed", height=560,
                payloads=[("security", t, "Key dates") for t in df["ticker"]],
                column_config={
                    "Odds": st.column_config.ProgressColumn("Odds", min_value=0, max_value=100, format="%.0f%%",
                                                            help="Chance of beating the average estimate"),
                    "Company": st.column_config.TextColumn(width="medium"),
                    "Record": st.column_config.TextColumn(help="Beats in the last 12 reports"),
                    "Last 4": st.column_config.TextColumn(help="Newest first: ✓ beat, ✗ missed or in line"),
                    "Usual surprise": st.column_config.NumberColumn(format="percent",
                                                                    help="Median surprise over the last 8 reports"),
                    "Estimate 30d": st.column_config.NumberColumn(
                        format="percent", help="How far analysts moved this quarter's estimate in 30 days"),
                    "Revisions 30d": st.column_config.TextColumn(help="Analysts raising ↑ and cutting ↓ in 30 days"),
                    "Usual move": st.column_config.NumberColumn(
                        format="percent", help="Average size of the share price move, up or down, the day after "
                                               "the last 8 reports"),
                    "After a beat": st.column_config.NumberColumn(
                        format="percent", help="Average move the day after its past beats"),
                    "Rose after beat": st.column_config.TextColumn(help="How often the shares rose after a beat"),
                    "Why": st.column_config.TextColumn(width="large"),
                    "Yours": st.column_config.TextColumn(width=50, help="★ you own it")})

    left, right = st.columns([1.2, 1])
    with left:
        ui.panel_head("HAS THIS WORKED BEFORE?", right="track record of the odds")
        chk = sc.check
        if not len(chk):
            st.caption("Not enough past reports to check yet.")
        else:
            st.dataframe(pd.DataFrame({
                "Rating at the time": chk["band"], "Past reports": chk["reports"],
                "Odds given": chk["predicted"] * 100, "Actually beat": chk["beat"] * 100}),
                hide_index=True, width="stretch",
                column_config={"Odds given": st.column_config.NumberColumn(format="%.0f%%"),
                               "Actually beat": st.column_config.NumberColumn(format="%.0f%%")})
            st.caption("For every past report of the companies above, the record part of the odds was worked out "
                       "from the reports before it only, then compared with what happened. If the ratings are "
                       "useful, the share that actually beat falls from the top row to the bottom. The 30-day "
                       "estimate nudge is not in this check: Yahoo keeps no history of it.")
    with right:
        ui.panel_head("HOW TO READ IT")
        st.markdown(
            f"- Across these companies, **{sc.base_rate:.0%}** of past reports beat the estimate. Companies "
            "often steer analysts low, so beating is normal and 'Coin flip' is below average.\n"
            "- **Odds** blend the company's own record (recent quarters count more, a short record is pulled "
            "towards the average) with a nudge of up to 5 points from estimate changes in the last 30 days.\n"
            "- **Usual move** is how much the shares typically jump or drop on the day. **Rose after beat** is the "
            "part that matters for a trade: a likely beat is usually in the price already.\n"
            "- Profit per share only. Revenue and the outlook given on the day often move the price more.")
    if sc.note:
        st.caption(sc.note)
    st.caption("Nothing here is chosen by what you own. US-listed companies only (the free calendars have no "
               "London or Europe listings). Sources: Yahoo and Nasdaq earnings calendars, Yahoo Finance "
               "estimates, past reports and prices. Figures are cached for a few hours.")
