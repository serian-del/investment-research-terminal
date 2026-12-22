"""One call that produces the full portfolio intelligence picture."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd
from sqlalchemy.orm import Session

from invterm.portfolio import analysis as pa
from invterm.portfolio.performance import take_snapshot
from invterm.portfolio.service import active_holdings
from invterm.portfolio.valuation import PortfolioValuation, value_portfolio
from invterm.providers.base import ProviderError
from invterm.research.analyzer import StockAnalysis, analyze
from invterm.research.screener import latest_screen_table
from invterm.risk.portfolio_risk import RiskReport, analyse_portfolio, returns_matrix


@dataclass
class PortfolioReview:
    valuation: PortfolioValuation
    reviews: list[pa.HoldingReview]
    analyses: dict[str, StockAnalysis]
    risk: RiskReport
    cash: pa.CashRecommendation
    suggested_weights: pd.Series | None
    market_regime: dict
    notes: list[str] = field(default_factory=list)


def market_regime(ds, ticker: str = "SPY") -> dict:
    try:
        df, _, _ = ds.get_history(ticker, start=date.today() - timedelta(days=400))
    except ProviderError:
        return {"ticker": ticker, "below_200d": None}
    if len(df) < 200:
        return {"ticker": ticker, "below_200d": None}
    c = df["close"]
    sma200 = c.rolling(200).mean().iloc[-1]
    return {"ticker": ticker, "below_200d": bool(c.iloc[-1] < sma200), "pct_vs_200d": float(c.iloc[-1] / sma200 - 1)}


def run_portfolio_review(s: Session, ds, persist: bool = True, analyse_holdings: bool = True) -> PortfolioReview:
    limits = pa.portfolio_limits(s)
    v = value_portfolio(s, ds)
    held = {h.ticker for h in active_holdings(s)}
    analyses: dict[str, StockAnalysis] = {}
    if analyse_holdings:
        for t in held:
            try:
                analyses[t] = analyze(s, ds, t, persist=persist, held_tickers=held)
            except Exception as exc:  # noqa: BLE001
                v.issues.append(f"{t}: analysis failed ({type(exc).__name__}: {exc})")
        v = value_portfolio(s, ds)  # sectors may have been filled in by analysis
    alts = latest_screen_table(s)
    if not alts.empty:
        alts["held"] = alts["ticker"].isin(held)
    reviews = []
    for _, row in v.holdings.iterrows():
        sa = analyses.get(row["ticker"])
        if sa is None:
            continue
        rv = pa.review_holding(s, sa, row, limits, alts)
        reviews.append(rv)
        h = next((x for x in active_holdings(s) if x.ticker == row["ticker"]), None)
        if h is not None and h.category_source != "user" and rv.suggested_category:
            h.category = rv.suggested_category  # auto category; user edits always win
    if persist:
        pa.record_portfolio_actions(s, reviews, analyses)
    regime = market_regime(ds)
    from invterm.research.analyzer import benchmark_series

    bench = None
    try:
        bench, _ = benchmark_series(ds, "SPY", date.today() - timedelta(days=400))
    except Exception:  # noqa: BLE001
        pass
    risk = analyse_portfolio(v, ds, limits, bench)
    cash = pa.recommend_cash(v, alts, regime.get("below_200d"), limits, len(risk.concentration))
    weights = None
    if len(v.holdings) >= 2:
        rets = returns_matrix(ds, list(v.holdings["ticker"]))
        if not rets.empty:
            scores = {r.ticker: r.score for r in reviews if r.score is not None}
            weights = pa.optimise_weights(rets, scores, limits, 100 - cash.target_cash_pct)
    if persist and v.total_base:
        take_snapshot(s, v)
    notes = ["Suggested weights are a mathematical starting point (risk vs score) within your limits; "
             "they ignore taxes and trading costs and are not instructions."]
    n_funds = sum(1 for r in reviews if r.strategy == "index_fund")
    if not n_funds and weights is not None and len(weights) and limits["max_single_stock_pct"] * len(weights) < 100 - cash.target_cash_pct:
        notes.append(f"With only {len(weights)} holdings the invested share cannot stay within the "
                     f"{limits['max_single_stock_pct']:.0f}% single-stock limit; more holdings or more cash would fix this.")
    return PortfolioReview(v, reviews, analyses, risk, cash, weights, regime, notes)
