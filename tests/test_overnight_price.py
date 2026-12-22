"""US shares trade overnight (8pm-4am New York); Revolut prices them off that session, and so does the app."""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from invterm.providers import yahoo
from invterm.providers.service import quiet_market_ttl

NY = ZoneInfo("America/New_York")


def ny(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=NY)   # 14 Dec 2026 is a Monday


def test_overnight_window():
    assert yahoo.overnight_open(ny(17, 21))        # Thursday 9pm
    assert yahoo.overnight_open(ny(18, 2, 10))     # Friday 2:10am (07:10 in the UK)
    assert not yahoo.overnight_open(ny(18, 4))     # pre-market takes over at 4am
    assert not yahoo.overnight_open(ny(18, 12))    # regular session
    assert not yahoo.overnight_open(ny(18, 21))    # Friday evening: closed until Sunday
    assert not yahoo.overnight_open(ny(19, 23))    # Saturday
    assert yahoo.overnight_open(ny(20, 20, 30))    # Sunday evening: the week starts
    assert not yahoo.overnight_open(ny(20, 3))     # Sunday small hours


def test_overnight_price_is_checked():
    assert yahoo.overnight_price({"fulldayPrice": 133.6}, 137.77) == 133.6
    assert yahoo.overnight_price({"fulldayPrice": 13.36}, 137.77) is None      # a bad tick
    assert yahoo.overnight_price({}, 137.77) is None and yahoo.overnight_price(None, 137.77) is None
    assert yahoo.overnight_price({"fulldayPrice": 0}, 137.77) is None


class _Ticker:
    """GOOGL as Yahoo answered at 02:45 New York on 18 Dec 2026: closed at 137.77, last after-hours trade
    135.04, overnight 133.60."""
    fast_info = {"lastPrice": 137.77, "regularMarketPreviousClose": 123.28, "currency": "USD"}
    history_metadata = {"fulldayPrice": 133.6, "regularMarketPrice": 137.77}

    def history(self, **_):
        idx = pd.DatetimeIndex([datetime(2026, 12, 17, 19, 59, tzinfo=NY)])
        return pd.DataFrame({"Close": [135.04]}, index=idx)


@pytest.mark.parametrize("night, price, prev, session", [(True, 133.6, 137.77, "overnight"),
                                                         (False, 135.04, 123.28, None)])
def test_quote_uses_the_overnight_price_only_while_that_session_trades(monkeypatch, night, price, prev, session):
    monkeypatch.setattr(yahoo, "overnight_open", lambda now=None: night)
    monkeypatch.setattr(yahoo, "extended_session", lambda t, bar: None if night else "post")
    p = yahoo.YahooProvider()
    monkeypatch.setattr(p, "_ticker", lambda s: _Ticker())
    q = p.get_quote("GOOGL")
    assert q.price == pytest.approx(price) and q.previous_close == pytest.approx(prev)
    if session:
        assert q.provenance.market_status == session and "overnight price" in q.provenance.notes[0]
    else:
        assert q.provenance.market_status == "post"


def test_a_london_fund_never_gets_an_overnight_price(monkeypatch):
    monkeypatch.setattr(yahoo, "overnight_open", lambda now=None: True)
    p = yahoo.YahooProvider()
    monkeypatch.setattr(p, "_ticker", lambda s: _Ticker())
    assert p.get_quote("CSP1.L").price == pytest.approx(137.77)


def test_overnight_quotes_are_not_held_back():
    assert quiet_market_ttl("GOOGL", ny(18, 2).astimezone(timezone.utc)) == 0.0     # trading overnight
    assert quiet_market_ttl("GOOGL", ny(19, 12).astimezone(timezone.utc)) == 60.0   # Saturday
    assert quiet_market_ttl("CSP1.L", ny(18, 2).astimezone(timezone.utc)) == 15.0  # 7am London: not open yet
