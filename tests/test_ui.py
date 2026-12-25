"""Pure helpers behind the Bloomberg-style UI: table detection, formatting, command routing, offline data."""
from __future__ import annotations

import pandas as pd


def test_kind_detects_tables():
    from invterm.app.ui import _kind

    assert _kind(pd.DataFrame({"ticker": ["GOOGL", "CSP1.L"], "x": [1, 2]})) == ("security", "ticker")
    assert _kind(pd.DataFrame({"title": ["a"], "url": ["https://x"]}))[0] == "news"
    assert _kind(pd.DataFrame({"message": ["m"], "severity": ["info"]}))[0] == "alert"
    assert _kind(pd.DataFrame({"ticker": ["not a ticker at all"]}))[0] is None
    assert _kind(pd.DataFrame({"a": [1]}))[0] is None


def test_styled_formats_and_colours():
    from invterm.app.ui import styled

    sty = styled(pd.DataFrame({"Ticker": ["A"], "Value £": [1234.5], "Chg %": [-1.2]}))
    html = sty.to_html()
    assert "1,234.50" in html and "-1.20" in html
    assert "#FF5C5C" in html.upper() or "ff5c5c" in html.lower()


def test_command_routing():
    from invterm.app.navigation import route

    assert route("HOLD") == {"page": "portfolio"}
    assert route("googl") == {"security": "GOOGL", "section": "Overview"}
    assert route("GOOGL ANR <GO>") == {"security": "GOOGL", "section": "Analysts"}
    assert route("GOOGL RES") == {"research": "GOOGL"}
    assert route("GOOGL SENT") == {"security": "GOOGL", "section": "Sentiment"}
    assert route("CSP1 FUND") == {"security": "CSP1", "section": "Fund"}
    assert route("WEI") == {"term": "WEI"}
    assert route("GC") == {"term": "GC"}
    assert route("") == {}


def test_hub_routing():
    """The hub: page codes and their aliases, the research page per ticker, and questions for the advisor."""
    from invterm.app.navigation import PAGE_CODES, SECTION_ORDER, route

    assert SECTION_ORDER[:5] == ["Find", "World", "Decide", "Trade", "Grow"]
    assert {sec for _, _, sec in PAGE_CODES.values()} == set(SECTION_ORDER)
    assert route("portfolio") == {"page": "overview"} and route("import") == {"page": "portfolio"}
    assert route("MKT") == {"page": "launchpad"} and route("home") == {"page": "launchpad"}
    assert route("HMAP") == {"page": "heatmap"} and route("isa") == {"page": "planning"}
    assert route("DES") == {"page": "des"}
    assert route("GOOGL DES") == {"page": "des", "ticker": "GOOGL"}
    assert route("csp1 des", ["CSP1.L"]) == {"page": "des", "ticker": "CSP1.L"}
    assert route("ASK") == {"page": "ask"}
    assert route("ASK should I add to GOOGL?") == {"ask": "should I add to GOOGL?"}
    assert route("GOOGL GP") == {"security": "GOOGL", "section": "Chart"}  # the quick-look window still works


def test_page_codes_cover_every_page():
    import importlib.util

    from invterm.app.navigation import PAGE_CODES

    for code, (_, mod, _) in PAGE_CODES.items():
        assert importlib.util.find_spec(f"invterm.app.pages.{mod}") is not None, code


def test_security_offline(settings):
    from invterm.terminal import security as sec

    for rng in sec.RANGES:
        df = sec.bars("AAPL", rng)
        assert {"open", "high", "low", "close"} <= set(df.columns)


def test_price_figure_candle_and_line():
    from invterm.app.ui import price_figure

    idx = pd.date_range("2026-01-01", periods=30, freq="B")
    df = pd.DataFrame({"open": range(30), "high": range(1, 31), "low": range(30), "close": range(30),
                       "volume": [100] * 30}, index=idx)
    assert price_figure(df, "Candle", avg_cost=10.0).data[0].type == "candlestick"
    assert price_figure(df, "Line").data[0].type == "scatter"


def test_extended_session():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from invterm.providers.yahoo import extended_session

    ny = ZoneInfo("America/New_York")
    today = datetime.now(ny)
    if today.weekday() >= 5:
        return  # weekend: no session today
    at = lambda h, m: today.replace(hour=h, minute=m)  # noqa: E731
    assert extended_session("GOOGL", at(8, 0)) == "pre"
    assert extended_session("GOOGL", at(12, 0)) is None
    assert extended_session("GOOGL", at(17, 0)) == "post"
    assert extended_session("CSP1.L", at(8, 0)) is None


def test_chart_bars_sit_side_by_side_with_clean_ticks():
    """Bars take one slot each (no overnight or weekend gaps); ticks fall on hours, days, months or years."""
    import pandas as pd

    from invterm.app.ui import _bar_labels, price_figure

    idx = pd.date_range("2026-11-30 14:30", periods=5 * 26, freq="15min")
    idx = idx[idx.indexer_between_time("14:30", "21:00")]  # five sessions, US hours in UK time
    labels, ticks, text = _bar_labels(idx, intraday=True)
    assert len(labels) == len(idx) and len(set(labels)) == len(idx)
    assert text and all(t.startswith(("Mon", "Tue", "Wed", "Thu", "Fri")) for t in text)
    one_day = idx[idx.normalize() == idx[0].normalize()]
    _, _, text = _bar_labels(one_day, intraday=True)
    assert text[0].count(":") == 1  # hours
    daily = pd.bdate_range(end="2026-12-04", periods=250)
    _, ticks, text = _bar_labels(daily, intraday=False)
    assert 6 <= len(ticks) <= 13 and "Dec 2025" in text  # the first tick carries the year
    df = pd.DataFrame({"open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0, "volume": 10}, index=daily)
    fig = price_figure(df, "Candle", sma_lines={"50-day avg": pd.Series(1.0, index=daily)})
    assert fig.layout.xaxis.type == "category"
    assert [tr.name for tr in fig.data][:2] == ["Price", "50-day avg"]
    assert all(v == v for v in fig.data[1].y[:10])  # the average covers the start of the window


def test_sma_lines_cover_the_window(settings):
    from invterm.terminal import security as sec

    lines = sec.sma_lines("AAPL", "1Y")
    assert set(lines) == {"50-day avg", "200-day avg"}
    year_ago = __import__("pandas").Timestamp.now().normalize() - __import__("pandas").Timedelta(days=360)
    assert lines["200-day avg"].index[0] <= year_ago
    assert sec.sma_lines("AAPL", "1D") == {}


def test_range_control_keeps_its_selection(monkeypatch):
    import streamlit as st

    from invterm.app.ui import _keep_selected

    st.session_state["k_rng"] = "1Y"
    _keep_selected("k_rng", "1D")()
    st.session_state["k_rng"] = None  # the selected option was clicked again
    _keep_selected("k_rng", "1D")()
    assert st.session_state["k_rng"] == "1Y"


def test_menu_order_and_what_is_left_out():
    """Every page keeps its code; only the old home screen and finished onboarding leave the sidebar menu."""
    from invterm.app.navigation import PAGE_CODES, in_menu, route

    def menu(section, onboarded=True):
        return [c for c, (_, mod, sec) in PAGE_CODES.items() if sec == section and in_menu(mod, onboarded)]

    assert menu("Find") == ["MKT", "HMAP", "NEWS", "CAL", "BEAT", "SCRN", "IDEA", "PICK"]
    assert menu("World") == ["ECO", "FXC", "NRG", "BMAP"]
    assert menu("Decide") == ["DES", "ASK", "DCF", "RES", "DS", "LT", "WL", "THES", "CALC"]
    assert menu("Trade") == ["SWNG", "TRAD", "ARB"]
    assert menu("Grow") == ["OVER", "PERF", "RISK", "PLAN", "TAX"]
    assert menu("System") == ["HOLD", "SET"] and menu("System", onboarded=False) == ["HOLD", "SET", "ONB"]
    assert route("TERM") == {"page": "terminal"} and route("ONB") == {"page": "onboarding"}  # still reachable
    titles = [t for t, _, _ in PAGE_CODES.values()]
    assert len(titles) == len(set(titles))


def test_portfolio_pages_do_not_repeat_each_other():
    """Totals live on My Portfolio (OVER); Holdings & Import is the record. Market tables stay on their own pages."""
    import inspect

    from invterm.app.pages import overview, portfolio

    over, hold = inspect.getsource(overview), inspect.getsource(portfolio)
    assert "ui.tile(" in over and "ui.tile(" not in hold
    for gone in ("opportunities_frame", "catalysts_frame", "news_frame", "latest_screen_table"):
        assert gone not in over


def test_dates_and_trade_results_have_one_home():
    """Catalyst dates are on the Calendar only, and trade statistics on the Trade Journal only."""
    import inspect

    from invterm.app.pages import calendar, news, performance, trades

    assert "catalysts_frame" not in inspect.getsource(news) and "add_manual_catalyst" not in inspect.getsource(news)
    assert "add_manual_catalyst" in inspect.getsource(calendar)
    assert "trade_stats" not in inspect.getsource(performance) and "trade_stats" in inspect.getsource(trades)


def test_no_second_heading_inside_the_app():
    from streamlit.testing.v1 import AppTest

    body = "from invterm.app.common import page_title\npage_title('Calendar')"
    assert [t.value for t in AppTest.from_string(body).run().title] == ["Calendar"]
    inside = AppTest.from_string("import streamlit as st\nst.session_state['_page'] = 'calendar'\n" + body).run()
    assert not inside.title
