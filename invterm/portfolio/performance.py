"""Snapshots, benchmark tracking and portfolio performance (actual only).

Hypothetical trades never enter these numbers; their statistics live in
`invterm.trades`.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from invterm.db import models as m
from invterm.db.session import get_setting
from invterm.portfolio.valuation import PortfolioValuation
from invterm.providers.base import ProviderError


def take_snapshot(s: Session, v: PortfolioValuation, on: date | None = None) -> m.PortfolioSnapshot | None:
    """Record today's value. A snapshot valued with synthetic sample prices never replaces a real one."""
    on = on or date.today()
    row = s.scalars(select(m.PortfolioSnapshot).where(m.PortfolioSnapshot.snapshot_date == on)).first()
    if v.uses_sample_data and row is not None and not (row.data_quality or {}).get("sample_data"):
        return row
    if len(v.holdings):
        h = v.holdings.assign(account=v.holdings["account"] if "account" in v.holdings else None)
        detail = h[["ticker", "account", "shares", "price", "currency", "value_base", "pl_base"]].to_dict("records")
        detail = [{k: (None if isinstance(x, float) and x != x else x) for k, x in d.items()} for d in detail]
    else:
        detail = []
    dq = {"stale_prices": int(v.holdings["stale"].sum()) if len(v.holdings) else 0, "issues": v.issues[:20],
          "sample_data": v.uses_sample_data}
    if row is None:
        row = m.PortfolioSnapshot(snapshot_date=on, total_value_base=v.total_base, cash_base=v.cash_base,
                                  invested_base=v.invested_base, unrealised_pl_base=v.unrealised_pl_base,
                                  realised_pl_base=v.realised_pl_base, base_currency=v.base_currency,
                                  detail={"holdings": detail}, data_quality=dq)
        s.add(row)
    else:  # same-day refresh replaces the intraday value (a snapshot is a measurement, not a decision)
        row.total_value_base, row.cash_base, row.invested_base = v.total_base, v.cash_base, v.invested_base
        row.unrealised_pl_base, row.realised_pl_base = v.unrealised_pl_base, v.realised_pl_base
        row.detail, row.data_quality, row.created_at = {"holdings": detail}, dq, datetime.now(timezone.utc)
    s.flush()
    return row


def usable_bars(df: pd.DataFrame | None) -> pd.DataFrame | None:
    """Price bars without the two faults the free sources have for London funds: a day with no trading whose
    single price is in the wrong currency (it is dropped when the next bar is back where it was), and early
    bars in another unit altogether (everything before a twenty-fold jump is dropped)."""
    if df is None or len(df) < 2:
        return df
    c = df["close"].astype(float)
    prev, nxt = c.shift(1), c.shift(-1)
    if {"open", "high", "low", "volume"} <= set(df.columns):
        flat = (df["high"] == df["low"]) & (df["open"] == df["close"]) & (df["volume"].fillna(0) == 0)
        back = nxt.isna() | ((nxt / prev - 1).abs() < 0.10)
        df = df[~(flat & back & ((c / prev - 1).abs() > 0.15))]
        c = df["close"].astype(float)
    jump = c / c.shift(1)
    broken = jump[(jump > 20) | (jump < 0.05)]
    return df[df.index >= broken.index[-1]] if len(broken) else df


def update_benchmarks(s: Session, ds, start: date | None = None, base: str = "GBP") -> dict[str, str]:
    """Store each benchmark's daily level, in its own currency and converted to `base` at each day's
    own exchange rate, so a GBP portfolio is compared like for like."""
    start = start or date.today() - timedelta(days=365 * 3)
    out = {}
    for name, b in get_setting(s, "benchmarks").items():
        try:
            df, prov, errs = ds.get_history(b["ticker"], start=start)
        except ProviderError as exc:
            out[name] = f"failed: {exc}"
            continue
        if df.empty:
            out[name] = f"no data ({'; '.join(errs)})"
            continue
        df = usable_bars(df)
        ccy = (prov.currency if prov else None) or b["currency"]
        level = df["adj_close"].fillna(df["close"])
        in_base, how = to_base_series(ds, level, ccy, base)
        recs = [dict(benchmark=name, proxy_ticker=b["ticker"], ts=ts.date(), close=float(r),
                     close_base=None if in_base is None or in_base.get(ts) != in_base.get(ts) else float(in_base[ts]),
                     source=prov.source if prov else "?")
                for ts, r in level.items()]
        st = sqlite_insert(m.BenchmarkLevel)
        s.execute(st.on_conflict_do_update(index_elements=["benchmark", "ts"],
                                           set_={"close": st.excluded.close, "close_base": st.excluded.close_base,
                                                 "source": st.excluded.source}), recs)
        out[name] = f"{len(recs)} bars to {df.index[-1].date()}" + (f" ({how})" if how else "")
    s.flush()
    return out


def to_base_series(ds, level: pd.Series, ccy: str, base: str = "GBP") -> tuple[pd.Series | None, str]:
    """Convert a price series to `base` using each day's own FX rate. Returns (series, note).
    If no FX history is available the series is converted at one current rate and the note says so:
    returns are then local-currency returns and the caller must label them."""
    if not ccy or ccy.upper() == base.upper():
        return level, ""
    try:
        fx = ds.fx_series(ccy, base, level.index[0].date() - timedelta(days=7))
        rate = fx.reindex(fx.index.union(level.index)).ffill().reindex(level.index)
        if rate.notna().sum() >= len(level) * 0.9:
            return level * rate.bfill(), ""
    except (ProviderError, AttributeError):
        pass
    try:
        return level * ds.fx_rate(ccy, base).rate, f"{ccy} converted at today's rate: currency moves not included"
    except ProviderError:
        return None, f"no {ccy}->{base} rate: local-currency only"


def benchmark_frame(s: Session, start: date | None = None, in_base: bool = True) -> pd.DataFrame:
    """Benchmark levels by date. With `in_base` (default) the base-currency level is used wherever it was
    stored, so every column is comparable with the GBP portfolio; `attrs["local"]` lists any that are not."""
    B = m.BenchmarkLevel
    q = select(B.ts, B.benchmark, B.close, B.close_base)
    if start:
        q = q.where(B.ts >= start)
    rows = s.execute(q).all()
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame.from_records(rows, columns=["ts", "benchmark", "close", "close_base"])
    local = []
    if in_base:
        for name, g in df.groupby("benchmark"):
            if g["close_base"].notna().mean() > 0.95:
                df.loc[g.index, "close"] = g["close_base"]
            else:
                local.append(name)
    out = df.pivot_table(index="ts", columns="benchmark", values="close").sort_index()
    out.attrs["local"] = local
    return out


def snapshot_series(s: Session, include_sample: bool = False) -> pd.DataFrame:
    """Recorded daily values. Snapshots valued with synthetic sample prices are left out unless asked for."""
    rows = s.scalars(select(m.PortfolioSnapshot).order_by(m.PortfolioSnapshot.snapshot_date)).all()
    rows = [r for r in rows if include_sample or not (r.data_quality or {}).get("sample_data")]
    return pd.DataFrame([{"date": r.snapshot_date, "total": r.total_value_base, "cash": r.cash_base,
                          "invested": r.invested_base} for r in rows]).set_index("date") if rows else pd.DataFrame()


def holdings_based_returns(s: Session, include_sample: bool = False) -> tuple[pd.Series, list[str]]:
    """Cumulative time-weighted return from the positions stored in each daily snapshot.

    Each day's return is what YESTERDAY's positions earned by today (cash earns nothing):
        r_t = sum_i shares_i,t-1 x (unit value_i,t - unit value_i,t-1) / total_t-1
    with unit value = position value in GBP / shares, so price and currency moves both count.
    Money paid in or taken out, and shares bought or sold between two snapshots, change the next day's
    weights but never appear as a gain or loss. That makes it correct without a record of every deposit.
    A holding sold completely between two snapshots contributes nothing for that last day (noted)."""
    rows = s.scalars(select(m.PortfolioSnapshot).order_by(m.PortfolioSnapshot.snapshot_date)).all()
    rows = [r for r in rows if (include_sample or not (r.data_quality or {}).get("sample_data"))
            and r.total_value_base]
    notes: list[str] = []
    if len(rows) < 2:
        return pd.Series(dtype=float), notes

    def units(r) -> dict[str, tuple[float, float]]:
        agg: dict[str, list[float]] = {}
        for d in (r.detail or {}).get("holdings", []):
            sh, val = d.get("shares"), d.get("value_base")
            if not sh or val is None or val != val:
                continue
            a = agg.setdefault(d["ticker"], [0.0, 0.0])
            a[0] += float(sh)
            a[1] += float(val)
        return {t: (sh, val / sh) for t, (sh, val) in agg.items() if sh > 0}

    dates, rets = [], []
    prev, prev_u = rows[0], units(rows[0])
    gone, splits = set(), set()
    for r in rows[1:]:
        cur_u = units(r)
        gain = 0.0
        for t, (sh, u0) in prev_u.items():
            if t not in cur_u:
                gone.add(t)
                continue
            sh1, u1 = cur_u[t]
            ratio = u1 / u0 if u0 else 1.0
            share_ratio = sh1 / sh if sh else 1.0
            # a share split shows as the unit value dropping by the factor the share count rose by
            if (ratio < 0.67 or ratio > 1.5) and abs(ratio * share_ratio - 1) < 0.2:
                u1 = u1 * share_ratio
                splits.add(t)
            gain += sh * (u1 - u0)
        rets.append(gain / prev.total_value_base)
        dates.append(r.snapshot_date)
        prev, prev_u = r, cur_u
    if gone:
        notes.append("holdings sold between snapshots are valued up to the last snapshot that held them: "
                     + ", ".join(sorted(gone)))
    if splits:
        notes.append("share splits detected and adjusted for: " + ", ".join(sorted(splits)))
    return pd.Series(np.cumprod(1 + np.array(rets)) - 1, index=dates), notes


def external_flows(s: Session, ds, base: str = "GBP") -> pd.Series:
    """Deposits (+) and withdrawals (-) in base currency, by date."""
    flows: dict[date, float] = {}
    for t in s.scalars(select(m.Transaction).where(m.Transaction.type.in_(["CASH_IN", "CASH_OUT"]))):
        if t.amount is None:
            continue
        try:
            amt = ds.convert(abs(t.amount), t.currency or base, base, t.ts.date())
        except ProviderError:
            continue
        d = t.ts.date()
        flows[d] = flows.get(d, 0.0) + (amt if t.type == "CASH_IN" else -amt)
    return pd.Series(flows, dtype=float).sort_index()


def time_weighted_returns(values: pd.Series, flows: pd.Series | None = None) -> pd.Series:
    """Cumulative TWR from a value series, neutralising external cash flows
    (flow assumed at the start of the day it is recorded)."""
    values = values.dropna()
    if len(values) < 2:
        return pd.Series(dtype=float)
    flows = (flows if flows is not None else pd.Series(dtype=float)).reindex(values.index, fill_value=0.0)
    r = []
    prev = values.iloc[0]
    for i in range(1, len(values)):
        v, f = values.iloc[i], flows.iloc[i]
        denom = prev + f
        r.append(v / denom - 1 if denom else 0.0)
        prev = v
    return pd.Series(np.cumprod(1 + np.array(r)) - 1, index=values.index[1:])


def period_returns(series: pd.Series) -> dict[str, float | None]:
    """series: price/index level. Returns 1m, 3m, YTD, 1y, since start."""
    s_ = series.dropna()
    if s_.empty:
        return {}
    s_.index = pd.to_datetime(s_.index)
    end = s_.index[-1]
    out = {}
    for label, start in (("1M", end - pd.DateOffset(months=1)), ("3M", end - pd.DateOffset(months=3)),
                         ("YTD", pd.Timestamp(end.year, 1, 1)), ("1Y", end - pd.DateOffset(years=1))):
        prior = s_[s_.index <= start]
        out[label] = float(s_.iloc[-1] / prior.iloc[-1] - 1) if len(prior) else None
    out["Since start"] = float(s_.iloc[-1] / s_.iloc[0] - 1)
    return out


def current_holdings_backtest(v: PortfolioValuation, ds, days: int = 365) -> pd.Series:
    """Value path of TODAY's holdings over the past `days` (hypothetical: assumes the same positions
    were held throughout and ignores trades). Uses dividend-adjusted prices and each day's own FX rate,
    the same basis as the benchmarks it is compared with."""
    if v.holdings.empty:
        return pd.Series(dtype=float)
    start = date.today() - timedelta(days=days + 10)  # a few extra days so a full one-year return exists
    cols: dict[str, pd.Series] = {}
    for _, r in v.holdings.iterrows():
        if not r.get("fx_to_base"):
            continue
        try:
            df, prov, _ = ds.get_history(r["ticker"], start=start)
        except ProviderError:
            continue
        if not len(df):
            continue
        df = usable_bars(df)
        level = df["adj_close"].fillna(df["close"])
        level = level / level.iloc[-1] * float(df["close"].iloc[-1])  # anchored to today's actual price
        ccy = (prov.currency if prov else None) or r["currency"]
        in_base, _ = to_base_series(ds, level, ccy, v.base_currency)
        if in_base is None:
            continue
        cols[r["ticker"]] = cols.get(r["ticker"], 0) + in_base * r["shares"]
    if not cols:
        return pd.Series(dtype=float)
    vals = pd.DataFrame(cols).sort_index().ffill().dropna(how="any")
    return vals.sum(axis=1) + v.cash_base


MIN_SNAPSHOTS = 20   # recorded days needed before the actual track record replaces the hypothetical one


def portfolio_track(s: Session) -> tuple[pd.Series, str, list[str]]:
    """The portfolio's actual cumulative return and how it was measured."""
    twr, notes = holdings_based_returns(s)
    if len(twr):
        return twr, "Portfolio (actual, time-weighted)", notes
    return pd.Series(dtype=float), "", notes


def benchmark_comparison(s: Session, ds, v: PortfolioValuation, days: int = 365) -> pd.DataFrame:
    """Table of period returns: portfolio (actual TWR if enough snapshots exist, else
    current-holdings backtest, labelled) vs each benchmark, all in the base currency.
    "Since start" runs from the same day in every row: the first day of the portfolio's own line."""
    rows = {}
    began = None
    twr, label, _ = portfolio_track(s)
    if len(twr) + 1 >= MIN_SNAPSHOTS:
        level = pd.concat([pd.Series([1.0], index=[pd.Timestamp(twr.index[0]) - pd.Timedelta(days=1)]),
                           pd.Series((1 + twr).to_numpy(), index=pd.to_datetime(twr.index))])
        rows[label] = period_returns(level)
        first = s.scalars(select(m.PortfolioSnapshot).order_by(m.PortfolioSnapshot.snapshot_date)).all()
        began = next((r.snapshot_date for r in first if r.total_value_base
                      and not (r.data_quality or {}).get("sample_data")), None)
    else:
        bt = current_holdings_backtest(v, ds, days)
        if len(bt):
            rows["Current holdings (hypothetical, held 1y)"] = period_returns(bt)
            began = pd.Timestamp(bt.index[0]).date()
    since = date.today() - timedelta(days=days + 10)
    bf = benchmark_frame(s, min(since, began - timedelta(days=10)) if began else since)
    for col in bf.columns:
        r = period_returns(bf[col])
        if began and r:
            lv = bf[col].dropna()
            before = lv[[d <= began for d in lv.index]]
            r["Since start"] = float(lv.iloc[-1] / (before.iloc[-1] if len(before) else lv.iloc[0]) - 1)
        rows[col + (" (local currency)" if col in bf.attrs.get("local", []) else "")] = r
    return pd.DataFrame(rows).T
