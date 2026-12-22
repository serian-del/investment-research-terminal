from datetime import datetime

import pandas as pd

from invterm.terminal import security as sec


def _yahoo(monkeypatch, quotes):
    import yfinance as yf

    monkeypatch.setattr(sec, "_offline", lambda: False)
    monkeypatch.setattr(yf, "screen", lambda screen, count=25: {"quotes": quotes})


def test_last_loaded_list_is_shown_when_yahoo_sends_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(sec, "_last_most_path", lambda screen: tmp_path / f"most_{screen}.json")
    _yahoo(monkeypatch, [{"symbol": "ABC", "shortName": "Abc Inc", "regularMarketPrice": 10.0,
                          "regularMarketChangePercent": 5.0}])
    fresh = sec.most.__wrapped__("day_gainers", 8)
    assert list(fresh["ticker"]) == ["ABC"] and "stale_since" not in fresh.attrs

    _yahoo(monkeypatch, [])
    old = sec.most.__wrapped__("day_gainers", 8)          # Yahoo empty: the saved list comes back, marked stale
    assert list(old["ticker"]) == ["ABC"] and isinstance(old.attrs["stale_since"], datetime)


def test_nothing_saved_means_empty_not_invented(monkeypatch, tmp_path):
    monkeypatch.setattr(sec, "_last_most_path", lambda screen: tmp_path / "none.json")
    assert sec._load_last_most("day_losers", 8).empty
