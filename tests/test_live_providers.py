"""Live provider checks. Run on a machine with internet access:

    pytest -m live

They verify that adapters still understand each source's responses. They are
excluded from the default run because they depend on third-party uptime.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

pytestmark = pytest.mark.live


@pytest.mark.parametrize("ticker,ccy", [("AAPL", "USD"), ("VOD.L", "GBP"), ("SAP.DE", "EUR"), ("ASML.AS", "EUR")])
def test_yahoo_quote_currency_and_units(ticker, ccy):
    from invterm.providers.yahoo import YahooProvider

    q = YahooProvider().get_quote(ticker)
    assert q.currency == ccy and q.price > 0
    if ticker.endswith(".L"):
        assert q.quote_unit == "GBp" and q.price < 50  # pence converted to pounds


def test_yahoo_history_and_fundamentals():
    from invterm.providers.yahoo import YahooProvider

    y = YahooProvider()
    h = y.get_history("MSFT", start=date.today() - timedelta(days=400))
    assert len(h.bars) > 200
    f = y.get_fundamentals("MSFT")
    assert f.latest("revenue")
    if not f.profile.get("sector"):  # Yahoo throttles its profile endpoint; must be labelled, not hidden
        assert any("incomplete" in n for n in f.provenance.notes)


def test_sec_edgar_fundamentals(monkeypatch):
    from invterm.providers.free_sources import SecEdgarProvider

    f = SecEdgarProvider().get_fundamentals("AAPL")
    assert f.latest("revenue") > 1e11
    assert f.provenance.reliability.value == "official"


def test_ecb_fx():
    from invterm.providers.free_sources import FrankfurterProvider

    r = FrankfurterProvider().get_rate("USD", "GBP")
    assert 0.5 < r.rate < 1.2


def test_stooq_fallback():
    from invterm.providers.base import ProviderError
    from invterm.providers.free_sources import StooqProvider

    try:
        h = StooqProvider().get_history("AAPL", start=date.today() - timedelta(days=30))
    except ProviderError as exc:
        pytest.skip(f"Stooq unavailable to automated clients: {exc}")
    assert len(h.bars) > 10
