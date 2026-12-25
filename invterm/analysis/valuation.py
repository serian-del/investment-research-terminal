"""Intrinsic value estimates: DCF, residual-income (for financials) and
comparable multiples. Every output carries its assumptions. These are model
estimates, not verified market values.

The DCF values the whole business first and the shares second. Cash flow is taken before interest, so it
belongs to lenders and shareholders together; it is discounted at the blended cost of both (WACC); net debt
is then subtracted once to leave what belongs to shareholders. Reported free cash flow is after interest, so
subtracting debt from a value built on it would charge the company for its debt twice.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np

from invterm.analysis.fundamentals import FundamentalMetrics

RISK_FREE = {"USD": 0.0425, "GBP": 0.0450, "EUR": 0.0275, "CHF": 0.0100, "SEK": 0.0250, "DKK": 0.0250,
             "NOK": 0.0375, "CAD": 0.0325, "AUD": 0.0425, "JPY": 0.0125, "HKD": 0.0400}
TERMINAL_GROWTH = {"USD": 0.025, "GBP": 0.02, "EUR": 0.02}
EQUITY_RISK_PREMIUM = 0.05
DISCOUNT_FLOOR, DISCOUNT_CAP = 0.07, 0.14   # limits on the cost of equity
WACC_FLOOR = 0.06                           # the blended rate can sit below the cost of equity, but not below this
DEBT_SPREAD = 0.015                         # over the government yield, when the interest bill is not reported
COST_OF_DEBT_CAP = 0.12


@dataclass
class ValuationResult:
    method: str
    value_per_share: float | None   # in trading currency
    low: float | None = None
    high: float | None = None
    assumptions: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    applicable: bool = True


@dataclass(frozen=True)
class DcfInputs:
    """Every number the DCF uses. Money is in the reporting currency; rates are fractions (0.05 = 5%)."""
    fcf_reported: float             # free cash flow as reported, after interest
    interest_paid: float
    interest_earned: float
    tax_rate: float
    growth: float                   # first forecast year; fades in a straight line toward terminal_growth
    years: int
    terminal_growth: float
    risk_free: float
    beta: float
    equity_premium: float
    cost_of_debt: float             # before tax
    debt_weight: float              # debt / (debt + market value of the shares)
    debt: float
    cash: float
    shares: float
    fx: float = 1.0                 # reporting currency -> trading currency
    currency: str = ""              # reporting currency
    discount_override: float | None = None

    @property
    def fcf(self) -> float:
        """Cash flow before interest: add back the after-tax interest bill, take out after-tax interest income
        (the cash that earned it is added separately)."""
        return self.fcf_reported + (self.interest_paid - self.interest_earned) * (1 - self.tax_rate)

    @property
    def cost_of_equity_formula(self) -> float:
        return self.risk_free + self.beta * self.equity_premium

    @property
    def cost_of_equity(self) -> float:
        return min(max(self.cost_of_equity_formula, DISCOUNT_FLOOR), DISCOUNT_CAP)

    @property
    def wacc_formula(self) -> float:
        return (self.cost_of_equity * (1 - self.debt_weight)
                + self.cost_of_debt * (1 - self.tax_rate) * self.debt_weight)

    @property
    def discount_rate(self) -> float:
        return self.discount_override if self.discount_override is not None else max(self.wacc_formula, WACC_FLOOR)

    @property
    def terminal_growth_used(self) -> float:
        """Kept at least 3 points under the discount rate: closer than that and the final value explodes."""
        return min(self.terminal_growth, self.discount_rate - 0.03)


@dataclass(frozen=True)
class DcfSteps:
    """The DCF worked through in order, so each figure can be shown and checked."""
    rows: list[dict]                # year, growth, cash_flow, discount_factor, present_value
    pv_forecast: float
    terminal_value: float           # at the end of the last forecast year
    pv_terminal: float
    enterprise_value: float
    equity_value: float
    per_share: float                # trading currency

    @property
    def terminal_share(self) -> float:
        return self.pv_terminal / self.enterprise_value


def run_dcf(i: DcfInputs) -> DcfSteps:
    """Cash flows -> value of the business -> less debt, plus cash -> value of the shares -> per share."""
    r, tg, cash_flow, rows = i.discount_rate, i.terminal_growth_used, i.fcf, []
    for yr in range(1, i.years + 1):
        g = i.growth + (tg - i.growth) * (yr - 1) / i.years
        cash_flow *= 1 + g
        factor = 1 / (1 + r) ** yr
        rows.append({"year": yr, "growth": g, "cash_flow": cash_flow, "discount_factor": factor,
                     "present_value": cash_flow * factor})
    pv = sum(x["present_value"] for x in rows)
    tv = cash_flow * (1 + tg) / (r - tg)
    pv_tv = tv * rows[-1]["discount_factor"]
    equity = pv + pv_tv - i.debt + i.cash
    return DcfSteps(rows, pv, tv, pv_tv, pv + pv_tv, equity, equity / i.shares * i.fx)


def dcf_scenarios(i: DcfInputs) -> tuple[DcfInputs, DcfInputs]:
    """(bear, bull): slower growth at a higher rate, faster growth at a lower one, over the same number of years."""
    r = i.discount_rate
    return (replace(i, growth=i.growth - 0.05, discount_override=r + 0.01),
            replace(i, growth=max(i.growth, min(i.growth + 0.04, 0.30)), discount_override=r - 0.01))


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
    dcf_inputs: DcfInputs | None = None  # what the DCF was built from, for the page that lets you change it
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


def dcf_inputs(fm: FundamentalMetrics, shares: float | None, currency_report: str, fx: float = 1.0,
               growth: float | None = None, discount: float | None = None, years: int | None = None,
               terminal_growth: float | None = None) -> tuple[DcfInputs, dict, list[str]] | str:
    """The terminal's own inputs with where they came from, or the reason a DCF cannot be done."""
    v, notes = fm.values, []
    # normalise: 3-year average smooths one-offs (tax payments, working capital swings); cyclicals always
    latest, avg3 = v.get("free_cash_flow"), v.get("fcf_avg_3y")
    use_avg = fm.profile.cyclical or latest is None
    reported = avg3 if use_avg else (min(latest, avg3 * 1.5) if avg3 and avg3 > 0 and latest > 0 else latest)
    if reported is None or shares is None or shares <= 0:
        return "free cash flow or share count unavailable"
    _, a = cost_of_equity(currency_report, v.get("beta"))
    rf, tax = a["risk_free"], v.get("tax_rate", 0.25)

    debt, cash = v.get("total_debt"), v.get("cash")
    if debt is None or cash is None:  # only the net figure is known, or neither
        net = v.get("net_debt")
        if net is None:
            notes.append("debt or cash not reported: the missing figure is treated as zero")
            debt, cash = debt or 0.0, cash or 0.0
        else:
            debt, cash = max(net, 0.0), max(-net, 0.0)
    paid = v.get("interest_expense_avg_3y" if use_avg else "interest_expense")
    earned = v.get("interest_income_avg_3y" if use_avg else "interest_income")
    if paid is None:
        kd, kd_source = rf + DEBT_SPREAD, f"government yield + {DEBT_SPREAD:.1%} (interest bill not reported)"
        paid = debt * kd
        if debt:
            notes.append("interest bill not reported for the latest year: estimated from the debt")
    elif debt > 0:
        kd = min(max(paid / debt, rf), COST_OF_DEBT_CAP)
        kd_source = "interest paid / total debt" + ("" if abs(kd - paid / debt) < 1e-9 else
                                                    f" is {paid / debt:.1%}, held between the government yield and 12%")
    else:
        kd, kd_source = rf + DEBT_SPREAD, "no debt"
    if earned is None:
        earned = 0.0
        if cash:
            notes.append("interest income not reported separately: cash flow may include some")
    # income on long-term investments, which are not in the cash figure, stays in the cash flow
    earned = min(earned, cash * (rf + DEBT_SPREAD))
    mcap = v.get("market_cap")
    equity_market = mcap / (fx or 1.0) if mcap else None
    if debt and not equity_market:
        notes.append("no market value for the shares: discounted at the cost of equity alone")
    weight = debt / (debt + equity_market) if equity_market else 0.0

    if growth is None:
        cands = [x for x in (v.get("revenue_cagr_3y"), v.get("forward_eps_growth")) if x is not None]
        growth = float(np.clip(np.mean(cands), -0.05, 0.25)) if cands else 0.03
    if years is None:  # fast growers fade over 10 years; slower ones over 5
        years = 10 if growth > 0.08 else 5
    tg = terminal_growth if terminal_growth is not None else TERMINAL_GROWTH.get(currency_report, 0.02)
    i = DcfInputs(reported, paid, earned, tax, growth, years, tg, rf, a["beta_used"], EQUITY_RISK_PREMIUM, kd, weight,
                  debt, cash, shares, fx, currency_report, discount or None)
    if i.fcf <= 0:
        return "free cash flow is negative; DCF not meaningful"
    a.update({"base_fcf_basis": "3y average" if use_avg else "latest year (capped at 1.5x the 3y average)",
              "cost_of_debt_source": kd_source})
    return i, a, notes


def dcf(fm: FundamentalMetrics, shares: float | None, currency_report: str, fx: float = 1.0,
        growth: float | None = None, discount: float | None = None, years: int | None = None,
        terminal_growth: float | None = None) -> ValuationResult:
    if not fm.profile.use_dcf:
        return ValuationResult("DCF", None, applicable=False,
                               notes=[f"DCF not used for {fm.profile.key}: {fm.profile.note}"])
    got = dcf_inputs(fm, shares, currency_report, fx, growth, discount, years, terminal_growth)
    if isinstance(got, str):
        return ValuationResult("DCF", None, notes=[got])
    i, a, notes = got
    steps = run_dcf(i)
    bear, bull = (run_dcf(x).per_share for x in dcf_scenarios(i))
    a.update({"inputs": i, "discount_rate": i.discount_rate, "cost_of_equity": i.cost_of_equity,
              "cost_of_debt": i.cost_of_debt, "debt_weight": i.debt_weight, "tax_rate": i.tax_rate,
              "reported_fcf": i.fcf_reported, "base_fcf": i.fcf, "stage1_growth": i.growth, "stage1_years": i.years,
              "terminal_growth": i.terminal_growth_used, "net_debt": i.debt - i.cash,
              "terminal_value_share": steps.terminal_share})
    if steps.terminal_share > 0.8:
        notes.append("over 80% of value comes from the terminal value; highly assumption-sensitive")
    if steps.per_share <= 0:
        return ValuationResult("DCF", None, assumptions=a, notes=["debt is larger than the value of the business"] + notes)
    return ValuationResult("DCF", steps.per_share, bear if bear > 0 else None, bull, assumptions=a, notes=notes)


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
    base = dcf(fm, shares, currency_report, fx)
    methods = [base]
    inputs = base.assumptions.get("inputs")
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
        return ValuationSummary(price, currency, methods, fair, bear, bull, None, None, label, inputs)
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
    return ValuationSummary(price, currency, methods, fair, bear, bull, upside, mos, label, inputs)
