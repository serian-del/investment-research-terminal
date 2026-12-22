"""Universe management and screening.

The universe is a stored list of securities: a bundled seed list (US large and
mid/small caps, UK, Europe) plus anything the user adds. `refresh_universe_from_web`
can pull current index constituents from Wikipedia on a machine with internet.

Screening = hard exclusions (penny stocks, illiquid, thin reporting) then the
same analysis and scoring used everywhere else, then user filters.
"""
from __future__ import annotations

import json

import csv
import logging
import time
from dataclasses import dataclass, field
from importlib import resources

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.db import models as m
from invterm.db.session import get_setting
from invterm.portfolio.service import active_holdings
from invterm.providers.base import ProviderError, utcnow
from invterm.providers.markets import exchange_for, region_for
from invterm.research.analyzer import StockAnalysis, analyze

log = logging.getLogger(__name__)


def load_seed_universe(s: Session) -> int:
    n = 0
    with resources.files("invterm.data").joinpath("universe_seed.csv").open() as fh:
        for row in csv.DictReader(fh):
            t = row["ticker"].strip().upper()
            sec = s.get(m.Security, t)
            if sec is None:
                ex = exchange_for(t)
                sec = m.Security(ticker=t, currency=ex.currency if ex else None, country=ex.country if ex else None,
                                 exchange=ex.code if ex else None)
                s.add(sec)
            tags = set(sec.universe_tags or []) | {row["tag"]}
            sec.universe_tags = sorted(tags)
            sec.in_universe = True
            n += 1
    s.flush()
    return n


def _seed_order() -> dict[str, int]:
    """Seed-file position, interleaved across its groups (US large, US mid/small, UK, Europe) so a
    partial scan samples every market instead of only the first group."""
    groups: dict[str, list[str]] = {}
    with resources.files("invterm.data").joinpath("universe_seed.csv").open() as fh:
        for row in csv.DictReader(fh):
            groups.setdefault(row["tag"], []).append(row["ticker"].strip().upper())
    out: dict[str, int] = {}
    lists = list(groups.values())
    for i in range(max((len(g) for g in lists), default=0)):
        for g in lists:
            if i < len(g):
                out.setdefault(g[i], len(out))
    return out


def scan_order(s: Session) -> list[str]:
    """Universe tickers in the order a scan should take them: holdings, then watchlist and stocks you
    added, then anything never scanned, then the longest-unscanned first. Ties go to larger companies
    and then the seed list's own order. Never alphabetical: a limited scan used to analyse only A–C."""
    from invterm.db.session import get_setting as _gs

    secs = list(s.scalars(select(m.Security).where(m.Security.in_universe.is_(True))))
    if not secs:
        load_seed_universe(s)
        secs = list(s.scalars(select(m.Security).where(m.Security.in_universe.is_(True))))
    held = {h.ticker for h in active_holdings(s)}
    watched = {i.ticker for i in s.scalars(select(m.WatchlistItem))}
    seen = dict(_gs(s, "scan_attempts") or {})
    seed = _seed_order()

    def key(sec):
        t = sec.ticker
        tier = 0 if t in held else 1 if (t in watched or "user" in (sec.universe_tags or [])) else 2
        return (tier, seen.get(t, ""), -(sec.market_cap or 0), seed.get(t, len(seed)), t)

    return [sec.ticker for sec in sorted(secs, key=key)]


def mark_scanned(s: Session, tickers: list[str], when: str | None = None) -> None:
    """Remember when each ticker was last attempted (analysed, excluded or errored), so the next
    partial scan moves on to the ones not looked at for longest."""
    from invterm.db.session import set_setting

    seen = dict(get_setting(s, "scan_attempts") or {})
    when = when or utcnow().isoformat()
    seen.update({t: when for t in tickers})
    set_setting(s, "scan_attempts", seen)


def add_to_universe(s: Session, ticker: str, tag: str = "user") -> m.Security:
    t = ticker.upper().strip()
    sec = s.get(m.Security, t) or m.Security(ticker=t)
    sec.in_universe = True
    sec.universe_tags = sorted(set(sec.universe_tags or []) | {tag})
    s.merge(sec)
    s.flush()
    return sec


def refresh_universe_from_web(s: Session) -> dict:
    """Pull constituents of major indices from Wikipedia (needs internet + lxml).
    Returns counts per index; failures are reported, not hidden."""
    sources = {
        "sp500": ("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", "Symbol", ""),
        "ftse100": ("https://en.wikipedia.org/wiki/FTSE_100_Index", "Ticker", ".L"),
        "ftse250": ("https://en.wikipedia.org/wiki/FTSE_250_Index", "Ticker", ".L"),
    }
    out = {}
    for tag, (url, col, suffix) in sources.items():
        try:
            tables = pd.read_html(url)
        except Exception as exc:  # noqa: BLE001
            out[tag] = f"failed: {exc}"
            continue
        tbl = next((t for t in tables if col in t.columns), None)
        if tbl is None:
            out[tag] = "failed: table not found"
            continue
        n = 0
        for raw in tbl[col].dropna().astype(str):
            t = raw.strip().upper().replace(".", "-") + suffix
            if suffix == ".L" and t.endswith("-.L"):
                t = t.replace("-.L", ".L")
            add_to_universe(s, t, tag)
            n += 1
        out[tag] = n
    return out


@dataclass
class ScreenResult:
    rows: pd.DataFrame
    excluded: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    analysed: int = 0
    run_at: str = ""


def exclusion_reason(sa: StockAnalysis, limits: dict, ds) -> str | None:
    if sa.price is None:
        return "no price"
    ccy = sa.currency or "USD"
    mcap0 = sa.fm.values.get("market_cap") if sa.fm else None
    try:
        mcap0_base = ds.convert(mcap0, ccy, "GBP") if mcap0 else None
    except ProviderError:
        mcap0_base = None
    # penny stock = low price AND small company (Lloyds at 96p is not a penny stock)
    if ccy in ("USD", "GBP", "EUR") and sa.price < limits.get("min_price", 1.0) and \
            (mcap0_base is None or mcap0_base < 3e8):
        return f"penny stock (price {sa.price:.2f} {ccy}, small market cap)"
    d = sa.daily
    if d is None or d.bars < 120:
        return "insufficient trading history"
    adv = d.values.get("avg_daily_value20")
    try:
        adv_base = ds.convert(adv, ccy, "GBP") if adv else None
    except ProviderError:
        adv_base = None
    if adv_base is not None and adv_base < limits.get("min_avg_daily_value_gbp", 250_000):
        return f"illiquid (avg daily value ≈ £{adv_base:,.0f})"
    mcap = sa.fm.values.get("market_cap") if sa.fm else None
    try:
        mcap_base = ds.convert(mcap, ccy, "GBP") if mcap else None
    except ProviderError:
        mcap_base = None
    if mcap_base is not None and mcap_base < limits.get("min_market_cap_gbp", 1e8):
        return f"micro-cap (≈ £{mcap_base / 1e6:,.0f}m)"
    if sa.fm is None or sa.fm.years_of_data < 2:
        return "inadequate financial reporting (fewer than 2 years of statements)"
    if (sa.profile.get("quote_type") or "EQUITY") not in ("EQUITY",):
        return f"not an equity ({sa.profile.get('quote_type')})"
    return None


def analysis_row(sa: StockAnalysis, ds=None) -> dict:
    fm = sa.fm.values if sa.fm else {}
    d = sa.daily
    mcap = fm.get("market_cap")
    mcap_gbp = None
    if ds is not None and mcap and sa.currency:
        try:
            mcap_gbp = ds.convert(mcap, sa.currency, "GBP")
        except ProviderError:
            pass
    return {
        "ticker": sa.ticker, "name": sa.name, "region": region_for(sa.ticker),
        "country": sa.profile.get("country"), "exchange": (exchange_for(sa.ticker).code if exchange_for(sa.ticker) else None),
        "sector": sa.profile.get("sector"), "industry": sa.profile.get("industry"),
        "price": sa.price, "currency": sa.currency, "price_stale": sa.price_stale,
        "market_cap_gbp": mcap_gbp, "styles": ", ".join(sa.styles),
        "lt_score": sa.lt_score.total if sa.lt_score else None,
        "lt_label": sa.lt_score.label if sa.lt_score else None,
        "lt_confidence": sa.lt_score.confidence if sa.lt_score else None,
        "swing_score": sa.swing_score.total if sa.swing_score else None,
        "swing_label": sa.swing_score.label if sa.swing_score else None,
        "swing_confidence": sa.swing_score.confidence if sa.swing_score else None,
        "fair_value": sa.valuation.fair_value if sa.valuation else None,
        "upside": sa.valuation.upside if sa.valuation else None,
        "valuation_label": sa.valuation.label if sa.valuation else None,
        "trailing_pe": fm.get("trailing_pe"), "forward_pe": fm.get("forward_pe"), "peg": fm.get("peg"),
        "ev_to_ebitda": fm.get("ev_to_ebitda"), "price_to_sales": fm.get("price_to_sales"),
        "price_to_book": fm.get("price_to_book"), "fcf_yield": fm.get("fcf_yield"),
        "dividend_yield": fm.get("dividend_yield"), "revenue_cagr_3y": fm.get("revenue_cagr_3y"),
        "eps_cagr_3y": fm.get("eps_cagr_3y"), "roic": fm.get("roic"), "operating_margin": fm.get("operating_margin"),
        "net_debt_to_ebitda": fm.get("net_debt_to_ebitda"),
        "rsi14": d.values.get("rsi14") if d else None, "trend": d.trend if d else None,
        "ret_3m": d.values.get("ret_3m") if d else None, "rs_3m": d.values.get("rs_3m") if d else None,
        "above_sma200": (d.price > d.values["sma200"]) if d and d.values.get("sma200") else None,
        "breakout": d.signals.get("breakout") if d else None,
        "pullback": d.signals.get("pullback_in_uptrend") if d else None,
        "oversold": d.signals.get("oversold") if d else None,
        "unusual_volume": d.signals.get("unusual_volume") if d else None,
        "volume_ratio": d.values.get("volume_ratio") if d else None,
        "swing_entry_low": (sa.swing_levels or {}).get("entry_low"),
        "swing_entry_high": (sa.swing_levels or {}).get("entry_high"),
        "swing_target": (sa.swing_levels or {}).get("target"), "swing_stop": (sa.swing_levels or {}).get("stop"),
        "swing_rr": (sa.swing_levels or {}).get("risk_reward"),
        "lt_entry_low": (sa.lt_levels or {}).get("entry_low"), "lt_entry_high": (sa.lt_levels or {}).get("entry_high"),
        "lt_target": (sa.lt_levels or {}).get("target"), "lt_rr": (sa.lt_levels or {}).get("risk_reward"),
        "held": sa.is_held,
    }


def run_screen(s: Session, ds, tickers: list[str] | None = None, persist: bool = True, throttle: float = 0.0,
               progress=None, limit: int | None = None) -> ScreenResult:
    if tickers is None:
        tickers = scan_order(s)
    held = {h.ticker for h in active_holdings(s)}
    tickers = list(dict.fromkeys([*held, *tickers]))[: limit or None]
    limits = get_setting(s, "risk_limits")
    rows, excluded, errors = [], [], []
    for i, t in enumerate(tickers):
        if progress:
            progress(i, len(tickers), t)
        try:
            sa = analyze(s, ds, t, persist=persist, held_tickers=held)
        except Exception as exc:  # noqa: BLE001 - one bad ticker must not stop the scan
            errors.append(f"{t}: {type(exc).__name__}: {exc}")
            continue
        if persist:
            # commit per ticker: a long scan must not hold the database's write lock for minutes,
            # or the app and scheduled jobs fail with "database is locked"
            s.commit()
        reason = exclusion_reason(sa, limits, ds)
        if reason and t not in held:
            excluded.append({"ticker": t, "reason": reason})
            continue
        rows.append(analysis_row(sa, ds))
        if throttle:
            time.sleep(throttle)
    if persist:
        mark_scanned(s, tickers)
    df = pd.DataFrame(rows)
    res = ScreenResult(df, excluded, errors, len(tickers), utcnow().isoformat())
    if persist:
        save_screen(s, res)
    return res


def save_screen(s: Session, res: ScreenResult) -> None:
    """Keep the last full screen (all metrics) so pages can filter it without re-fetching.
    Merges by ticker so a partial scan does not discard earlier results."""
    from invterm.db.session import get_setting, set_setting

    prev = get_setting(s, "last_screen") or {}
    by_t = {r["ticker"]: r for r in prev.get("rows", [])}
    run_at = res.run_at
    for r in json.loads(res.rows.to_json(orient="records", date_format="iso")) if len(res.rows) else []:
        r["screened_at"] = run_at
        by_t[r["ticker"]] = r
    for x in res.excluded:
        by_t.pop(x["ticker"], None)
    set_setting(s, "last_screen", {"run_at": run_at, "rows": list(by_t.values()), "excluded": res.excluded,
                                   "errors": res.errors[:200], "analysed": res.analysed})


def load_screen(s: Session) -> tuple[pd.DataFrame, dict]:
    from invterm.db.session import get_setting

    d = get_setting(s, "last_screen") or {}
    df = pd.DataFrame(d.get("rows", []))
    meta = {k: v for k, v in d.items() if k != "rows"}
    return df, meta


@dataclass
class ScreenFilters:
    regions: list[str] | None = None
    countries: list[str] | None = None
    exchanges: list[str] | None = None
    sectors: list[str] | None = None
    min_mcap_gbp: float | None = None
    max_mcap_gbp: float | None = None
    max_pe: float | None = None
    max_ev_ebitda: float | None = None
    min_fcf_yield: float | None = None
    min_revenue_growth: float | None = None
    min_roic: float | None = None
    min_dividend_yield: float | None = None
    min_lt_score: float | None = None
    min_swing_score: float | None = None
    trend: list[str] | None = None
    rsi_range: tuple[float, float] | None = None
    above_sma200: bool | None = None
    signals: list[str] | None = None   # breakout, pullback, oversold, unusual_volume
    styles: list[str] | None = None
    text: str | None = None


def apply_filters(df: pd.DataFrame, f: ScreenFilters) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.copy()

    def keep(mask):
        nonlocal out
        out = out[mask.fillna(False)]

    if f.text:
        t = f.text.lower()
        keep(out["ticker"].str.lower().str.contains(t) | out["name"].fillna("").str.lower().str.contains(t)
             | out["industry"].fillna("").str.lower().str.contains(t))
    for col, vals in (("region", f.regions), ("country", f.countries), ("exchange", f.exchanges),
                      ("sector", f.sectors), ("trend", f.trend)):
        if vals:
            keep(out[col].isin(vals))
    for col, lo in (("market_cap_gbp", f.min_mcap_gbp), ("fcf_yield", f.min_fcf_yield),
                    ("revenue_cagr_3y", f.min_revenue_growth), ("roic", f.min_roic),
                    ("dividend_yield", f.min_dividend_yield), ("lt_score", f.min_lt_score),
                    ("swing_score", f.min_swing_score)):
        if lo is not None:
            keep(out[col] >= lo)
    for col, hi in (("market_cap_gbp", f.max_mcap_gbp), ("trailing_pe", f.max_pe), ("ev_to_ebitda", f.max_ev_ebitda)):
        if hi is not None:
            keep((out[col] <= hi) & (out[col] > 0))
    if f.rsi_range:
        keep(out["rsi14"].between(*f.rsi_range))
    if f.above_sma200 is not None:
        keep(out["above_sma200"] == f.above_sma200)
    for sig in f.signals or []:
        keep(out[sig] == True)  # noqa: E712
    if f.styles:
        keep(out["styles"].fillna("").apply(lambda s_: any(x in s_ for x in f.styles)))
    return out


def latest_screen_table(s: Session) -> pd.DataFrame:
    """Rebuild a screen table from the most recent stored scores (no network)."""
    q = select(m.Recommendation).order_by(m.Recommendation.created_at.desc())
    latest: dict[tuple[str, str], m.Recommendation] = {}
    for r in s.scalars(q):
        latest.setdefault((r.ticker, r.strategy), r)
    rows: dict[str, dict] = {}
    for (t, strat), r in latest.items():
        sec = s.get(m.Security, t)
        row = rows.setdefault(t, {"ticker": t, "name": sec.name if sec else None,
                                  "sector": sec.sector if sec else None, "region": region_for(t),
                                  "currency": r.currency, "price": r.price_at_rec, "as_of": r.created_at,
                                  "held": r.is_held, "styles": ", ".join((r.detail or {}).get("styles", []))})
        pre = "lt" if strat == "long_term" else "swing"
        row[f"{pre}_score"] = r.score
        row[f"{pre}_label"] = r.label
        row[f"{pre}_confidence"] = (r.detail or {}).get("confidence")
        row[f"{pre}_entry_low"], row[f"{pre}_entry_high"] = r.entry_low, r.entry_high
        row[f"{pre}_target"], row[f"{pre}_stop"], row[f"{pre}_rr"] = r.target, r.stop, r.risk_reward
        row[f"{pre}_rec_id"] = r.id
        det = r.detail or {}
        row[f"{pre}_upside"] = det.get("upside_pct")
        if pre == "lt":
            row["upside"], row["fair_value"] = det.get("upside"), det.get("fair_value")
            row["valuation_label"] = det.get("valuation_label")
        else:
            row["swing_setup"] = det.get("setup")
        row["sample_data"] = det.get("sample_data", False)
        row["as_of"] = max(row["as_of"], r.created_at)
    return pd.DataFrame(list(rows.values()))
