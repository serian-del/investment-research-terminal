"""Holding-by-holding review and portfolio-level recommendations.

For each holding: which score applies (by its timeframe/category), the research
label, and a *portfolio action* (ADD / HOLD / TRIM / EXIT) that also accounts for
position size, deteriorating scores, valuation, technical breakdown, and better
alternatives. A long-term holding is not exited for short-term weakness alone.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.db import models as m
from invterm.db.session import get_setting
from invterm.portfolio.valuation import PortfolioValuation
from invterm.research.analyzer import StockAnalysis

ACTION_FROM_LABEL = {"STRONG BUY": "ADD", "BUY": "ADD", "HOLD": "HOLD", "REDUCE": "TRIM", "SELL": "EXIT"}


def strategy_for_holding(category: str | None, timeframe: str | None) -> str:
    category = category if isinstance(category, str) else ""
    timeframe = timeframe if isinstance(timeframe, str) else ""
    if (category or "").lower().startswith("swing") or (timeframe or "").lower().startswith("swing"):
        return "swing"
    return "long_term"


@dataclass
class HoldingReview:
    ticker: str
    strategy: str
    score: float | None
    label: str | None
    confidence: str | None
    action: str
    reasons: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    score_change: float | None = None
    better_alternatives: list[str] = field(default_factory=list)
    suggested_category: str | None = None


def previous_score(s: Session, ticker: str, strategy: str, before_id: int | None) -> float | None:
    q = select(m.StockScore).where(m.StockScore.ticker == ticker, m.StockScore.strategy == strategy)
    if before_id:
        q = q.where(m.StockScore.id < before_id)
    rows = list(s.scalars(q.order_by(m.StockScore.scored_at.asc()).limit(1)))  # first ever score = baseline
    return rows[0].total if rows else None


def suggest_category(sa: StockAnalysis) -> str:
    st = set(sa.styles)
    mcap = sa.fm.values.get("market_cap") if sa.fm else None
    if "Quality compounder" in st:
        return "Long-term core"
    if "Dividend" in st:
        return "Dividend"
    if "Growth" in st:
        return "Growth"
    if "Small-cap growth" in st:
        return "Speculative"
    if "Value" in st:
        return "Value"
    if sa.fm is None or (sa.fm.values.get("free_cash_flow") or 0) < 0 or (mcap and mcap < 1e9):
        return "Speculative"
    return "Long-term core"


def review_holding(s: Session, sa: StockAnalysis, row: pd.Series, limits: dict,
                   alternatives: pd.DataFrame | None = None) -> HoldingReview:
    from invterm.providers.markets import is_fund, tracked_index

    if is_fund(row.get("name") or sa.name, sa.profile.get("quote_type")):
        return _review_fund(sa, row, tracked_index(row.get("name") or sa.name))
    strat = strategy_for_holding(row.get("category"), row.get("timeframe"))
    sc = sa.swing_score if strat == "swing" else sa.lt_score
    if sc is None:  # fall back to the other framework rather than inventing a view
        sc = sa.lt_score or sa.swing_score
        strat = sc.strategy if sc else strat
    rv = HoldingReview(sa.ticker, strat, sc.total if sc else None, sc.label if sc else None,
                       sc.confidence if sc else None, "HOLD", suggested_category=suggest_category(sa))
    if sc is None:
        rv.action = "REVIEW"
        rv.reasons.append("insufficient data to score this holding")
        return rv
    action = ACTION_FROM_LABEL.get(sc.label, "HOLD")
    rv.reasons.append(f"{strat.replace('_', '-')} score {sc.total:.0f}/100 ({sc.label}, {sc.confidence} confidence)")
    prev = previous_score(s, sa.ticker, strat, sa.score_ids.get(strat))
    if prev is not None:
        rv.score_change = round(sc.total - prev, 1)
        if rv.score_change <= -15:
            rv.flags.append(f"score fell {abs(rv.score_change):.0f} points since first assessed: re-check the thesis")
    alloc = row.get("allocation_pct")
    if alloc is not None and alloc == alloc and alloc > limits["max_single_stock_pct"]:
        rv.flags.append(f"position is {alloc:.1f}% of the portfolio, above the {limits['max_single_stock_pct']:.0f}% limit")
        if action in ("ADD", "HOLD"):
            action = "TRIM"
            rv.reasons.append("trim to the single-stock limit regardless of score (concentration risk)")
    if sa.valuation and sa.valuation.upside is not None and sa.valuation.upside < -0.25 and strat == "long_term":
        rv.flags.append(f"valuation stretched: model fair value {sa.valuation.upside:+.0%} vs price")
        if action == "ADD":
            action = "HOLD"
            rv.reasons.append("don't add at this valuation even though the business scores well")
    d = sa.daily
    if d is not None and d.signals.get("breakdown_risk"):
        rv.flags.append("technical breakdown risk (below support / 200-day average)")
        if strat == "swing" and action != "EXIT":
            action = "EXIT" if d.signals.get("breakdown") else "TRIM"
            rv.reasons.append("swing position: technical stop conditions apply")
    if sa.fm is not None:
        concerns = [c for c in sa.fm.concerns if any(k in c for k in ("deteriorating", "shrinking", "negative", "not covered", "dilution"))]
        if concerns:
            rv.flags.append("fundamental concerns: " + "; ".join(concerns[:3]))
    if strat == "long_term" and action == "EXIT" and sc.confidence == "low":
        action = "REVIEW"
        rv.reasons.append("score points to exit but evidence is thin: review the thesis before selling")
    if alternatives is not None and not alternatives.empty and sa.profile.get("sector"):
        col = "lt_score" if strat == "long_term" else "swing_score"
        peers = alternatives[(alternatives["sector"] == sa.profile.get("sector")) & (~alternatives["held"].fillna(False))
                             & (alternatives[col] >= sc.total + 15)]
        conf_col = "lt_confidence" if strat == "long_term" else "swing_confidence"
        if conf_col in peers:
            peers = peers[peers[conf_col].isin(["high", "medium"])]
        for _, p in peers.sort_values(col, ascending=False).head(3).iterrows():
            rv.better_alternatives.append(f"{p['ticker']} ({p[col]:.0f} vs {sc.total:.0f})")
        if rv.better_alternatives and action in ("HOLD", "TRIM"):
            rv.flags.append("higher-scoring alternatives in the same sector: " + ", ".join(rv.better_alternatives))
    rv.action = action
    return rv


def _review_fund(sa: StockAnalysis, row: pd.Series, index: str | None) -> HoldingReview:
    """Diversified index funds are not scored like companies (no earnings, margins or
    moat of their own). They are held unless something specific argues otherwise."""
    rv = HoldingReview(sa.ticker, "index_fund", None, "HOLD", None, "HOLD", suggested_category="Long-term core")
    rv.reasons.append(f"diversified index fund{' tracking the ' + index if index else ''}: company scores do not apply")
    d = sa.daily
    if d is not None and d.values.get("sma200") and d.price:
        rel = d.price / d.values["sma200"] - 1
        rv.reasons.append(f"price {rel:+.1%} vs its 200-day average ({d.trend} trend)")
        if rel < -0.05:
            rv.flags.append("below its 200-day average: a weak market phase, not a reason by itself to sell a "
                            "long-term index holding")
    return rv


def record_portfolio_actions(s: Session, reviews: list[HoldingReview], analyses: dict[str, StockAnalysis]) -> None:
    """Store the held-position action as a new recommendation row (history is kept)."""
    for rv in reviews:
        sa = analyses.get(rv.ticker)
        if sa is None or (rv.score is None and rv.strategy != "index_fund"):
            continue
        lv = sa.swing_levels if rv.strategy == "swing" else sa.lt_levels
        # A position already held is reviewed from today's price, not from a hypothetical entry.
        stop = (lv or {}).get("holder_review") or (lv or {}).get("stop")
        s.add(m.Recommendation(
            ticker=rv.ticker, strategy=rv.strategy, label=rv.label, portfolio_action=rv.action, is_held=True,
            score_id=sa.score_ids.get(rv.strategy), score=rv.score, price_at_rec=sa.price, currency=sa.currency,
            ideal_entry=(lv or {}).get("ideal_entry"), entry_low=(lv or {}).get("entry_low"),
            entry_high=(lv or {}).get("entry_high"), target=(lv or {}).get("target"), stop=stop,
            risk_reward=(lv or {}).get("risk_reward"), rationale="; ".join(rv.reasons),
            detail={"flags": rv.flags, "confidence": rv.confidence, "score_change": rv.score_change,
                    "alternatives": rv.better_alternatives, "kind": "portfolio_review"}))
    s.flush()


# ----------------------------------------------------------------------------- cash and allocation
@dataclass
class CashRecommendation:
    target_cash_pct: float
    current_cash_pct: float
    reasons: list[str]


def recommend_cash(valuation: PortfolioValuation, opportunities: pd.DataFrame | None, market_below_200d: bool | None,
                   limits: dict, risk_flags: int = 0) -> CashRecommendation:
    """Cash is a position. More cash when there are few qualified ideas, when the
    market trend is down, or when the portfolio already breaches risk limits."""
    base = max(limits.get("min_cash_pct", 5.0), 5.0)
    reasons = [f"floor {base:.0f}% for flexibility"]
    target = base
    n_ok = 0
    if opportunities is not None and not opportunities.empty:
        ok = opportunities[(opportunities.get("lt_label").isin(["BUY", "STRONG BUY"]) |
                            opportunities.get("swing_label").isin(["BUY", "STRONG BUY"]))]
        n_ok = len(ok[~ok["held"].fillna(False)]) if "held" in ok else len(ok)
    if n_ok == 0:
        target += 15
        reasons.append("no new opportunities currently meet the buy criteria: holding cash is preferable to forcing trades")
    elif n_ok < 3:
        target += 7.5
        reasons.append(f"only {n_ok} qualified new opportunit{'y' if n_ok == 1 else 'ies'}")
    if market_below_200d:
        target += 10
        reasons.append("benchmark below its 200-day average (weaker market regime)")
    if risk_flags:
        target += 5
        reasons.append(f"{risk_flags} portfolio risk limit breach(es) to resolve first")
    target = float(min(target, 40.0))
    cur = valuation.cash_base / valuation.total_base * 100 if valuation.total_base else 0.0
    return CashRecommendation(round(target, 1), round(cur, 1), reasons)


def optimise_weights(rets: pd.DataFrame, scores: dict[str, float], limits: dict, invest_pct: float,
                     method: str = "score_tilted_min_var") -> pd.Series:
    """Suggested weights for current holdings (a starting point for judgement, not an instruction).

    min variance subject to: weights >= 0, each <= single-stock limit, sum = invest_pct.
    The score tilt adds a penalty for holding low-scoring names.
    """
    cols = [c for c in rets.columns if rets[c].notna().sum() > 60]
    r = rets[cols].fillna(0)
    n = len(cols)
    if n == 0:
        return pd.Series(dtype=float)
    cov = r.cov().to_numpy() * 252
    cap = limits["max_single_stock_pct"] / 100
    total = invest_pct / 100
    if cap * n < total:
        cap = total / n
    sc = np.array([scores.get(c, 50.0) for c in cols]) / 100.0

    def obj(w):
        var = w @ cov @ w
        if method == "min_var":
            return var
        return var - 0.02 * float(w @ sc)

    w0 = np.full(n, total / n)
    res = minimize(obj, w0, method="SLSQP", bounds=[(0, cap)] * n,
                   constraints=[{"type": "eq", "fun": lambda w: w.sum() - total}],
                   options={"maxiter": 500, "ftol": 1e-10})
    w = res.x if res.success else w0
    return pd.Series(np.round(w * 100, 2), index=cols)


def portfolio_limits(s: Session) -> dict:
    return dict(get_setting(s, "risk_limits"))
