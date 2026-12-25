"""Provider interfaces and the provenance record every datum carries.

Adapters translate a vendor's data into these neutral shapes so a provider can
be swapped without touching analysis code.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from enum import Enum
from typing import Protocol, runtime_checkable

import pandas as pd


class Reliability(str, Enum):
    OFFICIAL = "official"      # regulator / central bank (SEC EDGAR, ECB)
    VENDOR = "vendor"          # paid, licensed data vendor
    UNOFFICIAL = "unofficial"  # free, unofficial endpoints (Yahoo, Stooq)
    USER = "user"              # typed or imported by the user
    DERIVED = "derived"        # computed by this app from other data
    SAMPLE = "sample"          # synthetic offline data, never real


class ProviderError(RuntimeError):
    """Raised when a provider cannot supply data. Callers fall back or report;
    they never silently substitute something else."""


@dataclass
class Provenance:
    source: str
    retrieved_at: datetime
    reliability: Reliability
    as_of: datetime | None = None          # time the value refers to (price time, statement date)
    currency: str | None = None
    market_status: str | None = None       # open, closed, pre, post, unknown
    delayed_minutes: int | None = None
    notes: list[str] = field(default_factory=list)

    def age_minutes(self, now: datetime | None = None) -> float | None:
        ref = self.as_of or self.retrieved_at
        if ref is None:
            return None
        now = now or datetime.now(timezone.utc)
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        return (now - ref).total_seconds() / 60.0

    def to_dict(self) -> dict:
        d = asdict(self)
        d["reliability"] = self.reliability.value
        for k in ("retrieved_at", "as_of"):
            if d[k] is not None:
                d[k] = d[k].isoformat()
        return d


@dataclass
class QuoteData:
    ticker: str
    price: float               # in `currency` major units (pence converted to pounds)
    currency: str
    previous_close: float | None
    provenance: Provenance
    quote_unit: str | None = None  # original unit if converted (e.g. GBp)
    volume: float | None = None
    name: str | None = None

    @property
    def change_pct(self) -> float | None:
        if self.previous_close:
            return (self.price / self.previous_close - 1.0) * 100.0
        return None


@dataclass
class PriceHistory:
    ticker: str
    bars: pd.DataFrame  # index: DatetimeIndex (tz-naive dates); cols open high low close adj_close volume
    currency: str
    interval: str
    provenance: Provenance
    quote_unit: str | None = None


@dataclass
class Fundamentals:
    """Normalised fundamentals.

    profile:  name, sector, industry, country, exchange, currency (trading),
              financial_currency (reporting), market_cap, shares_outstanding, summary
    metrics:  point-in-time ratios as reported by the source (see METRIC_FIELDS)
    annual:   {field: [(period_end ISO date, value), ...]} newest first (see STATEMENT_FIELDS)
    quarterly: same shape, for recent quarters
    """

    ticker: str
    profile: dict
    metrics: dict
    annual: dict
    quarterly: dict
    provenance: Provenance

    def series(self, name: str, quarterly: bool = False) -> list[tuple[str, float]]:
        src = self.quarterly if quarterly else self.annual
        return [(p, v) for p, v in src.get(name, []) if v is not None and v == v]

    def latest(self, name: str) -> float | None:
        s = self.series(name)
        return s[0][1] if s else None


@dataclass
class FxQuote:
    base: str
    quote: str
    rate: float
    rate_date: date
    provenance: Provenance


@dataclass
class NewsArticle:
    ticker: str | None
    title: str
    url: str
    publisher: str | None
    published_at: datetime | None
    category: str
    verification: str
    source: str
    summary: str | None = None


@dataclass
class CalendarEvent:
    ticker: str | None
    kind: str
    event_date: date | None
    description: str
    source: str
    source_url: str | None = None
    verification: str = "reported"


@dataclass
class SearchResult:
    ticker: str
    name: str | None
    exchange: str | None
    asset_type: str | None
    currency: str | None = None


METRIC_FIELDS = [
    "trailing_pe", "forward_pe", "peg", "price_to_sales", "price_to_book", "ev_to_ebitda",
    "enterprise_value", "dividend_yield", "payout_ratio", "dividend_rate", "five_year_avg_dividend_yield",
    "beta", "roe", "roa", "gross_margin", "operating_margin", "net_margin",
    "debt_to_equity", "current_ratio", "quick_ratio", "revenue_growth", "earnings_growth",
    "forward_eps", "trailing_eps", "target_mean_price", "target_low_price", "target_high_price",
    "analyst_count", "recommendation_mean", "short_pct_float", "held_pct_institutions", "held_pct_insiders",
    "avg_volume_3m", "avg_volume_10d", "fifty_two_week_high", "fifty_two_week_low",
]

STATEMENT_FIELDS = [
    # income
    "revenue", "gross_profit", "operating_income", "ebit", "ebitda", "net_income", "diluted_eps",
    "interest_expense", "interest_income", "pretax_income", "tax_provision",
    # balance sheet
    "total_assets", "total_liabilities", "total_equity", "total_debt", "cash", "current_assets",
    "current_liabilities", "invested_capital", "shares_outstanding", "net_debt",
    # cash flow
    "operating_cash_flow", "capex", "free_cash_flow", "dividends_paid", "buybacks", "stock_based_comp",
]


@runtime_checkable
class PriceProvider(Protocol):
    name: str

    def get_quote(self, ticker: str) -> QuoteData: ...

    def get_history(self, ticker: str, start: date | None = None, end: date | None = None,
                    interval: str = "1d") -> PriceHistory: ...


@runtime_checkable
class FundamentalsProvider(Protocol):
    name: str

    def get_fundamentals(self, ticker: str) -> Fundamentals: ...


@runtime_checkable
class FxProvider(Protocol):
    name: str

    def get_rate(self, base: str, quote: str, on: date | None = None) -> FxQuote: ...


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
