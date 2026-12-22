"""Entry, stop, target and exit rules.

Swing trades get mechanical levels defined before entry. Long-term holdings get
valuation-based entry zones and *review* levels: a price fall alone is a prompt
to re-check the thesis, not an automatic sell.
"""
from __future__ import annotations

from invterm.analysis.technicals import TechnicalSnapshot
from invterm.analysis.valuation import ValuationSummary


def _r(x, dp=4):
    return None if x is None else round(float(x), dp)


def swing_levels(ta: TechnicalSnapshot) -> dict | None:
    p = ta.price
    atr = ta.values.get("atr14")
    if not p or not atr:
        return None
    sup = [s["level"] for s in ta.levels.get("support", [])]
    res = [r["level"] for r in ta.levels.get("resistance", [])]
    sig = ta.signals
    if sig.get("breakout"):
        ideal = p
        entry_low, entry_high = p - 0.5 * atr, p + 0.25 * atr
        setup = "breakout"
    elif sig.get("pullback_in_uptrend") and ta.values.get("sma50"):
        ideal = max(ta.values["sma50"], p - 0.5 * atr)
        entry_low, entry_high = ideal - 0.5 * atr, p
        setup = "pullback"
    else:
        ideal = max(sup[0], p - 1.0 * atr) if sup else p - 0.5 * atr
        entry_low, entry_high = ideal - 0.5 * atr, p
        setup = "support entry"
    structural = [s for s in sup if s < entry_low]
    stop = min(structural[0] - 0.5 * atr, ideal - 1.5 * atr) if structural else ideal - 2.0 * atr
    stop = max(stop, ideal * 0.85)  # never more than 15% below entry for a swing trade
    risk = ideal - stop
    tgt_res = [r for r in res if r > ideal + 1.5 * risk]
    target = tgt_res[0] if tgt_res else ideal + 2.5 * risk
    rr = (target - ideal) / risk if risk > 0 else None
    return {
        "strategy": "swing", "setup": setup, "ideal_entry": _r(ideal), "entry_low": _r(entry_low),
        "entry_high": _r(entry_high), "stop": _r(stop), "target": _r(target), "risk_reward": _r(rr, 2),
        "risk_pct": _r(risk / ideal, 4), "upside_pct": _r(target / ideal - 1, 4),
        "trailing_stop": f"after +1R ({_r(ideal + risk, 2)}), trail a stop 2×ATR ({_r(2 * atr, 2)}) below the "
                         "highest close; never lower it",
        "alternative_entry": (f"if price closes below {_r(stop, 2)} before entry, cancel; if it pulls back to "
                              f"{_r(entry_low, 2)} with volume drying up, enter there instead"),
        "conditions_before_entry": ["daily close inside the entry range", "no earnings report within 5 trading days",
                                    "market (benchmark) not below its 50-day average"],
        "exit_rules": [f"exit at stop {_r(stop, 2)} (decided before entry; never moved down)",
                       f"take at least half at target {_r(target, 2)}",
                       "exit if the setup fails: close back below the breakout level / 50-day average",
                       "time stop: exit if no progress after 15 trading days"],
    }


def long_term_levels(ta: TechnicalSnapshot | None, val: ValuationSummary, price: float | None) -> dict | None:
    """Valuation-anchored plan for a long-term purchase.

    Everything is measured from the planned entry so the figures agree with each other:
    the review level always sits below the entry range, the target is the model's fair
    value (never the optimistic bull case), and risk/reward compares fair value with the
    review level from the ideal entry. When the price is already at or above fair value
    there is no upside target, and the plan says to wait.
    """
    if not price:
        return None
    fair, bear, bull = val.fair_value, val.bear, val.bull
    if "implausible" in (val.label or ""):
        fair = bear = bull = None  # never build entries or targets on a result the model itself rejects
    atr = ta.values.get("atr14") if ta else None
    sma200 = ta.values.get("sma200") if ta else None
    sup = [s["level"] for s in (ta.levels.get("support", []) if ta else [])]
    if fair:
        ideal = min(price, fair * 0.80)  # 20% margin of safety
        entry_high = min(price * 1.02, fair * 0.90)
        entry_low = ideal * 0.95
    else:
        ideal = sup[0] if sup and sup[0] < price else price * 0.95
        entry_low, entry_high = ideal * 0.97, price
    # Review level for a new purchase at the ideal entry: a fall of a fifth from that entry, or
    # a clear break of the 200-day average if that is lower. It is lifted toward the bear case
    # (a price the model says would need a much worse outcome) but never into the entry range.
    review = ideal * 0.80
    if sma200:
        review = min(review, sma200 * 0.90)
    elif atr:
        review = min(review, ideal - 4 * atr)
    if bear and bear < ideal:
        review = max(review, bear * 0.90)
    review = min(review, entry_low * 0.95)
    # For someone who already holds it, the same test is applied from today's price.
    holder_review = price * 0.80
    if sma200:
        holder_review = min(holder_review, sma200 * 0.90)
    elif atr:
        holder_review = min(holder_review, price - 4 * atr)

    target = fair if fair and fair > price else None
    risk = ideal - review
    rr = ((target - ideal) / risk) if (target and risk > 0) else None
    if price > entry_high * 1.001:
        status = "above entry range: wait"
    elif price < entry_low * 0.999:
        status = "below entry range"
    else:
        status = "inside entry range"
    if fair and not target:
        note = (f"price is at or above the model fair value ({_r(fair, 2)}), so there is no upside target; "
                "the entry range is where the margin of safety returns")
    elif not fair:
        note = "no usable fair value: entry range is based on price support only, with no target"
    else:
        note = None
    return {
        "strategy": "long_term", "ideal_entry": _r(ideal), "entry_low": _r(entry_low), "entry_high": _r(entry_high),
        "target": _r(target), "stop": _r(review), "stop_kind": "thesis review level (not an automatic sell)",
        "holder_review": _r(holder_review), "entry_status": status, "note": note,
        "fair_value": _r(fair), "bear_case": _r(bear), "bull_case": _r(bull),
        "risk_reward": _r(rr, 2), "upside_pct": _r(target / price - 1 if target else None, 4),
        "upside_from_entry_pct": _r(target / ideal - 1 if target else None, 4),
        "downside_pct": _r((bear / price - 1) if bear else (holder_review / price - 1), 4),
        "alternative_entry": ("staged entry: one third now if inside the range, one third on a pullback to the "
                              "200-day average, one third after the next results confirm the thesis"),
        "conditions_before_entry": ["thesis written down with what would disprove it",
                                    "price inside the acceptable range", "position size within risk limits"],
        "exit_rules": ["reduce if valuation exceeds the bull case or the position exceeds the single-stock limit",
                       "exit if the thesis is invalidated (see invalidation conditions), not on volatility alone",
                       f"new purchase: mandatory thesis review below {_r(review, 2)}; "
                       f"if already held: below {_r(holder_review, 2)}"],
    }


NO_PLAN_LABELS = frozenset({"SELL", "REDUCE"})


def withhold_plan(levels: dict | None, label: str | None) -> tuple[dict | None, str | None]:
    """Do not present a purchase plan for an idea the score itself rates REDUCE or SELL.

    Returns (levels, note). A swing plan is dropped entirely; a long-term plan keeps only the
    review level and scenario values, which still matter to someone who already holds it.
    """
    if not levels or label not in NO_PLAN_LABELS:
        return levels, None
    note = f"no entry plan shown: this idea is rated {label}"
    if levels.get("strategy") != "long_term":
        return None, note
    kept = dict(levels)
    for k in ("ideal_entry", "entry_low", "entry_high", "target", "risk_reward", "upside_pct",
              "upside_from_entry_pct"):
        kept[k] = None
    kept["stop"] = levels.get("holder_review")
    kept["entry_status"], kept["note"] = "no entry plan", note
    kept["alternative_entry"] = None
    kept["conditions_before_entry"] = []
    return kept, note
