"""Upgrades: contribution planner + ISA, fund check, thesis tracker, notifications, tax, inbox, goals."""
from __future__ import annotations

import shutil
from datetime import date, datetime, timezone

import numpy as np
import pytest
from streamlit.testing.v1 import AppTest

from invterm.db import models as m
from invterm.portfolio import service as ps
from invterm.portfolio.valuation import value_portfolio

FIX = __import__("pathlib").Path(__file__).parent / "fixtures"


def _sample_holdings(s):
    ps.add_or_update_holding(s, "GOOGL", 5.0, "USD", 120.0, name="Alphabet", account="General Investment")
    ps.add_or_update_holding(s, "HSPX.L", 90.0, "GBP", 9.0, name="HSBC S&P 500 UCITS ETF",
                             account="Stocks & Shares ISA")
    ps.add_or_update_holding(s, "VWRP.L", 120.0, "GBP", 6.0, name="Vanguard FTSE All-World UCITS ETF Acc",
                             account="Stocks & Shares ISA")
    ps.add_or_update_holding(s, "CSP1.L", 12.0, "GBP", 90.0, name="iShares Core S&P 500 UCITS ETF Acc",
                             account="Stocks & Shares ISA")
    ps.set_cash(s, "GBP", 250.75, account="Stocks & Shares ISA")


# ----------------------------------------------------------------------------- ISA
def test_tax_year_boundaries_and_status(session):
    from invterm.planning import isa

    assert isa.tax_year(date(2026, 4, 5)) == (date(2025, 4, 6), date(2026, 4, 5))
    assert isa.tax_year(date(2026, 4, 6)) == (date(2026, 4, 6), date(2027, 4, 5))
    assert isa.tax_year_label(date(2026, 12, 3)) == "2026/27"
    isa.record_subscription(session, 1500, date(2026, 5, 1))
    isa.record_subscription(session, 999, date(2026, 3, 1))  # previous tax year: not counted
    st = isa.isa_status(session, date(2026, 12, 3))
    assert st.subscribed == 1500 and st.remaining == 18_500
    with pytest.raises(ValueError):
        isa.record_subscription(session, -1)
    assert not isa.deadline_alert(session, date(2027, 2, 27))
    assert isa.deadline_alert(session, date(2027, 3, 2)) and not isa.deadline_alert(session, date(2027, 3, 3))


# ----------------------------------------------------------------------------- funds + contributions
def test_fund_check_flags_duplicate_sp500(session, ds):
    from invterm.planning.funds import fund_check, overlap_pct

    _sample_holdings(session)
    fc = fund_check(session, value_portfolio(session, ds))
    d = fc.duplicates[0]
    assert d["index"] == "S&P 500" and set(d["tickers"]) == {"HSPX.L", "CSP1.L"} and d["cheapest"] == "CSP1.L"
    assert d["annual_saving_gbp"] > 0 and d["switch_cost_gbp"] > 0
    assert fc.annual_fees > 0 and {o["option"] for o in fc.options} >= {"Keep as is", "One S&P 500 fund"}
    assert overlap_pct("S&P 500", "S&P 500") == 100 and 55 < overlap_pct("FTSE All-World", "S&P 500") < 70
    assert "GOOGL" not in set(fc.funds["ticker"])


def test_contribution_plan(session, ds):
    from invterm.planning import contributions as cp

    _sample_holdings(session)
    v = value_portfolio(session, ds)
    targets, user = cp.get_targets(session, v)
    assert not user and "HSPX.L" not in targets and abs(sum(targets.values()) - 100) < 1e-6
    plan = cp.plan_contribution(session, v, 300, "Stocks & Shares ISA")
    assert plan.lines["buy_gbp"].sum() == pytest.approx(300, abs=0.05)
    assert (plan.lines["buy_gbp"] >= 0).all()
    nv = plan.lines.set_index("ticker").loc["GOOGL"]
    assert nv["after_gbp"] <= (v.total_base + 300) * 0.15 + 0.01
    assert plan.isa_remaining_after == pytest.approx(20_000 - 300)
    big = cp.plan_contribution(session, v, 25_000, "Stocks & Shares ISA")
    assert any("ISA allowance" in w for w in big.warnings)
    with pytest.raises(ValueError):
        cp.plan_contribution(session, v, 0, "Main")
    cp.save_targets(session, {"HSPX.L": 50, "VWRP.L": 50})
    p2 = cp.plan_contribution(session, v, 200, "Stocks & Shares ISA")
    assert set(p2.lines["ticker"]) == {"HSPX.L", "VWRP.L"}
    with pytest.raises(ValueError):
        cp.save_targets(session, {"HSPX.L": 50, "VWRP.L": 40})


# ----------------------------------------------------------------------------- goals
def test_goal_projection():
    from invterm.planning import goals as g

    a = g.project(2_000, 200, 50_000, date(2036, 12, 1), today=date(2026, 12, 3))
    b = g.project(2_000, 400, 50_000, date(2036, 12, 1), today=date(2026, 12, 3))
    assert a.months == 120 and b.prob_reach > a.prob_reach
    p = a.percentiles.iloc[-1]
    assert p["p10"] < p["p50"] < p["p90"] and p["contributed"] == 2_000 + 200 * 120
    zero = g.project(1000, 100, None, date(2028, 12, 1), today=date(2026, 12, 3), annual_return=0, annual_vol=0.0001)
    assert zero.final["p50"] == pytest.approx(1000 + 100 * 24, rel=0.01)
    need = g.required_monthly(2_000, 50_000, date(2036, 12, 1), 0.5, today=date(2026, 12, 3), paths=1000)
    assert need and 150 < need < 400
    hist = g.project(2000, 200, 50_000, date(2036, 12, 1), today=date(2026, 12, 3), method="history",
                     monthly_returns=np.full(120, 0.004))
    assert hist.method == "history" and hist.assumptions["historical_cagr_pct"] > 4
    with pytest.raises(ValueError):
        g.project(-1, 0, None, date(2030, 1, 1))


# ----------------------------------------------------------------------------- thesis
def test_thesis_check_records_and_alerts(session, ds):
    from invterm.alerts.engine import add_price_rule
    from invterm.research import thesis as th

    _sample_holdings(session)
    cfg = th.thesis_config(session, "GOOGL")
    assert cfg["review_level"] == 200 and any(p["key"].startswith("manual:") for p in cfg["pillars"])
    add_price_rule(session, "GOOGL", 1e9, "below", "test level")  # alert level above price -> broken
    easy = [{**p, "op": ">=", "threshold": -1e18} for p in cfg["pillars"]]
    th.save_thesis_config(session, "GOOGL", {**cfg, "pillars": easy, "review_level": None})
    assert th.thesis_config(session, "GOOGL")["review_level"] is None
    th.set_manual_value(session, "GOOGL", "manual:cloud_growth", 60.0, date(2026, 11, 19))
    r1 = th.check_thesis(session, ds, "GOOGL")
    assert r1.status in ("intact", "watch") and r1.review_id
    assert any(p["key"] == "manual:cloud_growth" and p["value"] == 60.0 and p["result"] == "pass" for p in r1.pillars)
    th.save_thesis_config(session, "GOOGL", {**th.thesis_config(session, "GOOGL"), "review_level": 1e9})
    rs = th.run_thesis_checks(session, ds)
    assert [r.ticker for r in rs] == ["GOOGL"] and rs[0].status == "broken"
    assert session.query(m.AlertEvent).filter_by(kind="thesis", ticker="GOOGL").count() == 1
    assert len(th.thesis_history(session, "GOOGL")) == 2
    row = th.thesis_history(session, "GOOGL")[-1]
    row.status = "intact"
    with pytest.raises(m.HistoryOverwriteError):
        session.flush()
    session.rollback()
    with pytest.raises(ValueError):
        th.save_thesis_config(session, "GOOGL", {"pillars": [{"key": "gross_margin", "op": "~", "threshold": 1}]})


# ----------------------------------------------------------------------------- notifications
def test_notifications(session, monkeypatch, settings):
    from invterm.alerts import notify

    session.add(m.AlertEvent(kind="price_below", ticker="GOOGL", severity="warning", message="GOOGL below 120"))
    session.add(m.AlertEvent(kind="development", ticker="GOOGL", severity="info", message="news"))
    session.flush()
    msg = notify.build_daily_message(session)
    assert "GOOGL below 120" in msg.detail and "news" not in msg.detail and "£" not in msg.short
    assert notify.build_daily_message(session) is None  # nothing new since
    sent = {}
    monkeypatch.setattr(notify.requests, "post", lambda url, data, headers, timeout: sent.update(url=url, data=data)
                        or type("R", (), {"raise_for_status": lambda self: None})())
    monkeypatch.setenv("INVTERM_NTFY_TOPIC", "my-secret-topic-123")
    monkeypatch.setenv("INVTERM_NOTIFY_MACOS", "false")
    from invterm import config

    config.reset_settings_cache()
    res = notify.send(notify.Message("t", "short line", "detail £1,000"), s=session)
    assert res == {"macos": "off", "email": "off", "ntfy": "sent", "telegram": "off"}
    assert sent["url"].endswith("/my-secret-topic-123") and b"1,000" not in sent["data"]
    assert config.get_settings().redacted()["ntfy_topic"] == "set"
    config.reset_settings_cache()


# ----------------------------------------------------------------------------- tax
def _tx(s, d, typ, qty, amount, ticker="ABC.L", account="General Investment"):
    s.add(m.Transaction(ts=datetime(*d, 12, tzinfo=timezone.utc), ticker=ticker, type=typ, quantity=qty,
                        amount=amount, currency="GBP", account=account))


def test_cgt_matching_rules(session):
    from invterm.tax.cgt import compute_cgt

    _tx(session, (2023, 1, 10), "BUY", 1000, 4000)
    _tx(session, (2023, 6, 10), "BUY", 500, 2500)
    _tx(session, (2023, 9, 1), "SELL", 700, 4200)
    _tx(session, (2023, 9, 15), "BUY", 200, 900)          # within 30 days: matched first
    _tx(session, (2023, 9, 1), "BUY", 10, 100, ticker="XYZ.L", account="Stocks & Shares ISA")  # ignored
    _tx(session, (2024, 5, 1), "DIVIDEND", None, 120)
    session.flush()
    rep = compute_cgt(session)
    (d,) = rep.disposals
    assert d.cost_gbp == pytest.approx(900 + 6500 * 500 / 1500, abs=0.01)
    assert d.gain_gbp == pytest.approx(4200 - 900 - 6500 / 3, abs=0.01) and d.tax_year == "2023/24"
    assert rep.pools["ABC.L"]["shares"] == pytest.approx(1000) and rep.pools["ABC.L"]["cost_gbp"] == pytest.approx(4333.33, abs=0.01)
    y = rep.by_year.set_index("tax_year")
    assert y.loc["2023/24", "exempt_amount"] == 6000 and y.loc["2023/24", "taxable_gain_gbp"] == 0
    assert y.loc["2024/25", "dividends_gbp"] == 120 and "XYZ.L" not in rep.pools


def test_unrealised_and_bed_and_isa(session, ds):
    from invterm.tax.cgt import bed_and_isa, unrealised_taxable

    _sample_holdings(session)
    v = value_portfolio(session, ds)
    un = unrealised_taxable(session, ds, v)
    assert list(un["ticker"]) == ["GOOGL"] and "APPROXIMATE" in un.iloc[0]["cost_basis"]
    bi = bed_and_isa(session, ds, v)
    assert bi["isa_remaining"] == 20_000 and bi["lines"][0]["ticker"] == "GOOGL"
    assert bi["lines"][0]["move_gbp"] == pytest.approx(un.iloc[0]["value_gbp"], abs=0.01)


# ----------------------------------------------------------------------------- inbox
def test_statement_inbox_preview_and_approve(session, ds, settings, tmp_path):
    from invterm.portfolio import inbox as ib

    folder = settings.statement_inbox
    shutil.copy(FIX / "revolut_statement.csv", folder / "revolut_GIA_2024.csv")
    files = ib.scan_inbox(session)
    assert len(files) == 1 and files[0].status == "new" and files[0].guessed_account == "General Investment"
    assert ib.inbox_alerts(session) == 0  # already marked pending by the scan above
    f = ib.pending(session)[0]
    pv, d = ib.preview(session, ds, f, "General Investment")
    assert d.new and d.new_transactions > 0 and d.known_transactions == 0
    assert session.query(m.Holding).count() == 0  # preview writes nothing
    res = ib.approve(session, ds, f, "General Investment", acknowledge_warnings=True)
    assert res.imported and ib.pending(session) == []
    n = session.query(m.Transaction).count()
    assert {t.account for t in session.query(m.Transaction)} == {"General Investment"}
    shutil.copy(FIX / "revolut_statement.csv", folder / "again.csv")  # identical content: same digest
    assert ib.pending(session) == []
    (folder / "next.csv").write_text((FIX / "revolut_statement.csv").read_text())
    from invterm.portfolio.importers import parse_file
    from invterm.portfolio.validation import validate

    pv2 = validate(parse_file(folder / "next.csv"), ds, set())
    ps.commit_preview(session, pv2, acknowledge_warnings=True, default_account="General Investment")
    assert session.query(m.Transaction).count() == n  # duplicate statement lines are not recorded twice


def test_new_inbox_file_raises_alert(session, settings):
    from invterm.portfolio import inbox as ib

    (settings.statement_inbox / "holdings_ISA.csv").write_text((FIX / "holdings_messy.csv").read_text())
    assert ib.inbox_alerts(session) == 1
    assert session.query(m.AlertEvent).filter_by(kind="statement").count() == 1


# ----------------------------------------------------------------------------- pages and jobs
@pytest.mark.parametrize("page", ["planning", "thesis", "tax"])
def test_new_pages_render(settings, engine, page):
    from invterm.db.session import session_scope

    with session_scope(engine) as s:
        _sample_holdings(s)
    at = AppTest.from_string(f"from invterm.app.pages import {page} as p\np.render()", default_timeout=120)
    at.run()
    assert not at.exception, [e.value for e in at.exception]


def test_planning_buttons(settings, engine):
    from invterm.db.session import session_scope

    with session_scope(engine) as s:
        _sample_holdings(s)
    at = AppTest.from_string("from invterm.app.pages import planning as p\np.render()", default_timeout=120)
    at.run()
    [x for x in at.number_input if x.label.startswith("Amount you are adding")][0].set_value(250.0)
    [b for b in at.button if b.label == "Suggest a split"][0].click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("rebalance without selling" in c.value for c in at.caption)
    goal_btn = [b for b in at.button if b.label == "Project"][0]
    [x for x in at.number_input if x.label.startswith("Target")][0].set_value(30_000.0)
    goal_btn.click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert any(x.label == "Chance of reaching target" for x in at.metric)


def test_thesis_page_check_now(settings, engine):
    from invterm.db.session import session_scope

    with session_scope(engine) as s:
        _sample_holdings(s)
    at = AppTest.from_string("from invterm.app.pages import thesis as p\np.render()", default_timeout=120)
    at.run()
    [b for b in at.button if b.label == "Check now"][0].click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("Thesis" == x.label for x in at.metric)


def test_portfolio_inbox_and_settings_notifications_render(settings, engine):
    shutil.copy(FIX / "revolut_statement.csv", settings.statement_inbox / "statement_GIA.csv")
    for page in ("portfolio", "settings"):
        at = AppTest.from_string(f"from invterm.app.pages import {page} as p\np.render()", default_timeout=120)
        at.run()
        assert not at.exception, [e.value for e in at.exception]
    assert any("statement_GIA.csv" in x.value for x in AppTest.from_string(
        "from invterm.app.pages import portfolio as p\np.render()", default_timeout=120).run().markdown)


def test_daily_job_runs_new_steps(engine, settings, sample):
    from invterm.db.session import session_scope
    from invterm.jobs.runner import run_job
    from invterm.providers.service import DataService

    with session_scope(engine) as s:
        _sample_holdings(s)
    r = run_job("daily", "manual", engine=engine, scan_size=2,
                ds_factory=lambda s: DataService(s, [sample], [sample], [sample], [], settings))
    steps = dict(r["steps"])
    for k in ("thesis checks", "statement inbox", "ISA deadline", "notify"):
        assert not steps[k].startswith("FAILED"), (k, steps[k])
    assert "GOOGL" in steps["thesis checks"]


def test_record_buy_updates_average_and_is_idempotent(session):
    from invterm.tax.cgt import compute_cgt

    ps.add_or_update_holding(session, "GOOGL", 5.0, "USD", 120.0, account="General Investment")
    when = datetime(2026, 10, 14, 15, 10, tzinfo=timezone.utc)
    r = ps.record_buy(session, "GOOGL", 3.0, 140.0, "USD", "General Investment", when, 1.00, "TEST000001")
    assert r.transaction_recorded and r.shares_after == pytest.approx(8.0)
    # average excludes the fee, as Revolut shows it
    assert r.avg_after == pytest.approx((5.0 * 120.0 + 3.0 * 140.0) / 8.0)
    assert round(r.avg_after, 2) == 127.5
    again = ps.record_buy(session, "GOOGL", 3.0, 140.0, "USD", "General Investment",
                          when.replace(hour=18), 1.00)
    assert not again.transaction_recorded and session.query(m.Transaction).count() == 1
    tx = session.query(m.Transaction).one()
    assert tx.fees == 1.0 and tx.account == "General Investment" and "TEST000001" in tx.raw_type
    with pytest.raises(ValueError):
        ps.record_buy(session, "GOOGL", 1, 100, "GBP", "General Investment")
    assert any("GOOGL" in n and "skipped" in n for n in compute_cgt(session).notes)  # no FX source: not guessed


def test_statement_does_not_duplicate_recorded_buy(session, ds):
    from invterm.portfolio.importers import ParsedTransaction, ParseResult
    from invterm.portfolio.validation import validate

    ps.record_buy(session, "AAPL", 2, 100, "USD", "Main", datetime(2026, 1, 5, 10, tzinfo=timezone.utc), 1.0)
    pt = ParsedTransaction(1, datetime(2026, 1, 5, 15, 3, tzinfo=timezone.utc), "AAPL", "BUY", "BUY - MARKET", 2, 100,
                           201.0, "USD", None, {})
    pv = validate(ParseResult("revolut_statement", [], [pt]), ds, set(), check_live=False)
    ps.commit_preview(session, pv)
    assert session.query(m.Transaction).count() == 1


def test_fund_helpers_accept_missing_names():
    import pandas as pd

    from invterm.providers.markets import fund_split, is_fund, tracked_index
    from invterm.risk.portfolio_risk import exposures

    for v in (float("nan"), None, pd.NA, 3.0):
        assert is_fund(v) is False and tracked_index(v) is None and fund_split(v, "region") is None
    h = pd.DataFrame([{"ticker": "GOOGL", "name": float("nan"), "value_base": 100.0, "sector": "Technology",
                       "region": "US", "country": None, "currency": "USD"}])
    assert exposures(h, 100.0, 0.0)["sector"] == {"Technology": 100.0}


def test_remove_duplicate_manual_holding(settings, engine):
    from typer.testing import CliRunner

    from invterm.cli import app
    from invterm.db.session import session_scope

    with session_scope(engine) as s:
        _sample_holdings(s)
        ps.add_or_update_holding(s, "GOOGL", 2.0, "USD", 130.0)  # the old manual form saved to "Main", no name
    run = CliRunner().invoke
    assert run(app, ["remove", "GOOGL", "--account", "Nope"]).exit_code == 1
    r = run(app, ["remove", "GOOGL", "--account", "Main"])
    assert r.exit_code == 0 and "removed GOOGL from Main" in r.output
    with session_scope(engine) as s:
        act = [(h.ticker, h.account) for h in ps.active_holdings(s) if h.ticker == "GOOGL"]
        assert act == [("GOOGL", "General Investment")]
        assert s.query(m.Holding).filter_by(ticker="GOOGL").count() == 2  # kept for history
    at = AppTest.from_string("from invterm.app.pages import portfolio as p\np.render()", default_timeout=120)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    labels = [x.label for x in at.selectbox]
    assert "Account" in labels and "Holding" in labels, labels
