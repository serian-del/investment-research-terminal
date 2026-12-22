"""Value the portfolio: native-currency figures per holding plus GBP consolidation."""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.db import models as m
from invterm.portfolio.service import active_holdings
from invterm.providers.base import ProviderError
from invterm.providers.markets import exchange_for, region_for


@dataclass
class PortfolioValuation:
    holdings: pd.DataFrame
    base_currency: str
    invested_base: float
    cash_base: float
    total_base: float
    unrealised_pl_base: float | None
    day_change_base: float | None
    realised_pl_base: float | None
    fx_used: dict[str, dict] = field(default_factory=dict)
    issues: list[str] = field(default_factory=list)
    uses_sample_data: bool = False

    @property
    def has_stale(self) -> bool:
        return bool(len(self.holdings)) and bool(self.holdings["stale"].any())

    @property
    def day_change_pct(self) -> float | None:
        """Today's move as a % of the value at the previous close (cash included, it does not move)."""
        if self.day_change_base is None:
            return None
        before = self.total_base - self.day_change_base
        return self.day_change_base / before * 100.0 if before > 0 else None

    @property
    def cost_base(self) -> float | None:
        """What the holdings with a known average price cost, in base currency at today's FX rate."""
        if not len(self.holdings):
            return None
        c = self.holdings["cost_base"].dropna()
        return float(c.sum()) if len(c) else None

    @property
    def unrealised_pct(self) -> float | None:
        """Unrealised P/L as a % of what those holdings cost."""
        cost = self.cost_base
        if self.unrealised_pl_base is None or not cost:
            return None
        return self.unrealised_pl_base / cost * 100.0

    @property
    def cash_pct(self) -> float | None:
        return self.cash_base / self.total_base * 100.0 if self.total_base else None

    @property
    def priced_at(self):
        """The oldest price time among the holdings: the figures are at least this fresh."""
        if not len(self.holdings) or "priced_at" not in self.holdings:
            return None
        t = self.holdings["priced_at"].dropna()
        return min(t) if len(t) else None


def value_portfolio(s: Session, ds, base: str = "GBP") -> PortfolioValuation:
    rows = []
    issues: list[str] = []
    fx_used: dict[str, dict] = {}

    def fx(ccy: str) -> float | None:
        if ccy in fx_used:
            return fx_used[ccy]["rate"]
        try:
            q = ds.fx_rate(ccy, base)
        except ProviderError as exc:
            issues.append(f"No FX rate {ccy}->{base}: {exc}")
            fx_used[ccy] = {"rate": None}
            return None
        fx_used[ccy] = {"rate": q.rate, "date": q.rate_date.isoformat(), "source": q.provenance.source,
                        "notes": q.provenance.notes}
        if any("STALE" in n for n in q.provenance.notes):
            issues.append(f"FX {ccy}->{base} is stale (rate date {q.rate_date})")
        return q.rate

    held = active_holdings(s)
    # one concurrent round of downloads for every holding that has no fresh quote, instead of one at a time
    quotes = ds.get_quotes([h.ticker for h in held]) if hasattr(ds, "get_quotes") else {}
    _ensure_profiles(s, ds, held)
    for h in held:
        q = quotes.get(h.ticker.upper()) or ds.get_quote(h.ticker)
        sec = s.get(m.Security, h.ticker)
        price = q.price
        price_ccy = q.currency or h.currency
        if price is not None and price_ccy and h.currency and price_ccy != h.currency:
            # holding recorded in a different currency than the market quote: convert the price
            try:
                price = price * ds.fx_rate(price_ccy, h.currency).rate
            except ProviderError:
                issues.append(f"{h.ticker}: cannot convert {price_ccy} price to {h.currency}")
                price = None
        mv = h.shares * price if price is not None else None
        cost = h.shares * h.avg_price if h.avg_price is not None else None
        pl = mv - cost if (mv is not None and cost is not None) else None
        ret = (pl / cost * 100.0) if (pl is not None and cost) else None
        rate = fx(h.currency)
        day_chg = None
        day_pct = None
        if q.price is not None and q.previous_close:
            day_chg = h.shares * (q.price - q.previous_close) * (price / q.price if q.price else 1.0)
            day_pct = (q.price / q.previous_close - 1.0) * 100.0
        if not q.ok:
            issues.append(f"{h.ticker}: no price ({q.message})")
        elif q.stale:
            issues.append(f"{h.ticker}: price is stale - {q.label}")
        if h.avg_price is None:
            issues.append(f"{h.ticker}: average purchase price missing, P/L unavailable")
        ex = exchange_for(h.ticker)
        rows.append({
            "ticker": h.ticker, "account": h.account or "Main", "name": h.name or (sec.name if sec else None),
            "shares": h.shares,
            "avg_price": h.avg_price, "currency": h.currency, "price": price, "price_source": q.label,
            "stale": q.stale or not q.ok, "market_value": mv, "cost_basis": cost, "unrealised_pl": pl,
            "return_pct": ret, "fx_to_base": rate,
            "value_base": mv * rate if (mv is not None and rate) else None,
            "pl_base": pl * rate if (pl is not None and rate) else None,
            "day_change_base": day_chg * rate if (day_chg is not None and rate) else None,
            "day_change_pct": day_pct,
            "cost_base": cost * rate if (cost is not None and rate and pl is not None) else None,
            "priced_at": (q.provenance.as_of or q.provenance.retrieved_at) if q.provenance else None,
            "category": h.category, "timeframe": h.timeframe, "thesis": h.thesis,
            "sector": sec.sector if sec else None, "country": (sec.country if sec and sec.country else
                                                              (ex.country if ex else None)),
            "region": region_for(h.ticker), "declared_market_value": h.declared_market_value,
        })
    df = pd.DataFrame(rows)
    cash_base = 0.0
    for c in s.scalars(select(m.CashBalance)):
        r = fx(c.currency)
        if r is None:
            issues.append(f"Cash in {c.currency} excluded: no FX rate")
            continue
        cash_base += c.amount * r
    invested = float(df["value_base"].dropna().sum()) if len(df) else 0.0
    total = invested + cash_base
    if len(df):
        df["allocation_pct"] = df["value_base"] / total * 100.0 if total else None
    pl_vals = df["pl_base"].dropna() if len(df) else pd.Series(dtype=float)
    unreal = float(pl_vals.sum()) if len(pl_vals) else None
    day = float(df["day_change_base"].dropna().sum()) if len(df) and df["day_change_base"].notna().any() else None
    realised = _realised_from_trades(s, base, fx, issues)
    return PortfolioValuation(df, base, invested, cash_base, total, unreal, day, realised, fx_used, issues,
                              getattr(ds, "using_sample_data", False))


_profile_tried: set[tuple[str, str]] = set()


def _ensure_profiles(s: Session, ds, held: list) -> None:
    """A holding entered with just a ticker has no name, sector or country, so exposure charts would show
    "Unknown". Fetch its company/fund profile once (it is then stored and reused); never in sample mode,
    and at most once per ticker while the app runs, so an outage cannot slow every page."""
    if getattr(ds, "using_sample_data", True) or not hasattr(ds, "get_fundamentals"):
        return
    key = str(getattr(s.get_bind(), "url", ""))
    todo = [h.ticker for h in held if not h.name and s.get(m.Security, h.ticker) is None
            and (key, h.ticker) not in _profile_tried][:6]
    todo = list(dict.fromkeys(todo))
    _profile_tried.update((key, t) for t in todo)
    if not todo:
        return
    try:
        if hasattr(ds, "prefetch_fundamentals"):
            ds.prefetch_fundamentals(todo)  # side by side: four holdings cost one wait, not four
        else:
            for t in todo:
                ds.get_fundamentals(t)
    except Exception:  # noqa: BLE001 - a profile is a nicety; valuation must not depend on it
        return


def _realised_from_trades(s: Session, base: str, fx, issues: list[str] | None = None) -> float | None:
    """Realised P/L in base currency: closed trades in the Trade Journal (at the FX rate recorded when each
    was closed, else today's rate) plus the sales in your buy history, such as those a Revolut statement
    brought in. A sale logged in both places counts once. A trade that cannot be converted is left out and
    reported, never counted as zero."""
    from invterm.portfolio.history import realised_from_sales

    total = 0.0
    found = False
    journal = []
    for t in s.scalars(select(m.ActualTrade).where(m.ActualTrade.status == "CLOSED")):
        if t.exit_price is None:
            continue
        if t.exit_date:
            journal.append((t.ticker, t.exit_date, float(t.shares)))
        pl = (t.exit_price - t.entry_price) * t.shares - (t.fees or 0.0)
        rate = t.exit_fx_to_base or (1.0 if (t.currency or base) == base else fx(t.currency))
        if not rate:
            if issues is not None:
                issues.append(f"Realised P/L excludes {t.ticker} ({t.currency}): no FX rate")
            continue
        found = True
        total += pl * rate
    try:
        sales, n = realised_from_sales(s, fx, base, journal, issues)
    except Exception as exc:  # noqa: BLE001 - history is extra; the valuation must not fail on it
        if issues is not None:
            issues.append(f"Realised P/L leaves out sales in your buy history: {exc}")
        sales, n = 0.0, 0
    if n:
        found, total = True, total + sales
    return total if found else None
