"""Watchers for the single shares you hold: insider buying and selling, analyst target changes, and
dividend dates that are about to arrive.

Each watcher remembers what it has already seen (in the settings table), so an alert is raised once.
The first run for a share only takes a baseline and says so in one summary, instead of dumping months
of history. Data is free (Yahoo: SEC Form 4 filings and broker notes as it republishes them).
"""
from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta, timezone

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.db import models as m
from invterm.db.session import get_setting, set_setting

NEW_WITHIN_DAYS = 21          # a row older than this is history, not news (the source's window can slide)
BIG_SALES_USD = 50_000_000    # combined new sales above this are flagged as a warning, not just information
TARGET_MOVE_PCT = 3.0         # change in the average analyst target that is worth an alert by itself
MIN_GAP_MINUTES = 120         # the half-hourly job looks at most this often
KEEP_KEYS = 400


# --------------------------------------------------------------------------- shared
def single_stocks(s: Session) -> list[str]:
    from invterm.portfolio.service import active_holdings
    from invterm.providers.markets import is_fund

    return list(dict.fromkeys(h.ticker.upper() for h in active_holdings(s) if not is_fund(h.name)))


def raise_alerts(s: Session, items: list[dict], now: datetime | None = None) -> list[m.AlertEvent]:
    """Store alerts that have not been raised before. item: kind, ticker, severity, message, key."""
    now = now or datetime.now(timezone.utc)
    new = []
    for it in items:
        key = it["key"][:128]
        if s.scalars(select(m.AlertEvent).where(m.AlertEvent.dedupe_key == key)).first():
            continue
        ev = m.AlertEvent(ticker=it.get("ticker"), kind=it["kind"], severity=it.get("severity", "info"),
                          message=it["message"], dedupe_key=key, created_at=now)
        s.add(ev)
        new.append(ev)
    s.flush()
    return new


def _digest(parts) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:16]


def _money(v: float | None) -> str:
    if v is None or v != v or not v:
        return "undisclosed value"
    v = abs(float(v))
    return f"${v / 1e9:,.2f}bn" if v >= 1e9 else (f"${v / 1e6:,.1f}m" if v >= 1e6 else f"${v:,.0f}")


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def _day(v) -> date | None:
    try:
        return pd.Timestamp(v).date()
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- insiders
def classify_insider(text: str | None, transaction: str | None = None) -> str:
    """sale | purchase | award | exercise | gift | other, from the filing's description."""
    t = f"{text or ''} {transaction or ''}".lower()
    if "sale" in t or "sold" in t:
        return "sale"
    if "purchase" in t or "bought" in t or " buy" in t:
        return "purchase"
    if "award" in t or "grant" in t:
        return "award"
    if "exercise" in t or "conversion" in t:
        return "exercise"
    if "gift" in t:
        return "gift"
    return "other"


def insider_rows(df: pd.DataFrame | None) -> list[dict]:
    """Normalise Yahoo's insider table: [{key, date, who, role, kind, shares, value}], newest first."""
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return []
    out = []
    for _, r in df.iterrows():
        d = _day(r.get("Start Date"))
        who = str(r.get("Insider") or "").strip().title() or "An insider"
        kind = classify_insider(r.get("Text"), r.get("Transaction"))
        shares, value = _num(r.get("Shares")), _num(r.get("Value"))
        out.append({"key": _digest((d, who.upper(), kind, shares, value)), "date": d, "who": who,
                    "role": str(r.get("Position") or "").strip(), "kind": kind, "shares": shares, "value": value})
    return sorted(out, key=lambda x: x["date"] or date.min, reverse=True)


def _people(rows: list[dict], limit: int = 3) -> str:
    by: dict[str, float] = {}
    for r in rows:
        by[r["who"]] = by.get(r["who"], 0.0) + (r["value"] or 0.0)
    top = sorted(by.items(), key=lambda kv: -kv[1])[:limit]
    more = len(by) - len(top)
    return ", ".join(f"{w} {_money(v)}" for w, v in top) + (f" and {more} more" if more > 0 else "")


def insider_message(ticker: str, rows: list[dict]) -> tuple[str, str] | None:
    """(severity, message) for a batch of new insider trades, or None when there is nothing worth saying."""
    buys = [r for r in rows if r["kind"] == "purchase"]
    sales = [r for r in rows if r["kind"] == "sale"]
    if not buys and not sales:
        return None
    parts = []
    if buys:
        parts.append(f"{len(buys)} insider purchase{'s' if len(buys) > 1 else ''} worth "
                     f"{_money(sum(r['value'] or 0 for r in buys))} ({_people(buys)})")
    sold = sum(r["value"] or 0 for r in sales)
    if sales:
        parts.append(f"{len(sales)} insider sale{'s' if len(sales) > 1 else ''} worth {_money(sold)} ({_people(sales)})")
    context = ("Insiders rarely buy on the open market, so a purchase is worth a look." if buys else
               "Sales are often pre-arranged plans and say little by themselves; a sudden jump in size is the thing to notice.")
    severity = "warning" if buys or sold >= BIG_SALES_USD else "info"
    return severity, f"{ticker} insiders: " + "; ".join(parts) + f". {context}"


def check_insiders(s: Session, tickers: list[str] | None = None, fetch=None, today: date | None = None) -> list[dict]:
    """Alert items for insider trades not seen before. `fetch(ticker)` returns Yahoo's insider table."""
    if fetch is None:
        from invterm.terminal.security import holders

        def fetch(t):
            return (holders(t) or {}).get("insiders")
    today = today or date.today()
    seen_all = dict(get_setting(s, "insider_seen", {}) or {})
    items = []
    for t in tickers if tickers is not None else single_stocks(s):
        try:
            rows = insider_rows(fetch(t))
        except Exception:  # noqa: BLE001 - one share failing must not stop the others
            continue
        if not rows:
            continue
        first_time = t not in seen_all
        seen = set(seen_all.get(t, []))
        fresh = [r for r in rows if r["key"] not in seen]
        seen_all[t] = [r["key"] for r in rows][:KEEP_KEYS] + [k for k in seen_all.get(t, []) if k not in
                                                              {r["key"] for r in rows}][:KEEP_KEYS // 2]
        if first_time:
            cut = today - timedelta(days=183)
            recent = [r for r in rows if r["date"] and r["date"] >= cut]
            buys = [r for r in recent if r["kind"] == "purchase"]
            sales = [r for r in recent if r["kind"] == "sale"]
            items.append({"kind": "insider", "ticker": t, "severity": "info", "key": f"insider|{t}|baseline",
                          "message": f"{t} insiders, last 6 months: {len(sales)} sales worth "
                                     f"{_money(sum(r['value'] or 0 for r in sales))}, {len(buys)} open-market "
                                     f"purchase{'' if len(buys) == 1 else 's'}"
                                     + (f" worth {_money(sum(r['value'] or 0 for r in buys))}" if buys else "")
                                     + ". Now watching: you will be told about new ones."})
            continue
        fresh = [r for r in fresh if r["date"] is None or r["date"] >= today - timedelta(days=NEW_WITHIN_DAYS)]
        msg = insider_message(t, fresh)
        if msg:
            items.append({"kind": "insider", "ticker": t, "severity": msg[0], "message": msg[1],
                          "key": f"insider|{t}|{_digest(sorted(r['key'] for r in fresh))}"})
    set_setting(s, "insider_seen", seen_all)
    return items


# --------------------------------------------------------------------------- analysts
def analyst_rows(df: pd.DataFrame | None) -> list[dict]:
    """Normalise Yahoo's upgrades/downgrades table: [{key, date, firm, action, to, frm, target, prior}]."""
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return []
    if "GradeDate" not in df.columns:
        df = df.reset_index()
    out = []
    for _, r in df.iterrows():
        d = _day(r.get("GradeDate"))
        firm = str(r.get("Firm") or "").strip()
        if not firm:
            continue
        tgt, prior = _num(r.get("currentPriceTarget")), _num(r.get("priorPriceTarget"))
        row = {"date": d, "firm": firm, "action": str(r.get("Action") or "").lower(),
               "to": str(r.get("ToGrade") or "").strip(), "frm": str(r.get("FromGrade") or "").strip(),
               "target": tgt if tgt else None, "prior": prior if prior else None,
               "target_action": str(r.get("priceTargetAction") or "").lower()}
        row["key"] = _digest((d, firm.upper(), row["to"], row["target"]))
        out.append(row)
    return sorted(out, key=lambda x: x["date"] or date.min, reverse=True)


def describe_analyst(r: dict) -> tuple[str, bool]:
    """(sentence fragment, is it a rating change)."""
    firm, to, frm = r["firm"], r["to"], r["frm"]
    rating_change = r["action"] in ("up", "down") and bool(to) and to != frm
    bits = []
    if r["action"] == "init":
        bits.append(f"started coverage at {to or 'no rating'}")
    elif rating_change:
        bits.append(f"{'upgraded' if r['action'] == 'up' else 'downgraded'} from {frm or 'n/a'} to {to}")
    if r["target"]:
        if r["prior"] and abs(r["target"] - r["prior"]) > 1e-9:
            bits.append(f"{'raised' if r['target'] > r['prior'] else 'cut'} its target from ${r['prior']:,.0f} to "
                        f"${r['target']:,.0f}")
        elif not r["prior"]:
            bits.append(f"set a target of ${r['target']:,.0f}")
        elif not bits:
            bits.append(f"kept its target at ${r['target']:,.0f}")
    if not bits:
        bits.append(f"repeated its {to or 'rating'}")
    tail = f" ({to})" if to and not rating_change and r["action"] != "init" else ""
    return f"{firm} " + " and ".join(bits) + tail, rating_change


def check_analysts(s: Session, tickers: list[str] | None = None, fetch=None, price_of=None,
                   today: date | None = None) -> list[dict]:
    """Alert items for analyst rating and target changes. `fetch(ticker)` returns {"targets", "changes"}."""
    if fetch is None:
        from invterm.terminal.security import analysts as fetch
    today = today or date.today()
    state_all = dict(get_setting(s, "analyst_state", {}) or {})
    items = []
    for t in tickers if tickers is not None else single_stocks(s):
        try:
            a = fetch(t) or {}
        except Exception:  # noqa: BLE001
            continue
        targets = a.get("targets") or {}
        mean, low, high = _num(targets.get("mean")), _num(targets.get("low")), _num(targets.get("high"))
        rows = analyst_rows(a.get("changes"))
        if mean is None and not rows:
            continue
        st = state_all.get(t)
        keys = [r["key"] for r in rows]
        if st is None:
            price = _num(targets.get("current")) or (price_of(t) if price_of else None)
            gap = f", {(mean / price - 1) * 100:+.0f}% from the price of ${price:,.2f}" if mean and price else ""
            if mean:
                items.append({"kind": "analyst", "ticker": t, "severity": "info", "key": f"analyst|{t}|baseline",
                              "message": f"{t} analysts: average target ${mean:,.0f}{gap}"
                                         + (f" (lowest ${low:,.0f}, highest ${high:,.0f})" if low and high else "")
                                         + ". Now watching: you will be told when ratings or targets change."})
            state_all[t] = {"mean": mean, "seen": keys[:KEEP_KEYS], "at": today.isoformat()}
            continue
        seen = set(st.get("seen", []))
        fresh = [r for r in rows if r["key"] not in seen
                 and (r["date"] is None or r["date"] >= today - timedelta(days=NEW_WITHIN_DAYS))]
        was = _num(st.get("mean"))
        moved = (mean / was - 1) * 100 if mean and was else 0.0
        notes, rating = [], False
        for r in fresh[:5]:
            text, is_rating = describe_analyst(r)
            notes.append(text)
            rating = rating or is_rating
        if len(fresh) > 5:
            notes.append(f"{len(fresh) - 5} more")
        if notes or abs(moved) >= TARGET_MOVE_PCT:
            avg = ""
            if mean:
                avg = (f" Average target now ${mean:,.0f}" + (f" (was ${was:,.0f}, {moved:+.1f}%)."
                                                             if was and abs(moved) >= 0.5 else "."))
            head = "; ".join(notes) + "." if notes else f"the average target moved {moved:+.1f}%."
            items.append({"kind": "analyst", "ticker": t,
                          "severity": "warning" if rating or abs(moved) >= TARGET_MOVE_PCT else "info",
                          "message": f"{t} analysts: {head}{avg}",
                          "key": f"analyst|{t}|{_digest(sorted(r['key'] for r in fresh) + [round(mean or 0)])}"})
            st["mean"] = mean if mean else was
        st["seen"] = (keys + [k for k in st.get("seen", []) if k not in set(keys)])[:KEEP_KEYS]
        st["at"] = today.isoformat()
        state_all[t] = st
    set_setting(s, "analyst_state", state_all)
    return items


# --------------------------------------------------------------------------- dividends
def check_dividends(s: Session, ds, today: date | None = None) -> list[dict]:
    """An ex-dividend date within three days, or a dividend arriving today, for what you hold."""
    from invterm.portfolio.valuation import value_portfolio
    from invterm.research import calendar as cal

    today = today or date.today()
    v = value_portfolio(s, ds)
    if v.holdings is None or v.holdings.empty:
        return []
    events, _, _ = cal.build_calendar(s, ds, v, today=today, horizon_days=10)
    return [{"kind": kind, "ticker": t, "severity": sev, "message": msg, "key": key}
            for kind, t, sev, msg, key in cal.upcoming_alerts(events, today, v.base_currency)]


# --------------------------------------------------------------------------- run
def due(s: Session, minutes: int = MIN_GAP_MINUTES, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    last = get_setting(s, "watchers_last_run")
    try:
        return last is None or now - datetime.fromisoformat(last) >= timedelta(minutes=minutes)
    except (TypeError, ValueError):
        return True


def run_watchers(s: Session, ds, push: bool = True, only_if_due: bool = False) -> str:
    """Check insiders, analysts and dividend dates; store what is new and push it."""
    now = datetime.now(timezone.utc)
    if only_if_due and not due(s, now=now):
        return "checked recently"
    items, errors = [], []
    for name, fn in (("insiders", lambda: check_insiders(s)), ("analysts", lambda: check_analysts(s)),
                     ("dividends", lambda: check_dividends(s, ds))):
        try:
            items += fn()
        except Exception as exc:  # noqa: BLE001 - one watcher failing must not stop the others
            errors.append(f"{name}: {type(exc).__name__}: {str(exc)[:80]}")
    new = raise_alerts(s, items, now)
    set_setting(s, "watchers_last_run", now.isoformat())
    pushed = "nothing new"
    if new and push:
        from invterm.terminal.intraday import push_new

        pushed = push_new(s, new)
    return f"{len(new)} new alert(s); push: {pushed}" + (f"; errors: {'; '.join(errors)}" if errors else "")
