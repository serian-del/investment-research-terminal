"""Weighted 0-100 scoring for long-term and swing strategies.

How missing data is handled (deliberately conservative):
* A category that is NOT RELEVANT (e.g. dividend quality for a company that
  doesn't pay one) is dropped and its weight redistributed proportionally.
  This is listed in the result's `weight_adjustments`.
* A category that IS relevant but has NO DATA scores 0.30 of its weight
  ("insufficient evidence"), which is below neutral, and lowers coverage and
  therefore confidence. Missing data can never raise a score.
* Within a category, the sub-score is the mean of the available rules, scaled
  by how many of the category's rules had data (partial evidence is shrunk
  toward 0.30).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from invterm.analysis.fundamentals import FundamentalMetrics
from invterm.analysis.technicals import TechnicalSnapshot
from invterm.analysis.valuation import ValuationSummary
from invterm.defaults import LONG_TERM_WEIGHTS, RECOMMENDATION_THRESHOLDS, SWING_WEIGHTS

INSUFFICIENT = 0.30


def band(x: float | None, lo: float, hi: float, invert: bool = False) -> float | None:
    """Linear 0..1 between lo and hi (clipped). invert: lower is better."""
    if x is None or x != x:
        return None
    t = (x - lo) / (hi - lo) if hi != lo else 0.0
    t = float(np.clip(t, 0.0, 1.0))
    return 1.0 - t if invert else t


@dataclass
class CategoryResult:
    name: str
    weight: float
    score: float | None = None  # 0..1
    relevant: bool = True
    evidence: list[str] = field(default_factory=list)
    weaknesses: list[str] = field(default_factory=list)
    rules_total: int = 0
    rules_with_data: int = 0
    proxy: bool = False

    @property
    def coverage(self) -> float:
        return self.rules_with_data / self.rules_total if self.rules_total else 0.0


@dataclass
class ScoreResult:
    ticker: str
    strategy: str
    total: float
    label: str
    confidence: str
    coverage: float
    categories: dict[str, CategoryResult]
    evidence: list[str]
    weaknesses: list[str]
    weights_used: dict[str, float]
    weight_adjustments: list[str]
    data_notes: list[str] = field(default_factory=list)

    def categories_dict(self) -> dict:
        return {k: {"weight": c.weight, "score": None if c.score is None else round(c.score * 100, 1),
                    "points": None if c.score is None else round(c.score * self.weights_used.get(k, 0), 2),
                    "relevant": c.relevant, "coverage": round(c.coverage, 2), "proxy": c.proxy}
                for k, c in self.categories.items()}


def label_for(score: float, thresholds=RECOMMENDATION_THRESHOLDS) -> str:
    for lo, lab in sorted(thresholds, key=lambda x: -x[0]):
        if score >= lo:
            return lab
    return thresholds[-1][1]


class Category:
    def __init__(self, name: str, rules: list[tuple[str, Callable[[dict], tuple[float | None, str | None]]]],
                 relevant: Callable[[dict], bool] | None = None, proxy: bool = False):
        self.name, self.rules, self.relevant, self.proxy = name, rules, relevant, proxy

    def evaluate(self, ctx: dict, weight: float) -> CategoryResult:
        cr = CategoryResult(self.name, weight, proxy=self.proxy, rules_total=len(self.rules))
        if self.relevant is not None and not self.relevant(ctx):
            cr.relevant = False
            return cr
        scores = []
        for label, fn in self.rules:
            try:
                s, why = fn(ctx)
            except (TypeError, ZeroDivisionError, KeyError):
                s, why = None, None
            if s is None:
                continue
            cr.rules_with_data += 1
            scores.append(s)
            if why:
                (cr.evidence if s >= 0.6 else cr.weaknesses if s <= 0.35 else []).append(why)
        if not scores:
            cr.score = INSUFFICIENT
            cr.weaknesses.append(f"insufficient data for {self.name.replace('_', ' ')}")
            return cr
        raw = float(np.mean(scores))
        cov = cr.coverage
        cr.score = raw * cov + INSUFFICIENT * (1 - cov) if raw > INSUFFICIENT else raw
        return cr


def run(ticker: str, strategy: str, categories: dict[str, Category], weights: dict[str, float], ctx: dict,
        thresholds=RECOMMENDATION_THRESHOLDS, data_notes: list[str] | None = None,
        reliability_penalty: bool = False) -> ScoreResult:
    results = {k: cat.evaluate(ctx, weights.get(k, 0.0)) for k, cat in categories.items()}
    relevant_w = sum(weights.get(k, 0) for k, r in results.items() if r.relevant)
    total_w = sum(weights.get(k, 0) for k in results)
    adj = []
    used = {}
    for k, r in results.items():
        if not r.relevant:
            used[k] = 0.0
            adj.append(f"{k.replace('_', ' ')} not relevant; its {weights.get(k, 0):.0f} points redistributed")
        else:
            used[k] = weights.get(k, 0) * (100.0 / relevant_w) if relevant_w else 0.0
    if abs(total_w - 100) > 1e-6:
        adj.append(f"weights summed to {total_w:.0f}; rescaled to 100")
    total = sum(r.score * used[k] for k, r in results.items() if r.relevant and r.score is not None)
    cov_w = sum(used[k] * r.coverage for k, r in results.items() if r.relevant)
    coverage = cov_w / 100.0
    if coverage >= 0.8:
        conf = "high"
    elif coverage >= 0.55:
        conf = "medium"
    else:
        conf = "low"
    notes = list(data_notes or [])
    if reliability_penalty and conf == "high":
        conf = "medium"
        notes.append("confidence capped: data from unofficial or stale sources")
    proxies = [k for k, r in results.items() if r.proxy and r.relevant]
    if proxies:
        notes.append("estimated from quantitative proxies (no qualitative research): " + ", ".join(proxies))
    ev = [e for r in results.values() for e in r.evidence]
    wk = [w for r in results.values() for w in r.weaknesses]
    res = ScoreResult(ticker, strategy, round(total, 1), label_for(total, thresholds), conf, round(coverage, 3),
                      results, ev, wk, used, adj, notes)
    cap_by_confidence(res)
    return res


def cap_by_confidence(res: ScoreResult) -> None:
    """A buy label needs evidence: STRONG BUY requires high confidence, BUY at least medium.
    The numeric score is kept; only the research label is capped (and the cap is stated)."""
    raw = res.label
    if res.confidence == "low" and raw in ("STRONG BUY", "BUY"):
        res.label = "HOLD"
    elif res.confidence == "medium" and raw == "STRONG BUY":
        res.label = "BUY"
    if res.label != raw:
        res.data_notes.append(f"label capped from {raw} to {res.label}: {res.confidence} confidence")


# ============================================================================ LONG-TERM
def _fv(ctx, k):
    fm: FundamentalMetrics = ctx["fm"]
    return fm.values.get(k)


def _is_fin(ctx):
    return ctx["fm"].profile.key in ("bank", "insurance")


LT_CATEGORIES: dict[str, Category] = {
    "financial_quality": Category("financial_quality", [
        ("gross margin", lambda c: (band(_fv(c, "gross_margin"), 0.15, 0.60),
                                    f"gross margin {_fv(c, 'gross_margin'):.0%}") if not _is_fin(c) and _fv(c, "gross_margin") is not None else (None, None)),
        ("operating margin", lambda c: (band(_fv(c, "operating_margin"), 0.0, 0.30),
                                        f"operating margin {_fv(c, 'operating_margin'):.0%}") if _fv(c, "operating_margin") is not None else (None, None)),
        ("ROIC/ROE", lambda c: ((band(_fv(c, "roe"), 0.05, 0.18), f"ROE {_fv(c, 'roe'):.0%}") if _is_fin(c) and _fv(c, "roe") is not None
                                else (band(_fv(c, "roic"), 0.04, 0.25), f"ROIC {_fv(c, 'roic'):.0%}") if _fv(c, "roic") is not None else (None, None))),
        ("margin trend", lambda c: (band(_fv(c, "operating_margin_change_2y"), -0.05, 0.05),
                                    f"operating margin change {_fv(c, 'operating_margin_change_2y'):+.1%} over 2y") if _fv(c, "operating_margin_change_2y") is not None else (None, None)),
    ]),
    "growth": Category("growth", [
        ("revenue CAGR", lambda c: (band(_fv(c, "revenue_cagr_3y"), -0.02, 0.20),
                                    f"3y revenue CAGR {_fv(c, 'revenue_cagr_3y'):.0%}") if _fv(c, "revenue_cagr_3y") is not None else (None, None)),
        ("EPS growth", lambda c: (band(_fv(c, "eps_cagr_3y"), -0.05, 0.20),
                                  f"3y EPS CAGR {_fv(c, 'eps_cagr_3y'):.0%}") if _fv(c, "eps_cagr_3y") is not None else (None, None)),
        ("consistency", lambda c: (_fv(c, "revenue_growth_consistency"),
                                   f"revenue grew in {_fv(c, 'revenue_growth_consistency'):.0%} of years") if _fv(c, "revenue_growth_consistency") is not None else (None, None)),
        ("forward growth", lambda c: (band(_fv(c, "forward_eps_growth"), -0.05, 0.20),
                                      f"consensus forward EPS growth {_fv(c, 'forward_eps_growth'):.0%}") if _fv(c, "forward_eps_growth") is not None else (None, None)),
    ]),
    "valuation": Category("valuation", [
        ("intrinsic upside", lambda c: (band(c["val"].upside, -0.30, 0.40),
                                        f"model fair value {c['val'].upside:+.0%} vs price ({c['val'].label})") if c.get("val") and c["val"].upside is not None else (None, None)),
        ("P/E vs sector", lambda c: (band(_fv(c, "trailing_pe") / c["fm"].profile.fair_pe, 0.6, 2.0, invert=True),
                                     f"P/E {_fv(c, 'trailing_pe'):.1f} vs ~{c['fm'].profile.fair_pe:.0f} typical") if _fv(c, "trailing_pe") and c["fm"].profile.fair_pe else (None, None)),
        ("EV/EBITDA vs sector", lambda c: (band(_fv(c, "ev_to_ebitda") / c["fm"].profile.fair_ev_ebitda, 0.6, 2.0, invert=True),
                                           f"EV/EBITDA {_fv(c, 'ev_to_ebitda'):.1f}") if not _is_fin(c) and _fv(c, "ev_to_ebitda") and c["fm"].profile.fair_ev_ebitda else (None, None)),
        ("PEG", lambda c: (band(_fv(c, "peg"), 0.8, 3.0, invert=True), f"PEG {_fv(c, 'peg'):.1f}") if _fv(c, "peg") else (None, None)),
        ("FCF yield", lambda c: (band(_fv(c, "fcf_yield"), 0.0, 0.08), f"FCF yield {_fv(c, 'fcf_yield'):.1%}") if not _is_fin(c) and _fv(c, "fcf_yield") is not None else (None, None)),
        ("P/B (financials)", lambda c: (band(_fv(c, "price_to_book"), 0.7, 2.5, invert=True), f"P/B {_fv(c, 'price_to_book'):.2f}") if _is_fin(c) and _fv(c, "price_to_book") else (None, None)),
    ]),
    "competitive_advantage": Category("competitive_advantage", [
        ("sustained ROIC", lambda c: (band(_fv(c, "roic_avg"), 0.06, 0.20), f"average ROIC {_fv(c, 'roic_avg'):.0%}") if _fv(c, "roic_avg") is not None and not _is_fin(c) else (None, None)),
        ("ROIC stability", lambda c: (band(_fv(c, "roic_stability"), 0.01, 0.08, invert=True), None) if _fv(c, "roic_stability") is not None else (None, None)),
        ("pricing power", lambda c: (band(_fv(c, "gross_margin"), 0.25, 0.65), None) if _fv(c, "gross_margin") is not None and not _is_fin(c) else (None, None)),
        ("margin stability", lambda c: (band(_fv(c, "gross_margin_stability"), 0.005, 0.05, invert=True), "stable gross margins" if (_fv(c, "gross_margin_stability") or 1) < 0.015 else None) if _fv(c, "gross_margin_stability") is not None else (None, None)),
        ("ROE (financials)", lambda c: (band(_fv(c, "roe"), 0.06, 0.18), None) if _is_fin(c) and _fv(c, "roe") is not None else (None, None)),
    ], proxy=True),
    "balance_sheet_cash_flow": Category("balance_sheet_cash_flow", [
        ("leverage", lambda c: (band(_fv(c, "net_debt_to_ebitda"), 0.0, c["fm"].profile.max_net_debt_ebitda * 1.5, invert=True),
                                f"net debt/EBITDA {_fv(c, 'net_debt_to_ebitda'):.1f}×") if c["fm"].profile.debt_metrics_meaningful and _fv(c, "net_debt_to_ebitda") is not None else
         ((1.0, "net cash") if c["fm"].profile.debt_metrics_meaningful and (_fv(c, "net_debt") or 0) < 0 else (None, None))),
        ("interest cover", lambda c: (band(_fv(c, "interest_coverage"), 2.0, 12.0), f"interest cover {_fv(c, 'interest_coverage'):.1f}×") if c["fm"].profile.debt_metrics_meaningful and _fv(c, "interest_coverage") is not None else (None, None)),
        ("FCF positive", lambda c: (_fv(c, "fcf_positive_years"), None) if _fv(c, "fcf_positive_years") is not None else (None, None)),
        ("cash conversion", lambda c: (band(_fv(c, "cash_conversion"), 0.4, 1.1), f"FCF/net income {_fv(c, 'cash_conversion'):.0%}") if _fv(c, "cash_conversion") is not None and not _is_fin(c) else (None, None)),
        ("liquidity", lambda c: (band(_fv(c, "current_ratio"), 0.8, 2.0), None) if _fv(c, "current_ratio") is not None and not _is_fin(c) else (None, None)),
    ]),
    "management_capital_allocation": Category("management_capital_allocation", [
        ("dilution", lambda c: (band(_fv(c, "share_count_change_3y"), -0.03, 0.05, invert=True),
                                f"share count {_fv(c, 'share_count_change_3y'):+.1%}/yr") if _fv(c, "share_count_change_3y") is not None else (None, None)),
        ("ROIC trend", lambda c: (band(_fv(c, "roic_trend"), -0.05, 0.05), None) if _fv(c, "roic_trend") is not None else (None, None)),
        ("SBC", lambda c: (band(_fv(c, "sbc_to_revenue"), 0.01, 0.12, invert=True), f"stock comp {_fv(c, 'sbc_to_revenue'):.0%} of revenue") if _fv(c, "sbc_to_revenue") is not None else (None, None)),
        ("insider ownership", lambda c: (band(_fv(c, "held_pct_insiders"), 0.0, 0.10), None) if _fv(c, "held_pct_insiders") is not None else (None, None)),
    ], proxy=True),
    "catalysts_outlook": Category("catalysts_outlook", [
        ("forward growth", lambda c: (band(_fv(c, "forward_eps_growth"), 0.0, 0.20), None) if _fv(c, "forward_eps_growth") is not None else (None, None)),
        ("verified catalysts", lambda c: (min(1.0, 0.5 + 0.25 * c["catalysts"]), f"{c['catalysts']} verified upcoming catalyst(s)") if c.get("catalysts") else (None, None)),
        ("insider buying", lambda c: (1.0, "recent insider buying") if c.get("insider_buying") else (None, None)),
    ]),
    "dividend_quality": Category("dividend_quality", [
        ("coverage", lambda c: (band(_fv(c, "dividend_fcf_coverage"), 0.8, 2.0), f"dividend covered {_fv(c, 'dividend_fcf_coverage'):.1f}× by FCF") if _fv(c, "dividend_fcf_coverage") is not None else (None, None)),
        ("payout", lambda c: (band(_fv(c, "payout_ratio"), 0.4, 1.0, invert=True), f"payout ratio {_fv(c, 'payout_ratio'):.0%}") if _fv(c, "payout_ratio") is not None else (None, None)),
        ("growth", lambda c: (band(_fv(c, "dividend_growth_3y"), -0.05, 0.10), None) if _fv(c, "dividend_growth_3y") is not None else (None, None)),
        ("yield", lambda c: (band(_fv(c, "dividend_yield"), 0.01, 0.05), f"yield {_fv(c, 'dividend_yield'):.1%}") if _fv(c, "dividend_yield") is not None else (None, None)),
    ], relevant=lambda c: bool(c["fm"].values.get("pays_dividend"))),
}


def score_long_term(fm: FundamentalMetrics, val: ValuationSummary | None, weights: dict | None = None,
                    catalysts: int = 0, insider_buying: bool = False, data_notes: list[str] | None = None,
                    unofficial: bool = True, thresholds=RECOMMENDATION_THRESHOLDS) -> ScoreResult:
    ctx = {"fm": fm, "val": val, "catalysts": catalysts, "insider_buying": insider_buying}
    notes = list(data_notes or []) + [f"sector model: {fm.profile.key}"]
    if fm.profile.note:
        notes.append(fm.profile.note)
    res = run(fm.ticker, "long_term", LT_CATEGORIES, weights or LONG_TERM_WEIGHTS, ctx, thresholds, notes,
              reliability_penalty=unofficial)
    cap_by_valuation(res, val)
    return res


def cap_by_valuation(res: ScoreResult, val: ValuationSummary | None) -> None:
    """A long-term buy label needs a price at or below the model's own fair value.

    A strong business priced above what the valuation model supports is a HOLD (wait for the
    entry range), not a BUY. The numeric score is kept; only the label is capped, and the
    cap is stated. Nothing is capped when there is no usable fair value."""
    if val is None or val.upside is None or "implausible" in (val.label or ""):
        return
    if val.upside < 0 and res.label in ("STRONG BUY", "BUY"):
        res.data_notes.append(f"label capped from {res.label} to HOLD: price is {-val.upside:.0%} above the "
                              "model fair value, so there is no margin of safety yet")
        res.label = "HOLD"


# ============================================================================ SWING
def _tv(ctx, k):
    t: TechnicalSnapshot = ctx["ta"]
    return t.values.get(k)


def _sig(ctx, k):
    return bool(ctx["ta"].signals.get(k))


def _rr(ctx):
    lv = ctx.get("levels")
    return lv.get("risk_reward") if lv else None


SWING_CATEGORIES: dict[str, Category] = {
    "trend_strength": Category("trend_strength", [
        ("trend", lambda c: ({"uptrend": 1.0, "sideways": 0.4, "downtrend": 0.0}.get(c["ta"].trend),
                             f"{c['ta'].trend} (price vs 50/200-day averages)") if c["ta"].trend != "unknown" else (None, None)),
        ("ADX", lambda c: (band(_tv(c, "adx14"), 15, 35), f"ADX {_tv(c, 'adx14'):.0f}") if _tv(c, "adx14") is not None else (None, None)),
        ("50d slope", lambda c: (band(_tv(c, "sma50_slope"), -0.03, 0.05), None) if _tv(c, "sma50_slope") is not None else (None, None)),
        ("200d slope", lambda c: (band(_tv(c, "sma200_slope"), -0.03, 0.04), None) if _tv(c, "sma200_slope") is not None else (None, None)),
    ]),
    "momentum": Category("momentum", [
        ("RSI zone", lambda c: (1.0 - min(abs(_tv(c, "rsi14") - 60) / 30, 1.0), f"RSI {_tv(c, 'rsi14'):.0f}") if _tv(c, "rsi14") is not None else (None, None)),
        ("MACD", lambda c: ((1.0 if _tv(c, "macd_hist") > 0 and _tv(c, "macd_hist") >= (_tv(c, "macd_hist_prev") or 0) else 0.6 if _tv(c, "macd_hist") > 0 else 0.15),
                            "MACD histogram positive and rising" if _tv(c, "macd_hist") > 0 else "MACD below signal") if _tv(c, "macd_hist") is not None else (None, None)),
        ("1m return", lambda c: (band(_tv(c, "ret_1m"), -0.08, 0.12), None) if _tv(c, "ret_1m") is not None else (None, None)),
        ("3m return", lambda c: (band(_tv(c, "ret_3m"), -0.10, 0.25), f"3-month return {_tv(c, 'ret_3m'):+.0%}") if _tv(c, "ret_3m") is not None else (None, None)),
        ("divergence", lambda c: (0.1, "bearish RSI divergence") if _sig(c, "bearish_divergence") else (None, None)),
    ]),
    "relative_strength": Category("relative_strength", [
        ("RS 3m", lambda c: (band(_tv(c, "rs_3m"), -0.10, 0.15), f"{_tv(c, 'rs_3m'):+.0%} vs benchmark over 3 months") if _tv(c, "rs_3m") is not None else (None, None)),
        ("RS 6m", lambda c: (band(_tv(c, "rs_6m"), -0.15, 0.25), None) if _tv(c, "rs_6m") is not None else (None, None)),
        ("RS line high", lambda c: (1.0 if _tv(c, "rs_at_high") else 0.4, "relative strength line at 6-month high" if _tv(c, "rs_at_high") else None) if _tv(c, "rs_at_high") is not None else (None, None)),
        ("near 52w high", lambda c: (band(_tv(c, "pct_from_52w_high"), -0.30, 0.0), None) if _tv(c, "pct_from_52w_high") is not None else (None, None)),
    ]),
    "volume_confirmation": Category("volume_confirmation", [
        ("up/down volume", lambda c: (band(_tv(c, "up_down_volume"), 0.7, 1.6), f"up/down volume {_tv(c, 'up_down_volume'):.2f}") if _tv(c, "up_down_volume") is not None else (None, None)),
        ("OBV slope", lambda c: (band(_tv(c, "obv_slope20"), -0.3, 0.3), None) if _tv(c, "obv_slope20") is not None else (None, None)),
        ("breakout volume", lambda c: ((1.0, "breakout on 1.5×+ volume") if _sig(c, "breakout_volume_confirmed") else (0.2, "breakout without volume") if _sig(c, "breakout") else (None, None))),
    ]),
    "technical_setup": Category("technical_setup", [
        ("setup", lambda c: _setup(c)),
        ("not extended", lambda c: (band(abs(c["ta"].price / _tv(c, "sma20") - 1), 0.02, 0.12, invert=True), "extended >10% above 20-day average" if c["ta"].price / _tv(c, "sma20") - 1 > 0.10 else None) if _tv(c, "sma20") else (None, None)),
        ("breakdown risk", lambda c: (0.0, "breakdown risk: below support / 200-day") if _sig(c, "breakdown_risk") else (0.8, None)),
        ("candles", lambda c: _candles(c)),
    ]),
    "catalysts": Category("catalysts", [
        ("unusual volume", lambda c: (0.8, f"unusual volume ({_tv(c, 'volume_ratio'):.1f}× average)") if _sig(c, "unusual_volume") else (None, None)),
        ("earnings window", lambda c: ((0.35, f"earnings in {c['days_to_earnings']} days: gap risk") if c["days_to_earnings"] <= 7 else (0.75, f"earnings in {c['days_to_earnings']} days (potential catalyst)")) if c.get("days_to_earnings") is not None and c["days_to_earnings"] >= 0 else (None, None)),
        ("verified catalysts", lambda c: (min(1.0, 0.5 + 0.25 * c["catalysts"]), None) if c.get("catalysts") else (None, None)),
    ]),
    "risk_reward": Category("risk_reward", [
        ("R/R", lambda c: (band(_rr(c), 1.0, 3.0), f"risk/reward {_rr(c):.1f}:1") if _rr(c) is not None else (None, None)),
        ("stop distance", lambda c: (band(c["levels"]["risk_pct"], 0.02, 0.12, invert=True), None) if c.get("levels") and c["levels"].get("risk_pct") else (None, None)),
        ("liquidity", lambda c: (band(_tv(c, "avg_daily_value20"), 1e5, 5e6), None) if _tv(c, "avg_daily_value20") else (None, None)),
    ]),
}


def _setup(c):
    s = c["ta"].signals
    if s.get("breakout_volume_confirmed"):
        return 1.0, "volume-confirmed breakout above 55-day high"
    if s.get("pullback_in_uptrend"):
        return 0.9, "pullback to 50-day average within an uptrend"
    if s.get("consolidation") and c["ta"].trend == "uptrend":
        return 0.75, "tight consolidation in an uptrend"
    if s.get("oversold") and c["ta"].trend != "downtrend":
        return 0.6, "oversold, not in a downtrend"
    if s.get("breakout"):
        return 0.55, "breakout (volume unconfirmed)"
    if s.get("overbought"):
        return 0.25, "overbought (RSI > 70)"
    if c["ta"].trend == "downtrend":
        return 0.1, "downtrend: no long setup"
    return 0.35, "no clear setup"


def _candles(c):
    p = c["ta"].patterns
    bull = {"hammer", "bullish_engulfing", "morning_star", "inverted_hammer"} & set(p)
    bear = {"shooting_star", "bearish_engulfing", "evening_star", "hanging_man"} & set(p)
    if bull:
        return 0.8, f"bullish candle: {', '.join(sorted(bull))}"
    if bear:
        return 0.2, f"bearish candle: {', '.join(sorted(bear))}"
    return None, None


def score_swing(ta: TechnicalSnapshot, levels: dict | None, weights: dict | None = None,
                days_to_earnings: int | None = None, catalysts: int = 0, data_notes: list[str] | None = None,
                unofficial: bool = True, thresholds=RECOMMENDATION_THRESHOLDS) -> ScoreResult:
    ctx = {"ta": ta, "levels": levels, "days_to_earnings": days_to_earnings, "catalysts": catalysts}
    notes = list(data_notes or []) + list(ta.limitations)
    res = run(ta.ticker, "swing", SWING_CATEGORIES, weights or SWING_WEIGHTS, ctx, thresholds, notes,
              reliability_penalty=unofficial or bool(ta.limitations))
    if ta.bars < 60:
        res.confidence = "low"
        cap_by_confidence(res)
    return res
