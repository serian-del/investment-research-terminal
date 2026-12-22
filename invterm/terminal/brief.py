"""Morning brief: what happened overnight and what matters today, for your portfolio specifically.

Written to var/reports/morning/ and pushed (short version, no amounts) to your notification channels.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.db import models as m
from invterm.research.news import catalysts_frame, news_frame
from invterm.terminal.macro import macro_table

LONDON = ZoneInfo("Europe/London")
OVERNIGHT = [("^GSPC", "S&P 500 (last close)"), ("^NDX", "Nasdaq 100 (last close)"), ("ES=F", "S&P futures"),
             ("^N225", "Nikkei"), ("^HSI", "Hang Seng"), ("^FTSE", "FTSE 100"), ("^VIX", "VIX"),
             ("^TNX", "US 10Y yield"), ("GBPUSD=X", "GBP/USD"), ("GC=F", "Gold"), ("BZ=F", "Brent"),
             ("BTC-USD", "Bitcoin")]


def _fmt_row(r: dict) -> str:
    last = r.get("last")
    if r.get("unit") == "%":
        chg = r.get("chg")
        return f"{last:.2f}%" + (f" ({chg:+.2f} pp)" if chg is not None else "")
    lvl = f"{last:,.4f}" if r.get("unit") == "x" else f"{last:,.2f}"
    pct = r.get("chg_pct")
    return lvl + (f" ({pct:+.1f}%)" if pct is not None else "")


def world_lines(s: Session, per_region: int = 2) -> list[str]:
    """A couple of the newest world headlines for each region, with ★ / ◆ where they touch the portfolio."""
    from invterm.portfolio.service import active_holdings
    from invterm.research import world_news as wn
    from invterm.terminal.universe import lookthrough

    df = wn.world_frame(s, [(h.ticker, h.name) for h in active_holdings(s)], lookthrough(s), days=1, limit=400)
    out, used = [], set()
    for label, regions in (("US", {"US"}), ("UK", {"UK"}), ("Europe", {"Europe"}),
                           ("Asia", {"Japan", "China", "India", "Asia"}), ("Emerging", {"Emerging"}),
                           ("Global", {"Global"})):
        sub = df[df["region"].isin(regions) & ~df["url"].isin(used)].head(per_region)
        for r in sub.itertuples():
            used.add(r.url)
            mark = f"{r.mark} " if r.mark else ""
            out.append(f"- **{label}:** {mark}[{r.title}]({r.url}) _{r.publisher}_")
    return out


def _yesterday_lines(s: Session, local: datetime) -> list[str]:
    """Yesterday's result, the same figure the evening wrap gave (prices at 09:00 mix today's London quotes
    with last night's US closes, so a fresh sum would disagree with it). A wrap held back because the Mac
    was asleep at 21:30 comes here in full."""
    from invterm.db.session import get_setting
    from invterm.jobs.timing import previous_weekday

    prev = previous_weekday(local.date()).isoformat()
    held = get_setting(s, "held_evening_wrap", None) or {}
    if held.get("session") == prev and held.get("short"):
        return [held["title"], held["short"]]
    last = get_setting(s, "daily_summary_latest", None) or {}
    if last.get("session") == prev and last.get("pct") is not None:
        return [f"Portfolio {last['pct']:+.1f}% yesterday"]
    return []


def build_brief(s: Session, valuation, board: pd.DataFrame, now: datetime | None = None) -> tuple[str, str]:
    """Return (markdown, one-line summary without amounts)."""
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(LONDON)
    b = {r["ticker"]: r for r in board.to_dict("records")} if len(board) else {}
    held = list(valuation.holdings["ticker"]) if len(valuation.holdings) else []
    L = [f"# Morning brief, {local:%A %d %B %Y}", "", f"_Built {local:%H:%M} UK time. Prices from Yahoo are unofficial "
         "and about 15 minutes delayed; macro from FRED, Bank of England and ONS. Research only: nothing was traded._", ""]
    short: list[str] = []

    # portfolio
    L.append("## Your portfolio")
    if valuation.total_base:
        chg = valuation.day_change_base
        before = valuation.total_base - (chg or 0)
        pct = (chg / before * 100) if (chg is not None and before) else None
        L.append(f"**£{valuation.total_base:,.2f}** total, cash £{valuation.cash_base:,.2f}."
                 + (f" So far today {'+' if chg >= 0 else '-'}£{abs(chg):,.2f} ({pct:+.2f}%): London prices from this "
                    "morning, US shares from pre-market." if chg is not None else ""))
        if valuation.unrealised_pl_base is not None:
            L.append(f"Unrealised gain/loss: {'+' if valuation.unrealised_pl_base >= 0 else '-'}"
                     f"£{abs(valuation.unrealised_pl_base):,.2f}.")
        y = _yesterday_lines(s, local)
        short += y
        if len(y) > 1:  # last night's wrap was held back: show it here in full
            L += ["", "### " + y[0], "", y[1].replace("\n", "  \n")]
        L += ["", "| Holding | Account | Price | Today | Value £ | Gain/loss |", "|---|---|---:|---:|---:|---:|"]
        for h in valuation.holdings.to_dict("records"):
            if h.get("price") is None:
                L.append(f"| {h['ticker']} | {h['account']} | no price | | | |")
                continue
            before_h = (h.get("value_base") or 0) - (h.get("day_change_base") or 0)
            dp = (h["day_change_base"] / before_h * 100) if h.get("day_change_base") is not None and before_h else None
            day = "" if dp is None else f"{dp:+.1f}%"
            ret = "" if h.get("return_pct") is None else f"{h['return_pct']:+.1f}%"
            L.append(f"| {h['ticker']} | {h['account']} | {h['price']:,.2f} {h['currency']} | {day} | "
                     f"{h['value_base'] or 0:,.2f} | {ret} |")
    else:
        L.append("No holdings recorded yet.")
    L.append("")

    # overnight
    L.append("## Overnight and pre-market")
    for sym, label in OVERNIGHT:
        r = b.get(sym)
        if r:
            L.append(f"- {label}: {_fmt_row(r)}")
    fut = b.get("ES=F")
    if fut and fut.get("chg_pct") is not None:
        short.append(f"S&P futures {fut['chg_pct']:+.1f}%")
    L.append("")

    # movers among peers and ETF drivers
    if len(board):
        sub = board[board["group"].isin(["Peers of your stocks", "Inside your ETFs"])].dropna(subset=["chg_pct"])
        sub = sub.drop_duplicates("ticker")
        if len(sub):
            L.append("## What moved the things you own (each one's last full session)")
            up = sub.sort_values("chg_pct", ascending=False).head(3)
            dn = sub.sort_values("chg_pct").head(3)
            L.append("Up: " + ", ".join(f"{r.ticker} {r.chg_pct:+.1f}%" for r in up.itertuples()))
            L.append("Down: " + ", ".join(f"{r.ticker} {r.chg_pct:+.1f}%" for r in dn.itertuples()))
            L.append("_Peers move with your single stocks; the biggest companies drive most of your funds day to day._")
            L.append("")

    # levels you set
    rules = list(s.scalars(select(m.AlertRule).where(m.AlertRule.active.is_(True),
                                                      m.AlertRule.kind.in_(("price_below", "price_above")))))
    if rules:
        L.append("## Your levels")
        for r in rules:
            q = b.get(r.ticker)
            price = q["last"] if q else (valuation.holdings.set_index("ticker")["price"].get(r.ticker)
                                         if r.ticker in held else None)
            lvl = r.params.get("level")
            if price:
                L.append(f"- {r.ticker} {price:,.2f} vs {r.kind.split('_')[1]} {lvl:,.2f} "
                         f"({(price / lvl - 1) * 100:+.1f}% away). {r.params.get('note') or ''}".rstrip())
        L.append("")

    # thesis
    for t in held:
        tr = s.scalars(select(m.ThesisReview).where(m.ThesisReview.ticker == t)
                       .order_by(m.ThesisReview.created_at.desc()).limit(1)).first()
        if tr:
            L.append(f"**Thesis check {t}:** {tr.status} (checked {tr.created_at:%d %b}).")
    L.append("")

    # calendar
    cov = held + [r for r in board["ticker"].unique()] if len(board) else held
    cats = catalysts_frame(s, None, 10)
    if len(cats):
        cats = cats[cats["ticker"].isin(cov)]
    L.append("## Coming up (next 10 days)")
    if len(cats):
        for r in cats.head(15).itertuples():
            mark = " **(you own this)**" if r.ticker in held else ""
            L.append(f"- {r.date:%a %d %b}: {r.ticker} {r.kind}{mark}")
        mine = cats[cats["ticker"].isin(held)]
        if len(mine):
            short.append(f"{mine.iloc[0]['ticker']} {mine.iloc[0]['kind']} {mine.iloc[0]['date']:%a %d %b}")
    else:
        L.append("- Nothing scheduled for what you follow.")
    L.append("")

    # filings and news
    news = news_frame(s, None, 2, 400)
    if len(news):
        news = news[news["ticker"].isin(cov)]
        cutoff = now - timedelta(hours=30)
        news = news[pd.to_datetime(news["published"], utc=True) >= cutoff]
    fil = news[news["category"].isin(["filing", "insider"])] if len(news) else news
    L.append("## New filings (last 30 hours)")
    if len(fil):
        for r in fil.head(10).itertuples():
            L.append(f"- {r.ticker}: [{r.title}]({r.url})")
        held_fil = fil[fil["ticker"].isin(held)]
        if len(held_fil):
            short.append(f"{len(held_fil)} new filing(s) for your stocks")
    else:
        L.append("- None.")
    L.append("")
    L.append("## Headlines")
    hd = news[news["category"] == "news"] if len(news) else news
    if len(hd):
        hd = hd.assign(rank=hd["ticker"].isin(held).astype(int) * 2 + hd["important"].astype(int))
        hd = hd.sort_values(["rank", "published"], ascending=False)
        # the same story syndicated to two sites (or filed under two tickers) is listed once
        hd = hd[~hd["title"].str.strip().str.lower().duplicated()]
        for r in hd.head(12).itertuples():
            L.append(f"- {r.ticker}: [{r.title}]({r.url}) _{r.publisher or r.source}_")
    else:
        L.append("- No new headlines stored yet (the morning job pulls them).")
    L.append("")
    world = world_lines(s, per_region=2)
    if world:
        L.append("## Around the world (last 24 hours)")
        L += world
        L.append("")

    # macro changes in the last week
    mt = macro_table(s)
    if len(mt):
        recent = mt[mt["changed_on"].notna()]
        recent = recent[(pd.to_datetime(recent["changed_on"]) >= pd.Timestamp(local.date() - timedelta(days=7)))
                        & (recent["change"].abs() >= 0.01)]
        L.append("## Macro: what changed this week")
        if len(recent):
            for r in recent.itertuples():
                L.append(f"- {r.indicator}: {r.value:.2f}{'' if r.unit == 'pp' else '%'} "
                         f"(was {r.prev:.2f}; changed {r.changed_on:%d %b})")
        else:
            L.append("- No changes.")
        L.append("")

    # alerts
    open_ = list(s.scalars(select(m.AlertEvent).where(m.AlertEvent.acknowledged.is_(False))
                           .order_by(m.AlertEvent.created_at.desc()).limit(10)))
    L.append("## Open alerts")
    L += [f"- [{a.severity}] {a.message}" for a in open_] or ["- None."]
    L += ["", "_Plan check: your funds are the long-term core; swing trades follow their own stops and targets. "
          "A busy morning is not a reason to trade._"]
    return "\n".join(L), ("\n".join(short) or "Quiet morning.")


def write_brief(s: Session, ds, valuation=None, board: pd.DataFrame | None = None, now: datetime | None = None,
                send_notification: bool = True) -> dict:
    from invterm.config import get_settings
    from invterm.db.session import set_setting
    from invterm.portfolio.valuation import value_portfolio
    from invterm.terminal.monitor import get_board

    now = now or datetime.now(timezone.utc)
    valuation = valuation if valuation is not None else value_portfolio(s, ds)
    if board is None:
        held = list(valuation.holdings["ticker"]) if len(valuation.holdings) else []
        board, *_ = get_board(s, held)
    md, short = build_brief(s, valuation, board, now)
    d = get_settings().reports_dir / "morning"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{now.astimezone(LONDON):%Y-%m-%d}_morning.md"
    p.write_text(md, encoding="utf-8")
    set_setting(s, "last_brief_path", str(p))
    sent = {}
    if send_notification:
        from invterm.alerts.notify import Message, send

        sent = send(Message(f"Morning brief, {now.astimezone(LONDON):%a %-d %b}", short, md), s=s)
    return {"path": str(p), "summary": short, "sent": sent, "markdown": md}


def latest_brief(s: Session) -> tuple[str | None, str | None]:
    from pathlib import Path

    from invterm.db.session import get_setting

    p = get_setting(s, "last_brief_path", None)
    if p and Path(p).exists():
        return Path(p).read_text(encoding="utf-8"), p
    return None, None
