"""Swing book: a core-satellite split where part of the portfolio (the "swing pot", 25% by default) is swing traded.

What it does
  * settings      pot size (% of portfolio), risk per trade (% of the pot), max open trades, cost model,
                  which holdings belong to the swing book (e.g. GOOGL), regions, volatile names on/off,
                  profit sweep share. All stored in the setting `swing_book` and editable.
  * pot           pot size, money already in swing positions, cash free to deploy, open slots.
  * setups        today's signals from EXACTLY the rules the backtest tests (breakout / pullback,
                  signal on today's close, entry next open, stop = close - k x ATR, target = entry + n R),
                  each sized to the pot's risk budget. So the backtested win rate applies to these setups.
  * held plan     stop, take-profit and trailing levels for a holding moved into the swing book.
  * checks        stop / near-stop / target alerts for open swing trades and price rules, run every 30 min.
  * sweep         a share of realised swing profit is earmarked to move into the ISA core (non-US funds).
  * backtest      the live rules over recent years with Revolut-style costs, stored with honest notes.

Nothing here places an order: the app has no broker connection.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.alerts.engine import AlertCandidate
from invterm.backtest.engine import CostModel, RiskParams, SwingParams, signals
from invterm.db import models as m
from invterm.db.session import get_setting, set_setting
from invterm.providers.base import ProviderError
from invterm.providers.markets import is_crypto, region_for

SWING_BOOK_DEFAULTS: dict = {
    "pot_pct": 25.0,                 # share of the whole portfolio that is swing traded
    "risk_per_trade_pct": 2.0,       # planned loss per trade if the stop is hit, % of the pot
    "max_open": 4,                   # open swing positions at once (a swing holding counts as one)
    "max_position_pct": 40.0,        # most of the pot one position may use
    "min_rr": 2.0,                   # minimum reward:risk for a setup to be shown as tradeable
    "allow_volatile": True,          # include fast movers (ATR above max_atr_pct is otherwise skipped)
    "max_atr_pct": 4.0,
    "regions": ["US", "UK", "EU"],   # Revolut's ISA offers UK, US and EEA shares
    "universe_limit": 200,           # tickers checked for setups each day (largest first)
    "swing_tickers": ["GOOGL"],       # holdings that belong to the swing book
    "cash_is_swing": True,           # uninvested cash counts as swing cash (the core is kept fully invested)
    "sweep_pct": 50.0,               # share of realised swing profit to move into the ISA core
    "sweep_start": "2026-12-05",
    "push_setups": True,             # send the best new setups to the phone after the daily scan
    # Revolut UK help page (checked Dec 2026): 0.25% commission once the plan's free trades are used (Standard
    # gets one a month). Revolut charges an FX fee on USD/EUR trades but the page gives no rate: 0.25% is an
    # estimate, editable. Spread + slippage are paid on each side.
    "costs": {"commission_pct": 0.25, "fx_fee_pct": 0.25, "half_spread_bps": 5.0, "slippage_bps": 5.0,
              "uk_stamp_duty_pct": 0.5},
    # Honest result (Dec 2026, real prices, these costs, £1,000 pot): no reliable edge. Across 150 and 200
    # shares, 3 and 5 years, 2 and 3 ATR stops, results after costs ran from -13% to +15% a year and were
    # negative in most runs (default, 200 shares, 3y: -2.5%/yr), while the S&P 500 made about +17%/yr.
    # Before costs the same run made +54%: costs are most of the difference. Treat the setups as unproven.
    "rules": {"breakout_lookback": 20, "volume_mult": 1.5, "pullback_rsi": 40.0, "atr_stop_mult": 2.0,
              "target_r": 2.5, "trail_after_r": 1.0, "trail_atr_mult": 2.0, "time_stop_days": 15},
}

CHECK_KINDS = ("swing_stop_hit", "swing_stop_near", "swing_target", "swing_trail", "price_above", "price_below")


# ----------------------------------------------------------------------------- settings
def get_book(s: Session) -> dict:
    stored = get_setting(s, "swing_book", None) or {}
    out = {**SWING_BOOK_DEFAULTS, **stored}
    for k in ("costs", "rules"):
        out[k] = {**SWING_BOOK_DEFAULTS[k], **(stored.get(k) or {})}
    return out


def _coerce(key: str, value):
    default = SWING_BOOK_DEFAULTS[key]
    if isinstance(default, bool):
        return value if isinstance(value, bool) else str(value).strip().lower() in ("1", "true", "yes", "on")
    if isinstance(default, int):
        return int(float(value))
    if isinstance(default, float):
        return float(value)
    if isinstance(default, list):
        if isinstance(value, str):
            return [v.strip().upper() for v in value.split(",") if v.strip()]
        return list(value)
    return value


LIMITS = {"pot_pct": (0, 100), "risk_per_trade_pct": (0.1, 10), "max_open": (1, 20), "max_position_pct": (5, 100),
          "min_rr": (0.5, 10), "max_atr_pct": (0.5, 30), "universe_limit": (5, 1000), "sweep_pct": (0, 100)}


def update_book(s: Session, **changes) -> dict:
    """Change swing-book settings. Unknown keys and out-of-range values are refused."""
    stored = dict(get_setting(s, "swing_book", None) or {})
    for k, v in changes.items():
        if k in ("costs", "rules"):
            merged = {**SWING_BOOK_DEFAULTS[k], **(stored.get(k) or {})}
            for kk, vv in (v or {}).items():
                if kk not in SWING_BOOK_DEFAULTS[k]:
                    raise ValueError(f"unknown {k} setting {kk}")
                merged[kk] = float(vv) if not isinstance(SWING_BOOK_DEFAULTS[k][kk], int) else int(vv)
            stored[k] = merged
            continue
        if k not in SWING_BOOK_DEFAULTS:
            raise ValueError(f"unknown swing setting {k}; choose from {', '.join(SWING_BOOK_DEFAULTS)}")
        val = _coerce(k, v)
        if k in LIMITS and not (LIMITS[k][0] <= val <= LIMITS[k][1]):
            raise ValueError(f"{k} must be between {LIMITS[k][0]} and {LIMITS[k][1]}")
        stored[k] = val
    set_setting(s, "swing_book", stored)
    s.flush()
    return get_book(s)


def cost_model(book: dict) -> CostModel:
    c = book["costs"]
    return CostModel(commission_fixed=0.0, commission_pct=c["commission_pct"] / 100,
                     half_spread_bps=c["half_spread_bps"], slippage_bps=c["slippage_bps"],
                     fx_fee_pct=c["fx_fee_pct"] / 100, uk_stamp_duty_pct=c["uk_stamp_duty_pct"] / 100)


def swing_params(book: dict) -> SwingParams:
    r = book["rules"]
    return SwingParams(breakout_lookback=int(r["breakout_lookback"]), volume_mult=r["volume_mult"],
                       pullback_rsi=r["pullback_rsi"], atr_stop_mult=r["atr_stop_mult"], target_r=r["target_r"],
                       trail_after_r=r["trail_after_r"], trail_atr_mult=r["trail_atr_mult"],
                       time_stop_days=int(r["time_stop_days"]))


def round_trip_cost_pct(book: dict, foreign: bool, uk_share: bool = False) -> float:
    """Approximate cost of buying and later selling, % of the trade value."""
    c = book["costs"]
    pct = 2 * c["commission_pct"] + 2 * (c["half_spread_bps"] + c["slippage_bps"]) / 100
    if foreign:
        pct += 2 * c["fx_fee_pct"]
    if uk_share:
        pct += c["uk_stamp_duty_pct"]
    return round(pct, 3)


# ----------------------------------------------------------------------------- pot
@dataclass
class Pot:
    total_portfolio: float
    pot_size: float
    in_positions: float
    cash: float
    free: float
    risk_per_trade: float
    open_count: int
    slots: int
    positions: pd.DataFrame
    notes: list[str] = field(default_factory=list)


def open_swing_trades(s: Session) -> list[m.ActualTrade]:
    return list(s.scalars(select(m.ActualTrade).where(m.ActualTrade.status == "OPEN",
                                                      m.ActualTrade.strategy == "swing")))


def pot_status(s: Session, valuation, book: dict | None = None) -> Pot:
    """Where the swing pot stands. `valuation` is a PortfolioValuation."""
    book = book or get_book(s)
    hold = valuation.holdings if len(valuation.holdings) else pd.DataFrame(columns=["ticker", "value_base"])
    swing_set = {t.upper() for t in book["swing_tickers"]}
    trades = open_swing_trades(s)
    swing_set |= {t.ticker for t in trades}
    swing_set |= {t for t in hold["ticker"] if is_crypto(t)}   # coins are always swing money, never core or ISA
    pos = hold[hold["ticker"].isin(swing_set)].copy()
    in_pos = float(pos["value_base"].fillna(0).sum()) if len(pos) else 0.0
    cash = float(valuation.cash_base or 0.0) if book["cash_is_swing"] else 0.0
    total = float(valuation.total_base or 0.0)
    size = total * book["pot_pct"] / 100
    notes = []
    held_tickers = set(pos["ticker"]) if len(pos) else set()
    not_held = sorted({t.ticker for t in trades} - held_tickers)
    if not_held:
        notes.append("Open swing trades not in your holdings (record the buy so the pot adds up): " + ", ".join(not_held))
    n_open = len(held_tickers | {t.ticker for t in trades})
    free = max(0.0, min(cash, size - in_pos))
    if in_pos > size:
        notes.append(f"Swing positions (£{in_pos:,.0f}) are above the pot size (£{size:,.0f}); no new trades until "
                     "one closes or the pot % is raised.")
    if cash <= 1 and size - in_pos > 1:
        notes.append("No cash to trade with yet. Selling a core holding (e.g. CSP1 in the ISA) moves money into the pot.")
    return Pot(round(total, 2), round(size, 2), round(in_pos, 2), round(cash, 2), round(free, 2),
               round(size * book["risk_per_trade_pct"] / 100, 2), n_open, max(0, int(book["max_open"]) - n_open),
               pos, notes)


def size_for_pot(entry: float, stop: float, fx_to_gbp: float, pot: Pot, book: dict) -> dict:
    """Shares to buy so a stop-out loses about the risk budget, within the position cap and free cash."""
    if not entry or not stop or stop >= entry or not fx_to_gbp:
        return {"shares": 0.0, "cost_gbp": 0.0, "risk_gbp": 0.0, "binding": "invalid levels"}
    per_share_risk = (entry - stop) * fx_to_gbp
    price = entry * fx_to_gbp
    caps = {"risk budget": pot.risk_per_trade / per_share_risk,
            "position cap": pot.pot_size * book["max_position_pct"] / 100 / price,
            "free cash": pot.free / price}
    binding = min(caps, key=caps.get)
    shares = max(0.0, math.floor(caps[binding] * 1e4) / 1e4)
    ideal = min(caps["risk budget"], caps["position cap"])   # what the plan would buy with enough cash
    return {"shares": shares, "cost_gbp": round(shares * price, 2), "risk_gbp": round(shares * per_share_risk, 2),
            "binding": binding, "plan_cost_gbp": round(ideal * price, 2),
            "plan_risk_gbp": round(ideal * per_share_risk, 2)}


# ----------------------------------------------------------------------------- universe and setups
def swing_universe(s: Session, book: dict | None = None) -> list[str]:
    from invterm.research.screener import _seed_order

    book = book or get_book(s)
    regions = set(book["regions"])
    order = _seed_order()
    seed = sorted(order, key=order.get)
    extra = [i.ticker for i in s.scalars(select(m.WatchlistItem))] + [t.upper() for t in book["swing_tickers"]]
    out = [t for t in dict.fromkeys(extra + seed) if region_for(t) in regions]
    return out[: int(book["universe_limit"])]


def _fx(ds, ccy: str | None) -> float | None:
    if not ccy or ccy == "GBP":
        return 1.0
    try:
        return ds.fx_rate(ccy, "GBP").rate
    except ProviderError:
        return None


def _ccy(ds, ticker: str, prov) -> str:
    from invterm.providers.markets import exchange_for

    ex = exchange_for(ticker)
    return (getattr(prov, "currency", None) or (ex.currency if ex else "USD")) or "USD"


def _earnings_within(s: Session, ticker: str, days: int = 7) -> date | None:
    today = date.today()
    c = s.scalars(select(m.Catalyst).where(m.Catalyst.kind == "earnings", m.Catalyst.ticker == ticker,
                                           m.Catalyst.event_date >= today,
                                           m.Catalyst.event_date <= today + timedelta(days=days))).first()
    return c.event_date if c else None


def setup_from_bars(ticker: str, df: pd.DataFrame, book: dict) -> dict | None:
    """The backtest's own signal on the last bar, turned into a plan. None if no signal today."""
    p = swing_params(book)
    if df is None or len(df) < 210:
        return None
    sg = signals(df, p)
    last = sg.iloc[-1]
    if not bool(last["signal"]):
        return None
    close, a = float(df["close"].iloc[-1]), float(last["atr"])
    stop = close - p.atr_stop_mult * a
    if stop <= 0:
        return None
    r = close - stop
    target = close + p.target_r * r
    return {"ticker": ticker, "setup": str(last["setup"]), "signal_date": df.index[-1].date(), "close": round(close, 4),
            "entry": round(close, 4), "stop": round(stop, 4), "target": round(target, 4),
            "rr": round(p.target_r, 2), "risk_pct": round(r / close * 100, 2), "atr_pct": round(a / close * 100, 2),
            "strength": round((close / float(last["sma200"]) - 1) * 100, 2), "rsi": round(float(last["rsi"]), 1),
            "trail": f"after +{p.trail_after_r:g}R ({close + p.trail_after_r * r:,.2f}) trail {p.trail_atr_mult:g}x ATR "
                     f"({p.trail_atr_mult * a:,.2f}) under the highest close",
            "time_stop": f"exit after {p.time_stop_days} trading days if not up {p.trail_after_r:g}R"}


def scan_setups(s: Session, ds, book: dict | None = None, pot: Pot | None = None, tickers: list[str] | None = None,
                progress=None) -> pd.DataFrame:
    """Today's setups across the swing universe, ranked like the backtest ranks them (trend strength),
    each with a pound size from the pot. Saved to setting `swing_setups_latest`."""
    book = book or get_book(s)
    tickers = tickers or swing_universe(s, book)
    rows, errors = [], 0
    start = date.today() - timedelta(days=420)
    open_t = {t.ticker for t in open_swing_trades(s)} | {t.upper() for t in book["swing_tickers"]}
    for i, t in enumerate(tickers):
        if progress:
            progress(i, len(tickers), t)
        try:
            df, prov, _ = ds.get_history(t, start=start)
        except ProviderError:
            errors += 1
            continue
        if df is None or not len(df):
            errors += 1
            continue
        df = df[["open", "high", "low", "close", "volume"]].dropna()
        plan = setup_from_bars(t, df, book)
        if plan is None:
            continue
        if not book["allow_volatile"] and plan["atr_pct"] > book["max_atr_pct"]:
            continue
        ccy = _ccy(ds, t, prov)
        plan["currency"] = ccy
        plan["region"] = region_for(t)
        plan["already_in_book"] = t in open_t
        e = _earnings_within(s, t)
        plan["earnings"] = e.isoformat() if e else None
        plan["cost_round_trip_pct"] = round_trip_cost_pct(book, ccy != "GBP", t.endswith(".L"))
        rate = _fx(ds, ccy)
        if pot is not None and rate:
            plan.update({f"size_{k}": v for k, v in size_for_pot(plan["entry"], plan["stop"], rate, pot, book).items()})
        rows.append(plan)
    df = pd.DataFrame(rows)
    if len(df):
        df = df.sort_values(["already_in_book", "strength"], ascending=[True, False]).reset_index(drop=True)
    set_setting(s, "swing_setups_latest", {"run_at": datetime.now(timezone.utc).isoformat(), "checked": len(tickers),
                                           "errors": errors,
                                           "rows": [{k: (v.isoformat() if isinstance(v, date) else v)
                                                     for k, v in r.items()} for r in df.to_dict("records")]})
    s.flush()
    return df


def latest_setups(s: Session) -> tuple[pd.DataFrame, dict]:
    d = get_setting(s, "swing_setups_latest", None) or {}
    return pd.DataFrame(d.get("rows") or []), {k: v for k, v in d.items() if k != "rows"}


# ----------------------------------------------------------------------------- a holding in the swing book
def held_plan(s: Session, ds, ticker: str, book: dict | None = None, valuation=None) -> dict | None:
    """Stop / take-profit / trailing plan for a holding that has been moved into the swing book.

    Stop: below the recent 20-day swing low (less half an ATR), never more than 15% under the price and never
    closer than 1.5 ATR (closer than that, normal daily noise would trigger it).
    Take profit: half at +2R, trail the rest 2 ATR under the highest close. Your average price is shown
    as the break-even line, but the plan is built from today's price: what you paid does not change what
    the share is likely to do next."""
    book = book or get_book(s)
    ticker = ticker.upper()
    try:
        df, prov, _ = ds.get_history(ticker, start=date.today() - timedelta(days=420))
    except ProviderError:
        return None
    if df is None or len(df) < 30:
        return None
    from invterm.analysis.technicals import atr as _atr

    df = df[["open", "high", "low", "close", "volume"]].dropna()
    a = float(_atr(df, 14).iloc[-1])
    try:
        q = ds.get_quote(ticker)
        price = q.price or float(df["close"].iloc[-1])
    except ProviderError:
        price = float(df["close"].iloc[-1])
    low20 = float(df["low"].iloc[-20:].min())
    stop = low20 - 0.5 * a
    stop = min(stop, price - 1.5 * a)
    stop = max(stop, price * 0.85)
    r = price - stop
    t1 = price + 2 * r
    t2 = price + 3 * r
    hold = [h for h in s.scalars(select(m.Holding).where(m.Holding.ticker == ticker, m.Holding.is_active.is_(True)))]
    shares = sum(h.shares for h in hold)
    avg = (sum(h.shares * (h.avg_price or 0) for h in hold) / shares) if shares and all(h.avg_price for h in hold) else None
    ccy = hold[0].currency if hold else _ccy(ds, ticker, prov)
    rate = _fx(ds, ccy) or 0.0
    pot = pot_status(s, valuation, book) if valuation is not None else None
    budget = pot.risk_per_trade if pot else None
    risk_gbp = shares * r * rate
    out = {"ticker": ticker, "price": round(price, 2), "currency": ccy, "shares": shares, "avg_price": avg,
           "atr": round(a, 2), "atr_pct": round(a / price * 100, 2), "stop": round(stop, 2),
           "stop_pct": round(-r / price * 100, 1), "target_1": round(t1, 2), "target_2": round(t2, 2),
           "trail_atr": round(2 * a, 2), "breakeven": round(avg, 2) if avg else None,
           "value_gbp": round(shares * price * rate, 2), "risk_gbp": round(risk_gbp, 2), "risk_budget_gbp": budget,
           "loss_vs_cost_at_stop_gbp": round(shares * (stop - avg) * rate, 2) if avg else None,
           "gain_vs_cost_at_t1_gbp": round(shares * (t1 - avg) * rate, 2) if avg else None,
           "adopted": any(t.ticker == ticker for t in open_swing_trades(s)), "steps": []}
    steps = [f"Stop {stop:,.2f} ({out['stop_pct']:+.1f}%): if it closes below, sell. Decided now, never moved down.",
             f"Take half at {t1:,.2f} (+2R, {(t1 / price - 1) * 100:+.1f}%).",
             f"Trail the other half {2 * a:,.2f} (2 ATR) under the highest close, or sell it at {t2:,.2f} (+3R).",
             "Don't add to it: swing money goes to new setups, not to averaging down."]
    if avg:
        steps.append(f"Your average is {avg:,.2f}: above {avg:,.2f} the position is in profit overall.")
    if budget and risk_gbp > budget * 1.05 and r > 0 and rate:
        keep = budget / (r * rate)
        out["shares_to_fit_risk"] = round(keep, 4)
        steps.append(f"At this stop the position risks £{risk_gbp:,.0f}, more than the £{budget:,.0f} per-trade budget. "
                     f"Keeping about {keep:.2f} shares would fit it; holding all {shares:g} accepts the bigger risk.")
    out["steps"] = steps
    return out


def adopt_holding(s: Session, ds, ticker: str, book: dict | None = None) -> m.ActualTrade:
    """Move a holding into the swing journal as an open swing trade, entered at today's price with the
    held plan's stop and first target. The real cost (and any loss so far) stays on the holding for tax."""
    from invterm.trades.service import TradeError, open_trade

    book = book or get_book(s)
    ticker = ticker.upper()
    if any(t.ticker == ticker for t in open_swing_trades(s)):
        raise TradeError(f"{ticker} is already an open swing trade")
    plan = held_plan(s, ds, ticker, book)
    if plan is None or not plan["shares"]:
        raise TradeError(f"{ticker} is not a holding with price history")
    rate = _fx(ds, plan["currency"])
    t = open_trade(s, "actual", ticker, "swing", date.today(), plan["price"], plan["shares"], plan["currency"],
                   stop=plan["stop"], target=plan["target_1"], entry_fx_to_base=rate, origin="manual",
                   thesis=(f"Moved from long-term to the swing book on {date.today():%d %b %Y} at {plan['price']:,.2f}"
                           + (f"; average cost {plan['avg_price']:,.2f}" if plan["avg_price"] else "")
                           + ". Journal P/L counts from this price; tax uses the real cost."))
    if ticker not in [x.upper() for x in book["swing_tickers"]]:
        update_book(s, swing_tickers=list(book["swing_tickers"]) + [ticker])
    return t


# ----------------------------------------------------------------------------- live checks (every 30 min)
def trail_stop_for(t: m.ActualTrade, df: pd.DataFrame, book: dict) -> float | None:
    """The trailing rule: once the best close since entry is +1R, the stop may rise to 2 ATR under it."""
    from invterm.analysis.technicals import atr as _atr

    p = swing_params(book)
    if t.initial_stop is None or df is None or len(df) < 20:
        return None
    since = df[df.index >= pd.Timestamp(t.entry_date)]
    if not len(since):
        return None
    r = t.entry_price - t.initial_stop
    best = float(since["close"].max())
    if best < t.entry_price + p.trail_after_r * r:
        return None
    a = float(_atr(df, 14).iloc[-1])
    new = round(best - p.trail_atr_mult * a, 4)
    return new if t.stop is None or new > t.stop else None


def check_open(s: Session, ds, book: dict | None = None) -> list[AlertCandidate]:
    """Stop, near-stop, target and trailing-stop alerts for open swing trades, plus your price alerts."""
    book = book or get_book(s)
    out: list[AlertCandidate] = []
    for t in open_swing_trades(s):
        try:
            q = ds.get_quote(t.ticker)
        except ProviderError:
            continue
        px = q.price
        if px is None:
            continue
        if t.stop and px <= t.stop:
            out.append(AlertCandidate("swing_stop_hit", t.ticker, "critical",
                                      f"SELL {t.ticker}: {px:,.2f} is at or below your stop {t.stop:,.2f}. "
                                      "The plan says exit now and record the sale."))
        elif t.stop and px / t.stop - 1 <= 0.02:
            out.append(AlertCandidate("swing_stop_near", t.ticker, "warning",
                                      f"{t.ticker} {px:,.2f} is within 2% of its stop {t.stop:,.2f}."))
        if t.target and px >= t.target:
            out.append(AlertCandidate("swing_target", t.ticker, "critical",
                                      f"TAKE PROFIT {t.ticker}: {px:,.2f} reached the target {t.target:,.2f}. "
                                      "Plan: sell at least half, trail the rest."))
        try:
            df, _, _ = ds.get_history(t.ticker, start=date.today() - timedelta(days=120), refresh=False)
            new = trail_stop_for(t, df, book)
        except ProviderError:
            new = None
        if new and new < px:
            out.append(AlertCandidate("swing_trail", t.ticker, "info",
                                      f"{t.ticker}: raise the stop to {new:,.2f} (trailing rule). "
                                      f"`invterm swing stop {t.id} {new:.2f}` records it."))
    for r in s.scalars(select(m.AlertRule).where(m.AlertRule.active.is_(True),
                                                 m.AlertRule.kind.in_(("price_above", "price_below")))):
        try:
            q = ds.get_quote(r.ticker)
        except ProviderError:
            continue
        if q.price is None:
            continue
        lvl = (r.params or {}).get("level")
        if lvl is None:
            continue
        hit = q.price >= lvl if r.kind == "price_above" else q.price <= lvl
        if hit:
            note = (r.params or {}).get("note") or ""
            out.append(AlertCandidate(r.kind, r.ticker, "critical",
                                      f"{r.ticker} at {q.price:,.2f} is {r.kind.split('_')[1]} your level {lvl:,.2f}. "
                                      f"{note}".strip(), r.id))
    return out


# ----------------------------------------------------------------------------- journal and profit sweep
def closed_swing_frame(s: Session) -> pd.DataFrame:
    from invterm.trades.service import trades_frame

    df = trades_frame(s, "actual")
    if not len(df):
        return df
    return df[(df["strategy"] == "swing") & (df["status"] == "CLOSED")].copy()


def journal_stats(s: Session) -> dict:
    from invterm.trades.service import trade_stats, trades_frame

    df = trades_frame(s, "actual")
    sw = df[df["strategy"] == "swing"] if len(df) else df
    st = trade_stats(sw, "actual")
    out = {k: v for k, v in asdict(st).items() if k not in ("by_strategy", "by_market", "by_score")}
    closed = sw[sw["status"] == "CLOSED"] if len(sw) else sw
    out["net_pl_gbp"] = round(float(closed["pl_base"].fillna(0).sum()), 2) if len(closed) else 0.0
    if len(closed):
        cl = closed.copy()
        cl["month"] = pd.to_datetime(cl["exit_date"]).dt.strftime("%Y-%m")
        g = cl.groupby("month")
        out["by_month"] = pd.DataFrame({"trades": g.size(), "wins": g["return_pct"].apply(lambda r: int((r > 0).sum())),
                                        "net_pl_gbp": g["pl_base"].sum().round(2)}).reset_index().to_dict("records")
    else:
        out["by_month"] = []
    return out


def sweeps(s: Session) -> list[dict]:
    return list(get_setting(s, "swing_sweeps", None) or [])


def record_sweep(s: Session, amount: float, note: str = "", on: date | None = None) -> dict:
    if amount <= 0:
        raise ValueError("amount must be positive")
    row = {"date": (on or date.today()).isoformat(), "amount": round(float(amount), 2), "note": note}
    set_setting(s, "swing_sweeps", sweeps(s) + [row])
    s.flush()
    return row


def sweep_status(s: Session, book: dict | None = None) -> dict:
    """Realised swing profit since `sweep_start`, the share earmarked for the ISA core, and what is still due.
    Losses count against profits, so nothing is due while the swing book is down overall."""
    book = book or get_book(s)
    cl = closed_swing_frame(s)
    start = pd.Timestamp(book["sweep_start"])
    if len(cl):
        cl = cl[pd.to_datetime(cl["exit_date"]) >= start]
        missing_fx = int(cl["pl_base"].isna().sum())
    else:
        missing_fx = 0
    realised = float(cl["pl_base"].fillna(0).sum()) if len(cl) else 0.0
    earmarked = max(0.0, realised) * book["sweep_pct"] / 100
    done = sum(x["amount"] for x in sweeps(s))
    due = max(0.0, earmarked - done)
    out = {"realised_gbp": round(realised, 2), "sweep_pct": book["sweep_pct"], "earmarked_gbp": round(earmarked, 2),
           "swept_gbp": round(done, 2), "due_gbp": round(due, 2), "trades": int(len(cl)), "notes": []}
    if missing_fx:
        out["notes"].append(f"{missing_fx} closed trade(s) have no FX rate, so their P/L is left out of the pound total.")
    if due >= 25:
        out["notes"].append(f"£{due:,.0f} of swing profit is due to the ISA core. Buy a non-US fund (this week's pick, "
                            "or VWRP) in the ISA, then record it with `invterm swing sweep AMOUNT`.")
    return out


# ----------------------------------------------------------------------------- backtest
def run_book_backtest(s: Session, ds, years: float = 3.0, book: dict | None = None, tickers: list[str] | None = None,
                      capital: float | None = None) -> dict:
    """The live swing rules over the last `years` with this book's risk settings and costs.
    Out-of-sample check: the same fixed rules are reported for the first and second half separately."""
    from invterm.backtest.engine import run_backtest
    from invterm.backtest.service import load_inputs, save_run

    book = book or get_book(s)
    tickers = tickers or swing_universe(s, book)
    end = date.today()
    start = end - timedelta(days=int(365 * years))
    inp = load_inputs(s, ds, tickers, start, end)
    if not inp["prices"]:
        raise ValueError("no price history: " + "; ".join(inp["errors"][:5]))
    capital = capital or 1000.0
    risk = RiskParams(risk_pct=book["risk_per_trade_pct"], max_position_pct=book["max_position_pct"],
                      max_open=int(book["max_open"]), max_cash_per_trade_pct=100.0)
    kw = dict(params=swing_params(book), risk=risk, costs=cost_model(book), fx_to_base=inp["fx_to_base"],
              currencies=inp["currencies"], names=inp["names"], benchmark=inp["benchmark"])
    full = run_backtest(inp["prices"], start, end, capital, **kw)
    mid = start + (end - start) / 2
    halves = {}
    for label, a, b in (("first half", start, mid), ("second half", mid + timedelta(days=1), end)):
        try:
            halves[label] = run_backtest(inp["prices"], a, b, capital, **kw).stats
        except ValueError:
            halves[label] = {}
    no_cost = run_backtest(inp["prices"], start, end, capital, **{**kw, "costs": CostModel(0, 0, 0, 0, 0, 0)}).stats
    tr = full.trades
    by_setup = []
    if len(tr):
        for setup, g in tr.groupby("setup"):
            by_setup.append({"setup": setup, "trades": int(len(g)), "win_rate_pct": round(float((g["pl_base"] > 0).mean() * 100), 1),
                             "avg_r": round(float(g["r_multiple"].mean()), 2),
                             "avg_hold_days": round(float(g["hold_days"].mean()), 1)})
    notes = list(full.notes)
    if inp["errors"]:
        notes.append(f"{len(inp['errors'])} ticker(s) had no usable history and were left out.")
    if getattr(ds, "using_sample_data", False):
        notes.insert(0, "SAMPLE DATA: synthetic prices; these results mean nothing.")
    n = full.stats.get("trades", 0)
    if n < 30:
        notes.append(f"Only {n} trades: the win rate could easily be 10-15 points different in real life.")
    notes.append("Survivorship: today's universe is tested on the past, which flatters results a little.")
    save_run(s, "swing_book", full, {"tickers": len(inp["prices"]), "start": str(start), "end": str(end),
                                     "book": {k: book[k] for k in ("risk_per_trade_pct", "max_open", "max_position_pct")}})
    result = {"run_at": datetime.now(timezone.utc).isoformat(), "start": str(start), "end": str(end),
              "tickers": len(inp["prices"]), "capital": capital, "stats": full.stats, "halves": halves,
              "before_costs": no_cost, "by_setup": by_setup, "notes": notes,
              "equity": {str(k.date()): round(float(v), 2) for k, v in full.equity.iloc[::5].items()},
              "benchmark": ({str(k.date()): round(float(v), 2) for k, v in full.benchmark.iloc[::5].items()}
                            if full.benchmark is not None else None)}
    set_setting(s, "swing_backtest_latest", result)
    s.flush()
    return result


def latest_backtest(s: Session) -> dict | None:
    return get_setting(s, "swing_backtest_latest", None)


def expectation_line(bt: dict | None) -> str:
    """One honest sentence about what the rules did in the past, for the page and the phone."""
    if not bt or not bt.get("stats", {}).get("trades"):
        return "No backtest yet: win rate unknown. Run `invterm swing backtest`."
    st = bt["stats"]
    return (f"Tested {bt['start'][:4]}-{bt['end'][:4]} with costs: {st.get('trades')} trades, "
            f"{st.get('win_rate_pct', 0):.0f}% winners, average {st.get('expectancy_r', 0):+.2f}R per trade, "
            f"{st.get('cagr_pct', 0):+.1f}% a year, worst drop {st.get('max_drawdown_pct', 0):.0f}%"
            + (f" (S&P 500 {st['benchmark_return_pct']:+.0f}% total)" if st.get("benchmark_return_pct") is not None else "")
            + "." + (" These rules lost money after costs: treat every setup as unproven."
                     if (st.get("total_return_pct") or 0) <= 0 else ""))


# ----------------------------------------------------------------------------- phone text
def setups_message(df: pd.DataFrame, pot: Pot | None, bt: dict | None, limit: int = 4):
    from invterm.alerts.notify import Message

    fresh = df[~df["already_in_book"]] if len(df) else df
    if not len(fresh):
        return None
    lines = []
    for r in fresh.head(limit).to_dict("records"):
        size = (f", buy ~£{r['size_cost_gbp']:,.0f} (risk £{r['size_risk_gbp']:,.0f})"
                if r.get("size_cost_gbp") else (f", plan size ~£{r['size_plan_cost_gbp']:,.0f} (no free cash yet)"
                                                if r.get("size_plan_cost_gbp") else ""))
        earn = f" ⚠ earnings {r['earnings']}" if r.get("earnings") else ""
        lines.append(f"{r['ticker']} {r['setup']}: entry ~{r['entry']:,.2f}, stop {r['stop']:,.2f}, "
                     f"target {r['target']:,.2f}{size}{earn}")
    slots = f"{pot.slots} slot(s) free, £{pot.free:,.0f} cash." if pot else ""
    short = f"{len(fresh)} swing setup(s). " + "; ".join(x.split(":")[0] for x in lines)
    detail = ("\n".join(lines) + f"\n\n{slots}\n{expectation_line(bt)}\nBuy at the next open only if price is still "
              "near the entry and the stop is set the moment you buy. Research only. Nothing was traded.")
    return Message("Swing setups", short[:180], detail, priority=4)
