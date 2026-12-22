"""World news: reading feeds, region and topic, what touches the portfolio, and the wider market board."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from invterm.portfolio import service as ps
from invterm.providers.base import NewsArticle
from invterm.research import world_news as wn

NOW = datetime(2026, 12, 5, 13, 0, tzinfo=timezone.utc)
RSS = """<?xml version="1.0"?><rss><channel><title>Feed</title><link>https://example.org/</link>
<item><title><![CDATA[Bank of England holds rates as gilts rally &amp; sterling slips]]></title>
<description><![CDATA[<p>Policy makers voted <b>7-2</b> to hold.</p>]]></description>
<link>https://example.org/a?utm_source=rss&amp;id=7&amp;at_medium=RSS#top</link>
<pubDate>Sat, 05 Dec 2026 12:28:39 GMT</pubDate></item>
<item><title>Nikkei closes at a record as yen weakens</title><link>https://example.org/b</link>
<pubDate>Sat, 05 Dec 2026 09:00:00 +0900</pubDate></item>
<item><title>Clock runs ahead</title><link>https://example.org/c</link>
<pubDate>Mon, 07 Dec 2026 09:00:00 GMT</pubDate></item>
<item><title>Ancient history</title><link>https://example.org/d</link>
<pubDate>Sat, 05 Sep 2026 09:00:00 GMT</pubDate></item>
<item><title>No link here</title></item>
<item><title>Bad scheme</title><link>javascript:alert(1)</link></item>
</channel></rss>"""
ATOM = """<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>ECB publishes minutes</title>
<link rel="alternate" href="https://example.org/ecb?x=1&amp;utm_campaign=z"/><updated>2026-12-05T10:00:00Z</updated>
<summary>Account of the monetary policy meeting.</summary></entry></feed>"""
HELD = [("GOOGL", "Alphabet Corporation"), ("CSP1.L", "iShares Core S&P 500 UCITS ETF Acc")]


def test_parse_feed_cleans_titles_links_and_dates():
    arts = wn.parse_feed(RSS, wn.FEED_BY_KEY["bbc"], now=NOW)
    assert [a.title for a in arts] == ["Bank of England holds rates as gilts rally & sterling slips",
                                       "Nikkei closes at a record as yen weakens", "Clock runs ahead"]
    a = arts[0]
    assert a.url == "https://example.org/a?id=7"  # tracking parameters and the fragment are dropped
    assert a.summary == "Policy makers voted 7-2 to hold." and a.publisher == "BBC Business"
    assert a.published_at == datetime(2026, 12, 5, 12, 28, 39, tzinfo=timezone.utc) and a.source == "rss:bbc"
    assert arts[1].published_at == datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc)  # converted from Tokyo time
    assert arts[2].published_at == NOW  # a date in the future cannot pin an item to the top
    atom = wn.parse_feed(ATOM, wn.FEED_BY_KEY["ecb"], now=NOW)
    assert atom[0].url == "https://example.org/ecb?x=1" and atom[0].verification == "verified"
    assert atom[0].summary == "Account of the monetary policy meeting."
    assert wn.parse_feed("<html>not a feed</html>", wn.FEED_BY_KEY["bbc"]) == [] and wn.clean_url("ftp://x/y") == ""


def test_region_and_topic_come_from_the_wording_then_the_source():
    assert wn.region_of("Nikkei closes at a record as yen weakens", "rss:bbc") == "Japan"
    assert wn.region_of("China-linked hackers behind breaches at US agencies") == "China"
    assert wn.region_of("Fed likely to forge ahead with rate hikes", "rss:et") == "US"
    assert wn.region_of("Why the boss told us to stay calm", "rss:et") == "India"  # "us" is not the US
    assert wn.region_of("Shoppers cut back", "rss:cityam") == "UK" and wn.region_of("Shoppers cut back") == "Global"
    assert wn.region_of("Markets wrap", None, "^N225") == "Japan" and wn.region_of("Results", None, "SHEL.L") == "UK"
    assert wn.topic_of("RBI hikes rates in surprise move") == "Central banks"
    assert wn.topic_of("Chipmakers slide as AI spending doubts grow") == "Technology"
    assert wn.topic_of("Brent crude jumps after OPEC meeting") == "Energy"
    assert wn.topic_of("A statement", "rss:boe") == "Central banks"  # a central bank's own feed
    assert wn.topic_of("Stocks drift", None, "XLF") == "Financials" and wn.topic_of("Stocks drift") == "Markets"
    assert set(wn.VIEWS) >= {"World", "For you", "US", "UK", "Europe", "Asia", "Emerging", "Rates"}


def test_matcher_marks_what_you_own_and_what_is_inside_your_funds():
    rel = wn.build_matcher(HELD, ["GOOGL", "AAPL", "MSFT", "TSLA"])
    assert rel("Alphabet delays quarterly report") == ("★", "GOOGL")
    assert rel("Sundar Pichai grilled by senators") == ("★", "GOOGL")
    assert rel("Anything at all", "GOOGL") == ("★", "GOOGL") and rel("Fund update", "CSP1.L") == ("★", "CSP1.L")
    assert rel("Apple unveils a cheaper iPhone") == ("◆", "AAPL") and rel("Recall petition closed", "TSLA") == ("◆", "TSLA")
    assert rel("Wall Street slides as S&P 500 falls 2%") == ("◆", "S&P 500")
    assert rel("Pineapple prices soar in Costa Rica") == ("", None)  # not "apple"
    assert rel("FTSE 100 hits a record") == ("", None)  # no FTSE 100 tracker held
    stocks_only = wn.build_matcher([("GOOGL", "Alphabet Corporation")], ["AAPL"])
    assert stocks_only("Apple unveils a cheaper iPhone") == ("", None)  # no fund, so nothing is "inside your funds"


def test_noise_filter_keeps_news_and_drops_advice_columns():
    assert wn.is_noise("‘Every woman needs her own money’: I’m 67 and just found out my wife has hidden $160,000")
    assert wn.is_noise("3 Dividend Stocks With 50-Year Streaks That Can Keep Raising Payouts")
    assert wn.is_noise("Solid results", "Motley Fool") and wn.is_noise("Christmas gift guide for food lovers")
    # a general business feed also carries lifestyle pieces; a markets feed is taken as it comes
    assert wn.is_noise("Community cafe tackles food poverty and isolation", "BBC Business", "rss:bbc")
    assert wn.is_noise("Simon Callow: I used to flee England at Christmas", "City AM", "rss:cityam")
    assert not wn.is_noise("'Christmas arrives' for Alstom with £1.7bn rail deal", "BBC Business", "rss:bbc")
    assert not wn.is_noise("Electricity grid operator boss resigns", "BBC Business", "rss:bbc")
    assert not wn.is_noise("Indonesia and MSCI", "Financial Times", "rss:ft")
    for ok in ("Bank of America Investors Privately Question CEO’s Future", "TSMC says it has not increased investment",
               "Surprise 6,000 fall in US jobs in November ahead of Fed rate decision"):
        assert not wn.is_noise(ok, "WSJ Markets")


def _art(title, url, mins, source="rss:ft", publisher="Financial Times", ticker=None, category="news"):
    return NewsArticle(ticker=ticker, title=title, url=url, publisher=publisher, category=category,
                       published_at=datetime.now(timezone.utc) - timedelta(minutes=mins), verification="reported",
                       source=source, summary=None)


def _seed(session):
    ps.add_or_update_holding(session, "GOOGL", 5.0, "USD", 120.0, name="Alphabet Corporation")
    ps.add_or_update_holding(session, "CSP1.L", 12.0, "GBP", 90.0, name="iShares Core S&P 500 UCITS ETF Acc")
    arts = [_art("Nikkei closes at a record as yen weakens", "https://x/1", 5, "rss:nikkei", "Nikkei Asia"),
            _art("Bank of England holds rates", "https://x/2", 10, "rss:boe", "Bank of England"),
            _art("Alphabet delays quarterly report", "https://x/3", 15, "rss:wsj", "WSJ Markets"),
            _art("Alphabet delays quarterly report!", "https://x/3b", 16, "rss:mw", "MarketWatch"),  # same story
            _art("My wife hid $160,000 from me. Who’s right?", "https://x/4", 20, "rss:mw", "MarketWatch"),
            _art("Apple unveils a cheaper iPhone", "https://x/5", 25),
            _art("Wall Street slides as S&P 500 falls 2%", "https://x/6", 30),
            _art("Sensex ends flat as rupee steadies", "https://x/7", 35, "rss:et", "Economic Times"),
            _art("Form 4: director sold shares", "https://x/8", 40, "sec", "SEC EDGAR", "GOOGL", "insider")]
    arts += [_art(f"AMD headline number {i}", f"https://x/amd{i}", 50 + i, "yahoo", "Yahoo", "AMD") for i in range(6)]
    return wn.store_world(session, arts, {"Financial Times": "ok 3", "CNBC": "failed: 403"})


def test_world_frame_views_dedupe_and_caps(session):
    assert wn.is_stale(session)
    assert _seed(session) == 15 and not wn.is_stale(session)
    assert wn.is_stale(session, now=datetime.now(timezone.utc) + timedelta(minutes=25))
    held = [(h.ticker, h.name) for h in ps.active_holdings(session)]
    world = wn.world_frame(session, held, ["GOOGL", "AAPL"])
    titles = list(world["title"])
    assert titles[0].startswith("Nikkei") and world["published"].is_monotonic_decreasing
    assert sum(t.startswith("Alphabet delays") for t in titles) == 1  # one story from two feeds, shown once
    assert not any("wife" in t for t in titles) and not any("Form 4" in t for t in titles)
    assert not any(t.startswith("AMD headline") for t in titles)  # fetched for one followed company: not world news
    marks = dict(zip(world["title"], world["mark"]))
    assert marks["Alphabet delays quarterly report"] == "★" and marks["Apple unveils a cheaper iPhone"] == "◆"
    assert marks["Wall Street slides as S&P 500 falls 2%"] == "◆" and marks["Nikkei closes at a record as yen weakens"] == ""
    row = world.set_index("title").loc["Apple unveils a cheaper iPhone"]
    assert row["ticker"] == "AAPL" and "inside your funds" in row["why"]
    you = wn.world_frame(session, held, ["GOOGL", "AAPL"], view="For you", kinds=("news", "filing", "insider"))
    assert set(you["mark"]) == {"★", "◆"} and "Form 4: director sold shares" in set(you["title"])
    assert list(wn.world_frame(session, held, view="Asia")["region"]) == ["Japan", "India"]
    assert list(wn.world_frame(session, held, view="Rates")["title"]) == ["Bank of England holds rates"]
    assert list(wn.world_frame(session, held, topic="Technology")["title"])[0] == "Alphabet delays quarterly report"
    assert any("wife" in t for t in wn.world_frame(session, held, quality=False)["title"])
    src = wn.sources_frame(session).set_index("source")["last download"]
    assert src["Financial Times"] == "ok 3" and src["CNBC"].startswith("failed") and src["Nikkei Asia"] == "not tried yet"
    assert _seed(session) == 0  # nothing is stored twice


def test_store_drops_old_feed_items_but_keeps_filings(session):
    from sqlalchemy import func, select

    from invterm.db import models as m

    old = datetime.now(timezone.utc) - timedelta(days=wn.KEEP_DAYS + 5)
    a = _art("Old feed item", "https://x/old", 0)
    b = _art("Old filing", "https://x/oldf", 0, "sec", "SEC EDGAR", "GOOGL", "filing")
    a.published_at = b.published_at = old
    wn.store_world(session, [a, b])
    wn.store_world(session, [])
    assert list(session.scalars(select(m.NewsItem.title))) == ["Old filing"]
    assert session.scalar(select(func.count()).select_from(m.NewsItem)) == 1


def test_fetch_world_survives_a_failing_source_and_touches_no_database():
    feeds = [wn.FEED_BY_KEY["bbc"], wn.FEED_BY_KEY["cnbc"], wn.FEED_BY_KEY["ecb"]]

    def get(url):
        if "cnbc" in url:
            raise RuntimeError("403 Forbidden")
        return ATOM if "ecb" in url else RSS

    def yahoo(sym):
        if sym == "^FTSE":
            raise RuntimeError("no data")
        return [NewsArticle(ticker=sym, title=f"{sym} wrap", url=f"https://y/{sym}?utm_source=a", publisher="Yahoo",
                            published_at=NOW, category="news", verification="reported", source="yahoo", summary=None)]

    arts, status = wn.fetch_world(feeds, [("^GSPC", "US", None), ("^FTSE", "UK", None)], get=get, yahoo=yahoo)
    assert status["CNBC"].startswith("failed: 403") and status["Yahoo ^FTSE"].startswith("failed")
    assert status["BBC Business"].startswith("ok") and status["European Central Bank"] == "ok 1"
    assert status["Yahoo ^GSPC"] == "ok 1"
    assert {a.url for a in arts} >= {"https://example.org/a?id=7", "https://example.org/ecb?x=1", "https://y/^GSPC"}


def test_brief_lists_world_headlines_by_region(session):
    from invterm.terminal.brief import world_lines

    _seed(session)
    lines = world_lines(session, per_region=1)
    assert any(l.startswith("- **Asia:** [Nikkei closes") for l in lines)
    assert any(l.startswith("- **US:** ★ [Alphabet delays quarterly report](https://x/3)") for l in lines)
    assert len(lines) == len(set(lines)) and not any("wife" in l for l in lines)


def test_offline_mode_downloads_nothing(session, settings):
    assert wn.refresh_world_news(session, force=True).startswith("sample mode")


def test_board_covers_regions_and_sectors(session):
    from invterm.app.pages.terminal import board_frame, heat_frame
    from invterm.terminal.monitor import board_layout, get_board, sample_batch
    from invterm.terminal.universe import DEFAULT_MONITOR, HOME_INDICES, INDEX_GROUPS, SECTOR_GROUP

    layout = board_layout(session, [])
    assert {"US", "UK & Europe", "Asia-Pacific", "Americas & emerging", SECTOR_GROUP} <= set(layout)
    assert len(layout[SECTOR_GROUP]) == 11 and all(g in INDEX_GROUPS for g in ("US", "UK & Europe", "Asia-Pacific"))
    symbols = [sym for items in DEFAULT_MONITOR.values() for _, sym, _ in items]
    assert len(symbols) == len(set(symbols))  # nothing listed twice
    board, *_ = get_board(session, [], fetcher=sample_batch)
    wei = board_frame(board, INDEX_GROUPS, area=True)
    assert list(wei.columns) == ["Area", "Name", "Last", "Chg", "Chg %", "Ticker"]
    assert list(dict.fromkeys(wei["Area"])) == ["US", "Europe", "Asia", "Americas", "Futures"]
    assert {"Nifty 50 (India)", "CAC 40 (France)", "Bovespa (Brazil)"} <= set(wei["Name"])
    assert len(heat_frame(board, SECTOR_GROUP)) == 11
    home = board_frame(board, INDEX_GROUPS, area=True, only=HOME_INDICES)
    assert 15 <= len(home) <= 22 and set(home["Area"]) == set(wei["Area"])  # every part of the world, on one screen
    custom = board.assign(ticker="X" + board["ticker"])
    assert len(board_frame(custom, INDEX_GROUPS, only=HOME_INDICES)) == len(wei)  # unknown symbols are not hidden
    # a board stored before the regions were split still shows under its old group name
    legacy = board.assign(group=board["group"].replace({"UK & Europe": "Europe & Asia"}))
    assert "Eur/Asia" in set(board_frame(legacy, INDEX_GROUPS, area=True)["Area"])


def test_terminal_and_news_pages_show_the_world_feed(session, settings, engine):
    from streamlit.testing.v1 import AppTest

    _seed(session)
    session.commit()
    for page, expect in (("terminal", "WORLD NEWS"), ("news", "Where these headlines come from")):
        at = AppTest.from_string(f"""
import streamlit as st
from invterm.app import ui
ui.install_table_clicks()
ui.start_run("{page}")
from invterm.app.pages import {page} as p
p.render()
ui.open_pending()
""", default_timeout=60).run()
        assert not at.exception, at.exception
        text = " ".join([str(x.value) for x in at.markdown] + [e.label for e in at.expander])
        assert expect in text
        frames = [d.value for d in at.dataframe]
        assert any("title" in f.columns and f["title"].astype(str).str.contains("Nikkei closes").any() for f in frames)


def test_celebrity_property_sales_are_not_market_news():
    from invterm.research.world_news import is_noise

    assert is_noise("Joe Jonas has sold his luxury condo in Brooklyn's Olympia Dumbo tower for $6.5 million", "MarketWatch")
    assert not is_noise("US home sales fall to lowest since 2010", "MarketWatch")
    assert not is_noise("Alphabet sells stake in Arm", "Reuters")
