"""Fundamental metrics computed from normalised statements, with sector-aware
interpretation.

Market data (price, market cap) is in the trading currency while statements may
be in a different reporting currency (e.g. Shell: GBP-quoted, USD-reported).
Callers pass `fx_report_to_trade` so per-share and yield metrics compare like
with like.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from invterm.providers.base import Fundamentals

# ----------------------------------------------------------------------------- sector profiles
FINANCIAL_INDUSTRIES = ("bank", "insurance", "capital markets", "asset management", "credit services",
                        "financial data", "mortgage", "reinsurance", "brokers")


@dataclass(frozen=True)
class SectorProfile:
    key: str
    primary_multiples: tuple[str, ...]
    use_dcf: bool
    debt_metrics_meaningful: bool
    max_net_debt_ebitda: float
    fair_pe: float          # rough mid-cycle multiple used only for scoring bands
    fair_ev_ebitda: float
    fair_ps: float
    cyclical: bool = False
    note: str = ""


PROFILES = {
    "bank": SectorProfile("bank", ("price_to_book", "trailing_pe"), False, False, 0, 10, 0, 0,
                          note="Banks: valued on P/B vs ROE and P/E; EV, EBITDA and debt ratios are not meaningful."),
    "insurance": SectorProfile("insurance", ("price_to_book", "trailing_pe"), False, False, 0, 12, 0, 0,
                               note="Insurers: P/B and P/E; leverage is part of the business model."),
    "reit": SectorProfile("reit", ("price_to_book", "dividend_yield", "ev_to_ebitda"), False, True, 8, 25, 18, 8,
                          note="REITs: earnings understate cash generation (depreciation); P/E is misleading."),
    "technology": SectorProfile("technology", ("ev_to_ebitda", "price_to_sales", "forward_pe"), True, True, 2.5, 28,
                                18, 6, note="Technology: growth and margins drive value; P/S relevant for early-stage."),
    "healthcare": SectorProfile("healthcare", ("forward_pe", "ev_to_ebitda"), True, True, 3, 22, 14, 4),
    "utilities": SectorProfile("utilities", ("trailing_pe", "ev_to_ebitda", "dividend_yield"), True, True, 6, 16, 11, 2,
                               note="Utilities: regulated, high leverage is normal."),
    "energy": SectorProfile("energy", ("ev_to_ebitda", "trailing_pe"), True, True, 2, 11, 6, 1.2, cyclical=True,
                            note="Energy: cyclical; uses average earnings/cash flow across years."),
    "materials": SectorProfile("materials", ("ev_to_ebitda", "trailing_pe"), True, True, 2.5, 13, 7, 1.5, cyclical=True),
    "industrials": SectorProfile("industrials", ("ev_to_ebitda", "trailing_pe"), True, True, 3, 18, 11, 1.8),
    "consumer": SectorProfile("consumer", ("trailing_pe", "ev_to_ebitda"), True, True, 3, 18, 11, 1.5),
    "communication": SectorProfile("communication", ("ev_to_ebitda", "trailing_pe"), True, True, 3, 18, 9, 2.5),
    "default": SectorProfile("default", ("trailing_pe", "ev_to_ebitda"), True, True, 3, 17, 10, 2),
}

SECTOR_MAP = {
    "Technology": "technology", "Healthcare": "healthcare", "Utilities": "utilities", "Energy": "energy",
    "Basic Materials": "materials", "Industrials": "industrials", "Consumer Cyclical": "consumer",
    "Consumer Defensive": "consumer", "Communication Services": "communication", "Real Estate": "reit",
}


def sector_profile(sector: str | None, industry: str | None) -> SectorProfile:
    ind = (industry or "").lower()
    if sector == "Financial Services" or any(k in ind for k in FINANCIAL_INDUSTRIES):
        if "insurance" in ind:
            return PROFILES["insurance"]
        return PROFILES["bank"]
    if "reit" in ind:
        return PROFILES["reit"]
    return PROFILES.get(SECTOR_MAP.get(sector or "", ""), PROFILES["default"])


# ----------------------------------------------------------------------------- metrics
@dataclass
class FundamentalMetrics:
    ticker: str
    profile: SectorProfile
    values: dict = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)       # strengths
    concerns: list[str] = field(default_factory=list)    # weaknesses
    missing: list[str] = field(default_factory=list)
    years_of_data: int = 0

    def get(self, k, default=None):
        v = self.values.get(k)
        return default if v is None else v


def _ref_periods(f: Fundamentals) -> list:
    from datetime import date as _d

    for k in ("revenue", "net_income", "total_assets"):
        s = f.series(k)
        if s:
            return [_d.fromisoformat(p[:10]) for p, _ in s]
    return []


def _vals(f: Fundamentals, k: str) -> list[float]:
    """Values aligned to the reference fiscal periods (revenue's), newest first.

    Ratios like margin = a[0] / b[0] are only valid if both refer to the same
    year. Sources sometimes carry a line item whose latest period is older
    (e.g. an XBRL tag a company stopped using). Such series are cut at the first
    period that doesn't line up, so a stale value is never paired with a fresh one.
    """
    from datetime import date as _d

    series = [(_d.fromisoformat(p[:10]), v) for p, v in f.series(k)]
    ref = getattr(f, "_ref_cache", None)
    if ref is None:
        ref = _ref_periods(f)
        try:
            f._ref_cache = ref
        except AttributeError:
            pass
    if not ref or k == "revenue":
        return [v for _, v in series]
    out = []
    for rp in ref:
        match = next((v for p, v in series if abs((p - rp).days) <= 45), None)
        if match is None:
            break
        out.append(match)
    return out


def _cagr(series: list[float], years: int) -> float | None:
    if len(series) <= years:
        years = len(series) - 1
    if years < 1:
        return None
    a, b = series[years], series[0]  # newest first
    if a is None or b is None or a <= 0 or b <= 0:
        return None
    return (b / a) ** (1 / years) - 1


def _yoy(series: list[float]) -> list[float]:
    return [series[i] / series[i + 1] - 1 for i in range(len(series) - 1) if series[i + 1] and series[i + 1] > 0]


def _safe_div(a, b):
    if a is None or b is None or b == 0:
        return None
    return a / b


def compute(f: Fundamentals, price: float | None, fx_report_to_trade: float = 1.0) -> FundamentalMetrics:
    prof = sector_profile(f.profile.get("sector"), f.profile.get("industry"))
    inferred = None
    if not f.profile.get("sector"):
        ta_, tl_ = f.latest("total_assets"), f.latest("total_liabilities")
        if ta_ and tl_ and tl_ / ta_ > 0.85 and not f.series("gross_profit") and not f.series("current_assets"):
            prof, inferred = PROFILES["bank"], "sector missing; balance-sheet shape (liabilities >85% of assets, no gross profit or current assets) indicates a bank/financial"
    fm = FundamentalMetrics(f.ticker, prof)
    if inferred:
        fm.concerns.append(inferred)
    elif not f.profile.get("sector"):
        fm.concerns.append("sector unknown: generic valuation assumptions used")
    v = fm.values
    rev, ni, eps = _vals(f, "revenue"), _vals(f, "net_income"), _vals(f, "diluted_eps")
    fm.years_of_data = len(rev)
    fx = fx_report_to_trade or 1.0

    # --- growth
    v["revenue_latest"] = rev[0] if rev else None
    v["revenue_growth_yoy"] = _yoy(rev)[0] if len(rev) > 1 and _yoy(rev) else f.metrics.get("revenue_growth")
    v["revenue_cagr_3y"] = _cagr(rev, 3)
    v["eps_growth_yoy"] = _yoy(eps)[0] if len(eps) > 1 and _yoy(eps) else f.metrics.get("earnings_growth")
    v["eps_cagr_3y"] = _cagr(eps, 3)
    v["net_income_cagr_3y"] = _cagr(ni, 3)
    yy = _yoy(rev)
    v["revenue_growth_consistency"] = (sum(1 for g in yy if g > 0) / len(yy)) if yy else None
    fe, te = f.metrics.get("forward_eps"), f.metrics.get("trailing_eps")
    v["forward_eps_growth"] = (fe / te - 1) if fe and te and te > 0 else None

    # --- profitability
    gp, oi = _vals(f, "gross_profit"), _vals(f, "operating_income")
    v["gross_margin"] = _safe_div(gp[0], rev[0]) if gp and rev else f.metrics.get("gross_margin")
    v["operating_margin"] = _safe_div(oi[0], rev[0]) if oi and rev else f.metrics.get("operating_margin")
    v["net_margin"] = _safe_div(ni[0], rev[0]) if ni and rev else f.metrics.get("net_margin")
    if len(oi) >= 3 and len(rev) >= 3:
        m_now, m_then = oi[0] / rev[0], oi[2] / rev[2]
        v["operating_margin_change_2y"] = m_now - m_then
    eq = _vals(f, "total_equity")
    v["roe"] = _safe_div(ni[0], np.mean(eq[:2])) if ni and eq else f.metrics.get("roe")
    ebit = _vals(f, "ebit") or oi
    tax, pti = _vals(f, "tax_provision"), _vals(f, "pretax_income")
    tax_rate = min(max(tax[0] / pti[0], 0.0), 0.35) if tax and pti and pti[0] > 0 else 0.25
    v["tax_rate"] = tax_rate
    ic = _vals(f, "invested_capital")
    roic_series = []
    for i in range(min(len(ebit), len(ic))):
        if ic[i] and ic[i] > 0:
            roic_series.append(ebit[i] * (1 - tax_rate) / ic[i])
    v["roic"] = roic_series[0] if roic_series else None
    v["roic_avg"] = float(np.mean(roic_series)) if roic_series else None
    v["roic_stability"] = float(np.std(roic_series)) if len(roic_series) >= 3 else None
    v["roic_trend"] = (roic_series[0] - roic_series[min(2, len(roic_series) - 1)]) if len(roic_series) >= 2 else None
    gms = [g / r for g, r in zip(gp, rev) if r]
    v["gross_margin_stability"] = float(np.std(gms)) if len(gms) >= 3 else None

    # --- cash flow
    ocf, fcf, capex = _vals(f, "operating_cash_flow"), _vals(f, "free_cash_flow"), _vals(f, "capex")
    if not fcf and ocf and capex:
        fcf = [o + c for o, c in zip(ocf, capex)]  # capex negative
    v["operating_cash_flow"] = ocf[0] if ocf else None
    v["free_cash_flow"] = fcf[0] if fcf else None
    v["fcf_avg_3y"] = float(np.mean(fcf[:3])) if fcf else None
    v["fcf_margin"] = _safe_div(fcf[0], rev[0]) if fcf and rev else None
    v["capex"] = capex[0] if capex else None
    v["capex_intensity"] = _safe_div(abs(capex[0]), rev[0]) if capex and rev else None
    v["cash_conversion"] = _safe_div(fcf[0], ni[0]) if fcf and ni and ni[0] > 0 else None
    v["fcf_positive_years"] = (sum(1 for x in fcf if x > 0) / len(fcf)) if fcf else None
    mcap = f.profile.get("market_cap")
    shares = f.profile.get("shares_outstanding") or (_vals(f, "shares_outstanding") or [None])[0]
    if price and shares:
        mcap = price * shares
    v["market_cap"] = mcap
    mcap_rep = mcap / fx if mcap else None  # market cap in reporting currency
    v["fcf_yield"] = _safe_div(fcf[0], mcap_rep) if fcf else None

    # --- financial strength
    debt, cash = _vals(f, "total_debt"), _vals(f, "cash")
    v["total_debt"] = debt[0] if debt else None
    v["cash"] = cash[0] if cash else None
    v["net_debt"] = (debt[0] - cash[0]) if debt and cash else (_vals(f, "net_debt") or [None])[0]
    v["debt_to_equity"] = _safe_div(debt[0], eq[0]) if debt and eq and eq[0] > 0 else f.metrics.get("debt_to_equity")
    ebitda = _vals(f, "ebitda")
    v["net_debt_to_ebitda"] = _safe_div(v["net_debt"], ebitda[0]) if ebitda and ebitda[0] > 0 and v["net_debt"] is not None else None
    ie = _vals(f, "interest_expense")
    for name, series in (("interest_expense", ie), ("interest_income", _vals(f, "interest_income"))):
        v[name] = abs(series[0]) if series else None
        v[f"{name}_avg_3y"] = float(np.mean([abs(x) for x in series[:3]])) if series else None
    v["interest_coverage"] = _safe_div(ebit[0], abs(ie[0])) if ebit and ie and ie[0] else None
    ca, cl = _vals(f, "current_assets"), _vals(f, "current_liabilities")
    v["current_ratio"] = _safe_div(ca[0], cl[0]) if ca and cl else f.metrics.get("current_ratio")
    sh = _vals(f, "shares_outstanding")
    v["share_count_change_3y"] = _cagr(sh, 3) if len(sh) >= 2 else None
    sbc = _vals(f, "stock_based_comp")
    v["sbc_to_revenue"] = _safe_div(sbc[0], rev[0]) if sbc and rev else None
    bb = _vals(f, "buybacks")
    v["buybacks"] = bb[0] if bb else None

    # --- valuation (trading-currency price over reporting-currency fundamentals x fx)
    ev = None
    if mcap and v["net_debt"] is not None:
        ev = mcap + v["net_debt"] * fx
    v["enterprise_value"] = ev or f.metrics.get("enterprise_value")
    if not eps and ni and shares:
        eps = [ni[0] / shares]  # derived: latest net income / current shares
    eps0 = eps[0] * fx if eps else None
    v["trailing_pe"] = (price / eps0 if price and eps0 and eps0 > 0 else None) or f.metrics.get("trailing_pe")
    v["forward_pe"] = f.metrics.get("forward_pe")
    g = v["forward_eps_growth"] if v["forward_eps_growth"] is not None else v["eps_cagr_3y"]
    v["peg"] = (v["trailing_pe"] / (g * 100) if v["trailing_pe"] and g and g > 0 else None) or f.metrics.get("peg")
    v["price_to_sales"] = _safe_div(mcap_rep, rev[0]) if rev and mcap_rep else f.metrics.get("price_to_sales")
    v["ev_to_ebitda"] = (_safe_div(v["enterprise_value"] / fx, ebitda[0]) if ebitda and ebitda[0] > 0 and v["enterprise_value"]
                         else f.metrics.get("ev_to_ebitda"))
    v["price_to_book"] = _safe_div(mcap_rep, eq[0]) if eq and eq[0] > 0 and mcap_rep else f.metrics.get("price_to_book")
    v["earnings_yield"] = 1 / v["trailing_pe"] if v["trailing_pe"] else None

    # --- dividends
    div = [abs(x) for x in _vals(f, "dividends_paid")]
    rate = f.metrics.get("dividend_rate")
    if rate and price:
        v["dividend_yield"] = rate / price  # annual dividend per share / price (both trading currency)
    elif div and mcap_rep:
        v["dividend_yield"] = div[0] / mcap_rep
    else:
        v["dividend_yield"] = None  # vendor 'dividendYield' units are inconsistent; not used
    v["payout_ratio"] = _safe_div(div[0], ni[0]) if div and ni and ni[0] > 0 else f.metrics.get("payout_ratio")
    v["dividend_fcf_coverage"] = _safe_div(fcf[0], div[0]) if div and fcf and div[0] > 0 else None
    v["dividend_growth_3y"] = _cagr(div, 3) if len(div) >= 2 else None
    v["pays_dividend"] = bool((v["dividend_yield"] or 0) > 0.002 or (div and div[0] > 0))

    # --- other
    for k in ("beta", "short_pct_float", "held_pct_institutions", "held_pct_insiders", "analyst_count",
              "recommendation_mean", "target_mean_price", "avg_volume_3m"):
        v[k] = f.metrics.get(k)

    _interpret(fm)
    fm.missing = [k for k in ("revenue_cagr_3y", "operating_margin", "roic", "free_cash_flow", "net_debt",
                              "interest_coverage", "trailing_pe", "ev_to_ebitda") if v.get(k) is None]
    if fm.years_of_data < 3:
        fm.concerns.append(f"only {fm.years_of_data} year(s) of financial statements available")
    return fm


def _interpret(fm: FundamentalMetrics) -> None:
    v, p = fm.values, fm.profile
    good, bad = fm.flags, fm.concerns
    if (v.get("revenue_cagr_3y") or 0) > 0.15:
        good.append(f"revenue growing {v['revenue_cagr_3y']:.0%} a year over 3 years")
    elif v.get("revenue_cagr_3y") is not None and v["revenue_cagr_3y"] < 0:
        bad.append(f"revenue shrinking ({v['revenue_cagr_3y']:.0%} a year over 3 years)")
    if v.get("roic") is not None and p.key not in ("bank", "insurance"):
        if v["roic"] > 0.15:
            good.append(f"ROIC {v['roic']:.0%} (high returns on capital)")
        elif v["roic"] < 0.06:
            bad.append(f"ROIC only {v['roic']:.0%}, likely below cost of capital")
    if p.key in ("bank", "insurance") and v.get("roe") is not None:
        (good if v["roe"] > 0.12 else bad if v["roe"] < 0.08 else []).append(f"ROE {v['roe']:.0%}")
    if (v.get("operating_margin_change_2y") or 0) > 0.03:
        good.append("operating margin improving")
    elif (v.get("operating_margin_change_2y") or 0) < -0.03:
        bad.append("operating margin deteriorating")
    if v.get("fcf_yield") is not None:
        if v["fcf_yield"] > 0.06:
            good.append(f"free cash flow yield {v['fcf_yield']:.1%}")
        elif v["fcf_yield"] < 0:
            bad.append("negative free cash flow")
    if p.debt_metrics_meaningful:
        nde = v.get("net_debt_to_ebitda")
        if nde is not None and nde > p.max_net_debt_ebitda:
            bad.append(f"net debt {nde:.1f}× EBITDA (above {p.max_net_debt_ebitda:.1f}× for this sector)")
        ic = v.get("interest_coverage")
        if ic is not None and ic < 3:
            bad.append(f"interest coverage only {ic:.1f}×")
        if v.get("net_debt") is not None and v["net_debt"] < 0:
            good.append("net cash balance sheet")
    if v.get("share_count_change_3y") is not None and v["share_count_change_3y"] > 0.03:
        bad.append(f"share count rising {v['share_count_change_3y']:.1%} a year (dilution)")
    if v.get("pays_dividend") and v.get("dividend_fcf_coverage") is not None and v["dividend_fcf_coverage"] < 1:
        bad.append("dividend not covered by free cash flow")
    pe = v.get("trailing_pe")
    if pe and pe > p.fair_pe * 2 and p.fair_pe:
        bad.append(f"P/E {pe:.0f} is more than twice a typical {p.key} multiple")
    if p.cyclical:
        fm.concerns.append("cyclical sector: current earnings may be near a peak or trough")
