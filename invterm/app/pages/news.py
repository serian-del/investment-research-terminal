"""News (NEWS): world headlines, and news and filings for what you hold or watch, each with its source and
how far it can be trusted. Dates (earnings, dividends, your own) live on the Calendar page only."""
from __future__ import annotations

import streamlit as st

from invterm.app.common import banner, data, db, setup_page
from invterm.portfolio.service import active_holdings
from invterm.research.news import news_frame, refresh_news

VER = {"verified": "✅ verified (filing / company)", "reported": "📰 reported", "speculative": "❔ speculative",
       "social": "💬 social (unverified)"}


def _world(days: int, slot):
    """World market news from every free source, filtered by region and topic."""
    from invterm.app import ui
    from invterm.config import get_settings
    from invterm.research import world_news as wn
    from invterm.terminal.universe import lookthrough

    if slot.button("Refresh now", key="world_refresh"):
        with st.spinner("Downloading headlines from every source…"), db() as s:
            st.success(wn.refresh_world_news(s, force=True))
    a, b, c = st.columns([3, 1.2, 1])
    view = a.segmented_control("View", list(wn.VIEWS), default="World", key="news_world_view") or "World"
    topic = b.selectbox("Topic", ["All topics"] + wn.TOPICS, key="news_world_topic", disabled=view == "Rates")
    tidy = c.toggle("Market news only", value=True, key="news_world_tidy",
                    help="Leaves out advice columns, stock-tip lists and lifestyle pieces.")
    with db() as s:
        if not get_settings().offline and wn.is_stale(s):
            with st.spinner("Downloading headlines from every source…"):
                wn.refresh_world_news(s)
        named = [(h.ticker, h.name) for h in active_holdings(s)]
        kinds = ("news", "filing", "insider") if view == "For you" else ("news",)
        df = wn.world_frame(s, named, lookthrough(s), days, 600, view, None if topic == "All topics" else topic,
                            kinds=kinds, quality=tidy)
        sources = wn.sources_frame(s)
    st.caption("★ you own it · ◆ it is one of the largest companies inside your funds, or about an index they track. "
               "Click a row for the publisher's summary and the link.")
    if df.empty:
        st.info("No headlines for this selection yet. Press Refresh now.")
    else:
        out = df.assign(you=(df["mark"] + " " + df["ticker"].fillna("")).str.strip(),
                        verification=df["verification"].map(VER).fillna(df["verification"]))
        ui.grid(out[["published", "you", "region", "topic", "title", "publisher", "url", "summary", "verification",
                     "ticker", "why"]], key="news_world", kind="news", height=600,
                column_config={"url": None, "summary": None, "verification": None, "ticker": None, "why": None,
                               "published": st.column_config.DatetimeColumn("Published", format="DD MMM HH:mm"),
                               "you": st.column_config.TextColumn("You", width=80),
                               "region": st.column_config.TextColumn("Region", width=80),
                               "topic": st.column_config.TextColumn("Topic", width="small"),
                               "title": st.column_config.TextColumn("Headline", width="large"),
                               "publisher": st.column_config.TextColumn("Source", width="small")})
        r1, r2 = st.columns(2)
        r1.dataframe(df["region"].value_counts().rename_axis("region").reset_index(name="headlines"),
                     hide_index=True, key="news_world_regions")
        r2.dataframe(df["topic"].value_counts().rename_axis("topic").reset_index(name="headlines"),
                     hide_index=True, key="news_world_topics")
    with st.expander("Where these headlines come from"):
        st.caption("Free public feeds, central bank releases and Yahoo's index and sector headlines. Only the "
                   "headline, the publisher's one-line description and the link are kept. Some publishers (FT, WSJ) "
                   "need a subscription to read the full article. Region and topic are worked out from the wording "
                   "of the headline, so a few will be filed in the wrong place.")
        st.dataframe(sources, hide_index=True, width="stretch", key="news_world_sources")


def render():
    setup_page("News")
    with db() as s:
        held = [h.ticker for h in active_holdings(s)]
        from sqlalchemy import select

        from invterm.db import models as m

        watched = sorted({i.ticker for i in s.scalars(select(m.WatchlistItem))})
    c = st.columns([2, 1, 1])
    scope = c[0].radio("Show", ["World", "Holdings", "Holdings + watchlists", "All stored"], horizontal=True)
    days = c[1].selectbox("Window (days)", [3, 7, 14, 30], index=0 if scope == "World" else 1)
    if scope == "World":
        _world(days, c[2])
        return
    tickers = held if scope == "Holdings" else (sorted(set(held) | set(watched)) if scope != "All stored" else None)
    if c[2].button("Refresh now", disabled=not (held or watched)):
        with data() as (s, ds), st.spinner("Fetching news, filings and calendars…"):
            out = refresh_news(s, ds, sorted(set(held) | set(watched)))
        st.success(f"{out['articles']} new articles, {out['events']} new events.")
        if out["errors"]:
            with st.expander(f"{len(out['errors'])} source errors"):
                st.code("\n".join(out["errors"][:50]))
    with db() as s:
        news = news_frame(s, tickers, days)
    st.caption("Verification: " + " · ".join(VER.values()) + ". Social or speculative items are never treated as "
               "fact in scores. Earnings, dividend and other dates are on the Calendar (CAL), where you can also "
               "add your own.")
    if news.empty:
        st.info("Nothing stored for this selection. Press Refresh now.")
    else:
        only_imp = st.toggle("Important only", value=False)
        n = news[news["important"]] if only_imp else news
        n = n.assign(verification=n["verification"].map(VER).fillna(n["verification"]))
        st.dataframe(n[["published", "ticker", "title", "publisher", "category", "verification", "url"]],
                     hide_index=True, width="stretch", height=520,
                     column_config={"url": st.column_config.LinkColumn("Link", display_text="open"),
                                    "published": st.column_config.DatetimeColumn("Published",
                                                                                 format="YYYY-MM-DD HH:mm")})
    if not held:
        banner("No holdings recorded, so nothing is tracked by default.", "info")
