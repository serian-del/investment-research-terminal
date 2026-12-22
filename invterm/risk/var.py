"""Portfolio risk in depth (the PORT risk tabs): value at risk, replays of past crashes on today's holdings,
and what-if shocks.

Everything is measured in pounds. A US share is converted at each day's exchange rate, so a move in the
pound counts as risk (the Performance page's quick figure leaves currency out). The functions here are pure:
they take prices and positions and return tables, so they are tested without a network.

What these numbers are not: forecasts. Value at risk says how bad an ordinary bad day has been, not how bad
the worst day can be; a crash replay says what the same price moves would do to today's holdings.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

import numpy as np
import pandas as pd

from invterm.providers.markets import INDEX_US_WEIGHT, is_fund, tracked_index

FX_TICKER = "GBPUSD=X"       # dollars per pound
MARKET = "^GSPC"
# what stands in for a fund in a crash that happened before the fund existed (all quoted in dollars)
PROXY_FOR_INDEX = {"S&P 500": "^GSPC", "NASDAQ-100": "^NDX", "FTSE All-World": "ACWI", "MSCI World": "ACWI",
                   "FTSE 100": "^FTSE", "FTSE 250": "^FTMC", "Emerging Markets": "EEM", "Japan": "^N225",
                   "STOXX 600": "^STOXX", "Developed Europe": "^STOXX", "Europe ex UK": "^STOXX"}
PROXY_CCY = {"^FTSE": "GBP", "^FTMC": "GBP", "^N225": "JPY", "^STOXX": "EUR"}
DEFAULT_PROXY = "ACWI"


@dataclass
class Position:
    ticker: str
    name: str
    value: float              # pounds
    currency: str             # the currency the line is quoted in
    usd_share: float = 0.0    # how much of what it owns is priced in dollars (1.0 for a US share)
    fund: bool = False
    sector: str = ""
    proxy: str = DEFAULT_PROXY


def positions_from(holdings: pd.DataFrame) -> list[Position]:
    """Valuation rows -> positions, one per ticker (the same ticker in two accounts is added up)."""
    if holdings is None or not len(holdings):
        return []
    out: dict[str, Position] = {}
    for r in holdings.to_dict("records"):
        v = r.get("value_base")
        t = r.get("ticker")
        if not t or v is None or v != v or v <= 0:
            continue
        if t in out:
            out[t].value += float(v)
            continue
        name = r.get("name") or ""
        ccy = (r.get("currency") or "GBP").upper().replace("GBX", "GBP")
        fund = is_fund(name)
        idx = tracked_index(name) if fund else None
        usd = 1.0 if ccy == "USD" else float(INDEX_US_WEIGHT.get(idx, 0.0)) if idx else 0.0
        sector = r.get("sector")
        out[t] = Position(t, name, float(v), ccy, usd, fund, sector if isinstance(sector, str) else "",
                          PROXY_FOR_INDEX.get(idx, DEFAULT_PROXY) if fund else MARKET)
    return list(out.values())


def to_gbp(prices: pd.Series, currency: str, gbpusd: pd.Series | None) -> pd.Series:
    """A price series in pounds. Only dollar lines are converted: others are left as quoted (for a euro or yen
    proxy that understates currency moves, and the page says so)."""
    prices = prices.dropna()
    if currency.upper() != "USD" or gbpusd is None or not len(gbpusd):
        return prices
    fx = gbpusd.dropna()
    fx = fx[~fx.index.duplicated()].sort_index().reindex(prices.index, method="ffill").bfill()
    return prices / fx


def returns_frame(prices: dict[str, pd.Series], positions: list[Position], gbpusd: pd.Series | None,
                  days: int = 750) -> pd.DataFrame:
    """Daily returns in pounds for each position, over the last `days` sessions."""
    cols = {}
    for p in positions:
        s = prices.get(p.ticker)
        if s is None or len(s) < 40:
            continue
        s = s[~s.index.duplicated()].sort_index()
        cols[p.ticker] = to_gbp(s, p.currency, gbpusd)
    if not cols:
        return pd.DataFrame()
    px = pd.DataFrame(cols).sort_index().ffill(limit=3)
    return px.pct_change(fill_method=None).dropna(how="all").tail(days)


@dataclass
class VarReport:
    total: float = 0.0
    covered: float = 0.0             # pounds of holdings that had enough price history
    days: int = 0
    var: dict = field(default_factory=dict)        # (confidence, horizon days) -> pounds
    shortfall: dict = field(default_factory=dict)  # confidence -> pounds: the average of the days beyond VaR
    normal_var95: float | None = None              # the textbook bell-curve figure, for comparison
    volatility: float | None = None                # a year
    worst_day: tuple | None = None                 # (date, pounds)
    best_day: tuple | None = None
    contributions: pd.DataFrame | None = None      # per holding: share of value against share of risk
    pnl: pd.Series | None = None                   # daily pounds, today's holdings on past prices
    notes: list[str] = field(default_factory=list)


def var_report(rets: pd.DataFrame, positions: list[Position]) -> VarReport:
    rep = VarReport(total=sum(p.value for p in positions))
    if rets is None or rets.empty or len(rets) < 60:
        rep.notes.append("Not enough price history yet to measure risk (about three months of prices are needed).")
        return rep
    val = pd.Series({p.ticker: p.value for p in positions if p.ticker in rets.columns})
    missing = [p.ticker for p in positions if p.ticker not in rets.columns]
    if missing:
        rep.notes.append("Left out for lack of price history: " + ", ".join(missing) + ".")
    r = rets[val.index].fillna(0.0)
    pnl = (r * val).sum(axis=1)
    rep.covered, rep.days, rep.pnl = float(val.sum()), len(pnl), pnl
    for conf in (95, 99):
        one = float(max(-np.percentile(pnl, 100 - conf), 0.0))
        rep.var[(conf, 1)] = one
        rep.var[(conf, 10)] = one * 10 ** 0.5
        tail = pnl[pnl <= -one]
        rep.shortfall[conf] = float(-tail.mean()) if len(tail) else one
    sd = float(pnl.std())
    rep.normal_var95 = max(1.645 * sd - float(pnl.mean()), 0.0)
    rep.volatility = sd * 252 ** 0.5 / rep.covered if rep.covered else None
    rep.worst_day = (pnl.idxmin(), float(pnl.min()))
    rep.best_day = (pnl.idxmax(), float(pnl.max()))
    var_p = float(pnl.var())
    rows = []
    for t in val.index:
        cov = float((r[t] * val[t]).cov(pnl)) if var_p else 0.0
        rows.append({"ticker": t, "value": float(val[t]), "weight_pct": float(val[t] / rep.covered * 100),
                     "risk_pct": cov / var_p * 100 if var_p else None,
                     "volatility_pct": float(r[t].std() * 252 ** 0.5 * 100)})
    rep.contributions = pd.DataFrame(rows).sort_values("risk_pct", ascending=False).reset_index(drop=True)
    rep.notes.append(f"Based on {rep.days} trading days of prices for what you hold today, in pounds, currency "
                     "moves included. The 10-day figure scales the 1-day one by the square root of ten.")
    return rep


# --------------------------------------------------------------------------- past crashes on today's holdings
@dataclass(frozen=True)
class Event:
    name: str
    start: date
    end: date
    what: str


EVENTS = [
    Event("Financial crisis", date(2008, 9, 12), date(2009, 3, 9), "Lehman's collapse to the market low"),
    Event("Covid crash", date(2020, 2, 19), date(2020, 3, 23), "Five weeks from record high to the low"),
    Event("2022 rate shock", date(2022, 1, 3), date(2022, 10, 12), "Inflation and the fastest rate rises in 40 years"),
    Event("August 2024 unwind", date(2024, 7, 16), date(2024, 8, 5), "Yen carry trades and AI shares sold together"),
    Event("April 2025 tariff shock", date(2025, 2, 19), date(2025, 4, 8), "US tariffs announced; shares and the dollar fell"),
]


def window_return(prices: pd.Series | None, start: date, end: date, slack_days: int = 6) -> float | None:
    """Price change from the last close on or before `start` to the last on or before `end`; None when the
    series does not reach back to the start."""
    if prices is None or not len(prices):
        return None
    s = prices.dropna()
    s = s[~s.index.duplicated()].sort_index()
    a = s[s.index <= pd.Timestamp(start)]
    b = s[s.index <= pd.Timestamp(end)]
    if not len(a) or not len(b) or (pd.Timestamp(start) - a.index[-1]).days > slack_days:
        return None
    return float(b.iloc[-1] / a.iloc[-1] - 1)


def stress_table(positions: list[Position], prices: dict[str, pd.Series], gbpusd: pd.Series | None,
                 events: list[Event] = EVENTS) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(one row per event, one row per event and holding). A holding younger than the event is replaced by
    the index it tracks (or a world index), and the row says so."""
    total = sum(p.value for p in positions)
    summary, detail = [], []
    for ev in events:
        loss, stand_ins, skipped = 0.0, [], []
        for p in positions:
            used, ccy = p.ticker, p.currency
            own = prices.get(p.ticker)
            r = window_return(to_gbp(own, ccy, gbpusd) if own is not None else None, ev.start, ev.end)
            if r is None:
                used, ccy = p.proxy, PROXY_CCY.get(p.proxy, "USD")
                px = prices.get(used)
                r = window_return(to_gbp(px, ccy, gbpusd) if px is not None else None, ev.start, ev.end)
                if r is None:
                    skipped.append(p.ticker)
                    continue
                stand_ins.append(p.ticker)
            pounds = p.value * r
            loss += pounds
            detail.append({"event": ev.name, "ticker": p.ticker, "measured_with": used, "move_pct": r * 100,
                           "pounds": pounds})
        fx = window_return(gbpusd, ev.start, ev.end)
        summary.append({"event": ev.name, "from": ev.start, "to": ev.end, "what": ev.what, "pounds": loss,
                        "pct": loss / total * 100 if total else None,
                        "pound_vs_dollar_pct": None if fx is None else fx * 100,
                        "stand_ins": ", ".join(stand_ins), "skipped": ", ".join(skipped)})
    return pd.DataFrame(summary), pd.DataFrame(detail)


def worst_days(rets: pd.DataFrame, positions: list[Position], n: int = 15) -> pd.DataFrame:
    """The `n` worst days for today's holdings: the date, the loss in pounds and percent, and what each
    holding added to it."""
    if rets is None or rets.empty:
        return pd.DataFrame()
    val = pd.Series({p.ticker: p.value for p in positions if p.ticker in rets.columns})
    if val.empty or not float(val.sum()):
        return pd.DataFrame()
    each = rets[val.index].fillna(0.0) * val
    total = each.sum(axis=1)
    worst = total.nsmallest(n).index
    out = each.loc[worst].copy()
    out.insert(0, "pct", total.loc[worst] / float(val.sum()) * 100)
    out.insert(0, "pounds", total.loc[worst])
    out.insert(0, "date", [d.date() for d in worst])
    return out.reset_index(drop=True)


def event_path(positions: list[Position], prices: dict[str, pd.Series], gbpusd: pd.Series | None, ev: Event,
               after_days: int = 365) -> pd.Series:
    """Today's holdings followed day by day through a past event and the year after it: percent change from
    the day before it began. A holding that did not exist then is replaced by the index it tracks, as in
    `stress_table`; one with no usable history is left out."""
    start, stop = pd.Timestamp(ev.start), pd.Timestamp(ev.end) + pd.Timedelta(days=after_days)
    parts, weight = [], 0.0
    for p in positions:
        for used, ccy in ((p.ticker, p.currency), (p.proxy, PROXY_CCY.get(p.proxy, "USD"))):
            px = prices.get(used)
            if px is None or window_return(px, ev.start, ev.end) is None:
                continue
            s = to_gbp(px, ccy, gbpusd).dropna()
            s = s[~s.index.duplicated()].sort_index()
            base = s[s.index <= start]
            s = s[(s.index >= base.index[-1]) & (s.index <= stop)] if len(base) else s.iloc[0:0]
            if len(s) > 1:
                parts.append((s / s.iloc[0]) * p.value)
                weight += p.value
            break
    if not parts or not weight:
        return pd.Series(dtype=float)
    total = pd.concat(parts, axis=1).sort_index().ffill().dropna().sum(axis=1)
    return (total / weight - 1) * 100


# --------------------------------------------------------------------------- what-if shocks
@dataclass(frozen=True)
class Scenario:
    name: str
    market_pct: float = 0.0                 # move in world share markets
    pound_pct: float = 0.0                  # pound against the dollar (+ = stronger pound)
    sector_pct: dict = field(default_factory=dict)   # single stocks in a sector move by this instead
    what: str = ""


SCENARIOS = [
    Scenario("Shares fall 20%", -20, 0, {}, "An ordinary bear market in world shares"),
    Scenario("AI and chip shares halve", -12, 0, {"Technology": -50},
             "Technology shares you hold directly fall 50%, and they drag the indices down 12%"),
    Scenario("Pound jumps 10%", 0, 10, {}, "Your dollar assets are worth less in pounds; prices unchanged"),
    Scenario("Pound drops 10%", 0, -10, {}, "Your dollar assets are worth more in pounds; prices unchanged"),
    Scenario("2022 again", -25, -10, {"Technology": -45}, "Shares down a quarter, tech down 45%, pound down 10%"),
]


def betas(rets: pd.DataFrame, market: pd.Series | None) -> dict[str, float]:
    """How far each holding has moved for each 1% in the market (weekly, so time zones do not blur it)."""
    if rets is None or rets.empty or market is None or not len(market):
        return {}
    mk = market[~market.index.duplicated()].sort_index().pct_change(fill_method=None)
    wk_m = (1 + mk.fillna(0)).resample("W-FRI").prod() - 1
    out = {}
    for t in rets.columns:
        wk = (1 + rets[t].fillna(0)).resample("W-FRI").prod() - 1
        d = pd.concat([wk, wk_m], axis=1, sort=True).dropna()
        if len(d) >= 26 and d.iloc[:, 1].var() > 0:
            out[t] = float(np.clip(d.iloc[:, 0].cov(d.iloc[:, 1]) / d.iloc[:, 1].var(), 0.0, 3.0))
    return out


def shock(positions: list[Position], sc: Scenario, beta: dict[str, float] | None = None) -> pd.DataFrame:
    """Each holding's value after a scenario. Price move: the sector figure for a single stock in a named
    sector, otherwise its sensitivity to the market times the market move. Then the dollar part is revalued
    at the new exchange rate."""
    beta = beta or {}
    rows = []
    for p in positions:
        if not p.fund and p.sector in sc.sector_pct:
            move, how = sc.sector_pct[p.sector], f"{p.sector} shock"
        else:
            b = 1.0 if p.fund else beta.get(p.ticker, 1.0)
            move, how = b * sc.market_pct, ("tracks the market" if p.fund else f"{b:.1f}x the market")
        fx_factor = p.usd_share / (1 + sc.pound_pct / 100) + (1 - p.usd_share)
        after = p.value * (1 + move / 100) * fx_factor
        rows.append({"ticker": p.ticker, "now": p.value, "price_move_pct": move, "how": how,
                     "dollar_share_pct": p.usd_share * 100, "after": after, "pounds": after - p.value})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- data access for the page
def load_prices(ds, positions: list[Position], long: bool = True) -> tuple[dict[str, pd.Series], pd.Series | None]:
    """Close prices for every holding, each stand-in index and the pound, back to 2007 when `long`."""
    from invterm.providers.base import ProviderError

    start = date(2007, 6, 1) if long else date.today() - timedelta(days=1200)
    want = list(dict.fromkeys([p.ticker for p in positions] + [p.proxy for p in positions] + [MARKET, FX_TICKER]))
    out: dict[str, pd.Series] = {}
    for t in want:
        try:
            df, _, _ = ds.get_history(t, start=start)
        except ProviderError:
            continue
        if df is None or not len(df):
            continue
        s = df["adj_close"].fillna(df["close"]) if "adj_close" in df else df["close"]
        s.index = pd.DatetimeIndex(pd.to_datetime(s.index)).tz_localize(None) if getattr(s.index, "tz", None) \
            else pd.DatetimeIndex(pd.to_datetime(s.index))
        out[t] = s.astype(float)
    return out, out.get(FX_TICKER)
