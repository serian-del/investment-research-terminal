"""Position sizing with risk guardrails.

Size = the smallest of:
  1. risk budget:     (portfolio value × max risk per trade) / (entry − stop)
  2. single-stock cap: max single-stock % × portfolio value − existing exposure
  3. sector cap:       max sector % × portfolio value − existing sector exposure
  4. cash cap:         available cash × max share of cash per idea (never all cash)
Aggressive appetite cannot override these; they are changed only in Settings.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from invterm.defaults import RISK_LIMITS


@dataclass
class SizingInput:
    portfolio_value: float          # base currency (GBP)
    available_cash: float           # base currency
    entry: float                    # trading currency
    stop: float                     # trading currency
    fx_to_base: float = 1.0         # trading -> base
    target: float | None = None
    risk_pct: float | None = None   # % of portfolio at risk; default from limits
    existing_position_value: float = 0.0  # base, same ticker
    existing_sector_value: float = 0.0    # base, same sector
    timeframe: str = "swing"
    allow_fractional: bool = True   # Revolut supports fractional shares
    speculative: bool = False
    existing_speculative_value: float = 0.0


@dataclass
class SizingResult:
    shares: float
    capital_required: float          # base
    capital_required_native: float
    max_loss: float                  # base, if stopped out at the stop
    potential_profit: float | None   # base, at target
    risk_reward: float | None
    allocation_after_pct: float
    risk_pct_of_portfolio: float
    binding_constraint: str
    constraints: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    ok: bool = True


def size_position(inp: SizingInput, limits: dict | None = None) -> SizingResult:
    lim = {**RISK_LIMITS, **(limits or {})}
    warnings: list[str] = []
    if inp.portfolio_value <= 0:
        return SizingResult(0, 0, 0, 0, None, None, 0, 0, "no portfolio value", ok=False,
                            warnings=["Enter your total portfolio value first; nothing is assumed."])
    if inp.entry <= 0 or inp.stop <= 0:
        return SizingResult(0, 0, 0, 0, None, None, 0, 0, "invalid prices", ok=False,
                            warnings=["Entry and stop must be positive."])
    if inp.stop >= inp.entry:
        return SizingResult(0, 0, 0, 0, None, None, 0, 0, "stop not below entry", ok=False,
                            warnings=["Stop must be below entry for a long position (no shorting by default)."])
    risk_pct = min(inp.risk_pct if inp.risk_pct is not None else lim["max_risk_per_trade_pct"],
                   lim["max_risk_per_trade_pct"])
    if inp.risk_pct is not None and inp.risk_pct > lim["max_risk_per_trade_pct"]:
        warnings.append(f"Requested risk {inp.risk_pct:.2f}% exceeds the {lim['max_risk_per_trade_pct']:.2f}% "
                        "limit; the limit was used.")
    per_share_risk_base = (inp.entry - inp.stop) * inp.fx_to_base
    price_base = inp.entry * inp.fx_to_base
    caps = {}
    caps["risk budget"] = (inp.portfolio_value * risk_pct / 100) / per_share_risk_base
    caps["single-stock limit"] = max(lim["max_single_stock_pct"] / 100 * inp.portfolio_value
                                     - inp.existing_position_value, 0) / price_base
    caps["sector limit"] = max(lim["max_sector_pct"] / 100 * inp.portfolio_value - inp.existing_sector_value,
                               0) / price_base
    cash_cap = max(inp.available_cash, 0) * lim["max_cash_deploy_per_idea_pct"] / 100
    if lim.get("leverage_allowed", 0) <= 0:
        caps["cash available"] = cash_cap / price_base
    if inp.speculative:
        caps["speculative limit"] = max(lim["max_speculative_pct"] / 100 * inp.portfolio_value
                                        - inp.existing_speculative_value, 0) / price_base
    binding = min(caps, key=caps.get)
    shares = caps[binding]
    shares = math.floor(shares * 1e4) / 1e4 if inp.allow_fractional else math.floor(shares)
    if shares <= 0:
        return SizingResult(0, 0, 0, 0, None, None, inp.existing_position_value / inp.portfolio_value * 100, 0,
                            binding, {k: round(v, 4) for k, v in caps.items()}, ok=False,
                            warnings=warnings + [f"No room under the {binding}."])
    cap_base = shares * price_base
    max_loss = shares * per_share_risk_base
    profit = shares * (inp.target - inp.entry) * inp.fx_to_base if inp.target else None
    rr = (inp.target - inp.entry) / (inp.entry - inp.stop) if inp.target else None
    if rr is not None and rr < 2 and inp.timeframe == "swing":
        warnings.append(f"Risk/reward {rr:.1f}:1 is below 2:1; most swing setups need at least 2:1.")
    if binding == "cash available":
        warnings.append(f"Sized down to {lim['max_cash_deploy_per_idea_pct']:.0f}% of available cash: "
                        "the full risk budget would need more cash than one idea should take.")
    alloc = (inp.existing_position_value + cap_base) / inp.portfolio_value * 100
    stop_pct = (inp.entry - inp.stop) / inp.entry
    if inp.timeframe == "swing" and stop_pct > 0.15:
        warnings.append(f"Stop is {stop_pct:.0%} below entry; wide for a swing trade.")
    return SizingResult(shares, round(cap_base, 2), round(shares * inp.entry, 2), round(max_loss, 2),
                        None if profit is None else round(profit, 2), None if rr is None else round(rr, 2),
                        round(alloc, 2), round(max_loss / inp.portfolio_value * 100, 3), binding,
                        {k: round(v, 4) for k, v in caps.items()}, warnings)
