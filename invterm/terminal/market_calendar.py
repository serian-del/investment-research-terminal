"""Market calendar: what the whole market is waiting for, whatever you own.

Earnings come from two free sources, asked at the same time: Yahoo's earnings calendar (one quick call per 100
companies, with each company's size and the profit analysts expect) and Nasdaq's public earnings calendar (one
call a day, which adds how many analysts cover the company and last year's profit). Nasdaq sometimes stops
answering for hours; it is then given a short timeout and left alone (`world.nasdaq_json`), so the page never
waits on it for long and Yahoo's list is shown alone. Economic releases are the week's list already used by ECO.
Parsers are pure; fetchers return an empty frame when no source answers.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pandas as pd

from invterm.terminal.security import _offline, _safe, ttl_cache
from invterm.terminal.world import nasdaq_json

EARNINGS_COLUMNS = ["date", "ticker", "company", "market_cap", "session", "eps_forecast", "eps_last_year",
                    "quarter", "analysts"]
SESSION = {"time-pre-market": "before the open", "time-after-hours": "after the close"}
SIZES = {"Giants (over $100bn)": 100e9, "Large (over $10bn)": 10e9, "Mid (over $2bn)": 2e9, "Every company": 0.0}


def _money(v) -> float | None:
    """'$1,642,510,550,000' -> 1642510550000.0; '($5.20)' -> -5.2; '' or 'N/A' -> None."""
    s = str(v or "").strip()
    if not s or not re.search(r"\d", s):
        return None
    neg = s.startswith("(") or s.startswith("-")
    try:
        n = float(re.sub(r"[^0-9.]", "", s))
    except ValueError:
        return None
    return -n if neg else n


def parse_nasdaq_earnings(payload: dict, day: date) -> pd.DataFrame:
    """Nasdaq's earnings calendar for one day -> one row per company (columns: EARNINGS_COLUMNS)."""
    rows = []
    for r in ((payload or {}).get("data") or {}).get("rows") or []:
        sym = str(r.get("symbol") or "").strip().upper()
        if not sym:
            continue
        n = _money(r.get("noOfEsts"))
        rows.append({"date": day, "ticker": sym, "company": str(r.get("name") or "").strip(),
                     "market_cap": _money(r.get("marketCap")),
                     "session": SESSION.get(str(r.get("time") or ""), "time not given"),
                     "eps_forecast": _money(r.get("epsForecast")), "eps_last_year": _money(r.get("lastYearEPS")),
                     "quarter": str(r.get("fiscalQuarterEnding") or "").strip(), "analysts": int(n) if n else None})
    return pd.DataFrame(rows, columns=EARNINGS_COLUMNS)


def weekdays(start: date, days: int) -> list[date]:
    """The next `days` trading weekdays from `start` (holidays are not known here; they simply come back empty)."""
    out, d = [], start
    while len(out) < days:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


YAHOO_SESSION = {"BMO": "before the open", "AMC": "after the close"}
YAHOO_PAGE = 100  # Yahoo hands out at most 100 companies per call
YAHOO_MAX_PAGES = 60


def parse_yahoo_earnings(df: pd.DataFrame) -> pd.DataFrame:
    """yfinance `Calendars.get_earnings_calendar` output -> one row per company (columns: EARNINGS_COLUMNS).
    The report day is the New York date of the announcement time."""
    if df is None or not len(df):
        return pd.DataFrame(columns=EARNINGS_COLUMNS)
    rows = []
    for sym, r in df.iterrows():
        sym = str(sym or "").strip().upper()
        when = pd.Timestamp(r.get("Event Start Date")) if r.get("Event Start Date") is not None else None
        if not sym or when is None or pd.isna(when):
            continue
        when = when.tz_localize("UTC") if when.tzinfo is None else when
        q = re.search(r"Q(\d)\s+(\d{4})", str(r.get("Event Name") or ""))
        cap, eps = r.get("Marketcap"), r.get("EPS Estimate")
        rows.append({"date": when.tz_convert("America/New_York").date(), "ticker": sym,
                     "company": str(r.get("Company") or "").strip(),
                     "market_cap": float(cap) if cap is not None and not pd.isna(cap) else None,
                     "session": YAHOO_SESSION.get(str(r.get("Timing") or "").upper(), "time not given"),
                     "eps_forecast": float(eps) if eps is not None and not pd.isna(eps) else None,
                     "eps_last_year": None, "quarter": f"Q{q.group(1)} {q.group(2)}" if q else "", "analysts": None})
    return pd.DataFrame(rows, columns=EARNINGS_COLUMNS)


@ttl_cache(3 * 3600, failure_seconds=300)
def _yahoo_span(start: date, end: date) -> pd.DataFrame:
    """Every company Yahoo lists as reporting from `start` up to (not including) `end`. Raises if Yahoo does not
    answer; a failure is only remembered for five minutes."""
    import yfinance as yf

    cal = yf.Calendars(start=start.isoformat(), end=end.isoformat())

    def page(i: int) -> pd.DataFrame:
        return cal.get_earnings_calendar(market_cap=None, filter_most_active=False, limit=YAHOO_PAGE,
                                         offset=i * YAHOO_PAGE)

    frames, i = [], 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        while i < YAHOO_MAX_PAGES:  # four pages at a time until one comes back short
            batch = list(pool.map(page, range(i, min(i + 4, YAHOO_MAX_PAGES))))
            frames += [b for b in batch if b is not None and len(b)]
            i += 4
            if any(b is None or len(b) < YAHOO_PAGE for b in batch):
                break
    return parse_yahoo_earnings(pd.concat(frames) if frames else None)


@ttl_cache(3 * 3600, failure_seconds=300)
def _earnings_day(day: date) -> pd.DataFrame:
    """Nasdaq's list for one day. Raises if Nasdaq does not answer; a failure is only remembered for five minutes."""
    raw = nasdaq_json("https://api.nasdaq.com/api/calendar/earnings", {"date": day.isoformat()})
    if not isinstance(raw, dict):
        raise ValueError("Nasdaq's earnings calendar sent something unexpected")
    return parse_nasdaq_earnings(raw, day)


def combine(nasdaq: pd.DataFrame | None, yahoo: pd.DataFrame | None) -> pd.DataFrame:
    """One list from both sources: Nasdaq's row where it has the company (it carries the analyst count and last
    year's profit), Yahoo's otherwise; a blank in one is filled from the other."""
    frames = [f for f in (nasdaq, yahoo) if f is not None and len(f)]
    if not frames:
        return pd.DataFrame(columns=EARNINGS_COLUMNS)
    df = pd.concat(frames, ignore_index=True)
    if len(frames) == 2:
        y = yahoo.drop_duplicates("ticker").set_index("ticker")
        for col in ("market_cap", "eps_forecast", "company"):
            fill = df["ticker"].map(y[col])
            blank = df[col].isna() | (df[col] == "") if col == "company" else df[col].isna()
            df.loc[blank, col] = fill[blank]
    df = df.drop_duplicates("ticker", keep="first")  # one report per company in a few weeks; Nasdaq's date wins
    return df.sort_values(["date", "market_cap"], ascending=[True, False], na_position="last").reset_index(drop=True)


def earnings_calendar(days: int = 10, today: date | None = None) -> pd.DataFrame:
    """Every US-listed company reporting over the next `days` trading days, biggest first within each day."""
    if _offline():
        return pd.DataFrame(columns=EARNINGS_COLUMNS)
    span = weekdays(today or date.today(), days)
    with ThreadPoolExecutor(max_workers=len(span) + 1) as pool:
        yahoo = pool.submit(_safe, lambda: _yahoo_span(span[0], span[-1] + timedelta(days=1)))
        nasdaq = [f for f in pool.map(lambda d: _safe(lambda: _earnings_day(d)), span) if f is not None and len(f)]
        yahoo = yahoo.result()
    if yahoo is not None and len(yahoo):
        yahoo = yahoo[yahoo["date"].isin(span)]
    return combine(pd.concat(nasdaq, ignore_index=True) if nasdaq else None, yahoo)


def biggest(df: pd.DataFrame, min_cap: float = 10e9, per_day: int | None = None) -> pd.DataFrame:
    """Keep companies worth at least `min_cap` dollars, and at most `per_day` a day (the biggest)."""
    if df is None or not len(df):
        return pd.DataFrame(columns=EARNINGS_COLUMNS)
    out = df[df["market_cap"].fillna(0) >= min_cap] if min_cap else df
    if per_day:
        out = out.groupby("date", sort=False).head(per_day)
    return out.reset_index(drop=True)


def agenda(earnings: pd.DataFrame, releases: pd.DataFrame, today: date | None = None, days: int = 7,
           per_day: int = 4) -> pd.DataFrame:
    """One short list for the home screen: the top economic releases and the biggest earnings, in date order.
    `releases` is `world.calendar_view` output (high importance, still to come). Columns: date, time, what, kind,
    detail, ticker."""
    today = today or date.today()
    end = today + timedelta(days=days)
    rows = []
    if releases is not None and len(releases):
        for r in releases.to_dict("records"):
            d = r["when"].date()
            if today <= d <= end:
                rows.append({"date": d, "time": f"{r['when']:%H:%M}", "what": f"{r['area']}: {r['event']}",
                             "kind": "Economy", "ticker": None,
                             "detail": (f"forecast {r['forecast']}" if r.get("forecast") else "")
                             + (f" · last {r['previous']}" if r.get("previous") else "")})
    big = biggest(earnings, 10e9, per_day)
    for r in big.to_dict("records"):
        if today <= r["date"] <= end:
            rows.append({"date": r["date"], "time": {"before the open": "pre", "after the close": "post"}.get(
                             r["session"], ""), "what": f"{r['ticker']} earnings · {r['company']}", "kind": "Earnings",
                         "ticker": r["ticker"],
                         "detail": f"EPS forecast {r['eps_forecast']:.2f}" if r["eps_forecast"] == r["eps_forecast"]
                         and r["eps_forecast"] is not None else ""})
    out = pd.DataFrame(rows, columns=["date", "time", "what", "kind", "detail", "ticker"])
    return out.sort_values(["date", "kind", "time"], kind="stable").reset_index(drop=True)
