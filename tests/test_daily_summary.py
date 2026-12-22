"""The day in one minute: who moved the portfolio, why, and a phone version with no pound amounts."""
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from invterm.db import models as m
from invterm.portfolio.valuation import PortfolioValuation
from invterm.terminal import daily_summary as ds_

WEEKDAY = datetime(2026, 12, 3, 22, 15, tzinfo=timezone.utc)     # a Thursday evening
SATURDAY = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


def valuation(rows) -> PortfolioValuation:
    """rows: (ticker, name, currency, value now, day change in pounds, day %)."""
    h = pd.DataFrame([{"ticker": t, "account": "A", "name": n, "currency": c, "value_base": val,
                       "day_change_base": chg, "day_change_pct": pct, "stale": False} for t, n, c, val, chg, pct in rows])
    total = float(h["value_base"].sum())
    return PortfolioValuation(h, "GBP", total, 0.0, total, None, float(h["day_change_base"].sum()), None)


def board(**chg) -> pd.DataFrame:
    return pd.DataFrame([{"ticker": k.replace("_", "^", 1) if k.startswith("_") else k, "chg_pct": v}
                         for k, v in chg.items()])


MIX = [("GOOGL", "Alphabet", "USD", 1500.0, -160.0, -9.6),
       ("CSP1.L", "iShares Core S&P 500 UCITS ETF Acc", "GBP", 1200.0, -14.6, -1.2),
       ("HSPX.L", "HSBC S&P 500 UCITS ETF", "GBP", 900.0, -11.9, -1.3),
       ("VWRP.L", "Vanguard FTSE All-World UCITS ETF Acc", "GBP", 1000.0, -12.1, -1.2)]
BOARD = board(_GSPC=-1.5, _NDX=-2.6, _FTSE=0.5, **{"GBPUSD=X": -0.4})


def news(s, ticker, title, hours_ago=3, publisher="Reuters"):
    s.add(m.NewsItem(ticker=ticker, title=title, url=f"https://example.com/{abs(hash(title))}", publisher=publisher,
                     published_at=datetime.now(timezone.utc) - timedelta(hours=hours_ago), category="news",
                     source="yahoo"))
    s.flush()


def test_movers_give_points_of_the_whole_portfolio():
    mv = ds_.movers(valuation(MIX))
    assert list(mv["ticker"]) == ["GOOGL", "CSP1.L", "VWRP.L", "HSPX.L"]            # biggest move in pounds first
    assert mv["points"].sum() == pytest.approx(valuation(MIX).day_change_pct)
    assert list(mv["fund"]) == [False, True, True, True]


def test_summary_names_the_holding_that_did_it_and_the_news(session):
    news(session, "GOOGL", "Alphabet delays quarterly filing as chip export rules tighten")
    news(session, "GOOGL", "Alphabet: an old story from last week", hours_ago=200)
    r = ds_.build_summary(session, valuation(MIX), BOARD, WEEKDAY)
    assert r["title"] == "Evening wrap, Thu 3 Dec: -4.1%"
    first, second, third = r["short"].split("\n")[:3]
    assert first == "Your portfolio fell 4.1% today (S&P 500 -1.5%, Nasdaq 100 -2.6%, FTSE 100 +0.5%)."
    assert second.startswith("GOOGL did most of it: down 9.6%") and "points of your total" in second
    assert third == 'In the news: "Alphabet delays quarterly filing as chip export rules tighten" (Reuters).'
    assert "Your 3 funds moved between -1.3% and -1.2%, in line with the S&P 500 (-1.5%)." in r["short"]
    assert "The pound fell 0.4% against the dollar, which adds to" in r["short"]
    assert "£" not in r["short"] and "£" not in r["title"]                     # the phone version has no amounts
    assert "fell £198.60 (4.1%)" in r["detail"] and "| GOOGL | -9.60% | -£160.00 |" in r["detail"]


def test_no_headline_says_whether_it_was_the_market_or_the_share(session):
    r = ds_.build_summary(session, valuation(MIX), BOARD, WEEKDAY)
    assert "the market only moved -2.6%, so this was the share's own move" in r["short"]
    calm = [("GOOGL", "Alphabet", "USD", 1500.0, -36.9, -2.4)] + MIX[1:]
    r = ds_.build_summary(session, valuation(calm), BOARD, WEEKDAY)
    assert "it moved with the market (-2.6%)" in r["short"]


def test_a_fund_led_day_points_at_its_index(session):
    funds = [("CSP1.L", "iShares Core S&P 500 UCITS ETF Acc", "GBP", 900.0, -14.0, -1.5),
             ("GOOGL", "Alphabet", "USD", 100.0, 0.5, 0.5)]
    r = ds_.build_summary(session, valuation(funds), BOARD, WEEKDAY)
    assert "CSP1 did most of it: down 1.5%" in r["short"] and "It tracks the S&P 500, which moved -1.5%." in r["short"]
    assert "The rest: GOOGL +0.5%." in r["short"]


def test_flat_days_weekends_and_small_currency_moves(session):
    flat = [("CSP1.L", "iShares Core S&P 500 UCITS ETF Acc", "GBP", 900.0, 0.1, 0.01)]
    r = ds_.build_summary(session, valuation(flat), board(_GSPC=0.0), WEEKDAY)
    assert r["title"] == "Evening wrap, Thu 3 Dec: flat" and r["short"].startswith("Your portfolio barely moved today")
    assert "pound" not in r["short"]
    r = ds_.build_summary(session, valuation(MIX), board(_GSPC=-1.5, **{"GBPUSD=X": 0.1}), SATURDAY)
    assert "fell 4.1% yesterday" in r["short"] and r["title"].startswith("Evening wrap, Fri 4 Dec") and "pound" not in r["short"]     # 0.1% is not worth a line
    assert not ds_.is_market_day(SATURDAY) and ds_.is_market_day(WEEKDAY)


def test_a_morning_summary_never_mixes_today_with_the_last_us_session(session):
    """10:20 UK on a Tuesday: GOOGL's move is pre-market (today), the S&P 500 figure is Monday's close."""
    morning = datetime(2026, 12, 8, 10, 20, tzinfo=timezone.utc)
    rows = [("GOOGL", "Alphabet", "USD", 1500.0, 20.7, 1.4), ("VWRP.L", "Vanguard FTSE All-World UCITS ETF Acc", "GBP", 1000.0, 4.0, 0.4),
            ("CSP1.L", "iShares Core S&P 500 UCITS ETF Acc", "GBP", 1200.0, 4.8, 0.4)]
    b = pd.DataFrame([{"ticker": "^GSPC", "chg_pct": -1.0, "as_of": "2026-12-07"},
                      {"ticker": "^NDX", "chg_pct": -1.6, "as_of": "2026-12-07"},
                      {"ticker": "^FTSE", "chg_pct": 0.1, "as_of": "2026-12-08"}])
    r = ds_.build_summary(session, valuation(rows), b, morning)
    assert r["title"].startswith("So far today, Tue 8 Dec")
    assert "(S&P 500 -1.0% on Monday, Nasdaq 100 -1.6% on Monday, FTSE 100 +0.1%)" in r["short"]
    assert "the market only moved" not in r["short"] and "moved with the market" not in r["short"]
    assert "in line with the S&P 500" not in r["short"]


def test_coming_up_lists_results_and_dividends_this_week(session):
    today = WEEKDAY.date()
    session.add(m.Catalyst(ticker="GOOGL", kind="earnings", event_date=today + timedelta(days=3), description="Q3", source="test"))
    session.add(m.Catalyst(ticker="GOOGL", kind="earnings", event_date=today + timedelta(days=30), description="later", source="test"))
    session.add(m.Catalyst(ticker="AAPL", kind="earnings", event_date=today + timedelta(days=2), description="not held", source="test"))
    session.flush()
    r = ds_.build_summary(session, valuation(MIX), BOARD, WEEKDAY)
    assert f"Coming up: GOOGL results on {today + timedelta(days=3):%a %-d %b}." in r["short"]
    assert "AAPL" not in r["short"]


def test_nothing_to_say_without_holdings_or_prices(session):
    empty = PortfolioValuation(pd.DataFrame(), "GBP", 0.0, 0.0, 0.0, None, None, None)
    assert ds_.build_summary(session, empty, BOARD, WEEKDAY) is None


def test_summary_command_and_overview_panel(settings, engine):
    from streamlit.testing.v1 import AppTest
    from typer.testing import CliRunner

    from invterm.cli import app
    from invterm.db.session import session_scope
    from invterm.portfolio.service import add_or_update_holding

    with session_scope(engine) as s:
        add_or_update_holding(s, "GOOGL", 5.0, "USD", 150.0, account="General Investment", name="Alphabet")
        add_or_update_holding(s, "CSP1.L", 6.0, "GBP", 100.0, account="Stocks & Shares ISA",
                              name="iShares Core S&P 500 UCITS ETF Acc")
    r = CliRunner().invoke(app, ["summary", "--send"])
    assert r.exit_code == 0 and ("Evening wrap," in r.output or "So far today," in r.output) and "Sent as: Your portfolio" in r.output
    with session_scope(engine) as s:
        from invterm.db.session import get_setting

        kept = get_setting(s, "daily_summary_latest")
        assert kept["date"] and "£" not in kept["short"]
    at = AppTest.from_string("from invterm.app.pages import overview as p\np.render()", default_timeout=120)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("Your day in one minute" in x.value for x in at.markdown)


def test_the_evening_job_sends_the_summary_on_weekdays():
    import inspect

    from invterm.jobs import runner

    src = inspect.getsource(runner.run_job)
    assert "write_summary" in src and "evening_on_time" in src
    assert any("Evening wrap" in row[0] for row in runner.AUTOMATION_MATRIX)
