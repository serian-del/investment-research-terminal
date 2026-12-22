"""Full analysis of one ticker: data -> fundamentals -> valuation -> technicals
-> scores -> levels -> stored recommendation."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.analysis import fundamentals as fa
from invterm.analysis import technicals as ta_mod
from invterm.analysis import valuation as va
from invterm.db import models as m
from invterm.db.session import get_setting
from invterm.defaults import BENCHMARKS
from invterm.providers.base import ProviderError, Reliability, utcnow
from invterm.providers.markets import region_for
from invterm.research.levels import long_term_levels, swing_levels, withhold_plan
from invterm.scoring.engine import ScoreResult, score_long_term, score_swing

REGION_BENCHMARK = {"US": "S&P 500", "UK": "FTSE 100", "EU": "STOXX Europe 600", "Other": "MSCI World"}
PEER_METRICS = ("trailing_pe", "forward_pe", "ev_to_ebitda", "price_to_sales", "price_to_book", "fcf_yield",
                "roic", "revenue_cagr_3y", "operating_margin", "dividend_yield", "market_cap")


@dataclass
class StockAnalysis:
    ticker: str
    name: str | None
    currency: str | None
    price: float | None
    price_label: str
    price_stale: bool
    profile: dict
    fm: fa.FundamentalMetrics | None
    valuation: va.ValuationSummary | None
    technicals: dict  # timeframe -> TechnicalSnapshot
    lt_score: ScoreResult | None
    swing_score: ScoreResult | None
    lt_levels: dict | None
    swing_levels: dict | None
    styles: list[str]
    is_held: bool
    data_notes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    benchmark_name: str | None = None
    score_ids: dict = field(default_factory=dict)
    recommendation_ids: dict = field(default_factory=dict)
    sample_data: bool = False
    analysed_at: str = ""
    sources: list[dict] = field(default_factory=list)  # what each number came from, and when

    @property
    def daily(self) -> ta_mod.TechnicalSnapshot | None:
        return self.technicals.get("daily")


def benchmark_series(ds, ticker: str, start: date) -> tuple[pd.Series | None, str]:
    name = REGION_BENCHMARK[region_for(ticker)]
    proxy = BENCHMARKS[name]["ticker"]
    try:
        df, _, _ = ds.get_history(proxy, start=start)
    except ProviderError:
        return None, name
    return (df["adj_close"].fillna(df["close"]) if len(df) else None), name


def estimate_beta(close: pd.Series, bench: pd.Series, years: int = 2) -> float | None:
    """OLS beta of weekly returns over `years` (causal: uses data up to the last bar)."""
    df = pd.concat([close, bench], axis=1, keys=["s", "b"]).dropna()
    df = df[df.index >= df.index[-1] - pd.Timedelta(days=365 * years)] if len(df) else df
    w = df.resample("W-FRI").last().pct_change().dropna()
    if len(w) < 52 or w["b"].var() == 0:
        return None
    return float(w["s"].cov(w["b"]) / w["b"].var())


def peers_for(s: Session, sector: str | None, exclude: str) -> list[dict]:
    if not sector:
        return []
    rows = s.scalars(select(m.Security).where(m.Security.sector == sector, m.Security.ticker != exclude,
                                              m.Security.key_metrics.is_not(None)))
    return [r.key_metrics for r in rows]


def classify_styles(fm: fa.FundamentalMetrics | None, val: va.ValuationSummary | None, mcap_base: float | None) -> list[str]:
    if fm is None:
        return []
    v = fm.values
    out = []
    if (v.get("roic_avg") or 0) > 0.15 and (v.get("revenue_cagr_3y") or 0) > 0.05 and \
            (v.get("gross_margin_stability") or 1) < 0.03:
        out.append("Quality compounder")
    if (v.get("revenue_cagr_3y") or 0) > 0.15:
        out.append("Small-cap growth" if mcap_base and mcap_base < 2e9 else "Growth")
    if (val and val.upside and val.upside > 0.25) or \
            (v.get("trailing_pe") and fm.profile.fair_pe and v["trailing_pe"] < 0.7 * fm.profile.fair_pe):
        out.append("Value")
    if (v.get("dividend_yield") or 0) > 0.03 and (v.get("dividend_fcf_coverage") or 0) > 1.2:
        out.append("Dividend")
    return out


def analyze(s: Session, ds, ticker: str, persist: bool = True, held_tickers: set[str] | None = None) -> StockAnalysis:
    ticker = ticker.upper().strip()
    errors, notes = [], []
    q = ds.get_quote(ticker)
    errors += q.errors
    if q.message:
        notes.append(q.message)
    price = q.price
    start = date.today() - timedelta(days=365 * 5)
    hist, hprov, herr = ds.get_history(ticker, start=start)
    errors += herr
    f, ferr = ds.get_fundamentals(ticker)
    errors += ferr
    profile = dict(f.profile) if f else {}
    sec_row = s.get(m.Security, ticker)
    if sec_row is not None:  # fill gaps from what we stored on earlier successful fetches
        for k in ("name", "sector", "industry", "country"):
            if not profile.get(k) and getattr(sec_row, k):
                profile[k] = getattr(sec_row, k)
                if f:
                    f.profile[k] = getattr(sec_row, k)
                    notes.append(f"{k} taken from stored profile ({sec_row.updated_at:%Y-%m-%d})"
                                 if sec_row.updated_at else f"{k} taken from stored profile")
    trade_ccy = q.currency or profile.get("currency")
    report_ccy = profile.get("financial_currency") or trade_ccy
    fx = 1.0
    if f and trade_ccy and report_ccy and trade_ccy != report_ccy:
        try:
            fx = ds.fx_rate(report_ccy, trade_ccy).rate
            notes.append(f"statements in {report_ccy} converted at {fx:.4f} to {trade_ccy}")
        except ProviderError as exc:
            errors.append(str(exc))
            notes.append("reporting/trading currency differ and FX unavailable: valuation multiples unreliable")
    sample = getattr(ds, "using_sample_data", False)
    unofficial = sample or (f is not None and f.provenance.reliability != Reliability.OFFICIAL) or q.stale
    price_unofficial = sample or q.stale or q.provenance is None or \
        q.provenance.reliability not in (Reliability.OFFICIAL, Reliability.VENDOR)

    bench, bname = benchmark_series(ds, ticker, start)
    if f is not None and f.metrics.get("beta") is None and bench is not None and len(hist) > 120:
        b = estimate_beta(hist["adj_close"].fillna(hist["close"]), bench)
        if b is not None:
            f.metrics["beta"] = b
            notes.append(f"beta {b:.2f} estimated from 2y weekly returns vs {bname} (source beta unavailable)")
    fm = fa.compute(f, price, fx) if f else None
    peers = peers_for(s, profile.get("sector"), ticker)
    shares = profile.get("shares_outstanding") or (f.latest("shares_outstanding") if f else None)
    if not getattr(ds, "using_sample_data", False):
        va.use_observed_risk_free(s)  # discount rates from the stored official 10-year yields, when recent
    else:
        va._OBSERVED_RF.clear()
    val = va.summarise(fm, price, trade_ccy or "?", report_ccy or "?", shares, fx, peers) if fm else None
    techs = {}
    if len(hist) >= 60:
        techs = ta_mod.multi_timeframe(ticker, hist, bench)
        techs["daily"].limitations += [] if not q.stale else ["latest quote is stale"]
    elif len(hist):
        techs = {"daily": ta_mod.analyse(ticker, hist, bench)}
    daily = techs.get("daily")
    sw_lv = swing_levels(daily) if daily and daily.bars >= 60 else None
    lt_lv = long_term_levels(daily, val, price) if val else None

    days_to_earn, n_cat = _catalysts(s, ticker)
    lt_w = get_setting(s, "long_term_weights")
    sw_w = get_setting(s, "swing_weights")
    thr = [tuple(x) for x in get_setting(s, "recommendation_thresholds")]
    lt = score_long_term(fm, val, lt_w, catalysts=n_cat, data_notes=list(notes), unofficial=unofficial,
                         thresholds=thr) if fm else None
    sw = score_swing(daily, sw_lv, sw_w, days_to_earnings=days_to_earn, catalysts=n_cat, unofficial=price_unofficial,
                     thresholds=thr) if daily and daily.bars >= 60 else None
    if sample:
        for sc in (lt, sw):
            if sc:
                sc.confidence = "low"
                sc.data_notes.append("SAMPLE DATA: synthetic values, not a real assessment")
                from invterm.scoring.engine import cap_by_confidence

                cap_by_confidence(sc)
    # Levels are computed first because the swing score grades their risk/reward; an idea the
    # score then rates REDUCE or SELL is not presented with a purchase plan.
    if lt:
        lt_lv, why = withhold_plan(lt_lv, lt.label)
        if why:
            lt.data_notes.append(why)
    if sw:
        sw_lv, why = withhold_plan(sw_lv, sw.label)
        if why:
            sw.data_notes.append(why)
    mcap_base = None
    if fm and fm.values.get("market_cap") and trade_ccy:
        try:
            mcap_base = ds.convert(fm.values["market_cap"], trade_ccy, "GBP")
        except ProviderError:
            pass
    held = ticker in (held_tickers or set())
    sa = StockAnalysis(ticker, profile.get("name"), trade_ccy, price, q.label, q.stale, profile, fm, val, techs,
                       lt, sw, lt_lv, sw_lv, classify_styles(fm, val, mcap_base), held, notes, errors, bname,
                       sample_data=sample, analysed_at=utcnow().isoformat())
    sa.sources = _sources(q, hprov, f, bname)
    if fm:
        _store_key_metrics(s, ticker, fm)
    if persist:
        persist_analysis(s, sa)
    return sa


def _sources(q, hprov, f, bench_name) -> list[dict]:
    def row(what, p):
        if p is None:
            return {"data": what, "source": "unavailable", "reliability": None, "as_of": None, "retrieved_at": None}
        return {"data": what, "source": p.source, "reliability": p.reliability.value,
                "as_of": p.as_of.isoformat() if p.as_of else None,
                "retrieved_at": p.retrieved_at.isoformat() if p.retrieved_at else None}

    out = [row("share price" + (" (STALE)" if q.stale else ""), q.provenance), row("price history", hprov)]
    if f is not None:
        out.append(row("fundamentals", f.provenance))
        by_src: dict[str, list[str]] = {}
        for k, src in (f.profile.get("field_sources") or {}).items():
            by_src.setdefault(src, []).append(k)
        for src, keys in by_src.items():
            out.append({"data": "statement lines: " + ", ".join(sorted(keys)[:8]) + ("…" if len(keys) > 8 else ""),
                        "source": src, "reliability": None, "as_of": None, "retrieved_at": None})
    else:
        out.append(row("fundamentals", None))
    out.append({"data": f"benchmark ({bench_name})", "source": "price history provider", "reliability": None,
                "as_of": None, "retrieved_at": None})
    return out


def _catalysts(s: Session, ticker: str) -> tuple[int | None, int]:
    today = date.today()
    rows = list(s.scalars(select(m.Catalyst).where(m.Catalyst.ticker == ticker, m.Catalyst.event_date >= today,
                                                    m.Catalyst.event_date <= today + timedelta(days=60))))
    earn = sorted(r.event_date for r in rows if r.kind == "earnings")
    verified = sum(1 for r in rows if r.verification == "verified" and r.kind != "earnings")
    return ((earn[0] - today).days if earn else None), verified


def _store_key_metrics(s: Session, ticker: str, fm: fa.FundamentalMetrics) -> None:
    sec = s.get(m.Security, ticker)
    if sec is None:
        sec = m.Security(ticker=ticker)
        s.add(sec)
    sec.key_metrics = {k: fm.values.get(k) for k in PEER_METRICS}
    sec.key_metrics_at = utcnow()


def persist_analysis(s: Session, sa: StockAnalysis) -> None:
    for strat, sc, lv in (("long_term", sa.lt_score, sa.lt_levels), ("swing", sa.swing_score, sa.swing_levels)):
        if sc is None:
            continue
        row = m.StockScore(ticker=sa.ticker, strategy=strat, total=sc.total, confidence=sc.confidence,
                           coverage=sc.coverage, categories=sc.categories_dict(), evidence=sc.evidence,
                           weaknesses=sc.weaknesses, weights=sc.weights_used,
                           data_as_of={"price": sa.price_label, "notes": sc.data_notes,
                                       "adjustments": sc.weight_adjustments})
        s.add(row)
        s.flush()
        sa.score_ids[strat] = row.id
        rec = m.Recommendation(
            ticker=sa.ticker, strategy=strat, label=sc.label, is_held=sa.is_held, score_id=row.id, score=sc.total,
            price_at_rec=sa.price, currency=sa.currency,
            ideal_entry=(lv or {}).get("ideal_entry"), entry_low=(lv or {}).get("entry_low"),
            entry_high=(lv or {}).get("entry_high"), target=(lv or {}).get("target"), stop=(lv or {}).get("stop"),
            risk_reward=(lv or {}).get("risk_reward"),
            rationale="; ".join(sc.evidence[:4]) or None,
            detail={"confidence": sc.confidence, "weaknesses": sc.weaknesses[:6], "styles": sa.styles,
                    "sample_data": sa.sample_data, "price_label": sa.price_label,
                    "fair_value": sa.valuation.fair_value if sa.valuation else None,
                    "upside": sa.valuation.upside if sa.valuation else None,
                    "valuation_label": sa.valuation.label if sa.valuation else None,
                    "upside_pct": (lv or {}).get("upside_pct"), "setup": (lv or {}).get("setup"),
                    "entry_status": (lv or {}).get("entry_status"), "levels_note": (lv or {}).get("note"),
                    "holder_review": (lv or {}).get("holder_review")})
        s.add(rec)
        s.flush()
        sa.recommendation_ids[strat] = rec.id
