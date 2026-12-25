"""Yahoo Finance adapter (via the open-source `yfinance` library).

Yahoo has no official public API: data is free but unofficial, may be rate
limited, and its non-US fundamentals are thinner. Everything from here is
labelled Reliability.UNOFFICIAL.
"""
from __future__ import annotations

import logging
import math
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from invterm.providers.base import (
    CalendarEvent,
    Fundamentals,
    FxQuote,
    NewsArticle,
    PriceHistory,
    Provenance,
    ProviderError,
    QuoteData,
    Reliability,
    SearchResult,
    utcnow,
)
from invterm.providers.markets import exchange_for, market_status, normalise_unit

log = logging.getLogger(__name__)

INFO_MAP = {
    "trailingPE": "trailing_pe", "forwardPE": "forward_pe", "trailingPegRatio": "peg", "pegRatio": "peg",
    "priceToSalesTrailing12Months": "price_to_sales", "priceToBook": "price_to_book",
    "enterpriseToEbitda": "ev_to_ebitda", "enterpriseValue": "enterprise_value",
    "dividendYield": "dividend_yield", "payoutRatio": "payout_ratio", "dividendRate": "dividend_rate",
    "fiveYearAvgDividendYield": "five_year_avg_dividend_yield", "beta": "beta",
    "returnOnEquity": "roe", "returnOnAssets": "roa", "grossMargins": "gross_margin",
    "operatingMargins": "operating_margin", "profitMargins": "net_margin", "debtToEquity": "debt_to_equity",
    "currentRatio": "current_ratio", "quickRatio": "quick_ratio", "revenueGrowth": "revenue_growth",
    "earningsGrowth": "earnings_growth", "forwardEps": "forward_eps", "trailingEps": "trailing_eps",
    "targetMeanPrice": "target_mean_price", "targetLowPrice": "target_low_price",
    "targetHighPrice": "target_high_price", "numberOfAnalystOpinions": "analyst_count",
    "recommendationMean": "recommendation_mean", "shortPercentOfFloat": "short_pct_float",
    "heldPercentInstitutions": "held_pct_institutions", "heldPercentInsiders": "held_pct_insiders",
    "averageVolume": "avg_volume_3m", "averageVolume10days": "avg_volume_10d",
    "fiftyTwoWeekHigh": "fifty_two_week_high", "fiftyTwoWeekLow": "fifty_two_week_low",
}

INCOME_MAP = {
    "Total Revenue": "revenue", "Gross Profit": "gross_profit", "Operating Income": "operating_income",
    "EBIT": "ebit", "EBITDA": "ebitda", "Net Income": "net_income",
    "Net Income Common Stockholders": "net_income", "Diluted EPS": "diluted_eps",
    "Interest Expense": "interest_expense", "Interest Income": "interest_income",
    "Pretax Income": "pretax_income", "Tax Provision": "tax_provision",
}
BALANCE_MAP = {
    "Total Assets": "total_assets", "Total Liabilities Net Minority Interest": "total_liabilities",
    "Stockholders Equity": "total_equity", "Total Debt": "total_debt",
    # broader figure first: large technology companies hold most of their cash as short-term investments
    "Cash Cash Equivalents And Short Term Investments": "cash", "Cash And Cash Equivalents": "cash",
    "Current Assets": "current_assets", "Current Liabilities": "current_liabilities",
    "Invested Capital": "invested_capital", "Ordinary Shares Number": "shares_outstanding", "Net Debt": "net_debt",
}
CASHFLOW_MAP = {
    "Operating Cash Flow": "operating_cash_flow", "Capital Expenditure": "capex", "Free Cash Flow": "free_cash_flow",
    "Cash Dividends Paid": "dividends_paid", "Repurchase Of Capital Stock": "buybacks",
    "Stock Based Compensation": "stock_based_comp",
}

# Yahoo returns these ratios as fractions except dividendYield, which since 2025 is in percent.
PERCENT_FIELDS = {"dividend_yield", "five_year_avg_dividend_yield"}


def _yf():
    try:
        import yfinance as yf  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover
        raise ProviderError("yfinance is not installed") from exc
    return yf


def _clean(v):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v
    return None if math.isnan(f) or math.isinf(f) else f


def _statement_to_series(df: pd.DataFrame | None, mapping: dict) -> dict:
    out: dict[str, list] = {}
    if df is None or df.empty:
        return out
    for raw, canon in mapping.items():
        if raw in df.index and canon not in out:
            row = df.loc[raw]
            pts = []
            for col, val in row.items():
                v = _clean(val)
                if v is None:
                    continue
                pts.append((pd.Timestamp(col).date().isoformat(), v))
            pts.sort(key=lambda x: x[0], reverse=True)
            if pts:
                out[canon] = pts
    return out


def _retry(fn, attempts: int = 3, base_delay: float = 1.5):
    """Yahoo rate-limits bursts (HTTP 429). Retry with backoff before giving up."""
    import time

    last = None
    for i in range(attempts):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            last = exc
            msg = str(exc).lower()
            if "too many requests" in msg or "rate limit" in msg or "429" in msg or "timed out" in msg:
                time.sleep(base_delay * (2 ** i))
                continue
            raise
    raise last


def is_us_listing(ticker: str) -> bool:
    from invterm.providers.markets import is_crypto

    return "." not in ticker and not ticker.startswith("^") and "=" not in ticker and not is_crypto(ticker)


def extended_session(ticker: str, bar_time) -> str | None:
    """'pre' / 'post' if the latest 1-minute bar of a US listing falls outside regular hours (09:30-16:00
    New York). A pre-market bar only counts on its own day. An after-hours bar is the last trade there is
    until the next pre-market opens, so it still counts overnight and over the weekend: Revolut shows the
    Friday after-hours price all weekend, and so does this."""
    from zoneinfo import ZoneInfo

    if not is_us_listing(ticker):
        return None
    ny = ZoneInfo("America/New_York")
    local = bar_time.astimezone(ny)
    now = datetime.now(ny)
    if local.weekday() >= 5 or local.date() > now.date():
        return None
    hm = (local.hour, local.minute)
    if hm < (9, 30):
        return "pre" if local.date() == now.date() else None
    if hm >= (16, 0):
        return "post"
    return None


def overnight_open(now: datetime | None = None) -> bool:
    """True while US shares trade overnight: 8pm to 4am New York time, Sunday evening to Friday morning.
    Revolut prices US shares off this session, so the app does too."""
    from zoneinfo import ZoneInfo

    local = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("America/New_York"))
    wd, hour = local.weekday(), local.hour
    if hour >= 20:
        return wd in (6, 0, 1, 2, 3)   # Sunday to Thursday evening
    if hour < 4:
        return wd in (0, 1, 2, 3, 4)   # Monday to Friday, small hours
    return False


def overnight_price(meta: dict | None, regular_close: float | None) -> float | None:
    """The overnight (24-hour) price Yahoo puts in its chart data as `fulldayPrice`, if it is usable: present,
    positive and within 25% of the last close (anything further off is treated as a bad tick)."""
    full = _clean((meta or {}).get("fulldayPrice"))
    if not full or full <= 0:
        return None
    if regular_close and abs(full / regular_close - 1) > 0.25:
        return None
    return float(full)


class YahooProvider:
    name = "yahoo"

    def __init__(self, session=None):
        self._session = session

    def _ticker(self, symbol: str):
        yf = _yf()
        return yf.Ticker(symbol, session=self._session) if self._session else yf.Ticker(symbol)

    # ---------------------------------------------------------------- prices
    def get_quote(self, ticker: str) -> QuoteData:  # noqa: C901
        t = self._ticker(ticker)
        try:
            fi = t.fast_info
            raw_price = _clean(fi.get("lastPrice") if hasattr(fi, "get") else fi.last_price)
            # fast_info.previousClose can lag a session (it is computed from history); the exchange's
            # regular-market previous close is the official reference for "today's change".
            prev = _clean(fi.get("regularMarketPreviousClose") if hasattr(fi, "get")
                          else fi.regular_market_previous_close)
            if prev is None:
                prev = _clean(fi.get("previousClose") if hasattr(fi, "get") else fi.previous_close)
            unit = fi.get("currency") if hasattr(fi, "get") else fi.currency
        except Exception as exc:  # yfinance raises many types
            raise ProviderError(f"yahoo quote failed for {ticker}: {exc}") from exc
        if raw_price is None or unit is None:
            raise ProviderError(f"yahoo returned no price for {ticker}")
        price, ccy = normalise_unit(raw_price, unit)
        prev, _ = normalise_unit(prev, unit)
        # price time: last bar of 1m history; for US listings include pre-market and after-hours trading,
        # so the price moves before 14:30 and after 21:00 UK time like it does in the Revolut app
        price_time, session = None, market_status(ticker)
        regular_close = price
        try:
            h = t.history(period="1d", interval="1m", prepost=is_us_listing(ticker))
            if not h.empty:
                price_time = h.index[-1].to_pydatetime().astimezone(timezone.utc)
                ext = extended_session(ticker, h.index[-1].to_pydatetime())
                last = _clean(float(h["Close"].iloc[-1]))
                if ext and last:
                    if ext == "pre":  # before the open, "today" is measured from the last close
                        prev = price
                    price, _ = normalise_unit(last, unit)
                    session = ext
        except Exception:  # noqa: BLE001
            pass
        # 8pm-4am New York: after-hours has stopped but the overnight session trades, and that is the price
        # Revolut shows. "Today" is then measured from the last close, as before the open.
        if is_us_listing(ticker) and overnight_open():
            try:
                night = overnight_price(t.history_metadata, regular_close)
            except Exception:  # noqa: BLE001
                night = None
            if night:
                price, prev, session, price_time = night, regular_close, "overnight", utcnow()
        ex = exchange_for(ticker)
        prov = Provenance(
            source=self.name, retrieved_at=utcnow(), reliability=Reliability.UNOFFICIAL,
            as_of=price_time, currency=ccy, market_status=session,
            delayed_minutes=ex.free_feed_delay_min if ex else None,
        )
        if session in ("pre", "post", "overnight"):
            prov.notes.append({"pre": "pre-market price", "post": "after-hours price",
                               "overnight": "overnight price (time not supplied by source)"}[session])
        if price_time is None:
            prov.notes.append("price timestamp not supplied by source")
        return QuoteData(ticker=ticker, price=price, currency=ccy, previous_close=prev, provenance=prov,
                         quote_unit=unit if unit != ccy else None)

    def get_history(self, ticker: str, start: date | None = None, end: date | None = None,
                    interval: str = "1d") -> PriceHistory:
        t = self._ticker(ticker)
        start = start or (date.today() - timedelta(days=365 * 5))
        try:
            df = _retry(lambda: t.history(start=start.isoformat(),
                                          end=(end or date.today() + timedelta(days=1)).isoformat(),
                                          interval=interval, auto_adjust=False, actions=False))
            unit = t.fast_info.get("currency") if hasattr(t.fast_info, "get") else t.fast_info.currency
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(f"yahoo history failed for {ticker}: {exc}") from exc
        if df is None or df.empty:
            raise ProviderError(f"yahoo returned no history for {ticker}")
        df = df.rename(columns={"Open": "open", "High": "high", "Low": "low", "Close": "close",
                                "Adj Close": "adj_close", "Volume": "volume"})
        if "adj_close" not in df:
            df["adj_close"] = df["close"]
        df = df[["open", "high", "low", "close", "adj_close", "volume"]].copy()
        if interval in ("1d", "1wk", "1mo"):
            df.index = pd.DatetimeIndex(df.index.tz_localize(None).normalize() if df.index.tz else df.index)
        _, ccy = normalise_unit(1.0, unit)
        if unit and unit != ccy:
            for c in ("open", "high", "low", "close", "adj_close"):
                df[c] = df[c] / 100.0
        df = df.dropna(subset=["close"])
        ex = exchange_for(ticker)
        prov = Provenance(source=self.name, retrieved_at=utcnow(), reliability=Reliability.UNOFFICIAL,
                          as_of=df.index[-1].to_pydatetime().replace(tzinfo=timezone.utc), currency=ccy,
                          market_status=market_status(ticker), delayed_minutes=ex.free_feed_delay_min if ex else None)
        return PriceHistory(ticker=ticker, bars=df, currency=ccy, interval=interval, provenance=prov,
                            quote_unit=unit if unit != ccy else None)

    # ---------------------------------------------------------------- fundamentals
    def get_fundamentals(self, ticker: str) -> Fundamentals:
        t = self._ticker(ticker)
        info_error = None
        try:
            info = _retry(lambda: t.info) or {}
        except Exception as exc:  # noqa: BLE001
            info, info_error = {}, str(exc)
        if not info.get("currency"):
            try:
                info["currency"] = t.fast_info.get("currency")
            except Exception:  # noqa: BLE001
                pass
        unit = info.get("currency")
        _, ccy = normalise_unit(1.0, unit)
        metrics = {}
        for raw, canon in INFO_MAP.items():
            v = _clean(info.get(raw))
            if v is not None and canon not in metrics:
                if canon in PERCENT_FIELDS and v > 1.0:
                    v = v / 100.0
                metrics[canon] = v
        if unit and unit != ccy:  # per-share price fields in pence
            for k in ("target_mean_price", "target_low_price", "target_high_price",
                      "fifty_two_week_high", "fifty_two_week_low", "dividend_rate"):
                if k in metrics:
                    metrics[k] = metrics[k] / 100.0
        if "debt_to_equity" in metrics:  # Yahoo reports D/E in percent
            metrics["debt_to_equity"] = metrics["debt_to_equity"] / 100.0
        profile = {
            "name": info.get("longName") or info.get("shortName"),
            "sector": info.get("sector"), "industry": info.get("industry"), "country": info.get("country"),
            "exchange": info.get("exchange"), "currency": ccy, "quote_unit": unit if unit != ccy else None,
            "financial_currency": info.get("financialCurrency") or ccy,
            "market_cap": _clean(info.get("marketCap")), "shares_outstanding": _clean(info.get("sharesOutstanding")),
            "employees": info.get("fullTimeEmployees"), "summary": info.get("longBusinessSummary"),
            "website": info.get("website"), "quote_type": info.get("quoteType"),
        }
        annual, quarterly = {}, {}
        for attr, qattr, mapping in (("income_stmt", "quarterly_income_stmt", INCOME_MAP),
                                     ("balance_sheet", "quarterly_balance_sheet", BALANCE_MAP),
                                     ("cashflow", "quarterly_cashflow", CASHFLOW_MAP)):
            try:
                annual.update(_statement_to_series(getattr(t, attr), mapping))
                quarterly.update(_statement_to_series(getattr(t, qattr), mapping))
            except Exception as exc:  # noqa: BLE001
                log.warning("yahoo %s for %s failed: %s", attr, ticker, exc)
        if not annual and (not info or (info.get("quoteType") is None and info.get("longName") is None)):
            raise ProviderError(f"yahoo has no profile or statements for {ticker}"
                                + (f" ({info_error})" if info_error else ""))
        # Yahoo reports capex and dividends paid as negatives; keep sign convention: outflows negative.
        period = annual.get("revenue", [[None]])[0][0] if annual.get("revenue") else None
        prov = Provenance(source=self.name, retrieved_at=utcnow(), reliability=Reliability.UNOFFICIAL,
                          as_of=datetime.fromisoformat(period).replace(tzinfo=timezone.utc) if period else None,
                          currency=profile["financial_currency"])
        if info_error or not info.get("sector"):
            prov.notes.append("Yahoo profile/ratios incomplete (rate-limited or missing); statements only")
        if profile["financial_currency"] != ccy:
            prov.notes.append(f"statements in {profile['financial_currency']}, shares trade in {ccy}")
        return Fundamentals(ticker=ticker, profile=profile, metrics=metrics, annual=annual,
                            quarterly=quarterly, provenance=prov)

    # ---------------------------------------------------------------- other
    def get_rate(self, base: str, quote: str, on: date | None = None) -> FxQuote:
        sym = f"{base}{quote}=X"
        t = self._ticker(sym)
        try:
            if on:
                h = t.history(start=(on - timedelta(days=6)).isoformat(), end=(on + timedelta(days=1)).isoformat())
            else:
                h = t.history(period="5d")
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(f"yahoo fx failed for {sym}: {exc}") from exc
        if h is None or h.empty:
            raise ProviderError(f"yahoo returned no fx for {sym}")
        d = h.index[-1].date()
        return FxQuote(base, quote, float(h["Close"].iloc[-1]), d,
                       Provenance(self.name, utcnow(), Reliability.UNOFFICIAL,
                                  as_of=datetime(d.year, d.month, d.day, tzinfo=timezone.utc)))

    def search(self, query: str, limit: int = 10) -> list[SearchResult]:
        yf = _yf()
        try:
            res = yf.Search(query, max_results=limit).quotes
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(f"yahoo search failed: {exc}") from exc
        return [SearchResult(ticker=q.get("symbol"), name=q.get("longname") or q.get("shortname"),
                             exchange=q.get("exchDisp") or q.get("exchange"), asset_type=q.get("quoteType"))
                for q in res if q.get("symbol")]

    def get_news(self, ticker: str) -> list[NewsArticle]:
        t = self._ticker(ticker)
        out = []
        try:
            items = t.news or []
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(f"yahoo news failed for {ticker}: {exc}") from exc
        for it in items:
            c = it.get("content", it)
            url = ((c.get("canonicalUrl") or {}).get("url") if isinstance(c.get("canonicalUrl"), dict)
                   else c.get("link"))
            if not url:
                continue
            pub = c.get("pubDate") or c.get("providerPublishTime")
            if isinstance(pub, (int, float)):
                pub = datetime.fromtimestamp(pub, tz=timezone.utc)
            elif isinstance(pub, str):
                try:
                    pub = datetime.fromisoformat(pub.replace("Z", "+00:00"))
                except ValueError:
                    pub = None
            provider = c.get("provider")
            out.append(NewsArticle(
                ticker=ticker, title=c.get("title", ""), url=url,
                publisher=provider.get("displayName") if isinstance(provider, dict) else c.get("publisher"),
                published_at=pub, category="news", verification="reported", source=self.name,
                summary=c.get("summary"),
            ))
        return out

    def get_calendar(self, ticker: str) -> list[CalendarEvent]:
        t = self._ticker(ticker)
        out = []
        try:
            cal = t.calendar or {}
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(f"yahoo calendar failed for {ticker}: {exc}") from exc
        for d in cal.get("Earnings Date", []) or []:
            out.append(CalendarEvent(ticker, "earnings", d if isinstance(d, date) else None,
                                     "Scheduled earnings report (date per Yahoo; confirm with company IR)", self.name))
        if cal.get("Ex-Dividend Date"):
            out.append(CalendarEvent(ticker, "dividend", cal["Ex-Dividend Date"], "Ex-dividend date", self.name))
        return out
