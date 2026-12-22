"""The 27-point stock recommendation report.

Built only from what the analysis actually retrieved. Anything unavailable is
written as unavailable, never estimated in its place. Reports are stored as new
rows; an older report is never edited when a newer analysis arrives.
"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.db import models as m
from invterm.providers.markets import exchange_for
from invterm.research.analyzer import StockAnalysis

SECTIONS = [
    "Company overview", "Ticker and exchange", "Current share price", "Market capitalisation",
    "Investment strategy classification", "Investment thesis", "Fundamental analysis", "Technical analysis",
    "Current valuation", "Bull-case scenario", "Base-case scenario", "Bear-case scenario", "Expected upside",
    "Potential downside", "Ideal entry price", "Acceptable entry range", "Alternative entry scenarios",
    "Price target", "Stop-loss level", "Thesis invalidation conditions", "Risk/reward ratio",
    "Investment timeframe", "Upcoming catalysts", "Key risks", "Confidence rating", "Overall score out of 100",
    "Sources and research date",
]
assert len(SECTIONS) == 27

NA = "Unavailable (not retrieved; not estimated)"


def _num(v, dp=2, ccy=None):
    if v is None or v != v:
        return None
    s = f"{v:,.{dp}f}"
    return f"{s} {ccy}" if ccy else s


def _pct(v, dp=1):
    return None if v is None or v != v else f"{v * 100:+.{dp}f}%"


def _big(v, ccy):
    if v is None:
        return None
    for div, suf in ((1e12, "tn"), (1e9, "bn"), (1e6, "m")):
        if abs(v) >= div:
            return f"{v / div:,.2f}{suf} {ccy or ''}".strip()
    return f"{v:,.0f} {ccy or ''}".strip()


def _upcoming(s: Session, ticker: str) -> list[dict]:
    rows = s.scalars(select(m.Catalyst).where(m.Catalyst.ticker == ticker, m.Catalyst.event_date >= date.today(),
                                              m.Catalyst.event_date <= date.today() + timedelta(days=120))
                     .order_by(m.Catalyst.event_date))
    return [{"date": r.event_date.isoformat(), "kind": r.kind, "description": r.description,
             "verification": r.verification, "source": r.source} for r in rows]


def build_report(s: Session, sa: StockAnalysis, strategy: str | None = None) -> dict:
    """Return {"sections": [{n, title, body}], "attractive": [...], "could_fail": [...], meta...}."""
    if strategy is None:
        cands = [(sc.total, st) for st, sc in (("long_term", sa.lt_score), ("swing", sa.swing_score)) if sc]
        strategy = max(cands)[1] if cands else "long_term"
    sc = sa.lt_score if strategy == "long_term" else sa.swing_score
    lv = (sa.lt_levels if strategy == "long_term" else sa.swing_levels) or {}
    fm = sa.fm.values if sa.fm else {}
    val = sa.valuation
    d = sa.daily
    ccy = sa.currency
    ex = exchange_for(sa.ticker)
    cats = _upcoming(s, sa.ticker)
    p = sa.profile

    def sec(title, body):
        return {"title": title, "body": body if body not in (None, "", []) else NA}

    overview = " · ".join(x for x in (sa.name, p.get("sector"), p.get("industry"), p.get("country")) if x)
    summary = (p.get("summary") or "")[:600]
    price = (f"{_num(sa.price, 2, ccy)} — {sa.price_label}" if sa.price is not None else
             "Live price unavailable. " + (sa.price_label or ""))
    if sa.price_stale:
        price = "LAST VERIFIED PRICE (not live): " + price

    fund = []
    for k, label, kind in (("revenue_cagr_3y", "Revenue growth (3y CAGR)", "pct"),
                           ("eps_cagr_3y", "EPS growth (3y CAGR)", "pct"),
                           ("operating_margin", "Operating margin", "pct"), ("roic", "ROIC", "pct"),
                           ("roe", "ROE", "pct"), ("fcf_yield", "FCF yield", "pct"),
                           ("net_debt_to_ebitda", "Net debt / EBITDA", "x"), ("interest_cover", "Interest cover", "x"),
                           ("trailing_pe", "P/E (trailing)", "x"), ("forward_pe", "P/E (forward)", "x"),
                           ("ev_to_ebitda", "EV/EBITDA", "x"), ("price_to_book", "P/B", "x"),
                           ("dividend_yield", "Dividend yield", "pct")):
        v = fm.get(k)
        if v is not None:
            fund.append(f"{label}: {_pct(v) if kind == 'pct' else _num(v, 1) + 'x'}")
    if sa.fm:
        fund += [f"+ {x}" for x in sa.fm.flags[:5]] + [f"– {x}" for x in sa.fm.concerns[:5]]
        if sa.fm.missing:
            fund.append(f"Missing: {', '.join(sa.fm.missing[:8])}")

    tech = []
    if d:
        v = d.values
        tech.append(f"Trend: {d.trend}; data to {d.last_date}")
        for k, label in (("sma50", "50-day avg"), ("sma200", "200-day avg"), ("rsi14", "RSI(14)"),
                         ("atr14", "ATR(14)"), ("adx14", "ADX(14)")):
            if v.get(k) is not None:
                tech.append(f"{label}: {_num(v[k], 2)}")
        for k, label in (("ret_3m", "3-month return"), ("rs_3m", "3-month relative strength vs benchmark")):
            if v.get(k) is not None:
                tech.append(f"{label}: {_pct(v[k])}")
        sig = [k.replace("_", " ") for k, on in d.signals.items() if on is True]
        if sig:
            tech.append("Signals: " + ", ".join(sig))
        sup = [x["level"] for x in d.levels.get("support", [])][:3]
        res = [x["level"] for x in d.levels.get("resistance", [])][:3]
        if sup:
            tech.append("Support: " + ", ".join(_num(x, 2) for x in sup))
        if res:
            tech.append("Resistance: " + ", ".join(_num(x, 2) for x in res))
        tech += [f"Limitation: {x}" for x in d.limitations]

    valtxt = []
    if val:
        if "implausible" in val.label:
            valtxt.append(f"{val.label}: the model output (fair value {_num(val.fair_value, 2, ccy)}) is outside "
                          "the plausible range and is NOT used for targets or scenarios")
        else:
            valtxt.append(f"{val.label}; blended fair value {_num(val.fair_value, 2, ccy) or 'n/a'}")
        for mth in val.methods:
            if mth.applicable and mth.value_per_share is not None:
                valtxt.append(f"{mth.method}: {_num(mth.value_per_share, 2, ccy)}")
            elif mth.notes:
                valtxt.append(f"{mth.method}: not used ({mth.notes[0]})")
        valtxt.append(val.disclaimer)

    def scen(v, what):
        if v is None or not sa.price:
            return None
        return f"{_num(v, 2, ccy)} ({_pct(v / sa.price - 1)} vs current) — {what}"

    target = lv.get("target")
    # A holder's review level is measured from today's price; a new buyer's from the planned entry.
    review = (lv.get("holder_review") if sa.is_held and strategy == "long_term" else None) or lv.get("stop")
    if val is not None and "implausible" in val.label:
        val = None  # scenarios below then show as unavailable rather than built on a rejected model
    if strategy == "long_term":
        bull = scen(val.bull if val else None, "stronger growth and a lower discount rate than the base case")
        base = scen(val.fair_value if val else None, "blended model fair value on current assumptions")
        bear = scen(val.bear if val else None, "slower growth and a higher discount rate")
        upside = _pct(val.upside) if val and val.upside is not None else None
        downside = _pct(val.bear / sa.price - 1) if val and val.bear and sa.price else None
        timeframe = "Long-term: 3–5+ years, reviewed at least quarterly and after each results release"
    else:
        bull = scen(target * 1.05 if target else None, "breakout extends beyond the first resistance")
        base = scen(target, "move to the first resistance / 2.5R target")
        bear = scen(lv.get("stop"), "setup fails and the stop is hit")
        upside = _pct(lv.get("upside_pct"))
        downside = _pct(-lv["risk_pct"]) if lv.get("risk_pct") is not None else None
        timeframe = "Swing: days to a few weeks; exit on stop, target or time stop"

    invalid = []
    if strategy == "long_term":
        invalid += ["Revenue growth turns negative for two consecutive years",
                    "Operating margin falls materially below its 3-year average",
                    "Net debt / EBITDA rises above the sector comfort level or interest cover drops below 3x",
                    "Long-term score falls below 50 at medium or high confidence"]
        if review:
            invalid.append(f"Price closes below the review level {_num(review, 2, ccy)} (a review, not an automatic sell)")
    else:
        if lv.get("stop"):
            invalid.append(f"Daily close below the stop {_num(lv['stop'], 2, ccy)}")
        invalid += ["Breakout fails: price closes back inside the prior range on rising volume",
                    "Relative strength vs the benchmark turns negative",
                    "No progress toward the target within ~15 trading days (time stop)"]
        invalid += list(lv.get("exit_rules") or [])

    risks = list(sc.weaknesses[:6]) if sc else []
    if sa.fm:
        risks += [c for c in sa.fm.concerns[:4] if c not in risks]
    if sa.price_stale:
        risks.append("Price is stale; levels may already have been passed")
    if sa.sample_data:
        risks.insert(0, "SAMPLE DATA: this report is synthetic and must not be used for decisions")

    attractive = list(sc.evidence[:6]) if sc else []
    if val and val.upside is not None and val.upside > 0.15:
        attractive.append(f"model fair value implies {_pct(val.upside)} upside")
    could_fail = risks[:6] + ([f"valuation models are sensitive to assumptions ({val.label})"] if val else [])

    conf = sc.confidence if sc else None
    conf_txt = None
    if sc:
        conf_txt = (f"{conf} (data coverage {sc.coverage:.0%})" +
                    ("; " + "; ".join(sc.data_notes[:3]) if sc.data_notes else ""))
    score_txt = None
    if sc:
        parts = ", ".join(f"{k} {v['score']:.0f}" for k, v in sc.categories_dict().items()
                          if v["relevant"] and v["score"] is not None)
        score_txt = f"{sc.total:.0f}/100 — {sc.label} ({strategy.replace('_', '-')}). Categories: {parts}"
        if sc.weight_adjustments:
            score_txt += ". Weight changes: " + "; ".join(sc.weight_adjustments)

    alt = [x for x in [lv.get("note") and lv["note"][:1].upper() + lv["note"][1:], lv.get("alternative_entry")] if x]
    if lv.get("entry_status") and lv.get("entry_low"):
        alt.insert(0, f"Price is {lv['entry_status']}")
    alt += [f"Condition before entry: {c}" for c in (lv.get("conditions_before_entry") or [])]

    srcs = [f"{x['data']}: {x['source']}" + (f" ({x['reliability']})" if x.get("reliability") else "") +
            (f", as of {x['as_of'][:16]}" if x.get("as_of") else "") +
            (f", retrieved {x['retrieved_at'][:16]}" if x.get("retrieved_at") else "") for x in sa.sources]
    srcs.append(f"Research date: {sa.analysed_at[:16].replace('T', ' ')} UTC")

    bodies = [
        (overview + (f". {summary}" if summary else "")) or None,
        f"{sa.ticker}" + (f" — {ex.name} ({ex.code})" if ex else ""),
        price,
        _big(fm.get("market_cap"), ccy),
        f"{strategy.replace('_', '-')}; styles: {', '.join(sa.styles) or 'none identified'}",
        ("; ".join(attractive[:4]) + ". Main counterpoint: " + (could_fail[0] if could_fail else "none identified"))
        if attractive else None,
        fund, tech, valtxt, bull, base, bear, upside, downside,
        _num(lv.get("ideal_entry"), 2, ccy),
        f"{_num(lv.get('entry_low'), 2)} – {_num(lv.get('entry_high'), 2, ccy)}" if lv.get("entry_low") else None,
        alt,
        _num(target, 2, ccy),
        (f"{_num(review, 2, ccy)} ({lv.get('stop_kind') or 'stop-loss'})" if review else None),
        invalid,
        _num(lv.get("risk_reward"), 2) and f"{_num(lv.get('risk_reward'), 2)} : 1",
        timeframe,
        [f"{c['date']} {c['kind']}: {c['description']} [{c['verification']}, {c['source']}]" for c in cats] or
        "None recorded in the next 120 days (calendar may be incomplete)",
        risks, conf_txt, score_txt, srcs,
    ]
    sections = [{"n": i + 1, **sec(t, b)} for i, (t, b) in enumerate(zip(SECTIONS, bodies))]
    return {"ticker": sa.ticker, "name": sa.name, "strategy": strategy, "label": sc.label if sc else None,
            "score": sc.total if sc else None, "confidence": conf, "sections": sections,
            "attractive": attractive, "could_fail": could_fail, "sample_data": sa.sample_data,
            "price_stale": sa.price_stale, "analysed_at": sa.analysed_at,
            "disclaimer": "Research and decision support only. Not financial advice; nothing here is an order."}


def to_markdown(r: dict) -> str:
    out = [f"# {r['ticker']} — {r.get('name') or ''}".rstrip(" —"),
           f"**{r.get('label') or 'Unscored'}** · {r.get('strategy', '').replace('_', '-')} · "
           f"score {r['score']:.0f}/100 · confidence {r.get('confidence')}" if r.get("score") is not None else ""]
    if r.get("sample_data"):
        out.append("> **SAMPLE DATA — synthetic, not for decisions.**")
    if r.get("price_stale"):
        out.append("> **Price is not live; the last verified price is shown.**")
    out.append("## Why it could work\n" + "\n".join(f"- {x}" for x in r["attractive"]) if r["attractive"] else "")
    out.append("## Why it could fail\n" + "\n".join(f"- {x}" for x in r["could_fail"]) if r["could_fail"] else "")
    for sct in r["sections"]:
        b = sct["body"]
        body = "\n".join(f"- {x}" for x in b) if isinstance(b, list) else str(b)
        out.append(f"### {sct['n']}. {sct['title']}\n{body}")
    out.append(f"\n_{r['disclaimer']}_")
    return "\n\n".join(x for x in out if x)


def save_report(s: Session, sa: StockAnalysis, strategy: str | None = None) -> m.ResearchReport:
    r = build_report(s, sa, strategy)
    row = m.ResearchReport(ticker=sa.ticker, strategy=r["strategy"], report=r, markdown=to_markdown(r),
                           recommendation_id=sa.recommendation_ids.get(r["strategy"]))
    s.add(row)
    s.flush()
    return row
