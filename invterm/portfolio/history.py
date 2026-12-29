"""Your real buy history: the purchases recorded for each holding, whether they account for every share
you hold, and the day-by-day replay built from them (what you held, what you had put in, what it was worth).

Where a purchase or sale was never recorded, the daily snapshots show when the share count changed, so the
gap is filled with an estimate and the result says so. Only when a gap cannot be dated does the caller fall
back to "today's holdings followed back in time".
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
from sqlalchemy import select

from invterm.db import models as m
from invterm.portfolio import performance as perf
from invterm.providers.base import ProviderError

SOURCE = "history"   # a purchase recorded after the fact: it never changes the share count
TOLERANCE = 0.002  # recorded shares within 0.2% of the holding count as complete (rounding in screenshots)


@dataclass
class Coverage:
    ticker: str
    account: str
    held: float
    recorded: float
    first: date | None

    @property
    def complete(self) -> bool:
        return self.held > 0 and abs(self.recorded - self.held) <= max(1e-6, TOLERANCE * self.held)

    @property
    def text(self) -> str:
        if self.complete:
            return f"{self.ticker}: every share has a recorded purchase (first on {self.first:%d %b %Y})"
        if self.recorded <= 0:
            return f"{self.ticker}: no purchases recorded yet"
        return f"{self.ticker}: purchases recorded for {self.recorded:g} of {self.held:g} shares"


def trades_frame(s, account: str | None = None) -> pd.DataFrame:
    """Recorded buys and sells, oldest first: date, ticker, account, signed quantity, price, currency, fees."""
    rows = []
    q = select(m.Transaction).where(m.Transaction.type.in_(("BUY", "SELL")), m.Transaction.ticker.is_not(None))
    for t in s.scalars(q.order_by(m.Transaction.ts)):
        if not t.quantity:
            continue
        if account and t.account and t.account != account:
            continue
        ts = t.ts if t.ts.tzinfo else t.ts.replace(tzinfo=timezone.utc)
        price = t.price if t.price else (abs(t.amount) / abs(t.quantity) if t.amount else None)
        rows.append({"id": t.id, "date": ts.date(), "ticker": t.ticker.upper(), "account": t.account, "type": t.type,
                     "quantity": abs(float(t.quantity)) * (1 if t.type == "BUY" else -1),
                     "price": float(price) if price else np.nan, "currency": t.currency,
                     "fees": float(t.fees or 0.0), "source": t.source,
                     "paid_fx": _paid_fx(t)})
    return pd.DataFrame(rows, columns=["id", "date", "ticker", "account", "type", "quantity", "price", "currency",
                                       "fees", "source", "paid_fx"])


def _for_holding(trades: pd.DataFrame, ticker: str, account: str, shared: bool) -> pd.DataFrame:
    """A holding's own trades. A trade with no account recorded belongs to it only if no other account holds
    the same ticker."""
    t = trades[trades["ticker"] == ticker]
    mine = t["account"] == account
    if not shared:
        mine = mine | t["account"].isna()
    return t[mine]


def coverage(s, account: str | None = None) -> list[Coverage]:
    """For each holding: how many of its shares have a recorded purchase."""
    from invterm.portfolio.service import active_holdings

    trades = trades_frame(s)
    held = [h for h in active_holdings(s) if not account or h.account == account]
    counts: dict[str, int] = {}
    for h in active_holdings(s):
        counts[h.ticker] = counts.get(h.ticker, 0) + 1
    out = []
    for h in held:
        t = _for_holding(trades, h.ticker, h.account, counts[h.ticker] > 1)
        out.append(Coverage(h.ticker, h.account, float(h.shares or 0.0), float(t["quantity"].sum()) if len(t) else 0.0,
                            min(t["date"]) if len(t) else None))
    return out


def find_holding(s, ticker: str, account: str | None = None):
    """The holding a typed ticker means. Revolut shows a London fund without its ".L", so "CSP1" finds CSP1.L.
    None when nothing matches or when two accounts hold it and no account was named."""
    from invterm.portfolio.service import active_holdings

    from invterm.portfolio.accounts import resolve_account

    want = ticker.strip().upper()
    account = resolve_account(s, account) if account else None
    held = [h for h in active_holdings(s) if not account or h.account == account]
    hits = [h for h in held if h.ticker.upper() == want] or [h for h in held if h.ticker.upper().split(".")[0] == want]
    return hits[0] if len(hits) == 1 else None


def record_past_trade(s, ticker: str, shares: float, price: float, currency: str, account: str, when: datetime,
                      fees: float = 0.0, trade_id: str | None = None, sell: bool = False,
                      paid_base: float | None = None) -> bool:
    """Store a purchase (or sale) that is ALREADY reflected in the holding: history only, the share count and
    average price are left alone. `paid_base` is what it cost in pounds, if known (a foreign share then uses
    the exchange rate you actually got, not the market's). Returns False if that trade was recorded before."""
    from invterm.portfolio.service import _tx_key

    if shares <= 0 or price <= 0 or fees < 0:
        raise ValueError("shares and price must be positive, fees not negative")
    from invterm.portfolio.accounts import resolve_account

    ticker, account, currency = ticker.strip().upper(), resolve_account(s, account), currency.upper()
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    typ = "SELL" if sell else "BUY"
    key = _tx_key(when, ticker, typ, shares, None)
    for x in s.scalars(select(m.Transaction).where(m.Transaction.ticker == ticker)):
        if _tx_key(x.ts, x.ticker, x.type, x.quantity, x.amount) == key:
            if not x.account:
                x.account = account  # an earlier import did not say which account
            return False
    native = shares * price + (fees if not sell else -fees)
    s.add(m.Transaction(ts=when, ticker=ticker, type=typ, quantity=shares, price=price, amount=shares * price,
                        currency=currency, fees=fees or None, account=account, source=SOURCE,
                        fx_rate=(paid_base / native if paid_base and native > 0 else None),
                        raw_type=f"{typ}{' ' + trade_id if trade_id else ''}"))
    h = s.scalars(select(m.Holding).where(m.Holding.ticker == ticker, m.Holding.account == account,
                                          m.Holding.is_active.is_(True))).first()
    if h is not None and not sell and (h.opened_at is None or when.date() < h.opened_at):
        h.opened_at = when.date()
    s.flush()
    return True


def remove_past_trade(s, tx_id: int) -> bool:
    """Take back a purchase recorded with `record_past_trade` (one typed wrongly). Other records are left alone."""
    x = s.get(m.Transaction, tx_id)
    if x is None or x.source != SOURCE:
        return False
    ticker, account = x.ticker, x.account
    s.delete(x)
    s.flush()
    h = s.scalars(select(m.Holding).where(m.Holding.ticker == ticker, m.Holding.account == account,
                                          m.Holding.is_active.is_(True))).first()
    if h is not None:
        left = [t.ts for t in s.scalars(select(m.Transaction).where(
            m.Transaction.ticker == ticker, m.Transaction.type == "BUY")) if not t.account or t.account == account]
        h.opened_at = min(left).date() if left else None
    return True


def coverage_frame(s, account: str | None = None) -> pd.DataFrame:
    return pd.DataFrame([{"ticker": c.ticker, "account": c.account, "shares held": c.held,
                          "shares with a purchase recorded": c.recorded, "first purchase": c.first,
                          "status": "complete" if c.complete else ("none yet" if c.recorded <= 0 else "part")}
                         for c in coverage(s, account)])


# --------------------------------------------------------------------------- the replay
STATEMENT = "revolut_statement"


def _paid_fx(t, base: str = "GBP") -> float:
    """The exchange rate actually paid, as pounds per unit of the trade currency, where it is known."""
    if not t.fx_rate or (t.currency or base) == base:
        return np.nan
    if t.source == SOURCE:
        return float(t.fx_rate)
    if t.source == STATEMENT:      # Revolut prints the rate as currency per pound
        return 1.0 / float(t.fx_rate)
    return np.nan


def dividends_frame(s) -> pd.DataFrame:
    """Dividends paid out as cash, oldest first."""
    rows = []
    q = select(m.Transaction).where(m.Transaction.type == "DIVIDEND", m.Transaction.ticker.is_not(None))
    for t in s.scalars(q.order_by(m.Transaction.ts)):
        if t.amount:
            rows.append({"date": t.ts.date(), "ticker": t.ticker.upper(), "account": t.account,
                         "amount": abs(float(t.amount)), "currency": t.currency, "paid_fx": _paid_fx(t)})
    return pd.DataFrame(rows, columns=["date", "ticker", "account", "amount", "currency", "paid_fx"])


@dataclass
class Replay:
    values: pd.DataFrame                 # each holding's value by day (the shares actually held that day)
    flows: pd.DataFrame                  # money put in (+) or taken out (-) by day and holding, base currency
    trades: pd.DataFrame                 # the trades used, with their value in base currency
    first: date | None = None
    notes: list[str] = field(default_factory=list)
    sold: list[str] = field(default_factory=list)   # positions bought and sold again, no longer held
    estimates: list[str] = field(default_factory=list)   # trades that were never recorded and had to be estimated

    @property
    def total(self) -> pd.Series:
        return self.values.sum(axis=1)

    @property
    def put_in(self) -> pd.Series:
        """Money put in so far (less anything taken out), by day."""
        return self.flows.sum(axis=1).cumsum()


def _fx(ds, ccy: str, base: str, index: pd.DatetimeIndex) -> tuple[pd.Series | None, str]:
    """The exchange rate on each day of `index`."""
    return perf.to_base_series(ds, pd.Series(1.0, index=index), ccy, base)


ESTIMATED = "estimated"


def _snapshot_shares(s) -> list[tuple[date, list[dict]]]:
    """The holdings each daily snapshot recorded, oldest first (sample-price and empty ones left out)."""
    rows = s.scalars(select(m.PortfolioSnapshot).order_by(m.PortfolioSnapshot.snapshot_date)).all()
    return [(r.snapshot_date, r.detail["holdings"]) for r in rows
            if (r.detail or {}).get("holdings") and not (r.data_quality or {}).get("sample_data")]


def _shares_in(detail: list[dict], ticker: str, account: str | None) -> float:
    """Shares of a holding in one snapshot. The oldest snapshots did not say which account."""
    return sum(float(d.get("shares") or 0.0) for d in detail
               if d["ticker"].upper() == ticker and (not d.get("account") or not account or d["account"] == account))


def fill_gaps(s, account: str | None = None, today: date | None = None) -> tuple[pd.DataFrame, list[str], bool]:
    """The recorded trades plus an estimate for each one that is missing: (trades, what was estimated in words,
    whether every holding is now accounted for). A missing purchase is dated by the first snapshot that shows
    the shares and priced so the holding's average comes out right; a missing sale is dated by the first
    snapshot without them and priced at that day's close. A purchase older than the first snapshot has no
    date to go by (unless the holding says when it was opened), so it is not guessed."""
    from invterm.portfolio.service import active_holdings

    today = today or date.today()
    trades = trades_frame(s)
    snaps = _snapshot_shares(s)
    holdings = active_holdings(s)
    count: dict[str, int] = {}
    for h in holdings:
        count[h.ticker] = count.get(h.ticker, 0) + 1
    new, said, ok = [], [], True

    def add(when, ticker, acct, qty, price, ccy):
        new.append({"id": 0, "date": when, "ticker": ticker, "account": acct, "type": "BUY" if qty > 0 else "SELL",
                    "quantity": qty, "price": price, "currency": ccy, "fees": 0.0, "source": ESTIMATED,
                    "paid_fx": np.nan})
        said.append(f"{ticker}: {abs(qty):,.4g} shares {'bought' if qty > 0 else 'sold'} around {when:%d %b %Y}"
                    + (f" at {price:,.2f} {ccy}" if price == price else " at that day's price"))

    for h in holdings:
        if account and h.account != account:
            continue
        t = _for_holding(trades, h.ticker, h.account, count[h.ticker] > 1)
        held, known = float(h.shares or 0.0), float(t["quantity"].sum()) if len(t) else 0.0
        gap = held - known
        if held <= 0 or abs(gap) <= max(1e-6, TOLERANCE * held):
            continue
        # how far the shares in each snapshot are from the trades recorded up to that day
        off = [(d, _shares_in(det, h.ticker, h.account) - (float(t[t["date"] <= d]["quantity"].sum()) if len(t) else 0.0))
               for d, det in snaps]
        when = None
        seen = next((i for i, (_, x) in enumerate(off) if x / gap >= 0.98), None)
        if seen:
            when = off[seen][0]
        elif seen is None and off:
            when = today                       # not in the last snapshot yet
        if when is None and not len(t) and h.opened_at:
            when = h.opened_at
        price = np.nan
        if gap > 0:
            if not h.avg_price:
                when = None
            else:
                price = float(h.avg_price)
                if len(t) and (t["quantity"] > 0).all() and (t["currency"] == h.currency).all() and t["price"].notna().all():
                    implied = (held * price - float((t["quantity"] * t["price"]).sum())) / gap
                    if 0.5 * price < implied < 2 * price:
                        price = implied
        if when is None:
            ok = False
            continue
        add(when, h.ticker, h.account, gap, price, h.currency)

    held_now = {(h.ticker.upper(), h.account) for h in holdings}
    for (tk, acct), g in trades.groupby(["ticker", trades["account"].fillna("")]) if len(trades) else []:
        acct = acct or None
        if (tk, acct) in held_now or (acct is None and tk in count) or (account and acct != account):
            continue
        left = float(g["quantity"].sum())
        if left <= max(1e-6, TOLERANCE * float(g[g["quantity"] > 0]["quantity"].sum())):
            continue
        shown = [i for i, (_, det) in enumerate(snaps) if _shares_in(det, tk, acct) > 0]
        if shown:                              # otherwise it was sold before the first snapshot: no date to go by
            when = snaps[shown[-1] + 1][0] if shown[-1] + 1 < len(snaps) else today
            add(when, tk, acct, -left, np.nan, g["currency"].iloc[0])
    if new:
        extra = pd.DataFrame(new)
        trades = extra if not len(trades) else pd.concat([trades, extra], ignore_index=True)
        trades = trades.sort_values("date", kind="stable").reset_index(drop=True)
    return trades, said, ok


def held_since(s, account: str | None = None) -> date | None:
    """The earliest day anything in scope is known to have been held, from trades, holdings and snapshots."""
    from invterm.portfolio.service import active_holdings

    held = [h for h in active_holdings(s) if not account or h.account == account]
    days = [h.opened_at for h in held if h.opened_at]
    days += [c.first for c in coverage(s, account) if c.first]
    days += [d for d, det in _snapshot_shares(s) if any(_shares_in(det, h.ticker.upper(), h.account) for h in held)][:1]
    return min(days) if days else None


def closed_positions(s, account: str | None = None, trades: pd.DataFrame | None = None) -> tuple[list[tuple[str, str | None, pd.DataFrame]], list[str]]:
    """Positions with recorded trades that are no longer held: (ticker, account, trades) for each one that was
    sold in full, and a note for any whose trades do not come back to zero."""
    from invterm.portfolio.service import active_holdings

    trades = trades_frame(s) if trades is None else trades
    held = {(h.ticker.upper(), h.account) for h in active_holdings(s)}
    held_tickers = {t for t, _ in held}
    out, notes = [], []
    if not len(trades):
        return out, notes
    for (tk, acct), g in trades.groupby(["ticker", trades["account"].fillna("")]):
        acct = acct or None
        if (tk, acct) in held or (acct is None and tk in held_tickers):
            continue
        if account and acct != account:
            continue
        bought = float(g[g["quantity"] > 0]["quantity"].sum())
        if bought > 0 and abs(float(g["quantity"].sum())) <= max(1e-6, TOLERANCE * bought):
            out.append((tk, acct, g))
        else:
            notes.append(f"{tk}: trades are recorded but it is not among your holdings, so it is left out.")
    return out, notes


def replay(s, ds, v, account: str | None = None, today: date | None = None) -> Replay | None:
    """Day-by-day value and money put in, from the first recorded purchase to today, for the whole portfolio
    or one account. Positions bought and sold again are included, and unrecorded trades are estimated where
    the snapshots can date them (see `fill_gaps`). None when a holding in scope has a gap that cannot be."""
    today = today or date.today()
    cov = coverage(s, account)
    if not cov:
        return None
    trades, estimates, whole = fill_gaps(s, account, today)
    if not whole:
        return None
    h = v.holdings if not account else v.holdings[v.holdings["account"] == account]
    if not len(h):
        return None
    divs = dividends_frame(s)
    counts = v.holdings.groupby("ticker")["account"].nunique().to_dict()
    gone, notes = closed_positions(s, account, trades)
    positions = []
    for _, r in h.iterrows():
        if not r.get("fx_to_base") or r["value_base"] != r["value_base"]:
            return None
        shared = counts.get(r["ticker"], 1) > 1
        positions.append((r["ticker"], r["account"], r["currency"], float(r["value_base"]),
                          _for_holding(trades, r["ticker"], r["account"], shared),
                          _for_holding(divs, r["ticker"], r["account"], shared)))
    for tk, acct, g in gone:
        d = divs[(divs["ticker"] == tk) & (divs["account"].fillna("") == (acct or ""))]
        positions.append((tk, acct, g["currency"].dropna().iloc[0] if g["currency"].notna().any() else None, None, g, d))
    first = min(min(t["date"]) for *_, t, _ in positions if len(t))
    values: dict[str, pd.Series] = {}
    flows: dict[str, pd.Series] = {}
    used, sold = [], []
    for ticker, acct, held_ccy, live, t, dv in positions:
        try:
            df, prov, _ = ds.get_history(ticker, start=first - timedelta(days=10))
        except ProviderError:
            df = None
        df = perf.usable_bars(df)
        if df is None or not len(df):
            if live is None:   # a sold position without prices: leave it out rather than lose the whole replay
                notes.append(f"{ticker}: no price history, so this sold position is left out.")
                continue
            return None
        ccy = (prov.currency if prov else None) or held_ccy
        close = df["close"].copy()
        close.index = pd.to_datetime(close.index)
        close = close[close.index < pd.Timestamp(today)]
        days = close.index.union(pd.DatetimeIndex([pd.Timestamp(d) for d in list(t["date"]) + list(dv["date"])]))
        days = days.union(pd.DatetimeIndex([pd.Timestamp(today)]))
        days = days[days >= pd.Timestamp(first)]
        close = close.reindex(days).ffill().bfill()
        rate, how = _fx(ds, ccy, v.base_currency, days)
        if rate is None:
            return None
        if how:
            notes.append(f"{ticker}: {how}")

        def fx_on(d, cur, paid):
            if paid == paid:
                return float(paid)
            if (cur or ccy) == ccy:
                return float(rate.loc[d])
            other, _ = _fx(ds, cur, v.base_currency, pd.DatetimeIndex([d]))
            return float(other.iloc[0]) if other is not None else float("nan")

        held = pd.Series(0.0, index=days)
        flow = pd.Series(0.0, index=days)
        for x in t.itertuples():
            d = pd.Timestamp(x.date)
            px = x.price if x.price == x.price else float(close.loc[d])
            fx_then = fx_on(d, x.currency, x.paid_fx)
            if fx_then != fx_then:
                return None
            held.loc[held.index >= d] += x.quantity
            money = (x.quantity * px + x.fees) * fx_then  # a fee adds to what a buy cost and trims what a sale paid
            flow.loc[d] += money
            used.append({"date": x.date, "ticker": ticker, "account": acct, "type": x.type,
                         "shares": abs(x.quantity), "price": px, "currency": x.currency or ccy, "in base": money,
                         "estimated": x.source == ESTIMATED})
        for x in dv.itertuples():   # a dividend paid out as cash is money that came back to you
            fx_then = fx_on(pd.Timestamp(x.date), x.currency, x.paid_fx)
            if fx_then == fx_then:
                flow.loc[pd.Timestamp(x.date)] -= x.amount * fx_then
        val = (held.clip(lower=0) * close * rate).where(held.abs() > 1e-9, 0.0)
        if live is not None:
            val.loc[pd.Timestamp(today)] = live  # ends at the live value
        else:
            sold.append(ticker)
        values[ticker] = values[ticker].add(val, fill_value=0) if ticker in values else val
        flows[ticker] = flows[ticker].add(flow, fill_value=0) if ticker in flows else flow
    vals = pd.DataFrame(values).sort_index().ffill().fillna(0.0)
    fl = pd.DataFrame(flows).reindex(vals.index).fillna(0.0)
    return Replay(vals, fl, pd.DataFrame(used).sort_values("date").reset_index(drop=True), first, notes, sold, estimates)


def time_weighted(total: pd.Series, flow: pd.Series) -> pd.Series:
    """Cumulative return by day that ignores the size and timing of money put in: each day's move is measured
    on what was held coming into the day plus what was added during it."""
    level, out, prev = 1.0, [], 0.0
    for v, f in zip(total.to_numpy(), flow.reindex(total.index).fillna(0.0).to_numpy()):
        base = prev + f
        if base > 1e-9:
            level *= v / base
        out.append(level - 1.0)
        prev = v
    return pd.Series(out, index=total.index)


def same_money_in(level: pd.Series, flow: pd.Series, opening: float = 0.0) -> pd.Series:
    """What the same money, added on the same days, would be worth in something else (a benchmark)."""
    level = level.reindex(level.index.union(flow.index)).ffill().bfill().reindex(flow.index)
    units, out = (opening / float(level.iloc[0]) if opening and level.iloc[0] else 0.0), []
    for px, f in zip(level.to_numpy(), flow.to_numpy()):
        if px:
            units += f / px
        out.append(units * px)
    return pd.Series(out, index=flow.index)


# --------------------------------------------------------------------------- a broker statement
@dataclass
class StatementImport:
    account: str
    added: int = 0            # purchases and sales that were new
    updated: int = 0          # ones already typed in, now corrected to the statement's date, price and fee
    already: int = 0          # ones a statement had brought in before
    other: int = 0            # top-ups, withdrawals and dividends stored
    tickers: dict[str, str] = field(default_factory=dict)    # as the statement writes it -> as the app knows it
    notes: list[str] = field(default_factory=list)
    holdings: list[str] = field(default_factory=list)       # what changed in your holdings, in words

    @property
    def text(self) -> str:
        bits = [f"{self.added} new"] + ([f"{self.updated} matched to ones you had typed in"] if self.updated else []) \
            + ([f"{self.already} already there"] if self.already else [])
        out = f"{self.account}: {', '.join(bits)}."
        if self.holdings:
            out += " Holdings now match the statement: " + "; ".join(self.holdings) + "."
        return out


def _resolve(s, ds, ticker: str, ccy: str | None, account: str | None, first: date) -> str:
    """The app's name for a statement ticker: a holding's, one already in the records, else the listing whose
    prices can be found (a London fund is written without ".L" on a Revolut statement)."""
    h = find_holding(s, ticker, account)
    if h is not None:
        return h.ticker.upper()
    known = {x.upper() for x in s.scalars(select(m.Transaction.ticker).where(m.Transaction.ticker.is_not(None)))}
    for k in sorted(known):
        if k.split(".")[0] == ticker and k != ticker:
            return k
    tries = [ticker + ".L", ticker] if (ccy or "").upper() in ("GBP", "GBX") else [ticker]
    for c in tries:
        try:
            df, _, _ = ds.get_history(c, start=first - timedelta(days=10))
        except Exception:  # noqa: BLE001 - any failure just means "not this one"
            continue
        if df is not None and len(df):
            return c
    return tries[0]


def statement_account(s, parse) -> str | None:
    """Which account a statement belongs to, from the holdings its tickers match. None if that is not clear."""
    accounts = set()
    for t in {x.ticker for x in parse.transactions if x.ticker}:
        h = find_holding(s, t)
        if h is not None:
            accounts.add(h.account)
    return accounts.pop() if len(accounts) == 1 else None


def import_statement(s, ds, parse, account: str | None = None, update_holdings: bool = True) -> StatementImport:
    """Add a broker statement's purchases, sales, dividends and cash movements to the records, then set each
    holding the statement covers to what its trades add up to: shares bought less shares sold, at Revolut's
    average (the share-weighted price per share, fee left out; a sale leaves the average alone). A purchase
    already typed in by hand (same shares, within three days) is matched and corrected to the statement, not
    counted twice. With update_holdings=False only the history is added."""
    from invterm.portfolio.accounts import merge_split_holdings, resolve_account
    from invterm.portfolio.service import _tx_key

    merge_split_holdings(s)   # a buy typed under "GIA" must match the statement's "General Investment" trades
    account = resolve_account(s, account) if account else statement_account(s, parse)
    if not account:
        raise ValueError("cannot tell which account this statement is for: choose the account")
    rep = StatementImport(account)
    txs = [x for x in parse.transactions if x.ts is not None]
    firsts: dict[str, date] = {}
    for x in txs:
        if x.ticker:
            firsts[x.ticker] = min(firsts.get(x.ticker, x.ts.date()), x.ts.date())
    ccys = {x.ticker: x.currency for x in txs if x.ticker}
    rep.tickers = {t: _resolve(s, ds, t, ccys.get(t), account, d) for t, d in firsts.items()}
    existing = list(s.scalars(select(m.Transaction)))
    seen = {_tx_key(x.ts, x.ticker, x.type, x.quantity, x.amount) for x in existing}
    for x in sorted(txs, key=lambda x: x.ts):
        ticker = rep.tickers.get(x.ticker) if x.ticker else None
        if x.type in ("BUY", "SELL") and ticker and x.quantity:
            qty = abs(float(x.quantity))
            total = abs(float(x.amount)) if x.amount is not None else qty * float(x.price or 0.0)
            price = float(x.price) if x.price else total / qty
            gross = qty * price
            fee = total - gross if x.type == "BUY" else gross - total
            # A statement prints the price to the penny. A gap no bigger than that rounding is not a fee.
            if abs(total / qty - price) <= 0.0051 or not (0 < fee <= 0.03 * total):
                price, gross, fee = total / qty, total, 0.0
            same = next((e for e in existing if e.ticker and e.ticker.upper() == ticker and e.type == x.type
                         and e.quantity and abs(abs(e.quantity) - qty) <= 1e-6
                         and abs((e.ts.date() - x.ts.date()).days) <= 3 and (not e.account or e.account == account)),
                        None)
            if same is not None and same.source == STATEMENT:
                rep.already += 1
                continue
            row = same if same is not None else m.Transaction(type=x.type, ticker=ticker)
            row.ts, row.quantity, row.price, row.amount = x.ts, qty, price, gross
            row.currency, row.fx_rate, row.fees = x.currency, x.fx_rate, round(fee, 6) or None
            row.account, row.source, row.raw_type = account, STATEMENT, x.raw_type
            if same is None:
                s.add(row)
                existing.append(row)
                rep.added += 1
            else:
                rep.updated += 1
        elif x.type in ("DIVIDEND", "CASH_IN", "CASH_OUT", "FEE") and x.amount is not None:
            key = _tx_key(x.ts, ticker, x.type, x.quantity, x.amount)
            if key in seen:
                continue
            seen.add(key)
            s.add(m.Transaction(ts=x.ts, ticker=ticker, type=x.type, quantity=x.quantity, price=x.price,
                                amount=x.amount, currency=x.currency, fx_rate=x.fx_rate, raw_type=x.raw_type,
                                source=STATEMENT, account=account))
            rep.other += 1
    s.flush()
    for h in s.scalars(select(m.Holding).where(m.Holding.is_active.is_(True), m.Holding.account == account)):
        buys = [e.ts.date() for e in existing if e.type == "BUY" and e.ticker and e.ticker.upper() == h.ticker.upper()
                and (not e.account or e.account == account)]
        if buys:
            h.opened_at = min(buys)
    if update_holdings:
        rep.holdings = sync_holdings(s, account, set(rep.tickers.values()), {t: ccys.get(k) for k, t in rep.tickers.items()})
    gone, notes = closed_positions(s, account)
    rep.notes += notes + [f"{tk}: bought and sold again, kept in your history." for tk, _, _ in gone]
    return rep


def position_from_trades(s, ticker: str, account: str) -> tuple[float, float | None] | None:
    """(shares, Revolut-style average price) from the stored buys and sells of one holding, oldest first.
    The average is the share-weighted price per share without fees; a sale leaves it unchanged. None when no
    trade is stored."""
    tr = trades_frame(s)
    if tr.empty:
        return None
    tr = tr[(tr["ticker"] == ticker.upper()) & (tr["account"].isna() | (tr["account"] == account))]
    if tr.empty:
        return None
    shares, cost = 0.0, 0.0
    for r in tr.sort_values("date", kind="stable").itertuples():
        q = float(r.quantity)
        if q > 0:
            shares, cost = shares + q, cost + q * float(r.price or 0.0)
        else:
            avg = cost / shares if shares else 0.0
            shares = max(0.0, shares + q)
            cost = avg * shares
    if shares <= 1e-9:
        return 0.0, None
    return shares, cost / shares


def sync_holdings(s, account: str, tickers: set[str], ccys: dict[str, str | None]) -> list[str]:
    """Set each listed holding in `account` to what its stored trades add up to. Returns the changes in words."""
    from invterm.portfolio.service import add_or_update_holding, close_holding

    said = []
    for tk in sorted(tickers):
        pos = position_from_trades(s, tk, account)
        if pos is None:
            continue
        shares, avg = pos
        h = s.scalars(select(m.Holding).where(m.Holding.ticker == tk, m.Holding.account == account,
                                              m.Holding.is_active.is_(True))).first()
        if shares <= 1e-9:
            if h is not None:
                close_holding(s, tk, account)
                said.append(f"{tk} sold, taken off your holdings")
            continue
        if h is not None and abs(h.shares - shares) < 1e-8 and h.avg_price is not None and avg is not None \
                and abs(h.avg_price - avg) < 0.005:
            continue
        before = f"{h.shares:.8f} @ {h.avg_price:,.2f}" if h is not None and h.avg_price else \
            (f"{h.shares:.8f}" if h is not None else "not held")
        ccy = (h.currency if h is not None else None) or ccys.get(tk) or "GBP"
        keep = dict(name=h.name, opened_at=h.opened_at) if h is not None else {}
        add_or_update_holding(s, tk, shares, ccy, avg, account=account, **keep)
        said.append(f"{tk} {before} -> {shares:.8f} @ {avg:,.2f} {ccy}")
    s.flush()
    return said


def realised_from_sales(s, fx, base: str = "GBP", skip: list[tuple[str, date, float]] | None = None,
                        issues: list[str] | None = None) -> tuple[float, int]:
    """Profit or loss on the sales in your records (statement imports and typed-in sells), in pounds:
    (sale price - average price at the time) x shares - the sale's fee, average worked out Revolut style.
    Converted at the rate Revolut used that day where the statement gives it, else today's rate. `skip` lists
    (ticker, exit date, shares) already counted in the Trade Journal, so a sale is never counted twice.
    Returns (total, number of sales counted)."""
    tr = trades_frame(s)
    if tr.empty or not (tr["quantity"] < 0).any():
        return 0.0, 0
    skip = list(skip or [])
    total, n = 0.0, 0
    for (tk, acct), g in tr.groupby(["ticker", tr["account"].fillna("")], sort=False):
        shares, cost = 0.0, 0.0
        for r in g.sort_values(["date", "id"], kind="stable").itertuples():
            q, px = float(r.quantity), float(r.price) if r.price == r.price else 0.0
            if q > 0:
                shares, cost = shares + q, cost + q * px
                continue
            sold = min(-q, shares) if shares > 0 else -q
            avg = cost / shares if shares > 0 else None
            shares = max(0.0, shares + q)
            cost = (avg or 0.0) * shares
            hit = next((x for x in skip if x[0].upper() == tk and abs((x[1] - r.date).days) <= 3
                        and abs(x[2] - sold) <= 1e-6), None)
            if hit is not None:
                skip.remove(hit)
                continue
            if avg is None:
                if issues is not None:
                    issues.append(f"Realised P/L leaves out the {tk} sale on {r.date:%d %b %Y}: no purchase recorded")
                continue
            pl = (px - avg) * sold - float(r.fees or 0.0)
            ccy = r.currency or base
            rate = 1.0 if ccy == base else (r.paid_fx if r.paid_fx == r.paid_fx else fx(ccy))
            if not rate:
                if issues is not None:
                    issues.append(f"Realised P/L leaves out the {tk} sale ({ccy}): no exchange rate")
                continue
            total += pl * rate
            n += 1
    return total, n
