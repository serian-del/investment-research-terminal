"""Event-driven backtester for the swing rules.

Guarantees, and how each is enforced:
* No look-ahead. Signals are computed from bars up to and including day t and
  filled at the OPEN of day t+1. Every indicator is causal (rolling windows,
  Wilder smoothing) and tests perturb future bars to prove it.
* Survivorship bias is controlled by `membership`: {ticker: (first_day, last_day)}.
  A ticker can only be entered while it was a member. Tickers that were delisted
  can be included if their history is available. Without membership data the
  result is flagged: a universe of today's survivors flatters results.
* Costs: commission (fixed + %), half-spread, slippage, FX conversion fee for
  non-base-currency trades, and UK stamp duty on LSE share purchases.
* Risk rules match the live app: 1% of equity at risk per trade, 15% max per
  position, a cap on open positions, never more cash than is available (no
  leverage), stop fixed at entry and only raised by the trailing rule.
* Intraday ambiguity is resolved conservatively: if a bar touches both stop and
  target, the stop is assumed to have been hit first; gaps fill at the open.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from invterm.analysis.technicals import atr, rsi, sma
from invterm.providers.markets import exchange_for, is_fund, suffix_of

TRADING_DAYS = 252


@dataclass
class CostModel:
    commission_fixed: float = 0.0      # per order, base currency
    commission_pct: float = 0.0        # of order value
    half_spread_bps: float = 5.0       # paid on each side
    slippage_bps: float = 5.0          # paid on each side
    fx_fee_pct: float = 0.0025         # on orders not in the base currency
    uk_stamp_duty_pct: float = 0.005   # LSE share purchases (not ETFs)

    def fill_price(self, px: float, side: str) -> float:
        adj = (self.half_spread_bps + self.slippage_bps) / 10_000
        return px * (1 + adj) if side == "buy" else px * (1 - adj)

    def order_costs(self, value_base: float, side: str, foreign: bool, uk_share: bool) -> float:
        c = self.commission_fixed + value_base * self.commission_pct
        if foreign:
            c += value_base * self.fx_fee_pct
        if side == "buy" and uk_share:
            c += value_base * self.uk_stamp_duty_pct
        return c


ZERO_COSTS = CostModel(0, 0, 0, 0, 0, 0)


@dataclass
class SwingParams:
    breakout_lookback: int = 20
    volume_mult: float = 1.5
    pullback_rsi: float = 40.0
    atr_stop_mult: float = 2.0
    target_r: float = 2.5
    trail_after_r: float = 1.0
    trail_atr_mult: float = 2.0
    time_stop_days: int = 15
    use_breakout: bool = True
    use_pullback: bool = True


@dataclass
class RiskParams:
    risk_pct: float = 1.0
    max_position_pct: float = 15.0
    max_open: int = 6
    max_cash_per_trade_pct: float = 50.0


@dataclass
class BacktestResult:
    equity: pd.Series
    trades: pd.DataFrame
    stats: dict
    params: dict
    notes: list[str] = field(default_factory=list)
    benchmark: pd.Series | None = None


# ----------------------------------------------------------------------------- signals
def signals(df: pd.DataFrame, p: SwingParams) -> pd.DataFrame:
    """Causal per-bar indicators and entry signals (a signal on day t is acted on at t+1 open)."""
    c = df["close"]
    out = pd.DataFrame(index=df.index)
    out["sma50"], out["sma200"] = sma(c, 50), sma(c, 200)
    out["atr"] = atr(df, 14)
    out["rsi"] = rsi(c, 14)
    prior_high = df["high"].rolling(p.breakout_lookback).max().shift(1)   # excludes today
    vol_avg = df["volume"].rolling(20).mean().shift(1)
    uptrend = (c > out["sma50"]) & (out["sma50"] > out["sma200"])
    breakout = (c > prior_high) & (df["volume"] > p.volume_mult * vol_avg) if p.use_breakout else False
    rsi_prev = out["rsi"].shift(1)
    pullback = (rsi_prev < p.pullback_rsi) & (out["rsi"] >= p.pullback_rsi) & (c > out["sma200"]) \
        if p.use_pullback else False
    out["signal"] = (uptrend & breakout) | (pullback & (out["sma50"] > out["sma200"]))
    out["signal"] = out["signal"].fillna(False) & out["atr"].notna() & out["sma200"].notna()
    out["setup"] = np.where(uptrend & breakout if p.use_breakout else False, "breakout", "pullback")
    return out


# ----------------------------------------------------------------------------- simulation
def _is_uk_share(t: str, name: str | None = None) -> bool:
    return suffix_of(t) == ".L" and not is_fund(name)


def run_backtest(prices: dict[str, pd.DataFrame], start: date, end: date, initial_capital: float = 10_000.0,
                 params: SwingParams | None = None, risk: RiskParams | None = None, costs: CostModel | None = None,
                 fx_to_base: dict[str, pd.Series | float] | None = None, currencies: dict[str, str] | None = None,
                 membership: dict[str, tuple[date | None, date | None]] | None = None,
                 names: dict[str, str] | None = None, base_currency: str = "GBP",
                 benchmark: pd.Series | None = None) -> BacktestResult:
    """prices: ticker -> daily OHLCV (index = dates). Must include history before `start`
    for indicator warm-up; only bars up to `end` are read."""
    p = params or SwingParams()
    rk = risk or RiskParams()
    cm = costs if costs is not None else CostModel()
    currencies = currencies or {}
    fx_to_base = fx_to_base or {}
    names = names or {}
    notes: list[str] = []
    end_ts, start_ts = pd.Timestamp(end), pd.Timestamp(start)

    data, sigs = {}, {}
    for t, df in prices.items():
        d = df[df.index <= end_ts].sort_index()
        if len(d) < 60:
            notes.append(f"{t}: skipped (fewer than 60 bars)")
            continue
        data[t] = d
        sigs[t] = signals(d, p)
    if not data:
        raise ValueError("no usable price history")
    cal = sorted({ts for d in data.values() for ts in d.index if start_ts <= ts <= end_ts})
    if not cal:
        raise ValueError("no trading days in the requested window")

    def fx(t, ts) -> float:
        ccy = currencies.get(t, base_currency)
        if ccy == base_currency:
            return 1.0
        f = fx_to_base.get(ccy)
        if f is None:
            return float("nan")
        if isinstance(f, (int, float)):
            return float(f)
        v = f[f.index <= ts]
        return float(v.iloc[-1]) if len(v) else float(f.iloc[0])

    if any(currencies.get(t, base_currency) != base_currency and isinstance(fx_to_base.get(currencies[t]), (int, float))
           for t in data):
        notes.append("some FX conversions use a constant rate: currency moves are not modelled for those trades")
    if membership is None:
        notes.append("SURVIVORSHIP WARNING: no point-in-time membership supplied; the universe is today's list, "
                     "which excludes companies that failed or were removed and tends to overstate returns")

    cash = float(initial_capital)
    open_pos: dict[str, dict] = {}
    pending: list[tuple[str, dict]] = []   # entries to fill at next open
    trades, equity, exposure = [], [], []
    total_costs = 0.0

    for ts in cal:
        # 1) fill pending entries at today's open
        for t, plan in pending:
            d = data[t]
            if ts not in d.index or t in open_pos:
                continue
            bar = d.loc[ts]
            if plan["stop"] >= bar["open"]:
                continue  # gapped through the stop: setup void
            rate = fx(t, ts)
            if not rate or math.isnan(rate):
                continue
            px = cm.fill_price(float(bar["open"]), "buy")
            eq_now = cash + sum(_mtm(pos, data, ts, fx) for pos in open_pos.values())
            risk_per_share = (px - plan["stop"]) * rate
            if risk_per_share <= 0:
                continue
            sh_risk = eq_now * rk.risk_pct / 100 / risk_per_share
            sh_cap = eq_now * rk.max_position_pct / 100 / (px * rate)
            sh_cash = cash * rk.max_cash_per_trade_pct / 100 / (px * rate)
            shares = math.floor(min(sh_risk, sh_cap, sh_cash) * 1e4) / 1e4
            if shares <= 0:
                continue
            value = shares * px * rate
            fee = cm.order_costs(value, "buy", currencies.get(t, base_currency) != base_currency,
                                 _is_uk_share(t, names.get(t)))
            if value + fee > cash:
                continue
            cash -= value + fee
            total_costs += fee + shares * (px - float(bar["open"])) * rate
            r_unit = px - plan["stop"]
            open_pos[t] = {"ticker": t, "entry_date": ts, "entry": px, "shares": shares, "stop": plan["stop"],
                           "initial_stop": plan["stop"], "target": px + p.target_r * r_unit, "r_unit": r_unit,
                           "setup": plan["setup"], "entry_cost": fee, "bars": 0, "high_close": px,
                           "atr": plan["atr"], "entry_fx": rate}
        pending = []

        # 2) manage open positions on today's bar
        for t in list(open_pos):
            pos = open_pos[t]
            d = data[t]
            if ts not in d.index:
                continue
            bar = d.loc[ts]
            pos["bars"] += 1
            o, h, lo, c = (float(bar[k]) for k in ("open", "high", "low", "close"))
            exit_px, reason = None, None
            if o <= pos["stop"]:
                exit_px, reason = o, "stop (gap)"
            elif lo <= pos["stop"]:
                exit_px, reason = pos["stop"], "stop"
            elif o >= pos["target"]:
                exit_px, reason = o, "target (gap)"
            elif h >= pos["target"]:
                exit_px, reason = pos["target"], "target"
            elif pos["bars"] >= p.time_stop_days and c < pos["entry"] + p.trail_after_r * pos["r_unit"]:
                exit_px, reason = c, "time stop"
            if exit_px is None:
                # trailing rule, evaluated at the close and applied from tomorrow; only ever raises the stop
                pos["high_close"] = max(pos["high_close"], c)
                if pos["high_close"] >= pos["entry"] + p.trail_after_r * pos["r_unit"]:
                    a = sigs[t].loc[ts, "atr"]
                    new = pos["high_close"] - p.trail_atr_mult * (a if a == a else pos["atr"])
                    pos["stop"] = max(pos["stop"], new)
                continue
            rate = fx(t, ts)
            fill = cm.fill_price(exit_px, "sell")
            value = pos["shares"] * fill * rate
            fee = cm.order_costs(value, "sell", currencies.get(t, base_currency) != base_currency, False)
            cash += value - fee
            total_costs += fee + pos["shares"] * (exit_px - fill) * rate
            pl_base = value - fee - (pos["shares"] * pos["entry"] * pos["entry_fx"] + pos["entry_cost"])
            trades.append({"ticker": t, "setup": pos["setup"], "entry_date": pos["entry_date"].date(),
                           "exit_date": ts.date(), "entry": round(pos["entry"], 4), "exit": round(fill, 4),
                           "initial_stop": round(pos["initial_stop"], 4), "shares": pos["shares"],
                           "pl_base": pl_base, "return_pct": (fill / pos["entry"] - 1) * 100,
                           "r_multiple": (fill - pos["entry"]) / pos["r_unit"], "hold_days": pos["bars"],
                           "exit_reason": reason, "market": exchange_for(t).region if exchange_for(t) else None})
            del open_pos[t]

        # 3) new signals from today's close -> fill tomorrow
        slots = rk.max_open - len(open_pos)
        if slots > 0:
            cands = []
            for t, sg in sigs.items():
                if t in open_pos or ts not in sg.index or not bool(sg.at[ts, "signal"]):
                    continue
                if membership is not None:
                    first, last = membership.get(t, (None, date.min))
                    if (first and ts.date() < first) or (last and ts.date() > last):
                        continue
                a = float(sg.at[ts, "atr"])
                c = float(data[t].at[ts, "close"])
                strength = c / float(sg.at[ts, "sma200"]) - 1
                cands.append((strength, t, {"stop": c - p.atr_stop_mult * a, "atr": a, "setup": sg.at[ts, "setup"]}))
            for _, t, plan in sorted(cands, reverse=True)[:slots]:
                pending.append((t, plan))

        mtm = sum(_mtm(pos, data, ts, fx) for pos in open_pos.values())
        equity.append((ts, cash + mtm))
        exposure.append(mtm / (cash + mtm) if cash + mtm else 0)

    # close anything still open at the last bar (marked, labelled)
    last = cal[-1]
    for t, pos in list(open_pos.items()):
        rate = fx(t, last)
        c = float(data[t].loc[:last, "close"].iloc[-1])
        fill = cm.fill_price(c, "sell")
        value = pos["shares"] * fill * rate
        fee = cm.order_costs(value, "sell", currencies.get(t, base_currency) != base_currency, False)
        total_costs += fee
        trades.append({"ticker": t, "setup": pos["setup"], "entry_date": pos["entry_date"].date(),
                       "exit_date": last.date(), "entry": round(pos["entry"], 4), "exit": round(fill, 4),
                       "initial_stop": round(pos["initial_stop"], 4), "shares": pos["shares"],
                       "pl_base": value - fee - (pos["shares"] * pos["entry"] * pos["entry_fx"] + pos["entry_cost"]),
                       "return_pct": (fill / pos["entry"] - 1) * 100, "r_multiple": (fill - pos["entry"]) / pos["r_unit"],
                       "hold_days": pos["bars"], "exit_reason": "open at end (marked to market)",
                       "market": exchange_for(t).region if exchange_for(t) else None})
    eq = pd.Series(dict(equity), dtype=float)
    tr = pd.DataFrame(trades)
    stats = performance_stats(eq, tr, initial_capital)
    stats["costs_paid"] = round(total_costs, 2)
    stats["avg_exposure_pct"] = round(float(np.mean(exposure)) * 100, 1) if exposure else 0.0
    bench = None
    if benchmark is not None and len(benchmark):
        b = benchmark[(benchmark.index >= start_ts) & (benchmark.index <= end_ts)].dropna()
        if len(b) > 1:
            bench = b / b.iloc[0] * initial_capital
            stats["benchmark_return_pct"] = round((b.iloc[-1] / b.iloc[0] - 1) * 100, 2)
    params_d = {"swing": asdict(p), "risk": asdict(rk), "costs": asdict(cm), "start": str(start), "end": str(end),
                "initial_capital": initial_capital, "tickers": sorted(data)}
    notes.append("Simulated results: hypothetical, before tax, and not comparable to your actual portfolio returns.")
    return BacktestResult(eq, tr, stats, params_d, notes, bench)


def _mtm(pos, data, ts, fx) -> float:
    d = data[pos["ticker"]]
    c = d.loc[:ts, "close"]
    return pos["shares"] * float(c.iloc[-1]) * fx(pos["ticker"], ts) if len(c) else 0.0


def performance_stats(equity: pd.Series, trades: pd.DataFrame, initial: float) -> dict:
    out: dict = {"trades": int(len(trades))}
    if len(equity) < 2:
        return out
    ret = equity.pct_change().dropna()
    years = max((equity.index[-1] - equity.index[0]).days / 365.25, 1 / 365.25)
    total = equity.iloc[-1] / initial - 1
    out["total_return_pct"] = round(total * 100, 2)
    out["cagr_pct"] = round(((equity.iloc[-1] / initial) ** (1 / years) - 1) * 100, 2) if equity.iloc[-1] > 0 else -100
    out["volatility_pct"] = round(float(ret.std() * np.sqrt(TRADING_DAYS)) * 100, 2)
    out["sharpe"] = round(float(ret.mean() / ret.std() * np.sqrt(TRADING_DAYS)), 2) if ret.std() > 0 else None
    dd = equity / equity.cummax() - 1
    out["max_drawdown_pct"] = round(float(dd.min()) * 100, 2)
    if len(trades):
        r = trades["pl_base"]
        wins, losses = trades[r > 0], trades[r <= 0]
        out["win_rate_pct"] = round(len(wins) / len(trades) * 100, 1)
        out["avg_win_pct"] = round(float(wins["return_pct"].mean()), 2) if len(wins) else None
        out["avg_loss_pct"] = round(float(losses["return_pct"].mean()), 2) if len(losses) else None
        gl = -losses["pl_base"].sum()
        out["profit_factor"] = round(float(wins["pl_base"].sum() / gl), 2) if gl > 0 else None
        out["expectancy_r"] = round(float(trades["r_multiple"].mean()), 2)
        out["avg_hold_days"] = round(float(trades["hold_days"].mean()), 1)
    return out


# ----------------------------------------------------------------------------- walk-forward
DEFAULT_GRID = [SwingParams(breakout_lookback=lb, atr_stop_mult=sm, target_r=tr)
                for lb in (20, 55) for sm in (2.0, 3.0) for tr in (2.0, 3.0)]


@dataclass
class WalkForwardResult:
    folds: list[dict]
    oos_equity: pd.Series
    oos_trades: pd.DataFrame
    oos_stats: dict
    notes: list[str]


def _score(res: BacktestResult) -> float:
    s = res.stats
    if s.get("trades", 0) < 5:
        return -1e9  # too few trades to trust a parameter choice
    return (s.get("sharpe") or -10) + 0.0 * (s.get("expectancy_r") or 0)


def walk_forward(prices: dict[str, pd.DataFrame], start: date, end: date, train_days: int = 730,
                 test_days: int = 182, grid: list[SwingParams] | None = None, initial_capital: float = 10_000.0,
                 **kw) -> WalkForwardResult:
    """Choose parameters on each training window only, then trade the following unseen
    window with them. The out-of-sample windows are stitched into one equity curve."""
    grid = grid or DEFAULT_GRID
    folds, eq_parts, tr_parts = [], [], []
    capital = initial_capital
    t0 = pd.Timestamp(start)
    endt = pd.Timestamp(end)
    while True:
        train_s, train_e = t0, t0 + pd.Timedelta(days=train_days)
        test_s, test_e = train_e + pd.Timedelta(days=1), min(train_e + pd.Timedelta(days=test_days), endt)
        if test_s >= endt:
            break
        # training sees only bars up to train_e (run_backtest never reads beyond `end`)
        scored = []
        for g in grid:
            try:
                r = run_backtest(prices, train_s.date(), train_e.date(), initial_capital, params=g, **kw)
                scored.append((_score(r), g, r.stats))
            except ValueError:
                continue
        if not scored:
            break
        best_score, best, best_stats = max(scored, key=lambda x: x[0])
        oos = run_backtest(prices, test_s.date(), test_e.date(), capital, params=best, **kw)
        folds.append({"train": f"{train_s.date()} → {train_e.date()}", "test": f"{test_s.date()} → {test_e.date()}",
                      "params": {"breakout_lookback": best.breakout_lookback, "atr_stop_mult": best.atr_stop_mult,
                                 "target_r": best.target_r},
                      "in_sample": best_stats, "out_of_sample": oos.stats})
        eq_parts.append(oos.equity)
        tr_parts.append(oos.trades)
        capital = float(oos.equity.iloc[-1]) if len(oos.equity) else capital
        t0 = t0 + pd.Timedelta(days=test_days)
    if not folds:
        raise ValueError("window too short for walk-forward: need train + test days of data")
    eq = pd.concat(eq_parts)
    eq = eq[~eq.index.duplicated(keep="last")]
    tr = pd.concat([t for t in tr_parts if len(t)], ignore_index=True) if any(len(t) for t in tr_parts) else pd.DataFrame()
    stats = performance_stats(eq, tr, initial_capital)
    ins = [f["in_sample"].get("sharpe") for f in folds if f["in_sample"].get("sharpe") is not None]
    notes = ["Out-of-sample results only: each test window used parameters chosen on the window before it."]
    if ins and stats.get("sharpe") is not None and np.mean(ins) - stats["sharpe"] > 0.5:
        notes.append(f"In-sample Sharpe averaged {np.mean(ins):.2f} vs {stats['sharpe']:.2f} out of sample: "
                     "the rules look overfitted to the past; treat the in-sample figures as optimistic.")
    return WalkForwardResult(folds, eq, tr, stats, notes)
