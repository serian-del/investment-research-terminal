"""Default research parameters. All are starting points, editable in Settings
and stored in the database; the code always reads the stored values."""
from __future__ import annotations

LONG_TERM_WEIGHTS: dict[str, float] = {
    "financial_quality": 20,
    "growth": 15,
    "valuation": 20,
    "competitive_advantage": 15,
    "balance_sheet_cash_flow": 15,
    "management_capital_allocation": 5,
    "catalysts_outlook": 5,
    "dividend_quality": 5,
}

SWING_WEIGHTS: dict[str, float] = {
    "trend_strength": 20,
    "momentum": 15,
    "relative_strength": 15,
    "volume_confirmation": 15,
    "technical_setup": 15,
    "catalysts": 10,
    "risk_reward": 10,
}

# (lower bound inclusive, label)
RECOMMENDATION_THRESHOLDS: list[tuple[float, str]] = [
    (85, "STRONG BUY"),
    (70, "BUY"),
    (50, "HOLD"),
    (30, "REDUCE"),
    (0, "SELL"),
]

RISK_LIMITS: dict[str, float] = {
    "max_risk_per_trade_pct": 1.0,        # planned loss as % of portfolio value
    "max_single_stock_pct": 15.0,
    "max_sector_pct": 35.0,
    "max_country_pct": 70.0,
    "max_speculative_pct": 15.0,
    "max_cash_deploy_per_idea_pct": 50.0,  # never put all available cash into one idea
    "min_cash_pct": 5.0,
    "leverage_allowed": 0.0,
    "min_avg_daily_value_gbp": 250_000.0,  # liquidity floor for screening
    "min_price": 1.0,                      # penny-stock exclusion (native units, GBP/USD/EUR)
    "min_market_cap_gbp": 100_000_000.0,
}

ALLOCATION_CATEGORIES: list[str] = [
    "Long-term core",
    "Growth",
    "Value",
    "Dividend",
    "Swing trading",
    "Speculative",
    "Cash",
]

# ETF proxies where index data is not freely available.
BENCHMARKS: dict[str, dict[str, str]] = {
    "S&P 500": {"ticker": "SPY", "currency": "USD"},
    "NASDAQ-100": {"ticker": "QQQ", "currency": "USD"},
    "FTSE 100": {"ticker": "ISF.L", "currency": "GBP"},
    "MSCI World": {"ticker": "URTH", "currency": "USD"},
    "FTSE All-World": {"ticker": "VWRP.L", "currency": "GBP"},
    "STOXX Europe 600": {"ticker": "EXSA.DE", "currency": "EUR"},
}

SUPPORTED_CURRENCIES = ["GBP", "USD", "EUR", "CHF", "SEK", "NOK", "DKK", "JPY", "CAD", "AUD", "HKD"]

DEFAULT_SETTINGS: dict[str, object] = {
    "long_term_weights": LONG_TERM_WEIGHTS,
    "swing_weights": SWING_WEIGHTS,
    "recommendation_thresholds": RECOMMENDATION_THRESHOLDS,
    "risk_limits": RISK_LIMITS,
    "allocation_categories": ALLOCATION_CATEGORIES,
    "benchmarks": BENCHMARKS,
    "base_currency": "GBP",
}
# The swing book's own defaults live in invterm/swing/book.py (setting `swing_book`).
