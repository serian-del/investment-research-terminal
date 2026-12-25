"""News, filings and catalyst ingestion into the local database.

Every item keeps its source and a verification level: "verified" (official
filing or company calendar), "reported" (news outlet), "speculative" or
"social". Nothing is summarised into a claim the source did not make.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pandas as pd
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from invterm.db import models as m
from invterm.providers.base import ProviderError

IMPORTANT_WORDS = ("guidance", "profit warning", "downgrade", "upgrade", "acquisition", "acquire", "merger",
                   "investigation", "lawsuit", "recall", "ceo", "cfo", "resign", "dividend", "buyback",
                   "bankruptcy", "default", "fraud", "sec ", "fda", "approval", "8-k", "results", "earnings")


def _store_articles(s: Session, arts) -> int:
    n = 0
    for a in arts:
        if not a.title or not str(a.url or "").lower().startswith(("https://", "http://")):
            continue  # web links only: a feed must not be able to put any other kind of link on a button
        st = sqlite_insert(m.NewsItem).values(
            ticker=a.ticker, title=a.title[:500], url=a.url[:1000], publisher=(a.publisher or "")[:120] or None,
            published_at=a.published_at, retrieved_at=datetime.now(timezone.utc), category=a.category,
            verification=a.verification, source=a.source, summary=a.summary).on_conflict_do_nothing(
            index_elements=["url"])
        n += s.execute(st).rowcount or 0
    return n


def _store_events(s: Session, evs) -> int:
    n = 0
    for e in evs:
        if e.event_date is None:
            continue
        dup = s.scalars(select(m.Catalyst).where(m.Catalyst.ticker == e.ticker, m.Catalyst.kind == e.kind,
                                                 m.Catalyst.event_date == e.event_date)).first()
        if dup:
            dup.description, dup.source, dup.verification = e.description, e.source, e.verification
            dup.retrieved_at = datetime.now(timezone.utc)
            continue
        s.add(m.Catalyst(ticker=e.ticker, kind=e.kind, event_date=e.event_date, description=e.description,
                         source=e.source, source_url=e.source_url, verification=e.verification))
        n += 1
    return n


def refresh_news(s: Session, ds, tickers: list[str]) -> dict:
    """Pull news, filings and calendars for `tickers` from every configured source."""
    out = {"articles": 0, "events": 0, "errors": []}
    for t in tickers:
        for p in ds.news_providers:
            for meth, store in (("get_news", _store_articles), ("get_filings", _store_articles),
                                ("get_insider_transactions", _store_articles), ("get_calendar", _store_events)):
                fn = getattr(p, meth, None)
                if fn is None:
                    continue
                try:
                    items = fn(t)
                except (ProviderError, Exception) as exc:  # noqa: BLE001 - one bad source must not stop the rest
                    out["errors"].append(f"{getattr(p, 'name', '?')}.{meth}({t}): {exc}")
                    continue
                out["articles" if store is _store_articles else "events"] += store(s, items or [])
    for p in ds.news_providers:  # market-wide earnings calendar where a source offers one
        fn = getattr(p, "get_earnings_calendar", None)
        if fn:
            try:
                evs = [e for e in fn(date.today(), date.today() + timedelta(days=21)) if e.ticker in set(tickers)]
                out["events"] += _store_events(s, evs)
            except Exception as exc:  # noqa: BLE001
                out["errors"].append(f"{getattr(p, 'name', '?')}.get_earnings_calendar: {exc}")
    s.flush()
    return out


def is_important(title: str) -> bool:
    t = (title or "").lower()
    return any(w in t for w in IMPORTANT_WORDS)


def news_frame(s: Session, tickers: list[str] | None = None, days: int = 14, limit: int = 300) -> pd.DataFrame:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    q = select(m.NewsItem).where((m.NewsItem.published_at >= since) | m.NewsItem.published_at.is_(None))
    if tickers:
        q = q.where(m.NewsItem.ticker.in_(tickers))
    rows = s.scalars(q.order_by(m.NewsItem.published_at.desc()).limit(limit)).all()
    return pd.DataFrame([{"published": r.published_at, "ticker": r.ticker, "title": r.title, "publisher": r.publisher,
                          "category": r.category, "verification": r.verification, "source": r.source, "url": r.url,
                          "important": is_important(r.title)} for r in rows])


def catalysts_frame(s: Session, tickers: list[str] | None = None, days_ahead: int = 60) -> pd.DataFrame:
    q = select(m.Catalyst).where(m.Catalyst.event_date >= date.today(),
                                 m.Catalyst.event_date <= date.today() + timedelta(days=days_ahead))
    if tickers:
        q = q.where(m.Catalyst.ticker.in_(tickers))
    rows = s.scalars(q.order_by(m.Catalyst.event_date)).all()
    return pd.DataFrame([{"date": r.event_date, "ticker": r.ticker, "kind": r.kind, "description": r.description,
                          "verification": r.verification, "source": r.source, "url": r.source_url} for r in rows])


def add_manual_catalyst(s: Session, ticker: str | None, kind: str, event_date: date, description: str,
                        url: str | None = None) -> m.Catalyst:
    c = m.Catalyst(ticker=ticker.upper() if ticker else None, kind=kind, event_date=event_date,
                   description=description, source="user", source_url=url, verification="reported")
    s.add(c)
    s.flush()
    return c
