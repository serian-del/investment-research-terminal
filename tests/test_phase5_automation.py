"""Phase 5: alerts, reports, jobs and the scheduler."""
from __future__ import annotations

import plistlib
from datetime import date, datetime, timedelta, timezone

import pytest
from streamlit.testing.v1 import AppTest

from invterm.alerts import engine as al
from invterm.db import models as m
from invterm.portfolio import service as ps
from invterm.research import watchlists as wl
from invterm.research.analyzer import analyze
from invterm.trades import service as ts


def _price(ds, t):
    return ds.get_quote(t).price


def test_price_rule_and_dedupe(session, ds):
    p = _price(ds, "GOOGL")
    al.add_price_rule(session, "GOOGL", p * 1.1, "below", "thesis review level")
    al.add_price_rule(session, "GOOGL", p * 0.5, "below")
    new = al.run_alerts(session, ds)
    assert [a.kind for a in new] == ["price_below"] and "thesis review" in new[0].message
    assert al.run_alerts(session, ds) == []  # same day -> deduplicated
    later = datetime.now(timezone.utc) + timedelta(days=1)
    assert len(al.run_alerts(session, ds, now=later)) == 1
    with pytest.raises(ValueError):
        al.add_price_rule(session, "GOOGL", 1, "sideways")


def test_trade_stop_and_target_alerts(session, ds):
    p = _price(ds, "AAPL")
    ts.open_trade(session, "actual", "AAPL", "swing", date.today(), p * 1.01, 1, "USD", stop=p * 0.99)
    ts.open_trade(session, "hypothetical", "MSFT", "swing", date.today(), _price(ds, "MSFT") * 1.3, 1, "USD",
                  stop=_price(ds, "MSFT") * 1.2)
    ts.open_trade(session, "actual", "JPM", "swing", date.today(), _price(ds, "JPM") * 0.8, 1, "USD",
                  target=_price(ds, "JPM") * 0.9)
    kinds = {(c.kind, c.ticker) for c in al.evaluate(session, ds)}
    assert ("stop_near", "AAPL") in kinds and ("stop_hit", "MSFT") in kinds and ("target_reached", "JPM") in kinds
    msgs = " ".join(c.message for c in al.evaluate(session, ds))
    assert "hypothetical trade" in msgs and "actual trade" in msgs


def test_watchlist_entry_score_and_earnings_alerts(session, ds):
    analyze(session, ds, "SAP.DE")
    lst = session.query(m.Watchlist).filter_by(kind="long_term").one()
    it = wl.add_item(session, lst, "SAP.DE")
    p = _price(ds, "SAP.DE")
    it.entry_low, it.entry_high = p * 0.98, p * 1.02
    first = session.query(m.StockScore).filter_by(ticker="SAP.DE", strategy="long_term").one()
    session.add(m.StockScore(ticker="SAP.DE", strategy="long_term", total=first.total + 25, confidence="low",
                             coverage=1, categories={}, evidence=[], weaknesses=["revenue shrinking 2y"], weights={},
                             data_as_of={}))
    ps.add_or_update_holding(session, "SAP.DE", 1, "EUR", p)
    session.add(m.Catalyst(ticker="SAP.DE", kind="earnings", event_date=date.today() + timedelta(days=3),
                           description="Q4", source="test", verification="verified"))
    session.flush()
    kinds = {c.kind for c in al.evaluate(session, ds) if c.ticker == "SAP.DE"}
    assert {"entry_range", "score_change", "earnings_soon", "fundamentals"} <= kinds


def test_reports_build(session, ds):
    from invterm.portfolio.review import run_portfolio_review
    from invterm.reports import builder
    from invterm.research.screener import run_screen

    ps.add_or_update_holding(session, "AAPL", 5, "USD", 100, account="General Investment")
    ps.add_or_update_holding(session, "CSP1.L", 9, "GBP", 100, name="iShares Core S&P 500 UCITS ETF Acc",
                             account="Stocks & Shares ISA")
    ps.set_cash(session, "GBP", 200, account="Stocks & Shares ISA")
    run_screen(session, ds, tickers=["MSFT", "GOOGL", "JPM"])
    rv = run_portfolio_review(session, ds)
    t = ts.open_trade(session, "hypothetical", "MSFT", "swing", date(2026, 9, 1), 100, 1, "USD", stop=90)
    ts.close_trade(session, t, date.today(), 110, "target hit")
    d = builder.daily_report(session, ds, rv)
    for h in ("Changes in existing holdings", "Global market scan", "New investment opportunities",
              "approaching entry", "Important news", "Upcoming catalysts", "Alerts", "SAMPLE DATA"):
        assert h in d, h
    w = builder.weekly_report(session, ds)
    for h in ("Portfolio performance", "Benchmark comparison", "Watchlist changes", "Changes in recommendations",
              "Actual trades", "Hypothetical trades"):
        assert h in w, h
    mo = builder.monthly_report(session, ds, rv)
    for h in ("Allocation review", "Risk analysis", "Long-term performance", "Strategy effectiveness",
              "Recommendations for portfolio improvements", "**Account:**"):
        assert h in mo, h


@pytest.fixture()
def sample_factory(sample, settings):
    from invterm.providers.service import DataService

    return lambda s: DataService(s, [sample], [sample], [sample], [], settings)


def test_jobs_record_trigger_and_write_reports(engine, settings, sample_factory):
    from invterm.db.session import session_scope
    from invterm.jobs.runner import run_job

    with session_scope(engine) as s:
        ps.add_or_update_holding(s, "AAPL", 5, "USD", 100)
        ps.set_cash(s, "GBP", 500)
        al.add_price_rule(s, "AAPL", 1e9, "below", "always fires")
    r1 = run_job("daily", "scheduled", engine=engine, ds_factory=sample_factory, scan_size=4)
    assert r1["status"] in ("ok", "partial"), r1["steps"]
    assert all(not x.startswith("FAILED") for _, x in r1["steps"] if _ != "backup"), r1["steps"]
    assert r1["report"] and open(r1["report"]).read().startswith("# Daily report")
    r2 = run_job("weekly", "manual", engine=engine, ds_factory=sample_factory)
    r3 = run_job("monthly", "manual", engine=engine, ds_factory=sample_factory)
    assert r2["status"] == "ok" and r3["status"] == "ok", (r2["steps"], r3["steps"])
    with session_scope(engine) as s:
        runs = {(r.job, r.trigger, r.status) for r in s.query(m.JobRun)}
        assert ("daily", "scheduled", r1["status"]) in runs and ("weekly", "manual", "ok") in runs
        assert s.query(m.AlertEvent).filter_by(kind="price_below").count() == 1
        assert s.query(m.PortfolioSnapshot).count() == 1
    with pytest.raises(ValueError):
        run_job("hourly", engine=engine)


def test_scan_rotation(session):
    from invterm.jobs.runner import _scan_slice
    from invterm.research.screener import mark_scanned

    a = _scan_slice(session, 5)
    mark_scanned(session, a)
    b = _scan_slice(session, 5)
    assert len(a) == 5 and not set(a) & set(b)


def test_scheduler_files(tmp_path, monkeypatch):
    from invterm.jobs import scheduler as sch

    monkeypatch.setenv("INVTERM_FINNHUB_API_KEY", "secret-value")
    monkeypatch.setenv("INVTERM_DATA_DIR", "/x/var")
    data = plistlib.loads(sch.launchd_plist("daily", sch.SCHEDULE[0][1], tmp_path, tmp_path))
    assert data["ProgramArguments"][-2:] == ["daily", "--scheduled"]
    assert "INVTERM_FINNHUB_API_KEY" not in data["EnvironmentVariables"]  # secrets never written to disk here
    assert data["EnvironmentVariables"]["INVTERM_DATA_DIR"] == "/x/var"
    assert len(data["StartCalendarInterval"]) == 5
    lines = sch.cron_lines(tmp_path, tmp_path)
    assert lines.count("--scheduled") == 6 and "secret" not in lines


def test_settings_automation_tab_renders(settings, engine):
    at = AppTest.from_string("from invterm.app.pages import settings as p\np.render()", default_timeout=60)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("What runs automatically" in x.value for x in at.markdown)


def test_overview_shows_alerts(settings, engine):
    from invterm.db.session import session_scope

    with session_scope(engine) as s:
        s.add(m.AlertEvent(kind="price_below", ticker="GOOGL", severity="warning", message="GOOGL below 120",
                           dedupe_key="x"))
    at = AppTest.from_string("from invterm.app.pages import overview as p\np.render()", default_timeout=60)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("GOOGL below 120" in x.value for x in at.markdown)


def test_no_levels_from_implausible_valuation():
    from invterm.analysis.valuation import ValuationSummary
    from invterm.research.levels import long_term_levels

    v = ValuationSummary(220, "USD", [], 761, 548, 1032, None, None, "model result implausible (check inputs)")
    lv = long_term_levels(None, v, 220)
    assert lv["target"] is None and lv["risk_reward"] is None and lv["ideal_entry"] <= 220


def test_fund_actions_are_recorded(session, ds):
    from invterm.portfolio.review import run_portfolio_review

    ps.add_or_update_holding(session, "CSP1.L", 9, "GBP", 100, name="iShares Core S&P 500 UCITS ETF Acc")
    run_portfolio_review(session, ds)
    r = session.query(m.Recommendation).filter(m.Recommendation.portfolio_action.is_not(None)).one()
    assert r.ticker == "CSP1.L" and r.portfolio_action == "HOLD" and r.strategy == "index_fund"


def test_cli_cash_command(settings, engine):
    from typer.testing import CliRunner

    from invterm.cli import app
    from invterm.db.session import session_scope

    r = CliRunner().invoke(app, ["cash", "250.75", "--account", "Stocks & Shares ISA"])
    assert r.exit_code == 0, r.output
    with session_scope(engine) as s:
        row = s.query(m.CashBalance).one()
        assert (row.account, row.currency, row.amount) == ("Stocks & Shares ISA", "GBP", 250.75)
    assert CliRunner().invoke(app, ["cash", "-5"]).exit_code != 0


def test_cli_cash_zero_removes_and_onboarding_not_forced(settings, engine):
    from typer.testing import CliRunner

    from invterm.cli import app
    from invterm.db.session import session_scope

    run = CliRunner().invoke
    assert run(app, ["cash", "250.75", "--account", "Stocks & Shares ISA"]).exit_code == 0
    assert run(app, ["cash", "250.75"]).exit_code == 0  # the duplicate onboarding used to create in "Main"
    with session_scope(engine) as s:
        assert ps.is_onboarded(s) and not ps.get_profile(s).onboarding_completed
        assert ps.known_accounts(s) == ["Main", "Stocks & Shares ISA"]
    r = run(app, ["cash", "0", "--account", "Main"])
    assert "removed" in r.output
    with session_scope(engine) as s:
        assert [(c.account, c.amount) for c in ps.cash_balances(s)] == [("Stocks & Shares ISA", 250.75)]
    assert "cash GBP 250.75" in run(app, ["holdings"]).output


def test_fund_lookthrough_exposures():
    import pandas as pd

    from invterm.risk.portfolio_risk import exposures

    h = pd.DataFrame([
        {"ticker": "CSP1.L", "name": "iShares Core S&P 500 UCITS ETF Acc", "value_base": 500.0, "sector": None,
         "region": "UK", "country": "United Kingdom", "currency": "GBP"},
        {"ticker": "VWRP.L", "name": "Vanguard FTSE All-World UCITS ETF Acc", "value_base": 500.0, "sector": None,
         "region": "UK", "country": "United Kingdom", "currency": "GBP"},
        {"ticker": "GOOGL", "name": "Alphabet", "value_base": 500.0, "sector": "Technology", "region": "US",
         "country": "United States", "currency": "USD"},
    ])
    ex = exposures(h, 2000.0, 500.0)
    assert "Unknown" not in ex["sector"] and ex["sector"]["Technology"] > 25
    assert ex["region"]["US"] == pytest.approx((500 + 500 * 0.62 + 500) / 2000 * 100, abs=0.1)
    assert ex["region"].get("UK", 0) < 2
    assert sum(ex["sector"].values()) == pytest.approx(75, abs=0.1)
    assert ex["currency"]["GBP"] == 50  # trading currency is not looked through


def test_bundled_data_is_tracked_by_git():
    """Package data must not be caught by .gitignore (a fresh clone needs it for the screener)."""
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    if not (root / ".git").exists():
        pytest.skip("not a git checkout")
    r = subprocess.run(["git", "check-ignore", "-q", "invterm/data/universe_seed.csv"], cwd=root)
    assert r.returncode == 1, "invterm/data/universe_seed.csv is ignored by .gitignore"
