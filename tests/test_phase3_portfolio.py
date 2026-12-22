"""Phase 3: holding review, sizing, risk, optimisation, benchmarks, performance."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from invterm.db import models as m
from invterm.portfolio import analysis as pa
from invterm.portfolio import performance as perf
from invterm.portfolio import service as ps
from invterm.portfolio.review import run_portfolio_review
from invterm.portfolio.valuation import value_portfolio
from invterm.risk import portfolio_risk as pr
from invterm.risk.sizing import SizingInput, size_position


# ----------------------------------------------------------------------------- sizing
def test_risk_budget_binds_for_tight_stop():
    r = size_position(SizingInput(portfolio_value=100_000, available_cash=50_000, entry=100, stop=95, target=115))
    # 1% of 100k = 1000 risk; 5 per share -> 200 shares = 20k > 15% cap (15k) -> single-stock cap binds
    assert r.binding_constraint == "single-stock limit"
    assert r.shares == pytest.approx(150)
    assert r.max_loss == pytest.approx(750)
    assert r.risk_reward == pytest.approx(3.0)


def test_risk_budget_binds_for_wide_stop():
    r = size_position(SizingInput(portfolio_value=100_000, available_cash=50_000, entry=100, stop=80))
    assert r.binding_constraint == "risk budget"
    assert r.max_loss == pytest.approx(1000, rel=1e-3)
    assert r.risk_pct_of_portfolio <= 1.0 + 1e-9


def test_never_all_cash_and_no_leverage():
    r = size_position(SizingInput(portfolio_value=100_000, available_cash=4_000, entry=10, stop=9.9))
    assert r.binding_constraint == "cash available"
    assert r.capital_required <= 4_000 * 0.5 + 1e-6


def test_aggressive_request_cannot_exceed_limit():
    r = size_position(SizingInput(portfolio_value=10_000, available_cash=10_000, entry=50, stop=40, risk_pct=5))
    assert r.risk_pct_of_portfolio <= 1.0 + 1e-9
    assert any("exceeds" in w for w in r.warnings)


def test_existing_exposure_and_fx():
    r = size_position(SizingInput(portfolio_value=100_000, available_cash=100_000, entry=100, stop=60,
                                  fx_to_base=0.8, existing_position_value=14_000))
    assert r.binding_constraint == "single-stock limit"
    assert r.capital_required == pytest.approx(1_000, abs=1)
    assert r.allocation_after_pct == pytest.approx(15.0, abs=0.01)


def test_invalid_inputs_and_no_portfolio_value():
    assert not size_position(SizingInput(0, 0, 10, 9)).ok
    assert not size_position(SizingInput(1000, 1000, 10, 11)).ok


def test_whole_shares_option():
    r = size_position(SizingInput(portfolio_value=10_000, available_cash=10_000, entry=333, stop=300,
                                  allow_fractional=False))
    assert r.shares == int(r.shares)


# ----------------------------------------------------------------------------- portfolio
@pytest.fixture()
def portfolio(session, ds):
    ps.add_or_update_holding(session, "AAPL", 40, "USD", 100.0, timeframe="Long-term (years)")
    ps.add_or_update_holding(session, "MSFT", 5, "USD", 200.0)
    ps.add_or_update_holding(session, "VOD.L", 2000, "GBP", 1.0, category="Swing trading")
    ps.add_or_update_holding(session, "SAP.DE", 10, "EUR", 90.0)
    ps.set_cash(session, "GBP", 500)
    return session


def test_exposures_and_concentration(portfolio, ds):
    v = value_portfolio(portfolio, ds)
    rep = pr.analyse_portfolio(v, ds, {"max_single_stock_pct": 15.0, "max_sector_pct": 35.0,
                                       "max_country_pct": 70.0, "max_speculative_pct": 15.0, "min_cash_pct": 5.0})
    assert pytest.approx(sum(rep.exposures["currency"].values()) + rep.exposures["cash"]["Cash"], abs=0.1) == 100
    kinds = {c["kind"] for c in rep.concentration}
    assert "single stock" in kinds and "cash" in kinds
    assert rep.correlation is not None and rep.volatility_annual > 0
    assert rep.var_95_1d is not None and rep.max_drawdown_1y <= 0


def test_full_review_records_actions_and_snapshot(portfolio, ds):
    rv = run_portfolio_review(portfolio, ds)
    assert {r.ticker for r in rv.reviews} == {"AAPL", "MSFT", "VOD.L", "SAP.DE"}
    vod = next(r for r in rv.reviews if r.ticker == "VOD.L")
    assert vod.strategy == "swing"
    over = [r for r in rv.reviews if any("above the 15% limit" in f for f in r.flags)]
    assert all(r.action in ("TRIM", "EXIT", "REVIEW") for r in over)
    acts = portfolio.query(m.Recommendation).filter(m.Recommendation.portfolio_action.is_not(None)).count()
    assert acts == 4
    assert portfolio.query(m.PortfolioSnapshot).count() == 1
    assert 5 <= rv.cash.target_cash_pct <= 40
    if rv.suggested_weights is not None:
        # cap is 15% unless there are too few holdings to invest the target within it
        cap = max(15.0, (100 - rv.cash.target_cash_pct) / len(rv.suggested_weights))
        assert rv.suggested_weights.max() <= cap + 0.5
        assert rv.suggested_weights.sum() == pytest.approx(100 - rv.cash.target_cash_pct, abs=0.5)
    # user-set category is never overwritten by auto classification
    assert next(h for h in ps.active_holdings(portfolio) if h.ticker == "VOD.L").category == "Swing trading"


def test_cash_recommendation_rises_without_opportunities(portfolio, ds):
    v = value_portfolio(portfolio, ds)
    lim = {"min_cash_pct": 5.0}
    none = pa.recommend_cash(v, pd.DataFrame(), False, lim)
    ok = pd.DataFrame({"lt_label": ["BUY"] * 4, "swing_label": ["HOLD"] * 4, "held": [False] * 4})
    some = pa.recommend_cash(v, ok, False, lim)
    bear = pa.recommend_cash(v, ok, True, lim)
    assert none.target_cash_pct > some.target_cash_pct
    assert bear.target_cash_pct > some.target_cash_pct
    assert any("preferable" in r for r in none.reasons)


def test_candidate_impact_compares_with_holdings(portfolio, ds):
    v = value_portfolio(portfolio, ds)
    imp = pr.candidate_impact(v, ds, "ASML.AS", add_value_base=v.total_base * 0.30, sector="Technology",
                              country="Netherlands", currency="EUR", candidate_score=60, candidate_rr=2.0,
                              held_scores={"MSFT": {"score": 80, "label": "BUY", "rr": 2.5}})
    assert any("limit" in b for b in imp.breaches)
    assert imp.comparison and imp.comparison[0]["ticker"] == "MSFT"
    assert imp.vol_after is not None


def test_optimiser_respects_caps():
    rng = np.random.default_rng(5)
    rets = pd.DataFrame(rng.normal(0, 0.01, (300, 8)), columns=list("ABCDEFGH"))
    w = pa.optimise_weights(rets, {c: 50 for c in rets}, {"max_single_stock_pct": 15.0}, 90)
    assert w.max() <= 15.0 + 1e-6 and w.sum() == pytest.approx(90, abs=0.1)


# ----------------------------------------------------------------------------- performance
def test_twr_neutralises_deposits():
    values = pd.Series([100.0, 110.0, 220.0, 231.0], index=pd.date_range("2026-01-01", periods=4))
    flows = pd.Series([100.0], index=[pd.Timestamp("2026-01-03")])
    twr = perf.time_weighted_returns(values, flows)
    # +10%, then 220/(110+100)=+4.76%, then +5% -> deposit is not counted as return
    assert twr.iloc[-1] == pytest.approx(1.10 * (220 / 210) * 1.05 - 1)


def test_period_returns():
    s = pd.Series(np.linspace(100, 120, 400), index=pd.bdate_range("2025-01-01", periods=400))
    pr_ = perf.period_returns(s)
    assert pr_["Since start"] == pytest.approx(0.2)
    assert pr_["1M"] > 0


def test_benchmarks_and_comparison(portfolio, ds):
    out = perf.update_benchmarks(portfolio, ds, start=date.today() - timedelta(days=400))
    assert all("bars" in x for x in out.values())
    v = value_portfolio(portfolio, ds)
    tbl = perf.benchmark_comparison(portfolio, ds, v)
    assert "S&P 500" in tbl.index and "1Y" in tbl.columns
    assert any("hypothetical" in i for i in tbl.index)  # no snapshot history yet -> labelled backtest


def test_hypothetical_trades_never_in_portfolio_value(portfolio, ds):
    before = value_portfolio(portfolio, ds).total_base
    portfolio.add(m.HypotheticalTrade(ticker="GOOGL", strategy="swing", entry_date=date(2026, 1, 5),
                                      entry_price=100, shares=1000, currency="USD", status="CLOSED",
                                      exit_date=date(2026, 2, 1), exit_price=200, initial_stop=90, stop=90))
    portfolio.flush()
    after = value_portfolio(portfolio, ds)
    assert after.total_base == pytest.approx(before)
    assert after.realised_pl_base is None
