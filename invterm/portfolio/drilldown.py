"""The detail behind the portfolio tiles: how the value moved over a period, what moved it, how it compares
with the market, and what each account and holding has made since it was bought.

The period view replays the recorded purchases and sales, so money added is never counted as a gain, and puts
the same money into each benchmark on the same days. Unrecorded trades are estimated from the daily snapshots
and listed. Only if that is impossible does it follow the shares held today back through time instead: a
what-if, labelled as one, that never starts before the first day anything is known to have been held.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

import numpy as np
import pandas as pd

from invterm.portfolio import performance as perf
from invterm.providers.base import ProviderError

WHOLE = "Whole portfolio"
RANGES = ["1W", "1M", "3M", "6M", "YTD", "1Y", "3Y", "MAX"]
ACTUAL, HELD_TODAY = "your purchases replayed", "today's holdings followed back"
SHORT = {"Stocks & Shares ISA": "ISA", "General Investment": "GIA"}


def range_start(rng: str, today: date | None = None) -> date:
    today = today or date.today()
    if rng == "YTD":
        return date(today.year - 1, 12, 31)
    days = {"1W": 7, "1M": 30, "3M": 91, "6M": 182, "1Y": 365, "3Y": 1096, "MAX": 1827}.get(rng, 30)
    return today - timedelta(days=days)


def short(account: str) -> str:
    return SHORT.get(account, account)


def accounts_of(v) -> list[str]:
    return list(dict.fromkeys(v.holdings["account"])) if len(v.holdings) and "account" in v.holdings else []


def scoped(v, account: str | None) -> pd.DataFrame:
    h = v.holdings
    if not len(h) or not account or account == WHOLE:
        return h
    return h[h["account"] == account]


def account_cash(s, v) -> dict[str, float]:
    """Cash in each account, in the base currency at the rate the valuation used."""
    from invterm.portfolio.service import cash_balances

    out: dict[str, float] = {}
    for c in cash_balances(s):
        rate = 1.0 if c.currency == v.base_currency else (v.fx_used.get(c.currency) or {}).get("rate")
        if rate:
            out[c.account or "Main"] = out.get(c.account or "Main", 0.0) + float(c.amount or 0.0) * float(rate)
    return out


# --------------------------------------------------------------------------- the simple views
def today_moves(v, account: str | None = None) -> pd.DataFrame:
    """Each holding's move since the previous close and its share of the whole move, biggest first."""
    h = scoped(v, account)
    if not len(h):
        return pd.DataFrame()
    g = h.groupby("ticker", sort=False).agg(name=("name", "first"), value=("value_base", "sum"),
                                            day=("day_change_base", lambda x: x.sum(min_count=1))).reset_index()
    before = g["value"] - g["day"]
    g["day %"] = (g["day"] / before * 100).where(before > 0)
    base = float((g["value"] - g["day"].fillna(0)).sum())
    g["of the move (pp)"] = g["day"] / base * 100 if base else np.nan
    out = g.rename(columns={"value": "value £", "day": "today £"})
    return out.sort_values("today £", key=lambda x: x.abs(), ascending=False, na_position="last").reset_index(drop=True)


def since_bought(v, account: str | None = None) -> pd.DataFrame:
    """What each holding cost, what it is worth and the gain or loss since it was bought."""
    h = scoped(v, account)
    if not len(h):
        return pd.DataFrame()
    g = h.groupby("ticker", sort=False).agg(name=("name", "first"), cost=("cost_base", lambda x: x.sum(min_count=1)),
                                            value=("value_base", "sum"),
                                            pl=("pl_base", lambda x: x.sum(min_count=1))).reset_index()
    g["return %"] = (g["pl"] / g["cost"] * 100).where(g["cost"] > 0)
    total = g["pl"].abs().sum()
    g["share of gain/loss %"] = g["pl"].abs() / total * 100 if total else np.nan
    out = g.rename(columns={"cost": "cost £", "value": "value £", "pl": "gain/loss £"})
    return out.sort_values("gain/loss £", ascending=False, na_position="last").reset_index(drop=True)


def accounts_frame(s, v) -> pd.DataFrame:
    """One row per account: holdings, cash, total, today's move and the gain or loss since purchase."""
    cash = account_cash(s, v)
    names = list(dict.fromkeys(accounts_of(v) + list(cash)))
    rows = []
    for a in names:
        h = scoped(v, a)
        held = float(h["value_base"].sum()) if len(h) else 0.0
        day = h["day_change_base"].sum(min_count=1) if len(h) else np.nan
        pl = h["pl_base"].sum(min_count=1) if len(h) else np.nan
        cost = h["cost_base"].sum(min_count=1) if len(h) else np.nan
        total = held + cash.get(a, 0.0)
        before = held - (day if day == day else 0.0)
        rows.append({"account": a, "holdings £": held, "cash £": cash.get(a, 0.0), "total £": total,
                     "of portfolio %": total / v.total_base * 100 if v.total_base else np.nan,
                     "today £": day, "today %": day / before * 100 if day == day and before > 0 else np.nan,
                     "gain/loss £": pl, "return %": pl / cost * 100 if pl == pl and cost == cost and cost > 0 else np.nan})
    return pd.DataFrame(rows)


def cash_frame(s, v) -> pd.DataFrame:
    from invterm.portfolio.service import cash_balances

    rows = []
    for c in cash_balances(s):
        rate = 1.0 if c.currency == v.base_currency else (v.fx_used.get(c.currency) or {}).get("rate")
        rows.append({"account": c.account or "Main", "currency": c.currency, "amount": float(c.amount or 0.0),
                     f"in {v.base_currency}": float(c.amount or 0.0) * float(rate) if rate else np.nan})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- the period view
@dataclass
class Drill:
    scope: str
    rng: str
    start: date
    end: date
    values: pd.DataFrame            # each holding's value by day in base currency (today's shares)
    total: pd.Series                # their sum plus cash
    cash: float
    bench: dict[str, pd.Series] = field(default_factory=dict)   # each benchmark as "the same money invested in it"
    contrib: pd.DataFrame = field(default_factory=pd.DataFrame)
    stats: dict = field(default_factory=dict)
    recorded: pd.Series = field(default_factory=lambda: pd.Series(dtype=float))  # values the app saved each day
    notes: list[str] = field(default_factory=list)
    mode: str = HELD_TODAY          # ACTUAL when every holding in scope has a full purchase history
    pct: pd.Series = field(default_factory=lambda: pd.Series(dtype=float))        # return so far, in per cent
    bench_pct: dict[str, pd.Series] = field(default_factory=dict)
    put_in: pd.Series = field(default_factory=lambda: pd.Series(dtype=float))     # ACTUAL: money put in so far
    trades: pd.DataFrame = field(default_factory=pd.DataFrame)                    # ACTUAL: the trades in the period
    estimated: list[str] = field(default_factory=list)  # ACTUAL: trades never recorded, so estimated
    missing: list[str] = field(default_factory=list)   # which holdings lack purchase history (when not ACTUAL)

    @property
    def actual(self) -> bool:
        return self.mode == ACTUAL

    @property
    def ok(self) -> bool:
        return len(self.total) >= 2


def holding_values(v, ds, start: date, account: str | None = None) -> tuple[pd.DataFrame, list[str]]:
    """Value by day of each holding in scope, at today's share count. The last row is the live value."""
    h = scoped(v, account)
    cols: dict[str, pd.Series] = {}
    notes: list[str] = []
    for _, r in h.iterrows():
        if not r.get("fx_to_base") or r["value_base"] != r["value_base"]:
            notes.append(f"{r['ticker']}: left out, it has no price or exchange rate today")
            continue
        try:
            df, prov, _ = ds.get_history(r["ticker"], start=start - timedelta(days=10))
        except ProviderError as exc:
            notes.append(f"{r['ticker']}: no price history ({str(exc)[:60]})")
            continue
        if df is None or not len(df):
            notes.append(f"{r['ticker']}: no price history")
            continue
        df = perf.usable_bars(df)
        level = df["adj_close"].fillna(df["close"])
        level = level / level.iloc[-1] * float(df["close"].iloc[-1])  # anchored to the latest actual close
        in_base, how = perf.to_base_series(ds, level, (prov.currency if prov else None) or r["currency"],
                                           v.base_currency)
        if in_base is None:
            notes.append(f"{r['ticker']}: {how}")
            continue
        series = in_base * float(r["shares"])
        series.index = pd.to_datetime(series.index)
        cols[r["ticker"]] = cols[r["ticker"]].add(series, fill_value=0) if r["ticker"] in cols else series
    if not cols:
        return pd.DataFrame(), notes
    vals = pd.DataFrame(cols).sort_index().ffill().dropna(how="any")
    live = h.groupby("ticker")["value_base"].sum()
    today = pd.Timestamp(date.today())
    vals = vals[vals.index < today]
    vals.loc[today] = [float(live.get(c, np.nan)) for c in vals.columns]  # ends at what the tiles show
    return vals, notes


def _clip(series: pd.Series | pd.DataFrame, start: date):
    """From the last row on or before `start` (the opening level) to the end."""
    before = series[series.index <= pd.Timestamp(start)]
    first = before.index[-1] if len(before) else (series.index[0] if len(series) else None)
    return series[series.index >= first] if first is not None else series


def _stats(total: pd.Series, level: pd.Series | None = None) -> dict:
    """Figures for a period. `level` is the return index when money was added along the way (so a purchase
    is not mistaken for a gain); without it the value line itself is the index."""
    out = {"start £": float(total.iloc[0]), "end £": float(total.iloc[-1]),
           "change £": float(total.iloc[-1] - total.iloc[0]),
           "return %": float(total.iloc[-1] / total.iloc[0] - 1) * 100 if total.iloc[0] else None}
    total = total if level is None else level
    daily = total.pct_change().dropna()
    if len(daily):
        out["best day"] = (daily.idxmax().date(), float(daily.max()) * 100)
        out["worst day"] = (daily.idxmin().date(), float(daily.min()) * 100)
        dd = total / total.cummax() - 1
        out["biggest fall %"] = float(dd.min()) * 100
        out["biggest fall on"] = dd.idxmin().date()
        out["up days"] = int((daily > 0).sum())
        out["days"] = int(len(daily))
    if len(daily) >= 20:
        out["volatility %"] = float(daily.std() * np.sqrt(252)) * 100
    return out


def build_drill(s, ds, v, rng: str = "1M", account: str | None = None, today: date | None = None) -> Drill:
    """Everything the period view shows for the whole portfolio or one account."""
    from invterm.portfolio import report_card as rc

    from invterm.portfolio import history as hist

    today = today or date.today()
    scope = account if account and account != WHOLE else WHOLE
    start = range_start(rng, today)
    if len(v.holdings):
        rp = hist.replay(s, ds, v, None if scope == WHOLE else scope, today)
        if rp is not None:
            return _actual_drill(s, ds, v, rp, rng, scope, start, today)
    missing = [c.text for c in hist.coverage(s, None if scope == WHOLE else scope) if not c.complete]
    since = hist.held_since(s, None if scope == WHOLE else scope)
    if since and start < since < today:   # nothing was held before then, so there was nothing to gain
        start = since
    vals, notes = holding_values(v, ds, start, None if scope == WHOLE else scope)
    cash = float(v.cash_base or 0.0) if scope == WHOLE else account_cash(s, v).get(scope, 0.0)
    d = Drill(scope, rng, start, today, pd.DataFrame(), pd.Series(dtype=float), cash, notes=notes, missing=missing)
    if not len(vals):
        return d
    vals = _clip(vals, start)
    d.values, d.total = vals, vals.sum(axis=1) + cash
    if len(vals) and vals.index[0].date() > start + timedelta(days=7):
        d.notes.append(f"Prices for every holding only go back to {vals.index[0]:%d %b %Y}, so the period starts there.")
    d.start = vals.index[0].date()
    if not d.ok:
        return d
    d.stats = _stats(d.total)
    d.pct = (d.total / float(d.total.iloc[0]) - 1) * 100
    first, last = vals.iloc[0], vals.iloc[-1]
    names = dict(zip(v.holdings["ticker"], v.holdings["name"]))
    c = pd.DataFrame({"ticker": vals.columns, "name": [names.get(t) for t in vals.columns],
                      "start £": first.to_numpy(), "now £": last.to_numpy(), "change £": (last - first).to_numpy(),
                      "return %": ((last / first - 1) * 100).to_numpy()})
    c["added (pp)"] = c["change £"] / float(d.total.iloc[0]) * 100 if d.total.iloc[0] else np.nan
    d.contrib = c.sort_values("change £", ascending=False).reset_index(drop=True)
    levels, bnotes = rc.benchmark_levels(ds, d.start, v.base_currency)
    d.notes += bnotes
    for name, level in levels.items():
        level = _clip(level[level.index <= d.total.index[-1]], d.start)
        if len(level) < 2 or not level.iloc[0]:
            continue
        if level.index[-1] < d.total.index[-1]:  # no close yet today: carry the last one to the end of the line
            level = pd.concat([level, pd.Series([float(level.iloc[-1])], index=[d.total.index[-1]])])
        d.bench[name] = level / float(level.iloc[0]) * float(d.total.iloc[0])
        d.bench_pct[name] = (level / float(level.iloc[0]) - 1) * 100
        ret = float(level.iloc[-1] / level.iloc[0] - 1) * 100
        d.stats.setdefault("benchmarks", {})[name] = {
            "return %": ret, "gap (pp)": d.stats["return %"] - ret,
            "gap £": float(d.total.iloc[0]) * (d.stats["return %"] - ret) / 100}
    if scope == WHOLE:
        snaps = perf.snapshot_series(s)
        if len(snaps):
            rec = snaps["total"].copy()
            rec.index = pd.to_datetime(list(rec.index))
            d.recorded = rec[(rec.index >= pd.Timestamp(d.start)) & (rec.index < pd.Timestamp(today))].dropna()
    return d


def _actual_drill(s, ds, v, rp, rng: str, scope: str, start: date, today: date) -> Drill:
    """The period view built from recorded purchases: what was really held each day and what had been put in."""
    from invterm.portfolio import history as hist
    from invterm.portfolio import report_card as rc

    fresh = start <= rp.first  # the period reaches back to the first purchase: start from nothing
    vals = rp.values if fresh else _clip(rp.values, start)
    flows = rp.flows.reindex(vals.index).fillna(0.0).copy()
    if not fresh:
        flows.iloc[0] = 0.0  # what was held at the start is the opening value, not new money
    total, flow = vals.sum(axis=1), flows.sum(axis=1)
    opening = 0.0 if fresh else float(total.iloc[0])
    cash = float(v.cash_base or 0.0) if scope == WHOLE else account_cash(s, v).get(scope, 0.0)
    d = Drill(scope, rng, vals.index[0].date(), today, vals, total, cash, notes=list(rp.notes), mode=ACTUAL,
              estimated=list(rp.estimates))
    if len(total) < 2:
        return d
    twr = hist.time_weighted(total, flow)
    added = float(flow.sum())
    d.put_in = opening + flow.cumsum()
    at_work = d.put_in.cummax()   # the most you had in so far: what the gain is measured against
    d.pct = ((total - d.put_in) / at_work.where(at_work > 0) * 100).fillna(0.0)
    money = float(at_work.iloc[-1])
    change = float(total.iloc[-1]) - opening - added
    d.stats = _stats(total, 1 + twr)
    d.stats.update({"start £": opening, "put in £": added, "change £": change, "money £": money,
                    "return %": change / money * 100 if money else None,
                    "time-weighted %": float(twr.iloc[-1]) * 100, "fresh": fresh})
    names = dict(zip(v.holdings["ticker"], v.holdings["name"]))
    names.update({t: "sold, no longer held" for t in rp.sold})
    rows = []
    for t in vals.columns:
        o = 0.0 if fresh else float(vals[t].iloc[0])
        f = float(flows[t].sum())
        own = float((o + flows[t].cumsum()).max())
        ch = float(vals[t].iloc[-1]) - o - f
        if t in rp.sold and not o and not flows[t].abs().sum():
            continue   # sold before this period began
        rows.append({"ticker": t, "name": names.get(t), "start £": o, "put in £": f, "now £": float(vals[t].iloc[-1]),
                     "change £": ch, "return %": ch / own * 100 if own else np.nan})
    c = pd.DataFrame(rows)
    c["added (pp)"] = c["change £"] / money * 100 if money else np.nan
    d.contrib = c.sort_values("change £", ascending=False).reset_index(drop=True)
    tr = rp.trades
    d.trades = tr[[pd.Timestamp(x) >= vals.index[0] for x in tr["date"]]].reset_index(drop=True) if len(tr) else tr
    levels, bnotes = rc.benchmark_levels(ds, d.start, v.base_currency)
    d.notes += bnotes
    for name, level in levels.items():
        level = level[level.index <= total.index[-1]]
        if len(level) < 2:
            continue
        worth = hist.same_money_in(level, flow, opening)
        if not len(worth) or not worth.abs().sum():
            continue
        btwr = hist.time_weighted(worth, flow)
        d.bench[name] = worth
        d.bench_pct[name] = ((worth - d.put_in) / at_work.where(at_work > 0) * 100).fillna(0.0)
        gain = float(worth.iloc[-1]) - opening - added
        d.stats.setdefault("benchmarks", {})[name] = {
            "return %": gain / money * 100 if money else None, "worth £": float(worth.iloc[-1]), "gain £": gain,
            "time-weighted %": float(btwr.iloc[-1]) * 100,
            "gap (pp)": (change - gain) / money * 100 if money else None, "gap £": change - gain}
    return d


def headline(d: Drill) -> str:
    """One plain sentence for the top of the period view."""
    if not d.ok:
        return "There is not enough price history to draw this period yet."
    st = d.stats
    if d.actual:
        gain = f"{'up' if st['change £'] >= 0 else 'down'} £{abs(st['change £']):,.2f} ({st['return %']:+.1f}%)"
        if st.get("fresh"):
            who = (f"you have put in £{st['put in £']:,.2f}" if d.scope == WHOLE
                   else f"£{st['put in £']:,.2f} has gone into your {short(d.scope)}")
            line = (f"Since your first purchase on {d.start:%d %b %Y} {who} and it is worth "
                    f"£{st['end £']:,.2f}: {gain}")
        else:
            line = (f"Since {d.start:%d %b %Y} your "
                    f"{'holdings are' if d.scope == WHOLE else short(d.scope) + ' is'} {gain}")
            if st["put in £"] >= 0.005:
                line += f", after £{st['put in £']:,.2f} more went in"
            elif st["put in £"] <= -0.005:
                line += f", after £{-st['put in £']:,.2f} came out"
        b = st.get("benchmarks") or {}
        if b:
            name, x = next(iter(b.items()))
            line += (f". The same money in the {name} on the same days would have left you "
                     f"£{abs(x['gap £']):,.2f} {'worse' if x['gap £'] >= 0 else 'better'} off"
                     if abs(x["gap £"]) >= 0.005 else f". The same money in the {name} would have done the same")
        return line + "."
    who = "What you hold today" if d.scope == WHOLE else f"What your {short(d.scope)} holds today"
    line = (f"{who} is {'up' if st['change £'] >= 0 else 'down'} £{abs(st['change £']):,.2f} "
            f"({st['return %']:+.1f}%) since {d.start:%d %b %Y}")
    b = st.get("benchmarks") or {}
    if b:
        name, x = next(iter(b.items()))
        gap = x["gap (pp)"]
        line += (f", {abs(gap):.1f} points {'ahead of' if gap >= 0 else 'behind'} the {name} ({x['return %']:+.1f}%)"
                 if abs(gap) >= 0.05 else f", level with the {name} ({x['return %']:+.1f}%)")
    return line + ". This is a what-if, as if you had held all of it throughout, not what you made."
