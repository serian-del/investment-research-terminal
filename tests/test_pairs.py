"""Statistical arbitrage: the statistics, scanning and the page."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from invterm.research import pairs as P


def _pair(seed=1, n=500, phi=0.9, coint=True):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2024-12-01", periods=n)
    lx = np.cumsum(rng.normal(0, 0.01, n)) + 4
    s = np.zeros(n)
    for i in range(1, n):
        s[i] = phi * s[i - 1] + rng.normal(0, 0.01)
    ly = 1.3 * lx + 0.2 + s if coint else np.cumsum(rng.normal(0, 0.01, n)) + 4
    return pd.Series(np.exp(ly), idx), pd.Series(np.exp(lx), idx)


def test_critical_values_match_mackinnon():
    c = P.coint_critical(500)  # statsmodels.coint gives -3.919 / -3.348 / -3.053 for 500 obs
    assert round(c["1%"], 3) == -3.918 and round(c["5%"], 3) == -3.348 and round(c["10%"], 3) == -3.053


def test_detects_cointegrated_pair_and_half_life():
    py, px = _pair()
    r = P.analyse_pair(py, px, "Y", "X")
    assert r.level == "1%" and r.stable
    assert r.beta == pytest.approx(1.3, abs=0.05)
    assert r.half_life == pytest.approx(-np.log(2) / np.log(0.9), abs=2)  # ~6.6 days
    assert r.z is not None and r.signal in ("—", "WATCH", "Y RICH", "Y CHEAP", "BROKEN?")


def test_rejects_unrelated_random_walks():
    passed = 0
    for seed in range(20):
        py, px = _pair(seed, coint=False)
        r = P.best_direction(py, px, "Y", "X", "test")
        passed += r.level in ("1%", "5%") and r.stable
    assert passed <= 2  # stability check keeps false positives rare


def test_describe_signals():
    assert P.describe("A", "B", 2.4, 1.0)[0] == "A RICH"
    assert P.describe("A", "B", -2.1, 1.0)[0] == "A CHEAP"
    assert P.describe("A", "B", 4.0, 1.0)[0] == "BROKEN?"
    assert P.describe("A", "B", 0.3, 1.0)[0] == "—"


def test_backtest_out_of_sample():
    py, px = _pair(3)
    bt = P.backtest(np.log(py), np.log(px))
    assert bt["n"] >= 1 and bt["test_from"] > py.index[0].date()
    assert all(t["exit"] in ("converged", "stop", "time", "open") for t in bt["trades"])


def test_short_history_is_handled():
    py, px = _pair(n=60)
    r = P.analyse_pair(py, px, "Y", "X")
    assert r.level is None and "history" in r.note and not r.opportunity


def test_scan_stores_results_and_alerts(session, ds, monkeypatch):
    monkeypatch.setattr(P, "groups", lambda s=None: {"Test": ["AAPL", "MSFT", "GOOGL"]})
    res = P.scan(session, ds)
    assert res["tested"] == 3 and P.last_scan(session)["tested"] == 3
    df = P.scan_frame(res)
    assert {"y", "x", "z", "strength", "opportunity"} <= set(df.columns)
    res["pairs"][0].update(opportunity=True, z=2.5, half_life=8.0, signal="AAPL RICH")
    assert P.alert_new_opportunities(session, res) == 1
    assert P.alert_new_opportunities(session, res) == 0  # once a day
