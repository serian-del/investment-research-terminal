"""Goal projection: a range of outcomes, never a single promise.

Two ways to model returns, both shown with their assumptions:
  assumptions - lognormal monthly returns from an annual return and volatility you can edit
  history     - block bootstrap of real monthly returns of a proxy index fund (default VT)
Values are in today's money when the return is a real (after-inflation) return.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

DEFAULT_REAL_RETURN = 5.0   # % a year after inflation: a modelling assumption, edit it
DEFAULT_VOLATILITY = 16.0   # % a year: a modelling assumption for a mostly-equity portfolio, edit it


@dataclass
class Projection:
    months: int
    percentiles: pd.DataFrame          # index = month end dates, columns p10 p25 p50 p75 p90 contributed
    prob_reach: float | None
    final: dict
    method: str
    assumptions: dict
    notes: list[str] = field(default_factory=list)


def _months_between(a: date, b: date) -> int:
    return max(1, (b.year - a.year) * 12 + (b.month - a.month))


def simulate(start_value: float, monthly: float, months: int, *, annual_return: float = DEFAULT_REAL_RETURN,
             annual_vol: float = DEFAULT_VOLATILITY, paths: int = 5000, seed: int = 7,
             monthly_returns: np.ndarray | None = None, block: int = 12) -> np.ndarray:
    """Return an array (paths, months+1) of portfolio values."""
    rng = np.random.default_rng(seed)
    if monthly_returns is not None and len(monthly_returns) >= block * 3:
        r = np.asarray(monthly_returns, float)
        n_blocks = int(np.ceil(months / block))
        starts = rng.integers(0, len(r) - block + 1, size=(paths, n_blocks))
        rets = np.concatenate([r[starts[:, j][:, None] + np.arange(block)] for j in range(n_blocks)], axis=1)[:, :months]
    else:
        mu = np.log1p(annual_return / 100) / 12
        sig = annual_vol / 100 / np.sqrt(12)
        rets = np.expm1(rng.normal(mu - sig ** 2 / 2, sig, size=(paths, months)))
    vals = np.empty((paths, months + 1))
    vals[:, 0] = start_value
    for t in range(months):
        vals[:, t + 1] = (vals[:, t] + monthly) * (1 + rets[:, t])
    return vals


def project(start_value: float, monthly: float, target: float | None, target_date: date, *,
            today: date | None = None, method: str = "assumptions", annual_return: float = DEFAULT_REAL_RETURN,
            annual_vol: float = DEFAULT_VOLATILITY, monthly_returns: np.ndarray | None = None,
            paths: int = 5000, seed: int = 7) -> Projection:
    if start_value is None or start_value < 0:
        raise ValueError("starting value is needed (from your portfolio, never assumed)")
    today = today or date.today()
    n = _months_between(today, target_date)
    notes = []
    mr = None
    if method == "history":
        if monthly_returns is None or len(monthly_returns) < 36:
            notes.append("not enough history for the proxy: used the assumptions instead")
            method = "assumptions"
        else:
            mr = np.asarray(monthly_returns, float)
    vals = simulate(start_value, monthly, n, annual_return=annual_return, annual_vol=annual_vol, paths=paths,
                    seed=seed, monthly_returns=mr)
    idx = pd.date_range(pd.Timestamp(today).to_period("M").to_timestamp("M"), periods=n + 1, freq="ME")
    pct = pd.DataFrame({f"p{q}": np.percentile(vals, q, axis=0) for q in (10, 25, 50, 75, 90)}, index=idx)
    pct["contributed"] = start_value + monthly * np.arange(n + 1)
    prob = float((vals[:, -1] >= target).mean()) if target else None
    a = {"method": method, "paths": paths, "months": n}
    if method == "assumptions":
        a |= {"annual_real_return_pct": annual_return, "annual_volatility_pct": annual_vol}
    else:
        a |= {"history_months": len(mr), "block_months": 12,
              "historical_cagr_pct": round(((1 + mr).prod() ** (12 / len(mr)) - 1) * 100, 2)}
    final = {k: float(pct[k].iloc[-1]) for k in pct.columns}
    return Projection(n, pct, prob, final, method, a, notes)


def required_monthly(start_value: float, target: float, target_date: date, confidence: float = 0.5, **kw) -> float | None:
    """Smallest monthly amount that reaches `target` in `confidence` of simulated paths (bisection)."""
    lo, hi = 0.0, max(target, 1.0)
    p = project(start_value, hi, target, target_date, **kw).prob_reach
    if p is None or p < confidence:
        return None
    if project(start_value, 0.0, target, target_date, **kw).prob_reach >= confidence:
        return 0.0
    for _ in range(30):
        mid = (lo + hi) / 2
        if project(start_value, mid, target, target_date, **kw).prob_reach >= confidence:
            hi = mid
        else:
            lo = mid
    return round(hi, 0)


def proxy_monthly_returns(ds, ticker: str = "VT", years: int = 25, inflation_pct: float = 2.5) -> tuple[np.ndarray | None, str]:
    """Monthly real returns of a proxy fund's price history (price only; dividends excluded, so slightly low)."""
    from datetime import timedelta

    df, prov, _ = ds.get_history(ticker, start=date.today() - timedelta(days=365 * years))
    if df is None or df.empty:
        return None, f"no history for {ticker}"
    m = df["close"].resample("ME").last().pct_change().dropna()
    real = (1 + m) / (1 + inflation_pct / 100) ** (1 / 12) - 1
    return real.to_numpy(), (f"{ticker} monthly price returns {m.index[0]:%Y-%m}–{m.index[-1]:%Y-%m} "
                             f"less {inflation_pct}% inflation; dividends not included")
