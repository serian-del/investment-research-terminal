"""Portfolio write operations: onboarding, manual entry and committing previews.

Every change goes through an explicit call made from a user action. No code
path here is triggered by a schedule.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.db import models as m
from invterm.providers.markets import is_crypto
from invterm.portfolio.importers import CandidateRow
from invterm.portfolio.validation import ImportPreview

ONBOARDING_STEPS = [
    ("totals", "Total portfolio value and available cash"),
    ("holdings", "Current holdings: ticker, shares, average price, currency"),
    ("values", "Check current market values against your platform"),
    ("timeframes", "Investment timeframe for each holding"),
    ("theses", "Your existing investment thesis for each holding"),
    ("objectives", "Objectives and any additional capital available"),
]


class ImportBlocked(ValueError):
    pass


def get_profile(s: Session) -> m.InvestorProfile:
    p = s.get(m.InvestorProfile, 1)
    if p is None:
        p = m.InvestorProfile(id=1)
        s.add(p)
        s.flush()
    return p


def remove_cash(s: Session, currency: str, account: str = "Main") -> bool:
    from invterm.portfolio.accounts import resolve_account

    row = s.scalars(select(m.CashBalance).where(m.CashBalance.currency == currency.upper(),
                                                m.CashBalance.account == resolve_account(s, account))).first()
    if row is None:
        return False
    s.delete(row)
    return True


def cash_balances(s: Session) -> list[m.CashBalance]:
    return list(s.scalars(select(m.CashBalance).order_by(m.CashBalance.account, m.CashBalance.currency)))


def known_accounts(s: Session) -> list[str]:
    """Accounts already in use (holdings first, then cash), falling back to "Main"."""
    seen: list[str] = []
    for a in [h.account for h in active_holdings(s)] + [c.account for c in cash_balances(s)]:
        if a and a not in seen:
            seen.append(a)
    return seen or ["Main"]


def is_onboarded(s: Session) -> bool:
    """Onboarding counts as done once it was finished, or once holdings or cash exist by any route (e.g. the CLI)."""
    if get_profile(s).onboarding_completed:
        return True
    return bool(active_holdings(s)) or s.scalars(select(m.CashBalance).where(m.CashBalance.amount > 0)).first() is not None


def update_profile(s: Session, **fields) -> m.InvestorProfile:
    p = get_profile(s)
    for k, v in fields.items():
        if not hasattr(p, k):
            raise AttributeError(k)
        setattr(p, k, v)
    return p


def set_cash(s: Session, currency: str, amount: float, source: str = "manual", account: str = "Main") -> m.CashBalance:
    from invterm.portfolio.accounts import resolve_account

    currency = currency.upper()
    account = resolve_account(s, account)
    row = s.scalars(select(m.CashBalance).where(m.CashBalance.currency == currency,
                                                m.CashBalance.account == account)).first()
    if row is None:
        row = m.CashBalance(account=account, currency=currency, amount=amount, source=source)
        s.add(row)
    else:
        row.amount = amount
        row.as_of = datetime.now(timezone.utc)
        row.source = source
    return row


def active_holdings(s: Session) -> list[m.Holding]:
    return list(s.scalars(select(m.Holding).where(m.Holding.is_active.is_(True)).order_by(m.Holding.ticker)))


def add_or_update_holding(s: Session, ticker: str, shares: float, currency: str, avg_price: float | None = None,
                          name: str | None = None, category: str | None = None, timeframe: str | None = None,
                          thesis: str | None = None, declared_market_value: float | None = None,
                          opened_at: date | None = None, import_batch_id: int | None = None,
                          account: str = "Main") -> m.Holding:
    if shares is None or shares <= 0:
        raise ValueError("shares must be positive")
    if avg_price is not None and avg_price <= 0:
        raise ValueError("average price must be positive")
    from invterm.portfolio.accounts import resolve_account

    ticker = ticker.strip().upper()
    account = resolve_account(s, account)
    h = s.scalars(select(m.Holding).where(m.Holding.ticker == ticker, m.Holding.account == account,
                                          m.Holding.is_active.is_(True))).first()
    if h is None:
        h = m.Holding(ticker=ticker, account=account, shares=shares, currency=currency.upper())
        s.add(h)
    h.shares = shares
    h.currency = currency.upper()
    h.avg_price = avg_price
    if name is not None:
        h.name = name
    if category is not None:
        h.category = category
        h.category_source = "user"
    if timeframe is not None:
        h.timeframe = timeframe
    if thesis is not None:
        h.thesis = thesis
    h.declared_market_value = declared_market_value
    h.opened_at = opened_at or h.opened_at
    h.import_batch_id = import_batch_id
    s.flush()
    return h


@dataclass
class BuyResult:
    holding: m.Holding
    shares_before: float
    avg_before: float | None
    shares_after: float
    avg_after: float | None
    transaction_recorded: bool


NET_OF_FEE = "net of fee"   # marks a crypto buy stored with the fee already taken out of the coins


def record_buy(s: Session, ticker: str, shares: float, price: float, currency: str, account: str,
               when: datetime | None = None, fees: float = 0.0, trade_id: str | None = None,
               name: str | None = None) -> BuyResult:
    """Record a purchase you made at your broker: adds the shares to the holding and stores the transaction for
    tax and history. The holding's average price excludes the fee, matching what Revolut shows; the fee is
    kept on the transaction, where the tax calculations add it to the cost (HMRC allows it).
    Recording the same trade twice changes nothing.

    Crypto is different: Revolut takes its fee out of the coins, so the holding (and the stored trade) gets
    the coins less fee / price, the way Revolut shows the balance. The average stays the trade price."""
    if shares <= 0 or price <= 0 or fees < 0:
        raise ValueError("shares and price must be positive, fees not negative")
    from invterm.portfolio.accounts import resolve_account

    ticker, account, currency = ticker.strip().upper(), resolve_account(s, account), currency.upper()
    when = when or datetime.now(timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    gross = shares
    net_of_fee = is_crypto(ticker) and fees > 0
    if net_of_fee:
        from invterm.portfolio.crypto import coins_after_fee

        shares = coins_after_fee(gross, price, fees)

    def _seen(tk: str) -> bool:   # a trade stored before (gross: from before coins were net of the fee)
        keys = {_tx_key(when, tk, "BUY", gross, None), _tx_key(when, tk, "BUY", shares, None)}
        return any(_tx_key(x.ts, x.ticker, x.type, x.quantity, x.amount) in keys
                   for x in s.scalars(select(m.Transaction).where(m.Transaction.ticker == tk)))

    dup = _seen(ticker)
    h = s.scalars(select(m.Holding).where(m.Holding.ticker == ticker, m.Holding.account == account,
                                          m.Holding.is_active.is_(True))).first()
    if h is None and "." not in ticker:
        # Revolut shows a London fund without its ".L": "CSP1" adds to the CSP1.L already held
        same = [x for x in s.scalars(select(m.Holding).where(m.Holding.account == account,
                                                             m.Holding.is_active.is_(True)))
                if x.ticker.split(".")[0] == ticker]
        if len(same) == 1:
            h, ticker = same[0], same[0].ticker
            dup = _seen(ticker)
    before_sh, before_avg = (h.shares, h.avg_price) if h else (0.0, None)
    if dup:
        return BuyResult(h, before_sh, before_avg, before_sh, before_avg, False)
    traded = shares * price
    if h is None:
        h = m.Holding(ticker=ticker, account=account, shares=0.0, currency=currency, name=name,
                      opened_at=when.date())
        if is_crypto(ticker):   # coins are swing money (see portfolio/crypto.py)
            from invterm.portfolio.crypto import CATEGORY, coin_name

            h.name = h.name or coin_name(ticker)
            h.category, h.category_source = CATEGORY, "user"
        s.add(h)
    elif h.currency != currency:
        raise ValueError(f"{ticker} in {account} is held in {h.currency}, not {currency}")
    if before_sh and before_avg is None:
        new_avg = None  # unknown earlier cost: don't invent one
    else:
        new_avg = ((before_sh * (before_avg or 0.0)) + traded) / (before_sh + shares)
    h.shares = before_sh + shares
    h.avg_price = new_avg
    if name and not h.name:
        h.name = name
    h.declared_market_value = None
    s.add(m.Transaction(ts=when, ticker=ticker, type="BUY", quantity=shares, price=price, amount=traded,
                        currency=currency, fees=fees or None, account=account, source="manual",
                        raw_type=f"BUY{' ' + trade_id if trade_id else ''}{' ' + NET_OF_FEE if net_of_fee else ''}"))
    s.flush()
    return BuyResult(h, before_sh, before_avg, h.shares, new_avg, True)


def close_holding(s: Session, ticker: str, account: str | None = None) -> int:
    """Take a holding off the active list (the row is kept for history). Returns how many were removed."""
    q = select(m.Holding).where(m.Holding.ticker == ticker.upper(), m.Holding.is_active.is_(True))
    if account:
        from invterm.portfolio.accounts import resolve_account

        q = q.where(m.Holding.account == resolve_account(s, account))
    n = 0
    for h in s.scalars(q):
        h.is_active = False
        n += 1
    s.flush()
    return n


def save_preview(s: Session, pv: ImportPreview, filename: str | None = None) -> m.ImportBatch:
    batch = m.ImportBatch(source_type=pv.parse.source_type, filename=filename, status="previewed",
                          row_count=len(pv.rows), issues=[i.to_dict() for i in pv.issues],
                          raw_rows=[_jsonable(r.to_dict()) for r in pv.rows])
    s.add(batch)
    s.flush()
    return batch


@dataclass
class CommitResult:
    batch_id: int
    imported: list[str]
    skipped: list[tuple[str | None, str]]
    applied_suggestions: list[str]


def commit_preview(s: Session, pv: ImportPreview, *, mode: str = "merge", acknowledge_warnings: bool = False,
                   accepted_suggestions: set[tuple[int, str]] | None = None, edits: dict[int, dict] | None = None,
                   include_rows: set[int] | None = None, filename: str | None = None,
                   import_cash: bool = False, default_account: str = "Main") -> CommitResult:
    """Write a validated preview.

    mode: "merge" keeps holdings not in the file; "replace" deactivates them.
    accepted_suggestions: {(row_no, issue_code)} the user explicitly accepted.
    edits: {row_no: {field: value}} values the user typed in the preview grid.
    """
    if mode not in ("merge", "replace"):
        raise ValueError("mode must be merge or replace")
    accepted_suggestions = accepted_suggestions or set()
    edits = edits or {}
    warnings = [i for i in pv.issues if i.severity == "warning"]
    if warnings and not acknowledge_warnings:
        raise ImportBlocked(f"{len(warnings)} warning(s) must be acknowledged before importing")
    blocked = pv.blocked_rows()
    batch = save_preview(s, pv, filename)
    applied: list[str] = []
    imported: list[str] = []
    skipped: list[tuple[str | None, str]] = []
    for r in pv.rows:
        if include_rows is not None and r.row_no not in include_rows:
            skipped.append((r.ticker, "excluded by user"))
            continue
        row = CandidateRow(**{**r.to_dict()})
        for k, v in edits.get(r.row_no, {}).items():
            setattr(row, k, v)
        row_edited = r.row_no in edits
        if r.row_no in blocked and not row_edited:
            skipped.append((r.ticker, "has errors"))
            continue
        for issue in pv.issues_for(r.row_no):
            if issue.suggestion and (r.row_no, issue.code) in accepted_suggestions:
                for k, v in issue.suggestion.items():
                    setattr(row, k, v)
                applied.append(f"row {r.row_no}: {issue.code} -> {issue.suggestion}")
        if not row.ticker or not row.shares or row.shares <= 0 or not row.currency:
            skipped.append((row.ticker, "incomplete after edits (ticker, shares and currency required)"))
            continue
        add_or_update_holding(s, row.ticker, row.shares, row.currency, row.avg_price, name=row.name,
                              category=row.category, timeframe=row.timeframe, thesis=row.thesis,
                              declared_market_value=row.market_value, import_batch_id=batch.id,
                              account=row.account or default_account)
        imported.append((row.ticker.strip().upper(), (row.account or default_account).strip()))
    if mode == "replace":
        # replace only within the accounts this file covers
        accounts = {a for _, a in imported}
        for h in active_holdings(s):
            if h.account in accounts and (h.ticker, h.account) not in imported:
                h.is_active = False
    seen = {_tx_key(x.ts, x.ticker, x.type, x.quantity, x.amount) for x in s.scalars(select(m.Transaction))}
    for t in pv.parse.transactions:
        ts = t.ts or datetime.now(timezone.utc)
        key = _tx_key(ts, t.ticker, t.type, t.quantity, t.amount)
        if key in seen:  # the same statement line imported before (overlapping statements)
            continue
        seen.add(key)
        s.add(m.Transaction(ts=ts, ticker=t.ticker, type=t.type, quantity=t.quantity,
                            price=t.price, amount=t.amount, currency=t.currency, fx_rate=t.fx_rate,
                            raw_type=t.raw_type, source=pv.parse.source_type, import_batch_id=batch.id,
                            account=getattr(t, "account", None) or default_account))
    if import_cash:
        for ccy, amt in pv.parse.cash_by_currency.items():
            set_cash(s, ccy, round(amt, 2), source=pv.parse.source_type, account=default_account)
    batch.status = "committed"
    batch.committed_at = datetime.now(timezone.utc)
    s.flush()
    return CommitResult(batch.id, [t for t, _ in imported], skipped, applied)


def _tx_key(ts, ticker, typ, qty, amount) -> tuple:
    """Identity of a transaction across sources. Trades match on day + ticker + type + quantity, so a
    purchase you recorded by hand is not counted again when the broker statement arrives (statements
    may show a different time or include the fee in the amount)."""
    day = ts.date().isoformat() if isinstance(ts, datetime) else str(ts)[:10]
    r = (lambda v: None if v is None else round(abs(float(v)), 6))
    if typ in ("BUY", "SELL") and qty:
        return (day, (ticker or "").upper(), typ, r(qty), None)
    return (day, (ticker or "").upper(), typ, r(qty), r(amount))


def _jsonable(d: dict) -> dict:
    out = {}
    for k, v in d.items():
        if isinstance(v, (datetime, date)):
            out[k] = v.isoformat()
        elif isinstance(v, dict):
            out[k] = _jsonable(v)
        else:
            out[k] = v
    return out
