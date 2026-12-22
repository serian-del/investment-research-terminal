"""Regression tests for the December 2026 audit: one test (or a few) per issue found and fixed.

Grouped as the audit was: data layer, financial calculations, recommendations, interface helpers,
reliability and security, and edge cases.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from invterm.db import models as m
from invterm.portfolio import service as ps
from invterm.providers import service as svc
from invterm.providers.base import FxQuote, Provenance, ProviderError, QuoteData, Reliability, utcnow
from invterm.providers.service import DataService


# ============================================================================ helpers
class FakePrices:
    """A price source whose answers and failures are scripted, and which counts its calls."""
    name = "fake"

    def __init__(self, prices: dict, fail: set | None = None):
        self.prices, self.fail, self.calls = prices, fail or set(), []
        self.threads = set()

    def get_quote(self, ticker):
        self.calls.append(ticker)
        self.threads.add(threading.get_ident())
        if ticker in self.fail:
            raise ProviderError("scripted outage")
        px = self.prices[ticker]
        return QuoteData(ticker, px, "USD", 100.0, Provenance("fake", utcnow(), Reliability.UNOFFICIAL, as_of=utcnow()))

    def get_history(self, ticker, start=None, end=None, interval="1d"):
        raise ProviderError("no history")


class FakeFx:
    name = "fakefx"

    def __init__(self, rate=0.8, series=None, fail=False):
        self.rate, self.series, self.fail, self.calls, self.series_calls = rate, series, fail, 0, 0

    def get_rate(self, base, quote, on=None):
        self.calls += 1
        if self.fail:
            raise ProviderError("fx down")
        return FxQuote(base, quote, self.rate, on or date.today(),
                       Provenance("fakefx", utcnow(), Reliability.UNOFFICIAL))

    def get_series(self, base, quote, start):
        self.series_calls += 1
        if self.series is None:
            raise ProviderError("no series")
        return self.series


def live_ds(session, settings, prices=None, fx=None):
    return DataService(session, [prices or FakePrices({})], [], [fx or FakeFx()], [], settings)


def snapshot(session, day, total, cash, holdings, sample=False):
    session.add(m.PortfolioSnapshot(
        snapshot_date=day, total_value_base=total, cash_base=cash, invested_base=total - cash,
        unrealised_pl_base=0, realised_pl_base=0, base_currency="GBP",
        detail={"holdings": [{"ticker": t, "account": "Main", "shares": sh, "value_base": val}
                             for t, sh, val in holdings]},
        data_quality={"sample_data": sample}))
    session.flush()


# ============================================================================ data layer
def test_quotes_downloaded_in_parallel_and_stored(session, settings):
    prices = FakePrices({t: 10.0 + i for i, t in enumerate(["AAA", "BBB", "CCC", "DDD"])})
    ds = live_ds(session, settings, prices)
    out = ds.get_quotes(["aaa", "BBB", "CCC", "DDD", "AAA"])
    assert list(out) == ["AAA", "BBB", "CCC", "DDD"]          # upper-cased, de-duplicated, order kept
    assert [out[t].price for t in out] == [10.0, 11.0, 12.0, 13.0]
    assert sorted(prices.calls) == ["AAA", "BBB", "CCC", "DDD"]
    assert threading.get_ident() not in prices.threads          # downloads ran in worker threads
    assert session.query(m.Quote).count() == 4                  # ... and were written from this one
    prices.calls.clear()
    again = ds.get_quotes(["AAA", "BBB"], max_cache_minutes=5)
    assert prices.calls == [] and again["AAA"].price == 10.0    # fresh quotes are not fetched twice


def test_one_failing_quote_does_not_affect_the_others(session, settings):
    ds = live_ds(session, settings, FakePrices({"AAA": 10.0, "BBB": 20.0}, fail={"BBB"}))
    out = ds.get_quotes(["AAA", "BBB"])
    assert out["AAA"].ok and out["AAA"].price == 10.0
    assert out["BBB"].price is None and out["BBB"].stale and "No price available" in out["BBB"].message


@pytest.mark.parametrize("bad", [0, -5.0, float("nan"), float("inf"), None, "abc"])
def test_implausible_prices_are_rejected_not_stored(session, settings, bad):
    ds = live_ds(session, settings, FakePrices({"AAA": bad}))
    q = ds.get_quote("AAA")
    assert q.price is None and any("implausible" in e for e in q.errors)
    assert session.query(m.Quote).count() == 0


def test_failed_refresh_falls_back_to_last_price_marked_stale(session, settings):
    prices = FakePrices({"AAA": 10.0})
    ds = live_ds(session, settings, prices)
    assert ds.get_quote("AAA").price == 10.0
    prices.fail.add("AAA")
    q = ds.get_quote("AAA", max_cache_minutes=0)
    assert q.price == 10.0 and q.stale and "last verified price" in q.message


def test_fx_rate_is_reused_instead_of_refetched(session, settings):
    fx = FakeFx(0.79)
    ds = live_ds(session, settings, fx=fx)
    assert ds.fx_rate("USD", "GBP").rate == 0.79
    assert ds.fx_rate("USD", "GBP").rate == 0.79
    # a new page render builds a new service: it reuses the stored rate rather than calling the network
    ds2 = live_ds(session, settings, fx=fx)
    svc._fx_memo.clear()
    assert ds2.fx_rate("USD", "GBP").rate == 0.79
    assert fx.calls == 1
    assert ds2.fx_rate("GBP", "GBP").rate == 1.0


def test_fx_rate_refreshed_once_it_is_older_than_the_limit(session, settings):
    fx = FakeFx(0.79)
    ds = live_ds(session, settings, fx=fx)
    ds.fx_rate("USD", "GBP")
    for row in session.query(m.FxRate):
        row.retrieved_at = utcnow() - svc.FX_LIVE_TTL - timedelta(minutes=1)
    session.flush()
    svc.reset_caches()
    fx.rate = 0.81
    assert live_ds(session, settings, fx=fx).fx_rate("USD", "GBP").rate == 0.81
    assert fx.calls == 2


def test_fx_series_is_cached_and_validated(session, settings):
    idx = pd.date_range("2026-01-01", periods=5)
    fx = FakeFx(series=pd.Series([0.8, 0.81, np.nan, -1.0, 0.82], index=idx))
    ds = live_ds(session, settings, fx=fx)
    ser = ds.fx_series("USD", "GBP", date(2026, 1, 1))
    assert list(ser) == [0.8, 0.81, 0.82]                      # missing and non-positive rates dropped
    ds.fx_series("USD", "GBP", date(2026, 1, 2))
    assert fx.series_calls == 1
    assert ds.fx_series("GBP", "GBP", date(2026, 1, 1)).empty
    with pytest.raises(ProviderError):
        live_ds(session, settings, fx=FakeFx()).fx_series("EUR", "GBP", date(2026, 1, 1))


def test_quiet_market_and_last_complete_session():
    sat = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    assert svc.quiet_market_ttl("GOOGL", sat) == 60.0
    assert svc.quiet_market_ttl("CSP1.L", sat) == 60.0
    assert svc.last_complete_session("GOOGL", sat) == date(2026, 12, 4)
    assert svc.last_complete_session("CSP1.L", sat) == date(2026, 12, 4)
    wed_open = datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc)      # both markets trading
    assert svc.quiet_market_ttl("GOOGL", wed_open) == 0.0
    assert svc.quiet_market_ttl("CSP1.L", wed_open) == 0.0
    assert svc.last_complete_session("GOOGL", wed_open) == date(2026, 12, 1)
    wed_night = datetime(2026, 12, 2, 23, 0, tzinfo=timezone.utc)     # London shut, US after-hours
    assert svc.quiet_market_ttl("CSP1.L", wed_night) == 15.0
    assert svc.quiet_market_ttl("GOOGL", wed_night) == 0.0
    assert svc.last_complete_session("CSP1.L", wed_night) == date(2026, 12, 2)
    mon_early = datetime(2026, 12, 7, 6, 0, tzinfo=timezone.utc)
    assert svc.last_complete_session("CSP1.L", mon_early) == date(2026, 12, 4)


def test_history_is_not_downloaded_again_once_complete(session, settings):
    class Hist(FakePrices):
        def __init__(self):
            super().__init__({})
            self.hist_calls = 0

        def get_history(self, ticker, start=None, end=None, interval="1d"):
            from invterm.providers.base import PriceHistory

            self.hist_calls += 1
            idx = pd.bdate_range(end=pd.Timestamp(svc.last_complete_session(ticker)), periods=40)
            px = np.linspace(100, 110, len(idx))
            bars = pd.DataFrame({"open": px, "high": px + 1, "low": px - 1, "close": px, "adj_close": px,
                                 "volume": 1000.0}, index=idx)
            return PriceHistory(ticker, bars, "USD", "1d", Provenance("fake", utcnow(), Reliability.UNOFFICIAL))

    p = Hist()
    ds = live_ds(session, settings, p)
    start = date.today() - timedelta(days=30)
    df, _, _ = ds.get_history("AAA", start=start)
    assert len(df) > 15 and p.hist_calls >= 1
    n = p.hist_calls
    for _ in range(3):
        df2, _, _ = live_ds(session, settings, p).get_history("AAA", start=start)
    assert p.hist_calls == n and len(df2) == len(df)


def test_bars_with_bad_closes_are_dropped_and_upsert_is_idempotent(session, settings):
    ds = live_ds(session, settings)
    idx = pd.to_datetime(["2026-11-02", "2026-11-03", "2026-11-04"])
    bars = pd.DataFrame({"open": [1, 2, 3], "high": [1, 2, 3], "low": [1, 2, 3], "close": [10.0, 0.0, 12.0],
                         "adj_close": [10.0, 0.0, 12.0], "volume": [1, 1, 1]}, index=idx)
    prov = Provenance("fake", utcnow(), Reliability.UNOFFICIAL)
    ds._store_bars("AAA", bars, "USD", prov)
    ds._store_bars("AAA", bars.assign(close=[11.0, 0.0, 12.0]), "USD", prov)
    rows = session.query(m.PriceBar).filter_by(ticker="AAA").order_by(m.PriceBar.ts).all()
    assert [r.close for r in rows] == [11.0, 12.0]


def test_sample_data_is_kept_apart_from_real_data(session, settings, sample):
    live = live_ds(session, settings, FakePrices({"GOOGL": 150.0}), FakeFx(0.75))
    assert live.get_quote("GOOGL").price == 150.0 and live.fx_rate("USD", "GBP").rate == 0.75
    demo = DataService(session, [sample], [sample], [sample], [], settings)
    assert demo.using_sample_data
    dq = demo.get_quote("GOOGL")
    assert dq.provenance.source == "sample"
    demo.get_history("GOOGL", start=date(2026, 6, 1))
    assert session.query(m.PriceBar).filter_by(interval="1d").count() == 0     # synthetic bars: own code
    assert session.query(m.PriceBar).filter_by(interval="s1d").count() > 0
    svc.reset_caches()
    live2 = live_ds(session, settings, FakePrices({"GOOGL": 150.0}, fail={"GOOGL"}), FakeFx(fail=True))
    q = live2.get_quote("GOOGL", max_cache_minutes=0)
    assert q.price == 150.0 and q.provenance.source == "fake"                      # never the sample quote
    for row in session.query(m.FxRate):
        row.retrieved_at = utcnow() - timedelta(hours=5)
    session.flush()
    assert live2.fx_rate("USD", "GBP").rate == 0.75                                # never the sample FX rate


def test_fundamentals_for_several_tickers_are_fetched_side_by_side(session, settings):
    from invterm.providers.base import Fundamentals

    class Funds:
        name = "fakefund"

        def __init__(self):
            self.calls, self.threads = [], set()

        def get_fundamentals(self, ticker):
            self.calls.append(ticker)
            self.threads.add(threading.get_ident())
            if ticker == "BAD":
                raise ProviderError("unknown symbol")
            return Fundamentals(ticker, {"name": ticker + " plc", "sector": "Technology"}, {}, {}, {},
                                Provenance("fakefund", utcnow(), Reliability.UNOFFICIAL))

    f = Funds()
    ds = DataService(session, [FakePrices({})], [f], [FakeFx()], [], settings)
    ds.prefetch_fundamentals(["aaa", "BBB", "BAD", "AAA"])
    assert sorted(f.calls) == ["AAA", "BAD", "BBB"] and threading.get_ident() not in f.threads
    assert session.get(m.Security, "AAA").name == "AAA plc" and session.get(m.Security, "BAD") is None
    assert session.query(m.FundamentalsSnapshot).count() == 2
    f.calls.clear()
    ds.prefetch_fundamentals(["AAA", "BBB"])                      # stored and still fresh: nothing to fetch
    got, errors = ds.get_fundamentals("AAA")
    assert f.calls == [] and got.profile["name"] == "AAA plc" and errors == []
    none, errors = ds.get_fundamentals("BAD")
    assert none is None and "unknown symbol" in errors[0]


# ============================================================================ financial calculations
def test_deposit_is_not_counted_as_a_gain(session):
    from invterm.portfolio.performance import holdings_based_returns

    d = date(2026, 11, 2)
    snapshot(session, d, 1000, 0, [("AAA", 10, 1000)])
    # day 2: price +10%, and a 5,000 deposit used to buy 40 more shares at the new price
    snapshot(session, d + timedelta(days=1), 5500, 0, [("AAA", 50, 5500)])
    # day 3: price -5%, half the shares sold and withdrawn
    snapshot(session, d + timedelta(days=2), 2612.5, 0, [("AAA", 25, 2612.5)])
    twr, notes = holdings_based_returns(session)
    assert twr.iloc[0] == pytest.approx(0.10)
    assert twr.iloc[1] == pytest.approx(1.10 * 0.95 - 1)
    assert notes == []


def test_cash_drag_sold_holdings_and_splits(session):
    from invterm.portfolio.performance import holdings_based_returns

    d = date(2026, 11, 2)
    snapshot(session, d, 2000, 1000, [("AAA", 10, 600), ("BBB", 4, 400)])
    # AAA splits 2-for-1 and is flat; BBB is sold completely
    snapshot(session, d + timedelta(days=1), 2000, 1400, [("AAA", 20, 600)])
    # AAA +10%: half the portfolio is cash, so the portfolio return is 3%
    snapshot(session, d + timedelta(days=2), 2060, 1400, [("AAA", 20, 660)])
    twr, notes = holdings_based_returns(session)
    assert twr.iloc[0] == pytest.approx(0.0)
    assert twr.iloc[1] == pytest.approx(0.03)
    assert any("BBB" in n for n in notes) and any("split" in n and "AAA" in n for n in notes)


def test_sample_snapshots_are_left_out_of_the_track_record(session):
    from invterm.portfolio.performance import holdings_based_returns, snapshot_series

    d = date(2026, 11, 2)
    snapshot(session, d, 1000, 0, [("AAA", 10, 1000)])
    snapshot(session, d + timedelta(days=1), 9999, 0, [("AAA", 10, 9999)], sample=True)
    snapshot(session, d + timedelta(days=2), 1100, 0, [("AAA", 10, 1100)])
    twr, _ = holdings_based_returns(session)
    assert len(twr) == 1 and twr.iloc[0] == pytest.approx(0.10)
    assert len(snapshot_series(session)) == 2 and len(snapshot_series(session, include_sample=True)) == 3


def test_a_sample_valuation_never_replaces_a_real_snapshot(session, ds, settings):
    from invterm.portfolio.performance import take_snapshot
    from invterm.portfolio.valuation import value_portfolio

    ps.add_or_update_holding(session, "GOOGL", 2, "USD", 100)
    real = value_portfolio(session, live_ds(session, settings, FakePrices({"GOOGL": 150.0}), FakeFx(0.8)))
    assert not real.uses_sample_data
    row = take_snapshot(session, real, date(2026, 12, 1))
    assert row.total_value_base == pytest.approx(240.0)
    fake = value_portfolio(session, ds)
    assert fake.uses_sample_data
    assert take_snapshot(session, fake, date(2026, 12, 1)).total_value_base == pytest.approx(240.0)
    assert take_snapshot(session, fake, date(2026, 12, 2)).data_quality["sample_data"] is True


def test_benchmark_is_converted_at_each_days_rate(session, settings):
    from invterm.portfolio.performance import to_base_series

    idx = pd.date_range("2026-01-05", periods=3)
    level = pd.Series([100.0, 100.0, 100.0], index=idx)
    fx = FakeFx(0.70, series=pd.Series([0.80, 0.78, 0.76], index=idx))
    out, note = to_base_series(live_ds(session, settings, fx=fx), level, "USD", "GBP")
    assert list(out) == pytest.approx([80.0, 78.0, 76.0]) and note == ""     # a flat index fell 5% in pounds
    svc.reset_caches()
    out, note = to_base_series(live_ds(session, settings, fx=FakeFx(0.70)), level, "USD", "GBP")
    assert list(out) == pytest.approx([70.0] * 3) and "today's rate" in note  # fallback is labelled
    same, note = to_base_series(live_ds(session, settings), level, "GBP", "GBP")
    assert same is level and note == ""
    svc.reset_caches()
    session.query(m.FxRate).delete()                                          # nothing stored, nothing live
    out, note = to_base_series(live_ds(session, settings, fx=FakeFx(fail=True)), level, "USD", "GBP")
    assert out is None and "local-currency only" in note


def test_valuation_totals_day_change_and_cost(session, settings):
    from invterm.portfolio.valuation import value_portfolio

    ps.add_or_update_holding(session, "GOOGL", 2, "USD", 80.0, account="GIA")
    ps.add_or_update_holding(session, "CSP1.L", 1, "GBP", 50.0, account="ISA")
    ps.set_cash(session, "GBP", 40.0)

    class P(FakePrices):
        def get_quote(self, ticker):
            q = super().get_quote(ticker)
            q.currency = "GBP" if ticker.endswith(".L") else "USD"
            return q

    v = value_portfolio(session, live_ds(session, settings, P({"GOOGL": 110.0, "CSP1.L": 55.0}), FakeFx(0.5)))
    # GOOGL: 2 x 110 x 0.5 = 110; CSP1: 55; cash 40
    assert v.invested_base == pytest.approx(165.0) and v.total_base == pytest.approx(205.0)
    assert v.cost_base == pytest.approx(2 * 80 * 0.5 + 50)
    assert v.unrealised_pl_base == pytest.approx(165.0 - 130.0)
    assert v.unrealised_pct == pytest.approx(35.0 / 130.0 * 100)
    assert v.cash_pct == pytest.approx(40 / 205 * 100)
    # previous close is 100 for both: yesterday GOOGL was worth 100 and CSP1 100, plus 40 cash that does not move
    assert v.day_change_base == pytest.approx(165.0 - 200.0)
    assert v.day_change_pct == pytest.approx(-35.0 / 240.0 * 100)
    assert v.holdings["allocation_pct"].sum() + v.cash_pct == pytest.approx(100.0)


def test_realised_pl_never_uses_a_zero_fx_rate(session):
    from invterm.portfolio.valuation import _realised_from_trades
    from invterm.trades import service as ts

    t = ts.open_trade(session, "actual", "AAA", "swing", date(2026, 1, 5), 10, 10, "USD")
    ts.close_trade(session, t, date(2026, 2, 5), 12, "target", exit_fx_to_base=0.8)
    t2 = ts.open_trade(session, "actual", "BBB", "swing", date(2026, 1, 5), 10, 10, "SEK")
    ts.close_trade(session, t2, date(2026, 2, 5), 20, "target")
    issues: list[str] = []
    total = _realised_from_trades(session, "GBP", lambda ccy: 0.0, issues)
    assert total == pytest.approx(20 * 0.8)
    assert any("BBB" in i and "no FX rate" in i for i in issues)


def test_trade_statistics_do_not_add_dollars_to_pounds(session):
    from invterm.trades import service as ts

    a = ts.open_trade(session, "actual", "AAA", "swing", date(2026, 1, 5), 100, 10, "USD", entry_fx_to_base=0.8)
    ts.close_trade(session, a, date(2026, 1, 20), 110, "target", exit_fx_to_base=0.8)       # +100 USD = +80 GBP
    b = ts.open_trade(session, "actual", "BBB.L", "swing", date(2026, 2, 5), 10, 100, "GBP")
    ts.close_trade(session, b, date(2026, 2, 20), 9.5, "stop")                              # -50 GBP
    st = ts.trade_stats(ts.trades_frame(session, "actual"), "actual")
    assert st.profit_factor == pytest.approx(80 / 50)
    assert st.total_return_pct == pytest.approx((80 - 50) / (800 + 1000) * 100, abs=0.01)
    assert any("converted to GBP" in n for n in st.notes)
    c = ts.open_trade(session, "actual", "CCC", "swing", date(2026, 3, 5), 10, 10, "SEK")
    ts.close_trade(session, c, date(2026, 3, 20), 20, "target")                             # no FX recorded
    st = ts.trade_stats(ts.trades_frame(session, "actual"), "actual")
    assert st.n_closed == 3 and st.profit_factor == pytest.approx(80 / 50)
    assert any("no FX rate recorded" in n for n in st.notes)


def test_tax_rates_for_2026_27():
    from invterm.tax.cgt import RATES_CHECKED, rates_for

    r = rates_for(date(2026, 4, 6))
    assert (r["cgt_exempt"], r["cgt_basic"], r["cgt_higher"]) == (3000, 18, 24)
    assert (r["dividend_allowance"], r["div_basic"], r["div_higher"]) == (500, 10.75, 35.75)
    assert rates_for(date(2025, 4, 6))["div_basic"] == 8.75
    assert "note" not in r and RATES_CHECKED == "2026/27"
    later = rates_for(date(2028, 4, 6))
    assert "check gov.uk" in later["note"] and "30 Oct 2024" not in later["note"]


def test_discount_rate_uses_the_observed_yield_when_recent(session):
    from invterm.analysis import valuation as va

    try:
        assert va.use_observed_risk_free(session) == {}
        _, info = va.cost_of_equity("USD", 1.0)
        assert info["risk_free"] == va.RISK_FREE["USD"] and "fixed assumption" in info["risk_free_source"]
        session.add(m.MacroObservation(series="us_10y", obs_date=date.today() - timedelta(days=3), value=4.9,
                                       source="FRED"))
        session.add(m.MacroObservation(series="uk_10y", obs_date=date.today() - timedelta(days=90), value=4.7,
                                       source="BoE"))
        session.flush()
        got = va.use_observed_risk_free(session)
        assert set(got) == {"USD"}                                       # the 90-day-old gilt yield is ignored
        r, info = va.cost_of_equity("USD", 1.2)
        assert info["risk_free"] == pytest.approx(0.049) and "FRED" in info["risk_free_source"]
        assert r == pytest.approx(0.049 + 1.2 * va.EQUITY_RISK_PREMIUM)
        _, info = va.cost_of_equity("USD", 9.0)
        assert info["beta_used"] == 1.0 and "outside" in info["beta_source"]
    finally:
        va._OBSERVED_RF.clear()


def test_risk_handles_one_ticker_in_two_accounts(session, ds):
    from invterm.portfolio.valuation import value_portfolio
    from invterm.risk.portfolio_risk import analyse_portfolio

    ps.add_or_update_holding(session, "GOOGL", 2, "USD", 100, account="GIA")
    ps.add_or_update_holding(session, "GOOGL", 3, "USD", 120, account="ISA")
    ps.add_or_update_holding(session, "MSFT", 1, "USD", 300, account="ISA")
    ps.set_cash(session, "GBP", 500.0)
    v = value_portfolio(session, ds)
    rep = analyse_portfolio(v, ds)
    assert rep.volatility_annual is not None and rep.volatility_annual > 0
    # value at risk is a loss in pounds on the whole portfolio, never negative and never above its value
    assert 0 <= rep.var_95_1d <= v.total_base
    assert rep.var_95_1d < v.invested_base * 0.25


def test_geography_limit_looks_through_funds_instead_of_using_the_listing(session, ds):
    from types import SimpleNamespace

    from invterm.risk.portfolio_risk import analyse_portfolio, exposures

    rows = [
        {"ticker": "CSP1.L", "name": "iShares Core S&P 500 UCITS ETF Acc", "value_base": 700.0, "sector": None,
         "region": "UK", "country": "United Kingdom", "currency": "GBP", "allocation_pct": 70.0, "stale": False},
        {"ticker": "GOOGL", "name": "Alphabet", "value_base": 250.0, "sector": "Technology", "region": "US",
         "country": "United States", "currency": "USD", "allocation_pct": 25.0, "stale": False},
        {"ticker": "XXXX.L", "name": "Obscure Thematic UCITS ETF", "value_base": 50.0, "sector": None,
         "region": "UK", "country": "United Kingdom", "currency": "GBP", "allocation_pct": 5.0, "stale": False},
    ]
    h = pd.DataFrame(rows)
    ex = exposures(h, 1000.0, 0.0)
    assert ex["region"]["US"] == pytest.approx(95.0, abs=0.5)            # the tracker is US shares, not UK
    assert ex["region"]["Fund (unclassified)"] == 5.0 and "UK" not in ex["region"]
    v = SimpleNamespace(holdings=h, total_base=1000.0, cash_base=0.0, invested_base=1000.0)
    rep = analyse_portfolio(v, ds)
    geo = [c for c in rep.concentration if c["kind"] == "country"]
    assert [c["name"] for c in geo] == ["US"] and "counting what your funds hold" in geo[0]["message"]
    assert not any("United Kingdom" in c["message"] for c in rep.concentration)


# ============================================================================ recommendations
def _val(price, fair, bear, bull, label="fairly valued"):
    from invterm.analysis.valuation import ValuationSummary

    return ValuationSummary(price, "USD", [], fair, bear, bull, fair / price - 1 if fair else None, None, label)


def _snap(price, sma200=None, atr=3.0):
    from types import SimpleNamespace

    return SimpleNamespace(price=price, values={"sma200": sma200, "atr14": atr}, levels={"support": []}, signals={})


def test_long_term_levels_are_internally_consistent_when_price_is_above_fair_value():
    from invterm.research.levels import long_term_levels

    lv = long_term_levels(_snap(138.81, sma200=150.0), _val(138.81, 131.96, 64.06, 359.90), 138.81)
    assert lv["stop"] < lv["entry_low"] < lv["ideal_entry"] < lv["entry_high"] < 138.81
    assert lv["target"] is None and lv["risk_reward"] is None and lv["upside_pct"] is None
    assert lv["target"] != 359.90 and lv["bull_case"] == pytest.approx(359.90)   # scenario, not a target
    assert lv["entry_status"] == "above entry range: wait" and "no upside target" in lv["note"]
    assert lv["holder_review"] == pytest.approx(138.81 * 0.8, abs=0.01)


def test_long_term_levels_when_undervalued():
    from invterm.research.levels import long_term_levels

    lv = long_term_levels(_snap(70.0, sma200=75.0), _val(70.0, 100.0, 60.0, 140.0, "undervalued"), 70.0)
    assert lv["ideal_entry"] == 70.0 and lv["entry_status"] == "inside entry range"
    assert lv["target"] == 100.0 and lv["upside_pct"] == pytest.approx(100 / 70 - 1, abs=1e-4)
    assert lv["stop"] < lv["entry_low"]
    assert lv["risk_reward"] == pytest.approx((100.0 - 70.0) / (70.0 - lv["stop"]), abs=0.01)
    assert lv["note"] is None


@pytest.mark.parametrize("price,fair,bear,sma", [(50, 100, 95, 60), (100, 100, 20, None), (10, 400, 9.9, 300),
                                                (250, 90, 80, 100), (33.3, 35, None, 30)])
def test_review_level_is_always_below_the_entry_range(price, fair, bear, sma):
    from invterm.research.levels import long_term_levels

    lv = long_term_levels(_snap(price, sma200=sma), _val(price, fair, bear, fair * 2), price)
    assert 0 < lv["stop"] < lv["entry_low"] <= lv["ideal_entry"] <= lv["entry_high"]
    if lv["target"] is not None:
        assert lv["target"] > price and lv["risk_reward"] > 0


def test_no_entry_plan_for_ideas_rated_reduce_or_sell():
    from invterm.research.levels import long_term_levels, withhold_plan

    swing = {"strategy": "swing", "entry_low": 10, "entry_high": 11, "target": 14, "stop": 9, "risk_reward": 2.0}
    assert withhold_plan(swing, "BUY") == (swing, None)
    assert withhold_plan(swing, "HOLD") == (swing, None)
    for label in ("SELL", "REDUCE"):
        lv, note = withhold_plan(swing, label)
        assert lv is None and label in note
    lt = long_term_levels(_snap(70.0, sma200=75.0), _val(70.0, 100.0, 60.0, 140.0), 70.0)
    kept, note = withhold_plan(lt, "SELL")
    assert kept["entry_low"] is None and kept["target"] is None and kept["risk_reward"] is None
    assert kept["stop"] == lt["holder_review"] and "SELL" in note        # a holder still gets a review level
    assert withhold_plan(None, "SELL") == (None, None)


def test_buy_label_needs_a_price_at_or_below_fair_value():
    from types import SimpleNamespace

    from invterm.scoring.engine import cap_by_valuation

    def res(label):
        return SimpleNamespace(label=label, data_notes=[])

    r = res("BUY")
    cap_by_valuation(r, _val(110, 100, 60, 150))
    assert r.label == "HOLD" and "above the model fair value" in r.data_notes[0]
    r = res("STRONG BUY")
    cap_by_valuation(r, _val(90, 100, 60, 150))
    assert r.label == "STRONG BUY" and r.data_notes == []
    r = res("BUY")
    cap_by_valuation(r, _val(220, 761, 548, 1032, "model result implausible (check inputs)"))
    assert r.label == "BUY"                                                # a rejected model caps nothing
    r = res("BUY")
    cap_by_valuation(r, None)
    assert r.label == "BUY"
    r = res("SELL")
    cap_by_valuation(r, _val(110, 100, 60, 150))
    assert r.label == "SELL" and r.data_notes == []


def test_analysis_never_stores_an_entry_plan_for_a_sell(session, ds):
    from invterm.research.analyzer import analyze
    from invterm.research.levels import NO_PLAN_LABELS

    seen = 0
    for t in ("MSFT", "GOOGL", "AAPL", "KO", "JPM", "XOM"):
        try:
            analyze(session, ds, t)
        except Exception:  # noqa: BLE001 - a ticker the sample set lacks is not this test's concern
            continue
    for rec in session.query(m.Recommendation):
        seen += 1
        if rec.label in NO_PLAN_LABELS:
            assert rec.entry_low is None and rec.target is None and rec.risk_reward is None
        if rec.entry_low is not None and rec.stop is not None:
            assert rec.stop < rec.entry_low
        if rec.target is not None:
            assert rec.target > rec.price_at_rec
    assert seen >= 2


def test_opportunity_table_says_when_price_is_above_the_entry_range():
    from invterm.app.widgets import entry_status, opportunities_frame

    assert entry_status(100, 90, 105) == "in range"
    assert entry_status(120, 90, 100) == "above by 20%: wait"
    assert entry_status(80, 90, 100) == "below range"
    assert entry_status(None, 90, 100) == "—" and entry_status(100, float("nan"), 100) == "—"
    table = pd.DataFrame([{"ticker": "AAA", "price": 120.0, "lt_score": 80, "lt_label": "BUY", "lt_entry_low": 90.0,
                           "lt_entry_high": 100.0, "lt_confidence": "high", "held": False}])
    out = opportunities_frame(table, "long_term")
    assert out.loc[0, "entry_status"] == "above by 20%: wait"


# ============================================================================ interface helpers
def test_formatters_never_show_none_or_nan():
    from invterm.app import theme

    for bad in (None, float("nan"), pd.NA, pd.NaT):
        assert theme.num(bad) == theme.DASH and theme.money(bad, "GBP") == theme.DASH
        assert theme.pct(bad) == theme.DASH and theme.big(bad) == theme.DASH
    assert theme.money(1234.5, "GBP") == "£1,234.50" and theme.money(-1234.5, "GBP") == "-£1,234.50"
    assert theme.num(1234567.891, 1) == "1,234,567.9"
    assert theme.esc("<script>") == "&lt;script&gt;"


def test_column_labels_are_written_for_people():
    from invterm.app.ui import pretty_label

    assert pretty_label("gain_gbp") == "Gain £"
    assert pretty_label("return_pct") == "Return %"
    assert pretty_label("pl_base") == "P/L base"
    assert pretty_label("Already Nice") == "Already Nice"
    assert pretty_label("gain/loss £") == "Gain/loss £"
    assert pretty_label("swing_rr") == "Swing R/R"


def test_tables_get_separators_signs_and_dashes():
    import streamlit as st

    from invterm.app.theme import DASH, DOWN, UP
    from invterm.app.ui import auto_style

    df = pd.DataFrame({"ticker": ["AAA", "BBB"], "note": ["ok", None], "value_gbp": [1234567.5, 12.25],
                       "day_change_pct": [1.234, -0.5], "shares": [1.5, 20.123456], "id": [1001, 1002]})
    cfg = {"value_gbp": st.column_config.NumberColumn("Value", format="£%.2f")}
    sty, out_cfg = auto_style(df, cfg)
    html = sty.to_html()
    assert "£1,234,567.50" in html and "+1.23%" in html and "-0.50%" in html
    assert "20.1235" in html                                    # share counts keep four decimals
    assert DASH in html and ">None<" not in html and ">nan<" not in html
    assert UP in html and DOWN in html                          # gains green, losses red
    assert "1,001" not in html                                  # identifiers are not given separators
    assert out_cfg["value_gbp"]["label"] == "Value" and out_cfg["day_change_pct"] == "Day change %"
    empty, same = auto_style(pd.DataFrame(), cfg)
    assert empty.empty and same is cfg


def test_tables_cope_with_repeated_row_labels_text_dtypes_and_short_lists():
    from invterm.app.theme import DASH
    from invterm.app.ui import auto_style, fit_height

    a = pd.DataFrame({"ticker": ["AAA"], "upside_%": [5.0], "label": ["BUY"]})
    b = pd.DataFrame({"ticker": ["BBB"], "upside_%": [-2.0], "label": [None]})
    both = pd.concat([a, b])                                    # row labels 0 and 0
    sty, _ = auto_style(both)
    html = sty.to_html()                                        # used to raise KeyError on the Overview page
    assert "+5.00%" in html and "-2.00%" in html and DASH in html
    for dtype in ("object", "str"):                             # pandas 2 and pandas 3 text columns
        col = pd.Series(["x", None], dtype=dtype)
        assert DASH in auto_style(pd.DataFrame({"note": col, "n": [1, 2]}))[0].to_html()
    assert fit_height(a, 480) == 73 and fit_height(pd.concat([a] * 100), 480) == 480
    assert fit_height(a, "auto") == "auto" and fit_height(None, 300) == 300


def test_upload_names_cannot_leave_their_folder():
    from invterm.app.common import pill, safe_upload_name

    assert safe_upload_name("../../etc/passwd") == "passwd"
    assert safe_upload_name("..\\..\\statement.csv") == "statement.csv"
    assert safe_upload_name(".env") == "env" and safe_upload_name("") == "upload"
    assert safe_upload_name("Revolut statement (1).csv") == "Revolut statement (1).csv"
    assert "/" not in safe_upload_name("a/b;c\x00.csv") and len(safe_upload_name("x" * 500 + ".csv")) <= 120
    assert "<script>" not in pill("<script>")


def test_ideas_render_with_long_term_and_swing_together(settings, engine):
    """The ranked ideas table moved off the portfolio page: it lives on Opportunities (IDEA) only."""
    from streamlit.testing.v1 import AppTest

    from invterm.db.session import session_scope

    with session_scope(engine) as s:
        for tick, strat in (("MSFT", "long_term"), ("KO", "swing")):
            s.add(m.Security(ticker=tick, name=tick + " Corp", sector="Technology"))
            s.add(m.Recommendation(ticker=tick, strategy=strat, label="BUY", is_held=False, score=80.0,
                                   price_at_rec=100.0, currency="USD", ideal_entry=95.0, entry_low=92.0,
                                   entry_high=101.0, target=130.0, stop=85.0, risk_reward=3.5,
                                   detail={"confidence": "high", "upside_pct": 0.3}))
    for page in ("opportunities", "overview"):
        at = AppTest.from_string(f"from invterm.app.pages import {page} as p\np.render()", default_timeout=60)
        at.run()
        assert not at.exception, [e.value for e in at.exception]     # used to fail: repeated row labels
        both = any(len(d.value) == 2 for d in at.dataframe if hasattr(d.value, "__len__"))
        assert both == (page == "opportunities")


def test_banner_escapes_untrusted_text(engine):
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_string(
        "from invterm.app.common import banner\nbanner('<img src=x onerror=alert(1)> rate & <b>bold</b>', 'warn')",
        default_timeout=30)
    at.run()
    body = at.markdown[0].value
    assert "<img" not in body and "&lt;img" in body and "term-warn" in body


# ============================================================================ reliability and security
class _Resp:
    def __init__(self, status, headers=None):
        self.status_code, self.headers, self.text = status, headers or {}, ""


def test_http_client_retries_then_succeeds(monkeypatch, settings):
    from invterm.providers import http

    seq = [_Resp(503), _Resp(429, {"Retry-After": "0"}), _Resp(200)]
    calls = []
    monkeypatch.setattr(http.requests, "get", lambda url, **kw: (calls.append(kw), seq.pop(0))[1])
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    r = http.get("https://data.example/x", params={"apikey": "SECRET"}, retries=2)
    assert r.status_code == 200 and len(calls) == 3
    assert all(c["timeout"] == settings.http_timeout for c in calls)     # every request has a timeout


def test_http_client_does_not_retry_a_refusal_and_never_leaks_the_query(monkeypatch, settings):
    from invterm.providers import http

    calls = []
    monkeypatch.setattr(http.requests, "get", lambda url, **kw: (calls.append(url), _Resp(404))[1])
    with pytest.raises(ProviderError) as exc:
        http.get("https://data.example/quote?apikey=TOPSECRET123", retries=3)
    assert len(calls) == 1 and "TOPSECRET123" not in str(exc.value) and "404" in str(exc.value)


def test_circuit_breaker_rests_a_failing_host(monkeypatch, settings, caplog):
    import requests

    from invterm.providers import http

    calls = []

    def boom(url, **kw):
        calls.append(url)
        raise requests.ConnectionError("refused: https://down.example/x?token=TOPSECRET123")

    monkeypatch.setattr(http.requests, "get", boom)
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    with caplog.at_level(logging.WARNING, logger="invterm"):
        for _ in range(http.BREAKER_FAILURES):
            with pytest.raises(ProviderError):
                http.get("https://down.example/x?token=TOPSECRET123", retries=0)
        n = len(calls)
        with pytest.raises(ProviderError, match="rested"):
            http.get("https://down.example/y")
    assert len(calls) == n                                            # the rested host was not contacted
    assert "TOPSECRET123" not in caplog.text
    monkeypatch.setattr(http.requests, "get", lambda url, **kw: _Resp(200))
    assert http.get("https://other.example/x").status_code == 200       # other hosts are unaffected
    http.reset_breakers()
    assert http.get("https://down.example/x").status_code == 200


def test_log_file_masks_every_configured_secret(tmp_path, monkeypatch):
    from invterm import config, logging_setup

    monkeypatch.setenv("INVTERM_DATA_DIR", str(tmp_path / "var"))
    monkeypatch.setenv("INVTERM_FINNHUB_API_KEY", "fh_live_0123456789abcdef")
    monkeypatch.setenv("INVTERM_TELEGRAM_BOT_TOKEN", "999999:AAAA-bbbb-cccc-dddd")
    config.reset_settings_cache()
    try:
        st = config.get_settings()
        st.ensure_dirs()
        logging_setup.setup_logging(st)
        log = logging.getLogger("invterm.test")
        log.warning("GET https://api.example/q?token=%s failed", "fh_live_0123456789abcdef")
        log.error("telegram said no: 999999:AAAA-bbbb-cccc-dddd")
        for h in logging.getLogger("invterm").handlers:
            h.flush()
        text = (st.data_dir / "logs" / "invterm.log").read_text()
        assert "fh_live_0123456789abcdef" not in text and "999999:AAAA" not in text
        assert text.count("***") == 2 and "WARNING" in text and "invterm.test" in text
    finally:
        root = logging.getLogger("invterm")
        for h in list(root.handlers):
            if isinstance(h, logging.handlers.RotatingFileHandler):
                root.removeHandler(h)
                h.close()
        logging_setup._configured_for = None
        config.reset_settings_cache()


def test_settings_never_print_secrets(monkeypatch, tmp_path):
    from invterm import config

    monkeypatch.setenv("INVTERM_DATA_DIR", str(tmp_path / "var"))
    monkeypatch.setenv("INVTERM_FINNHUB_API_KEY", "fh_live_0123456789abcdef")
    config.reset_settings_cache()
    try:
        assert "fh_live_0123456789abcdef" not in repr(config.get_settings())
        assert "fh_live_0123456789abcdef" not in str(config.get_settings().model_dump())
    finally:
        config.reset_settings_cache()


def test_database_is_backed_up_before_a_migration_changes_data(tmp_path):
    from invterm.db.session import dispose_engines, get_engine, init_db

    p = tmp_path / "var" / "invterm.db"
    p.parent.mkdir()
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE cash_balances (id INTEGER PRIMARY KEY, currency VARCHAR(3) UNIQUE, amount FLOAT, "
              "as_of DATETIME, source VARCHAR(32))")
    c.execute("INSERT INTO cash_balances VALUES (1, 'GBP', 42.0, '2026-01-01', 'manual')")
    c.commit()
    c.close()
    try:
        init_db(get_engine(p))
        backups = list((p.parent / "backups" / "pre-migration").glob("invterm-*.db"))
        assert len(backups) == 1
        old = sqlite3.connect(backups[0])
        cols = [r[1] for r in old.execute("PRAGMA table_info(cash_balances)")]
        assert "account" not in cols and old.execute("SELECT amount FROM cash_balances").fetchone()[0] == 42.0
        old.close()
        new = sqlite3.connect(p)
        assert new.execute("SELECT account, amount FROM cash_balances").fetchone() == ("Main", 42.0)
        new.close()
        dispose_engines()
        init_db(get_engine(p))                                   # nothing left to migrate: no second copy
        assert len(list((p.parent / "backups" / "pre-migration").glob("invterm-*.db"))) == 1
    finally:
        dispose_engines()


def test_migration_stops_if_the_backup_cannot_be_made(tmp_path, monkeypatch):
    from invterm.db import backup
    from invterm.db.session import dispose_engines, get_engine, init_db

    p = tmp_path / "var" / "invterm.db"
    p.parent.mkdir()
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE cash_balances (id INTEGER PRIMARY KEY, currency VARCHAR(3) UNIQUE, amount FLOAT, "
              "as_of DATETIME, source VARCHAR(32))")
    c.execute("INSERT INTO cash_balances VALUES (1, 'GBP', 42.0, '2026-01-01', 'manual')")
    c.commit()
    c.close()

    def fail(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(backup, "backup_database", fail)
    try:
        with pytest.raises(RuntimeError, match="Nothing was changed"):
            init_db(get_engine(p))
        chk = sqlite3.connect(p)
        assert [r[1] for r in chk.execute("PRAGMA table_info(cash_balances)")] == ["id", "currency", "amount",
                                                                                 "as_of", "source"]
        assert chk.execute("SELECT amount FROM cash_balances").fetchone()[0] == 42.0
        chk.close()
    finally:
        dispose_engines()


def test_legacy_sample_bars_are_removed_but_real_bars_are_kept(tmp_path):
    from invterm.db.session import dispose_engines, get_engine, init_db, session_scope

    p = tmp_path / "var" / "invterm.db"
    p.parent.mkdir()
    try:
        eng = init_db(get_engine(p))
        with session_scope(eng) as s:
            for tick, src, interval, close in (("AAA", "sample", "1d", 1.0), ("BBB", "yahoo", "1d", 2.0),
                                               ("AAA", "sample", "s1d", 3.0)):
                s.add(m.PriceBar(ticker=tick, interval=interval, ts=datetime(2026, 1, 5), open=close,
                                     high=close, low=close, close=close, adj_close=close, volume=1,
                                     currency="USD", source=src))
        dispose_engines()
        eng = init_db(get_engine(p))
        with session_scope(eng) as s:
            left = sorted((r.source, r.interval) for r in s.query(m.PriceBar))
        assert left == [("sample", "s1d"), ("yahoo", "1d")]
        assert len(list((p.parent / "backups" / "pre-migration").glob("invterm-*.db"))) == 1
    finally:
        dispose_engines()


# ============================================================================ edge cases
def test_empty_portfolio_values_to_zero_without_errors(session, ds):
    from invterm.portfolio.performance import holdings_based_returns, take_snapshot
    from invterm.portfolio.valuation import value_portfolio
    from invterm.risk.portfolio_risk import analyse_portfolio

    v = value_portfolio(session, ds)
    assert v.total_base == 0 and v.holdings.empty
    assert v.day_change_pct is None and v.unrealised_pct is None and v.cash_pct is None
    assert "no holdings" in analyse_portfolio(v, ds).notes[0]
    take_snapshot(session, v)
    twr, notes = holdings_based_returns(session)
    assert twr.empty and notes == []


def test_cash_only_portfolio(session, ds):
    from invterm.portfolio.valuation import value_portfolio

    ps.set_cash(session, "GBP", 250.0)
    v = value_portfolio(session, ds)
    assert v.total_base == pytest.approx(250.0) and v.invested_base == 0 and v.cash_pct == pytest.approx(100.0)
    assert v.day_change_pct is None


def test_a_holding_with_no_price_is_reported_not_valued_at_zero_silently(session, settings):
    from invterm.portfolio.valuation import value_portfolio

    ps.add_or_update_holding(session, "AAA", 2, "USD", 100)
    ps.add_or_update_holding(session, "ZZZZ", 5, "USD", 10)
    v = value_portfolio(session, live_ds(session, settings, FakePrices({"AAA": 110.0}, fail={"ZZZZ"}), FakeFx(0.5)))
    row = v.holdings.set_index("ticker").loc["ZZZZ"]
    assert row["price"] is None or row["price"] != row["price"]
    assert any("ZZZZ" in i for i in v.issues)
    assert v.invested_base == pytest.approx(110.0)


def test_invalid_holdings_are_refused(session):
    for shares, price in ((0, 10), (-1, 10), (None, 10), (1, 0), (1, -5)):
        with pytest.raises(ValueError):
            ps.add_or_update_holding(session, "AAA", shares, "USD", price)
    assert session.query(m.Holding).count() == 0


def test_invalid_trades_are_refused(session):
    from invterm.trades import service as ts

    for kw in (dict(entry_price=0, shares=1), dict(entry_price=10, shares=0), dict(entry_price=10, shares=1, stop=11)):
        with pytest.raises(ts.TradeError):
            ts.open_trade(session, "actual", "AAA", "swing", date(2026, 1, 5), currency="USD", **kw)
    with pytest.raises(ts.TradeError):
        ts.open_trade(session, "actual", "AAA", "day_trade", date(2026, 1, 5), 10, 1, "USD")
    t = ts.open_trade(session, "actual", "AAA", "swing", date(2026, 1, 5), 10, 1, "USD")
    with pytest.raises(ts.TradeError):
        ts.close_trade(session, t, date(2026, 1, 1), 12, "target")       # exit before entry
    with pytest.raises(ts.TradeError):
        ts.close_trade(session, t, date(2026, 1, 9), 0, "target")
    st = ts.trade_stats(ts.trades_frame(session, "actual"), "actual")
    assert st.n_closed == 0 and st.profit_factor is None and "no closed trades yet" in st.notes


def test_fractional_and_very_small_positions(session, settings):
    from invterm.portfolio.valuation import value_portfolio

    ps.add_or_update_holding(session, "AAA", 0.00000123, "USD", 100)
    ps.add_or_update_holding(session, "BBB", 5.0, "USD", 120.0)
    v = value_portfolio(session, live_ds(session, settings, FakePrices({"AAA": 110.0, "BBB": 130.25}), FakeFx(0.75)))
    assert v.invested_base == pytest.approx((0.00000123 * 110 + 5.0 * 130.25) * 0.75)
    assert v.holdings["allocation_pct"].sum() == pytest.approx(100.0)


def test_all_providers_down_with_nothing_stored(session, settings):
    from invterm.portfolio.valuation import value_portfolio

    ps.add_or_update_holding(session, "AAA", 2, "USD", 100)
    ds = live_ds(session, settings, FakePrices({}, fail={"AAA"}), FakeFx(fail=True))
    v = value_portfolio(session, ds)                              # must not raise
    assert v.invested_base == 0 and v.issues
    with pytest.raises(ProviderError):
        ds.fx_rate("USD", "GBP")
    df, _, errors = ds.get_history("AAA", start=date.today() - timedelta(days=30))
    assert df.empty and errors
