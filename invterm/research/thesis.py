"""Thesis tracker: check a holding against the reasons you own it, after every refresh.

A thesis is a list of pillars (a measurable fact with a threshold) plus an optional review
level. Each check is stored (append-only) so you can see how the case has developed. The
tracker flags when the reasons weaken, not just when the price falls. It never sells anything.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.db import models as m
from invterm.db.session import get_setting, set_setting

OPS = {">=": lambda v, t: v >= t, "<=": lambda v, t: v <= t, ">": lambda v, t: v > t, "<": lambda v, t: v < t}
STATUS_ORDER = {"intact": 0, "watch": 1, "weakening": 2, "broken": 3, "no data": 1}

# metric key -> (label, unit). Values computed from reported statements (fractions shown as %).
METRICS = {
    "revenue_growth_yoy": ("Revenue growth vs a year earlier (latest quarter)", "%"),
    "gross_margin": ("Gross margin (latest quarter)", "%"),
    "operating_margin": ("Operating margin (latest quarter)", "%"),
    "free_cash_flow": ("Free cash flow (latest year)", "money"),
    "net_cash": ("Net cash: cash and short-term investments minus debt (latest)", "money"),
    "forward_pe": ("Forward P/E", "x"),
}

GROWTH_TEMPLATE = [
    {"key": "revenue_growth_yoy", "op": ">=", "threshold": 15.0, "why": "the growth story needs growth"},
    {"key": "gross_margin", "op": ">=", "threshold": 40.0, "why": "pricing power"},
    {"key": "operating_margin", "op": ">=", "threshold": 15.0, "why": "growth turning into profit"},
    {"key": "free_cash_flow", "op": ">", "threshold": 0.0, "why": "self-funding"},
]
# Starting point for Alphabet (edit freely on the Thesis Tracker page).
TEMPLATES = {
    "GOOGL": {
        "pillars": [
            {"key": "revenue_growth_yoy", "op": ">=", "threshold": 10.0, "why": "search and cloud still growing"},
            {"key": "gross_margin", "op": ">=", "threshold": 55.0, "why": "pricing power in advertising"},
            {"key": "operating_margin", "op": ">=", "threshold": 25.0, "why": "scale turning into profit"},
            {"key": "free_cash_flow", "op": ">", "threshold": 0.0, "why": "self-funding"},
            {"key": "net_cash", "op": ">", "threshold": 0.0, "why": "balance sheet strength"},
            {"key": "manual:cloud_growth", "label": "Cloud revenue growth y/y (from the earnings release)",
             "op": ">=", "threshold": 20.0, "value": None, "as_of": None, "why": "the core of the thesis"},
        ],
        "review_level": 200.0,
        "statement": "Long-term hold: Alphabet keeps leading in search and cloud; review the case if the price closes below ~$200.",
    }
}


def thesis_config(s: Session, ticker: str) -> dict:
    t = ticker.upper()
    cfg = get_setting(s, f"thesis:{t}", None)
    if cfg:
        return cfg
    base = TEMPLATES.get(t, {"pillars": GROWTH_TEMPLATE, "review_level": None, "statement": None})
    lvl = base.get("review_level")
    rule = s.scalars(select(m.AlertRule).where(m.AlertRule.ticker == t, m.AlertRule.kind == "price_below",
                                               m.AlertRule.active.is_(True))).first()
    if rule:
        lvl = float(rule.params.get("level")) if rule.params.get("level") is not None else lvl
    return {**base, "pillars": [dict(p) for p in base["pillars"]], "review_level": lvl, "template": True}


def save_thesis_config(s: Session, ticker: str, cfg: dict) -> None:
    for p in cfg.get("pillars", []):
        if p.get("op") not in OPS:
            raise ValueError(f"unknown comparison {p.get('op')!r}")
        if p.get("threshold") is None:
            raise ValueError(f"pillar {p.get('key')} needs a threshold")
    set_setting(s, f"thesis:{ticker.upper()}", {k: v for k, v in cfg.items() if k != "template"})


def set_manual_value(s: Session, ticker: str, key: str, value: float, as_of: date | None = None) -> None:
    cfg = thesis_config(s, ticker)
    for p in cfg["pillars"]:
        if p["key"] == key:
            p["value"] = float(value)
            p["as_of"] = (as_of or date.today()).isoformat()
            break
    else:
        raise KeyError(key)
    save_thesis_config(s, ticker, cfg)


def _quarterly_metric(f, key):
    """Compute from the latest reported quarter (and the same quarter a year earlier)."""
    rev = f.series("revenue", quarterly=True)
    if key == "revenue_growth_yoy":
        if len(rev) >= 5 and rev[4][1]:
            return (rev[0][1] / rev[4][1] - 1) * 100, rev[0][0], "reported quarterly revenue"
        a = f.series("revenue")
        if len(a) >= 2 and a[1][1]:
            return (a[0][1] / a[1][1] - 1) * 100, a[0][0], "reported annual revenue (quarters unavailable)"
        v = f.metrics.get("revenue_growth")
        return (v * 100 if v is not None else None), None, "provider ratio"
    if key in ("gross_margin", "operating_margin"):
        num = f.series("gross_profit" if key == "gross_margin" else "operating_income", quarterly=True)
        if num and rev and num[0][0] == rev[0][0] and rev[0][1]:
            return num[0][1] / rev[0][1] * 100, rev[0][0], "reported quarterly statements"
        num, rv = f.series("gross_profit" if key == "gross_margin" else "operating_income"), f.series("revenue")
        if num and rv and rv[0][1]:
            return num[0][1] / rv[0][1] * 100, rv[0][0], "reported annual statements"
        v = f.metrics.get(key)
        return (v * 100 if v is not None else None), None, "provider ratio"
    if key == "free_cash_flow":
        a = f.series("free_cash_flow")
        if a:
            return a[0][1], a[0][0], "reported cash-flow statement"
        ocf, capex = f.series("operating_cash_flow"), f.series("capex")
        if ocf and capex:
            return ocf[0][1] - abs(capex[0][1]), ocf[0][0], "operating cash flow minus capex"
        return None, None, "not reported"
    if key == "net_cash":
        c, d = f.series("cash"), f.series("total_debt")
        if c:
            return c[0][1] - (d[0][1] if d else 0.0), c[0][0], "reported balance sheet"
        return None, None, "not reported"
    if key == "forward_pe":
        return f.metrics.get("forward_pe"), None, "provider ratio"
    return None, None, "unknown metric"


def _pe_history(ds, f, ticker: str) -> list[dict]:
    eps = f.series("diluted_eps")
    if not eps:
        return []
    try:
        hist, _, _ = ds.get_history(ticker, start=date.fromisoformat(eps[-1][0]) - timedelta(days=10))
    except Exception:  # noqa: BLE001
        return []
    out = []
    for d, e in eps:
        if not e or e <= 0 or hist is None or hist.empty:
            continue
        px = hist["close"][hist.index <= str(d)]
        if len(px):
            out.append({"period_end": d, "eps": round(e, 4), "price": round(float(px.iloc[-1]), 2),
                        "pe": round(float(px.iloc[-1]) / e, 1)})
    return out


@dataclass
class ThesisResult:
    ticker: str
    status: str
    pillars: list[dict]
    price: float | None
    currency: str | None
    review_level: float | None
    distance_pct: float | None
    valuation: dict
    notes: list[str]
    next_earnings: date | None
    previous_status: str | None
    review_id: int | None = None


def check_thesis(s: Session, ds, ticker: str, record: bool = True) -> ThesisResult:
    t = ticker.upper()
    cfg = thesis_config(s, t)
    notes: list[str] = []
    q = ds.get_quote(t)
    price = q.price if q.ok else None
    if q.ok and q.stale:
        notes.append(f"price is not live: {q.label}")
    f, errs = ds.get_fundamentals(t)
    notes += [f"fundamentals: {e}" for e in errs[:2]]
    pillars = []
    for p in cfg["pillars"]:
        key = p["key"]
        if key.startswith("manual:"):
            val, as_of, src = p.get("value"), p.get("as_of"), "you entered it"
            label = p.get("label") or key
            if as_of and date.fromisoformat(as_of) < date.today() - timedelta(days=120):
                notes.append(f"'{label}' was last entered {as_of}: update it after the latest earnings")
        else:
            label = METRICS.get(key, (key, ""))[0]
            val, as_of, src = _quarterly_metric(f, key) if f else (None, None, "fundamentals unavailable")
        res = None if val is None else bool(OPS[p["op"]](float(val), float(p["threshold"])))
        pillars.append({"key": key, "label": label, "op": p["op"], "threshold": p["threshold"], "why": p.get("why"),
                        "value": None if val is None else round(float(val), 2), "as_of": as_of, "source": src,
                        "result": "pass" if res else ("fail" if res is False else "no data"),
                        "unit": METRICS.get(key, (None, "%"))[1] if not key.startswith("manual:") else "%"})
    lvl = cfg.get("review_level")
    dist = round((price / lvl - 1) * 100, 1) if (price and lvl) else None
    fails = sum(p["result"] == "fail" for p in pillars)
    known = sum(p["result"] != "no data" for p in pillars)
    if lvl and price is not None and price < lvl:
        status = "broken"
        notes.append(f"price {price:,.2f} is below your review level {lvl:,.2f}: time to re-check the case")
    elif known == 0:
        status = "no data"
    elif fails >= 2:
        status = "broken"
    elif fails == 1:
        status = "weakening"
    elif known < len(pillars):
        status = "watch"
    else:
        status = "intact"
    prev = s.scalars(select(m.ThesisReview).where(m.ThesisReview.ticker == t)
                     .order_by(m.ThesisReview.created_at.desc(), m.ThesisReview.id.desc())).first()
    if prev:
        before = {p["key"]: p["result"] for p in prev.pillars}
        flipped = [p["label"] for p in pillars if before.get(p["key"]) == "pass" and p["result"] == "fail"]
        if flipped:
            notes.append("newly failing since the last check: " + "; ".join(flipped))
    val = {"trailing_pe": f.metrics.get("trailing_pe") if f else None,
           "forward_pe": f.metrics.get("forward_pe") if f else None,
           "pe_history": _pe_history(ds, f, t) if f else []}
    if val["trailing_pe"] and val["pe_history"]:
        hist = [h["pe"] for h in val["pe_history"]]
        val["pe_vs_history"] = ("above" if val["trailing_pe"] > max(hist) else
                                "below" if val["trailing_pe"] < min(hist) else "within") + " its past fiscal-year P/E range"
    nxt = s.scalar(select(m.Catalyst.event_date).where(m.Catalyst.ticker == t, m.Catalyst.kind == "earnings",
                                                       m.Catalyst.event_date >= date.today())
                   .order_by(m.Catalyst.event_date))
    r = ThesisResult(t, status, pillars, price, q.currency, lvl, dist, val, notes, nxt, prev.status if prev else None)
    if record:
        row = m.ThesisReview(ticker=t, status=status, price=price, currency=q.currency, review_level=lvl,
                             pillars=pillars, valuation=val, notes=notes)
        s.add(row)
        s.flush()
        r.review_id = row.id
    return r


def thesis_history(s: Session, ticker: str, limit: int = 50) -> list[m.ThesisReview]:
    return list(s.scalars(select(m.ThesisReview).where(m.ThesisReview.ticker == ticker.upper())
                          .order_by(m.ThesisReview.created_at.desc(), m.ThesisReview.id.desc()).limit(limit)))


def run_thesis_checks(s: Session, ds) -> list[ThesisResult]:
    """Check every single-stock holding; raise an alert when a thesis gets worse."""
    from invterm.portfolio.service import active_holdings
    from invterm.providers.markets import is_fund

    out = []
    day = datetime.now(timezone.utc).date().isoformat()
    for h in active_holdings(s):
        if is_fund(h.name):
            continue
        r = check_thesis(s, ds, h.ticker)
        out.append(r)
        worse = r.previous_status is not None and STATUS_ORDER[r.status] > STATUS_ORDER.get(r.previous_status, 0)
        first_bad = r.previous_status is None and r.status in ("weakening", "broken")
        if worse or first_bad:
            key = f"{day}|thesis|{r.ticker}|{r.status}"
            if not s.scalar(select(m.AlertEvent.id).where(m.AlertEvent.dedupe_key == key)):
                s.add(m.AlertEvent(kind="thesis", ticker=r.ticker, severity="warning", dedupe_key=key,
                                   message=f"{r.ticker} thesis {r.status}"
                                           + (f" (was {r.previous_status})" if r.previous_status else "")
                                           + (": " + "; ".join(r.notes[:2]) if r.notes else "")))
    s.flush()
    return out
