"""Short account names ("GIA", "ISA") mean the accounts already held, and split holdings merge back."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from typer.testing import CliRunner

from invterm.db import models as m
from invterm.portfolio.accounts import merge_split_holdings, resolve_account
from invterm.portfolio.service import active_holdings, add_or_update_holding, record_buy, set_cash

GIA, ISA = "General Investment", "Stocks & Shares ISA"
UK = ZoneInfo("Europe/London")
OLD_SH, OLD_AVG = 5.0, 120.0
NEW_SH, NEW_PX = 3.0, 140.0
BLEND = (OLD_SH * OLD_AVG + NEW_SH * NEW_PX) / (OLD_SH + NEW_SH)


def _sample_holdings(s):
    add_or_update_holding(s, "GOOGL", OLD_SH, "USD", OLD_AVG, name="Alphabet", account=GIA)
    add_or_update_holding(s, "CSP1.L", 12.0, "GBP", 90.0, account=ISA)
    s.flush()


def test_short_names_resolve_to_the_stored_account(session):
    _sample_holdings(session)
    for typed in ("GIA", "gia", "General", "general investment"):
        assert resolve_account(session, typed) == GIA
    for typed in ("ISA", "S&S ISA", "stocks and shares isa"):
        assert resolve_account(session, typed) == ISA
    assert resolve_account(session, "Crypto") == "Crypto"
    assert resolve_account(session, "My Pension") == "My Pension"   # a new account stays as typed


def test_buy_with_gia_adds_to_the_existing_holding(session):
    _sample_holdings(session)
    r = record_buy(session, "GOOGL", NEW_SH, NEW_PX, "USD", "GIA", datetime(2026, 10, 14, 14, 30, tzinfo=UK))
    googl = [h for h in active_holdings(session) if h.ticker == "GOOGL"]
    assert len(googl) == 1 and googl[0].account == GIA and googl[0].name == "Alphabet"
    assert abs(googl[0].shares - 8.0) < 1e-9
    assert abs(googl[0].avg_price - BLEND) < 1e-9 and round(BLEND, 2) == 127.5
    # at a price of $102.00 the holding is down this much
    assert round((102.00 / googl[0].avg_price - 1) * 100, 2) == -20.0
    assert r.transaction_recorded
    tx = session.scalars(select(m.Transaction).where(m.Transaction.ticker == "GOOGL")).one()
    assert tx.account == GIA


def test_buy_without_dot_l_adds_to_the_london_fund(session):
    _sample_holdings(session)
    record_buy(session, "CSP1", 1.0, 120.0, "GBP", "ISA")
    csp1 = [h for h in active_holdings(session) if h.ticker.startswith("CSP1")]
    assert [h.ticker for h in csp1] == ["CSP1.L"] and abs(csp1[0].shares - 13.0) < 1e-9


def test_merge_repairs_a_split_holding(session):
    _sample_holdings(session)
    # how stored data looked: the buy under "GIA" made its own holding and its own cash row
    session.add(m.Holding(ticker="GOOGL", account="GIA", shares=NEW_SH, avg_price=NEW_PX, currency="USD",
                          name="Alphabet Corporation"))
    session.add(m.Transaction(ts=datetime(2026, 10, 14, 14, 30, tzinfo=UK), ticker="GOOGL", type="BUY",
                              quantity=NEW_SH, price=NEW_PX, amount=NEW_SH * NEW_PX, currency="USD",
                              account="GIA", source="manual"))
    set_cash(session, "USD", 0.01, account=GIA)
    session.add(m.CashBalance(account="GIA", currency="GBP", amount=5.0))
    session.flush()

    preview, _ = merge_split_holdings(session, dry_run=True)
    assert len([h for h in active_holdings(session) if h.ticker == "GOOGL"]) == 2   # dry run changed nothing
    assert preview[0].ticker == "GOOGL"

    merges, renamed = merge_split_holdings(session)
    assert renamed == [("GIA", GIA)]
    googl = [h for h in active_holdings(session) if h.ticker == "GOOGL"]
    assert len(googl) == 1 and googl[0].account == GIA and googl[0].name == "Alphabet"
    assert abs(googl[0].shares - (OLD_SH + NEW_SH)) < 1e-9 and abs(googl[0].avg_price - BLEND) < 1e-9
    assert {t.account for t in session.scalars(select(m.Transaction))} == {GIA}
    assert {(c.account, c.currency) for c in session.scalars(select(m.CashBalance))} == {(GIA, "USD"), (GIA, "GBP")}
    assert merge_split_holdings(session) == ([], [])   # second run: nothing left to do


def test_two_spellings_never_swap(session):
    add_or_update_holding(session, "ETH-GBP", 0.2, "GBP", 3000.0, account="Crypto")
    session.add(m.Holding(ticker="ETH-GBP", account="crypto", shares=0.1, avg_price=2800.0, currency="GBP"))
    session.flush()
    merges, renamed = merge_split_holdings(session)
    assert renamed == [("crypto", "Crypto")]
    eth = [h for h in active_holdings(session) if h.ticker == "ETH-GBP"]
    assert len(eth) == 1 and eth[0].account == "Crypto" and abs(eth[0].shares - 0.3) < 1e-12


def test_cli_buy_and_fix_accounts(settings, engine):
    from invterm.cli import app
    from invterm.db.session import session_scope

    with session_scope(engine) as s:
        _sample_holdings(s)
    run = CliRunner()
    out = run.invoke(app, ["buy", "GOOGL", str(NEW_SH), str(NEW_PX), "--account", "GIA", "--currency", "USD",
                           "--at", "2026-10-14 14:30"])
    assert out.exit_code == 0, out.output
    assert "[General Investment]" in out.output and "127.50" in out.output and "Note:" not in out.output
    out = run.invoke(app, ["fix-holdings"])
    assert out.exit_code == 0 and "Nothing to fix" in out.output


def test_cli_fix_holdings_merges_and_backs_up(settings, engine):
    from invterm.cli import app
    from invterm.db.session import session_scope

    with session_scope(engine) as s:
        _sample_holdings(s)
        s.add(m.Holding(ticker="GOOGL", account="GIA", shares=NEW_SH, avg_price=NEW_PX, currency="USD"))
    run = CliRunner()
    out = run.invoke(app, ["fix-holdings", "--dry-run"])
    assert out.exit_code == 0 and "Would merge GOOGL: now 8.00000000 shares" in out.output, out.output
    out = run.invoke(app, ["fix-holdings"])
    assert out.exit_code == 0, out.output
    assert "Backup saved first" in out.output and "Merged GOOGL: now 8.00000000 shares in General Investment" in out.output
    assert "127.50" in out.output
    with session_scope(engine) as s:
        assert len([h for h in active_holdings(s) if h.ticker == "GOOGL"]) == 1
