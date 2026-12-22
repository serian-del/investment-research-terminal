"""What if I add £X? The effect of new money on the mix before anything is bought.

Give it an amount and where the money would go (existing holdings, a new ticker, or the split the
contribution planner suggests). It returns the portfolio before and after: each holding's share, the
look-through US weighting, regions and sectors, single-stock size against your limit, and cash.
Nothing is bought or recorded: this is arithmetic on today's valuation.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from invterm.providers.markets import INDEX_US_WEIGHT, is_fund, region_for, tracked_index
from invterm.risk.portfolio_risk import exposures

US_KEYS = ("US", "USA", "United States", "North America")


@dataclass
class WhatIf:
    amount: float
    base: str
    total_before: float
    total_after: float
    cash_before: float
    cash_after: float
    holdings: pd.DataFrame            # ticker, name, before, added, after, before %, after %, change (pp)
    regions: pd.DataFrame             # region, before %, after %, change (pp)
    sectors: pd.DataFrame
    us_before: float                  # look-through, % of the whole portfolio including cash
    us_after: float
    top_before: tuple[str, float] | None
    top_after: tuple[str, float] | None
    stock_limit: float
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def describe_new(ds, ticker: str) -> dict:
    """Name, sector, country and currency for a ticker that is not held yet (best effort)."""
    ticker = ticker.strip().upper()
    out = {"ticker": ticker, "name": None, "sector": None, "country": None, "currency": None,
           "region": region_for(ticker)}
    try:
        f, _ = ds.get_fundamentals(ticker)
    except Exception:  # noqa: BLE001 - an unknown ticker still gets a row, marked unclassified
        f = None
    profile = getattr(f, "profile", None) or {}
    for k in ("name", "sector", "country", "currency"):
        out[k] = profile.get(k) or out[k]
    if not out["name"]:  # funds have no company profile on Yahoo: the quote still carries the fund's name
        try:
            from invterm.terminal.security import info

            inf = info(ticker) or {}
            out["name"] = inf.get("longName") or inf.get("shortName")
        except Exception:  # noqa: BLE001
            pass
    if not out["name"]:
        out["region"] = None  # nothing known about it: do not guess a region from the ticker's shape
    return out


def _frame(ex_before: dict, ex_after: dict, dim: str, label: str) -> pd.DataFrame:
    b, a = ex_before.get(dim, {}) or {}, ex_after.get(dim, {}) or {}
    keys = sorted(set(b) | set(a), key=lambda k: -(a.get(k, 0.0)))
    df = pd.DataFrame({label: keys, "before %": [b.get(k, 0.0) for k in keys], "after %": [a.get(k, 0.0) for k in keys]})
    df["change (pp)"] = df["after %"] - df["before %"]
    return df


def us_weight(hold: pd.DataFrame, total: float) -> float:
    """Look-through US share of the whole portfolio (cash counts as not US), in percent."""
    if hold is None or hold.empty or not total:
        return 0.0
    us = 0.0
    for _, r in hold.iterrows():
        val = r.get("value_base")
        if val is None or val != val:
            continue
        name = r.get("name")
        if is_fund(name):
            us += float(val) * INDEX_US_WEIGHT.get(tracked_index(name) or "", 0.0)
        elif r.get("region") in US_KEYS or r.get("country") in US_KEYS:
            us += float(val)
    return us / total * 100


def split_evenly(amount: float, tickers: list[str]) -> dict[str, float]:
    tickers = [t.strip().upper() for t in tickers if t and t.strip()]
    return {t: amount / len(tickers) for t in dict.fromkeys(tickers)} if tickers else {}


def what_if(valuation, allocation: dict[str, float], amount: float | None = None, ds=None,
            stock_limit: float = 15.0) -> WhatIf:
    """`allocation` maps ticker -> pounds going into it. `amount` is the money added in total; anything
    not allocated stays as cash. Tickers not held yet are looked up through `ds`."""
    alloc = {t.strip().upper(): float(v) for t, v in (allocation or {}).items() if v and float(v) > 0}
    placed = sum(alloc.values())
    amount = placed if amount is None else float(amount)
    if amount <= 0:
        raise ValueError("enter the amount you are adding (nothing is assumed)")
    if placed > amount + 0.005:
        raise ValueError(f"the split adds up to £{placed:,.2f}, more than the £{amount:,.2f} being added")
    h = valuation.holdings if valuation.holdings is not None else pd.DataFrame()
    cols = ["ticker", "name", "value_base", "sector", "country", "region", "currency", "category", "account"]
    before = (h[[c for c in cols if c in h]].copy() if len(h) else pd.DataFrame(columns=cols))
    for c in cols:
        if c not in before:
            before[c] = None
    after = before.copy()
    notes, warnings = [], []
    held = set(before["ticker"]) if len(before) else set()
    for t, add in alloc.items():
        if t in held:
            idx = after.index[after["ticker"] == t]
            share = after.loc[idx, "value_base"].fillna(0.0)
            tot = float(share.sum())
            # a holding kept in two accounts: the new money is spread in proportion
            after.loc[idx, "value_base"] = share + (add * share / tot if tot else add / len(idx))
        else:
            info = describe_new(ds, t) if ds is not None else {"ticker": t, "name": None, "region": region_for(t)}
            if not info.get("name"):
                notes.append(f"{t}: no profile found, so it is shown as unclassified in the region and sector tables")
            after = pd.concat([after, pd.DataFrame([{**{c: None for c in cols}, **info, "value_base": add,
                                                     "category": "new", "account": "new"}])], ignore_index=True)
    total_b = float(valuation.total_base or 0.0)
    total_a = total_b + amount
    cash_b = float(valuation.cash_base or 0.0)
    cash_a = cash_b + (amount - placed)
    if amount - placed > 0.005:
        notes.append(f"£{amount - placed:,.2f} of the new money is not allocated, so it is counted as cash")

    def by_ticker(df):
        return df.groupby("ticker")["value_base"].sum() if len(df) else pd.Series(dtype=float)

    vb, va = by_ticker(before), by_ticker(after)
    names = {**dict(zip(before["ticker"], before["name"])), **dict(zip(after["ticker"], after["name"]))}
    tick = list(va.sort_values(ascending=False).index)
    hold = pd.DataFrame({"ticker": tick, "name": [names.get(t) for t in tick],
                         "before": [float(vb.get(t, 0.0)) for t in tick],
                         "added": [alloc.get(t, 0.0) for t in tick],
                         "after": [float(va.get(t, 0.0)) for t in tick]})
    hold["before %"] = hold["before"] / total_b * 100 if total_b else 0.0
    hold["after %"] = hold["after"] / total_a * 100
    hold["change (pp)"] = hold["after %"] - hold["before %"]
    cash_row = {"ticker": "Cash", "name": "Uninvested cash", "before": cash_b, "added": amount - placed, "after": cash_a,
                "before %": cash_b / total_b * 100 if total_b else 0.0, "after %": cash_a / total_a * 100}
    cash_row["change (pp)"] = cash_row["after %"] - cash_row["before %"]
    hold = pd.concat([hold, pd.DataFrame([cash_row])], ignore_index=True)

    ex_b = exposures(before, total_b, cash_b) if total_b else {}
    ex_a = exposures(after, total_a, cash_a)

    def top(df, total):
        stocks = df[[not is_fund(n) for n in df["name"]]] if len(df) else df
        if not len(stocks) or not total:
            return None
        g = stocks.groupby("ticker")["value_base"].sum().sort_values(ascending=False)
        return (str(g.index[0]), float(g.iloc[0]) / total * 100)

    res = WhatIf(amount, valuation.base_currency, total_b, total_a, cash_b, cash_a, hold,
                 _frame(ex_b, ex_a, "region", "region"), _frame(ex_b, ex_a, "sector", "sector"),
                 us_weight(before, total_b), us_weight(after, total_a), top(before, total_b), top(after, total_a),
                 stock_limit, warnings, notes)
    # single shares against the limit (funds are spread across many companies and are not capped)
    stocks_a = after[[not is_fund(n) for n in after["name"]]] if len(after) else after
    if len(stocks_a):
        share_a = stocks_a.groupby("ticker")["value_base"].sum() / total_a * 100
        share_b = (before[[not is_fund(n) for n in before["name"]]].groupby("ticker")["value_base"].sum() / total_b * 100
                   if total_b and len(before) else pd.Series(dtype=float))
        for t, pct in share_a.items():
            was = float(share_b.get(t, 0.0))
            if pct > stock_limit:
                if alloc.get(t):
                    warnings.append(f"{t} would be {pct:.1f}% of the portfolio (now {was:.1f}%), above your "
                                    f"{stock_limit:.0f}% limit for one share")
                elif was > stock_limit:
                    notes.append(f"{t} is {was:.1f}% now, above your {stock_limit:.0f}% limit for one share; this "
                                 f"money would bring it to {pct:.1f}%")
    return res


def summary(w: WhatIf) -> list[str]:
    """Plain sentences describing the change."""
    out = [f"Portfolio goes from £{w.total_before:,.2f} to £{w.total_after:,.2f}."]
    d = w.us_after - w.us_before
    out.append(f"US weighting (looking inside the funds) goes from {w.us_before:.1f}% to {w.us_after:.1f}% "
               f"({'up' if d > 0 else 'down'} {abs(d):.1f} points)." if abs(d) >= 0.05 else
               f"US weighting stays at about {w.us_after:.1f}%.")
    if w.top_after:
        t, pct = w.top_after
        was = next((p for tt, p in [w.top_before] if tt == t), None) if w.top_before else None
        out.append(f"Largest single share: {t} at {pct:.1f}%" + (f" (now {was:.1f}%)" if was is not None else "")
                   + f"; your limit is {w.stock_limit:.0f}%.")
    big = w.holdings.reindex(w.holdings["change (pp)"].abs().sort_values(ascending=False).index).head(2)
    moves = [f"{r['ticker']} {r['before %']:.1f}% to {r['after %']:.1f}%" for _, r in big.iterrows()
             if abs(r["change (pp)"]) >= 0.05]
    if moves:
        out.append("Biggest shifts: " + "; ".join(moves) + ".")
    return out
