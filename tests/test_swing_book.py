"""Swing book: pot, setups that match the backtest's rules, held plan, live checks, sweep."""
from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from invterm.backtest.engine import signals
from invterm.db import models as m
from invterm.swing import book as B
from invterm.trades.service import close_trade, open_trade


def _val(rows, cash=0.0):
    df = pd.DataFrame(rows, columns=["ticker", "value_base"])
    total = float(df["value_base"].sum()) + cash
    return SimpleNamespace(holdings=df, cash_base=cash, total_base=total)


def _bars(n=300, seed=3, breakout=True):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(end=date.today(), periods=n)
    c = 100 * np.exp(np.cumsum(rng.normal(0.001, 0.008, n)))
    vol = np.full(n, 1e6)
    if breakout:
        c[-1] = c[:-1].max() * 1.03
        vol[-1] = 3e6
    df = pd.DataFrame({"open": c * 0.998, "high": c * 1.006, "low": c * 0.994, "close": c, "volume": vol}, index=idx)
    return df


def test_defaults_and_update(session):
    bk = B.get_book(session)
    assert bk["pot_pct"] == 25 and bk["risk_per_trade_pct"] == 2 and bk["max_open"] == 4 and bk["swing_tickers"] == ["GOOGL"]
    bk = B.update_book(session, pot_pct="40", swing_tickers="googl, amd", costs={"commission_pct": 0.1})
    assert bk["pot_pct"] == 40 and bk["swing_tickers"] == ["GOOGL", "AMD"]
    assert bk["costs"]["commission_pct"] == 0.1 and bk["costs"]["fx_fee_pct"] == 0.25
    with pytest.raises(ValueError):
        B.update_book(session, risk_per_trade_pct=50)
    with pytest.raises(ValueError):
        B.update_book(session, nonsense=1)


def test_pot_spans_accounts_and_counts_cash(session):
    bk = B.update_book(session, pot_pct=50)
    pot = B.pot_status(session, _val([("GOOGL", 1400.0), ("CSP1.L", 900.0), ("VWRP.L", 1000.0)], cash=1000.0), bk)
    assert pot.total_portfolio == 4300 and pot.pot_size == 2150
    assert pot.in_positions == 1400 and pot.free == 750  # the pot's room, not all the cash
    assert pot.risk_per_trade == 43.0 and pot.open_count == 1 and pot.slots == 3


def test_pot_without_cash_says_so(session):
    pot = B.pot_status(session, _val([("GOOGL", 1400.0), ("CSP1.L", 2800.0)]), B.update_book(session, pot_pct=50))
    assert pot.free == 0 and any("No cash" in n for n in pot.notes)


def test_default_quarter_pot_is_full_while_one_holding_is_bigger(session):
    pot = B.pot_status(session, _val([("GOOGL", 1500.0), ("CSP1.L", 900.0), ("VWRP.L", 1000.0), ("HSPX.L", 600.0)], cash=0.0))
    assert pot.pot_size == pytest.approx(1000) and pot.risk_per_trade == pytest.approx(20)
    assert pot.free == 0 and any("above the pot size" in n for n in pot.notes)
    pot = B.pot_status(session, _val([("GOOGL", 1500.0), ("CSP1.L", 900.0), ("VWRP.L", 1000.0)], cash=600.0))
    assert pot.free == 0   # HSPX cash does not become swing money while GOOGL already fills the pot


def test_size_respects_risk_cap_and_cash(session):
    bk = B.update_book(session, pot_pct=50)
    pot = B.pot_status(session, _val([("CSP1.L", 1000.0)], cash=1000.0), bk)   # pot 1000, risk 20, cap 400
    z = B.size_for_pot(100, 95, 1.0, pot, bk)
    assert z["binding"] == "risk budget" and z["shares"] == 4 and z["risk_gbp"] == 20
    z = B.size_for_pot(100, 99, 1.0, pot, bk)
    assert z["binding"] == "position cap" and z["cost_gbp"] == 400 and z["risk_gbp"] < 20
    assert B.size_for_pot(100, 101, 1.0, pot, bk)["shares"] == 0


def test_setup_uses_the_backtests_own_signal_and_levels(session):
    bk = B.get_book(session)
    df = _bars()
    plan = B.setup_from_bars("TEST", df, bk)
    sg = signals(df, B.swing_params(bk)).iloc[-1]
    assert bool(sg["signal"]) and plan is not None
    assert plan["stop"] == pytest.approx(df["close"].iloc[-1] - 2.0 * sg["atr"], abs=1e-3)
    assert plan["target"] == pytest.approx(plan["entry"] + 2.5 * (plan["entry"] - plan["stop"]), abs=1e-3)


def test_setup_has_no_lookahead(session):
    """A plan made on day t is the same whether or not later bars exist."""
    bk = B.get_book(session)
    df = _bars()
    longer = pd.concat([df, df.iloc[-5:].set_axis(pd.bdate_range(df.index[-1] + timedelta(days=1), periods=5)) * 1.2])
    sg_a = signals(df, B.swing_params(bk)).iloc[-1]
    sg_b = signals(longer, B.swing_params(bk)).loc[df.index[-1]]
    assert sg_a["signal"] == sg_b["signal"] and sg_a["atr"] == pytest.approx(sg_b["atr"])


def test_costs_model_and_round_trip(session):
    bk = B.get_book(session)
    cm = B.cost_model(bk)
    assert cm.commission_pct == 0.0025 and cm.fx_fee_pct == 0.0025
    assert B.round_trip_cost_pct(bk, foreign=True) == pytest.approx(0.5 + 0.2 + 0.5)
    assert B.round_trip_cost_pct(bk, foreign=False, uk_share=True) == pytest.approx(0.5 + 0.2 + 0.5)


def test_scan_held_plan_adopt_and_checks(session, ds):
    from invterm.portfolio.service import add_or_update_holding
    from invterm.portfolio.valuation import value_portfolio

    add_or_update_holding(session, "GOOGL", 5.0, "USD", avg_price=120.0, account="General Investment")
    v = value_portfolio(session, ds)
    bk = B.get_book(session)
    p = B.held_plan(session, ds, "GOOGL", bk, v)
    assert p["stop"] < p["price"] < p["target_1"] < p["target_2"]
    assert p["stop"] >= p["price"] * 0.85 - 0.01 and p["breakeven"] == 120.0 and len(p["steps"]) >= 4
    t = B.adopt_holding(session, ds, "GOOGL", bk)
    assert t.strategy == "swing" and t.stop == p["stop"] and t.target == p["target_1"]
    assert B.pot_status(session, v, bk).open_count == 1
    assert B.check_open(session, ds, bk) == [] or all(c.kind in B.CHECK_KINDS for c in B.check_open(session, ds, bk))
    t.stop = p["price"] * 1.5          # price now below the stop
    t.target = p["price"] * 0.5        # and above the target
    kinds = {c.kind for c in B.check_open(session, ds, bk)}
    assert {"swing_stop_hit", "swing_target"} <= kinds
    df = B.scan_setups(session, ds, bk, B.pot_status(session, v, bk), tickers=["GOOGL", "AAPL", "MSFT"])
    got, meta = B.latest_setups(session)
    assert meta["checked"] == 3 and len(got) == len(df)


def test_price_rule_alert_fires_in_the_live_check(session, ds):
    from invterm.alerts.engine import add_price_rule

    px = ds.get_quote("AAPL").price
    add_price_rule(session, "AAPL", px * 0.9, "above", "green: sell")
    add_price_rule(session, "AAPL", px * 2, "above")
    hits = [c for c in B.check_open(session, ds) if c.kind == "price_above"]
    assert len(hits) == 1 and "green: sell" in hits[0].message and hits[0].severity == "critical"


def test_sweep_nets_losses_and_tracks_what_was_moved(session):
    bk = B.update_book(session, sweep_start="2020-01-01")
    d0 = date.today() - timedelta(days=10)
    for tick, entry, exit_ in (("AAA", 100, 120), ("BBB", 100, 90), ("CCC", 50, 65)):
        t = open_trade(session, "actual", tick, "swing", d0, entry, 10, "GBP", stop=entry * 0.9, entry_fx_to_base=1.0)
        close_trade(session, t, date.today(), exit_, "test", exit_fx_to_base=1.0)
    lt = open_trade(session, "actual", "LLL", "long_term", d0, 100, 10, "GBP", entry_fx_to_base=1.0)
    close_trade(session, lt, date.today(), 200, "test", exit_fx_to_base=1.0)   # not a swing trade: ignored
    sw = B.sweep_status(session, bk)
    assert sw["realised_gbp"] == 250 and sw["earmarked_gbp"] == 125 and sw["due_gbp"] == 125
    B.record_sweep(session, 100, "VWRP")
    assert B.sweep_status(session, bk)["due_gbp"] == 25
    st = B.journal_stats(session)
    assert st["n_closed"] == 3 and st["win_rate"] == pytest.approx(66.7) and st["net_pl_gbp"] == 250


def test_nothing_due_while_the_book_is_down(session):
    B.update_book(session, sweep_start="2020-01-01")
    t = open_trade(session, "actual", "AAA", "swing", date.today(), 100, 10, "GBP", stop=90, entry_fx_to_base=1.0)
    close_trade(session, t, date.today(), 90, "stop", exit_fx_to_base=1.0)
    sw = B.sweep_status(session)
    assert sw["realised_gbp"] == -100 and sw["due_gbp"] == 0


def test_trailing_stop_only_rises(session):
    bk = B.get_book(session)
    df = _bars(breakout=False)
    entry_day = df.index[-30].date()
    entry = float(df["close"].iloc[-30])
    t = open_trade(session, "actual", "TTT", "swing", entry_day, entry, 1, "GBP", stop=entry * 0.97)
    df.iloc[-10:, df.columns.get_loc("close")] = entry * 1.2
    new = B.trail_stop_for(t, df, bk)
    assert new is not None and new > t.stop
    t.stop = entry * 1.19
    assert B.trail_stop_for(t, df, bk) is None


def test_backtest_runs_with_book_settings_and_stores(session, ds):
    r = B.run_book_backtest(session, ds, years=2, tickers=["AAPL", "MSFT", "GOOGL", "SHEL.L"])
    assert r["tickers"] >= 3 and "trades" in r["stats"] and set(r["halves"]) == {"first half", "second half"}
    assert any("SAMPLE DATA" in n or "Survivorship" in n for n in r["notes"])
    assert B.latest_backtest(session)["start"] == r["start"]
    assert isinstance(B.expectation_line(r), str)
    run = session.query(m.BacktestRun).order_by(m.BacktestRun.id.desc()).first()
    assert run.kind == "swing_book"


def test_setups_message_has_levels_and_disclaimer(session):
    df = pd.DataFrame([{"ticker": "AAA", "setup": "breakout", "entry": 10.0, "stop": 9.0, "target": 12.5,
                        "already_in_book": False, "earnings": None, "size_cost_gbp": 200.0, "size_risk_gbp": 20.0}])
    msg = B.setups_message(df, None, None)
    assert "stop 9.00" in msg.detail and "Nothing was traded" in msg.detail and msg.priority == 4
    assert B.setups_message(df.assign(already_in_book=True), None, None) is None


def test_expectation_line_says_when_the_rules_lost():
    bt = {"start": "2023-12-05", "end": "2026-12-05", "stats": {"trades": 200, "win_rate_pct": 44.0, "expectancy_r": 0.1,
                                                              "cagr_pct": -12.0, "max_drawdown_pct": -40.0,
                                                              "total_return_pct": -33.0, "benchmark_return_pct": 60.0}}
    line = B.expectation_line(bt)
    assert "lost money after costs" in line and "44% winners" in line
    assert "unknown" in B.expectation_line(None)
