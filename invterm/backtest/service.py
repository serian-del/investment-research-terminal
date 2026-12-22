"""Load data for a backtest from the DataService, run it, and store the result."""
from __future__ import annotations

import json
from datetime import date, timedelta

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.backtest.engine import (BacktestResult, CostModel, RiskParams, SwingParams, WalkForwardResult,
                                     run_backtest, walk_forward)
from invterm.db import models as m
from invterm.providers.base import ProviderError
from invterm.providers.markets import exchange_for


def load_inputs(s: Session, ds, tickers: list[str], start: date, end: date, base: str = "GBP",
                warmup_days: int = 420) -> dict:
    prices, currencies, names, fx, errors = {}, {}, {}, {}, []
    for t in tickers:
        try:
            df, prov, _ = ds.get_history(t, start=start - timedelta(days=warmup_days))
        except ProviderError as exc:
            errors.append(f"{t}: {exc}")
            continue
        if len(df) < 60:
            errors.append(f"{t}: not enough history")
            continue
        prices[t] = df[["open", "high", "low", "close", "volume"]].dropna()
        ex = exchange_for(t)
        currencies[t] = (prov.currency if prov and prov.currency else None) or (ex.currency if ex else base)
        sec = s.get(m.Security, t)
        names[t] = sec.name if sec else None
    for ccy in sorted(set(currencies.values()) - {base}):
        series = None
        for p in getattr(ds, "fx_providers", []):
            if hasattr(p, "get_series"):
                try:
                    series = p.get_series(ccy, base, start - timedelta(days=10), end)
                    break
                except Exception:  # noqa: BLE001
                    continue
        if series is None or series.empty:
            try:
                series = ds.fx_rate(ccy, base).rate  # constant: flagged in the result notes
            except ProviderError:
                errors.append(f"no FX for {ccy}->{base}")
                continue
        fx[ccy] = series
    bench = None
    try:
        b, _, _ = ds.get_history("SPY", start=start - timedelta(days=10))
        bench = b["close"] if len(b) else None
    except ProviderError:
        pass
    return {"prices": prices, "currencies": currencies, "names": names, "fx_to_base": fx, "errors": errors,
            "benchmark": bench}


def _jsonable_trades(df: pd.DataFrame) -> list:
    return json.loads(df.to_json(orient="records", date_format="iso")) if len(df) else []


def save_run(s: Session, kind: str, res: BacktestResult | WalkForwardResult, params: dict) -> m.BacktestRun:
    if isinstance(res, WalkForwardResult):
        eq, tr, stats, folds, notes = res.oos_equity, res.oos_trades, res.oos_stats, res.folds, res.notes
    else:
        eq, tr, stats, folds, notes = res.equity, res.trades, res.stats, None, res.notes
    row = m.BacktestRun(kind=kind, params=json.loads(json.dumps(params, default=str)), stats=stats,
                        trades=_jsonable_trades(tr), equity={str(k.date()): round(float(v), 2) for k, v in eq.items()},
                        folds=json.loads(json.dumps(folds, default=str)) if folds else None, notes=notes)
    s.add(row)
    s.flush()
    return row


def run_and_store(s: Session, ds, tickers: list[str], start: date, end: date, initial_capital: float,
                  mode: str = "single", params: SwingParams | None = None, risk: RiskParams | None = None,
                  costs: CostModel | None = None, membership=None) -> tuple[m.BacktestRun, object, dict]:
    inp = load_inputs(s, ds, tickers, start, end)
    if not inp["prices"]:
        raise ValueError("no price history for any ticker: " + "; ".join(inp["errors"][:5]))
    kw = dict(risk=risk, costs=costs, fx_to_base=inp["fx_to_base"], currencies=inp["currencies"],
              membership=membership, names=inp["names"])
    if mode == "walk_forward":
        res = walk_forward(inp["prices"], start, end, initial_capital=initial_capital, **kw)
    else:
        res = run_backtest(inp["prices"], start, end, initial_capital, params=params, benchmark=inp["benchmark"], **kw)
    if inp["errors"]:
        res.notes.append("data problems: " + "; ".join(inp["errors"][:10]))
    if getattr(ds, "using_sample_data", False):
        res.notes.insert(0, "SAMPLE DATA: synthetic prices; results are meaningless for decisions.")
    row = save_run(s, mode, res, {"tickers": tickers, "start": str(start), "end": str(end),
                                  "initial_capital": initial_capital, "mode": mode,
                                  "params": (params.__dict__ if params else None)})
    return row, res, inp


def recent_runs(s: Session, limit: int = 20) -> list[m.BacktestRun]:
    return list(s.scalars(select(m.BacktestRun).order_by(m.BacktestRun.created_at.desc()).limit(limit)))
