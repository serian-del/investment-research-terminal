"""Portfolio-level risk: concentration, correlation, volatility, drawdown, VaR,
liquidity, and the impact of adding a candidate position."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

import numpy as np
import pandas as pd

from invterm.defaults import RISK_LIMITS
from invterm.providers.base import ProviderError

TRADING_DAYS = 252


def returns_matrix(ds, tickers: list[str], days: int = 365, base: str = "GBP",
                   currencies: dict[str, str] | None = None) -> pd.DataFrame:
    """Daily returns in base currency (FX applied at a single current rate: currency
    moves are not modelled here, which understates risk for foreign holdings)."""
    start = date.today() - timedelta(days=days + 10)
    cols = {}
    for t in tickers:
        try:
            df, _, _ = ds.get_history(t, start=start)
        except ProviderError:
            continue
        if len(df) > 30:
            cols[t] = df["adj_close"].fillna(df["close"])
    if not cols:
        return pd.DataFrame()
    px = pd.DataFrame(cols).sort_index().ffill(limit=3)
    return px.pct_change(fill_method=None).dropna(how="all")


@dataclass
class RiskReport:
    concentration: list[dict] = field(default_factory=list)   # breaches / warnings
    exposures: dict = field(default_factory=dict)              # sector/country/currency/region/category -> %
    correlated_pairs: list[dict] = field(default_factory=list)
    correlation: pd.DataFrame | None = None
    volatility_annual: float | None = None
    var_95_1d: float | None = None          # base currency, historical
    max_drawdown_1y: float | None = None    # of current weights over the last year
    beta: float | None = None
    liquidity: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def exposures(hold: pd.DataFrame, total: float, cash_base: float) -> dict:
    out = {}
    if hold.empty or not total:
        return {"cash": {"Cash": 100.0 if cash_base else 0.0}}
    from invterm.providers.markets import fund_split, is_fund

    h = hold.dropna(subset=["value_base"])
    names = h["name"] if "name" in h else pd.Series([None] * len(h), index=h.index)
    for col in ("sector", "country", "region", "currency", "category", "account"):
        if col not in h:
            continue
        acc: dict[str, float] = {}
        for i, r in h.iterrows():
            val = float(r["value_base"])
            name = names.get(i)
            split = fund_split(name, col) if col in ("sector", "region") and is_fund(name) else None
            if split:  # look through an index fund to what it holds (approximate index weights)
                for k, w in split.items():
                    acc[k] = acc.get(k, 0.0) + val * w
                continue
            key = r[col] if isinstance(r[col], str) and r[col] else None
            if col == "region" and is_fund(name):
                key = None  # where a fund is listed says nothing about what it holds
            if key is None and col in ("sector", "region") and is_fund(name):
                key = "Fund (unclassified)"
            acc[key or "Unknown"] = acc.get(key or "Unknown", 0.0) + val
        g = pd.Series(acc) / total * 100
        out[col] = g.sort_values(ascending=False).round(2).to_dict()
    out["cash"] = {"Cash": round(cash_base / total * 100, 2)}
    return out


def analyse_portfolio(valuation, ds, limits: dict | None = None, benchmark: pd.Series | None = None) -> RiskReport:
    lim = {**RISK_LIMITS, **(limits or {})}
    rep = RiskReport()
    h = valuation.holdings
    total = valuation.total_base
    if h is None or h.empty or not total:
        rep.notes.append("no holdings to analyse")
        return rep
    rep.exposures = exposures(h, total, valuation.cash_base)
    from invterm.providers.markets import INDEX_US_WEIGHT, is_fund, tracked_index

    funds = h[[is_fund(n) for n in h.get("name", pd.Series([None] * len(h)))]]
    by_index: dict[str, list] = {}
    us_lookthrough = 0.0
    for _, r in funds.iterrows():
        idx = tracked_index(r.get("name"))
        if idx:
            by_index.setdefault(idx, []).append(r)
            us_lookthrough += (r.get("allocation_pct") or 0) * INDEX_US_WEIGHT.get(idx, 0)
    for idx, rs in by_index.items():
        if len(rs) > 1:
            tot = sum(x.get("allocation_pct") or 0 for x in rs)
            rep.concentration.append({"kind": "fund overlap", "name": idx, "pct": round(tot, 1), "limit": None,
                                      "message": f"{' and '.join(x['ticker'] for x in rs)} {'both' if len(rs) == 2 else 'all'} track the {idx} "
                                                 f"({tot:.1f}% combined): the same exposure held twice, no "
                                                 "diversification benefit"})
    us_direct = float(h.loc[(h["region"] == "US") & ~h.index.isin(funds.index), "allocation_pct"].fillna(0).sum())
    if funds.shape[0]:
        rep.notes.append(f"look-through: about {us_lookthrough + us_direct:.0f}% of the portfolio is US equities "
                         "(index weights approximate)")
    for _, r in h.iterrows():
        a = r.get("allocation_pct")
        if r.name in funds.index:
            continue  # the single-stock limit is for individual companies, not diversified funds
        if a is not None and a == a and a > lim["max_single_stock_pct"]:
            rep.concentration.append({"kind": "single stock", "name": r["ticker"], "pct": round(a, 1),
                                      "limit": lim["max_single_stock_pct"],
                                      "message": f"{r['ticker']} is {a:.1f}% of the portfolio "
                                                 f"(limit {lim['max_single_stock_pct']:.0f}%)"})
    for sec, pct in rep.exposures.get("sector", {}).items():
        if pct > lim["max_sector_pct"] and sec != "Unknown":
            rep.concentration.append({"kind": "sector", "name": sec, "pct": pct, "limit": lim["max_sector_pct"],
                                      "message": f"{sec} is {pct:.1f}% (limit {lim['max_sector_pct']:.0f}%)"})
    # Geography is measured on what is actually owned: index funds are looked through to the markets they
    # hold. (The country a fund is listed in would call a London-listed S&P 500 tracker "United Kingdom".)
    for c, pct in rep.exposures.get("region", {}).items():
        if pct > lim["max_country_pct"] and c not in ("Unknown", "Other", "Fund (unclassified)"):
            rep.concentration.append({"kind": "country", "name": c, "pct": pct, "limit": lim["max_country_pct"],
                                      "message": f"{c} shares are {pct:.1f}% of the portfolio, counting what your "
                                                 f"funds hold (limit {lim['max_country_pct']:.0f}%)"})
    spec = rep.exposures.get("category", {}).get("Speculative", 0)
    if spec > lim["max_speculative_pct"]:
        rep.concentration.append({"kind": "category", "name": "Speculative", "pct": spec,
                                  "limit": lim["max_speculative_pct"],
                                  "message": f"Speculative positions are {spec:.1f}% (limit {lim['max_speculative_pct']:.0f}%)"})
    cash_pct = valuation.cash_base / total * 100
    if cash_pct < lim["min_cash_pct"]:
        rep.concentration.append({"kind": "cash", "name": "Cash", "pct": round(cash_pct, 1), "limit": lim["min_cash_pct"],
                                  "message": f"Cash is {cash_pct:.1f}%, below the {lim['min_cash_pct']:.0f}% floor"})
    stocks = h[~h.index.isin(funds.index)]
    unknown_sector = float(stocks.loc[stocks["sector"].isna(), "allocation_pct"].fillna(0).sum())
    if unknown_sector > 10:
        rep.notes.append(f"{unknown_sector:.0f}% of the portfolio is in individual stocks with no sector data; sector limits may be understated")

    tickers = [t for t in h["ticker"] if t]
    rets = returns_matrix(ds, tickers)
    if rets.empty or len(rets) < 60:
        rep.notes.append("not enough price history for correlation and volatility")
        return rep
    # one weight per ticker (the same ticker can sit in two accounts), as a share of the whole portfolio
    weights = h.groupby("ticker")["value_base"].sum().reindex(rets.columns).fillna(0) / total
    # Correlation from WEEKLY returns: London and New York close hours apart, so same-day returns of a
    # London-listed S&P 500 fund and a US share look far less related than they are.
    weekly = (1 + rets.fillna(0)).resample("W-FRI").prod() - 1
    weekly = weekly.where(rets.resample("W-FRI").count() > 0)
    corr = weekly.corr(min_periods=26) if len(weekly) >= 26 else rets.corr(min_periods=60)
    rep.correlation = corr.round(3)
    for i, a in enumerate(corr.columns):
        for b in corr.columns[i + 1:]:
            c = corr.loc[a, b]
            if c == c and c >= 0.75:
                rep.correlated_pairs.append({"a": a, "b": b, "corr": round(float(c), 2)})
    port = (rets.fillna(0) * weights).sum(axis=1)
    rep.volatility_annual = float(port.std() * np.sqrt(TRADING_DAYS))
    # `port` is already the return on the whole portfolio (cash earns 0), so it scales by the total value
    rep.var_95_1d = float(max(-np.percentile(port, 5), 0.0) * total) if len(port) > 100 else None
    eq = (1 + port).cumprod()
    rep.max_drawdown_1y = float((eq / eq.cummax() - 1).min())
    if benchmark is not None:
        b = benchmark.reindex(port.index).ffill().pct_change(fill_method=None)
        dfb = pd.concat([port, b], axis=1).dropna()
        if len(dfb) > 60 and dfb.iloc[:, 1].var() > 0:
            rep.beta = float(dfb.iloc[:, 0].cov(dfb.iloc[:, 1]) / dfb.iloc[:, 1].var())
    rep.notes.append("volatility, VaR and drawdown use current weights on the last year of prices "
                     "(a backward-looking estimate, not a forecast); FX moves are not included")
    for _, r in h.iterrows():
        try:
            df, _, _ = ds.get_history(r["ticker"], start=date.today() - timedelta(days=40), refresh=False)
        except ProviderError:
            continue
        if len(df) >= 10 and r.get("price"):
            adv_shares = float(df["volume"].tail(20).mean() or 0)
            if adv_shares > 0:
                days = r["shares"] / (0.10 * adv_shares)
                rep.liquidity.append({"ticker": r["ticker"], "days_to_exit_at_10pct_adv": round(days, 2)})
    return rep


@dataclass
class CandidateImpact:
    ticker: str
    add_value_base: float
    weight_after_pct: float
    sector_after_pct: float | None
    country_after_pct: float | None
    currency_after_pct: float | None
    max_corr_with_holdings: float | None
    most_correlated_with: str | None
    vol_before: float | None
    vol_after: float | None
    breaches: list[str]
    comparison: list[dict]          # existing holdings that look better on a risk-adjusted basis
    verdict: str


def candidate_impact(valuation, ds, ticker: str, add_value_base: float, sector: str | None, country: str | None,
                     currency: str | None, candidate_score: float | None, candidate_rr: float | None,
                     held_scores: dict[str, dict], limits: dict | None = None) -> CandidateImpact:
    """How would adding `add_value_base` of `ticker` change the portfolio, and does an
    existing holding offer a better risk-adjusted opportunity?"""
    lim = {**RISK_LIMITS, **(limits or {})}
    h = valuation.holdings
    total = valuation.total_base  # adding from cash keeps total unchanged
    breaches = []
    existing = float(h.loc[h["ticker"] == ticker, "value_base"].sum()) if not h.empty else 0.0
    w_after = (existing + add_value_base) / total * 100 if total else 0.0
    if w_after > lim["max_single_stock_pct"]:
        breaches.append(f"position would be {w_after:.1f}% (limit {lim['max_single_stock_pct']:.0f}%)")
    if add_value_base > valuation.cash_base:
        breaches.append("needs more cash than is available; would require selling something")

    def after(col, val):
        if val is None or h.empty:
            return None
        cur = float(h.loc[h[col] == val, "value_base"].sum())
        return (cur + add_value_base) / total * 100

    sec_after, ctry_after, ccy_after = after("sector", sector), after("country", country), after("currency", currency)
    if sec_after and sec_after > lim["max_sector_pct"]:
        breaches.append(f"{sector} would be {sec_after:.1f}% (limit {lim['max_sector_pct']:.0f}%)")
    if ctry_after and ctry_after > lim["max_country_pct"]:
        breaches.append(f"{country} would be {ctry_after:.1f}% (limit {lim['max_country_pct']:.0f}%)")
    max_c, with_ = None, None
    vol_b = vol_a = None
    tickers = list(h["ticker"]) if not h.empty else []
    rets = returns_matrix(ds, list(dict.fromkeys(tickers + [ticker])))
    if not rets.empty and ticker in rets and len(rets) > 60:
        others = [t for t in tickers if t in rets and t != ticker]
        if others:
            cs = rets[others].corrwith(rets[ticker])
            if cs.notna().any():
                with_ = str(cs.idxmax())
                max_c = round(float(cs.max()), 2)
        wb = (h.set_index("ticker")["value_base"].reindex(rets.columns).fillna(0) / total) if total else None
        if wb is not None:
            vol_b = float((rets.fillna(0) * wb).sum(axis=1).std() * np.sqrt(TRADING_DAYS))
            wa = wb.copy()
            wa[ticker] = wa.get(ticker, 0) + add_value_base / total
            vol_a = float((rets.fillna(0) * wa).sum(axis=1).std() * np.sqrt(TRADING_DAYS))
    if max_c is not None and max_c >= 0.75:
        breaches.append(f"highly correlated with {with_} (ρ={max_c:.2f}): adds little diversification")
    comparison = []
    for t, d in held_scores.items():
        if t == ticker or d.get("score") is None or candidate_score is None:
            continue
        better_score = d["score"] >= candidate_score + 5
        better_rr = (d.get("rr") or 0) >= (candidate_rr or 0)
        if better_score and better_rr and d.get("label") in ("STRONG BUY", "BUY"):
            comparison.append({"ticker": t, "score": d["score"], "label": d["label"], "rr": d.get("rr"),
                               "message": f"existing holding {t} scores {d['score']:.0f} vs {candidate_score:.0f}: "
                                          "adding to it may be the better risk-adjusted choice"})
    if breaches:
        verdict = "fails portfolio constraints" if any("limit" in b or "cash" in b for b in breaches) else "caution"
    elif comparison:
        verdict = "an existing holding looks better"
    else:
        verdict = "fits the portfolio"
    return CandidateImpact(ticker, add_value_base, round(w_after, 2), sec_after, ctry_after, ccy_after, max_c, with_,
                           vol_b, vol_a, breaches, comparison, verdict)
