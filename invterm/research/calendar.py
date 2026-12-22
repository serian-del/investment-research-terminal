"""Earnings and dividend calendar for what you own (and, optionally, what you watch).

For each security: the next earnings report (date, whether the company has confirmed it, what analysts
expect), the dividend dates (ex-dividend and payment) and the cash that dividend is worth on the shares
that qualify. Funds that reinvest their income ("accumulating") are listed as such, because no cash
arrives and there is no date to wait for. Free Yahoo data, cached for an hour; your own events and the
ISA year end are added from the database.
"""
from __future__ import annotations

import calendar as _cal
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from invterm.terminal.security import _offline, _safe, _t, ttl_cache

US_WITHHOLDING = 0.15   # US tax on dividends paid to a UK investor with a W-8BEN on file (treaty rate)
MAX_WATCH = 40           # watchlist names looked up when the page asks for them
KIND_ORDER = {"earnings": 0, "ex-dividend": 1, "dividend paid": 2, "deadline": 3, "event": 4}


@dataclass
class CalEvent:
    date: date
    ticker: str | None
    kind: str                 # earnings | ex-dividend | dividend paid | deadline | event
    title: str
    detail: str = ""
    confirmed: bool = True    # False: estimated from the past pattern or flagged as an estimate by the source
    cash_base: float | None = None   # expected cash on your shares, in base currency, before tax
    held: bool = True
    source: str = "yahoo"


def _d(v) -> date | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        if isinstance(v, (int, float)) and v == v and v > 0:
            return datetime.fromtimestamp(float(v), tz=timezone.utc).date()
        return pd.Timestamp(v).date()
    except (ValueError, TypeError, OverflowError):
        return None


def is_accumulating(name: str | None) -> bool:
    return bool(name and re.search(r"\bACC(UMULATING|UMULATION)?\b", name, re.I))


@ttl_cache(3600)
def security_calendar(symbol: str) -> dict:
    """Raw calendar facts for one security: {earnings: [...], ex_div, pay, per_share, currency, history, ...}."""
    if _offline():
        base = date.today()
        seed = sum(map(ord, symbol))
        return {"earnings": [base + timedelta(days=10 + seed % 60)], "earnings_estimate": False,
                "eps_avg": 1.0 + seed % 5 / 10, "eps_low": 0.9, "eps_high": 1.6, "revenue_avg": 1.2e9,
                "ex_div": base + timedelta(days=5 + seed % 40), "pay": base + timedelta(days=20 + seed % 40),
                "per_share": 0.25, "annual_rate": 1.0, "currency": "USD",
                "history": [(base - timedelta(days=90 * i), 0.25) for i in range(1, 5)], "name": symbol}
    t = _t(symbol)
    cal = _safe(lambda: t.calendar, {}) or {}
    info = _safe(lambda: t.info, {}) or {}
    div = _safe(lambda: t.dividends, pd.Series(dtype=float))
    hist = []
    if div is not None and len(div):
        hist = [(ts.date(), float(v)) for ts, v in div.tail(12).items() if v and v == v]
    from invterm.terminal.security import _pence

    scale = _pence(symbol)  # London dividends are quoted in pence
    hist = [(d, v / scale) for d, v in hist]
    earnings = [x for x in (_d(e) for e in (cal.get("Earnings Date") or [])) if x]
    per_share = _safe(lambda: float(info.get("lastDividendValue")), None)
    ex_div = _d(cal.get("Ex-Dividend Date")) or _d(info.get("exDividendDate"))
    if hist and ex_div and abs((hist[-1][0] - ex_div).days) <= 5:
        per_share = hist[-1][1]  # the declared amount for this ex-date, already in major units
    elif per_share is not None:
        per_share = per_share / scale
    ccy = info.get("currency") or _safe(lambda: t.fast_info.currency, None)
    return {"earnings": earnings, "earnings_estimate": bool(info.get("isEarningsDateEstimate")),
            "eps_avg": cal.get("Earnings Average"), "eps_low": cal.get("Earnings Low"),
            "eps_high": cal.get("Earnings High"), "revenue_avg": cal.get("Revenue Average"),
            "ex_div": ex_div, "pay": _d(cal.get("Dividend Date")) or _d(info.get("dividendDate")),
            "per_share": per_share, "annual_rate": _safe(lambda: float(info.get("dividendRate")), None),
            "currency": "GBP" if ccy == "GBp" else ccy, "history": hist,
            "name": info.get("longName") or info.get("shortName")}


def _typical_gap(history: list[tuple[date, float]]) -> int | None:
    """Days between payouts, from the last few: about 91 (quarterly), 182 or 365."""
    if len(history) < 3:
        return None
    last = history[-5:]
    gaps = sorted((b[0] - a[0]).days for a, b in zip(last, last[1:]))
    g = gaps[len(gaps) // 2]
    return g if 20 <= g <= 400 else None


def eligible_shares(shares: float, ex_div: date | None, trades: list[tuple[date, str, float]] | None) -> float:
    """Shares that earn a dividend: those held BEFORE the ex-dividend date. `trades` are (date, BUY|SELL, qty)."""
    if ex_div is None or not trades:
        return shares
    out = shares
    for d, kind, qty in trades:
        if d >= ex_div:
            out += -qty if kind == "BUY" else qty
    return max(out, 0.0)


def events_for(symbol: str, facts: dict, shares: float | None = None, fx_to_base: float | None = None,
               trades: list[tuple[date, str, float]] | None = None, today: date | None = None,
               horizon_days: int = 370, held: bool = True) -> list[CalEvent]:
    """Turn one security's facts into dated events between a week ago and the horizon."""
    today = today or date.today()
    lo, hi = today - timedelta(days=7), today + timedelta(days=horizon_days)
    out: list[CalEvent] = []
    ccy = facts.get("currency") or ""

    def cash(per_share: float | None, ex: date | None) -> float | None:
        if not (held and shares and per_share and fx_to_base):
            return None
        return eligible_shares(shares, ex, trades) * per_share * fx_to_base

    for e in facts.get("earnings") or []:
        if lo <= e <= hi:
            bits = []
            if facts.get("eps_avg") is not None:
                rng = (f" (range {facts['eps_low']:.2f} to {facts['eps_high']:.2f})"
                       if facts.get("eps_low") is not None and facts.get("eps_high") is not None else "")
                bits.append(f"analysts expect earnings of {facts['eps_avg']:.2f} per share{rng}")
            if facts.get("revenue_avg"):
                bits.append(f"revenue about {facts['revenue_avg'] / 1e9:,.1f}bn {ccy}".strip())
            est = bool(facts.get("earnings_estimate"))
            out.append(CalEvent(e, symbol, "earnings", f"{symbol} earnings report",
                                ("Date not yet confirmed by the company. " if est else "")
                                + (("; ".join(bits)[:1].upper() + "; ".join(bits)[1:] + ".") if bits else ""),
                                not est, held=held))
    ex, pay, per = facts.get("ex_div"), facts.get("pay"), facts.get("per_share")
    amount = f"{per:.4g} {ccy} per share".strip() if per else "amount not announced"
    if ex and lo <= ex <= hi:
        out.append(CalEvent(ex, symbol, "ex-dividend", f"{symbol} goes ex-dividend",
                            f"{amount}. Shares bought on or after this date do not get this payment.", True,
                            cash(per, ex), held))
    if pay and lo <= pay <= hi:
        out.append(CalEvent(pay, symbol, "dividend paid", f"{symbol} dividend paid", f"{amount}.", True,
                            cash(per, ex), held))
    # later payouts in the year: projected from the past pattern, and labelled as estimates
    hist = facts.get("history") or []
    gap = _typical_gap(hist)
    last_ex = max([d for d in [ex, hist[-1][0] if hist else None] if d], default=None)
    if gap and last_ex and per:
        nxt = last_ex + timedelta(days=gap)
        while nxt <= hi:
            if nxt > today and not (ex and abs((nxt - ex).days) < gap // 2):
                out.append(CalEvent(nxt, symbol, "ex-dividend", f"{symbol} ex-dividend (estimate)",
                                    f"Estimated from the past pattern (about every {gap} days, last {amount}). "
                                    "Not announced yet.", False, cash(per, None), held))
            nxt += timedelta(days=gap)
    return out


def _prefetch(symbols: list[str]) -> None:
    """Fill the cache for several securities at once (each is two or three slow Yahoo calls)."""
    from concurrent.futures import ThreadPoolExecutor

    symbols = list(dict.fromkeys(symbols))
    if len(symbols) > 1 and not _offline():
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda t: _safe(lambda: security_calendar(t)), symbols))


def isa_events(today: date | None = None) -> list[CalEvent]:
    today = today or date.today()
    end = date(today.year, 4, 5) if today <= date(today.year, 4, 5) else date(today.year + 1, 4, 5)
    return [CalEvent(end, None, "deadline", "ISA tax year ends",
                     "Last day to use this year's ISA allowance. Unused allowance is lost.", True, source="rule"),
            CalEvent(end + timedelta(days=1), None, "deadline", "New ISA allowance starts",
                     "A fresh ISA allowance is available from today.", True, source="rule")]


def build_calendar(s, ds, valuation, include_watchlists: bool = False, horizon_days: int = 370,
                   today: date | None = None) -> tuple[list[CalEvent], pd.DataFrame, list[str]]:
    """(events sorted by date, income table per holding, notes)."""
    from sqlalchemy import select

    from invterm.db import models as m
    from invterm.providers.markets import is_fund

    today = today or date.today()
    events: list[CalEvent] = []
    notes: list[str] = []
    income = []
    h = valuation.holdings
    held = h.groupby("ticker").agg(shares=("shares", "sum"), name=("name", "first"), fx=("fx_to_base", "first"),
                                   value=("value_base", "sum")).reset_index() if h is not None and len(h) else None
    trades: dict[str, list] = {}
    for t in s.scalars(select(m.Transaction).where(m.Transaction.type.in_(("BUY", "SELL")))):
        if t.ticker and t.quantity:
            trades.setdefault(t.ticker.upper(), []).append((t.ts.date(), t.type, float(t.quantity)))
    rows = held.to_dict("records") if held is not None else []
    own = {r["ticker"].upper() for r in rows}
    watch = []
    if include_watchlists:
        watch = [t.upper() for t in dict.fromkeys(s.scalars(select(m.WatchlistItem.ticker)))
                 if t and t.upper() not in own][:MAX_WATCH]
    _prefetch([r["ticker"] for r in rows] + watch)
    for r in rows:
        sym = r["ticker"]
        facts = security_calendar(sym)
        name = r.get("name") if isinstance(r.get("name"), str) else facts.get("name")
        fx = r.get("fx") if r.get("fx") == r.get("fx") else None
        evs = events_for(sym, facts, float(r["shares"]), fx, trades.get(sym.upper()), today, horizon_days)
        events += evs
        per, rate = facts.get("per_share"), facts.get("annual_rate")
        # a fund with no payout on record reinvests its income, whatever its name says
        acc = (is_accumulating(name) or is_accumulating(facts.get("name"))
               or (is_fund(name or facts.get("name")) and not facts.get("history") and not rate and not per))
        gap = _typical_gap(facts.get("history") or [])
        if rate is None and per and gap:
            rate = per * round(365 / gap)
        year_cash = float(r["shares"]) * rate * fx if (rate and fx and not acc) else None
        us = (facts.get("currency") == "USD") and "." not in sym
        income.append({
            "ticker": sym, "name": name,
            "pays": "reinvested inside the fund (accumulating)" if acc else
                    ("no dividend" if not rate and not per else
                     {91: "quarterly", 182: "twice a year", 365: "yearly"}.get(
                         min((91, 182, 365), key=lambda g: abs(g - (gap or 91))), "regularly")),
            "per share (year)": rate if not acc else None, "currency": facts.get("currency"),
            "your shares": float(r["shares"]), "cash per year": year_cash,
            "after US tax": year_cash * (1 - US_WITHHOLDING) if year_cash and us else year_cash,
            "yield %": (year_cash / r["value"] * 100) if year_cash and r.get("value") else None,
            "next ex-dividend": next((e.date for e in evs if e.kind == "ex-dividend" and e.date >= today), None),
        })
    for sym in watch:
        events += events_for(sym, security_calendar(sym), today=today, horizon_days=horizon_days, held=False)
    for c in s.scalars(select(m.Catalyst).where(m.Catalyst.source == "user", m.Catalyst.event_date >= today - timedelta(days=7))):
        events.append(CalEvent(c.event_date, c.ticker, "event", c.description[:80], c.description, True,
                               source="you"))
    events += isa_events(today)
    recent = [e for e in events if e.kind == "ex-dividend" and e.confirmed and e.held and e.cash_base
              and (today - e.date).days <= 45 and not trades.get((e.ticker or "").upper())]
    if recent:
        notes.append("Dividend cash counts every share you hold, because no buys are recorded for "
                     + ", ".join(sorted({e.ticker for e in recent})) + ". Shares bought on or after the "
                     "ex-dividend date do not get that payment: record the buy (`invterm buy`) and the figure corrects itself.")
    if any(e.cash_base for e in events):
        notes.append("Dividend cash is before tax. US shares usually have 15% US tax withheld before the cash "
                     "arrives; inside an ISA there is no further UK tax.")
    notes.append("Earnings dates come from Yahoo and can move: confirm on the company's investor page before "
                 "relying on one.")
    events.sort(key=lambda e: (e.date, KIND_ORDER.get(e.kind, 9), e.ticker or ""))
    return events, pd.DataFrame(income), notes


@ttl_cache(3600)
def past_earnings(symbol: str, limit: int = 4) -> list[dict]:
    """The last few earnings reports, newest first: [{date, reported, expected, surprise_pct}]."""
    if _offline():
        return []
    df = _safe(lambda: _t(symbol).earnings_dates, None)
    if df is None or not len(df):
        return []
    today = date.today()
    out = []
    for ts, r in df.sort_index(ascending=False).iterrows():
        d = _d(ts)
        rep = r.get("Reported EPS")
        if d is None or d > today or rep is None or rep != rep:
            continue
        exp, sur = r.get("EPS Estimate"), r.get("Surprise(%)")
        out.append({"date": d, "reported": float(rep), "expected": float(exp) if exp == exp and exp is not None else None,
                    "surprise_pct": float(sur) if sur == sur and sur is not None else None})
        if len(out) >= limit:
            break
    return out


def key_dates(symbol: str, s=None, today: date | None = None, horizon_days: int = 370) -> dict:
    """The dated events of ONE security, for its own page: {"upcoming": [CalEvent], "past": [dict], "note": str}.
    Works for anything, held or not: earnings (with what analysts expect), dividend dates, the dates you added
    for it yourself, and the last few reports with how they landed against expectations."""
    symbol = symbol.upper()
    today = today or date.today()
    facts = _safe(lambda: security_calendar(symbol), {}) or {}
    events = [e for e in events_for(symbol, facts, today=today, horizon_days=horizon_days) if e.date >= today]
    if s is not None:
        from sqlalchemy import select

        from invterm.db import models as m

        have = {(e.date, e.kind) for e in events}
        for c in s.scalars(select(m.Catalyst).where(m.Catalyst.ticker == symbol, m.Catalyst.event_date >= today)):
            mine = c.source == "user"
            kind = "event" if mine else (c.kind if c.kind in KIND_ORDER else "event")
            near = any(k == kind and abs((d - c.event_date).days) <= 3 for d, k in have)
            if mine or not near:  # a stored copy of a date Yahoo already gave is not listed twice
                events.append(CalEvent(c.event_date, symbol, kind, (c.description or c.kind)[:80],
                                       c.description or "", True, source="you" if mine else (c.source or "")))
    events.sort(key=lambda e: (e.date, KIND_ORDER.get(e.kind, 9)))
    name = facts.get("name")
    note = ""
    if not events:
        from invterm.providers.markets import is_fund

        note = ("A fund has no earnings report, and this one has no payout date on record (accumulating funds "
                "reinvest their income)." if is_fund(name) or is_accumulating(name)
                else "No dates announced for this one yet.")
    return {"upcoming": events, "past": past_earnings(symbol), "note": note}


def events_frame(events: list[CalEvent], today: date | None = None) -> pd.DataFrame:
    today = today or date.today()
    df = pd.DataFrame([asdict(e) for e in events])
    if len(df):
        df["in_days"] = df["date"].map(lambda d: (d - today).days)
    return df


def month_grid(events: list[CalEvent], year: int, month: int) -> list[list[tuple[date | None, list[CalEvent]]]]:
    """Weeks (Monday first) of (day or None, events that day) for one month."""
    by_day: dict[date, list[CalEvent]] = {}
    for e in events:
        by_day.setdefault(e.date, []).append(e)
    weeks = []
    for week in _cal.Calendar(firstweekday=0).monthdatescalendar(year, month):
        weeks.append([(d if d.month == month else None, by_day.get(d, []) if d.month == month else []) for d in week])
    return weeks


def upcoming_alerts(events: list[CalEvent], today: date | None = None, base: str = "GBP"
                    ) -> list[tuple[str, str | None, str, str, str]]:
    """(kind, ticker, severity, message, once-only key) for events that need a nudge: an ex-dividend date
    in the next three days, and a dividend arriving today. Your own cash figure goes last, in brackets,
    so the phone push (which leaves amounts out) can drop it."""
    today = today or date.today()
    sym = {"GBP": "£", "USD": "$", "EUR": "€"}.get(base, "")
    out = []
    for e in events:
        if not e.held or not e.confirmed:
            continue
        days = (e.date - today).days
        cash = f" (About {sym}{e.cash_base:,.2f} before tax on your shares.)" if e.cash_base else ""
        if e.kind == "ex-dividend" and 0 <= days <= 3:
            when = "today" if days == 0 else f"in {days} day{'s' if days > 1 else ''}"
            out.append(("ex_dividend", e.ticker, "info",
                        f"{e.ticker} goes ex-dividend {when}, {e.date:%a %d %b}: {e.detail}{cash}",
                        f"exdiv|{e.ticker}|{e.date.isoformat()}"))
        elif e.kind == "dividend paid" and days == 0:
            out.append(("dividend_paid", e.ticker, "info", f"{e.ticker} pays its dividend today.{cash}",
                        f"divpaid|{e.ticker}|{e.date.isoformat()}"))
    return out
