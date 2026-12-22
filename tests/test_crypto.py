"""Crypto bought on Revolut: the crypto statement, the Crypto account, prices round the clock, the swing pot."""
from datetime import datetime, timezone

import pandas as pd
import pytest

from invterm.db import models as m
from invterm.planning.isa import is_isa
from invterm.portfolio import crypto
from invterm.portfolio import history as hist
from invterm.portfolio.importers import parse_file
from invterm.providers.markets import crypto_ticker, is_crypto, market_status, region_for, suffix_of
from invterm.providers.service import last_complete_session
from invterm.providers.yahoo import is_us_listing
from invterm.swing import book as B
from invterm.terminal.freshness import freshness

from .conftest import FIXTURES

FILE = FIXTURES / "revolut_crypto.csv"


def test_coin_tickers_are_told_apart_from_shares():
    assert is_crypto("ETH-GBP") and is_crypto("eth-usd")
    assert not is_crypto("BRK-B") and not is_crypto("GOOGL") and not is_crypto("CSP1.L") and not is_crypto("GBPUSD=X")
    assert crypto_ticker("eth") == "ETH-GBP" and crypto_ticker("ETH-GBP") == "ETH-GBP"
    assert crypto_ticker("ETH", "USD") == "ETH-USD"


def test_a_coin_is_not_a_us_share_and_never_closes():
    assert not is_us_listing("ETH-GBP") and is_us_listing("GOOGL") and is_us_listing("BRK-B")
    assert suffix_of("ETH-GBP") == "?" and region_for("ETH-GBP") == "Other"   # does not add to the US weighting
    saturday = datetime(2026, 12, 12, 3, 0, tzinfo=timezone.utc)
    assert market_status("ETH-GBP", saturday) == "open"
    assert last_complete_session("ETH-GBP", saturday).isoformat() == "2026-12-11"
    assert freshness("ETH-GBP", saturday, now=saturday).label == "LIVE"


def test_the_revolut_crypto_statement_is_read():
    p = parse_file(FILE, FILE.name)
    assert p.source_type == crypto.SOURCE
    (t,) = p.transactions
    assert (t.ticker, t.type, t.quantity, t.currency) == ("ETH-GBP", "BUY", 0.1, "GBP")
    assert t.price == pytest.approx(3000.0) and t.amount == pytest.approx(300.0) and t.fees == pytest.approx(3.0)
    # 2:15 PM UK time on 5 Nov is 14:15 UTC (no summer time in November)
    assert t.ts == datetime(2026, 11, 5, 14, 15, 30, tzinfo=timezone.utc)
    (r,) = p.rows
    assert (r.ticker, r.account, r.name) == ("ETH-GBP", "Crypto", "Ether")


def test_importing_adds_the_coins_once_with_revolut_style_average(session):
    p = parse_file(FILE, FILE.name)
    rep = crypto.import_crypto(session, p)
    # Revolut takes the £3.00 fee out of the coins
    assert rep.added == 1 and rep.holdings == {"ETH-GBP": pytest.approx(0.1 - 3.0 / 3000.0)}
    h = session.query(m.Holding).filter_by(ticker="ETH-GBP").one()
    assert (h.account, h.currency, h.name, h.category) == ("Crypto", "GBP", "Ether", "Swing trading")
    assert h.avg_price == pytest.approx(3000.0)          # fee kept apart, as Revolut shows the average
    assert not is_isa(h.account)
    tx = session.query(m.Transaction).one()
    assert (tx.source, tx.fees, tx.account) == (crypto.SOURCE, pytest.approx(3.0), "Crypto")
    again = crypto.import_crypto(session, parse_file(FILE, FILE.name))
    assert again.added == 0 and again.already == 1
    assert session.query(m.Holding).filter_by(ticker="ETH-GBP").one().shares == pytest.approx(0.1 - 3.0 / 3000.0)
    (c,) = hist.coverage(session)
    assert c.complete


def test_a_sale_lowers_the_coins_and_keeps_the_average(session, tmp_path):
    f = tmp_path / "c.csv"
    f.write_text(FILE.read_text(encoding="utf-8") +
                 'ETH,Sell,0.01,"£3,000.00",£30.00,£0.60,"Dec 10, 2026, 8:00:00 AM"\n'
                 'ETH,Receive,0.001,"£3,000.00",£3.00,£0.00,"Dec 10, 2026, 9:00:00 AM"\n', encoding="utf-8")
    p = parse_file(f, f.name)
    assert any("left out" in n for n in p.notes)
    rep = crypto.import_crypto(session, p)
    assert rep.added == 2
    h = session.query(m.Holding).filter_by(ticker="ETH-GBP").one()
    assert h.shares == pytest.approx(0.1 - 3.0 / 3000.0 - 0.01) and h.avg_price == pytest.approx(3000.0)


def _val(rows, cash=0.0):
    from types import SimpleNamespace
    h = pd.DataFrame([{"ticker": t, "value_base": v} for t, v in rows])
    return SimpleNamespace(holdings=h, cash_base=cash, total_base=sum(v for _, v in rows) + cash)


def test_coins_count_in_the_swing_pot(session):
    bk = B.update_book(session, pot_pct=50)
    pot = B.pot_status(session, _val([("GOOGL", 700.0), ("ETH-GBP", 300.0), ("CSP1.L", 1400.0)]), bk)
    assert pot.in_positions == 1000 and pot.open_count == 2


def test_a_coin_typed_in_with_buy_lands_like_an_imported_one(session):
    from invterm.portfolio.service import record_buy

    r = record_buy(session, "ETH-GBP", 0.1, 3000.0, "GBP", "Crypto",
                   datetime(2026, 11, 5, 14, 15, tzinfo=timezone.utc), 3.0)
    assert (r.holding.name, r.holding.category) == ("Ether", "Swing trading")
    assert crypto.import_crypto(session, parse_file(FILE, FILE.name)).already == 1


def test_two_buys_match_the_revolut_balance(session):
    """Two buys with fees: coins and average entry match how Revolut reports them."""
    from invterm.portfolio.service import record_buy

    record_buy(session, "ETH-GBP", 0.1, 3000.0, "GBP", "Crypto",
               datetime(2026, 11, 5, 14, 15, tzinfo=timezone.utc), 3.0)
    r = record_buy(session, "ETH-GBP", 0.2, 2500.0, "GBP", "Crypto",
                   datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc), 4.0)
    assert r.holding.shares == pytest.approx(0.2974, abs=5e-7)
    assert r.holding.avg_price == pytest.approx(2666.44, abs=5.0)
    # the same buy typed again is still recognised
    again = record_buy(session, "ETH-GBP", 0.2, 2500.0, "GBP", "Crypto",
                       datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc), 4.0)
    assert not again.transaction_recorded


def test_old_buys_stored_with_the_fee_in_the_coins_are_repaired(session):
    from invterm.portfolio.service import add_or_update_holding

    # how stored data looked before: coins as bought, fees kept beside them
    add_or_update_holding(session, "ETH-GBP", 0.3, "GBP", 2666.67, account="Crypto")
    for q, px, fee, day in ((0.1, 3000.0, 3.0, 5), (0.2, 2500.0, 4.0, 20)):
        session.add(m.Transaction(ts=datetime(2026, 11, day, 12, tzinfo=timezone.utc), ticker="ETH-GBP",
                                  type="BUY", quantity=q, price=px, amount=q * px, currency="GBP", fees=fee,
                                  account="Crypto", source="manual", raw_type="BUY"))
    session.flush()
    assert crypto.net_old_buys_of_fees(session, dry_run=True)[0][1] == pytest.approx(0.2974, abs=5e-7)
    (tk, coins, avg), = crypto.net_old_buys_of_fees(session)
    h = session.query(m.Holding).filter_by(ticker="ETH-GBP").one()
    assert h.shares == pytest.approx(0.2974, abs=5e-7) and h.avg_price == pytest.approx(2666.44, abs=5.0)
    assert crypto.net_old_buys_of_fees(session) == []     # second run changes nothing
    assert crypto.import_crypto(session, parse_file(FILE, FILE.name)).already == 1   # re-import never doubles
