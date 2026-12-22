"""Extra free sources: parsing, allowance counting and graceful failure, without touching the network."""
from __future__ import annotations

import pandas as pd
import pytest

from invterm.providers import extra_sources as ex
from invterm.providers.base import ProviderError

INVESTEGATE = """
<table class="table-investegate"><tbody>
<tr>
  <td>04 Dec 2026</td>
  <td>09:42 AM</td>
  <td><div class="text-center"><a class="regulatory source-RNS" title="supplier: Regulatory News Service (Regulatory)" href="x">RNS</a></div></td>
  <td><a class="announcement-link" href="https://www.investegate.co.uk/announcement/rns/a/net-asset-value-s-/1">Net Asset Value(s)</a></td>
</tr>
<tr>
  <td>03 Dec 2026</td>
  <td>03:00 PM</td>
  <td><div class="text-center"><a class="regulatory source-RNS" title="supplier: Regulatory News Service (Regulatory)" href="x">RNS</a></div></td>
  <td><a class="announcement-link" href="https://www.investegate.co.uk/announcement/rns/b/director-pdmr/2">Director/PDMR Shareholding</a></td>
</tr>
</tbody></table>"""

JUSTETF = """
<h1 class="h1"><span>Vanguard S&amp;P 500 UCITS ETF (USD) Accumulating</span></h1>
<tr data-testid="etf-basics_row_fund-size"> <td class="vallabel">Fund size</td> <td><div> GBP 28,740 m <span></span></div></td></tr>
<tr data-testid="etf-basics_row_ter"> <td class="vallabel"> Total expense ratio </td> <td><div class="val"><span>0.07% p.a.</span></div></td></tr>
<div data-testid="tl_etf-holdings_top-holdings_count">out of 503</div>
<span data-testid="tl_etf-holdings_top-holdings_weight">37.21%</span>
<tr data-testid="etf-holdings_top-holdings_row"> <td> <a title="Apple"><span>Apple</span></a> </td> <td><div><span>7.69%</span></div></td></tr>
<tr data-testid="etf-holdings_top-holdings_row"> <td> <a title="Alphabet"><span>Alphabet Corp.</span></a> </td> <td><div><span>7.50%</span></div></td></tr>
<tr data-testid="etf-holdings_sectors_row"> <td>Technology</td> <td><div><span>43.99%</span></div></td></tr>
<tr data-testid="etf-holdings_countries_row"> <td>United States</td> <td><div><span>95.10%</span></div></td></tr>
<div class="disclaimer_txt" data-testid="tl_etf-holdings_reference-date">As of 31/10/2026</div>
"""


class _Resp:
    def __init__(self, payload=None, text="", url="https://x"):
        self._p, self.text, self.url, self.status_code = payload, text, url, 200

    def json(self):
        return self._p


@pytest.fixture()
def online(settings, monkeypatch):
    """Live mode (network calls are monkeypatched in each test)."""
    monkeypatch.setattr(settings, "offline", False)
    return settings


@pytest.fixture(autouse=True)
def _clear():
    ex._CACHE.clear()
    yield
    ex._CACHE.clear()


def test_parse_investegate_marks_routine_and_times():
    arts = ex.parse_investegate(INVESTEGATE, "HSPX.L")
    assert [a.title for a in arts] == ["Net Asset Value(s)", "Director/PDMR Shareholding"]
    assert arts[0].summary == "routine" and arts[1].summary is None
    assert arts[1].verification == "verified" and arts[1].category == "filing"
    assert arts[1].published_at.hour == 15  # 3pm London in December = 15:00 UTC


def test_investegate_skips_non_london(settings):
    assert ex.InvestegateProvider().get_filings("GOOGL") == []


def test_parse_justetf():
    d = ex.parse_justetf(JUSTETF)
    assert d["name"].startswith("Vanguard S&P 500")
    assert d["basics"]["Total expense ratio"] == "0.07% p.a."
    assert d["basics"]["Fund size"] == "GBP 28,740 m"
    assert list(d["holdings"]["holding"]) == ["Apple", "Alphabet Corp."]
    assert d["holdings"]["weight %"].iloc[0] == pytest.approx(7.69)
    assert d["holdings_count"] == "503" and d["top10_weight"] == "37.21%" and d["as_of"] == "31/10/2026"
    assert d["sectors"].iloc[0]["sector"] == "Technology"


def test_budget_caps_calls(settings):
    ex.BUDGETS["test"] = (3600, 2)
    try:
        ex.spend("test")
        ex.spend("test")
        with pytest.raises(ProviderError, match="allowance"):
            ex.spend("test")
        assert ex.budget_left("test") == 0
    finally:
        del ex.BUDGETS["test"]


def test_keyed_sources_skip_without_key(settings):
    with pytest.raises(ProviderError):
        ex.TiingoProvider()
    with pytest.raises(ProviderError):
        ex.FmpClient()
    status = ex.sources_status()
    assert set(status["status"]) <= {"built in", "no key (optional)", "key set"}
    assert len(status) == len(ex.SOURCES)


def test_tiingo_quote_parses_and_hides_key(online, monkeypatch):
    monkeypatch.setattr(ex, "_get", lambda url, **kw: _Resp([{"ticker": "GOOGL", "last": 150.5, "prevClose": 151.7,
                                                                "timestamp": "2026-12-04T15:00:00+00:00",
                                                                "volume": 10}]))
    q = ex.TiingoProvider("k123").get_quote("GOOGL")
    assert q.price == 150.5 and q.previous_close == 151.7 and q.currency == "USD"
    with pytest.raises(ProviderError):
        ex.TiingoProvider("k123").get_quote("CSP1.L")

    def boom(url, **kw):
        raise ProviderError(f"{url}?token=k123 returned HTTP 500")
    monkeypatch.setattr(ex, "_get", boom)
    with pytest.raises(ProviderError) as e:
        ex.TiingoProvider("k123").get_quote("AAPL")
    assert "k123" not in str(e.value)


def test_fmp_table():
    snap = {"ratios": {"priceToEarningsRatioTTM": 30.123, "grossProfitMarginTTM": 0.75},
            "metrics": {"returnOnEquityTTM": 1.1}, "targets": {"targetConsensus": 240, "targetHigh": 300,
                                                                "targetLow": 150},
            "grades": {"consensus": "Buy", "strongBuy": 1, "buy": 50, "hold": 5, "sell": 0, "strongSell": 0}}
    t = dict(zip(*ex.fmp_table(snap).T.values))
    assert t["P/E (TTM)"] == "30.12" and t["Gross margin"] == "75.0%" and t["Return on equity"] == "110.0%"
    assert t["Target (high / low)"] == "300.00 / 150.00" and t["Analyst consensus"] == "Buy"


def test_stocktwits_counts(online, monkeypatch):
    msgs = [{"id": i, "body": "x", "created_at": f"2026-12-04T1{i}:00:00Z",
             "entities": {"sentiment": {"basic": tag} if tag else None}, "user": {"followers": 1}}
            for i, tag in enumerate(["Bullish", "Bullish", "Bearish", None])]
    monkeypatch.setattr(ex, "_get", lambda url, **kw: _Resp({"messages": msgs, "symbol": {"watchlist_count": 9}}))
    d = ex.stocktwits("GOOGL")
    assert (d["bullish"], d["bearish"], d["watchers"]) == (2, 1, 9)
    assert d["bull_share"] == pytest.approx(66.67, abs=0.01)
    assert d["span_hours"] == pytest.approx(3)


def test_reddit_mentions(online, monkeypatch):
    monkeypatch.setattr(ex, "_get", lambda url, **kw: _Resp({"pages": 1, "results": [
        {"rank": 1, "ticker": "GOOGL", "mentions": 700, "upvotes": 10, "rank_24h_ago": 2, "mentions_24h_ago": 500}]}))
    r = ex.reddit_mentions("GOOGL")
    assert r["mentions"] == 700 and r["tracked"] == 1
    assert ex.reddit_mentions("CSP1.L") is None


def test_sample_mode_never_calls_out(monkeypatch, tmp_path):
    from invterm.config import reset_settings_cache

    monkeypatch.setenv("INVTERM_OFFLINE", "true")
    monkeypatch.setenv("INVTERM_DATA_DIR", str(tmp_path))
    reset_settings_cache()
    monkeypatch.setattr(ex, "_get", lambda *a, **k: pytest.fail("network call in sample mode"))
    try:
        for fn in (lambda: ex.rns("VOD.L"), lambda: ex.factsheet("CSP1.L"), lambda: ex.gdelt("Apple"),
                   lambda: ex.stocktwits("AAPL"), lambda: ex.reddit_mentions("AAPL")):
            with pytest.raises(ProviderError):
                fn()
    finally:
        reset_settings_cache()


def test_gdelt_query_cleans_company_name():
    assert ex._gdelt_query("Alphabet Corporation") == '"Alphabet" sourcelang:english'
    assert ex._gdelt_query("Apple Inc.") == '"Apple" sourcelang:english'
