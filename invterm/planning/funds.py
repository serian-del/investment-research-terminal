"""Fund costs and overlap. Fees come from the live provider when it reports them, else from the
bundled issuer-factsheet reference (labelled, editable). Nothing is estimated silently."""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
from importlib import resources

import pandas as pd

from invterm.db.session import get_setting
from invterm.providers.markets import INDEX_LOOKTHROUGH, fund_split, is_fund, tracked_index


def reference_funds() -> dict[str, dict]:
    with resources.files("invterm.data").joinpath("funds.csv").open(encoding="utf-8") as f:
        return {r["ticker"].upper(): {**r, "ocf_pct": float(r["ocf_pct"])} for r in csv.DictReader(f)}


def fund_info(s, ticker: str, name: str | None = None) -> dict:
    """OCF and index for one fund: your override > reference factsheet > unknown."""
    t = ticker.upper()
    over = (get_setting(s, "fund_overrides", {}) or {}).get(t, {}) if s is not None else {}
    ref = reference_funds().get(t, {})
    ocf = over.get("ocf_pct", ref.get("ocf_pct"))
    src = "your entry" if "ocf_pct" in over else (f"{ref['source']} ({ref['as_of']}), verify" if ref else None)
    idx = over.get("index") or ref.get("index") or tracked_index(name)
    return {"ticker": t, "name": name or ref.get("name"), "index": idx, "ocf_pct": ocf, "ocf_source": src or "unknown",
            "replication": ref.get("replication"), "distribution": ref.get("distribution")}


def overlap_pct(index_a: str | None, index_b: str | None) -> float | None:
    """Approximate share of fund A's money that sits in the same markets as fund B (region look-through)."""
    if not index_a or not index_b:
        return None
    if index_a == index_b:
        return 100.0
    ra, rb = INDEX_LOOKTHROUGH.get(index_a, {}).get("region"), INDEX_LOOKTHROUGH.get(index_b, {}).get("region")
    if not ra or not rb:
        return None
    ta, tb = sum(ra.values()), sum(rb.values())
    return round(sum(min(ra[k] / ta, rb.get(k, 0) / tb) for k in ra) * 100, 1)


@dataclass
class FundCheck:
    funds: pd.DataFrame
    duplicates: list[dict] = field(default_factory=list)
    overlaps: list[dict] = field(default_factory=list)
    options: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    annual_fees: float | None = None


def switch_cost(value: float, account: str | None, spread_bps: float = 10.0, commission: float = 0.0) -> float:
    """One-off cost of selling `value` and buying the replacement: spread both ways plus commission.
    UK ETFs carry no stamp duty. Tax on gains is not included here (see the Tax page for GIA holdings)."""
    return round(value * spread_bps / 10_000 * 2 + commission * 2, 2)


def fund_check(s, valuation, spread_bps: float | None = None, commission: float | None = None) -> FundCheck:
    costs = get_setting(s, "trading_costs", {}) or {}
    spread_bps = float(spread_bps if spread_bps is not None else costs.get("spread_bps", 10.0))
    commission = float(commission if commission is not None else costs.get("commission", 0.0))
    h = valuation.holdings
    if h is None or h.empty:
        return FundCheck(pd.DataFrame(), notes=["no holdings"])
    rows = []
    for _, r in h.iterrows():
        if not is_fund(r.get("name")):
            continue
        info = fund_info(s, r["ticker"], r.get("name"))
        v = r.get("value_base")
        rows.append({**info, "account": r.get("account"), "value_gbp": v,
                     "annual_fee_gbp": round(v * info["ocf_pct"] / 100, 2) if (v and info["ocf_pct"] is not None) else None,
                     "us_pct": round((fund_split(r.get("name"), "region") or {}).get("US", 0) * 100, 0)})
    df = pd.DataFrame(rows)
    out = FundCheck(df)
    if df.empty:
        out.notes.append("no funds held")
        return out
    out.annual_fees = round(float(df["annual_fee_gbp"].dropna().sum()), 2) if df["annual_fee_gbp"].notna().any() else None
    if df["ocf_pct"].isna().any():
        out.notes.append("fee unknown for " + ", ".join(df.loc[df["ocf_pct"].isna(), "ticker"]) +
                         ": add it under 'Your fund details' from the issuer factsheet")
    for idx, g in df.groupby("index"):
        if len(g) < 2:
            continue
        g = g.sort_values("ocf_pct", na_position="last")
        keep = g.iloc[0]
        others = g.iloc[1:]
        moved = float(others["value_gbp"].fillna(0).sum())
        saving = None
        if keep["ocf_pct"] is not None and others["ocf_pct"].notna().all():
            saving = round(float(sum(r["value_gbp"] * (r["ocf_pct"] - keep["ocf_pct"]) / 100 for _, r in others.iterrows())), 2)
        out.duplicates.append({
            "index": idx, "tickers": list(g["ticker"]), "cheapest": keep["ticker"], "cheapest_ocf": keep["ocf_pct"],
            "combined_gbp": round(float(g["value_gbp"].fillna(0).sum()), 2), "value_to_move_gbp": round(moved, 2),
            "annual_saving_gbp": saving, "switch_cost_gbp": switch_cost(moved, None, spread_bps, commission),
            "accounts": sorted(set(g["account"].dropna())),
        })
    tick = list(df["ticker"])
    for i, a in enumerate(tick):
        for b in tick[i + 1:]:
            ia, ib = df.loc[df.ticker == a, "index"].iloc[0], df.loc[df.ticker == b, "index"].iloc[0]
            if ia == ib:
                continue
            ov = overlap_pct(ia, ib)
            if ov:
                out.overlaps.append({"a": a, "b": b, "index_a": ia, "index_b": ib, "overlap_pct": ov})
    out.options = _options(df, out)
    return out


def _options(df: pd.DataFrame, fc: FundCheck) -> list[dict]:
    """Two simpler cores to compare. Shown side by side; the choice is yours."""
    total = float(df["value_gbp"].fillna(0).sum())
    if not total:
        return []
    opts = []
    cur_fee = fc.annual_fees
    cur_us = float((df["value_gbp"].fillna(0) * df["us_pct"]).sum() / total)
    opts.append({"option": "Keep as is", "funds": ", ".join(df["ticker"]), "annual_fee_gbp": cur_fee,
                 "us_pct": round(cur_us), "switch_cost_gbp": 0.0,
                 "what changes": "nothing"})
    if fc.duplicates:
        d = fc.duplicates[0]
        fee = (cur_fee - d["annual_saving_gbp"]) if (cur_fee is not None and d["annual_saving_gbp"] is not None) else None
        opts.append({"option": f"One {d['index']} fund", "funds": ", ".join(
            [d["cheapest"]] + [t for t in df["ticker"] if t not in d["tickers"]]),
            "annual_fee_gbp": None if fee is None else round(fee, 2), "us_pct": round(cur_us),
            "switch_cost_gbp": d["switch_cost_gbp"],
            "what changes": f"move {', '.join(t for t in d['tickers'] if t != d['cheapest'])} into {d['cheapest']} "
                            f"(same index, lower fee); or simply send new money only to {d['cheapest']}"})
    world = df[df["index"].isin(["FTSE All-World", "MSCI World"])]
    if len(world) and len(world) < len(df):
        w = world.sort_values("ocf_pct", na_position="last").iloc[0]
        moved = total - float(w["value_gbp"] or 0)
        fee = round(total * w["ocf_pct"] / 100, 2) if w["ocf_pct"] is not None else None
        opts.append({"option": f"All in {w['index']}", "funds": w["ticker"], "annual_fee_gbp": fee,
                     "us_pct": round(w["us_pct"]), "switch_cost_gbp": switch_cost(moved, None),
                     "what changes": "one global fund: less US concentration, slightly higher fee"})
    return opts
