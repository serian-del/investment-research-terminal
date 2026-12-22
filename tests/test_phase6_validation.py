"""Phase 6: the backtester is free of look-ahead and survivorship shortcuts, charges
costs, respects the risk rules, and walk-forward never peeks at test data."""
from __future__ import annotations

import time
from datetime import date

import numpy as np
import pandas as pd
import pytest

from invterm.backtest.engine import (ZERO_COSTS, CostModel, RiskParams, SwingParams, run_backtest, signals,
                                     walk_forward)

START, END = date(2022, 1, 3), date(2025, 12, 31)


def make_df(close: np.ndarray, start="2020-01-01", seed=0, vol_spikes=True) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(start, periods=len(close))
    c = pd.Series(close, index=idx)
    o = c.shift(1).fillna(c.iloc[0]) * (1 + rng.normal(0, 0.002, len(c)))
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.006, len(c))))
    lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.006, len(c))))
    v = rng.integers(800_000, 1_200_000, len(c)).astype(float)
    if vol_spikes:
        v[rng.random(len(c)) < 0.08] *= 2.5
    return pd.DataFrame({"open": o, "high": h, "low": lo, "close": c, "volume": v}, index=idx)


def universe(n=6, years=6, seed=1) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    out = {}
    for i in range(n):
        drift = rng.normal(0.0004, 0.0004)
        r = rng.normal(drift, 0.017, 252 * years)
        out[f"T{i}"] = make_df(100 * np.exp(np.cumsum(r)), seed=seed + i)
    return out


@pytest.fixture(scope="module")
def prices():
    return universe()


def test_signals_are_causal(prices):
    df = prices["T0"]
    full = signals(df, SwingParams())
    cut = 900
    part = signals(df.iloc[:cut], SwingParams())
    pd.testing.assert_frame_equal(full.iloc[:cut], part)


def test_no_lookahead_future_changes_do_not_alter_past(prices):
    base = run_backtest(prices, START, END)
    assert base.stats["trades"] > 10
    T = pd.Timestamp("2024-06-03")
    bent = {}
    rng = np.random.default_rng(99)
    for t, df in prices.items():
        d = df.copy()
        mask = d.index >= T
        shock = np.exp(np.cumsum(rng.normal(0, 0.05, mask.sum())))
        for c in ("open", "high", "low", "close"):
            d.loc[mask, c] = d.loc[mask, c] * shock
        bent[t] = d
    alt = run_backtest(bent, START, END)
    before = lambda r: r.trades[pd.to_datetime(r.trades["exit_date"]) < T].reset_index(drop=True)  # noqa: E731
    pd.testing.assert_frame_equal(before(base), before(alt))
    pd.testing.assert_series_equal(base.equity[base.equity.index < T], alt.equity[alt.equity.index < T])


def test_entries_fill_at_next_open_after_signal(prices):
    cm = CostModel()
    res = run_backtest(prices, START, END, costs=cm)
    for _, tr in res.trades.iterrows():
        df = prices[tr["ticker"]]
        ts = pd.Timestamp(tr["entry_date"])
        prev = df.index[df.index.get_loc(ts) - 1]
        assert signals(df[df.index <= pd.Timestamp(END)], SwingParams()).at[prev, "signal"]
        assert tr["entry"] == pytest.approx(cm.fill_price(df.at[ts, "open"], "buy"), rel=1e-6)


def test_costs_reduce_returns(prices):
    free = run_backtest(prices, START, END, costs=ZERO_COSTS)
    paid = run_backtest(prices, START, END, costs=CostModel(commission_fixed=1.0, commission_pct=0.001))
    assert paid.stats["costs_paid"] > 0 and free.stats["costs_paid"] == pytest.approx(0, abs=1e-6)
    assert paid.stats["total_return_pct"] < free.stats["total_return_pct"]


def test_uk_stamp_duty_and_fx_fee():
    cm = CostModel(commission_fixed=0, commission_pct=0, fx_fee_pct=0.0025, uk_stamp_duty_pct=0.005)
    assert cm.order_costs(1000, "buy", foreign=False, uk_share=True) == pytest.approx(5)
    assert cm.order_costs(1000, "sell", foreign=False, uk_share=True) == pytest.approx(0)
    assert cm.order_costs(1000, "buy", foreign=True, uk_share=False) == pytest.approx(2.5)


def test_risk_rules_respected(prices):
    rk = RiskParams(risk_pct=1.0, max_position_pct=15.0, max_open=4)
    res = run_backtest(prices, START, END, risk=rk, costs=ZERO_COSTS)
    eq = res.equity
    for _, tr in res.trades.iterrows():
        prior = eq[eq.index < pd.Timestamp(tr["entry_date"])]
        e = prior.iloc[-1] if len(prior) else 10_000
        risk = (tr["entry"] - tr["initial_stop"]) * tr["shares"]
        assert risk <= e * 0.01 * 1.02
        assert tr["entry"] * tr["shares"] <= e * 0.15 * 1.02
    # never more than max_open positions at once
    days = pd.bdate_range(START, END)
    for d in days[::20]:
        n = ((pd.to_datetime(res.trades["entry_date"]) <= d) & (pd.to_datetime(res.trades["exit_date"]) > d)).sum()
        assert n <= rk.max_open
    assert (res.equity > 0).all()


def test_gap_through_stop_fills_at_open():
    # steady uptrend with volume breakout, then a gap far below any stop
    n = 400
    close = np.linspace(50, 120, n)
    close[-60:] *= 1.04  # breakout that holds
    df = make_df(close, vol_spikes=False)
    df.iloc[-60, df.columns.get_loc("volume")] *= 5
    g = -40
    for c in ("open", "high", "low", "close"):
        df.iloc[g:, df.columns.get_loc(c)] *= 0.6
    res = run_backtest({"UP": df}, df.index[250].date(), df.index[-1].date(), costs=ZERO_COSTS,
                       params=SwingParams(time_stop_days=500, target_r=50))
    gapped = res.trades[res.trades["exit_reason"] == "stop (gap)"]
    assert len(gapped) >= 1
    row = gapped.iloc[0]
    assert row["exit"] == pytest.approx(df.at[pd.Timestamp(row["exit_date"]), "open"])
    assert row["exit"] < row["initial_stop"]


def test_membership_prevents_survivorship(prices):
    none = run_backtest(prices, START, END)
    assert any("SURVIVORSHIP" in n for n in none.notes)
    mem = {"T0": (date(2020, 1, 1), date(2022, 12, 31)), "T1": (None, None)}
    res = run_backtest(prices, START, END, membership=mem)
    tickers = set(res.trades["ticker"]) if len(res.trades) else set()
    assert tickers <= {"T0", "T1"}
    t0 = res.trades[res.trades["ticker"] == "T0"]
    assert (pd.to_datetime(t0["entry_date"]) <= pd.Timestamp("2023-01-03")).all()
    assert not any("SURVIVORSHIP" in n for n in res.notes)


def test_walk_forward_never_sees_test_data(prices):
    grid = [SwingParams(breakout_lookback=lb, atr_stop_mult=2.0) for lb in (20, 55)]
    wf = walk_forward(prices, date(2021, 1, 4), END, train_days=365, test_days=182, grid=grid)
    assert len(wf.folds) >= 5
    for f in wf.folds:
        tr_end = pd.Timestamp(f["train"].split(" → ")[1])
        te_start = pd.Timestamp(f["test"].split(" → ")[0])
        assert te_start > tr_end
    # wreck the data inside the last test window: every earlier parameter choice must be unchanged
    last_test_start = pd.Timestamp(wf.folds[-1]["test"].split(" → ")[0])
    bent = {t: d.assign(close=np.where(d.index >= last_test_start, d["close"] * 3, d["close"])) for t, d in prices.items()}
    wf2 = walk_forward(bent, date(2021, 1, 4), END, train_days=365, test_days=182, grid=grid)
    assert [f["params"] for f in wf.folds[:-1]] == [f["params"] for f in wf2.folds[:-1]]
    assert wf.oos_equity.index.is_monotonic_increasing


def test_performance_20_tickers_5_years():
    big = universe(n=20, years=5, seed=7)
    t0 = time.perf_counter()
    res = run_backtest(big, date(2021, 1, 4), date(2024, 12, 31))
    elapsed = time.perf_counter() - t0
    assert res.stats["trades"] > 0
    assert elapsed < 60, f"backtest took {elapsed:.1f}s"


def test_run_and_store_keeps_simulation_out_of_trade_journal(session, ds):
    from invterm.backtest.service import recent_runs, run_and_store
    from invterm.db import models as m

    row, res, _ = run_and_store(session, ds, ["AAPL", "MSFT", "SAP.DE"], date(2025, 1, 6), date(2026, 11, 20), 10_000)
    assert row.id and recent_runs(session)[0].id == row.id
    assert res.notes[0].startswith("SAMPLE DATA")
    assert session.query(m.HypotheticalTrade).count() == 0 and session.query(m.ActualTrade).count() == 0
    assert any("SURVIVORSHIP" in n for n in row.notes)


def test_performance_page_backtest_runs(settings, engine):
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_string("from invterm.app.pages import performance as p\np.render()", default_timeout=120)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    at.text_area[0].set_value("AAPL, MSFT, GOOGL")
    btn = [b for b in at.button if b.label == "Run backtest"][0]
    btn.click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("Simulated trades" in x.value for x in at.markdown)
    assert at.session_state["bt_run"]
