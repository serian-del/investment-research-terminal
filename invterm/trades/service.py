"""Trade journal: actual and hypothetical trades, kept in separate tables and
never mixed in any statistic.

Stops: the initial stop is fixed at entry. A stop can be tightened freely; moving
it further from the price needs a written reason, is flagged in the stop
history, and is counted in the statistics so the habit is visible.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.db import models as m
from invterm.providers.markets import region_for

KINDS = {"actual": m.ActualTrade, "hypothetical": m.HypotheticalTrade}


class TradeError(ValueError):
    pass


def _model(kind: str):
    if kind not in KINDS:
        raise TradeError("kind must be 'actual' or 'hypothetical'")
    return KINDS[kind]


def open_trade(s: Session, kind: str, ticker: str, strategy: str, entry_date: date, entry_price: float,
               shares: float, currency: str, stop: float | None = None, target: float | None = None,
               fees: float = 0.0, entry_fx_to_base: float | None = None, thesis: str | None = None,
               recommendation_id: int | None = None, score_at_entry: float | None = None,
               origin: str = "manual"):
    if entry_price is None or entry_price <= 0 or shares is None or shares <= 0:
        raise TradeError("entry price and shares must be positive")
    if stop is not None and stop >= entry_price:
        raise TradeError("stop must be below the entry price for a long trade")
    if strategy not in ("long_term", "swing"):
        raise TradeError("strategy must be long_term or swing")
    cls = _model(kind)
    kw = dict(ticker=ticker.upper(), strategy=strategy, market=region_for(ticker.upper()), entry_date=entry_date,
              entry_price=entry_price, shares=shares, currency=currency.upper(), stop=stop, initial_stop=stop,
              target=target, fees=fees or 0.0, entry_fx_to_base=entry_fx_to_base, thesis=thesis,
              recommendation_id=recommendation_id, score_at_entry=score_at_entry,
              stop_history=[{"at": datetime.now(timezone.utc).isoformat(), "stop": stop, "reason": "initial"}])
    if cls is m.HypotheticalTrade:
        kw["origin"] = origin
    t = cls(**kw)
    s.add(t)
    s.flush()
    return t


def move_stop(s: Session, trade, new_stop: float, reason: str = "", last_price: float | None = None):
    """Tighten freely. Loosening (moving the stop further away) needs a written
    reason and is flagged; it can never go below the initial stop."""
    if trade.status != "OPEN":
        raise TradeError("trade is closed")
    if last_price is not None and new_stop >= last_price:
        raise TradeError("stop must be below the current price")
    loosen = trade.stop is not None and new_stop < trade.stop
    if loosen:
        if len((reason or "").strip()) < 10:
            raise TradeError("moving a stop further away needs a written reason (and is recorded as such). "
                             "It must not be moved just to avoid recording a loss.")
        if trade.initial_stop is not None and new_stop < trade.initial_stop:
            raise TradeError("a stop cannot be moved below the initial stop set at entry")
    hist = list(trade.stop_history or [])
    hist.append({"at": datetime.now(timezone.utc).isoformat(), "stop": new_stop, "from": trade.stop,
                 "reason": reason or "tightened", "loosened": loosen})
    trade.stop_history = hist
    trade.stop = new_stop
    s.flush()
    return trade


def close_trade(s: Session, trade, exit_date: date, exit_price: float, reason: str,
                exit_fx_to_base: float | None = None, extra_fees: float = 0.0):
    if trade.status != "OPEN":
        raise TradeError("trade already closed")
    if exit_price is None or exit_price <= 0:
        raise TradeError("exit price must be positive")
    if exit_date < trade.entry_date:
        raise TradeError("exit date is before entry date")
    trade.exit_date, trade.exit_price, trade.exit_reason = exit_date, exit_price, reason
    trade.exit_fx_to_base = exit_fx_to_base
    trade.fees = (trade.fees or 0.0) + (extra_fees or 0.0)
    trade.status = "CLOSED"
    s.flush()
    return trade


def trades_frame(s: Session, kind: str) -> pd.DataFrame:
    cls = _model(kind)
    rows = s.scalars(select(cls).order_by(cls.entry_date)).all()
    recs = []
    for t in rows:
        risk = (t.entry_price - t.initial_stop) * t.shares if t.initial_stop else None
        pl = ((t.exit_price - t.entry_price) * t.shares - (t.fees or 0.0)) if t.exit_price is not None else None
        fx = t.exit_fx_to_base or t.entry_fx_to_base
        recs.append({
            "id": t.id, "ticker": t.ticker, "strategy": t.strategy, "market": t.market, "status": t.status,
            "entry_date": t.entry_date, "entry_price": t.entry_price, "shares": t.shares, "currency": t.currency,
            "stop": t.stop, "initial_stop": t.initial_stop, "target": t.target, "exit_date": t.exit_date,
            "exit_price": t.exit_price, "exit_reason": t.exit_reason, "fees": t.fees,
            "pl": pl, "pl_base": pl * fx if pl is not None and fx else None, "fx_used": fx,
            "return_pct": (pl / (t.entry_price * t.shares) * 100) if pl is not None else None,
            "r_multiple": (pl / risk) if pl is not None and risk else None,
            "hold_days": ((t.exit_date or date.today()) - t.entry_date).days,
            "score_at_entry": t.score_at_entry,
            "stop_loosened": sum(1 for h in (t.stop_history or []) if h.get("loosened")),
            "origin": getattr(t, "origin", None), "thesis": t.thesis,
        })
    return pd.DataFrame(recs)


@dataclass
class TradeStats:
    kind: str
    n_closed: int
    n_open: int
    win_rate: float | None = None
    avg_win_pct: float | None = None
    avg_loss_pct: float | None = None
    profit_factor: float | None = None
    avg_hold_days: float | None = None
    total_return_pct: float | None = None      # sum of P/L over sum of capital deployed
    max_drawdown_pct: float | None = None      # of cumulative closed-trade P/L, % of capital deployed
    expectancy_r: float | None = None
    stops_loosened: int = 0
    by_strategy: pd.DataFrame | None = None
    by_market: pd.DataFrame | None = None
    by_score: pd.DataFrame | None = None
    notes: list[str] = field(default_factory=list)


def _group(df: pd.DataFrame, col: str) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()
    g = df.groupby(col, observed=True)
    return pd.DataFrame({"trades": g.size(), "win_rate_%": g["return_pct"].apply(lambda r: (r > 0).mean() * 100),
                         "avg_return_%": g["return_pct"].mean(), "total_pl": g["pl"].sum()}).round(2)


def trade_stats(df: pd.DataFrame, kind: str, base_currency: str = "GBP") -> TradeStats:
    """Statistics for ONE kind of trade. Call separately for actual and hypothetical."""
    if not df.empty and "kind" in df and df["kind"].nunique() > 1:
        raise TradeError("actual and hypothetical trades must not be combined")
    closed = df[df["status"] == "CLOSED"].copy() if not df.empty else df
    st = TradeStats(kind, len(closed), int((df["status"] == "OPEN").sum()) if not df.empty else 0)
    if closed.empty:
        st.notes.append("no closed trades yet")
        return st
    r = closed["return_pct"]
    wins, losses = closed[r > 0], closed[r <= 0]
    st.win_rate = round(len(wins) / len(closed) * 100, 1)
    st.avg_win_pct = round(wins["return_pct"].mean(), 2) if len(wins) else None
    st.avg_loss_pct = round(losses["return_pct"].mean(), 2) if len(losses) else None
    st.avg_hold_days = round(closed["hold_days"].mean(), 1)
    # Money totals need one currency. Trades all in one currency are summed as they are; otherwise each is
    # converted with the FX rate recorded on it, and a trade with no recorded rate is left out (and said so).
    capital_native = closed["entry_price"] * closed["shares"]
    if closed["currency"].nunique() <= 1:
        money, capital_each = closed["pl"], capital_native
    else:
        fx = closed["fx_used"] if "fx_used" in closed else pd.Series(np.nan, index=closed.index)
        fx = fx.where(closed["currency"] != base_currency, 1.0)
        money, capital_each = closed["pl"] * fx, capital_native * fx
        missing = int(money.isna().sum())
        if missing:
            st.notes.append(f"{missing} closed trade(s) in another currency have no FX rate recorded: they count in "
                            "the win rate and averages but not in profit factor, total return or drawdown")
        else:
            st.notes.append(f"money totals converted to {base_currency} at the FX rate recorded on each trade")
    closed = closed.assign(pl=money)  # grouped totals below use the same single-currency figures
    ok = money.notna()
    money, capital_each = money[ok], capital_each[ok]
    gl = -money[money <= 0].sum()
    st.profit_factor = round(money[money > 0].sum() / gl, 2) if gl > 0 else None
    capital = capital_each.sum()
    st.total_return_pct = round(money.sum() / capital * 100, 2) if capital else None
    eq = money.reindex(closed.sort_values("exit_date").index).dropna().cumsum()
    peak = np.maximum.accumulate(np.concatenate([[0.0], eq.to_numpy()]))[1:]
    st.max_drawdown_pct = round(float((eq - peak).min()) / capital * 100, 2) if capital and len(eq) else None
    if closed["r_multiple"].notna().any():
        st.expectancy_r = round(float(closed["r_multiple"].mean()), 2)
    st.stops_loosened = int(df["stop_loosened"].sum())
    st.by_strategy = _group(closed, "strategy")
    st.by_market = _group(closed, "market")
    if closed["score_at_entry"].notna().any():
        c2 = closed.copy()
        c2["score_band"] = pd.cut(c2["score_at_entry"], [0, 50, 70, 85, 100.01],
                                  labels=["<50", "50-69", "70-84", "85+"], right=False)
        st.by_score = _group(c2, "score_band")
    if len(closed) < 20:
        st.notes.append(f"only {len(closed)} closed trades: statistics are not yet meaningful")
    return st
