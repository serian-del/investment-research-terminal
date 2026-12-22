"""Intrinsic value estimates: DCF, residual-income (for financials) and
comparable multiples. Every output carries its assumptions. These are model
estimates, not verified market values.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from invterm.analysis.fundamentals import FundamentalMetrics

RISK_FREE = {"USD": 0.0425, "GBP": 0.0450, "EUR": 0.0275, "CHF": 0.0100, "SEK": 0.0250, "DKK": 0.0250,
             "NOK": 0.0375, "CAD": 0.0325, "AUD": 0.0425, "JPY": 0.0125, "HKD": 0.0400}
TERMINAL_GROWTH = {"USD": 0.025, "GBP": 0.02, "EUR": 0.02}
EQUITY_RISK_PREMIUM = 0.05
DISCOUNT_FLOOR, DISCOUNT_CAP = 0.07, 0.14


@dataclass
class ValuationResult:
    method: str
    value_per_share: float | None   # in trading currency
    low: float | None = None
    high: float | None = None
    assumptions: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    applicable: bool = True


@dataclass
class ValuationSummary:
    price: float | None
    currency: str
    methods: list[ValuationResult]
    fair_value: float | None        # blended base case
    bear: float | None
    bull: float | None
    upside: float | None            # fair_value / price - 1
    margin_of_safety: float | None
    label: str                      # undervalued / fair / overvalued / unknown
    disclaimer: str = ("Model estimates based on stated assumptions and historical data. "
                       "Not a verified market value; small changes in inputs change results materially.")


# Government 10-year yields observed from official sources (FRED, Bank of England), set by
# `use_observed_risk_free`. Where one exists it replaces the fixed assumption above for that currency.
_OBSERVED_RF: dict[str, tuple[float, str]] = {}
RF_SERIES = {"USD": "us_10y", "GBP": "uk_10y"}
RF_MAX_AGE_DAYS = 45


def use_observed_risk_free(session) -> dict[str, tuple[float, str]]:
    """Load the latest stored 10-year government yields so discount rates follow the market instead of a
    number typed into the code. An observation older than RF_MAX_AGE_DAYS is ignored (the fixed assumption
    is then used and labelled as such)."""
    from datetime import date, timedelta

    from sqlalchemy import select

    from invterm.db import models as m

    _OBSERVED_RF.clear()
    for ccy, series in RF_SERIES.items():
        row = session.scalars(select(m.MacroObservation).where(m.MacroObservation.series == series)
                              .order_by(m.MacroObservation.obs_date.desc()).limit(1)).first()
        if row is None or not (0 < row.value < 15) or row.obs_date < date.today() - timedelta(days=RF_MAX_AGE_DAYS):
            continue
        _OBSERVED_RF[ccy] = (row.value / 100.0, f"10-year government yield {row.value:.2f}% "
                                                f"({row.source}, {row.obs_date:%d %b %Y})")
    return dict(_OBSERVED_RF)


def cost_of_equity(currency: str, beta: float | None) -> tuple[float, dict]:
    if currency in _OBSERVED_RF:
        rf, rf_source = _OBSERVED_RF[currency]
    else:
        rf, rf_source = RISK_FREE.get(currency, 0.04), "fixed assumption (no recent official yield stored)"
    b = beta if beta is not None and 0.3 <= beta <= 2.5 else 1.0
    r = min(max(rf + b * EQUITY_RISK_PREMIUM, DISCOUNT_FLOOR), DISCOUNT_CAP)
    return r, {"risk_free": rf, "risk_free_source": rf_source, "beta_used": b,
               "beta_source": "reported" if beta is not None and 0.3 <= beta <= 2.5 else
               ("default 1.0" if beta is None else f"default 1.0 (reported {beta:.2f} is outside 0.3-2.5)"),
               "equity_risk_premium": EQUITY_RISK_PREMIUM, "discount_rate": r}


def dcf(fm: FundamentalMetrics, shares: float | None, currency_report: str, fx: float = 1.0,
        growth: float | None = None, discount: float | None = None, years: int | None = None,
        terminal_growth: float | None = None) -> ValuationResult:
    v = fm.values
    if not fm.profile.use_dcf:
        return ValuationResult("DCF", None, applicable=False,
                               notes=[f"DCF not used for {fm.profile.key}: {fm.profile.note}"])
    # normalise: 3-year average smooths one-offs (tax payments, working capital swings); cyclicals always
    latest, avg3 = v.get("free_cash_flow"), v.get("fcf_avg_3y")
    base_fcf = avg3 if (fm.profile.cyclical or latest is None) else (
        min(latest, avg3 * 1.5) if avg3 and avg3 > 0 and latest > 0 else latest)
    if base_fcf is None or shares is None or shares <= 0:
        return ValuationResult("DCF", None, notes=["free cash flow or share count unavailable"])
    if base_fcf <= 0:
        return ValuationResult("DCF", None, notes=["free cash flow is negative; DCF not meaningful"])
    if growth is None:
        cands = [x for x in (v.get("revenue_cagr_3y"), v.get("forward_eps_growth")) if x is not None]
        growth = float(np.clip(np.mean(cands), -0.05, 0.25)) if cands else 0.03
    if years is None:  # fast growers fade over 10 years; slower ones over 5
        years = 10 if growth > 0.08 else 5
    r, a = (discount, {"discount_rate": discount}) if discount else cost_of_equity(currency_report, v.get("beta"))
    tg = terminal_growth if terminal_growth is not None else TERMINAL_GROWTH.get(currency_report, 0.02)
    tg = min(tg, r - 0.03)
    pv, fcf = 0.0, base_fcf
    for yr in range(1, years + 1):
        g = growth + (tg - growth) * (yr - 1) / years  # linear fade toward terminal growth
        fcf *= 1 + g
        pv += fcf / (1 + r) ** yr
    tv = fcf * (1 + tg) / (r - tg)
    pv_tv = tv / (1 + r) ** years
    equity = pv + pv_tv - (v.get("net_debt") or 0.0)
    per_share = equity / shares * fx
    a.update({"base_fcf": base_fcf, "base_fcf_basis": "3y average" if (fm.profile.cyclical or latest is None)
              else "latest year (capped at 1.5x the 3y average)",
              "stage1_growth": growth, "stage1_years": years, "terminal_growth": tg,
              "net_debt": v.get("net_debt"), "terminal_value_share": pv_tv / (pv + pv_tv)})
    notes = []
    if a["terminal_value_share"] > 0.8:
        notes.append("over 80% of value comes from the terminal value; highly assumption-sensitive")
    return ValuationResult("DCF", per_share if per_share > 0 else None, assumptions=a, notes=notes)


def residual_income(fm: FundamentalMetrics, shares: float | None, currency_report: str, fx: float = 1.0) -> ValuationResult:
    """Justified P/B = (ROE - g) / (r - g), for banks and insurers."""
    v = fm.values
    roe = v.get("roe")
    pb = v.get("price_to_book")
    mcap = v.get("market_cap")
    if roe is None or pb is None or not mcap or not shares:
        return ValuationResult("Justified P/B (residual income)", None, notes=["ROE or book value unavailable"],
                               applicable=fm.profile.key in ("bank", "insurance"))
    r, a = cost_of_equity(currency_report, v.get("beta"))
    g = min(TERMINAL_GROWTH.get(currency_report, 0.02), r - 0.02)
    roe_used = float(np.clip(roe, 0.0, 0.25))
    fair_pb = max((roe_used - g) / (r - g), 0.0)
    book_ps = (mcap / pb) / shares  # book per share in trading currency
    a.update({"roe_used": roe_used, "growth": g, "justified_pb": fair_pb, "book_per_share": book_ps})
    return ValuationResult("Justified P/B (residual income)", fair_pb * book_ps if fair_pb > 0 else None,
                           assumptions=a, applicable=fm.profile.key in ("bank", "insurance", "reit"))


def comparables(fm: FundamentalMetrics, price: float | None, peers: list[dict]) -> ValuationResult:
    """Apply peer median multiples. `peers` are dicts of metric values for same-sector companies."""
    if len(peers) < 5 or not price:
        return ValuationResult("Comparable multiples", None,
                               notes=[f"only {len(peers)} sector peers with data; need 5+"])
    implied, used = [], {}
    for metric in fm.profile.primary_multiples:
        if metric in ("dividend_yield",):
            continue
        own = fm.values.get(metric)
        vals = [p[metric] for p in peers if p.get(metric) and 0 < p[metric] < 200]
        if own and own > 0 and len(vals) >= 5:
            med = float(np.median(vals))
            implied.append(price * med / own)
            used[metric] = {"own": own, "peer_median": med, "peers": len(vals)}
    if not implied:
        return ValuationResult("Comparable multiples", None, notes=["no comparable multiple available"])
    return ValuationResult("Comparable multiples", float(np.median(implied)), float(min(implied)),
                           float(max(implied)), assumptions=used,
                           notes=["peer medians from the stored screening universe"])


def summarise(fm: FundamentalMetrics, price: float | None, currency: str, currency_report: str,
              shares: float | None, fx: float = 1.0, peers: list[dict] | None = None) -> ValuationSummary:
    methods = []
    v = fm.values
    if fm.profile.use_dcf:
        cands = [x for x in (v.get("revenue_cagr_3y"), v.get("forward_eps_growth")) if x is not None]
        g = float(np.clip(np.mean(cands), -0.05, 0.25)) if cands else 0.03
        base = dcf(fm, shares, currency_report, fx, growth=g)
        if base.value_per_share:
            r = base.assumptions["discount_rate"]
            bear = dcf(fm, shares, currency_report, fx, growth=g - 0.05, discount=min(r + 0.01, DISCOUNT_CAP + 0.01))
            bull = dcf(fm, shares, currency_report, fx, growth=min(g + 0.04, 0.30), discount=max(r - 0.01, DISCOUNT_FLOOR - 0.01))
            base.low, base.high = bear.value_per_share, bull.value_per_share
            base.assumptions["bear_case"] = {"growth": g - 0.05, "discount": r + 0.01}
            base.assumptions["bull_case"] = {"growth": min(g + 0.04, 0.30), "discount": r - 0.01}
        methods.append(base)
    else:
        methods.append(dcf(fm, shares, currency_report, fx))
    ri = residual_income(fm, shares, currency_report, fx)
    if ri.applicable:
        methods.append(ri)
    methods.append(comparables(fm, price, peers or []))
    vals = [m.value_per_share for m in methods if m.value_per_share and m.applicable]
    fair = float(np.median(vals)) if vals else None
    lows = [m.low or m.value_per_share for m in methods if m.value_per_share and m.applicable]
    highs = [m.high or m.value_per_share for m in methods if m.value_per_share and m.applicable]
    bear = float(min(lows)) if lows else None
    bull = float(max(highs)) if highs else None
    upside = (fair / price - 1) if fair and price else None
    mos = (1 - price / fair) if fair and price else None
    if upside is not None and (upside > 1.5 or upside < -0.8):
        label = "model result implausible (check inputs)"
        return ValuationSummary(price, currency, methods, fair, bear, bull, None, None, label)
    if upside is None:
        label = "unknown"
    elif upside > 0.25:
        label = "undervalued"
    elif upside < -0.15:
        label = "overvalued"
    else:
        label = "fairly valued"
    if len(vals) == 1 and label != "unknown":
        label += " (single method, low confidence)"
    return ValuationSummary(price, currency, methods, fair, bear, bull, upside, mos, label)
