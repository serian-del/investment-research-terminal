"""SQLite schema.

Design rules:
* Scores, recommendations and research reports are append-only: a new analysis
  adds a row, it never rewrites history (enforced by ORM events below).
* Actual and hypothetical trades live in separate tables so their returns can
  never be mixed by accident.
* Every market datum stores its source and retrieval time.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    type_annotation_map = {dict: JSON, list: JSON}


# --------------------------------------------------------------------------- settings / profile
class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict | list | str | float | None] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class InvestorProfile(Base):
    """Single-row table holding what the user told us during onboarding.
    Nothing here is ever defaulted to an assumed amount: None means 'not provided'."""

    __tablename__ = "investor_profile"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    display_name: Mapped[str | None] = mapped_column(String(80))
    declared_total_value: Mapped[float | None] = mapped_column(Float)
    declared_total_currency: Mapped[str | None] = mapped_column(String(3))
    additional_capital: Mapped[float | None] = mapped_column(Float)
    additional_capital_currency: Mapped[str | None] = mapped_column(String(3))
    objectives: Mapped[str | None] = mapped_column(Text)
    risk_appetite: Mapped[str | None] = mapped_column(String(32))
    default_timeframe: Mapped[str | None] = mapped_column(String(32))
    platform: Mapped[str | None] = mapped_column(String(32), default="Revolut")
    onboarding_step: Mapped[int] = mapped_column(Integer, default=0)
    onboarding_completed: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class CashBalance(Base):
    __tablename__ = "cash_balances"
    __table_args__ = (UniqueConstraint("account", "currency", name="uq_cash_account_ccy"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account: Mapped[str] = mapped_column(String(48), default="Main")  # e.g. General Investment, Stocks & Shares ISA
    currency: Mapped[str] = mapped_column(String(3))
    amount: Mapped[float] = mapped_column(Float)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    source: Mapped[str] = mapped_column(String(32), default="manual")


# --------------------------------------------------------------------------- securities / market data
class Security(Base):
    __tablename__ = "securities"
    ticker: Mapped[str] = mapped_column(String(24), primary_key=True)  # Yahoo-style symbol, e.g. VOD.L
    name: Mapped[str | None] = mapped_column(String(200))
    exchange: Mapped[str | None] = mapped_column(String(32))
    currency: Mapped[str | None] = mapped_column(String(3))
    quote_unit: Mapped[str | None] = mapped_column(String(4))  # e.g. GBp when LSE quotes in pence
    country: Mapped[str | None] = mapped_column(String(64))
    sector: Mapped[str | None] = mapped_column(String(64))
    industry: Mapped[str | None] = mapped_column(String(128))
    market_cap: Mapped[float | None] = mapped_column(Float)
    asset_type: Mapped[str | None] = mapped_column(String(16))  # EQUITY, ETF
    in_universe: Mapped[bool] = mapped_column(Boolean, default=False)
    universe_tags: Mapped[list | None] = mapped_column(JSON)
    key_metrics: Mapped[dict | None] = mapped_column(JSON)  # latest computed multiples, for peer comparison
    key_metrics_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source: Mapped[str | None] = mapped_column(String(32))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PriceBar(Base):
    __tablename__ = "price_history"
    __table_args__ = (UniqueConstraint("ticker", "interval", "ts", name="uq_bar"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticker: Mapped[str] = mapped_column(String(24), index=True)
    interval: Mapped[str] = mapped_column(String(4), default="1d")
    ts: Mapped[date] = mapped_column(Date, index=True)
    open: Mapped[float | None] = mapped_column(Float)
    high: Mapped[float | None] = mapped_column(Float)
    low: Mapped[float | None] = mapped_column(Float)
    close: Mapped[float] = mapped_column(Float)
    adj_close: Mapped[float | None] = mapped_column(Float)
    volume: Mapped[float | None] = mapped_column(Float)
    currency: Mapped[str | None] = mapped_column(String(4))
    source: Mapped[str] = mapped_column(String(32))
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Quote(Base):
    """Every quote fetch is kept (latest = max retrieved_at) so we can always say
    what the last verified price was and when."""

    __tablename__ = "quotes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticker: Mapped[str] = mapped_column(String(24), index=True)
    price: Mapped[float] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(4))
    price_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    previous_close: Mapped[float | None] = mapped_column(Float)
    market_status: Mapped[str | None] = mapped_column(String(16))
    delayed_minutes: Mapped[int | None] = mapped_column(Integer)
    reliability: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(32))
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class FxRate(Base):
    __tablename__ = "fx_rates"
    __table_args__ = (UniqueConstraint("base", "quote", "rate_date", "source", name="uq_fx"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    base: Mapped[str] = mapped_column(String(3))
    quote: Mapped[str] = mapped_column(String(3))
    rate: Mapped[float] = mapped_column(Float)
    rate_date: Mapped[date] = mapped_column(Date)
    source: Mapped[str] = mapped_column(String(32))
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FundamentalsSnapshot(Base):
    __tablename__ = "fundamentals_snapshots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticker: Mapped[str] = mapped_column(String(24), index=True)
    period_end: Mapped[date | None] = mapped_column(Date)
    data: Mapped[dict] = mapped_column(JSON)
    currency: Mapped[str | None] = mapped_column(String(4))
    source: Mapped[str] = mapped_column(String(32))
    reliability: Mapped[str] = mapped_column(String(16))
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


# --------------------------------------------------------------------------- portfolio
class ImportBatch(Base):
    __tablename__ = "import_batches"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    source_type: Mapped[str] = mapped_column(String(32))  # manual, csv, excel, revolut_statement, screenshot
    filename: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(16), default="previewed")  # previewed, committed, discarded
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    issues: Mapped[list | None] = mapped_column(JSON)
    raw_rows: Mapped[list | None] = mapped_column(JSON)  # exactly what was read, for audit
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Holding(Base):
    __tablename__ = "holdings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticker: Mapped[str] = mapped_column(String(24), index=True)
    account: Mapped[str] = mapped_column(String(48), default="Main")  # broker account / tax wrapper
    name: Mapped[str | None] = mapped_column(String(200))
    shares: Mapped[float] = mapped_column(Float)
    avg_price: Mapped[float | None] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(3))  # trading currency (GBP for LSE even if quoted in pence)
    category: Mapped[str | None] = mapped_column(String(32))
    category_source: Mapped[str] = mapped_column(String(8), default="auto")  # auto | user
    timeframe: Mapped[str | None] = mapped_column(String(32))
    thesis: Mapped[str | None] = mapped_column(Text)
    declared_market_value: Mapped[float | None] = mapped_column(Float)  # as the user/import stated it
    opened_at: Mapped[date | None] = mapped_column(Date)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    import_batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batches.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Transaction(Base):
    __tablename__ = "transactions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    ticker: Mapped[str | None] = mapped_column(String(24), index=True)
    type: Mapped[str] = mapped_column(String(24))  # BUY, SELL, DIVIDEND, CASH_IN, CASH_OUT, FEE, SPLIT, OTHER
    quantity: Mapped[float | None] = mapped_column(Float)
    price: Mapped[float | None] = mapped_column(Float)
    amount: Mapped[float | None] = mapped_column(Float)
    currency: Mapped[str | None] = mapped_column(String(3))
    fx_rate: Mapped[float | None] = mapped_column(Float)
    fees: Mapped[float | None] = mapped_column(Float)
    raw_type: Mapped[str | None] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(32), default="manual")
    import_batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batches.id"))
    account: Mapped[str | None] = mapped_column(String(48))  # broker account / tax wrapper, when known


class PortfolioSnapshot(Base):
    __tablename__ = "portfolio_snapshots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    snapshot_date: Mapped[date] = mapped_column(Date, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    total_value_base: Mapped[float] = mapped_column(Float)
    cash_base: Mapped[float] = mapped_column(Float)
    invested_base: Mapped[float] = mapped_column(Float)
    unrealised_pl_base: Mapped[float | None] = mapped_column(Float)
    realised_pl_base: Mapped[float | None] = mapped_column(Float)
    base_currency: Mapped[str] = mapped_column(String(3), default="GBP")
    detail: Mapped[dict | None] = mapped_column(JSON)
    data_quality: Mapped[dict | None] = mapped_column(JSON)


# --------------------------------------------------------------------------- research
class StockScore(Base):
    __tablename__ = "stock_scores"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticker: Mapped[str] = mapped_column(String(24), index=True)
    strategy: Mapped[str] = mapped_column(String(16))  # long_term | swing
    scored_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    total: Mapped[float] = mapped_column(Float)
    confidence: Mapped[str] = mapped_column(String(8))
    coverage: Mapped[float] = mapped_column(Float)  # share of weight backed by data
    categories: Mapped[dict] = mapped_column(JSON)
    evidence: Mapped[list] = mapped_column(JSON)
    weaknesses: Mapped[list] = mapped_column(JSON)
    weights: Mapped[dict] = mapped_column(JSON)
    data_as_of: Mapped[dict | None] = mapped_column(JSON)


class Recommendation(Base):
    __tablename__ = "recommendations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticker: Mapped[str] = mapped_column(String(24), index=True)
    strategy: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    label: Mapped[str] = mapped_column(String(16))  # STRONG BUY .. SELL (research classification)
    portfolio_action: Mapped[str | None] = mapped_column(String(32))  # for held names: ADD, HOLD, TRIM, EXIT
    is_held: Mapped[bool] = mapped_column(Boolean, default=False)
    score_id: Mapped[int | None] = mapped_column(ForeignKey("stock_scores.id"))
    score: Mapped[float | None] = mapped_column(Float)
    price_at_rec: Mapped[float | None] = mapped_column(Float)
    currency: Mapped[str | None] = mapped_column(String(4))
    ideal_entry: Mapped[float | None] = mapped_column(Float)
    entry_low: Mapped[float | None] = mapped_column(Float)
    entry_high: Mapped[float | None] = mapped_column(Float)
    target: Mapped[float | None] = mapped_column(Float)
    stop: Mapped[float | None] = mapped_column(Float)
    risk_reward: Mapped[float | None] = mapped_column(Float)
    rationale: Mapped[str | None] = mapped_column(Text)
    detail: Mapped[dict | None] = mapped_column(JSON)


class ResearchReport(Base):
    __tablename__ = "research_reports"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticker: Mapped[str] = mapped_column(String(24), index=True)
    strategy: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    recommendation_id: Mapped[int | None] = mapped_column(ForeignKey("recommendations.id"))
    report: Mapped[dict] = mapped_column(JSON)
    markdown: Mapped[str | None] = mapped_column(Text)


class NewsItem(Base):
    __tablename__ = "news_items"
    __table_args__ = (UniqueConstraint("url", name="uq_news_url"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticker: Mapped[str | None] = mapped_column(String(24), index=True)
    title: Mapped[str] = mapped_column(String(500))
    url: Mapped[str] = mapped_column(String(1000))
    publisher: Mapped[str | None] = mapped_column(String(120))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    category: Mapped[str | None] = mapped_column(String(32))  # filing, news, insider, social, analyst
    verification: Mapped[str] = mapped_column(String(16), default="reported")  # verified|reported|speculative|social
    source: Mapped[str] = mapped_column(String(32))
    summary: Mapped[str | None] = mapped_column(Text)


class Catalyst(Base):
    __tablename__ = "catalysts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticker: Mapped[str | None] = mapped_column(String(24), index=True)
    kind: Mapped[str] = mapped_column(String(32))  # earnings, dividend, product, regulatory, macro, insider
    event_date: Mapped[date | None] = mapped_column(Date, index=True)
    description: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(32))
    source_url: Mapped[str | None] = mapped_column(String(1000))
    verification: Mapped[str] = mapped_column(String(16), default="reported")
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --------------------------------------------------------------------------- watchlists / trades
class Watchlist(Base):
    __tablename__ = "watchlists"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    kind: Mapped[str] = mapped_column(String(24))  # long_term, swing, undervalued, growth, dividend, near_entry, custom
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    items: Mapped[list["WatchlistItem"]] = relationship(back_populates="watchlist", cascade="all, delete-orphan")


class WatchlistItem(Base):
    __tablename__ = "watchlist_items"
    __table_args__ = (UniqueConstraint("watchlist_id", "ticker", name="uq_wl_item"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    watchlist_id: Mapped[int] = mapped_column(ForeignKey("watchlists.id"))
    ticker: Mapped[str] = mapped_column(String(24))
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    price_when_added: Mapped[float | None] = mapped_column(Float)
    original_recommendation_id: Mapped[int | None] = mapped_column(ForeignKey("recommendations.id"))
    original_score: Mapped[float | None] = mapped_column(Float)
    original_label: Mapped[str | None] = mapped_column(String(16))
    entry_low: Mapped[float | None] = mapped_column(Float)
    entry_high: Mapped[float | None] = mapped_column(Float)
    target: Mapped[float | None] = mapped_column(Float)
    stop: Mapped[float | None] = mapped_column(Float)
    thesis: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    watchlist: Mapped[Watchlist] = relationship(back_populates="items")


class _TradeColumns:
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticker: Mapped[str] = mapped_column(String(24), index=True)
    strategy: Mapped[str] = mapped_column(String(16))  # long_term | swing
    market: Mapped[str | None] = mapped_column(String(16))  # US, UK, EU, Other
    direction: Mapped[str] = mapped_column(String(5), default="LONG")
    status: Mapped[str] = mapped_column(String(8), default="OPEN")  # OPEN | CLOSED
    entry_date: Mapped[date] = mapped_column(Date)
    entry_price: Mapped[float] = mapped_column(Float)
    shares: Mapped[float] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(3))
    entry_fx_to_base: Mapped[float | None] = mapped_column(Float)
    stop: Mapped[float | None] = mapped_column(Float)
    initial_stop: Mapped[float | None] = mapped_column(Float)  # never changes after entry
    target: Mapped[float | None] = mapped_column(Float)
    fees: Mapped[float] = mapped_column(Float, default=0.0)
    exit_date: Mapped[date | None] = mapped_column(Date)
    exit_price: Mapped[float | None] = mapped_column(Float)
    exit_fx_to_base: Mapped[float | None] = mapped_column(Float)
    exit_reason: Mapped[str | None] = mapped_column(String(64))
    score_at_entry: Mapped[float | None] = mapped_column(Float)
    recommendation_id: Mapped[int | None] = mapped_column(Integer)
    thesis: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    stop_history: Mapped[list | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ActualTrade(_TradeColumns, Base):
    __tablename__ = "actual_trades"


class HypotheticalTrade(_TradeColumns, Base):
    __tablename__ = "hypothetical_trades"
    origin: Mapped[str] = mapped_column(String(16), default="manual")  # manual | auto_recommendation | simulation


# --------------------------------------------------------------------------- alerts / journal / jobs
class AlertRule(Base):
    __tablename__ = "alert_rules"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticker: Mapped[str | None] = mapped_column(String(24), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AlertEvent(Base):
    __tablename__ = "alerts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    rule_id: Mapped[int | None] = mapped_column(ForeignKey("alert_rules.id"))
    ticker: Mapped[str | None] = mapped_column(String(24), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    severity: Mapped[str] = mapped_column(String(8), default="info")
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    dedupe_key: Mapped[str | None] = mapped_column(String(128), index=True)
    acknowledged: Mapped[bool] = mapped_column(Boolean, default=False)


class JournalEntry(Base):
    __tablename__ = "journal_entries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ticker: Mapped[str | None] = mapped_column(String(24))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    tags: Mapped[list | None] = mapped_column(JSON)


class BacktestRun(Base):
    """A stored simulation. Simulated trades live here, never in the trade journal."""
    __tablename__ = "backtest_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    kind: Mapped[str] = mapped_column(String(16))  # single | walk_forward
    params: Mapped[dict] = mapped_column(JSON)
    stats: Mapped[dict] = mapped_column(JSON)
    trades: Mapped[list] = mapped_column(JSON)
    equity: Mapped[dict] = mapped_column(JSON)
    folds: Mapped[list | None] = mapped_column(JSON)
    notes: Mapped[list | None] = mapped_column(JSON)


class BenchmarkLevel(Base):
    __tablename__ = "benchmark_performance"
    __table_args__ = (UniqueConstraint("benchmark", "ts", name="uq_bench"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    benchmark: Mapped[str] = mapped_column(String(32))
    proxy_ticker: Mapped[str] = mapped_column(String(24))
    ts: Mapped[date] = mapped_column(Date)
    close: Mapped[float] = mapped_column(Float)
    close_base: Mapped[float | None] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(32))


class JobRun(Base):
    __tablename__ = "job_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job: Mapped[str] = mapped_column(String(32), index=True)
    trigger: Mapped[str] = mapped_column(String(12))  # scheduled | manual
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(12), default="running")
    message: Mapped[str | None] = mapped_column(Text)
    output_path: Mapped[str | None] = mapped_column(String(500))


class IsaSubscription(Base):
    """Money paid into an ISA (counts toward the annual allowance). Recorded by you, never guessed."""
    __tablename__ = "isa_subscriptions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    paid_on: Mapped[date] = mapped_column(Date, index=True)
    amount: Mapped[float] = mapped_column(Float)  # GBP
    account: Mapped[str] = mapped_column(String(48), default="Stocks & Shares ISA")
    note: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ThesisReview(Base):
    """A dated check of a holding against its thesis. Append-only: later checks never replace earlier ones."""
    __tablename__ = "thesis_reviews"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticker: Mapped[str] = mapped_column(String(24), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    status: Mapped[str] = mapped_column(String(12))  # intact | watch | weakening | broken | no data
    price: Mapped[float | None] = mapped_column(Float)
    currency: Mapped[str | None] = mapped_column(String(3))
    review_level: Mapped[float | None] = mapped_column(Float)
    pillars: Mapped[list] = mapped_column(JSON)       # [{key,label,value,threshold,op,result,as_of,source}]
    valuation: Mapped[dict | None] = mapped_column(JSON)
    notes: Mapped[list | None] = mapped_column(JSON)


# --------------------------------------------------------------------------- terminal
class MarketSnapshot(Base):
    """One pull of the market monitor (indices, rates, FX, commodities, crypto, peers). Rows are kept so
    the terminal can show the last good board, with its time, when a refresh fails."""
    __tablename__ = "market_snapshots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    source: Mapped[str] = mapped_column(String(32))
    rows: Mapped[list] = mapped_column(JSON)   # [{group,label,ticker,last,prev,chg_pct,ccy,as_of}]
    errors: Mapped[list | None] = mapped_column(JSON)


class MacroObservation(Base):
    """An official macro data point (FRED, Bank of England, ONS) with its source."""
    __tablename__ = "macro_observations"
    __table_args__ = (UniqueConstraint("series", "obs_date", name="uq_macro_obs"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    series: Mapped[str] = mapped_column(String(40), index=True)
    obs_date: Mapped[date] = mapped_column(Date, index=True)
    value: Mapped[float] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(32))
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --------------------------------------------------------------------------- append-only guards
class HistoryOverwriteError(RuntimeError):
    pass


def _forbid(mapper, connection, target):  # noqa: ARG001
    raise HistoryOverwriteError(
        f"{type(target).__name__} rows are historical records and cannot be changed or deleted"
    )


for _cls in (StockScore, Recommendation, ResearchReport, ThesisReview):
    event.listen(_cls, "before_update", _forbid)
    event.listen(_cls, "before_delete", _forbid)


def _guard_initial_stop(mapper, connection, target):  # noqa: ARG001
    """The initial stop of a trade is a record of the plan made before entry."""
    from sqlalchemy import inspect

    hist = inspect(target).attrs.initial_stop.history
    if hist.deleted and hist.deleted[0] is not None:
        raise HistoryOverwriteError("initial_stop is fixed at entry and cannot be edited")


for _cls in (ActualTrade, HypotheticalTrade):
    event.listen(_cls, "before_update", _guard_initial_stop)
