"""Account names: the short names people type ("GIA", "ISA") mean the accounts the app already holds.

A buy typed with `--account GIA` used to start a second holding next to the one stored under
"General Investment", so one share showed as two rows with two different averages. Everything that takes an
account from a person goes through `resolve_account`, and `merge_split_holdings` repairs data that was split
before this existed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.db import models as m

GIA, ISA, CRYPTO = "General Investment", "Stocks & Shares ISA", "Crypto"

# normalised spelling -> the name Revolut (and this app) uses for the account
ALIASES = {
    "gia": GIA, "general": GIA, "general investment": GIA, "general investment account": GIA,
    "general investments": GIA, "invest": GIA, "investment": GIA, "brokerage": GIA,
    "isa": ISA, "ss isa": ISA, "s s isa": ISA, "stocks shares isa": ISA, "stocks and shares isa": ISA,
    "stock and shares isa": ISA, "stocks shares": ISA,
    "crypto": CRYPTO, "cryptocurrency": CRYPTO, "coins": CRYPTO,
}


def _norm(name: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (name or "").lower().replace("&", " ")).split())


def existing_accounts(s: Session) -> list[str]:
    """Every account name stored anywhere: holdings (closed ones too), cash and transactions."""
    seen: list[str] = []
    for q in (select(m.Holding.account).distinct(), select(m.CashBalance.account).distinct(),
              select(m.Transaction.account).distinct()):
        for a in s.scalars(q):
            if a and a not in seen:
                seen.append(a)
    return seen


def canonical(name: str) -> str | None:
    """The full account name a short name stands for, or None if it is not one we know."""
    return ALIASES.get(_norm(name))


def resolve_account(s: Session, account: str | None) -> str:
    """The stored account a typed name means. An exact match wins; then a match ignoring case and
    punctuation; then the known short names (GIA, ISA, Crypto), pointed at whichever stored account they
    mean. A name the app has never seen is kept as typed (a genuinely new account)."""
    typed = (account or "Main").strip()
    known = existing_accounts(s)
    if typed in known:
        return typed
    want = _norm(typed)
    for a in known:
        if _norm(a) == want:
            return a
    full = canonical(typed)
    if full is None:
        return typed
    for a in known:   # the stored account this short name means, however it was spelled when stored
        if canonical(a) == full or _norm(a) == _norm(full):
            return a
    return full


@dataclass
class Merge:
    ticker: str
    into: str
    moved_from: str
    shares: float
    avg_price: float | None


def merge_split_holdings(s: Session, *, dry_run: bool = False) -> tuple[list[Merge], list[tuple[str, str]]]:
    """Put back together holdings that were split across two spellings of one account (e.g. "GIA" and
    "General Investment"). Shares add up; the average is the share-weighted average of the two (Revolut
    style, fees left out). Cash and transaction rows under the short name move to the full name too.
    Returns (merges, renamed accounts). With dry_run nothing is changed."""
    known = existing_accounts(s)
    rename: dict[str, str] = {}
    for a in known:
        target = resolve_account_among(a, [k for k in known if k != a])
        if target and target != a:
            rename[a] = target
    merges: list[Merge] = []
    if not rename:
        return merges, []
    active = list(s.scalars(select(m.Holding).where(m.Holding.is_active.is_(True))))
    for h in active:
        if h.account not in rename:
            continue
        into = rename[h.account]
        keep = next((k for k in active if k is not h and k.is_active and k.account == into and k.ticker == h.ticker),
                    None)
        if keep is None:
            merges.append(Merge(h.ticker, into, h.account, h.shares, h.avg_price))
            if not dry_run:
                h.account = into
            continue
        if keep.currency != h.currency:
            raise ValueError(f"{h.ticker}: held in {keep.currency} in {into} but {h.currency} in {h.account}")
        total = keep.shares + h.shares
        if keep.avg_price is None or h.avg_price is None:
            avg = None   # one part has an unknown cost: don't invent one
        else:
            avg = (keep.shares * keep.avg_price + h.shares * h.avg_price) / total
        merges.append(Merge(h.ticker, into, h.account, total, avg))
        if dry_run:
            continue
        keep.shares, keep.avg_price = total, avg
        keep.name = keep.name or h.name
        if h.opened_at and (keep.opened_at is None or h.opened_at < keep.opened_at):
            keep.opened_at = h.opened_at
        keep.declared_market_value = None
        h.is_active = False
    if not dry_run:
        for old, new in rename.items():
            for t in s.scalars(select(m.Transaction).where(m.Transaction.account == old)):
                t.account = new
            for c in list(s.scalars(select(m.CashBalance).where(m.CashBalance.account == old))):
                other = s.scalars(select(m.CashBalance).where(m.CashBalance.account == new,
                                                              m.CashBalance.currency == c.currency)).first()
                if other is None:
                    c.account = new
                else:   # keep the newer figure for that account and currency
                    if c.as_of and other.as_of and c.as_of > other.as_of:
                        other.amount, other.as_of, other.source = c.amount, c.as_of, c.source
                    s.delete(c)
            for h in s.scalars(select(m.Holding).where(m.Holding.account == old, m.Holding.is_active.is_(False))):
                h.account = new
        s.flush()
    return merges, sorted(rename.items())


def resolve_account_among(name: str, others: list[str]) -> str | None:
    """The other stored account this short name is another spelling of, if there is exactly one."""
    full = canonical(name)
    if full is None and _norm(name) not in {_norm(o) for o in others}:
        return None
    hits = [o for o in others if _norm(o) == _norm(name) or (full and (canonical(o) == full or _norm(o) == _norm(full)))]
    if len(hits) != 1:
        return None
    target = hits[0]
    # only fold the short spelling into the full one, never the other way round (so two spellings never swap)
    return target if target == full or (name != full and len(target) > len(name)) else None
