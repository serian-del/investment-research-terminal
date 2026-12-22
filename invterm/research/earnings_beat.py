"""Earnings beat screen: companies reporting soon, ranked by how likely they are to beat what analysts expect.

What the odds are built from (all free, all from Yahoo, per company):
1. Its own beat record: how often reported profit per share came in above the analysts' average, over up to the
   last 20 reports, recent quarters counting more. Companies that beat tend to keep beating (they guide low).
   The record is pulled towards the whole screen's beat rate when there are few reports, so 3 of 3 is not 100%.
2. Where the estimate has moved in the last 30 days: analysts raising their number into the report, or cutting it.
   This is a small nudge, a few points either way, because it cannot be checked against the past here.

Beating is not the same as the share price rising: a beat is often expected already. So each row also shows how
the price moved the day after past reports, and how often it rose after a beat.

The track-record check (`walk_forward`) asks: if the record part of the odds had been worked out before each past
report, using only the reports before it, how often did the "likely" names actually beat? It is shown on the page
so the odds can be judged, not taken on trust. Research only; nothing here is a recommendation to trade.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime

import pandas as pd

from invterm.terminal.security import _offline, _safe, _t, ttl_cache

BASE_RATE = 0.72  # long-run share of US reports that beat the average estimate; replaced by the screen's own rate
PRIOR_WEIGHT = 3.0  # how many "average" quarters the record is blended with
DECAY = 0.85  # each older quarter counts this much less than the one after it
MAX_REPORTS = 20
NUDGE = 0.05  # most the estimate moves can shift the odds, either way
LABELS = [(0.80, "Likely beat"), (0.65, "Leans beat"), (0.45, "Coin flip"), (0.0, "Leans miss")]


@dataclass
class Report:
    date: date
    expected: float
    reported: float
    surprise_pct: float | None
    after_close: bool | None = None  # None when Yahoo gives no time of day

    @property
    def beat(self) -> bool:
        return is_beat(self.expected, self.reported)


@dataclass
class Revisions:
    current: float | None = None
    d30: float | None = None
    d90: float | None = None
    up30: int = 0
    down30: int = 0

    @property
    def change_30d(self) -> float | None:
        if self.current is None or not self.d30:
            return None
        return self.current / self.d30 - 1 if self.d30 > 0 else None


@dataclass
class Company:
    ticker: str
    reports: list[Report] = field(default_factory=list)  # newest first
    revisions: Revisions = field(default_factory=Revisions)
    moves: list[tuple[Report, float]] = field(default_factory=list)  # (report, next-day % move), newest first


def is_beat(expected: float | None, reported: float | None) -> bool:
    """Reported above expected by more than rounding (half a cent, or 0.5% of a big number)."""
    if expected is None or reported is None:
        return False
    return reported - expected > max(0.005, 0.005 * abs(expected))


def label_for(p: float) -> str:
    return next(name for cut, name in LABELS if p >= cut)


# ------------------------------------------------------------------------------------------------- the odds

def record_odds(beats: list[bool], base: float = BASE_RATE) -> float:
    """Beat odds from a record alone (newest first): a recency-weighted beat rate blended with `base`."""
    w = [DECAY ** i for i in range(len(beats[:MAX_REPORTS]))]
    hit = sum(wi for wi, b in zip(w, beats) if b)
    return (hit + PRIOR_WEIGHT * base) / (sum(w) + PRIOR_WEIGHT)


def revision_nudge(r: Revisions) -> tuple[float, str]:
    """A small shift in the odds from where analysts have moved the estimate in the last 30 days."""
    chg = r.change_30d
    net = r.up30 - r.down30
    score = 0.0
    if chg is not None:
        score += max(-1.0, min(1.0, chg / 0.03))  # a 3% move in the estimate counts fully
    if r.up30 or r.down30:
        score += max(-1.0, min(1.0, net / 3))
    score /= 2 if (chg is not None and (r.up30 or r.down30)) else 1
    nudge = round(NUDGE * score, 4)
    if abs(nudge) < 0.01:
        return 0.0, "estimate steady"
    return nudge, "analysts raising the estimate" if nudge > 0 else "analysts cutting the estimate"


def odds(c: Company, base: float = BASE_RATE) -> dict:
    """{"odds", "record_odds", "nudge", "why"} for one company."""
    beats = [r.beat for r in c.reports]
    p_rec = record_odds(beats, base)
    nudge, rev_text = revision_nudge(c.revisions)
    p = min(0.95, max(0.05, p_rec + nudge))
    n = len(beats[:12])
    why = []
    if n:
        why.append(f"beat {sum(beats[:12])} of the last {n}")
        streak = next((i for i, b in enumerate(beats) if not b), len(beats))
        if streak >= 4:
            why.append(f"{streak} beats in a row")
        elif beats and not beats[0]:
            why.append("missed last time")
    else:
        why.append("no past reports on record")
    why.append(rev_text)
    return {"odds": p, "record_odds": p_rec, "nudge": nudge, "why": ", ".join(why)}


# ------------------------------------------------------------------------------------------------- fetching

def parse_earnings_dates(df: pd.DataFrame | None, today: date | None = None) -> list[Report]:
    """Yahoo's `get_earnings_dates` frame -> past reports with both numbers, newest first."""
    if df is None or not len(df):
        return []
    today = today or date.today()
    out = []
    for ts, r in df.sort_index(ascending=False).iterrows():
        exp, rep = r.get("EPS Estimate"), r.get("Reported EPS")
        if exp is None or rep is None or exp != exp or rep != rep:
            continue
        d = ts.date() if hasattr(ts, "date") else None
        if d is None or d > today:
            continue
        hour = getattr(ts, "hour", 0)
        after = None if (hour == 0 and getattr(ts, "minute", 0) == 0) else hour >= 12
        sur = r.get("Surprise(%)")
        out.append(Report(d, float(exp), float(rep), float(sur) if sur == sur and sur is not None else None, after))
        if len(out) >= MAX_REPORTS:
            break
    return out


def parse_revisions(trend: pd.DataFrame | None, revs: pd.DataFrame | None) -> Revisions:
    """Yahoo's `eps_trend` and `eps_revisions` -> the current quarter's estimate moves."""
    out = Revisions()

    def cell(df, col):
        try:
            v = df.loc["0q", col]
        except Exception:  # noqa: BLE001 - a missing row or column means no figure
            return None
        return None if v is None or v != v else float(v)

    if trend is not None and len(trend):
        out.current, out.d30, out.d90 = cell(trend, "current"), cell(trend, "30daysAgo"), cell(trend, "90daysAgo")
    if revs is not None and len(revs):
        out.up30 = int(cell(revs, "upLast30days") or 0)
        out.down30 = int(cell(revs, "downLast30days") or cell(revs, "downLast30Days") or 0)
    return out


def reaction_moves(reports: list[Report], closes: pd.Series, limit: int = 8) -> list[tuple[Report, float]]:
    """The price move the market gave each report: close before it to close after it (after-close reports move
    the next day, before-open ones the same day). `closes` is daily closes indexed by date."""
    if closes is None or not len(closes):
        return []
    s = closes.dropna()
    s.index = [i.date() if hasattr(i, "date") else i for i in s.index]
    days = list(s.index)
    out = []
    for r in reports[:limit]:
        if r.after_close is False:  # before the open: the report day's close against the day before
            after = next((i for i, d in enumerate(days) if d >= r.date), None)
            before = after - 1 if after else None
        else:  # after the close (or unknown, which is usually after): the next day's close against the report day
            before = next((i for i in range(len(days) - 1, -1, -1) if days[i] <= r.date), None)
            after = before + 1 if before is not None and before + 1 < len(days) else None
        if before is None or after is None or before < 0:
            continue
        out.append((r, float(s.iloc[after] / s.iloc[before] - 1)))
    return out


@ttl_cache(6 * 3600)
def company(ticker: str) -> Company:
    """Everything the screen needs for one company (three Yahoo calls). Never touches the database."""
    t = _t(ticker)
    reports = parse_earnings_dates(_safe(lambda: t.get_earnings_dates(limit=28)))
    revs = parse_revisions(_safe(lambda: t.eps_trend), _safe(lambda: t.eps_revisions))
    hist = _safe(lambda: t.history(period="3y", interval="1d", auto_adjust=True))
    closes = hist["Close"] if hist is not None and len(hist) and "Close" in hist else None
    return Company(ticker, reports, revs, reaction_moves(reports, closes))


# ------------------------------------------------------------------------------------------------- the screen

COLUMNS = ["date", "session", "ticker", "company", "market_cap", "eps_forecast", "analysts", "odds", "label",
           "record", "last4", "avg_surprise", "est_change_30d", "revisions", "usual_move", "beat_move",
           "up_after_beat", "why", "reports"]


@dataclass
class Screen:
    rows: pd.DataFrame
    base_rate: float
    check: pd.DataFrame
    asked: int = 0
    note: str = ""
    after_beat: dict = field(default_factory=dict)  # {"beats", "rose", "avg_move"} pooled over the screen


def after_beat_stats(companies: list[Company]) -> dict:
    """How the price moved after past beats, pooled: did a beat mean a rise?"""
    moves = [m for c in companies for rep, m in c.moves if rep.beat]
    if not moves:
        return {}
    return {"beats": len(moves), "rose": sum(1 for m in moves if m > 0) / len(moves),
            "avg_move": float(pd.Series(moves).mean())}


def pooled_rate(companies: list[Company], lookback: int = 12) -> float:
    beats = [r.beat for c in companies for r in c.reports[:lookback]]
    return sum(beats) / len(beats) if len(beats) >= 40 else BASE_RATE


def walk_forward(companies: list[Company], base: float, min_history: int = 6) -> pd.DataFrame:
    """The record part of the odds, worked out before each past report from the reports before it only,
    against what then happened. One row per odds band: band, reports, beat (share that beat)."""
    rows = []
    for c in companies:
        beats = [r.beat for r in c.reports]  # newest first
        for i in range(len(beats) - min_history):
            prior = beats[i + 1:]
            rows.append((record_odds(prior, base), beats[i]))
    if not rows:
        return pd.DataFrame(columns=["band", "reports", "beat", "predicted"])
    df = pd.DataFrame(rows, columns=["p", "beat"])
    df["band"] = df["p"].map(label_for)
    order = [name for _, name in LABELS]
    out = (df.groupby("band").agg(reports=("beat", "size"), beat=("beat", "mean"), predicted=("p", "mean"))
           .reindex(order).dropna(subset=["reports"]).reset_index())
    out["reports"] = out["reports"].astype(int)
    return out


def _row(r: dict, c: Company, base: float) -> dict:
    o = odds(c, base)
    beats = [x.beat for x in c.reports]
    sur = [x.surprise_pct for x in c.reports[:8] if x.surprise_pct is not None]
    after_beats = [m for rep, m in c.moves if rep.beat]
    rv = c.revisions
    return {**{k: r.get(k) for k in ("date", "session", "ticker", "company", "market_cap", "eps_forecast", "analysts")},
            "odds": o["odds"], "label": label_for(o["odds"]),
            "record": f"{sum(beats[:12])} of {len(beats[:12])}" if beats else "—",
            "last4": " ".join("✓" if b else "✗" for b in beats[:4]) or "—",
            "avg_surprise": float(pd.Series(sur).median()) / 100 if sur else None,
            "est_change_30d": rv.change_30d,
            "revisions": f"{rv.up30}↑ {rv.down30}↓" if (rv.up30 or rv.down30) else "none",
            "usual_move": float(pd.Series([abs(m) for _, m in c.moves]).mean()) if c.moves else None,
            "beat_move": float(pd.Series(after_beats).mean()) if after_beats else None,
            "up_after_beat": f"{sum(1 for m in after_beats if m > 0)} of {len(after_beats)}" if after_beats else "—",
            "why": o["why"], "reports": len(c.reports)}


def run(calendar: pd.DataFrame, min_cap: float = 2e9, limit: int = 60, min_analysts: int = 2,
        progress=None) -> Screen:
    """Score every company in `calendar` (market_calendar.earnings_calendar output) worth at least `min_cap`
    dollars, biggest `limit` of them. Market-wide: what anyone owns plays no part in it."""
    empty = pd.DataFrame(columns=COLUMNS)
    if calendar is None or not len(calendar):
        return Screen(empty, BASE_RATE, walk_forward([], BASE_RATE), 0, "No earnings calendar to screen.")
    # the analyst count only comes from Nasdaq; when only Yahoo answered, a forecast shows analysts cover it
    covered = calendar["analysts"].fillna(0) >= min_analysts
    unknown = calendar["analysts"].isna() & calendar["eps_forecast"].notna()
    pool = calendar[(calendar["market_cap"].fillna(0) >= min_cap) & (covered | unknown)]
    pool = pool.sort_values("market_cap", ascending=False).drop_duplicates("ticker").head(limit)
    if _offline() or not len(pool):
        return Screen(empty, BASE_RATE, walk_forward([], BASE_RATE), len(pool),
                      "Offline mode is on." if _offline() else "No company of this size reports in this window.")
    tickers = list(pool["ticker"])
    done = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for i, c in enumerate(ex.map(lambda t: _safe(lambda: company(t), Company(t)), tickers)):
            done.append(c)
            if progress:
                progress(i + 1, len(tickers), c.ticker)
    base = pooled_rate(done)
    by = {c.ticker: c for c in done}
    rows = [_row(r, by[r["ticker"]], base) for r in pool.to_dict("records")]
    df = pd.DataFrame(rows, columns=COLUMNS)
    df = df.sort_values(["odds", "market_cap"], ascending=[False, False]).reset_index(drop=True)
    no_hist = int((df["reports"] == 0).sum())
    note = f"{no_hist} had no past reports on Yahoo and sit at the average odds." if no_hist else ""
    return Screen(df, base, walk_forward(done, base), len(pool), note, after_beat_stats(done))


def summary_lines(sc: Screen, top: int = 10) -> list[str]:
    """Plain text for the CLI and a phone message."""
    out = [f"Earnings beat screen: {len(sc.rows)} US companies reporting soon. "
           f"Across them, {sc.base_rate:.0%} of past reports beat the estimate."]
    ab = sc.after_beat
    if ab:
        out.append(f"But a beat is not a rise: the shares went up the next day after {ab['rose']:.0%} of "
                   f"{ab['beats']} recent beats (average move {ab['avg_move']:+.1%}).")
    for r in sc.rows.head(top).to_dict("records"):
        when = r["date"].strftime("%a %d %b") if isinstance(r["date"], (date, datetime)) else str(r["date"])
        move = f", moved {r['usual_move']:.1%} on a usual report day" if r["usual_move"] is not None else ""
        out.append(f"{r['ticker']:<6} {when}  {r['odds']:.0%} {r['label'].lower()} ({r['why']}){move}")
    return out
