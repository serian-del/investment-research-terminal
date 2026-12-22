"""Split new money across your holdings toward target weights, without selling anything.

Targets are yours (Settings key "target_allocation"); until you set them, a suggestion is
built from today's weights with duplicate index funds folded into the cheaper one. The plan
respects the single-stock cap and the ISA allowance, and never puts all the money in one stock.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from invterm.db.session import get_setting, set_setting
from invterm.planning.funds import fund_check
from invterm.planning.isa import is_isa, isa_status
from invterm.providers.markets import is_fund


@dataclass
class ContributionPlan:
    amount: float
    account: str
    lines: pd.DataFrame          # ticker, name, target_pct, current_gbp, buy_gbp, after_gbp, after_pct, reason
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    isa_remaining_before: float | None = None
    isa_remaining_after: float | None = None


def suggested_targets(s, valuation) -> dict[str, float]:
    """Today's weights (cash excluded), with a duplicate index fund's weight moved to the cheaper fund."""
    h = valuation.holdings
    if h is None or h.empty:
        return {}
    w = h.groupby("ticker")["value_base"].sum()
    w = w[w > 0]
    if not len(w):
        return {}
    w = w / w.sum() * 100
    for d in fund_check(s, valuation).duplicates:
        keep = d["cheapest"]
        for t in d["tickers"]:
            if t != keep and t in w:
                w[keep] = w.get(keep, 0) + w.pop(t)
    return {k: round(float(v), 1) for k, v in w.sort_values(ascending=False).items()}


def get_targets(s, valuation) -> tuple[dict[str, float], bool]:
    """(targets, user_set). Targets are normalised to 100."""
    t = get_setting(s, "target_allocation", None)
    user = bool(t)
    t = t or suggested_targets(s, valuation)
    tot = sum(v for v in t.values() if v and v > 0)
    return ({k: v / tot * 100 for k, v in t.items() if v and v > 0} if tot else {}), user


def save_targets(s, targets: dict[str, float]) -> None:
    clean = {k.upper(): float(v) for k, v in targets.items() if v is not None and float(v) > 0}
    if clean and abs(sum(clean.values()) - 100) > 0.5:
        raise ValueError(f"targets add up to {sum(clean.values()):.1f}%, not 100%")
    set_setting(s, "target_allocation", clean or None)


def _buyable(s, h, account: str, tickers, notes: list[str]) -> set[str]:
    """Tickers that can take money in this account: held here (or not held anywhere yet), and not
    flagged TRIM / EXIT / REVIEW by the latest holding review."""
    from sqlalchemy import select

    from invterm.db import models as m

    where = {} if h is None or h.empty else h.groupby("ticker")["account"].agg(lambda x: set(x.fillna("Main"))).to_dict()
    out = set()
    for t in tickers:
        accts = where.get(t)
        if accts and account not in accts:
            notes.append(f"{t} is held in {', '.join(sorted(accts))}, not {account}: no money suggested for it here")
            continue
        rec = s.scalars(select(m.Recommendation).where(m.Recommendation.ticker == t,
                                                       m.Recommendation.portfolio_action.is_not(None))
                        .order_by(m.Recommendation.created_at.desc())).first()
        if rec and rec.portfolio_action in ("TRIM", "EXIT", "REVIEW"):
            notes.append(f"{t}: latest review says {rec.portfolio_action}, so no new money")
            continue
        out.add(t)
    return out


def plan_contribution(s, valuation, amount: float, account: str, targets: dict[str, float] | None = None,
                      max_single_stock_pct: float | None = None, min_buy: float = 1.0) -> ContributionPlan:
    if amount is None or amount <= 0:
        raise ValueError("enter the amount you are adding (nothing is assumed)")
    from invterm.portfolio.analysis import portfolio_limits

    cap = max_single_stock_pct if max_single_stock_pct is not None else portfolio_limits(s)["max_single_stock_pct"]
    targets = targets if targets is not None else get_targets(s, valuation)[0]
    h = valuation.holdings
    names = dict(zip(h["ticker"], h["name"])) if h is not None and len(h) else {}
    cur = h.groupby("ticker")["value_base"].sum().to_dict() if h is not None and len(h) else {}
    warnings: list[str] = []
    notes: list[str] = []
    if not targets:
        raise ValueError("no targets: add holdings or set target weights first")
    invested = sum(v for v in cur.values() if v)
    total_after = invested + amount
    tgt_val = {t: total_after * p / 100 for t, p in targets.items()}
    # cap single stocks at the per-stock limit of the whole portfolio (incl. cash)
    whole_after = (valuation.total_base or invested) + amount
    for t in list(tgt_val):
        if not is_fund(names.get(t)) and tgt_val[t] > whole_after * cap / 100:
            tgt_val[t] = whole_after * cap / 100
            notes.append(f"{t} target capped at the {cap:.0f}% single-stock limit")
    allowed = _buyable(s, h, account, tgt_val, notes)
    deficit = {t: (max(0.0, tgt_val[t] - (cur.get(t) or 0.0)) if t in allowed else 0.0) for t in tgt_val}
    buys = {t: 0.0 for t in tgt_val}
    left = amount
    dsum = sum(deficit.values())
    if dsum > 0:
        take = min(left, dsum)
        for t, d in deficit.items():
            buys[t] += take * d / dsum
        left -= take
    if left > 1e-9:  # everything at target: spread the rest by target weight (funds absorb a capped stock's share)
        room = {t: (whole_after * cap / 100 - (cur.get(t) or 0) - buys[t]) if not is_fund(names.get(t)) else float("inf")
                for t in tgt_val}
        weights = {t: targets[t] for t in tgt_val if room[t] > 0 and t in allowed}
        wsum = sum(weights.values())
        for t, w in weights.items():
            add = min(left * w / wsum, room[t])
            buys[t] += add
        rest = amount - sum(buys.values())
        if rest > 0.01:
            funds = [t for t in tgt_val if is_fund(names.get(t)) and t in allowed]
            if funds:
                for t in funds:
                    buys[t] += rest / len(funds)
            else:
                warnings.append(f"£{rest:,.2f} could not be placed within the {cap:.0f}% single-stock limit: keep it as cash")
    small = [t for t, b in buys.items() if 0 < b < min_buy]
    for t in small:  # fold tiny buys into the largest line
        big = max(buys, key=buys.get)
        if big != t:
            buys[big] += buys[t]
            buys[t] = 0.0
    lines = []
    for t in tgt_val:
        after = (cur.get(t) or 0) + buys[t]
        lines.append({"ticker": t, "name": names.get(t), "target_pct": round(targets[t], 1),
                      "current_gbp": round(cur.get(t) or 0, 2), "buy_gbp": round(buys[t], 2),
                      "after_gbp": round(after, 2), "after_pct": round(after / total_after * 100, 1),
                      "after_pct_whole": round(after / whole_after * 100, 1), "fund": is_fund(names.get(t))})
    df = pd.DataFrame(lines).sort_values("buy_gbp", ascending=False).reset_index(drop=True)
    stock_buys = df.loc[~df["fund"], "buy_gbp"].sum()
    if stock_buys > amount * 0.5 + 0.01:
        warnings.append("more than half of this money would go into single stocks: consider your fund core first")
    not_held = [t for t in tgt_val if t not in cur]
    if not_held:
        notes.append("not held yet: " + ", ".join(not_held))
    plan = ContributionPlan(amount, account, df, warnings, notes)
    if is_isa(account):
        st = isa_status(s)
        plan.isa_remaining_before = st.remaining
        plan.isa_remaining_after = round(st.remaining - amount, 2)
        if amount > st.remaining:
            warnings.append(f"£{amount:,.2f} is more than the £{st.remaining:,.2f} ISA allowance left for "
                            f"{st.tax_year}: put the excess in your General Investment account instead")
    else:
        try:
            st = isa_status(s)
            if st.remaining > 0:
                notes.append(f"£{st.remaining:,.2f} of ISA allowance is unused in {st.tax_year}: money in an ISA "
                             "grows free of UK tax")
        except Exception:  # noqa: BLE001
            pass
    return plan
