"""Watchlists: what was recommended when it was added, and how that has changed."""
from __future__ import annotations

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.db import models as m

STYLE_FOR_KIND = {"growth": "Growth", "dividend": "Dividend"}


def _latest_rec(s: Session, ticker: str, strategy: str | None = None) -> m.Recommendation | None:
    q = select(m.Recommendation).where(m.Recommendation.ticker == ticker)
    if strategy:
        q = q.where(m.Recommendation.strategy == strategy)
    return s.scalars(q.order_by(m.Recommendation.created_at.desc(), m.Recommendation.id.desc()).limit(1)).first()


def strategy_for_kind(kind: str) -> str:
    return "swing" if kind == "swing" else "long_term"


def add_item(s: Session, wl: m.Watchlist, ticker: str, price: float | None = None, thesis: str | None = None,
             notes: str | None = None) -> m.WatchlistItem:
    ticker = ticker.upper().strip()
    existing = s.scalars(select(m.WatchlistItem).where(m.WatchlistItem.watchlist_id == wl.id,
                                                      m.WatchlistItem.ticker == ticker)).first()
    if existing:
        return existing
    rec = _latest_rec(s, ticker, strategy_for_kind(wl.kind))
    it = m.WatchlistItem(watchlist_id=wl.id, ticker=ticker,
                         price_when_added=price if price is not None else (rec.price_at_rec if rec else None),
                         original_recommendation_id=rec.id if rec else None,
                         original_score=rec.score if rec else None, original_label=rec.label if rec else None,
                         entry_low=rec.entry_low if rec else None, entry_high=rec.entry_high if rec else None,
                         target=rec.target if rec else None, stop=rec.stop if rec else None,
                         thesis=thesis or (rec.rationale if rec else None), notes=notes)
    s.add(it)
    s.flush()
    return it


def remove_item(s: Session, item_id: int) -> None:
    it = s.get(m.WatchlistItem, item_id)
    if it:
        s.delete(it)
        s.flush()


def near_entry(price, lo, hi, tol: float = 0.03) -> bool:
    if price is None or lo is None or hi is None:
        return False
    return lo * (1 - tol) <= price <= hi * (1 + tol)


def watchlist_table(s: Session, wl: m.Watchlist, prices: dict[str, tuple[float | None, bool]] | None = None
                    ) -> pd.DataFrame:
    """prices: ticker -> (price, stale). When missing, the latest recommendation price is
    shown and marked as such (never presented as live)."""
    rows = []
    strat = strategy_for_kind(wl.kind)
    for it in wl.items:
        rec = _latest_rec(s, it.ticker, strat)
        price, stale, basis = None, True, "unavailable"
        if prices and it.ticker in prices and prices[it.ticker][0] is not None:
            price, stale = prices[it.ticker]
            basis = "stale" if stale else "live"
        elif rec and rec.price_at_rec is not None:
            price, basis = rec.price_at_rec, f"at last analysis {rec.created_at:%Y-%m-%d}"
        change = []
        if rec and it.original_score is not None and rec.score is not None and abs(rec.score - it.original_score) >= 5:
            change.append(f"score {it.original_score:.0f}→{rec.score:.0f}")
        if rec and it.original_label and rec.label != it.original_label:
            change.append(f"{it.original_label}→{rec.label}")
        if rec and it.target and rec.target and abs(rec.target / it.target - 1) > 0.05:
            change.append(f"target {it.target:.2f}→{rec.target:.2f}")
        rows.append({
            "id": it.id, "ticker": it.ticker, "price": price, "price_basis": basis,
            "date_added": it.added_at.date() if it.added_at else None, "price_when_added": it.price_when_added,
            "since_added_%": ((price / it.price_when_added - 1) * 100) if price and it.price_when_added else None,
            "original_label": it.original_label, "original_score": it.original_score,
            "entry_low": it.entry_low, "entry_high": it.entry_high, "target": it.target, "stop": it.stop,
            "latest_score": rec.score if rec else None, "latest_label": rec.label if rec else None,
            "near_entry": near_entry(price, it.entry_low, it.entry_high),
            "thesis_change": "; ".join(change) or "no material change",
            "thesis": it.thesis, "notes": it.notes,
        })
    return pd.DataFrame(rows)


def refresh_auto_watchlists(s: Session, screen: pd.DataFrame, top_n: int = 15) -> dict[str, int]:
    """Add newly qualifying names from the latest screen to the built-in lists. Items are
    only added, never removed automatically, so the record of what was flagged stays."""
    if screen is None or screen.empty:
        return {}
    added = {}
    for wl in s.scalars(select(m.Watchlist)):
        df = screen.copy()
        if "held" in df:
            df = df[~df["held"].fillna(False).astype(bool)]
        if wl.kind == "long_term":
            df = df[df["lt_label"].isin(["BUY", "STRONG BUY"])].sort_values("lt_score", ascending=False)
        elif wl.kind == "swing":
            df = df[df["swing_label"].isin(["BUY", "STRONG BUY"])].sort_values("swing_score", ascending=False)
        elif wl.kind == "undervalued":
            if "upside" not in df:
                continue
            df = df[(df["upside"] > 0.2) & df["lt_confidence"].isin(["high", "medium"])].sort_values("upside", ascending=False)
        elif wl.kind in STYLE_FOR_KIND:
            df = df[df["styles"].fillna("").str.contains(STYLE_FOR_KIND[wl.kind])].sort_values("lt_score", ascending=False)
        elif wl.kind == "near_entry":
            px = df.get("price")
            mask = [near_entry(p, lo, hi, 0.02) for p, lo, hi in zip(px, df.get("lt_entry_low"), df.get("lt_entry_high"))]
            mask2 = [near_entry(p, lo, hi, 0.02) for p, lo, hi in
                     zip(px, df.get("swing_entry_low"), df.get("swing_entry_high"))]
            df = df[[a or b for a, b in zip(mask, mask2)]]
        else:
            continue
        n = 0
        have = {i.ticker for i in wl.items}
        for _, r in df.head(top_n).iterrows():
            if r["ticker"] not in have:
                add_item(s, wl, r["ticker"], price=r.get("price"))
                n += 1
        if n:
            added[wl.name] = n
    s.flush()
    return added
