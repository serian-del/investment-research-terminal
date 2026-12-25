"""Per-security data for the detail window and the Bloomberg-style functions (ANR, EE, HDS, DVD, OMON, FA, HP,
COMP, MOST, GC). Everything comes from free sources: Yahoo (unofficial, via yfinance), FRED and the Bank of
England (official). Results are cached in memory for a few minutes so the window opens quickly; every function
returns an empty frame (never raises) when a source has nothing, so a page never breaks on missing data.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone
from functools import wraps

import pandas as pd

from invterm.config import get_settings

_CACHE: dict = {}
_CACHE_MAX = 800  # the app can stay open for weeks: past this many answers the oldest are dropped


def _remember(key, val, failed: bool = False) -> None:
    _CACHE[key] = (time.time(), val, failed)
    if len(_CACHE) > _CACHE_MAX:
        for k, _ in sorted(list(_CACHE.items()), key=lambda kv: kv[1][0])[:_CACHE_MAX // 4]:
            _CACHE.pop(k, None)


def ttl_cache(seconds: int, failure_seconds: int = 0):
    """Keep an answer for `seconds`. A call that raises is not kept, unless `failure_seconds` is given: then the
    same error is raised again for that long, so a source that is down costs one wait and not one per click."""
    def deco(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            key = (fn.__name__, args, tuple(sorted(kwargs.items())))
            hit = _CACHE.get(key)
            if hit and time.time() - hit[0] < (failure_seconds if hit[2] else seconds):
                if hit[2]:
                    raise RuntimeError(hit[1])
                return hit[1]
            try:
                val = fn(*args, **kwargs)
            except Exception as exc:
                if failure_seconds:
                    _remember(key, f"{type(exc).__name__}: {exc}", failed=True)
                raise
            _remember(key, val)
            return val
        return wrapper
    return deco


def _t(symbol: str):
    import yfinance as yf

    return yf.Ticker(symbol)


def _offline() -> bool:
    return get_settings().offline


def _safe(fn, default=None):
    try:
        v = fn()
    except Exception:  # noqa: BLE001 - Yahoo raises many kinds of errors; a missing section is shown as such
        return default
    return default if v is None else v


def _pence(symbol: str) -> float:
    """LSE lines are usually quoted in pence on Yahoo; return the divisor to get pounds."""
    if not symbol.upper().endswith(".L") or _offline():
        return 1.0
    cur = _safe(lambda: _t(symbol).fast_info.currency)
    return 100.0 if cur == "GBp" else 1.0


# --------------------------------------------------------------------------- prices
RANGES = {  # label -> (period, interval)
    "1D": ("1d", "5m"), "5D": ("5d", "15m"), "1M": ("1mo", "1h"), "3M": ("3mo", "1d"), "6M": ("6mo", "1d"),
    "YTD": ("ytd", "1d"), "1Y": ("1y", "1d"), "5Y": ("5y", "1wk"), "MAX": ("max", "1mo"),
}


@ttl_cache(60)
def bars(symbol: str, rng: str = "1Y") -> pd.DataFrame:
    """OHLCV bars in pounds/dollars (pence converted), index in UK time, for the chosen range."""
    if _offline():
        return _sample_bars(symbol, rng)
    period, interval = RANGES.get(rng, RANGES["1Y"])
    df = _safe(lambda: _t(symbol).history(period=period, interval=interval, auto_adjust=False), pd.DataFrame())
    if df is None or df.empty:
        if rng == "1D":  # market closed and no bars today: show the last session
            return bars(symbol, "5D").pipe(lambda d: d[d.index.date == d.index[-1].date()] if len(d) else d)
        return pd.DataFrame()
    df = df.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]].dropna(subset=["close"])
    if getattr(df.index, "tz", None) is not None:
        df.index = df.index.tz_convert("Europe/London").tz_localize(None)
    div = _pence(symbol)
    if div != 1.0:
        df[["open", "high", "low", "close"]] = df[["open", "high", "low", "close"]] / div
    return df


SMA_RANGES = {"3M": "2y", "6M": "2y", "YTD": "2y", "1Y": "2y", "5Y": "6y"}  # ranges that show averages -> daily history needed


@ttl_cache(300)
def sma_lines(symbol: str, rng: str, windows: tuple[int, ...] = (50, 200)) -> dict[str, pd.Series]:
    """Moving averages of daily closes, computed on enough history that they cover the whole chart
    (a 200-day average needs 200 sessions before the first bar shown). Keyed "50-day avg" etc."""
    period = SMA_RANGES.get(rng)
    if period is None:
        return {}
    if _offline():
        n = max(windows) + {"3M": 70, "6M": 135, "YTD": 262, "1Y": 262, "5Y": 1310}[rng]
        close = _sample_bars(symbol, "1Y")["close"]
        close = pd.Series(list(close) * (n // len(close) + 1), dtype=float).iloc[:n]
        close.index = pd.date_range(end=pd.Timestamp.now().normalize(), periods=n, freq="B")
    else:
        df = _safe(lambda: _t(symbol).history(period=period, interval="1d", auto_adjust=False), pd.DataFrame())
        if df is None or df.empty or "Close" not in df:
            return {}
        close = df["Close"].dropna()
        if getattr(close.index, "tz", None) is not None:
            close.index = close.index.tz_convert("Europe/London").tz_localize(None)
        close = close / _pence(symbol)
    close.index = close.index.normalize()
    return {f"{n}-day avg": close.rolling(n).mean().dropna() for n in windows if len(close) > n}


def _sample_bars(symbol: str, rng: str) -> pd.DataFrame:
    import numpy as np

    n = {"1D": 78, "5D": 130, "1M": 140}.get(rng, 250)
    rs = np.random.default_rng(abs(hash(symbol)) % 2**32)
    close = 100 * np.exp(np.cumsum(rs.normal(0, 0.01, n)))
    from invterm.providers.sample import sample_level

    if sample_level(symbol):                                    # same shape, believable level
        close = close * (sample_level(symbol) / close[-1])
    idx = pd.date_range(end=pd.Timestamp.now().floor("min"), periods=n, freq="5min" if rng in ("1D", "5D") else "D")
    op = np.r_[close[0], close[:-1]]
    return pd.DataFrame({"open": op, "high": np.maximum(op, close) * 1.004, "low": np.minimum(op, close) * 0.996,
                         "close": close, "volume": rs.integers(1e5, 1e6, n)}, index=idx)


@ttl_cache(30)
def live_quote(symbol: str) -> dict:
    """Last price, previous close and day range, refreshed every 30 seconds (Yahoo, ~15 min delayed on LSE)."""
    if _offline():
        b = _sample_bars(symbol, "1D")
        return {"price": float(b["close"].iloc[-1]), "prev": float(b["open"].iloc[0]), "currency": "USD",
                "day_high": float(b["high"].max()), "day_low": float(b["low"].min()), "volume": float(b["volume"].sum())}
    fi = _safe(lambda: _t(symbol).fast_info)
    if fi is None or _safe(lambda: fi["lastPrice"]) is None:
        return _tiingo_quote(symbol)
    div = 100.0 if _safe(lambda: fi["currency"]) == "GBp" else 1.0
    g = lambda k: _safe(lambda: fi[k])  # noqa: E731
    price, prev = g("lastPrice"), g("regularMarketPreviousClose") or g("previousClose")
    cur = g("currency")
    session = None
    from invterm.providers.yahoo import extended_session, is_us_listing

    if is_us_listing(symbol):  # pre-market / after-hours, like the broker app shows
        h = _safe(lambda: _t(symbol).history(period="1d", interval="1m", prepost=True))
        if h is not None and len(h):
            session = extended_session(symbol, h.index[-1].to_pydatetime())
            if session:
                if session == "pre":
                    prev = price
                price = float(h["Close"].iloc[-1])
        from invterm.providers.yahoo import overnight_open, overnight_price

        if overnight_open():  # 8pm-4am New York: the overnight session, the price Revolut shows
            night = overnight_price(_safe(lambda: _t(symbol).history_metadata), g("lastPrice"))
            if night:
                price, prev, session = night, g("lastPrice"), "overnight"
    source = "Yahoo"
    if is_us_listing(symbol) and session is None and not overnight_open():
        fq = _finnhub_quote(symbol)  # real-time US last trade when the free Finnhub key is set
        if fq:
            price, source = fq["price"], "Finnhub real time"
            prev = fq.get("prev") or prev
    return {"session": session, "source": source, "fetched_at": datetime.now(timezone.utc),
            "price": price / div if price else None, "prev": prev / div if prev else None,
            "currency": "GBP" if cur == "GBp" else cur, "day_high": (g("dayHigh") or 0) / div or None,
            "day_low": (g("dayLow") or 0) / div or None, "volume": g("lastVolume"),
            "year_high": (g("yearHigh") or 0) / div or None, "year_low": (g("yearLow") or 0) / div or None,
            "market_cap": g("marketCap")}


@ttl_cache(10)
def _finnhub_quote(symbol: str, max_age_s: int = 180) -> dict | None:
    """Finnhub's free real-time US quote: used only while the US market is open and only when its last trade
    is recent, so a quiet or halted stock falls back to the Yahoo figure instead of showing an old trade."""
    from invterm.providers.markets import market_status

    if _offline() or not get_settings().finnhub_api_key or market_status(symbol) != "open":
        return None
    from invterm.providers.free_sources import FinnhubProvider

    d = _safe(lambda: FinnhubProvider()._call("quote", symbol=symbol))
    if not isinstance(d, dict) or not d.get("c") or not d.get("t"):
        return None
    if time.time() - float(d["t"]) > max_age_s:
        return None
    return {"price": float(d["c"]), "prev": float(d["pc"]) if d.get("pc") else None, "t": float(d["t"])}


def _tiingo_quote(symbol: str) -> dict:
    """Backup when Yahoo fails: Tiingo's IEX real-time price (US only, needs the free key)."""
    from invterm.providers.extra_sources import TiingoProvider, is_us

    if not is_us(symbol):
        return {}
    q = _safe(lambda: TiingoProvider().get_quote(symbol))
    if q is None:
        return {}
    return {"price": q.price, "prev": q.previous_close, "currency": "USD", "volume": q.volume, "source": "Tiingo IEX"}


# --------------------------------------------------------------------------- company data
@ttl_cache(3600)
def info(symbol: str) -> dict:
    return {} if _offline() else (_safe(lambda: _t(symbol).info, {}) or {})


@ttl_cache(1800)
def analysts(symbol: str) -> dict:
    """ANR: recommendation counts, price targets, recent upgrades/downgrades."""
    if _offline():
        return {}
    t = _t(symbol)
    recs = _safe(lambda: t.recommendations, pd.DataFrame())
    targets = _safe(lambda: t.analyst_price_targets, {}) or {}
    ud = _safe(lambda: t.upgrades_downgrades, pd.DataFrame())
    if isinstance(ud, pd.DataFrame) and len(ud):
        ud = ud.reset_index().head(25)
        ud.columns = [str(c) for c in ud.columns]
    return {"recs": recs if isinstance(recs, pd.DataFrame) else pd.DataFrame(), "targets": targets,
            "changes": ud if isinstance(ud, pd.DataFrame) else pd.DataFrame()}


@ttl_cache(1800)
def estimates(symbol: str) -> dict:
    """EE: consensus EPS and revenue estimates, EPS trend, and past surprises."""
    if _offline():
        return {}
    t = _t(symbol)
    out = {}
    for k, f in (("eps", lambda: t.earnings_estimate), ("revenue", lambda: t.revenue_estimate),
                 ("trend", lambda: t.eps_trend), ("history", lambda: t.earnings_history),
                 ("dates", lambda: t.earnings_dates)):
        v = _safe(f, pd.DataFrame())
        out[k] = v if isinstance(v, pd.DataFrame) else pd.DataFrame()
    return out


@ttl_cache(3600)
def holders(symbol: str) -> dict:
    """HDS: major holders, top institutions and funds, insider transactions (Form 4 via Yahoo)."""
    if _offline():
        return {}
    t = _t(symbol)
    out = {}
    for k, f in (("major", lambda: t.major_holders), ("institutions", lambda: t.institutional_holders),
                 ("funds", lambda: t.mutualfund_holders), ("insiders", lambda: t.insider_transactions)):
        v = _safe(f, pd.DataFrame())
        out[k] = v if isinstance(v, pd.DataFrame) else pd.DataFrame()
    return out


@ttl_cache(3600)
def dividends(symbol: str) -> pd.DataFrame:
    """DVD: dividend history with trailing-12-month total and yield on today's price."""
    if _offline():
        return pd.DataFrame()
    s = _safe(lambda: _t(symbol).dividends, pd.Series(dtype=float))
    if s is None or not len(s):
        return pd.DataFrame()
    div = _pence(symbol)
    s = s / div
    df = s.rename("amount").to_frame()
    df.index = pd.to_datetime(df.index).tz_localize(None)
    return df.sort_index(ascending=False)


@ttl_cache(300)
def options(symbol: str, expiry: str | None = None) -> dict:
    """OMON: option expiries and the chain (calls and puts) for one expiry, with implied volatility."""
    if _offline():
        return {}
    t = _t(symbol)
    exps = list(_safe(lambda: t.options, ()) or ())
    if not exps:
        return {"expiries": []}
    expiry = expiry if expiry in exps else exps[0]
    ch = _safe(lambda: t.option_chain(expiry))
    if ch is None:
        return {"expiries": exps, "expiry": expiry}
    keep = ["strike", "lastPrice", "bid", "ask", "change", "percentChange", "volume", "openInterest",
            "impliedVolatility", "inTheMoney"]
    return {"expiries": exps, "expiry": expiry, "calls": ch.calls[[c for c in keep if c in ch.calls]],
            "puts": ch.puts[[c for c in keep if c in ch.puts]]}


@ttl_cache(3600)
def financials(symbol: str, quarterly: bool = False) -> dict:
    """FA: income statement, balance sheet and cash flow (latest periods first)."""
    if _offline():
        return {}
    t = _t(symbol)
    src = ((lambda: t.quarterly_income_stmt), (lambda: t.quarterly_balance_sheet), (lambda: t.quarterly_cashflow)) \
        if quarterly else ((lambda: t.income_stmt), (lambda: t.balance_sheet), (lambda: t.cashflow))
    out = {}
    for k, f in zip(("income", "balance", "cashflow"), src):
        v = _safe(f, pd.DataFrame())
        if isinstance(v, pd.DataFrame) and len(v):
            v = v.copy()
            v.columns = [pd.Timestamp(c).strftime("%b %Y") for c in v.columns]
            out[k] = v
        else:
            out[k] = pd.DataFrame()
    return out


FA_ROWS = {
    "income": ["Total Revenue", "Gross Profit", "Operating Income", "EBITDA", "Net Income", "Diluted EPS"],
    "balance": ["Total Assets", "Total Liabilities Net Minority Interest", "Stockholders Equity",
                "Cash Cash Equivalents And Short Term Investments", "Total Debt", "Net Debt"],
    "cashflow": ["Operating Cash Flow", "Capital Expenditure", "Free Cash Flow", "Repurchase Of Capital Stock",
                 "Cash Dividends Paid", "Stock Based Compensation"],
}


@ttl_cache(3600)
def fund_holdings(symbol: str) -> pd.DataFrame:
    """For an ETF: its top holdings (look-through)."""
    if _offline():
        return pd.DataFrame()
    v = _safe(lambda: _t(symbol).funds_data.top_holdings, pd.DataFrame())
    return v if isinstance(v, pd.DataFrame) else pd.DataFrame()


@ttl_cache(600)
def news(symbol: str) -> pd.DataFrame:
    if _offline():
        return pd.DataFrame()
    from invterm.providers.yahoo import YahooProvider

    arts = _safe(lambda: YahooProvider().get_news(symbol), []) or []
    return pd.DataFrame([{"published": a.published_at, "title": a.title, "publisher": a.publisher, "url": a.url,
                          "summary": a.summary} for a in arts])


# --------------------------------------------------------------------------- market-wide
MOST_SCREENS = {"Top gainers": "day_gainers", "Top losers": "day_losers", "Most active": "most_actives",
                "Small-cap gainers": "small_cap_gainers", "Undervalued growth": "undervalued_growth_stocks",
                "Growth tech": "growth_technology_stocks"}


@ttl_cache(120)
def most(screen: str = "day_gainers", count: int = 25) -> pd.DataFrame:
    """MOST: Yahoo's US market screens (top gainers/losers, most active)."""
    if _offline():
        return _sample_most(screen, count)
    import yfinance as yf

    res = _safe(lambda: yf.screen(screen, count=count), {}) or {}
    rows = []
    for q in res.get("quotes", []):
        rows.append({"ticker": q.get("symbol"), "name": q.get("shortName") or q.get("longName"),
                     "price": q.get("regularMarketPrice"), "chg_pct": q.get("regularMarketChangePercent"),
                     "volume": q.get("regularMarketVolume"), "avg_volume": q.get("averageDailyVolume3Month"),
                     "market_cap": q.get("marketCap"), "fwd_pe": q.get("forwardPE")})
    df = pd.DataFrame(rows)
    if len(df):
        _save_last_most(screen, df)
        return df
    # Yahoo sent nothing (outside market hours, rate limits): show the last list that did load, marked stale
    # with its time, rather than an empty panel. Nothing is invented.
    return _load_last_most(screen, count)


def _last_most_path(screen: str):
    return get_settings().data_dir / "cache" / f"most_{screen}.json"


def _save_last_most(screen: str, df: pd.DataFrame) -> None:
    import json

    try:
        p = _last_most_path(screen)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"saved_at": datetime.now(timezone.utc).isoformat(),
                                 "rows": df.to_dict("records")}, default=str))
    except OSError:
        pass                                                     # a cache that cannot be written is not an error


def _load_last_most(screen: str, count: int) -> pd.DataFrame:
    """The last list saved for this screen, with df.attrs["stale_since"] set to when it was fetched; empty if none."""
    import json

    try:
        d = json.loads(_last_most_path(screen).read_text())
        df = pd.DataFrame(d["rows"]).head(count)
        df.attrs["stale_since"] = datetime.fromisoformat(d["saved_at"])
        return df
    except (OSError, ValueError, KeyError):
        return pd.DataFrame()



SAMPLE_MOST_UNIVERSE = ("AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "JPM", "V", "XOM", "UNH", "JNJ",
                        "WMT", "PG", "MA", "HD", "KO", "PEP", "BAC", "COST", "NFLX", "AMD", "DIS", "NKE", "INTC")


def _sample_most(screen: str, count: int) -> pd.DataFrame:
    """Sample mode only: made-up movers from the sample prices, so the demo has no empty panel.
    Never used with real data (MOST then comes from Yahoo)."""
    from invterm.providers.sample import SampleProvider

    sp = SampleProvider()
    rows = []
    for t in SAMPLE_MOST_UNIVERSE:
        q = sp.get_quote(t)
        if not q.previous_close:
            continue
        rows.append({"ticker": t, "name": q.name, "price": q.price,
                     "chg_pct": (q.price / q.previous_close - 1) * 100, "volume": q.volume, "avg_volume": None,
                     "market_cap": None, "fwd_pe": None})
    df = pd.DataFrame(rows)
    if not len(df):
        return df
    if screen == "day_gainers":
        df = df[df["chg_pct"] > 0].sort_values("chg_pct", ascending=False)
    elif screen == "day_losers":
        df = df[df["chg_pct"] < 0].sort_values("chg_pct")
    else:
        df = df.sort_values("volume", ascending=False)
    return df.head(count).reset_index(drop=True)

US_CURVE = [("1M", "DGS1MO", 1 / 12), ("3M", "DGS3MO", 0.25), ("6M", "DGS6MO", 0.5), ("1Y", "DGS1", 1),
            ("2Y", "DGS2", 2), ("3Y", "DGS3", 3), ("5Y", "DGS5", 5), ("7Y", "DGS7", 7), ("10Y", "DGS10", 10),
            ("20Y", "DGS20", 20), ("30Y", "DGS30", 30)]
UK_CURVE = [("5Y", "IUDSNZC", 5), ("10Y", "IUDMNZC", 10), ("20Y", "IUDLNZC", 20)]


@ttl_cache(3600)
def yield_curves() -> pd.DataFrame:
    """GC: US Treasury curve (FRED) and UK gilt zero-coupon points (Bank of England): today, 1 month and 1 year
    ago. Columns: country, tenor, years, now, m1, y1, as_of."""
    if _offline():
        return pd.DataFrame()
    from invterm.terminal.macro import Series, fetch_series

    start = date.today() - timedelta(days=400)
    rows = []
    for country, pts, src in (("US", US_CURVE, "fred"), ("UK", UK_CURVE, "boe")):
        for tenor, code, yrs in pts:
            s = _safe(lambda: fetch_series(Series(code, tenor, country, src, code), start), [])
            if not s:
                continue
            ser = pd.Series({d: v for d, v in s}).sort_index()
            last_d = ser.index[-1]

            def at(days):
                sub = ser[ser.index <= last_d - timedelta(days=days)]
                return float(sub.iloc[-1]) if len(sub) else None
            rows.append({"country": country, "tenor": tenor, "years": yrs, "now": float(ser.iloc[-1]),
                         "m1": at(30), "y1": at(365), "as_of": last_d})
    return pd.DataFrame(rows)


def compare(symbols: list[str], rng: str = "1Y") -> pd.DataFrame:
    """COMP: total price return of several securities from a common start, in percent."""
    out = {}
    for s in symbols:
        b = bars(s, rng)
        if len(b):
            c = b["close"]
            out[s] = (c / c.iloc[0] - 1) * 100
    return pd.DataFrame(out).ffill()


def history_table(symbol: str, rng: str = "1M") -> pd.DataFrame:
    """HP: daily OHLCV with change, newest first."""
    b = bars(symbol, rng if rng not in ("1D", "5D") else "1M")
    if not len(b):
        return b
    b = b.copy()
    b["chg_pct"] = b["close"].pct_change() * 100
    b.index.name = "date"
    return b.sort_index(ascending=False)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
