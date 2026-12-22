"""Intraday watcher: runs every 30 minutes on weekdays (when the scheduler is installed) and pushes anything
that matters right away instead of waiting for the evening job.

Checks
  big_move        a holding moves 3%+ on the day (warning at 5%+)
  index_move      S&P 500, Nasdaq 100 or FTSE 100 moves 1.5%+ (warning at 3%+)
  vix_high        VIX at 25 or above (fear gauge)
  fx_move         GBP/USD moves 1%+ (changes the pound value of US holdings)
  yield_move      US 10Y yield moves 0.15 percentage points or more
  new_filing      a new SEC filing (8-K, 10-Q, 10-K, Form 4) for a held US stock
  earnings_today  a holding reports today or tomorrow
Each fires at most once per day per security, and only on prices from today (yesterday's move is
not news at 08:00). Alerts are messages; nothing is traded.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.alerts.engine import AlertCandidate
from invterm.db import models as m
from invterm.db.session import get_setting
from invterm.jobs.timing import is_today

LONDON = ZoneInfo("Europe/London")
WINDOW = (time(7, 0), time(21, 45))  # UK time: LSE open to just after the US close
INDEXES = {"^GSPC": "S&P 500", "^NDX": "Nasdaq 100", "^FTSE": "FTSE 100"}


def in_window(now: datetime | None = None) -> bool:
    local = (now or datetime.now(timezone.utc)).astimezone(LONDON)
    return local.weekday() < 5 and WINDOW[0] <= local.time() <= WINDOW[1]


def _board_map(board: pd.DataFrame) -> dict[str, dict]:
    return {r["ticker"]: r for r in board.to_dict("records")} if len(board) else {}


def evaluate(s: Session, board: pd.DataFrame, holdings: pd.DataFrame, now: datetime | None = None
             ) -> list[AlertCandidate]:
    now = now or datetime.now(timezone.utc)
    th = get_setting(s, "intraday_thresholds", None) or {}
    move_info, move_warn = th.get("holding_info", 3.0), th.get("holding_warning", 5.0)
    idx_info, idx_warn = th.get("index_info", 1.5), th.get("index_warning", 3.0)
    out: list[AlertCandidate] = []
    b = _board_map(board)

    if len(holdings):
        for h in holdings.to_dict("records"):
            pct = h.get("day_pct")
            if pct is None or pct != pct or not is_today(h.get("priced_at"), now):
                continue  # before its market opens the "day move" is still yesterday's
            if abs(pct) >= move_info:
                sev = "warning" if abs(pct) >= move_warn else "info"
                gbp = h.get("day_change_base")
                amt = f" ({'+' if gbp >= 0 else '-'}£{abs(gbp):,.0f} on your position)" if gbp == gbp and gbp is not None else ""
                out.append(AlertCandidate("big_move", h["ticker"], sev,
                                          f"{h['ticker']} is {'up' if pct > 0 else 'down'} {abs(pct):.1f}% today{amt}."))
    for sym, name in INDEXES.items():
        r = b.get(sym)
        if r and r.get("chg_pct") is not None and abs(r["chg_pct"]) >= idx_info and is_today(r.get("as_of"), now):
            sev = "warning" if abs(r["chg_pct"]) >= idx_warn else "info"
            out.append(AlertCandidate("index_move", sym, sev, f"{name} {r['chg_pct']:+.1f}% today ({r['last']:,.0f})."))
    vix = b.get("^VIX")
    if vix and vix.get("last") is not None and vix["last"] >= th.get("vix", 25):
        out.append(AlertCandidate("vix_high", "^VIX", "warning",
                                  f"VIX is {vix['last']:.1f}: markets are nervous. Long-term plan unchanged unless "
                                  "your thesis is."))
    fx = b.get("GBPUSD=X")
    if fx and fx.get("chg_pct") is not None and abs(fx["chg_pct"]) >= th.get("fx", 1.0):
        out.append(AlertCandidate("fx_move", "GBPUSD=X", "info",
                                  f"GBP/USD {fx['chg_pct']:+.1f}% to {fx['last']:.4f}: the pound value of US holdings "
                                  f"moves {-fx['chg_pct']:+.1f}% from this alone."))
    ty = b.get("^TNX")
    if ty and ty.get("chg") is not None and abs(ty["chg"]) >= th.get("yield_pp", 0.15) and is_today(ty.get("as_of"), now):
        out.append(AlertCandidate("yield_move", "^TNX", "info",
                                  f"US 10Y yield {ty['chg']:+.2f} pp to {ty['last']:.2f}%: big moves here hit growth "
                                  "stocks hardest."))
    held = set(holdings["ticker"]) if len(holdings) else set()
    since = now - timedelta(hours=36)
    for n in s.scalars(select(m.NewsItem).where(m.NewsItem.ticker.in_(held), m.NewsItem.category.in_(("filing", "insider")),
                                                m.NewsItem.published_at >= since)
                       .order_by(m.NewsItem.published_at.desc())):
        out.append(AlertCandidate("new_filing", n.ticker, "info", f"{n.ticker}: {n.title} {n.url}"))
    today = now.astimezone(LONDON).date()
    for c in s.scalars(select(m.Catalyst).where(m.Catalyst.kind == "earnings", m.Catalyst.ticker.in_(held),
                                                m.Catalyst.event_date >= today,
                                                m.Catalyst.event_date <= today + timedelta(days=1))):
        when = "today" if c.event_date == today else "tomorrow"
        out.append(AlertCandidate("earnings_today", c.ticker, "warning",
                                  f"{c.ticker} reports {when} ({c.event_date:%a %d %b}). Expect a big move either way."))
    # one per kind+ticker (first = most recent filing)
    seen, uniq = set(), []
    for c in out:
        if (c.kind, c.ticker) not in seen:
            seen.add((c.kind, c.ticker))
            uniq.append(c)
    return uniq


def store(s: Session, cands: list[AlertCandidate], now: datetime | None = None) -> list[m.AlertEvent]:
    now = now or datetime.now(timezone.utc)
    new = []
    for c in cands:
        k = c.key(now.date())
        if s.scalars(select(m.AlertEvent).where(m.AlertEvent.dedupe_key == k)).first():
            continue
        ev = m.AlertEvent(rule_id=c.rule_id, ticker=c.ticker, kind=c.kind, severity=c.severity, message=c.message,
                          dedupe_key=k, created_at=now)
        s.add(ev)
        new.append(ev)
    s.flush()
    return new


def holdings_moves(valuation) -> pd.DataFrame:
    """Per-holding day % from a PortfolioValuation (pound change / value before today)."""
    df = valuation.holdings.copy() if len(valuation.holdings) else pd.DataFrame()
    if not len(df):
        return df
    before = df["value_base"] - df["day_change_base"]
    df["day_pct"] = (df["day_change_base"] / before * 100).where(before > 0)
    return df


def push_new(s: Session, new: list[m.AlertEvent]) -> str:
    """Send new alerts at or above the push level straight away (Mac / email / phone, whatever is set up)."""
    from invterm.alerts.notify import Message, send

    sev = {"info": 0, "warning": 1, "critical": 2}
    floor = sev.get(get_setting(s, "intraday_push_severity", "info") or "info", 0)
    pick = [a for a in new if sev.get(a.severity, 0) >= floor]
    if not pick:
        return "nothing to push"
    short = "; ".join(_short(a) for a in pick[:4])
    detail = "\n".join(f"- {a.message}" for a in pick) + "\n\nResearch only. Nothing was traded."
    res = send(Message(f"Terminal: {len(pick)} alert{'s' if len(pick) > 1 else ''}", short, detail, priority=4), s=s)
    return ", ".join(f"{k} {v}" for k, v in res.items())


def _short(a: m.AlertEvent) -> str:
    """Push text without amounts (the phone channel goes through a third party)."""
    msg = a.message.split(" (")[0] if a.kind in ("big_move", "ex_dividend", "dividend_paid") else a.message
    msg = msg.split(" http")[0]
    return msg[:90] if a.kind not in ("insider", "analyst") else msg[:220]  # public facts: room to say what changed


# ----------------------------------------------------------------------------- hourly update
HOURLY_HOURS = range(10, 21)   # 10:00-20:00 UK: the morning brief has 09:00, the evening wrap 21:30
HOURLY_LATE_MINUTES = 25       # a run this late in the hour still counts (the Mac was just waking)
_HOURLY_INDEXES = (("^GSPC", "S&P 500"), ("^NDX", "Nasdaq 100"), ("^FTSE", "FTSE 100"))


def hourly_due(s: Session, now: datetime | None = None) -> bool:
    """True once per hour, on the :00 run, on weekdays 10:00-20:00 UK, unless turned off in settings."""
    local = (now or datetime.now(timezone.utc)).astimezone(LONDON)
    if not get_setting(s, "hourly_update", True) or local.weekday() >= 5 or local.hour not in HOURLY_HOURS:
        return False
    if local.minute >= HOURLY_LATE_MINUTES:
        return False
    return get_setting(s, "hourly_last", None) != f"{local:%Y-%m-%dT%H}"


def build_hourly(valuation, board: pd.DataFrame, alerts: list | None = None, now: datetime | None = None):
    """A short, dated market update. Percentages only, and only prices from today."""
    from invterm.alerts.notify import Message
    from invterm.jobs.timing import is_today

    now = now or datetime.now(timezone.utc)
    local = now.astimezone(LONDON)
    lines: list[str] = []
    df = holdings_moves(valuation)
    if len(df):
        live = df[[is_today(p, now) for p in df.get("priced_at", pd.Series([None] * len(df)))]]
        live = live[live["day_change_base"].notna()]
        total = valuation.total_base or 0.0
        if len(live) and total:
            chg = float(live["day_change_base"].sum())
            pct = chg / (total - chg) * 100 if total - chg else 0.0
            part = "" if len(live) == len(df) else f" ({len(live)} of {len(df)} holdings trading so far)"
            lines.append(f"Your portfolio {pct:+.1f}% today{part}.")
            top = live.reindex(live["day_pct"].abs().sort_values(ascending=False).index).iloc[0]
            if top["day_pct"] == top["day_pct"]:
                lines.append(f"Biggest mover: {str(top['ticker']).split('.')[0]} {top['day_pct']:+.1f}%.")
        else:
            lines.append("Your holdings have not traded yet today.")
    b = _board_map(board)
    idx = [f"{name} {b[sym]['chg_pct']:+.1f}%" for sym, name in _HOURLY_INDEXES
           if b.get(sym) and b[sym].get("chg_pct") is not None and is_today(b[sym].get("as_of"), now)]
    if idx:
        lines.append(", ".join(idx) + ".")
    if local.hour < 15 and not any(x.startswith(("S&P", "Nasdaq")) for x in idx):
        lines.append("US markets open at 14:30.")
    fx = b.get("GBPUSD=X")
    if fx and fx.get("last") is not None and fx.get("chg_pct") is not None:
        lines.append(f"GBP/USD {fx['last']:.4f} ({fx['chg_pct']:+.1f}%).")
    if alerts:
        lines.append("New: " + "; ".join(_short(a) for a in alerts[:4]))
    short = "\n".join(lines) or "No prices yet."
    return Message(f"Markets {local:%H:%M}, {local:%a %-d %b}", short,
                   short + "\n\nResearch only. Nothing was traded.", priority=4)


def send_hourly(s: Session, valuation, board: pd.DataFrame, new: list, now: datetime | None = None) -> str:
    """Send the hourly update, with any new alerts folded in so the phone gets one message, not two."""
    from invterm.alerts.notify import send

    now = now or datetime.now(timezone.utc)
    sev = {"info": 0, "warning": 1, "critical": 2}
    floor = sev.get(get_setting(s, "intraday_push_severity", "info") or "info", 0)
    pick = [a for a in new if sev.get(a.severity, 0) >= floor]
    res = send(build_hourly(valuation, board, pick, now), s=s)
    from invterm.db.session import set_setting

    set_setting(s, "hourly_last", f"{now.astimezone(LONDON):%Y-%m-%dT%H}")
    return "hourly update: " + (", ".join(f"{k} {v}" for k, v in res.items()) or "no channels")
