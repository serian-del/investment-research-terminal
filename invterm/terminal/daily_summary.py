"""The day in one minute: how much the portfolio moved, which holding did it, and the news behind it.

Built from what the app already has (today's valuation, the market board, stored headlines and calendar
entries), so it costs no extra downloads. Two versions are written: a short one with percentages only, for a
phone alert that travels through a third party, and a full one with pounds for your own screen and email.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd

from invterm.providers.markets import is_fund, tracked_index

LONDON = ZoneInfo("Europe/London")
MARKETS = (("^GSPC", "S&P 500"), ("^NDX", "Nasdaq 100"), ("^FTSE", "FTSE 100"))
INDEX_SYMBOL = {"S&P 500": "^GSPC", "NASDAQ-100": "^NDX", "FTSE 100": "^FTSE", "FTSE All-World": None}
FLAT = 0.05          # a move smaller than this, in per cent, is "barely moved"
FX_WORTH_SAYING = 0.3
OWN_MOVE = 1.5       # a share this many points away from its market moved for its own reasons


def _code(t: str) -> str:
    return t.split(".")[0]


def _dir(x: float, up: str = "rose", down: str = "fell") -> str:
    return up if x > 0 else down


def movers(v) -> pd.DataFrame:
    """One row per holding: today's move in per cent, in pounds, and in points of the whole portfolio."""
    h = v.holdings
    if h is None or not len(h):
        return pd.DataFrame(columns=["ticker", "name", "fund", "day %", "day £", "points"])
    g = h.groupby("ticker").agg(name=("name", "first"), pct=("day_change_pct", "first"),
                                chg=("day_change_base", lambda x: x.sum(min_count=1))).reset_index()
    before = float(v.total_base or 0.0) - float(v.day_change_base or 0.0)
    out = pd.DataFrame({"ticker": g["ticker"], "name": g["name"], "fund": [is_fund(n) for n in g["name"]],
                        "day %": g["pct"], "day £": g["chg"],
                        "points": g["chg"] / before * 100 if before > 0 else float("nan")})
    return out.sort_values("day £", key=lambda x: x.abs(), ascending=False, na_position="last").reset_index(drop=True)


def headline_for(s, v, ticker: str, hours: int = 30) -> dict | None:
    """The newest real headline about a holding from the last day or so."""
    from invterm.research import world_news as wn
    from invterm.terminal.universe import lookthrough

    held = [(r["ticker"], r["name"]) for _, r in v.holdings.drop_duplicates("ticker").iterrows()]
    df = wn.world_frame(s, held, lookthrough(s), days=2, limit=60, view="For you")
    if not len(df):
        return None
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    stamp = pd.to_datetime(df["published"], utc=True)
    hit = df[(df["ticker"] == ticker) & (df["mark"] == "★") & (stamp >= since)]
    hit = hit[[not wn.is_noise(t, p, None) for t, p in zip(hit["title"], hit["publisher"])]]
    return hit.iloc[0][["title", "publisher", "url"]].to_dict() if len(hit) else None


def market_headline(s, v, hours: int = 30) -> dict | None:
    """The newest US markets headline, for the day your index funds simply followed the market."""
    from invterm.research import world_news as wn
    from invterm.terminal.universe import lookthrough

    held = [(r["ticker"], r["name"]) for _, r in v.holdings.drop_duplicates("ticker").iterrows()]
    df = wn.world_frame(s, held, lookthrough(s), days=2, limit=40, view="US", topic="Markets")
    if not len(df):
        return None
    df = df[pd.to_datetime(df["published"], utc=True) >= datetime.now(timezone.utc) - timedelta(hours=hours)]
    return df.iloc[0][["title", "publisher", "url"]].to_dict() if len(df) else None


def coming_up(s, held: list[str], today: date, days: int = 7) -> list[str]:
    from sqlalchemy import select

    from invterm.db import models as m

    rows = s.scalars(select(m.Catalyst).where(m.Catalyst.ticker.in_(held), m.Catalyst.event_date >= today,
                                              m.Catalyst.event_date <= today + timedelta(days=days))
                     .order_by(m.Catalyst.event_date))
    out, seen = [], set()
    for c in rows:
        key = (c.ticker, c.kind, c.event_date)
        if key in seen or c.kind not in ("earnings", "dividend"):
            continue
        seen.add(key)
        out.append(f"{_code(c.ticker)} {'results' if c.kind == 'earnings' else 'dividend date'} on "
                   f"{c.event_date:%a %-d %b}")
    return out[:3]


def build_summary(s, v, board: pd.DataFrame | None = None, now: datetime | None = None) -> dict | None:
    """{title, short, detail, sentences, movers}. None when there is nothing to say (no holdings, no prices)."""
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(LONDON)
    mv = movers(v)
    pct = v.day_change_pct
    if not len(mv) or pct is None or mv["day £"].isna().all():
        return None
    b = {r["ticker"]: r for r in board.to_dict("records")} if board is not None and len(board) else {}

    from invterm.jobs.timing import day_label, session_date

    session = session_date(now)
    when = day_label(session, now)

    def as_of(sym) -> date | None:
        a = (b.get(sym) or {}).get("as_of")
        try:
            return pd.Timestamp(a).date() if a is not None and a == a else None
        except (TypeError, ValueError):
            return None

    def idx(sym, any_day: bool = False):
        """The market's move, but only for the same session as the portfolio's move (so a move made before
        the US open is never compared with the previous session's index). any_day=True keeps an older one."""
        r = b.get(sym) or {}
        x = r.get("chg_pct") if r.get("chg_pct") == r.get("chg_pct") else None
        if x is None or any_day:
            return x
        d = as_of(sym)
        return x if d is None or d >= session else None

    mk = []
    for sym, label in MARKETS:
        x = idx(sym, any_day=True)
        if x is None:
            continue
        d = as_of(sym)
        mk.append(f"{label} {x:+.1f}%" + (f" on {d:%A}" if d is not None and d < session else ""))
    mk_text = ", ".join(mk)
    chg = float(v.day_change_base or 0.0)
    if abs(pct) < FLAT:
        first = f"Your portfolio barely moved {when}"
        first_gbp = first
    else:
        first = f"Your portfolio {_dir(pct)} {abs(pct):.1f}% {when}"
        first_gbp = f"Your portfolio {_dir(pct)} £{abs(chg):,.2f} ({abs(pct):.1f}%) {when}"
    tail = f" ({mk_text})." if mk_text else "."
    short, full = [first + tail], [first_gbp + tail]

    top = mv.iloc[0]
    share = abs(top["day £"]) / mv["day £"].abs().sum() if mv["day £"].abs().sum() else 0.0
    if top["day £"] == top["day £"] and abs(top["points"]) >= FLAT:
        lead = "did most of it" if share >= 0.6 and len(mv) > 1 else "moved it most"
        base = f"{_code(top['ticker'])} {lead}: {_dir(top['day %'], 'up', 'down')} {abs(top['day %']):.1f}%, "
        short.append(base + f"worth {abs(top['points']):.1f} points of your total.")
        full.append(base + f"{'+' if top['day £'] >= 0 else '-'}£{abs(top['day £']):,.2f}, or "
                    f"{abs(top['points']):.1f} points of your total.")
        why = None
        if not top["fund"]:
            news = headline_for(s, v, top["ticker"])
            ndx = idx("^NDX") if idx("^NDX") is not None else idx("^GSPC")
            if news:
                why = f"In the news: \"{news['title']}\" ({news['publisher']})."
            elif ndx is not None and abs(top["day %"] - ndx) >= OWN_MOVE:
                why = (f"There was no headline on it in the last day, and the market only moved {ndx:+.1f}%, so this "
                       "was the share's own move.")
            elif ndx is not None:
                why = f"No headline on it in the last day: it moved with the market ({ndx:+.1f}%)."
        else:
            i = tracked_index(top["name"])
            x = idx(INDEX_SYMBOL.get(i or "") or "")
            if i and x is not None:
                why = f"It tracks the {i}, which moved {x:+.1f}%."
        if why:
            short.append(why)
            full.append(why)

    rest = mv.iloc[1:] if len(mv) > 1 else mv.iloc[0:0]
    rest = rest[rest["day %"].notna()]
    if len(rest):
        funds = rest[rest["fund"]]
        if len(funds) == len(rest) and len(funds) > 1:
            lo, hi = funds["day %"].min(), funds["day %"].max()
            span = f"{lo:+.1f}%" if abs(hi - lo) < 0.05 else f"between {lo:+.1f}% and {hi:+.1f}%"
            line = f"Your {len(funds)}{' other' if top['fund'] else ''} funds moved {span}"
            sp = idx("^GSPC")
            line += f", in line with the S&P 500 ({sp:+.1f}%)." if sp is not None and abs((lo + hi) / 2 - sp) < 0.7 else "."
        else:
            line = "The rest: " + ", ".join(f"{_code(r['ticker'])} {r['day %']:+.1f}%" for _, r in rest.head(4).iterrows()) + "."
        short.append(line)
        full.append(line + " In pounds: " + ", ".join(
            f"{_code(r['ticker'])} {'+' if r['day £'] >= 0 else '-'}£{abs(r['day £']):,.2f}" for _, r in rest.head(4).iterrows()
            if r["day £"] == r["day £"]) + ".")
        market = market_headline(s, v) if len(funds) else None
        if market and (top["fund"] or share < 0.6):
            m_line = f"Market story: \"{market['title']}\" ({market['publisher']})."
            short.append(m_line)
            full.append(m_line)

    fx = idx("GBPUSD=X")
    usd = bool(len(v.holdings)) and (v.holdings["currency"] == "USD").any()
    if fx is not None and usd and abs(fx) >= FX_WORTH_SAYING:
        line = (f"The pound {_dir(fx)} {abs(fx):.1f}% against the dollar, which "
                f"{'trims' if fx > 0 else 'adds to'} the value of your US shares in pounds. That is not in the "
                "figures above.")
        short.append(line)
        full.append(line)

    held = list(dict.fromkeys(v.holdings["ticker"]))
    nxt = coming_up(s, held, local.date())
    if nxt:
        line = "Coming up: " + "; ".join(nxt) + "."
        short.append(line)
        full.append(line)

    evening = local.weekday() >= 5 or local.hour >= 21 or local.time() < time(7, 0)
    title = f"{'Evening wrap' if evening else 'So far today'}, {session:%a %-d %b}: " + (f"{pct:+.1f}%" if abs(pct) >= FLAT else "flat")
    table = ["", "| Holding | Day | In pounds | Points of total |", "|---|---:|---:|---:|"]
    for _, r in mv.iterrows():
        if r["day £"] != r["day £"]:
            continue
        table.append(f"| {_code(r['ticker'])} | {r['day %']:+.2f}% | {'+' if r['day £'] >= 0 else '-'}£{abs(r['day £']):,.2f} | "
                     f"{r['points']:+.2f} |")
    detail = "\n".join(full) + "\n" + "\n".join(table) + f"\n\nTotal £{v.total_base:,.2f}. Research only. Nothing was traded."
    return {"title": title, "short": "\n".join(short), "detail": detail, "sentences": full, "pct": float(pct),
            "movers": mv, "date": local.date().isoformat(), "session": session.isoformat(), "made_at": now.isoformat()}


def is_market_day(now: datetime | None = None) -> bool:
    """Weekdays only: at the weekend there is no session to sum up."""
    return (now or datetime.now(timezone.utc)).astimezone(LONDON).weekday() < 5


def write_summary(s, ds, valuation=None, now: datetime | None = None, send_notification: bool = True,
                  extra_short: str = "", extra_detail: str = "") -> dict | None:
    """Build today's summary, keep it for the Overview page and send it. Alerts can be appended by the caller."""
    from invterm.db.session import set_setting
    from invterm.portfolio.valuation import value_portfolio
    from invterm.terminal.monitor import get_board

    v = valuation if valuation is not None else value_portfolio(s, ds)
    held = list(v.holdings["ticker"]) if len(v.holdings) else []
    try:
        board, *_ = get_board(s, held)
    except Exception:  # noqa: BLE001 - the summary still works without the market line
        board = pd.DataFrame()
    r = build_summary(s, v, board, now)
    if r is None:
        return None
    set_setting(s, "daily_summary_latest", {k: r[k] for k in ("title", "short", "detail", "sentences", "pct", "date",
                                                             "session", "made_at")})
    r["sent"] = {}
    if send_notification:
        from invterm.alerts.notify import Message, send

        r["sent"] = send(Message(r["title"], (r["short"] + "\n" + extra_short).strip(),
                                 r["detail"] + (("\n\n" + extra_detail) if extra_detail else "")), s=s)
    return r
