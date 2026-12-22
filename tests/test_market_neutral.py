"""The market views do not depend on what you own; one security's own dates live on its own page."""
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from invterm.research import calendar as cal
from invterm.research.news import add_manual_catalyst
from invterm.terminal import commands as cmd
from invterm.terminal import market_calendar as mc

DAY = date(2026, 12, 9)
PAYLOAD = {"data": {"rows": [
    {"time": "time-after-hours", "symbol": "AVGO", "name": "Broadcom Inc.", "marketCap": "$1,642,510,550,000",
     "fiscalQuarterEnding": "Oct/2026", "epsForecast": "$3.45", "noOfEsts": "11", "lastYearEPS": "$1.61"},
    {"time": "time-pre-market", "symbol": "CHWY", "name": "Chewy, Inc.", "marketCap": "$8,211,373,600",
     "fiscalQuarterEnding": "Oct/2026", "epsForecast": "$0.19", "noOfEsts": "9", "lastYearEPS": "$0.14"},
    {"time": "time-not-supplied", "symbol": "MTN", "name": "Vail Resorts, Inc.", "marketCap": "$4,857,586,700",
     "fiscalQuarterEnding": "Oct/2026", "epsForecast": "($5.42)", "noOfEsts": "5", "lastYearEPS": "($5.20)"},
    {"time": "time-not-supplied", "symbol": "", "name": "No symbol", "marketCap": "N/A"},
    {"time": "time-not-supplied", "symbol": "TINY", "name": "Tiny Co", "marketCap": "N/A", "epsForecast": ""}]}}


def test_parse_nasdaq_earnings():
    df = mc.parse_nasdaq_earnings(PAYLOAD, DAY)
    assert list(df.columns) == mc.EARNINGS_COLUMNS and list(df["ticker"]) == ["AVGO", "CHWY", "MTN", "TINY"]
    a = df.iloc[0]
    assert a["market_cap"] == 1642510550000.0 and a["session"] == "after the close" and a["eps_forecast"] == 3.45
    assert a["analysts"] == 11 and a["date"] == DAY
    assert df.iloc[2]["eps_forecast"] == -5.42 and df.iloc[2]["session"] == "time not given"
    assert pd.isna(df.iloc[3]["market_cap"]) and pd.isna(df.iloc[3]["eps_forecast"])
    assert len(mc.parse_nasdaq_earnings({}, DAY)) == 0 and len(mc.parse_nasdaq_earnings({"data": None}, DAY)) == 0


def test_biggest_and_weekdays():
    df = mc.parse_nasdaq_earnings(PAYLOAD, DAY)
    assert list(mc.biggest(df, 10e9)["ticker"]) == ["AVGO"]
    assert list(mc.biggest(df, 0, per_day=2)["ticker"]) == ["AVGO", "CHWY"]
    assert len(mc.biggest(df, 0)) == 4 and len(mc.biggest(None)) == 0
    days = mc.weekdays(date(2026, 12, 11), 3)  # a Friday
    assert days == [date(2026, 12, 11), date(2026, 12, 14), date(2026, 12, 15)]


def test_agenda_mixes_releases_and_big_earnings_in_date_order():
    earn = mc.parse_nasdaq_earnings(PAYLOAD, DAY)
    rel = pd.DataFrame([{"when": pd.Timestamp("2026-12-10 13:30", tz="Europe/London"), "area": "US",
                         "event": "CPI y/y", "forecast": "2.9%", "previous": "3.0%"},
                        {"when": pd.Timestamp("2026-12-30 13:30", tz="Europe/London"), "area": "UK",
                         "event": "Too far ahead", "forecast": "", "previous": ""}])
    out = mc.agenda(earn, rel, date(2026, 12, 7), days=7)
    assert list(out["what"]) == ["AVGO earnings · Broadcom Inc.", "US: CPI y/y"]  # small companies and far dates left out
    assert list(out["kind"]) == ["Earnings", "Economy"] and out.iloc[0]["ticker"] == "AVGO"
    assert out.iloc[0]["time"] == "post" and out.iloc[1]["time"] == "13:30"
    assert out.iloc[1]["detail"] == "forecast 2.9% · last 3.0%"
    assert len(mc.agenda(earn.iloc[0:0], rel.iloc[0:0], date(2026, 12, 7))) == 0


def test_key_dates_for_any_security(session, monkeypatch):
    today = date(2026, 12, 7)
    facts = {"earnings": [today + timedelta(days=20)], "earnings_estimate": True, "eps_avg": 1.25, "eps_low": 1.1,
             "eps_high": 1.4, "revenue_avg": 6.5e10, "ex_div": today + timedelta(days=3),
             "pay": today + timedelta(days=24), "per_share": 0.01, "currency": "USD", "history": [], "name": "AMD"}
    monkeypatch.setattr(cal, "security_calendar", lambda sym: facts)
    monkeypatch.setattr(cal, "past_earnings", lambda sym, limit=4: [
        {"date": today - timedelta(days=70), "reported": 1.2, "expected": 1.1, "surprise_pct": 9.1}])
    add_manual_catalyst(session, "AMD", "event", today + timedelta(days=40), "Product launch")
    add_manual_catalyst(session, "GOOGL", "event", today + timedelta(days=5), "Someone else's date")
    add_manual_catalyst(session, "AMD", "event", today - timedelta(days=5), "Already happened")
    info = cal.key_dates("amd", session, today)  # not held: it still gets its own calendar
    up = info["upcoming"]
    assert [(e.kind, (e.date - today).days) for e in up] == [("ex-dividend", 3), ("earnings", 20),
                                                             ("dividend paid", 24), ("event", 40)]
    assert not up[1].confirmed and "1.25" in up[1].detail and up[3].title == "Product launch"
    assert all(e.ticker == "AMD" for e in up) and info["past"][0]["surprise_pct"] == 9.1 and info["note"] == ""


def test_key_dates_fund_without_dates_says_why(session, monkeypatch):
    monkeypatch.setattr(cal, "security_calendar", lambda sym: {"earnings": [], "history": [],
                                                               "name": "iShares Core S&P 500 UCITS ETF Acc"})
    monkeypatch.setattr(cal, "past_earnings", lambda sym, limit=4: [])
    info = cal.key_dates("CSP1.L", session, date(2026, 12, 7))
    assert info["upcoming"] == [] and "fund has no earnings report" in info["note"]


def test_ern_opens_the_key_dates_tab():
    from invterm.app import ui

    assert ui.SECTIONS[1] == "Key dates" and ui.SECTION_FOR_CODE["ERN"] == "Key dates"
    assert cmd.parse("AMD DATES").func == "ERN" and cmd.parse("AMD DATES").ticker == "AMD"


def test_market_wording_names_no_holding():
    """Market-wide pages explain things in general terms, not through one stock."""
    import inspect

    from invterm.app import drill
    from invterm.app.pages import eco
    from invterm.terminal import macro

    from invterm.advisor import core
    from invterm.app import navigation
    from invterm.app.pages import des, launchpad

    for mod in (drill, eco, macro, des, launchpad, navigation, cmd, core):
        text = inspect.getsource(mod)
        assert "GOOGL" not in text and "ALPHABET" not in text.upper(), mod.__name__


def test_peers_for_any_security(session, monkeypatch):
    from invterm.db.session import set_setting
    from invterm.terminal import equity_plus as eq

    got, src = eq.peers("JPM", session)  # in one of the terminal's groups: no network needed
    assert got == ["BAC", "C", "WFC", "GS", "MS"] and "US banks" in src
    got, src = eq.peers("INTC", session)  # a holding is treated like any other company
    assert "AMD" in got and "INTC" not in got and "Semiconductors" in src
    assert eq.group_peers("CSP1.L") == ([], "")  # the group of your own trackers is not a peer list
    monkeypatch.setattr(eq, "industry_peers", lambda sym, limit=7: (["GM", "F"], "Auto Manufacturers"))
    got, src = eq.peers("TSLA", session)
    assert got == ["GM", "F"] and "Auto Manufacturers" in src
    set_setting(session, "terminal_peers", {"TSLA": ["RIVN", "TSLA"]})
    assert eq.peers("TSLA", session) == (["RIVN"], "your peer list")
    assert eq.parse_industry_peers(["TSLA", "GM", "F", "RIVN"], "tsla", 2) == ["GM", "F"]


def test_research_page_does_not_open_on_a_holding():
    import inspect

    from invterm.app.pages import des

    src = inspect.getsource(des.render)
    assert "held[0]" not in src and "active_holdings" not in src


def test_market_tape_can_leave_holdings_out():
    import inspect

    from invterm.app.pages import launchpad, terminal

    assert "holdings=False" in inspect.getsource(launchpad.live)
    assert inspect.signature(terminal.tape).parameters["holdings"].default is True


# --------------------------------------------------------------------------- earnings from Yahoo when Nasdaq hangs
YAHOO = pd.DataFrame({
    "Company": ["Broadcom Inc.", "Driven Brands Holdings Inc.", "No time Co"],
    "Marketcap": [1.6e12, 1.79e9, float("nan")],
    "Event Name": ["Q4 2026 Earnings Announcement", "Q3 2026 Earnings Announcement", "Shareholder meeting"],
    "Event Start Date": pd.to_datetime(["2026-12-09 21:00", "2026-12-10 03:00", "2026-12-10 15:00"], utc=True),
    "Timing": ["AMC", "BMO", "TNS"], "EPS Estimate": [3.4, 0.28, float("nan")],
    "Reported EPS": [float("nan")] * 3, "Surprise(%)": [float("nan")] * 3},
    index=pd.Index(["AVGO", "DRVN", "NOTM"], name="Symbol"))


def test_parse_yahoo_earnings():
    df = mc.parse_yahoo_earnings(YAHOO)
    assert list(df.columns) == mc.EARNINGS_COLUMNS and list(df["ticker"]) == ["AVGO", "DRVN", "NOTM"]
    a, d, n = df.iloc[0], df.iloc[1], df.iloc[2]
    assert a["date"] == DAY and a["session"] == "after the close" and a["quarter"] == "Q4 2026"
    assert d["date"] == DAY  # 03:00 UTC is still the evening before in New York
    assert d["session"] == "before the open" and d["eps_forecast"] == 0.28
    assert n["session"] == "time not given" and n["quarter"] == "" and pd.isna(n["market_cap"])
    assert len(mc.parse_yahoo_earnings(None)) == 0 and len(mc.parse_yahoo_earnings(YAHOO.iloc[0:0])) == 0


def test_combine_prefers_nasdaq_and_fills_blanks_from_yahoo():
    nas = mc.parse_nasdaq_earnings(PAYLOAD, DAY)
    out = mc.combine(nas, mc.parse_yahoo_earnings(YAHOO))
    assert out["ticker"].is_unique and {"AVGO", "CHWY", "DRVN", "NOTM"} <= set(out["ticker"])
    avgo = out[out["ticker"] == "AVGO"].iloc[0]
    assert avgo["analysts"] == 11 and avgo["eps_forecast"] == 3.45  # Nasdaq's row kept
    assert len(mc.combine(None, mc.parse_yahoo_earnings(YAHOO))) == 3  # Yahoo alone when Nasdaq is down
    assert len(mc.combine(nas, None)) == 4 and len(mc.combine(None, None)) == 0


def test_calendar_does_not_wait_on_a_dead_nasdaq(monkeypatch):
    """Nasdaq hanging made the Calendar page take most of a minute. One failure now rests it, and Yahoo's list
    is shown on its own."""
    import time

    from invterm.terminal import world as W

    calls = []

    def hang(*a, **k):
        calls.append(k.get("timeout"))
        raise TimeoutError("no answer")

    monkeypatch.setattr(W, "_get_json", hang)
    monkeypatch.setattr(W, "_nasdaq_down_until", 0.0)
    monkeypatch.setattr(mc, "_offline", lambda: False)
    monkeypatch.setattr(mc, "_yahoo_span", lambda a, b: mc.parse_yahoo_earnings(YAHOO))
    monkeypatch.setattr(mc, "_earnings_day", mc._earnings_day.__wrapped__)
    out = mc.earnings_calendar(5, DAY)
    assert set(out["ticker"]) == {"AVGO", "DRVN", "NOTM"}
    assert calls and all(t <= W.NASDAQ_TIMEOUT_S <= 5 for t in calls)
    n = len(calls)
    t = time.monotonic()
    mc.earnings_calendar(5, DAY)
    assert len(calls) == n and time.monotonic() - t < 1  # rested: no new call, no wait


def test_beat_screen_keeps_yahoo_rows_without_an_analyst_count(monkeypatch):
    from invterm.research import earnings_beat as eb

    monkeypatch.setattr(eb, "_offline", lambda: True)
    sc = eb.run(mc.parse_yahoo_earnings(YAHOO), min_cap=1e9)
    assert sc.asked == 2  # AVGO and DRVN have a forecast; NOTM has no size
