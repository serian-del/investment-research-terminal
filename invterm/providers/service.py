"""DataService: one entry point for market data.

* Tries providers in order and records which one answered.
* Persists every quote, bar, FX rate and fundamentals snapshot with provenance.
* If every provider fails it returns the last stored value flagged `stale=True`
  with its timestamp. It never presents a stale value as current.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

import pandas as pd
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from invterm.config import Settings, get_settings
from invterm.db import models as m
from invterm.providers.base import (
    Fundamentals,
    FxQuote,
    Provenance,
    ProviderError,
    QuoteData,
    Reliability,
    utcnow,
)
from invterm.providers.markets import exchange_for, is_crypto, market_status

log = logging.getLogger(__name__)

QUOTE_MAX_AGE_OPEN_MIN = 45       # beyond feed delay, while market open
FUNDAMENTALS_TTL = timedelta(days=7)
FX_LIVE_TTL = timedelta(minutes=5)          # a latest rate is reused this long (Revolut's own rate moves all day)
HISTORY_RECHECK = timedelta(minutes=20)    # the same ticker's daily bars are not requested more often than this
BACKFILL_RECHECK = timedelta(hours=12)     # ...and a listing younger than the requested start is not re-asked for longer
QUOTE_WORKERS = 8                          # concurrent quote downloads (network only; the database stays single-threaded)
SAMPLE = "sample"

# Process-wide memory of provider calls, keyed by database so the app, tests and jobs never share state.
# (db, ticker) -> (earliest start already requested, when asked)
_history_checked: dict[tuple[str, str], tuple[date, datetime]] = {}
_fx_memo: dict[tuple[str, str, str, date | None], tuple[FxQuote, datetime]] = {}
_fx_series_memo: dict[tuple, tuple[date, pd.Series, datetime]] = {}


def reset_caches() -> None:
    """Forget what was recently downloaded (tests, and Settings -> "refresh everything")."""
    _history_checked.clear()
    _fx_memo.clear()
    _fx_series_memo.clear()


def quiet_market_ttl(ticker: str, now: datetime | None = None) -> float:
    """Minutes a stored quote can be reused because the price cannot be moving: an hour at the weekend,
    15 minutes overnight (outside the session and, for US listings, outside pre-market and after-hours).
    0 while the market may be trading, so the caller's own limit applies."""
    from zoneinfo import ZoneInfo

    ex = exchange_for(ticker)
    if ex is None:
        return 0.0
    local = (now or utcnow()).astimezone(ZoneInfo(ex.tz))
    if ex.code == "US":
        from invterm.providers.yahoo import overnight_open

        if overnight_open(now or utcnow()):   # US shares trade overnight too (from Sunday evening)
            return 0.0
    if local.weekday() >= 5:
        return 60.0
    mins = local.hour * 60 + local.minute
    lo, hi = ((4 * 60, 20 * 60) if ex.code == "US" else
              (ex.open.hour * 60 + ex.open.minute - 30, ex.close.hour * 60 + ex.close.minute + 30))
    return 0.0 if lo <= mins <= hi else 15.0


def last_complete_session(ticker: str, now: datetime | None = None) -> date:
    """The most recent trading day whose daily bar is final for this ticker's exchange
    (weekends skipped; exchange holidays are not known, so a holiday costs one harmless extra request)."""
    from zoneinfo import ZoneInfo

    now = now or utcnow()
    if is_crypto(ticker):  # a coin's daily bar closes at midnight UTC, every day of the week
        return now.astimezone(timezone.utc).date() - timedelta(days=1)
    ex = exchange_for(ticker)
    local = now.astimezone(ZoneInfo(ex.tz)) if ex else now
    d = local.date()
    closed_today = ex is not None and local.weekday() < 5 and local.time() >= ex.close
    if not closed_today:
        d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


@dataclass
class QuoteResult:
    ticker: str
    price: float | None
    currency: str | None
    previous_close: float | None
    provenance: Provenance | None
    stale: bool = False
    message: str | None = None
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.price is not None

    @property
    def label(self) -> str:
        if self.price is None:
            return "unavailable"
        p = self.provenance
        when = (p.as_of or p.retrieved_at).strftime("%Y-%m-%d %H:%M UTC") if p else "?"
        tag = "STALE " if self.stale else ""
        rel = p.reliability.value if p else "?"
        delay = f", ~{p.delayed_minutes}m delayed" if p and p.delayed_minutes else ""
        return f"{tag}{p.source if p else '?'} ({rel}{delay}) as of {when}"


def _aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt



def _release(s) -> None:
    """Commit a cache write at once, so the SQLite write lock is held for milliseconds, not for the
    whole page render or job. The app, the CLI and the scheduler share one database file: a session
    that flushed a quote and then spent twenty seconds downloading would block every other writer
    (the CLI looks frozen for the busy timeout, then fails with "database is locked")."""
    try:
        s.commit()
    except Exception:  # noqa: BLE001 - a cache write must never take the page down
        s.rollback()
        raise


class DataService:
    def __init__(self, session: Session, price_providers: list, fundamentals_providers: list,
                 fx_providers: list, news_providers: list | None = None, settings: Settings | None = None):
        self.s = session
        self.price_providers = price_providers
        self.fundamentals_providers = fundamentals_providers
        self.fx_providers = fx_providers
        self.news_providers = news_providers or []
        self.settings = settings or get_settings()
        self._fx_cache: dict[tuple[str, str, date | None], FxQuote] = {}
        self._sample = self.using_sample_data
        bind = session.get_bind() if session is not None else None
        self._db_key = f"{getattr(bind, 'url', id(session))}|{'sample' if self._sample else 'live'}"
        # synthetic bars live under their own interval code, so they can never overwrite or blend with real history
        self._bar_interval = "s1d" if self._sample else "1d"

    def _mine(self, source_col):
        """Only rows from this mode: real data is never served in sample mode, nor sample data as real."""
        return source_col == SAMPLE if self._sample else source_col != SAMPLE

    @property
    def using_sample_data(self) -> bool:
        return any(getattr(p, "name", "") == "sample" for p in self.price_providers)

    # ------------------------------------------------------------------ quotes
    quote_max_age: float = 2  # minutes a stored quote is reused; the live Terminal lowers it to 1

    def get_quote(self, ticker: str, max_cache_minutes: float | None = None) -> QuoteResult:
        ticker = ticker.upper()
        if max_cache_minutes is None:
            max_cache_minutes = self.quote_max_age
        cached = self._latest_quote_row(ticker)
        if self._fresh(cached, max_cache_minutes):
            return self._row_to_result(cached, stale=False)
        q, errors = self._download_quote(ticker)
        return self._finish_quote(ticker, q, errors, cached)

    def get_quotes(self, tickers: list[str], max_cache_minutes: float | None = None) -> dict[str, QuoteResult]:
        """Quotes for several tickers at once. Anything not already fresh in the store is downloaded
        concurrently (each quote is two or three slow HTTP calls), then written from this thread."""
        if max_cache_minutes is None:
            max_cache_minutes = self.quote_max_age
        tickers = list(dict.fromkeys(t.upper() for t in tickers))
        out: dict[str, QuoteResult] = {}
        cached: dict[str, m.Quote | None] = {}
        todo = []
        for t in tickers:
            cached[t] = self._latest_quote_row(t)
            if self._fresh(cached[t], max_cache_minutes):
                out[t] = self._row_to_result(cached[t], stale=False)
            else:
                todo.append(t)
        if len(todo) > 1:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=min(QUOTE_WORKERS, len(todo))) as pool:
                fetched = dict(zip(todo, pool.map(self._download_quote, todo)))
        else:
            fetched = {t: self._download_quote(t) for t in todo}
        for t in todo:
            q, errors = fetched[t]
            out[t] = self._finish_quote(t, q, errors, cached[t])
        return {t: out[t] for t in tickers}

    @staticmethod
    def _fresh(row: m.Quote | None, max_cache_minutes: float) -> bool:
        if row is None:
            return False
        ttl = max(max_cache_minutes, quiet_market_ttl(row.ticker)) if max_cache_minutes > 0 else 0
        return (utcnow() - _aware(row.retrieved_at)).total_seconds() / 60 <= ttl

    def _download_quote(self, ticker: str) -> tuple[QuoteData | None, list[str]]:
        """Ask each provider in turn. Touches no database state, so it is safe to run in worker threads."""
        errors: list[str] = []
        for p in self.price_providers:
            try:
                q: QuoteData = p.get_quote(ticker)
            except ProviderError as exc:
                errors.append(f"{p.name}: {exc}")
                continue
            except Exception as exc:  # noqa: BLE001 - provider bugs must not crash the app
                errors.append(f"{p.name}: unexpected {type(exc).__name__}: {exc}")
                continue
            if not _valid_price(q.price):
                errors.append(f"{p.name}: rejected implausible price {q.price!r}")
                continue
            return q, errors
        return None, errors

    def _finish_quote(self, ticker: str, q: QuoteData | None, errors: list[str],
                      cached: m.Quote | None) -> QuoteResult:
        if q is not None:
            prev = q.previous_close if _valid_price(q.previous_close) else None
            self.s.add(m.Quote(ticker=ticker, price=q.price, currency=q.currency, price_time=q.provenance.as_of,
                               previous_close=prev, market_status=q.provenance.market_status,
                               delayed_minutes=q.provenance.delayed_minutes,
                               reliability=q.provenance.reliability.value, source=q.provenance.source,
                               retrieved_at=q.provenance.retrieved_at))
            _release(self.s)
            return QuoteResult(ticker, q.price, q.currency, prev, q.provenance,
                               stale=self._is_stale(ticker, q.provenance), errors=errors)
        if errors:
            log.warning("quote unavailable for %s: %s", ticker, "; ".join(errors))
        if cached is not None:
            r = self._row_to_result(cached, stale=True)
            r.errors = errors
            r.message = (f"Live price unavailable; showing last verified price from {r.label}. "
                         f"Errors: {'; '.join(errors)}")
            return r
        return QuoteResult(ticker, None, None, None, None, stale=True,
                           message=f"No price available for {ticker}. {'; '.join(errors)}", errors=errors)

    def _latest_quote_row(self, ticker: str) -> m.Quote | None:
        return self.s.scalars(select(m.Quote).where(m.Quote.ticker == ticker, self._mine(m.Quote.source))
                              .order_by(m.Quote.retrieved_at.desc()).limit(1)).first()

    def _row_to_result(self, row: m.Quote, stale: bool) -> QuoteResult:
        prov = Provenance(row.source, _aware(row.retrieved_at), Reliability(row.reliability),
                          as_of=_aware(row.price_time), currency=row.currency, market_status=row.market_status,
                          delayed_minutes=row.delayed_minutes)
        return QuoteResult(row.ticker, row.price, row.currency, row.previous_close, prov,
                           stale=stale or self._is_stale(row.ticker, prov))

    def _is_stale(self, ticker: str, prov: Provenance) -> bool:
        if prov.reliability == Reliability.SAMPLE:
            return False
        status = market_status(ticker)
        age = prov.age_minutes()
        if age is None:
            return True
        delay = prov.delayed_minutes or 0
        if status == "open":
            return age > delay + QUOTE_MAX_AGE_OPEN_MIN
        return age > 60 * 24 * 4  # closed: older than a long weekend is stale

    # ------------------------------------------------------------------ history
    def get_history(self, ticker: str, start: date | None = None, interval: str = "1d",
                    refresh: bool = True) -> tuple[pd.DataFrame, Provenance | None, list[str]]:
        """Return OHLCV bars (from the store, topped up from providers). Weekly/monthly
        bars are resampled from daily so every timeframe shares one source.

        Providers are asked only when something can be missing: the store has no bars back to `start`,
        or the last completed session is not in it yet. The answer is remembered for a while, so a page
        that needs the same history twice, or a weekend, costs no further requests."""
        ticker = ticker.upper()
        start = start or (date.today() - timedelta(days=365 * 5))
        errors: list[str] = []
        prov = None
        P, iv = m.PriceBar, self._bar_interval
        if refresh:
            from sqlalchemy import func

            first, last = self.s.execute(select(func.min(P.ts), func.max(P.ts))
                                         .where(P.ticker == ticker, P.interval == iv)).one()
            now = utcnow()
            memo = _history_checked.get((self._db_key, ticker))
            backfill = first is None or first > start + timedelta(days=5)
            if backfill and first is not None and memo and memo[0] <= start and now - memo[1] < BACKFILL_RECHECK:
                backfill = False  # already asked that far back: the listing is simply younger than `start`
            topup = last is None or last < last_complete_session(ticker, now)
            if topup and last is not None and memo and now - memo[1] < HISTORY_RECHECK:
                topup = False     # asked a moment ago (holiday, provider lag or outage): don't hammer the source
            if backfill or topup:
                need_from = start if backfill else last - timedelta(days=5)
                for p in self.price_providers:
                    try:
                        h = p.get_history(ticker, start=need_from, interval="1d")
                    except ProviderError as exc:
                        errors.append(f"{p.name}: {exc}")
                        continue
                    except Exception as exc:  # noqa: BLE001
                        errors.append(f"{p.name}: unexpected {type(exc).__name__}: {exc}")
                        continue
                    self._store_bars(ticker, h.bars, h.currency, h.provenance)
                    prov = h.provenance
                    break
                else:
                    if errors:
                        log.warning("history refresh failed for %s: %s", ticker, "; ".join(errors))
                asked_from = min(need_from, memo[0]) if memo else need_from
                if prov is None and not (memo and memo[0] <= start):
                    asked_from = date.max  # a failed backfill is retried after HISTORY_RECHECK, not BACKFILL_RECHECK
                _history_checked[(self._db_key, ticker)] = (asked_from, now)
        rows = self.s.execute(select(P.ts, P.open, P.high, P.low, P.close, P.adj_close, P.volume, P.source,
                                     P.retrieved_at, P.currency)
                              .where(P.ticker == ticker, P.interval == iv, P.ts >= start).order_by(P.ts)).all()
        if not rows:
            return pd.DataFrame(columns=["open", "high", "low", "close", "adj_close", "volume"]), prov, errors
        df = pd.DataFrame.from_records([r[:7] for r in rows],
                                       columns=["ts", "open", "high", "low", "close", "adj_close", "volume"])
        df = df.set_index("ts").astype(float)
        df.index = pd.to_datetime(df.index)
        if prov is None:
            r = rows[-1]
            prov = Provenance(r.source, _aware(r.retrieved_at),
                              Reliability.SAMPLE if r.source == SAMPLE else Reliability.UNOFFICIAL,
                              as_of=datetime(r.ts.year, r.ts.month, r.ts.day, tzinfo=timezone.utc),
                              currency=r.currency)
            if errors:
                prov.notes.append("refresh failed; cached bars shown")
        if interval == "1wk":
            df = resample_bars(df, "W-FRI")
        elif interval == "1mo":
            df = resample_bars(df, "ME")
        return df, prov, errors

    def _store_bars(self, ticker: str, bars: pd.DataFrame, ccy: str, prov: Provenance) -> None:
        if bars.empty:
            return
        b = bars.copy()
        b["close"] = pd.to_numeric(b["close"], errors="coerce")
        b = b[b["close"] > 0]  # a zero, negative or missing close is a bad print, never a price
        if b.empty:
            return
        for c in ("open", "high", "low", "adj_close", "volume"):
            if c not in b:
                b[c] = float("nan")
        b = b[~b.index.duplicated(keep="last")]
        cols = b[["open", "high", "low", "close", "adj_close", "volume"]].astype(float)
        vals = cols.astype(object).where(cols.notna(), None).to_numpy()
        days = [pd.Timestamp(ts).date() for ts in b.index]
        recs = [dict(ticker=ticker, interval=self._bar_interval, ts=d, open=v[0], high=v[1], low=v[2], close=v[3],
                     adj_close=v[4], volume=v[5], currency=ccy, source=prov.source, retrieved_at=prov.retrieved_at)
                for d, v in zip(days, vals)]
        # one prepared statement run for every row (executemany): building a multi-row VALUES statement
        # per 500 bars cost more than the download itself
        stmt = sqlite_insert(m.PriceBar)
        stmt = stmt.on_conflict_do_update(
            index_elements=["ticker", "interval", "ts"],
            set_={c: stmt.excluded[c] for c in ("open", "high", "low", "close", "adj_close", "volume",
                                                "currency", "source", "retrieved_at")})
        self.s.execute(stmt, recs)
        _release(self.s)

    # ------------------------------------------------------------------ fundamentals
    def get_fundamentals(self, ticker: str, refresh: bool = False) -> tuple[Fundamentals | None, list[str]]:
        ticker = ticker.upper()
        row = self._fundamentals_row(ticker)
        if row is not None and not refresh and utcnow() - _aware(row.retrieved_at) < FUNDAMENTALS_TTL:
            return _snapshot_to_fund(row), []
        merged, errors = self._download_fundamentals(ticker)
        return self._finish_fundamentals(ticker, merged, errors, row)

    def prefetch_fundamentals(self, tickers: list[str]) -> None:
        """Fetch and store fundamentals for several tickers that have none stored or whose copy has expired.
        The downloads run side by side (each is several slow calls); the results are written from this thread."""
        todo, rows = [], {}
        for t in dict.fromkeys(x.upper() for x in tickers):
            rows[t] = self._fundamentals_row(t)
            if rows[t] is None or utcnow() - _aware(rows[t].retrieved_at) >= FUNDAMENTALS_TTL:
                todo.append(t)
        if not todo:
            return
        if len(todo) > 1:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=min(QUOTE_WORKERS, len(todo))) as pool:
                fetched = dict(zip(todo, pool.map(self._download_fundamentals, todo)))
        else:
            fetched = {t: self._download_fundamentals(t) for t in todo}
        for t in todo:
            self._finish_fundamentals(t, *fetched[t], rows[t])

    def _fundamentals_row(self, ticker: str) -> m.FundamentalsSnapshot | None:
        return self.s.scalars(select(m.FundamentalsSnapshot).where(m.FundamentalsSnapshot.ticker == ticker,
                                                                   self._mine(m.FundamentalsSnapshot.source))
                              .order_by(m.FundamentalsSnapshot.retrieved_at.desc()).limit(1)).first()

    def _download_fundamentals(self, ticker: str) -> tuple[Fundamentals | None, list[str]]:
        """Ask every fundamentals provider and merge the answers. Touches no database state (thread-safe)."""
        errors: list[str] = []
        merged: Fundamentals | None = None
        field_sources: dict[str, str] = {}
        for p in self.fundamentals_providers:
            try:
                f = p.get_fundamentals(ticker)
            except ProviderError as exc:
                errors.append(f"{p.name}: {exc}")
                continue
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{p.name}: unexpected {type(exc).__name__}: {exc}")
                continue
            if merged is None:
                merged = f
                field_sources.update({k: f.provenance.source for k in f.annual})
            else:
                # later providers fill gaps; an OFFICIAL source overrides statement lines
                for k, v in f.annual.items():
                    cur = merged.annual.get(k)
                    if (k == "cash" and cur and v and f.provenance.source == "sec_edgar"
                            and cur[0][0] >= _minus_days(v[0][0], 45)):
                        # the SEC tag is bank cash only; Yahoo's line also counts short-term investments, which is
                        # where NVIDIA and others keep most of it. Net debt needs the whole amount.
                        continue
                    # an official source wins only if its series is at least as recent as what we have
                    newer_or_same = not cur or not v or v[0][0] >= _minus_days(cur[0][0], 45)
                    if cur is None or (f.provenance.reliability == Reliability.OFFICIAL and newer_or_same):
                        merged.annual[k] = v
                        field_sources[k] = f.provenance.source
                for k, v in f.profile.items():
                    merged.profile.setdefault(k, v)
                for k, v in f.metrics.items():
                    merged.metrics.setdefault(k, v)
                merged.provenance.notes.append(f"merged statement lines from {f.provenance.source}")
        if merged is not None:
            merged.profile["field_sources"] = field_sources
        return merged, errors

    def _finish_fundamentals(self, ticker: str, merged: Fundamentals | None, errors: list[str],
                             row: m.FundamentalsSnapshot | None) -> tuple[Fundamentals | None, list[str]]:
        if merged is None:
            if row is not None:
                f = _snapshot_to_fund(row)
                f.provenance.notes.append("refresh failed; showing previously stored fundamentals")
                return f, errors
            return None, errors
        self.s.add(m.FundamentalsSnapshot(
            ticker=ticker, period_end=merged.provenance.as_of.date() if merged.provenance.as_of else None,
            data={"profile": merged.profile, "metrics": merged.metrics, "annual": merged.annual,
                  "quarterly": merged.quarterly, "provenance": merged.provenance.to_dict()},
            currency=merged.profile.get("financial_currency"), source=merged.provenance.source,
            reliability=merged.provenance.reliability.value, retrieved_at=merged.provenance.retrieved_at))
        self._upsert_security(ticker, merged)
        _release(self.s)
        return merged, errors

    def _upsert_security(self, ticker: str, f: Fundamentals) -> None:
        sec = self.s.get(m.Security, ticker) or m.Security(ticker=ticker)
        if self._sample and sec.source not in (None, SAMPLE):
            return  # never overwrite a real company profile with a synthetic one
        ex = exchange_for(ticker)
        sec.name = f.profile.get("name") or sec.name
        sec.sector = f.profile.get("sector") or sec.sector
        sec.industry = f.profile.get("industry") or sec.industry
        sec.country = f.profile.get("country") or sec.country or (ex.country if ex else None)
        sec.currency = f.profile.get("currency") or sec.currency or (ex.currency if ex else None)
        sec.quote_unit = f.profile.get("quote_unit") or (ex.quote_unit if ex else None)
        sec.exchange = f.profile.get("exchange") or sec.exchange or (ex.code if ex else None)
        sec.market_cap = f.profile.get("market_cap") or sec.market_cap
        sec.asset_type = f.profile.get("quote_type") or sec.asset_type
        sec.source = f.provenance.source
        sec.updated_at = utcnow()
        self.s.merge(sec)

    # ------------------------------------------------------------------ FX
    def fx_rate(self, base: str, quote: str, on: date | None = None) -> FxQuote:
        """Rate to multiply an amount in `base` by to get `quote`. Latest rates are reused for
        FX_LIVE_TTL and historical ones for good (they do not change), across pages and processes."""
        base, quote = base.upper(), quote.upper()
        if base == quote:
            d = on or date.today()
            return FxQuote(base, quote, 1.0, d, Provenance("identity", utcnow(), Reliability.DERIVED))
        key = (base, quote, on)
        if key in self._fx_cache:
            return self._fx_cache[key]
        now = utcnow()
        memo = _fx_memo.get((self._db_key, base, quote, on))
        if memo and (on is not None or now - memo[1] < FX_LIVE_TTL):
            self._fx_cache[key] = memo[0]
            return memo[0]
        stored = self._stored_fx(base, quote, on, now)
        if stored is not None:
            return self._remember_fx(key, stored, now)
        errors = []
        for p in self.fx_providers:
            try:
                fx = p.get_rate(base, quote, on)
            except ProviderError as exc:
                errors.append(f"{p.name}: {exc}")
                continue
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{p.name}: unexpected {exc}")
                continue
            if not _valid_price(fx.rate):
                errors.append(f"{p.name}: rejected implausible rate {fx.rate!r}")
                continue
            stmt = sqlite_insert(m.FxRate).values(base=base, quote=quote, rate=fx.rate, rate_date=fx.rate_date,
                                                  source=fx.provenance.source,
                                                  retrieved_at=fx.provenance.retrieved_at)
            self.s.execute(stmt.on_conflict_do_update(
                index_elements=["base", "quote", "rate_date", "source"],
                set_={"rate": stmt.excluded.rate, "retrieved_at": stmt.excluded.retrieved_at}))
            _release(self.s)
            return self._remember_fx(key, fx, now)
        log.warning("no live FX rate %s/%s: %s", base, quote, "; ".join(errors))
        q = select(m.FxRate).where(m.FxRate.base == base, m.FxRate.quote == quote, self._mine(m.FxRate.source))
        if on:
            q = q.where(m.FxRate.rate_date <= on)
        row = self.s.scalars(q.order_by(m.FxRate.rate_date.desc(), m.FxRate.retrieved_at.desc()).limit(1)).first()
        if row is not None:
            prov = self._fx_prov(row)
            prov.notes.append(f"STALE FX: live rate unavailable ({'; '.join(errors)})")
            return FxQuote(base, quote, row.rate, row.rate_date, prov)
        raise ProviderError(f"no FX rate {base}/{quote}: {'; '.join(errors)}")

    def _remember_fx(self, key, fx: FxQuote, now: datetime) -> FxQuote:
        self._fx_cache[key] = fx
        _fx_memo[(self._db_key, *key)] = (fx, now)
        return fx

    @staticmethod
    def _fx_prov(row: m.FxRate) -> Provenance:
        official = row.source == "ecb_frankfurter"
        return Provenance(row.source, _aware(row.retrieved_at),
                          Reliability.SAMPLE if row.source == SAMPLE else
                          (Reliability.OFFICIAL if official else Reliability.UNOFFICIAL),
                          as_of=datetime(row.rate_date.year, row.rate_date.month, row.rate_date.day,
                                         16 if official else 0, tzinfo=timezone.utc))

    def _stored_fx(self, base: str, quote: str, on: date | None, now: datetime) -> FxQuote | None:
        """A stored rate that is as good as asking again: fetched within FX_LIVE_TTL for the latest rate,
        or the exact day's fixing for a historical one (a weekend maps to the Friday before it)."""
        q = select(m.FxRate).where(m.FxRate.base == base, m.FxRate.quote == quote, self._mine(m.FxRate.source))
        if on is None:
            row = self.s.scalars(q.order_by(m.FxRate.retrieved_at.desc()).limit(1)).first()
            if row is None or now - _aware(row.retrieved_at) >= FX_LIVE_TTL:
                return None
        else:
            if on >= now.date():
                return None
            d = on
            while d.weekday() >= 5:
                d -= timedelta(days=1)
            row = self.s.scalars(q.where(m.FxRate.rate_date == d).order_by(m.FxRate.retrieved_at.desc())
                                 .limit(1)).first()
            if row is None:
                return None
        return FxQuote(base, quote, row.rate, row.rate_date, self._fx_prov(row))

    def fx_series(self, base: str, quote: str, start: date) -> pd.Series:
        """Daily `base`->`quote` rates from `start` (official ECB fixings where available), indexed by date.
        Used to convert price histories at each day's own rate instead of today's."""
        base, quote = base.upper(), quote.upper()
        if base == quote:
            return pd.Series(dtype=float)
        key = (self._db_key, base, quote, "series")
        memo = _fx_series_memo.get(key)
        now = utcnow()
        if memo and memo[0] <= start and now - memo[2] < BACKFILL_RECHECK:
            return memo[1][memo[1].index >= pd.Timestamp(start)]
        errors = []
        for p in self.fx_providers:
            fn = getattr(p, "get_series", None)
            if fn is None:
                continue
            try:
                ser = fn(base, quote, start)
            except ProviderError as exc:
                errors.append(f"{p.name}: {exc}")
                continue
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{p.name}: unexpected {exc}")
                continue
            ser = pd.Series(ser, dtype=float).dropna()
            ser = ser[ser > 0]
            if ser.empty:
                continue
            ser.index = pd.to_datetime(ser.index)
            _fx_series_memo[key] = (start, ser, now)
            return ser
        raise ProviderError(f"no FX history {base}/{quote}: {'; '.join(errors) or 'no provider offers a series'}")

    def convert(self, amount: float | None, from_ccy: str, to_ccy: str, on: date | None = None) -> float | None:
        if amount is None:
            return None
        return amount * self.fx_rate(from_ccy, to_ccy, on).rate


def _minus_days(iso: str, days: int) -> str:
    return (date.fromisoformat(iso[:10]) - timedelta(days=days)).isoformat()


def resample_bars(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    return df.resample(rule).agg({"open": "first", "high": "max", "low": "min", "close": "last",
                                  "adj_close": "last", "volume": "sum"}).dropna(subset=["close"])


def _valid_price(v) -> bool:
    """A usable price or rate: a finite number above zero."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return False
    return f == f and 0 < f < float("inf")


def _f(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else f


def _snapshot_to_fund(row: m.FundamentalsSnapshot) -> Fundamentals:
    d = row.data
    pd_ = d.get("provenance", {})
    prov = Provenance(pd_.get("source", row.source), _aware(row.retrieved_at), Reliability(row.reliability),
                      as_of=datetime.fromisoformat(pd_["as_of"]) if pd_.get("as_of") else None,
                      currency=row.currency, notes=list(pd_.get("notes", [])))
    annual = {k: [tuple(x) for x in v] for k, v in d.get("annual", {}).items()}
    quarterly = {k: [tuple(x) for x in v] for k, v in d.get("quarterly", {}).items()}
    return Fundamentals(row.ticker, d.get("profile", {}), d.get("metrics", {}), annual, quarterly, prov)


def build_data_service(session: Session, settings: Settings | None = None, offline: bool | None = None) -> DataService:
    settings = settings or get_settings()
    offline = settings.offline if offline is None else offline
    if offline:
        from invterm.providers.sample import SampleProvider

        sp = SampleProvider()
        return DataService(session, [sp], [sp], [sp], [], settings)
    from invterm.providers.free_sources import FinnhubProvider, FrankfurterProvider, SecEdgarProvider, StooqProvider
    from invterm.providers.yahoo import YahooProvider

    from invterm.providers.extra_sources import InvestegateProvider, TiingoProvider

    yahoo = YahooProvider()
    news = [yahoo, SecEdgarProvider(), InvestegateProvider()]
    try:
        news.append(FinnhubProvider())
    except ProviderError:
        pass
    prices = [yahoo]
    try:
        prices.append(TiingoProvider())  # US backup, only asked when Yahoo fails
    except ProviderError:
        pass
    prices.append(StooqProvider())
    # Today's valuation uses the live market rate (what a broker converts at now); a past date uses
    # the ECB's official fixing for that day, with Yahoo's daily close as the fallback.
    return DataService(session, prices, [yahoo, _UsOnly(SecEdgarProvider())],
                       [_LatestOnly(yahoo), FrankfurterProvider(), yahoo], news, settings)


class _LatestOnly:
    """An FX source asked only for the current rate, never for a past date."""

    def __init__(self, inner):
        self.inner = inner
        self.name = f"{inner.name} (live)"

    def get_rate(self, base: str, quote: str, on: date | None = None):
        if on is not None:
            raise ProviderError("live rate only")
        fx = self.inner.get_rate(base, quote, None)
        fx.provenance.source = self.inner.name
        return fx


class _UsOnly:
    """Wraps a US-only fundamentals source so non-US tickers skip it quietly."""

    def __init__(self, inner):
        self.inner = inner
        self.name = inner.name

    def get_fundamentals(self, ticker: str):
        from invterm.providers.markets import suffix_of

        if suffix_of(ticker) != "":
            raise ProviderError(f"{self.name} covers US issuers only")
        return self.inner.get_fundamentals(ticker)
