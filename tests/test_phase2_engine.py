"""Phase 2: technicals, fundamentals, valuation, scoring, levels, screening."""
from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from invterm.analysis import fundamentals as fa
from invterm.analysis import technicals as ta
from invterm.analysis import valuation as va
from invterm.db import models as m
from invterm.providers.base import Fundamentals, Provenance, Reliability, utcnow
from invterm.research import screener as sc
from invterm.research.analyzer import analyze
from invterm.research.levels import long_term_levels, swing_levels
from invterm.scoring import engine as se


def bars(close, vol=None, spread=0.01):
    close = np.asarray(close, dtype=float)
    idx = pd.bdate_range("2022-01-03", periods=len(close))
    return pd.DataFrame({"open": close, "high": close * (1 + spread), "low": close * (1 - spread), "close": close,
                         "adj_close": close, "volume": vol if vol is not None else np.full(len(close), 1e6)},
                        index=idx)


# ----------------------------------------------------------------------------- technicals
def test_sma_ema_exact():
    s = pd.Series([1, 2, 3, 4, 5], dtype=float)
    assert ta.sma(s, 3).tolist()[2:] == [2.0, 3.0, 4.0]
    e = ta.ema(s, 3)
    assert e.iloc[-1] == pytest.approx(s.ewm(span=3, adjust=False).mean().iloc[-1])


def test_rsi_bounds_and_extremes():
    up = pd.Series(np.arange(1, 60, dtype=float))
    assert ta.rsi(up).iloc[-1] == pytest.approx(100.0)
    down = pd.Series(np.arange(60, 1, -1, dtype=float))
    assert ta.rsi(down).iloc[-1] == pytest.approx(0.0, abs=1e-9)
    rnd = pd.Series(100 + np.random.default_rng(1).normal(0, 1, 300).cumsum())
    r = ta.rsi(rnd).dropna()
    assert r.between(0, 100).all()


def test_rsi_matches_wilder_reference():
    # Wilder's classic 14-day example (New Concepts in Technical Trading Systems, 1978)
    closes = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28,
              46.28, 46.00, 46.03, 46.41, 46.22, 45.64]
    r = ta.rsi(pd.Series(closes), 14)
    assert r.iloc[14] == pytest.approx(70.53, abs=0.1)


def test_macd_definition():
    c = pd.Series(100 + np.random.default_rng(2).normal(0, 1, 200).cumsum())
    md = ta.macd(c)
    assert md["macd"].iloc[-1] == pytest.approx(ta.ema(c, 12).iloc[-1] - ta.ema(c, 26).iloc[-1])
    assert md["hist"].iloc[-1] == pytest.approx(md["macd"].iloc[-1] - md["signal"].iloc[-1])


def test_bollinger_and_atr():
    df = bars(np.full(60, 100.0), spread=0.02)
    bb = ta.bollinger(df["close"])
    assert bb["upper"].iloc[-1] == pytest.approx(100.0) and bb["lower"].iloc[-1] == pytest.approx(100.0)
    assert ta.atr(df).iloc[-1] == pytest.approx(4.0, rel=1e-3)  # high-low = 102-98


def test_indicators_have_no_lookahead():
    rng = np.random.default_rng(3)
    df = bars(100 + rng.normal(0, 1, 400).cumsum() + 200)
    cut = 300
    for fn in (lambda d: ta.rsi(d["close"]), lambda d: ta.macd(d["close"])["hist"], lambda d: ta.atr(d),
               lambda d: ta.sma(d["close"], 50), lambda d: ta.rolling_vwap(d), lambda d: ta.adx(d)):
        full = fn(df).iloc[:cut]
        part = fn(df.iloc[:cut])
        pd.testing.assert_series_equal(full, part, check_names=False)


def test_trend_breakout_and_patterns():
    up = np.linspace(50, 150, 300)
    up[-1] = up[-2] * 1.04
    vol = np.full(300, 1e6)
    vol[-1] = 3e6
    snap = ta.analyse("X", bars(up, vol))
    assert snap.trend == "uptrend"
    assert snap.signals["breakout"] and snap.signals["breakout_volume_confirmed"] and snap.signals["unusual_volume"]
    down = ta.analyse("Y", bars(np.linspace(150, 50, 300)))
    assert down.trend == "downtrend" and down.signals["oversold"]


def test_candlestick_engulfing():
    df = bars([10, 10, 10])
    df.iloc[-2, df.columns.get_loc("open")] = 10.5
    df.iloc[-2, df.columns.get_loc("close")] = 10.0
    df.iloc[-1, df.columns.get_loc("open")] = 9.9
    df.iloc[-1, df.columns.get_loc("close")] = 10.8
    df["high"] = df[["open", "close"]].max(axis=1) + 0.05
    df["low"] = df[["open", "close"]].min(axis=1) - 0.05
    assert "bullish_engulfing" in ta.candlestick_patterns(df)


def test_short_history_flagged():
    snap = ta.analyse("Z", bars(np.linspace(10, 11, 40)))
    assert snap.limitations and "unreliable" in snap.limitations[0]


def test_support_resistance_and_fib():
    x = np.concatenate([np.linspace(100, 120, 40), np.linspace(120, 100, 40)] * 4)
    df = bars(x)
    lv = ta.support_resistance(df)
    fib = ta.fibonacci_levels(df)
    assert lv["resistance"] or lv["support"]
    assert fib["swing_low"] < fib["levels"]["0.500"] < fib["swing_high"]


# ----------------------------------------------------------------------------- fundamentals
def _fund(annual, profile=None, metrics=None):
    return Fundamentals("T", {"sector": "Industrials", "shares_outstanding": 100.0, **(profile or {})},
                        metrics or {}, annual, {}, Provenance("test", utcnow(), Reliability.OFFICIAL))


def test_fundamentals_align_periods_and_drop_stale_tags():
    annual = {
        "revenue": [("2025-12-31", 200.0), ("2024-12-31", 180.0), ("2023-12-31", 150.0), ("2022-12-31", 120.0)],
        # operating income tag stopped being filed after 2021: must NOT be paired with 2025 revenue
        "operating_income": [("2021-12-31", 90.0), ("2020-12-31", 80.0)],
        "net_income": [("2025-12-31", 20.0), ("2024-12-31", 18.0)],
    }
    fm = fa.compute(_fund(annual), price=10.0)
    assert fm.values["operating_margin"] is None
    assert fm.values["net_margin"] == pytest.approx(0.10)
    assert fm.values["revenue_cagr_3y"] == pytest.approx((200 / 120) ** (1 / 3) - 1)


def test_sector_profiles():
    assert fa.sector_profile("Financial Services", "Banks - Diversified").key == "bank"
    assert fa.sector_profile("Financial Services", "Insurance - Life").key == "insurance"
    assert fa.sector_profile("Real Estate", "REIT - Retail").key == "reit"
    assert fa.sector_profile("Technology", "Software").key == "technology"
    assert fa.sector_profile(None, None).key == "default"


def test_reporting_currency_conversion():
    annual = {"revenue": [("2025-12-31", 1000.0)], "net_income": [("2025-12-31", 100.0)],
              "diluted_eps": [("2025-12-31", 1.0)], "free_cash_flow": [("2025-12-31", 80.0)]}
    # reports in USD, trades in GBP at 0.8 GBP per USD; price 16 GBP -> EPS 0.8 GBP -> P/E 20
    fm = fa.compute(_fund(annual), price=16.0, fx_report_to_trade=0.8)
    assert fm.values["trailing_pe"] == pytest.approx(20.0)
    # market cap 1600 GBP = 2000 USD; FCF yield = 80/2000
    assert fm.values["fcf_yield"] == pytest.approx(0.04)


# ----------------------------------------------------------------------------- valuation
def _fm_for_dcf(growth=0.05, sector="Industrials"):
    yrs = ["2025-12-31", "2024-12-31", "2023-12-31", "2022-12-31"]
    rev = [100 * (1 + growth) ** (3 - i) for i in range(4)]
    annual = {"revenue": list(zip(yrs, rev)), "free_cash_flow": [(y, r * 0.1) for y, r in zip(yrs, rev)],
              "net_income": [(y, r * 0.1) for y, r in zip(yrs, rev)], "total_debt": [(yrs[0], 20.0)],
              "cash": [(yrs[0], 10.0)], "total_equity": [(yrs[0], 100.0), (yrs[1], 95.0)]}
    return fa.compute(_fund(annual, {"sector": sector}), price=1.0)


def test_dcf_monotonic_and_documented():
    fm = _fm_for_dcf()
    lo = va.dcf(fm, 100.0, "USD", growth=0.02)
    hi = va.dcf(fm, 100.0, "USD", growth=0.10)
    assert hi.value_per_share > lo.value_per_share > 0
    cheap = va.dcf(fm, 100.0, "USD", growth=0.05, discount=0.08)
    dear = va.dcf(fm, 100.0, "USD", growth=0.05, discount=0.12)
    assert cheap.value_per_share > dear.value_per_share
    for k in ("discount_rate", "stage1_growth", "terminal_growth", "base_fcf", "net_debt"):
        assert k in hi.assumptions


def test_dcf_refuses_negative_fcf_and_banks():
    annual = {"revenue": [("2025-12-31", 100.0)], "free_cash_flow": [("2025-12-31", -5.0)]}
    assert va.dcf(fa.compute(_fund(annual), 1.0), 100.0, "USD").value_per_share is None
    bank = _fm_for_dcf(sector="Financial Services")
    bank.profile = fa.PROFILES["bank"]
    r = va.dcf(bank, 100.0, "USD")
    assert not r.applicable and r.value_per_share is None


def test_valuation_summary_label_and_disclaimer():
    fm = _fm_for_dcf(0.08)
    fair = va.summarise(fm, 1.0, "USD", "USD", 100.0).fair_value
    s = va.summarise(fm, fair / 1.5, "USD", "USD", 100.0)
    assert s.upside == pytest.approx(0.5) and s.label.startswith("undervalued")
    assert "not a verified market value" in s.disclaimer.lower()
    wild = va.summarise(fm, fair / 5, "USD", "USD", 100.0)
    assert wild.upside is None and "implausible" in wild.label


def test_comparables_need_five_peers():
    fm = _fm_for_dcf()
    fm.values["trailing_pe"] = 10.0
    fm.values["ev_to_ebitda"] = 8.0
    assert va.comparables(fm, 10.0, [{"trailing_pe": 20}] * 4).value_per_share is None
    r = va.comparables(fm, 10.0, [{"trailing_pe": 20.0, "ev_to_ebitda": 8.0}] * 6)
    assert r.value_per_share == pytest.approx(15.0)  # median of implied 20 and 10


# ----------------------------------------------------------------------------- scoring
def test_missing_data_never_raises_score():
    fm = _fm_for_dcf(0.10)
    full = se.score_long_term(fm, va.summarise(fm, 0.5, "USD", "USD", 100.0), unofficial=False)
    sparse_fm = fa.compute(_fund({"revenue": [("2025-12-31", 100.0)]}), price=1.0)
    sparse = se.score_long_term(sparse_fm, None, unofficial=False)
    assert sparse.total < full.total
    assert sparse.confidence == "low"
    assert any("insufficient" in w for w in sparse.weaknesses)


def test_irrelevant_category_weight_redistributed():
    fm = _fm_for_dcf()
    assert not fm.values["pays_dividend"]
    res = se.score_long_term(fm, None)
    assert res.weights_used["dividend_quality"] == 0
    assert sum(res.weights_used.values()) == pytest.approx(100)
    assert any("dividend quality not relevant" in a for a in res.weight_adjustments)


def test_custom_weights_rescaled():
    fm = _fm_for_dcf()
    w = {k: 10 for k in se.LONG_TERM_WEIGHTS}
    res = se.score_long_term(fm, None, weights=w)
    assert sum(res.weights_used.values()) == pytest.approx(100)
    assert any("rescaled" in a for a in res.weight_adjustments)


def test_labels_thresholds():
    assert se.label_for(90) == "STRONG BUY" and se.label_for(70) == "BUY" and se.label_for(69.9) == "HOLD"
    assert se.label_for(30) == "REDUCE" and se.label_for(10) == "SELL"


def test_low_confidence_caps_buy_label():
    fm = _fm_for_dcf(0.10)
    res = se.score_long_term(fm, None)
    res.total, res.label, res.confidence = 88.0, "STRONG BUY", "low"
    se.cap_by_confidence(res)
    assert res.label == "HOLD" and any("capped" in n for n in res.data_notes)


def test_unofficial_data_caps_confidence():
    fm = _fm_for_dcf(0.10)
    val = va.summarise(fm, 0.5, "USD", "USD", 100.0)
    assert se.score_long_term(fm, val, unofficial=True).confidence != "high"


def test_swing_score_prefers_uptrend_to_downtrend():
    up = np.linspace(50, 150, 300) * (1 + 0.01 * np.sin(np.arange(300) / 3))
    s_up = ta.analyse("U", bars(up))
    s_dn = ta.analyse("D", bars(up[::-1]))
    r_up = se.score_swing(s_up, swing_levels(s_up))
    r_dn = se.score_swing(s_dn, swing_levels(s_dn))
    assert r_up.total > r_dn.total
    assert r_up.categories["trend_strength"].score > r_dn.categories["trend_strength"].score


# ----------------------------------------------------------------------------- levels
def test_swing_levels_consistent():
    x = np.linspace(50, 150, 300) * (1 + 0.02 * np.sin(np.arange(300) / 4))
    snap = ta.analyse("L", bars(x))
    lv = swing_levels(snap)
    assert lv["stop"] < lv["entry_low"] <= lv["ideal_entry"] <= lv["entry_high"] + 1e-9 < lv["target"]
    assert lv["risk_reward"] == pytest.approx((lv["target"] - lv["ideal_entry"]) / (lv["ideal_entry"] - lv["stop"]),
                                              rel=1e-2)
    assert lv["risk_pct"] <= 0.15 + 1e-9
    assert any("never moved down" in r for r in lv["exit_rules"])


def test_long_term_levels_use_margin_of_safety():
    fm = _fm_for_dcf(0.08)
    fair = va.summarise(fm, 1.0, "USD", "USD", 100.0).fair_value
    val = va.summarise(fm, fair * 0.9, "USD", "USD", 100.0)
    lv = long_term_levels(None, val, fair * 0.9)
    assert lv["ideal_entry"] <= val.fair_value * 0.8 + 1e-3
    assert "not an automatic sell" in lv["stop_kind"]


# ----------------------------------------------------------------------------- analyzer & screener
def test_analyze_persists_append_only(session, ds):
    a1 = analyze(session, ds, "MSFT")
    a2 = analyze(session, ds, "MSFT")
    assert a1.lt_score and a1.swing_score
    assert session.query(m.StockScore).filter_by(ticker="MSFT").count() == 4
    assert session.query(m.Recommendation).filter_by(ticker="MSFT").count() == 4
    assert a1.lt_score.confidence == "low"  # sample data always low confidence
    assert session.get(m.Security, "MSFT").key_metrics


def test_screen_excludes_and_filters(session, ds):
    res = sc.run_screen(session, ds, tickers=["AAPL", "MSFT", "SAP.DE", "VOD.L", "NOTREAL", "ASML.AS"])
    assert "NOTREAL" in [e["ticker"] for e in res.excluded] or any("NOTREAL" in e for e in res.errors)
    assert set(res.rows["ticker"]) <= {"AAPL", "MSFT", "SAP.DE", "VOD.L", "ASML.AS"}
    f = sc.apply_filters(res.rows, sc.ScreenFilters(regions=["EU"]))
    assert set(f["region"]) <= {"EU"}
    f2 = sc.apply_filters(res.rows, sc.ScreenFilters(min_lt_score=101))
    assert f2.empty
    tbl = sc.latest_screen_table(session)
    assert {"lt_score", "swing_score"} <= set(tbl.columns)


def test_penny_and_illiquid_exclusion(session, ds):
    a = analyze(session, ds, "AAPL", persist=False)
    a.price = 0.5
    a.currency = "USD"
    a.fm.values["market_cap"] = 5e7
    assert "penny" in sc.exclusion_reason(a, {"min_price": 1.0}, ds)
    a.fm.values["market_cap"] = 2e10  # large company trading below 1.00 is not a penny stock
    assert "penny" not in (sc.exclusion_reason(a, {"min_price": 1.0}, ds) or "")


def test_seed_universe_loads(session):
    n = sc.load_seed_universe(session)
    assert n > 250
    assert session.get(m.Security, "VOD.L").in_universe
