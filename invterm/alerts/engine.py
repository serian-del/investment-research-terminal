"""Alerts: evaluated after each data refresh, stored as events, deduplicated per day.

Built-in checks (no setup needed):
  entry_range       watchlist stock trading inside its entry range
  stop_near         open trade within 3% (or 1 ATR) of its stop; stop_hit when through it
  target_reached    open trade or watchlist stock at/above target
  score_change      a stock's score moved 10+ points since its previous score
  earnings_soon     held or watched stock reports within 5 days
  development       important news / filing for a held stock in the last 2 days
  unusual_volume    held or watched stock trading at 2x+ normal volume
  fundamentals      a held stock's latest score lists deteriorating fundamentals
User rules (AlertRule rows):
  price_below / price_above   e.g. a thesis-review level
Alerts never trigger trades. They are messages.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.db import models as m
from invterm.portfolio.service import active_holdings
from invterm.providers.base import ProviderError

DETERIORATION_WORDS = ("deteriorating", "shrinking", "negative", "falling", "declin", "dilution", "not covered")


@dataclass
class AlertCandidate:
    kind: str
    ticker: str | None
    severity: str
    message: str
    rule_id: int | None = None

    def key(self, day: date) -> str:
        return f"{day.isoformat()}|{self.kind}|{self.ticker or '-'}|{self.rule_id or ''}"


def add_price_rule(s: Session, ticker: str, level: float, direction: str = "below", note: str | None = None
                   ) -> m.AlertRule:
    if direction not in ("below", "above"):
        raise ValueError("direction must be below or above")
    r = m.AlertRule(ticker=ticker.upper(), kind=f"price_{direction}", params={"level": float(level), "note": note})
    s.add(r)
    s.flush()
    return r


def _quote(ds, ticker, cache):
    if ticker not in cache:
        try:
            cache[ticker] = ds.get_quote(ticker)
        except ProviderError:
            cache[ticker] = None
    return cache[ticker]


def evaluate(s: Session, ds, now: datetime | None = None) -> list[AlertCandidate]:
    now = now or datetime.now(timezone.utc)
    today = now.date()
    out: list[AlertCandidate] = []
    quotes: dict = {}
    held = {h.ticker for h in active_holdings(s)}
    watch_items = list(s.scalars(select(m.WatchlistItem)))
    watched = {i.ticker for i in watch_items}

    # user price rules
    for r in s.scalars(select(m.AlertRule).where(m.AlertRule.active.is_(True))):
        if r.kind not in ("price_below", "price_above") or not r.ticker:
            continue
        q = _quote(ds, r.ticker, quotes)
        if q is None or q.price is None:
            continue
        lvl = r.params.get("level")
        hit = q.price <= lvl if r.kind == "price_below" else q.price >= lvl
        if hit:
            note = r.params.get("note") or ""
            stale = " (price is STALE)" if q.stale else ""
            out.append(AlertCandidate(r.kind, r.ticker, "warning",
                                      f"{r.ticker} at {q.price:,.2f} is {r.kind.split('_')[1]} your level "
                                      f"{lvl:,.2f}{stale}. {note}".strip(), r.id))

    # watchlist entries and targets
    for it in watch_items:
        q = _quote(ds, it.ticker, quotes)
        if q is None or q.price is None:
            continue
        if it.entry_low and it.entry_high and it.entry_low <= q.price <= it.entry_high:
            out.append(AlertCandidate("entry_range", it.ticker, "info",
                                      f"{it.ticker} {q.price:,.2f} is inside its entry range "
                                      f"{it.entry_low:,.2f}–{it.entry_high:,.2f} (watchlist {it.watchlist.name}). "
                                      "Re-check the thesis and the latest score before acting."))
        if it.target and q.price >= it.target:
            out.append(AlertCandidate("target_reached", it.ticker, "info",
                                      f"{it.ticker} {q.price:,.2f} reached its watchlist target {it.target:,.2f}."))

    # open trades (actual and hypothetical, labelled)
    for cls, label in ((m.ActualTrade, "actual"), (m.HypotheticalTrade, "hypothetical")):
        for t in s.scalars(select(cls).where(cls.status == "OPEN")):
            q = _quote(ds, t.ticker, quotes)
            if q is None or q.price is None:
                continue
            if t.stop:
                gap = q.price / t.stop - 1
                if q.price <= t.stop:
                    out.append(AlertCandidate("stop_hit", t.ticker, "critical",
                                              f"{t.ticker} ({label} trade #{t.id}) at {q.price:,.2f} is at/below its "
                                              f"stop {t.stop:,.2f}. Your plan says exit."))
                elif gap <= 0.03:
                    out.append(AlertCandidate("stop_near", t.ticker, "warning",
                                              f"{t.ticker} ({label} trade #{t.id}) at {q.price:,.2f} is {gap:.1%} above "
                                              f"its stop {t.stop:,.2f}."))
            if t.target and q.price >= t.target:
                out.append(AlertCandidate("target_reached", t.ticker, "info",
                                          f"{t.ticker} ({label} trade #{t.id}) reached its target {t.target:,.2f}."))

    tracked = held | watched
    # score changes
    for t in tracked:
        for strat in ("long_term", "swing"):
            rows = list(s.scalars(select(m.StockScore).where(m.StockScore.ticker == t, m.StockScore.strategy == strat)
                                  .order_by(m.StockScore.scored_at.desc(), m.StockScore.id.desc()).limit(2)))
            if len(rows) == 2 and abs(rows[0].total - rows[1].total) >= 10:
                d = rows[0].total - rows[1].total
                out.append(AlertCandidate("score_change", t, "warning" if d < 0 else "info",
                                          f"{t} {strat.replace('_', '-')} score {rows[1].total:.0f} → {rows[0].total:.0f} "
                                          f"({d:+.0f})."))
            if rows and t in held and strat == "long_term":
                bad = [w for w in (rows[0].weaknesses or []) if any(k in w.lower() for k in DETERIORATION_WORDS)]
                if bad:
                    out.append(AlertCandidate("fundamentals", t, "warning",
                                              f"{t}: deteriorating fundamentals in the latest analysis: "
                                              + "; ".join(bad[:3])))

    # earnings and developments
    for c in s.scalars(select(m.Catalyst).where(m.Catalyst.kind == "earnings", m.Catalyst.event_date >= today,
                                                m.Catalyst.event_date <= today + timedelta(days=5))):
        if c.ticker in tracked:
            out.append(AlertCandidate("earnings_soon", c.ticker, "info",
                                      f"{c.ticker} reports on {c.event_date:%a %d %b} ({c.verification}, {c.source})."))
    from invterm.research.news import is_important

    since = now - timedelta(days=2)
    for n in s.scalars(select(m.NewsItem).where(m.NewsItem.ticker.in_(held), m.NewsItem.published_at >= since)):
        if is_important(n.title) and n.verification in ("verified", "reported"):
            out.append(AlertCandidate("development", n.ticker, "info",
                                      f"{n.ticker}: {n.title} ({n.publisher or n.source}, {n.verification}) {n.url}"))

    # unusual volume (from stored daily bars)
    for t in tracked:
        try:
            df, _, _ = ds.get_history(t, start=today - timedelta(days=60), refresh=False)
        except ProviderError:
            continue
        if len(df) >= 25:
            avg = df["volume"].iloc[-21:-1].mean()
            if avg and df["volume"].iloc[-1] >= 2 * avg:
                out.append(AlertCandidate("unusual_volume", t, "info",
                                          f"{t} traded {df['volume'].iloc[-1] / avg:.1f}× its 20-day average volume "
                                          f"on {df.index[-1].date()}."))
    return out


def run_alerts(s: Session, ds, now: datetime | None = None) -> list[m.AlertEvent]:
    """Evaluate and store new alerts (one per kind/ticker/rule per day)."""
    now = now or datetime.now(timezone.utc)
    new = []
    for c in evaluate(s, ds, now):
        k = c.key(now.date())
        if s.scalars(select(m.AlertEvent).where(m.AlertEvent.dedupe_key == k)).first():
            continue
        ev = m.AlertEvent(rule_id=c.rule_id, ticker=c.ticker, kind=c.kind, severity=c.severity, message=c.message,
                          dedupe_key=k, created_at=now)
        s.add(ev)
        new.append(ev)
    s.flush()
    return new


def open_alerts(s: Session, limit: int = 100) -> list[m.AlertEvent]:
    return list(s.scalars(select(m.AlertEvent).where(m.AlertEvent.acknowledged.is_(False))
                          .order_by(m.AlertEvent.created_at.desc()).limit(limit)))


def acknowledge(s: Session, ids: list[int]) -> None:
    for a in s.scalars(select(m.AlertEvent).where(m.AlertEvent.id.in_(ids))):
        a.acknowledged = True
