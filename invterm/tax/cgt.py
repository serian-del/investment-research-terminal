"""UK capital gains for shares held outside an ISA, using HMRC's share-matching rules:
same-day acquisitions, then acquisitions in the next 30 days, then the Section 104 pool.

Amounts are converted to GBP at each trade date. Rates and allowances are the published
figures for each tax year (editable in RATES). Estimates for planning; not tax advice.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.db import models as m
from invterm.planning.isa import is_isa, isa_status, tax_year, tax_year_label

# tax year start -> allowances and rates (shares). Checked against gov.uk on 5 Dec 2026:
#   CGT: the annual exempt amount has been 3,000 since 2024/25; the 18% / 24% rates since 30 Oct 2024.
#   Dividends: the 500 allowance since 2024/25; basic and higher rates rose by 2 points from 6 April 2026.
RATES = {
    2023: {"cgt_exempt": 6000, "cgt_basic": 10, "cgt_higher": 20, "dividend_allowance": 1000,
           "div_basic": 8.75, "div_higher": 33.75},
    2024: {"cgt_exempt": 3000, "cgt_basic": 18, "cgt_higher": 24, "dividend_allowance": 500,
           "div_basic": 8.75, "div_higher": 33.75,
           "note": "disposals before 30 Oct 2024 were taxed at 10% / 20%"},
    2025: {"cgt_exempt": 3000, "cgt_basic": 18, "cgt_higher": 24, "dividend_allowance": 500,
           "div_basic": 8.75, "div_higher": 33.75},
    2026: {"cgt_exempt": 3000, "cgt_basic": 18, "cgt_higher": 24, "dividend_allowance": 500,
           "div_basic": 10.75, "div_higher": 35.75},
}
RATES_CHECKED = "2026/27"   # the latest tax year these figures were verified for


def rates_for(ty_start: date) -> dict:
    yrs = [y for y in RATES if y <= ty_start.year]
    r = dict(RATES[max(yrs)] if yrs else RATES[min(RATES)])
    if ty_start.year > max(RATES):
        r.pop("note", None)  # a note about an earlier year does not carry forward
        r["note"] = (r.get("note", "") + "; " if r.get("note") else "") + \
            f"assumes {max(RATES)}/{str(max(RATES) + 1)[-2:]} rates still apply: check gov.uk"
    return r


@dataclass
class Disposal:
    ticker: str
    date: date
    quantity: float
    proceeds_gbp: float
    cost_gbp: float
    gain_gbp: float
    matched: list[str]
    tax_year: str
    account: str | None


@dataclass
class CgtReport:
    disposals: list[Disposal]
    pools: dict[str, dict]
    by_year: pd.DataFrame
    dividends: pd.DataFrame
    notes: list[str] = field(default_factory=list)


def _gbp(ds, amount: float, ccy: str | None, on: date, fx_rate: float | None, notes: list[str]) -> float:
    ccy = (ccy or "GBP").upper()
    if ccy == "GBP" or amount == 0:
        return float(amount)
    if ds is not None:
        try:
            v = ds.convert(amount, ccy, "GBP", on=on)
            if v is not None:
                return float(v)
        except Exception:  # noqa: BLE001
            pass
    raise ValueError(f"no {ccy}->GBP rate for {on}")


def taxable_transactions(s: Session) -> list[m.Transaction]:
    return [t for t in s.scalars(select(m.Transaction).order_by(m.Transaction.ts, m.Transaction.id))
            if not is_isa(t.account)]


def compute_cgt(s: Session, ds=None) -> CgtReport:
    notes: list[str] = []
    txs = taxable_transactions(s)
    if any(t.account is None for t in txs):
        notes.append("some transactions have no account recorded and are treated as taxable (not ISA)")
    trades = defaultdict(list)
    divs = []
    for t in txs:
        d = t.ts.date()
        try:
            _add(t, d, trades, divs, ds, notes)
        except ValueError as exc:
            notes.append(f"{t.ticker} {d} {t.type} skipped: {exc}")
    return _finish(trades, divs, notes)


def _add(t, d, trades, divs, ds, notes):
    if t.type in ("BUY", "SELL") and t.ticker and t.quantity:
        gross = abs(t.amount) if t.amount is not None else abs(t.quantity) * (t.price or 0)
        fees = abs(t.fees or 0)
        trades[t.ticker].append({"date": d, "type": t.type, "qty": abs(t.quantity),
                                 "gbp": _gbp(ds, gross, t.currency, d, t.fx_rate, notes),
                                 "fees_gbp": _gbp(ds, fees, t.currency, d, t.fx_rate, notes) if fees else 0.0,
                                 "account": t.account})
    elif t.type == "DIVIDEND" and t.amount:
        divs.append({"date": d, "ticker": t.ticker, "gbp": _gbp(ds, abs(t.amount), t.currency, d, t.fx_rate, notes),
                     "tax_year": tax_year_label(d), "account": t.account})


def _finish(trades, divs, notes) -> CgtReport:
    disposals: list[Disposal] = []
    pools: dict[str, dict] = {}
    for tk, rows in trades.items():
        buys = [dict(r, left=r["qty"]) for r in rows if r["type"] == "BUY"]
        sells = [r for r in rows if r["type"] == "SELL"]
        # 1) same day, 2) next 30 days: match before anything enters the pool
        matched_cost = defaultdict(float)
        matched_desc = defaultdict(list)
        for sidx, sl in enumerate(sells):
            need = sl["qty"]
            for rule, ok in (("same day", lambda b: b["date"] == sl["date"]),
                             ("30-day rule", lambda b: sl["date"] < b["date"] <= sl["date"] + timedelta(days=30))):
                for b in sorted((b for b in buys if ok(b) and b["left"] > 1e-12), key=lambda b: b["date"]):
                    if need <= 1e-12:
                        break
                    q = min(need, b["left"])
                    matched_cost[sidx] += (b["gbp"] + b["fees_gbp"]) * q / b["qty"]
                    b["left"] -= q
                    need -= q
                    matched_desc[sidx].append(f"{q:g} {rule} ({b['date']})")
            sl["pool_qty"] = need
        # 3) Section 104 pool, walking forward in time
        pool_q, pool_c = 0.0, 0.0
        events = sorted([("B", b["date"], i) for i, b in enumerate(buys)] +
                        [("S", sl["date"], i) for i, sl in enumerate(sells)], key=lambda e: (e[1], e[0] == "S"))
        for kind, d, i in events:
            if kind == "B":
                b = buys[i]
                if b["left"] > 1e-12:
                    pool_c += (b["gbp"] + b["fees_gbp"]) * b["left"] / b["qty"]
                    pool_q += b["left"]
            else:
                sl = sells[i]
                q = sl["pool_qty"]
                cost = matched_cost[i]
                desc = matched_desc[i]
                if q > 1e-12:
                    if pool_q <= 1e-12:
                        notes.append(f"{tk} {d}: sold {q:g} with nothing in the pool (history incomplete?)")
                    else:
                        part = min(q, pool_q)
                        c = pool_c * part / pool_q
                        cost += c
                        pool_c -= c
                        pool_q -= part
                        desc.append(f"{part:g} from Section 104 pool")
                proceeds = sl["gbp"] - sl["fees_gbp"]
                disposals.append(Disposal(tk, d, sl["qty"], round(proceeds, 2), round(cost, 2),
                                          round(proceeds - cost, 2), desc, tax_year_label(d), sl["account"]))
        pools[tk] = {"shares": round(pool_q, 9), "cost_gbp": round(pool_c, 2),
                     "avg_cost_gbp": round(pool_c / pool_q, 4) if pool_q > 1e-12 else None}
    dd = pd.DataFrame([vars(x) for x in disposals])
    dv = pd.DataFrame(divs)
    years = (set(dd["tax_year"]) if len(dd) else set()) | (set(dv["tax_year"]) if len(dv) else set())
    rows = []
    for ty in sorted(years):
        start = date(int(ty[:4]), 4, 6)
        r = rates_for(start)
        g = dd[dd["tax_year"] == ty] if len(dd) else dd
        gains = float(g.loc[g["gain_gbp"] > 0, "gain_gbp"].sum()) if len(g) else 0.0
        losses = float(-g.loc[g["gain_gbp"] < 0, "gain_gbp"].sum()) if len(g) else 0.0
        net = gains - losses
        taxable = max(0.0, net - r["cgt_exempt"])
        dsum = float(dv.loc[dv["tax_year"] == ty, "gbp"].sum()) if len(dv) else 0.0
        rows.append({"tax_year": ty, "disposals": len(g), "gains_gbp": round(gains, 2), "losses_gbp": round(losses, 2),
                     "net_gain_gbp": round(net, 2), "exempt_amount": r["cgt_exempt"],
                     "taxable_gain_gbp": round(taxable, 2),
                     "cgt_basic_rate_gbp": round(taxable * r["cgt_basic"] / 100, 2),
                     "cgt_higher_rate_gbp": round(taxable * r["cgt_higher"] / 100, 2),
                     "dividends_gbp": round(dsum, 2), "dividend_allowance": r["dividend_allowance"],
                     "dividends_over_allowance_gbp": round(max(0.0, dsum - r["dividend_allowance"]), 2),
                     "dividend_tax_basic_rate_gbp": round(max(0.0, dsum - r["dividend_allowance"]) * r["div_basic"] / 100, 2),
                     "dividend_tax_higher_rate_gbp": round(max(0.0, dsum - r["dividend_allowance"]) * r["div_higher"] / 100, 2),
                     "note": r.get("note", "")})
    return CgtReport(disposals, pools, pd.DataFrame(rows), dv, sorted(set(notes)))


def unrealised_taxable(s: Session, ds, valuation, report: CgtReport | None = None) -> pd.DataFrame:
    """Gain or loss if each non-ISA holding were sold today, with where the cost figure came from."""
    report = report or compute_cgt(s, ds)
    h = valuation.holdings
    if h is None or h.empty:
        return pd.DataFrame()
    rows = []
    for _, r in h.iterrows():
        if is_isa(r.get("account")):
            continue
        pool = report.pools.get(r["ticker"])
        if pool and pool["shares"] and abs(pool["shares"] - r["shares"]) / r["shares"] < 0.001:
            cost, basis = pool["cost_gbp"], "Section 104 pool from your transactions (GBP at trade dates)"
        elif r.get("avg_price") is not None and r.get("fx_to_base"):
            cost = r["shares"] * r["avg_price"] * r["fx_to_base"]
            basis = ("APPROXIMATE: average price at today's FX rate (purchase-date FX unknown; "
                     "import your Revolut statement for an exact figure)" if r["currency"] != "GBP"
                     else "average price (no transaction history)")
        else:
            cost, basis = None, "unknown: no average price"
        v = r.get("value_base")
        rows.append({"ticker": r["ticker"], "account": r.get("account"), "value_gbp": v,
                     "cost_gbp": None if cost is None else round(cost, 2),
                     "gain_gbp": None if (v is None or cost is None) else round(v - cost, 2), "cost_basis": basis})
    return pd.DataFrame(rows)


def bed_and_isa(s: Session, ds, valuation, report: CgtReport | None = None, on: date | None = None) -> dict:
    """How much could move from taxable accounts into the ISA this tax year, and what it would realise."""
    report = report or compute_cgt(s, ds)
    on = on or date.today()
    st = isa_status(s, on)
    ty = tax_year_label(on)
    r = rates_for(tax_year(on)[0])
    yr = report.by_year[report.by_year["tax_year"] == ty] if len(report.by_year) else report.by_year
    used = float(yr["net_gain_gbp"].iloc[0]) if len(yr) else 0.0
    exempt_left = max(0.0, r["cgt_exempt"] - max(used, 0.0))
    un = unrealised_taxable(s, ds, valuation, report)
    lines = []
    room = st.remaining
    for _, x in un.iterrows():
        if x["value_gbp"] is None or room <= 0:
            continue
        move = min(float(x["value_gbp"]), room)
        frac = move / x["value_gbp"] if x["value_gbp"] else 0
        realised = None if x["gain_gbp"] is None else round(x["gain_gbp"] * frac, 2)
        lines.append({"ticker": x["ticker"], "move_gbp": round(move, 2), "realises_gbp": realised,
                      "cost_basis": x["cost_basis"],
                      "comment": ("a loss: crystallising it creates an allowable loss you can report to HMRC and carry forward"
                                  if realised is not None and realised < 0 else
                                  "within this year's exempt amount" if realised is not None and realised <= exempt_left else
                                  "would use more than the exempt amount left: consider moving part now, part after 6 April"
                                  if realised is not None else "gain unknown")})
        room -= move
    return {"tax_year": ty, "isa_remaining": st.remaining, "exempt_amount": r["cgt_exempt"],
            "exempt_left": round(exempt_left, 2), "days_left": st.days_left, "lines": lines,
            "how": "Sell in the General Investment account and buy the same shares inside the ISA the same day. "
                   "The 30-day rule does not apply to shares bought back inside an ISA. Revolut may need two steps "
                   "(sell, transfer cash, buy): check spreads and FX fees first."}
