"""Phase 4: research reports, trades, watchlists, news, stored screens, and every
page rendering against populated data."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from invterm.db import models as m
from invterm.db.models import HistoryOverwriteError
from invterm.providers.base import CalendarEvent, NewsArticle
from invterm.research import watchlists as wl
from invterm.research.analyzer import analyze
from invterm.research.news import catalysts_frame, news_frame, refresh_news
from invterm.research.report import SECTIONS, build_report, save_report, to_markdown
from invterm.research.screener import latest_screen_table, load_screen, run_screen
from invterm.trades import service as ts

TICKERS = ["AAPL", "MSFT", "GOOGL", "SHEL.L", "VOD.L", "SAP.DE", "ASML.AS", "JPM"]


# ----------------------------------------------------------------------------- report
def test_report_has_27_sections_and_sources(session, ds):
    sa = analyze(session, ds, "AAPL")
    r = build_report(session, sa, "long_term")
    assert [x["title"] for x in r["sections"]] == SECTIONS and len(r["sections"]) == 27
    srcs = r["sections"][26]["body"]
    assert any("share price" in x for x in srcs) and any("Research date" in x for x in srcs)
    assert r["sample_data"] and "SAMPLE DATA" in r["sections"][23]["body"][0]
    md = to_markdown(r)
    assert "### 27. Sources and research date" in md and "Why it could fail" in md


def test_report_never_fills_missing_values(session, ds):
    sa = analyze(session, ds, "AAPL", persist=False)
    sa.price, sa.price_label, sa.valuation, sa.lt_levels = None, "unavailable", None, None
    r = build_report(session, sa, "long_term")
    body = {x["title"]: x["body"] for x in r["sections"]}
    assert body["Current share price"].startswith("Live price unavailable")
    for k in ("Current valuation", "Expected upside", "Ideal entry price", "Price target"):
        assert body[k].startswith("Unavailable")


def test_stale_price_is_labelled(session, ds):
    sa = analyze(session, ds, "MSFT", persist=False)
    sa.price_stale = True
    r = build_report(session, sa, "swing")
    assert r["sections"][2]["body"].startswith("LAST VERIFIED PRICE")


def test_reports_are_append_only(session, ds):
    sa = analyze(session, ds, "GOOGL")
    r1 = save_report(session, sa, "swing")
    r2 = save_report(session, analyze(session, ds, "GOOGL"), "swing")
    assert r1.id != r2.id and session.query(m.ResearchReport).count() == 2
    r1.markdown = "edited"
    with pytest.raises(HistoryOverwriteError):
        session.flush()
    session.rollback()


# ----------------------------------------------------------------------------- trades
def test_stop_rules(session):
    t = ts.open_trade(session, "actual", "AAPL", "swing", date(2026, 10, 1), 100, 10, "USD", stop=90, target=130)
    ts.move_stop(session, t, 95)  # tighten: fine
    with pytest.raises(ts.TradeError, match="reason"):
        ts.move_stop(session, t, 92)
    with pytest.raises(ts.TradeError, match="initial stop"):
        ts.move_stop(session, t, 85, reason="support moved after re-check of chart")
    ts.move_stop(session, t, 92, reason="re-anchored to the new swing low after earnings gap")
    assert t.initial_stop == 90 and t.stop == 92
    assert sum(1 for h in t.stop_history if h.get("loosened")) == 1
    t.initial_stop = 80
    with pytest.raises(HistoryOverwriteError):
        session.flush()
    session.rollback()


def test_trade_validation(session):
    with pytest.raises(ts.TradeError):
        ts.open_trade(session, "actual", "AAPL", "swing", date.today(), 100, 1, "USD", stop=105)
    with pytest.raises(ts.TradeError):
        ts.open_trade(session, "actual", "AAPL", "swing", date.today(), -1, 1, "USD")
    t = ts.open_trade(session, "actual", "AAPL", "swing", date(2026, 1, 5), 100, 1, "USD", stop=95)
    with pytest.raises(ts.TradeError):
        ts.close_trade(session, t, date(2026, 1, 1), 110, "target hit")


def test_trade_stats_and_separation(session):
    data = [("A", 100, 120, 90), ("B", 100, 90, 90), ("C", 50, 60, 45), ("D", 20, 19, 18)]
    for i, (tk, e, x, stp) in enumerate(data):
        t = ts.open_trade(session, "actual", tk, "swing", date(2026, 1, 1 + i), e, 10, "USD", stop=stp,
                          score_at_entry=60 + i * 10)
        ts.close_trade(session, t, date(2026, 2, 1 + i), x, "x")
    h = ts.open_trade(session, "hypothetical", "Z", "swing", date(2026, 1, 1), 10, 100, "USD", stop=9)
    ts.close_trade(session, h, date(2026, 1, 20), 30, "target hit")
    df = ts.trades_frame(session, "actual")
    st = ts.trade_stats(df, "actual")
    assert st.n_closed == 4 and st.win_rate == 50.0
    # wins: +200, +100 ; losses: -100, -10
    assert st.profit_factor == pytest.approx(300 / 110, abs=0.01)
    assert st.total_return_pct == pytest.approx(190 / (1000 + 1000 + 500 + 200) * 100, abs=0.01)
    assert st.max_drawdown_pct < 0
    assert st.by_score is not None and len(st.by_score)
    # hypothetical stays out of actual figures and actual realised P/L
    assert "Z" not in set(df["ticker"])
    mixed = pd.concat([df.assign(kind="actual"), ts.trades_frame(session, "hypothetical").assign(kind="hypothetical")])
    with pytest.raises(ts.TradeError):
        ts.trade_stats(mixed, "actual")


# ----------------------------------------------------------------------------- watchlists
def test_watchlist_snapshot_and_changes(session, ds):
    analyze(session, ds, "AAPL")
    lst = session.query(m.Watchlist).filter_by(kind="long_term").one()
    it = wl.add_item(session, lst, "aapl")
    assert it.original_score is not None and it.price_when_added is not None
    assert wl.add_item(session, lst, "AAPL").id == it.id  # no duplicates
    it.original_score = it.original_score - 20
    it.original_label = "SELL"
    df = wl.watchlist_table(session, lst)
    row = df.iloc[0]
    assert "score" in row["thesis_change"] and "SELL→" in row["thesis_change"]
    assert row["price_basis"].startswith("at last analysis")  # never presented as live


def test_near_entry():
    assert wl.near_entry(101, 95, 100) and not wl.near_entry(110, 95, 100) and not wl.near_entry(None, 1, 2)


# ----------------------------------------------------------------------------- news
class FakeNews:
    name = "fake"

    def get_news(self, t):
        return [NewsArticle(t, f"{t} raises guidance", f"https://x.test/{t}/1", "Wire",
                            datetime.now(timezone.utc), "news", "reported", "fake"),
                NewsArticle(t, f"{t} hosts event", f"https://x.test/{t}/2", "Wire",
                            datetime.now(timezone.utc), "news", "reported", "fake")]

    def get_calendar(self, t):
        return [CalendarEvent(t, "earnings", date.today() + timedelta(days=10), "Q4 results", "fake",
                              verification="verified")]

    def get_filings(self, t):
        raise RuntimeError("down")


def test_news_refresh_dedupes_and_reports_errors(session, ds):
    ds.news_providers = [FakeNews()]
    out = refresh_news(session, ds, ["AAPL", "MSFT"])
    assert out["articles"] == 4 and out["events"] == 2 and len(out["errors"]) == 2
    out2 = refresh_news(session, ds, ["AAPL"])
    assert out2["articles"] == 0 and out2["events"] == 0
    nf = news_frame(session, ["AAPL"])
    assert len(nf) == 2 and nf["important"].sum() == 1
    assert len(catalysts_frame(session, ["AAPL"])) == 1


# ----------------------------------------------------------------------------- screen storage
def test_screen_saved_and_merged(session, ds):
    run_screen(session, ds, tickers=TICKERS[:4])
    df, meta = load_screen(session)
    first = set(df["ticker"])
    run_screen(session, ds, tickers=TICKERS[4:6])
    df2, _ = load_screen(session)
    assert first <= set(df2["ticker"]) and {"VOD.L", "SAP.DE"} & set(df2["ticker"])
    assert "trailing_pe" in df2 and "screened_at" in df2
    t = latest_screen_table(session)
    assert "upside" in t and "lt_upside" in t


# ----------------------------------------------------------------------------- pages with data
@pytest.fixture()
def populated(settings, engine):
    from invterm.db.session import session_scope
    from invterm.portfolio import service as ps
    from invterm.providers.service import build_data_service

    with session_scope(engine) as s:
        ds = build_data_service(s)
        ps.add_or_update_holding(s, "AAPL", 10, "USD", 150.0)
        ps.add_or_update_holding(s, "VOD.L", 500, "GBP", 0.80, category="Swing trading")
        ps.set_cash(s, "GBP", 1000)
        res = run_screen(s, ds, tickers=TICKERS)
        save_report(s, analyze(s, ds, "MSFT"), "long_term")
        wl.refresh_auto_watchlists(s, res.rows)
        lst = s.query(m.Watchlist).filter_by(kind="swing").one()
        wl.add_item(s, lst, "GOOGL")
        t = ts.open_trade(s, "actual", "AAPL", "swing", date(2026, 9, 1), 150, 10, "USD", stop=140)
        ts.close_trade(s, t, date(2026, 9, 20), 165, "target hit")
        ts.open_trade(s, "hypothetical", "MSFT", "long_term", date(2026, 9, 1), 300, 3, "USD", stop=250)
        ds.news_providers = [FakeNews()]
        refresh_news(s, ds, ["AAPL", "VOD.L"])
    return settings


PAGES = ["overview", "portfolio", "screener", "opportunities", "swing", "long_term", "watchlists", "news",
         "trades", "performance", "research", "settings"]


def _page_app(page: str, state: dict | None = None) -> AppTest:
    at = AppTest.from_string(f"""
from invterm.app.pages import {page} as p
p.render()
""", default_timeout=120)
    for k, v in (state or {}).items():
        at.session_state[k] = v
    return at


@pytest.mark.parametrize("page", PAGES)
def test_pages_render_with_data(populated, page):
    at = _page_app(page)
    at.run()
    assert not at.exception, [e.value for e in at.exception]


def test_research_page_shows_stored_report_and_analyses(populated):
    at = _page_app("research", {"research_ticker": "MSFT"})
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    text = " ".join(x.value for x in at.markdown)
    assert "27. Sources and research date" in text
    at.button[0].click().run()  # Analyse now
    assert not at.exception, [e.value for e in at.exception]


def test_long_term_review_button(populated):
    at = _page_app("long_term")
    at.run()
    at.button[0].click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.session_state["lt_review"]


def test_opportunities_fit_section(populated):
    at = _page_app("opportunities")
    at.run()
    assert not at.exception, [e.value for e in at.exception]


# ----------------------------------------------------------------------------- accounts and funds
def test_accounts_and_fund_handling(session, ds):
    from invterm.portfolio import service as ps
    from invterm.portfolio.importers import parse_holdings_table
    from invterm.portfolio.review import run_portfolio_review
    from invterm.portfolio.validation import validate
    from invterm.providers.markets import is_fund, tracked_index

    df = pd.DataFrame({
        "Account": ["General Investment", "Stocks & Shares ISA", "Stocks & Shares ISA", "Stocks & Shares ISA"],
        "Ticker": ["GOOGL", "HSPX.L", "VWRP.L", "CSP1.L"],
        "Name": ["Alphabet", "HSBC S&P 500 UCITS ETF", "Vanguard FTSE All-World UCITS ETF Acc",
                 "iShares Core S&P 500 UCITS ETF Acc"],
        "Quantity": ["5.0", "90.0", "120.0", "12.0"], "Average price": ["120.0", "9.0", "6.0", "90.0"],
        "Currency": ["USD", "GBP", "GBP", "GBP"]})
    pv = validate(parse_holdings_table(df), ds, set(), check_live=False)
    assert pv.counts["error"] == 0
    ps.commit_preview(session, pv, acknowledge_warnings=True)
    ps.set_cash(session, "GBP", 250, account="Stocks & Shares ISA")
    ps.set_cash(session, "GBP", 0, account="General Investment")
    hs = {h.ticker: h.account for h in ps.active_holdings(session)}
    assert hs["GOOGL"] == "General Investment" and hs["CSP1.L"] == "Stocks & Shares ISA"
    # same ticker may sit in two accounts without being merged
    ps.add_or_update_holding(session, "GOOGL", 1, "USD", 150, account="Stocks & Shares ISA")
    assert sum(1 for h in ps.active_holdings(session) if h.ticker == "GOOGL") == 2
    ps.close_holding(session, "GOOGL", account="Stocks & Shares ISA")
    assert is_fund("iShares Core S&P 500 UCITS ETF Acc") and not is_fund("Alphabet")
    assert tracked_index("HSBC S&P 500 UCITS ETF") == "S&P 500"
    rv = run_portfolio_review(session, ds)
    funds = [r for r in rv.reviews if r.strategy == "index_fund"]
    assert len(funds) == 3 and all(r.action == "HOLD" for r in funds)
    kinds = {c["kind"] for c in rv.risk.concentration}
    assert "fund overlap" in kinds and "single stock" not in {
        c["kind"] for c in rv.risk.concentration if c["name"] in ("HSPX.L", "VWRP.L", "CSP1.L")}


def test_cash_migration_from_old_schema(tmp_path):
    import sqlite3

    from invterm.db.session import dispose_engines, get_engine, init_db, session_scope
    from invterm.portfolio.valuation import value_portfolio  # noqa: F401

    p = tmp_path / "old.db"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE cash_balances (id INTEGER PRIMARY KEY, currency VARCHAR(3) UNIQUE, amount FLOAT, "
              "as_of DATETIME, source VARCHAR(32))")
    c.execute("INSERT INTO cash_balances VALUES (1, 'GBP', 42.0, '2026-01-01', 'manual')")
    c.commit()
    c.close()
    eng = init_db(get_engine(p))
    with session_scope(eng) as s:
        row = s.query(m.CashBalance).one()
        assert row.account == "Main" and row.amount == 42.0
    dispose_engines()
