"""Calculators: bond price and yield (YAS) and the Black-Scholes option pricer (OVME). Pure maths, no data."""
from __future__ import annotations

import math
from dataclasses import dataclass


# --------------------------------------------------------------------------- bonds
@dataclass
class BondResult:
    price: float            # clean price per 100 face
    yield_pct: float        # yield to maturity, percent a year
    current_yield_pct: float
    macaulay: float         # years
    modified: float         # % price change for a 1 point change in yield
    convexity: float
    dv01: float             # price change per 100 face for a 0.01 point move in yield
    total_coupons: float


def _flows(coupon_pct: float, years: float, freq: int) -> list[tuple[float, float]]:
    """(time in years, cash per 100 face) for a bond with `years` to run. A part period at the front is paid
    as a first coupon at its proper time, which is the usual street simplification."""
    n = max(1, math.ceil(years * freq - 1e-9))
    c = coupon_pct / freq
    first = years - (n - 1) / freq
    return [(first + i / freq, c + (100.0 if i == n - 1 else 0.0)) for i in range(n)]


def bond_price(coupon_pct: float, years: float, yield_pct: float, freq: int = 2) -> float:
    """Dirty price per 100 face from the yield (the price you would pay, accrued interest included)."""
    y = yield_pct / 100 / freq
    return sum(cf / (1 + y) ** (t * freq) for t, cf in _flows(coupon_pct, years, freq))


def accrued(coupon_pct: float, years: float, freq: int = 2) -> float:
    n = max(1, math.ceil(years * freq - 1e-9))
    part = n / freq - years  # how much of the current coupon period has already passed
    return coupon_pct * part


def bond_yield(coupon_pct: float, years: float, clean_price: float, freq: int = 2) -> float:
    """Yield to maturity (percent) from the clean price, by bisection."""
    target = clean_price + accrued(coupon_pct, years, freq)
    lo, hi = -5.0, 100.0
    for _ in range(200):
        mid = (lo + hi) / 2
        if bond_price(coupon_pct, years, mid, freq) > target:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-9:
            break
    return (lo + hi) / 2


def bond_analytics(coupon_pct: float, years: float, *, yield_pct: float | None = None,
                   clean_price: float | None = None, freq: int = 2) -> BondResult:
    if years <= 0:
        raise ValueError("years to maturity must be above zero")
    if yield_pct is None:
        if clean_price is None or clean_price <= 0:
            raise ValueError("give a yield or a price")
        yield_pct = bond_yield(coupon_pct, years, clean_price, freq)
    dirty = bond_price(coupon_pct, years, yield_pct, freq)
    acc = accrued(coupon_pct, years, freq)
    y = yield_pct / 100 / freq
    flows = _flows(coupon_pct, years, freq)
    pv = [(t, cf / (1 + y) ** (t * freq)) for t, cf in flows]
    mac = sum(t * v for t, v in pv) / dirty
    mod = mac / (1 + y)
    conv = sum(v * (t * freq) * (t * freq + 1) for t, v in pv) / (dirty * (1 + y) ** 2 * freq ** 2)
    clean = dirty - acc
    return BondResult(price=clean, yield_pct=yield_pct, current_yield_pct=coupon_pct / clean * 100 if clean else 0.0,
                      macaulay=mac, modified=mod, convexity=conv, dv01=mod * dirty / 10000,
                      total_coupons=sum(cf for _, cf in flows) - 100.0)


# --------------------------------------------------------------------------- options
def _cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _pdf(x: float) -> float:
    return math.exp(-x * x / 2) / math.sqrt(2 * math.pi)


@dataclass
class OptionResult:
    price: float
    delta: float
    gamma: float
    theta_day: float     # change in price for one day passing
    vega_pt: float       # change in price for one point of volatility
    rho_pt: float        # change in price for one point of interest rate
    prob_itm: float      # the model's chance of finishing in the money
    breakeven: float
    intrinsic: float
    time_value: float


def black_scholes(spot: float, strike: float, days: float, vol_pct: float, rate_pct: float = 0.0,
                  div_pct: float = 0.0, kind: str = "call") -> OptionResult:
    """European option value and sensitivities. `vol_pct`, `rate_pct` and `div_pct` are percent a year."""
    if min(spot, strike) <= 0:
        raise ValueError("price and strike must be above zero")
    call = kind.lower().startswith("c")
    t = max(days, 0.0) / 365.0
    sig, r, q = vol_pct / 100, rate_pct / 100, div_pct / 100
    intrinsic = max(0.0, spot - strike) if call else max(0.0, strike - spot)
    if t <= 0 or sig <= 0:
        itm = 1.0 if intrinsic > 0 else 0.0
        return OptionResult(intrinsic, (itm if call else -itm), 0.0, 0.0, 0.0, 0.0, itm,
                            strike + intrinsic if call else strike - intrinsic, intrinsic, 0.0)
    d1 = (math.log(spot / strike) + (r - q + sig * sig / 2) * t) / (sig * math.sqrt(t))
    d2 = d1 - sig * math.sqrt(t)
    df_r, df_q = math.exp(-r * t), math.exp(-q * t)
    if call:
        price = spot * df_q * _cdf(d1) - strike * df_r * _cdf(d2)
        delta = df_q * _cdf(d1)
        theta = (-spot * df_q * _pdf(d1) * sig / (2 * math.sqrt(t)) - r * strike * df_r * _cdf(d2)
                 + q * spot * df_q * _cdf(d1))
        rho = strike * t * df_r * _cdf(d2)
        prob = _cdf(d2)
    else:
        price = strike * df_r * _cdf(-d2) - spot * df_q * _cdf(-d1)
        delta = -df_q * _cdf(-d1)
        theta = (-spot * df_q * _pdf(d1) * sig / (2 * math.sqrt(t)) + r * strike * df_r * _cdf(-d2)
                 - q * spot * df_q * _cdf(-d1))
        rho = -strike * t * df_r * _cdf(-d2)
        prob = _cdf(-d2)
    gamma = df_q * _pdf(d1) / (spot * sig * math.sqrt(t))
    vega = spot * df_q * _pdf(d1) * math.sqrt(t)
    return OptionResult(price=price, delta=delta, gamma=gamma, theta_day=theta / 365, vega_pt=vega / 100,
                        rho_pt=rho / 100, prob_itm=prob, breakeven=strike + price if call else strike - price,
                        intrinsic=intrinsic, time_value=max(0.0, price - intrinsic))


def implied_vol(price: float, spot: float, strike: float, days: float, rate_pct: float = 0.0,
                div_pct: float = 0.0, kind: str = "call") -> float | None:
    """The volatility (percent a year) that makes the model match a market price; None when no value does."""
    if price <= 0 or days <= 0:
        return None
    lo, hi = 0.01, 500.0
    f = lambda v: black_scholes(spot, strike, days, v, rate_pct, div_pct, kind).price - price  # noqa: E731
    if f(lo) > 0 or f(hi) < 0:
        return None
    for _ in range(100):
        mid = (lo + hi) / 2
        if f(mid) > 0:
            hi = mid
        else:
            lo = mid
        if hi - lo < 1e-6:
            break
    return (lo + hi) / 2


def payoff_table(spot: float, strike: float, premium: float, kind: str = "call", contracts: int = 1,
                 multiplier: int = 100, moves=(-30, -20, -10, -5, 0, 5, 10, 20, 30)) -> list[dict]:
    """Profit or loss at expiry for a bought option across a range of share-price moves."""
    call = kind.lower().startswith("c")
    out = []
    for mv in moves:
        px = spot * (1 + mv / 100)
        value = max(0.0, px - strike) if call else max(0.0, strike - px)
        pnl = (value - premium) * contracts * multiplier
        out.append({"share_move_pct": mv, "share_price": px, "option_value": value, "profit": pnl,
                    "return_pct": (value / premium - 1) * 100 if premium else None})
    return out
