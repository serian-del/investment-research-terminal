"""Weekly research pick: one fund or share idea each Saturday that would spread the portfolio beyond the US.

Research only. Nothing is bought, and nothing here is advice: it is one idea, with the numbers behind it and
the case against it, chosen by a scoring rule that is printed in full so it can be argued with.

Candidates are broad, low-cost, London-listed funds that hold no US shares (`data/pick_universe.csv`), plus
the best-rated non-US shares from the app's own screen, but only while no single share is already above your
own limit. Each is scored on how much it spreads the portfolio, the gap it fills, its recent trend against the
S&P 500, how steady it has been and what it costs. A pick is not repeated for several weeks.
"""
from __future__ import annotations

import csv
from datetime import date, datetime, timedelta, timezone
from importlib import resources

import numpy as np
import pandas as pd

from invterm.portfolio import performance as perf
from invterm.providers.base import ProviderError

BENCH = ("S&P 500", "CSP1.L")        # a London-listed S&P 500 tracker in pounds: same closing time as the funds
WEIGHTS = {"spread": 35, "trend": 25, "gap": 15, "steady": 15, "cost": 10}
PART_LABEL = {"spread": "Spreads you beyond the US", "trend": "Recent trend against the S&P 500",
              "gap": "Fills a gap you have", "steady": "Steadiness", "cost": "Low cost"}
HISTORY_DAYS = 1130                  # a little over three years
NO_REPEAT = 5                        # weeks before a pick can come round again
SOLD_WAIT = 90                       # days after you sell something before it can be suggested back to you
MAX_SHARES = 3                       # how many screened shares may join the fund list
TARGETS = (85.0, 80.0, 70.0)         # US weightings to show the cost of reaching

# What each area is, which look-through region it adds to, and the standing case against it.
AREAS: dict[str, dict] = {
    "World ex US": {
        "region": None, "holds": "large and mid-sized companies in every developed market except the US",
        "against": ["Every holding is priced in a foreign currency, so a stronger pound lowers its value.",
                    "It is heavier in banks and industrial companies and lighter in technology than the US market, "
                    "which is the main reason it has lagged when technology shares led."]},
    "Europe ex UK": {
        "region": "EU", "holds": "large and mid-sized companies across continental Europe",
        "against": ["Switzerland, Germany and France make up roughly half of it, so it leans on a few economies.",
                    "Euro and Swiss franc exposure: a stronger pound lowers its value.",
                    "European company profits have grown more slowly than American ones for most of the last decade."]},
    "Japan": {
        "region": "Japan", "holds": "large and mid-sized Japanese companies",
        "against": ["One country and one currency. A weak yen lowers its value in pounds even when Tokyo shares rise.",
                    "Many of its biggest companies are exporters, so it is sensitive to global trade and to the Bank "
                    "of Japan raising interest rates."]},
    "Emerging markets": {
        "region": "Emerging", "holds": "companies in emerging economies such as Taiwan, China and India",
        "against": ["Taiwan, China and India are well over half of it, and its largest holding is a chip maker, so "
                    "it is less of a break from technology than the name suggests.",
                    "Political, currency and governance risks are higher, and the swings are sharper.",
                    "It costs a little more than developed-market funds."]},
    "Asia Pacific ex Japan": {
        "region": "Other", "holds": "companies in South Korea, Australia, Hong Kong and Singapore",
        "against": ["South Korea and Australia are about four fifths of it, and the top ten holdings are nearly half.",
                    "Its largest holdings are memory-chip makers, so it tends to move with the chip cycle, the same "
                    "cycle that drives the big US chip makers."]},
    "UK large companies": {
        "region": "UK", "holds": "the 100 largest companies listed in London",
        "against": ["It is concentrated: the top ten are about half the fund, mostly banks, energy, mining and "
                    "pharmaceuticals, with almost no technology.",
                    "Most of these companies earn their money abroad, so it is less of a bet on the UK than it looks."]},
    "UK mid-sized companies": {
        "region": "UK", "holds": "the 250 companies below the FTSE 100, many of them UK-focused",
        "against": ["It depends far more on the UK economy and UK interest rates than the FTSE 100 does.",
                    "About a fifth of it is investment trusts rather than operating companies.",
                    "Mid-sized companies fall harder in a downturn."]},
}


def universe() -> list[dict]:
    with resources.files("invterm.data").joinpath("pick_universe.csv").open(encoding="utf-8") as f:
        return [{**r, "ticker": r["ticker"].upper(), "us_pct": float(r["us_pct"]), "ocf_pct": float(r["ocf_pct"]),
                 "kind": "fund"} for r in csv.DictReader(f)]


def share_candidates(s, held: set[str]) -> list[dict]:
    """The best-rated shares listed outside the US in the app's latest screen that you do not already hold."""
    from invterm.research.screener import load_screen

    df, _ = load_screen(s)
    if df is None or df.empty or "lt_label" not in df:
        return []
    df = df[(df["region"] != "US") & df["lt_label"].isin(["STRONG BUY", "BUY"]) & ~df["ticker"].isin(held)]
    if "sample_data" in df:
        df = df[~df["sample_data"].fillna(False).astype(bool)]
    out = []
    for r in df.sort_values("lt_score", ascending=False).head(MAX_SHARES).to_dict("records"):
        out.append({"ticker": str(r["ticker"]).upper(), "isin": None, "name": r.get("name") or r["ticker"],
                    "area": f"{r.get('region') or 'Non-US'} share", "us_pct": 0.0, "ocf_pct": None, "kind": "share",
                    "sector": r.get("sector"), "lt_label": r.get("lt_label"),
                    "lt_score": float(r["lt_score"]) if r.get("lt_score") == r.get("lt_score") and r.get("lt_score")
                    is not None else None,
                    "region_key": r.get("region")})
    return out


# --------------------------------------------------------------------------- the numbers
def _level(ds, ticker: str, start: date, base: str) -> pd.Series | None:
    """Dividend-adjusted price in the base currency, by day."""
    try:
        df, prov, _ = ds.get_history(ticker, start=start)
    except ProviderError:
        return None
    if df is None or not len(df):
        return None
    level = df["adj_close"].fillna(df["close"])
    out, _ = perf.to_base_series(ds, level, (prov.currency if prov else None) or base, base)
    if out is None:
        return None
    out = out.dropna()
    out.index = pd.to_datetime(out.index)
    return out if len(out) else None


def _ret(level: pd.Series | None, days: int, today: date) -> float | None:
    if level is None or not len(level):
        return None
    then = level[level.index <= pd.Timestamp(today - timedelta(days=days))]
    if not len(then) or not then.iloc[-1]:
        return None
    return float(level.iloc[-1] / then.iloc[-1] - 1) * 100


def _weekly(level: pd.Series) -> pd.Series:
    return level.resample("W-FRI").last().dropna().pct_change().dropna()


PERIODS = (("1 month", 30), ("3 months", 91), ("6 months", 182), ("1 year", 365), ("3 years", 1095))


def facts_for(level: pd.Series, bench: pd.Series | None, port: pd.Series | None, today: date) -> dict:
    """Returns over each period (with the benchmark's), swings, biggest fall, trend and how it moves with
    the portfolio. All in the base currency."""
    year = level[level.index >= pd.Timestamp(today - timedelta(days=365))]
    wk = _weekly(year) if len(year) > 10 else pd.Series(dtype=float)
    out = {"returns": {k: _ret(level, d, today) for k, d in PERIODS},
           "bench": {k: _ret(bench, d, today) for k, d in PERIODS},
           "price": float(level.iloc[-1]), "as_of": level.index[-1].date().isoformat(),
           "vol": float(wk.std() * np.sqrt(52) * 100) if len(wk) >= 20 else None,
           "max_fall": float((year / year.cummax() - 1).min() * 100) if len(year) > 10 else None,
           "from_high": float(level.iloc[-1] / year.max() - 1) * 100 if len(year) else None,
           "above_200d": bool(level.iloc[-1] > level.tail(200).mean()) if len(level) >= 200 else None, "corr": None}
    if port is not None and len(port) > 30 and len(wk) >= 20:
        both = pd.concat([wk, _weekly(port)], axis=1, join="inner").dropna()
        if len(both) >= 20:
            out["corr"] = float(both.corr().iloc[0, 1])
    return out


def _clip(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return float(min(max(x, lo), hi))


def score(c: dict, f: dict, area_pct: float) -> tuple[float, dict]:
    """A score out of 100 and its parts (each part out of its weight)."""
    corr = f["corr"] if f["corr"] is not None else 0.7
    spread = 0.6 * (1 - c["us_pct"] / 100) + 0.4 * (1 - _clip(corr))
    six, bsix = f["returns"]["6 months"], f["bench"]["6 months"]
    rel = (six - bsix) if six is not None and bsix is not None else 0.0
    trend = 0.5 * (1.0 if f["above_200d"] else 0.0 if f["above_200d"] is not None else 0.5) + 0.5 * _clip(0.5 + rel / 20)
    gap = 1 - _clip(area_pct / 15)
    steady = 1 - _clip(((f["vol"] if f["vol"] is not None else 20) - 10) / 20)
    cost = 0.5 if c["ocf_pct"] is None else 1 - _clip((c["ocf_pct"] - 0.05) / 0.30)
    parts = {k: round(v * WEIGHTS[k], 1) for k, v in (("spread", spread), ("trend", trend), ("gap", gap),
                                                      ("steady", steady), ("cost", cost))}
    return round(sum(parts.values()), 1), parts


def us_after(us_now: float, total: float, add: float, us_pct: float = 0.0) -> float:
    """Look-through US share of the whole portfolio after adding `add` pounds of something."""
    return (us_now / 100 * total + add * us_pct / 100) / (total + add) * 100 if total + add else 0.0


def to_reach(us_now: float, total: float, target: float, us_pct: float = 0.0) -> float | None:
    """Pounds of this that would bring the US share down to `target` per cent (None if it cannot)."""
    if us_now <= target or target <= us_pct:
        return None
    return (us_now - target) / (target - us_pct) * total


# --------------------------------------------------------------------------- choosing
def history(s) -> list[dict]:
    from invterm.db.session import get_setting

    return list(get_setting(s, "weekly_picks", []) or [])


def build_pick(s, ds, v, today: date | None = None, amount: float | None = None) -> dict:
    """Score every candidate and choose this week's. Returns a plain dict (it is stored and shown as is)."""
    from invterm.planning import isa
    from invterm.planning.whatif import us_weight
    from invterm.portfolio.analysis import portfolio_limits
    from invterm.providers.markets import is_fund
    from invterm.risk.portfolio_risk import exposures

    today = today or date.today()
    base = v.base_currency
    start = today - timedelta(days=HISTORY_DAYS)
    total = float(v.total_base or 0.0)
    h = v.holdings if v.holdings is not None else pd.DataFrame()
    held = set(h["ticker"]) if len(h) else set()
    us_now = us_weight(h, total)
    regions = (exposures(h, total, float(v.cash_base or 0.0)).get("region", {}) if total else {})
    limit = float(portfolio_limits(s).get("max_single_stock_pct", 15))
    stocks = h[[not is_fund(n) for n in h["name"]]] if len(h) else h
    top = None
    if len(stocks) and total:
        g = stocks.groupby("ticker")["value_base"].sum().sort_values(ascending=False)
        top = (str(g.index[0]), float(g.iloc[0]) / total * 100)
    notes = []
    cands = [c for c in universe() if c["ticker"] not in held]
    for c in universe():
        if c["ticker"] in held:
            notes.append(f"{c['ticker']} is left out because you already hold it.")
    if top and top[1] > limit:
        notes.append(f"Single shares are left out this week: {top[0]} is {top[1]:.0f}% of your portfolio, above your "
                     f"{limit:.0f}% limit for one share, so a broad fund fits better than another company.")
    else:
        cands += share_candidates(s, held)
    bench = _level(ds, BENCH[1], start, base)
    port = perf.current_holdings_backtest(v, ds, days=380) if total else None
    if port is not None and len(port):
        port.index = pd.to_datetime(port.index)
    rows = []
    for c in cands:
        level = _level(ds, c["ticker"], start, base)
        if level is None or len(level) < 200:
            notes.append(f"{c['ticker']}: not enough price history, so it was not scored.")
            continue
        f = facts_for(level, bench, port, today)
        key = AREAS.get(c["area"], {}).get("region", c.get("region_key"))
        area_pct = float(regions.get(key, 0.0)) if key else max(100.0 - us_now, 0.0) / 3
        sc, parts = score(c, f, area_pct)
        year = level[level.index >= pd.Timestamp(today - timedelta(days=365))].resample("W-FRI").last().dropna()
        rows.append({**c, "score": sc, "parts": parts, "facts": f, "area_pct": area_pct,
                     "line": [[d.date().isoformat(), float(x)] for d, x in year.items()]})
    if not rows:
        return {"ok": False, "date": today.isoformat(), "notes": notes + ["No candidate could be priced this week."]}
    rows.sort(key=lambda r: -r["score"])
    past = [p["ticker"] for p in history(s) if p.get("date") != today.isoformat()]
    recent = past[-min(NO_REPEAT, max(len(rows) - 1, 0)):] if past else []
    sold = {r["ticker"]: _sold_before(s, r["ticker"]) for r in rows}
    just_sold = {t for t, d in sold.items() if d and (today - date.fromisoformat(d)).days <= SOLD_WAIT}
    fresh = [r for r in rows if r["ticker"] not in recent and r["ticker"] not in just_sold] \
        or [r for r in rows if r["ticker"] not in just_sold] or rows
    pick = fresh[0]
    for r in rows:
        if r["score"] <= pick["score"] or r["ticker"] == pick["ticker"]:
            continue
        if r["ticker"] in just_sold:
            notes.append(f"{r['ticker']} ({r['area']}) scored highest at {r['score']:.0f}, but you sold it on "
                         f"{date.fromisoformat(sold[r['ticker']]):%-d %B %Y}. It is not suggested back to you for "
                         f"{SOLD_WAIT} days after a sale.")
        else:
            notes.append(f"{r['ticker']} scored higher ({r['score']:.0f}) but was picked in the last {NO_REPEAT} "
                         "weeks, so the next best is shown.")
    st = isa.isa_status(s, today)
    monthly, _ = isa.plan_settings(s)
    if amount:
        basis = "the amount you entered"
    elif monthly:
        amount, basis = monthly, "your monthly ISA plan"
    elif isa.monthly_pace(st, today):
        amount, basis = isa.monthly_pace(st, today), "what you have averaged a month so far"
    else:
        amount, basis = 100.0, "an example amount"
    effect = {"us_now": us_now, "total": total, "amount": float(amount), "basis": basis,
              "us_after": us_after(us_now, total, float(amount), pick["us_pct"]),
              "per_100": us_now - us_after(us_now, total, 100.0, pick["us_pct"]),
              "to_reach": {f"{t:.0f}": to_reach(us_now, total, t, pick["us_pct"]) for t in TARGETS},
              "top": list(top) if top else None, "limit": limit,
              "top_after": top[1] * total / (total + float(amount)) if top and total else None,
              "isa_left": st.remaining}
    lines = {"S&P 500": [], "Your holdings": []}
    since = pd.Timestamp(today - timedelta(days=365))
    for name, sr in (("S&P 500", bench), ("Your holdings", port)):
        if sr is not None and len(sr):
            wk = sr[sr.index >= since].resample("W-FRI").last().dropna()
            lines[name] = [[d.date().isoformat(), float(x)] for d, x in wk.items()]
    out = {"ok": True, "date": today.isoformat(), "pick": pick, "effect": effect, "lines": lines,
           "rank": [r["ticker"] for r in rows].index(pick["ticker"]) + 1,
           "table": [{k: r[k] for k in ("ticker", "name", "area", "kind", "score", "parts", "ocf_pct")}
                     | {"6m": r["facts"]["returns"]["6 months"], "1y": r["facts"]["returns"]["1 year"],
                        "corr": r["facts"]["corr"], "vol": r["facts"]["vol"]} for r in rows],
           "notes": notes, "sold": _sold_before(s, pick["ticker"]), "factsheet": _factsheet(pick),
           "earlier": _earlier(s, ds, bench, base, today)}
    out["why"], out["against"] = _why(out), _against(out)
    return out


def _sold_before(s, ticker: str) -> str | None:
    """The day you last sold this, if you have held it before."""
    from sqlalchemy import select

    from invterm.db import models as m

    last = s.scalars(select(m.Transaction).where(m.Transaction.ticker == ticker, m.Transaction.type == "SELL")
                     .order_by(m.Transaction.ts.desc())).first()
    return last.ts.date().isoformat() if last else None


def _factsheet(c: dict) -> dict:
    """Live fund facts from justETF where they can be read (cost, size, countries, sectors). Best effort."""
    from invterm.config import get_settings

    if c["kind"] != "fund" or get_settings().offline:
        return {}
    try:
        from invterm.providers.extra_sources import factsheet

        f = factsheet(c["ticker"])
    except Exception:  # noqa: BLE001 - the bundled figures are used instead and the note says so
        return {}
    b = f.get("basics") or {}

    def top(df, col):
        return [[str(r[col]), float(r["weight %"])] for _, r in df.head(5).iterrows() if r["weight %"] == r["weight %"]]

    return {"ter": b.get("Total expense ratio"), "size": b.get("Fund size"), "policy": b.get("Distribution policy"),
            "replication": b.get("Replication"), "index": b.get("Index"), "count": f.get("holdings_count"),
            "top10": f.get("top10_weight"), "countries": top(f["countries"], "country"),
            "sectors": top(f["sectors"], "sector"), "url": f.get("url"), "issuer_url": f.get("issuer_url"),
            "as_of": f.get("as_of")}


def _earlier(s, ds, bench: pd.Series | None, base: str, today: date) -> list[dict]:
    """How each earlier pick has done since, next to the S&P 500 over the same days."""
    out = []
    for p in history(s)[-12:]:
        if p.get("date") == today.isoformat() or not p.get("price"):
            continue
        d = date.fromisoformat(p["date"])
        level = _level(ds, p["ticker"], d - timedelta(days=10), base)
        now = float(level.iloc[-1]) if level is not None else None
        b0 = bench[bench.index <= pd.Timestamp(d)] if bench is not None else []
        out.append({"date": p["date"], "ticker": p["ticker"], "name": p.get("name"),
                    "since %": (now / p["price"] - 1) * 100 if now else None,
                    "S&P 500 %": float(bench.iloc[-1] / b0.iloc[-1] - 1) * 100 if len(b0) else None})
    return out


def _pp(x: float | None) -> str:
    return "n/a" if x is None else f"{x:+.1f}%"


def _why(p: dict) -> list[str]:
    c, f, e = p["pick"], p["pick"]["facts"], p["effect"]
    area = AREAS.get(c["area"], {})
    out = []
    if c["kind"] == "fund":
        out.append(f"It holds {area.get('holds', 'companies outside the US')}. It has no US shares at all, comes "
                   f"as one London-listed fund priced in pounds, and costs {c['ocf_pct']:.2f}% a year.")
    else:
        out.append(f"It is a {c['area'].lower()} that the app's own long-term analysis rates "
                   f"{c.get('lt_label') or 'well'}" + (f" ({c['lt_score']:.0f} out of 100)." if c.get("lt_score") else "."))
    out.append(f"{e['us_now']:.0f}% of your portfolio is in US companies once you look inside your funds. Every £100 "
               f"of new money put into this lowers that by about {e['per_100']:.1f} points.")
    if c["area_pct"] < 5:
        out.append(f"You have very little there now: about {c['area_pct']:.1f}% of your portfolio.")
    if f["corr"] is not None:
        how = "moves quite independently of" if f["corr"] < 0.5 else "moves partly with" if f["corr"] < 0.75 \
            else "moves closely with"
        out.append(f"Over the last year it {how} your current holdings (correlation {f['corr']:.2f}, where 1.00 means "
                   "in step), which is what makes a portfolio steadier.")
    six, bsix = f["returns"]["6 months"], f["bench"]["6 months"]
    if six is not None and bsix is not None:
        lead = "ahead of" if six > bsix else "behind"
        out.append(f"In pounds it has returned {_pp(six)} over six months, {lead} the S&P 500's {_pp(bsix)}"
                   + (", and it is above its 200-day average." if f["above_200d"] else
                      ", but it is below its 200-day average." if f["above_200d"] is not None else "."))
    return out


def _against(p: dict) -> list[str]:
    c, f = p["pick"], p["pick"]["facts"]
    out = []
    three, b3 = f["returns"]["3 years"], f["bench"]["3 years"]
    year, b1 = f["returns"]["1 year"], f["bench"]["1 year"]
    if three is not None and b3 is not None and three < b3:
        out.append(f"Spreading away from the US has cost money lately: over three years this returned {_pp(three)} "
                   f"against {_pp(b3)} for the S&P 500. Nothing says that gap must close.")
    elif year is not None and b1 is not None and year < b1:
        out.append(f"Over the last year it returned {_pp(year)} against {_pp(b1)} for the S&P 500.")
    elif year is not None and b1 is not None:
        out.append(f"It has just had a strong run ({_pp(year)} in a year against {_pp(b1)} for the S&P 500). Buying "
                   "after a run can mean buying near a high.")
    if f["max_fall"] is not None:
        out.append(f"It fell {abs(f['max_fall']):.0f}% from a high at its worst point in the last year, and its "
                   f"swings run at about {f['vol']:.0f}% a year." if f["vol"] is not None else
                   f"It fell {abs(f['max_fall']):.0f}% from a high at its worst point in the last year.")
    out += AREAS.get(c["area"], {}).get("against", [])
    if c["kind"] == "share":
        out.append("It is a single company. One bad result can undo the benefit of spreading, which a fund avoids.")
    if p.get("sold"):
        out.append(f"You held this before and sold it on {date.fromisoformat(p['sold']):%-d %B %Y}. If the reason "
                   "you sold still holds, that outweighs this score.")
    out.append("Whether it can be bought in your Revolut ISA has not been checked: look it up in the app first.")
    return out


# --------------------------------------------------------------------------- writing it up
def headline(p: dict) -> str:
    if not p.get("ok"):
        return "No research pick this week: no candidate could be priced."
    c = p["pick"]
    return f"This week's research idea: {c['name']} ({c['ticker'].split('.')[0]}), {c['area']}."


def short_text(p: dict) -> str:
    """For a phone alert: the idea and nothing about your money."""
    if not p.get("ok"):
        return headline(p)
    f = p["pick"]["facts"]
    return (f"{headline(p)} Six months {_pp(f['returns']['6 months'])} against {_pp(f['bench']['6 months'])} for the "
            "S&P 500. Research only, nothing is bought. The full note is in the terminal under Weekly Pick.")


def markdown(p: dict) -> str:
    d = date.fromisoformat(p["date"])
    L = [f"# Weekly research pick · {d:%A %-d %B %Y}", ""]
    if not p.get("ok"):
        return "\n".join(L + ["No candidate could be priced this week."] + [f"- {n}" for n in p.get("notes", [])])
    c, f, e, fs = p["pick"], p["pick"]["facts"], p["effect"], p.get("factsheet") or {}
    L += [f"**{c['name']} ({c['ticker']})** · {c['kind']} · {c['area']} · score {c['score']:.0f} out of 100", "",
          "_Research only. Nothing is bought or sold, and this is one idea to weigh, not advice._", "",
          "## Why this one, this week", ""] + [f"- {x}" for x in p["why"]]
    L += ["", "## What it would do to your portfolio", "",
          f"- US weighting now: {e['us_now']:.1f}% (looking inside your funds).",
          f"- Adding £{e['amount']:,.0f} ({e['basis']}) would take it to {e['us_after']:.1f}%."]
    for t, x in e["to_reach"].items():
        if x:
            L.append(f"- Getting to {t}% would take about £{x:,.0f} of new money into this.")
    if e.get("top") and e.get("top_after") is not None:
        L.append(f"- Your largest single share, {e['top'][0]}, would go from {e['top'][1]:.1f}% to "
                 f"{e['top_after']:.1f}% of the portfolio (your limit is {e['limit']:.0f}%).")
    L.append(f"- ISA allowance left this tax year: £{e['isa_left']:,.0f}.")
    if c["kind"] == "fund":
        cost = fs.get("ter") or "{:.2f}% a year".format(c["ocf_pct"])
        L += ["", "## The fund", "", "| | |", "|---|---|", f"| Yearly cost | {cost} |"]
        for label, key in (("Size", "size"), ("Tracks", "index"), ("Holdings", "count"), ("Top ten holdings", "top10"),
                           ("Income", "policy"), ("How it tracks", "replication")):
            if fs.get(key):
                L.append(f"| {label} | {fs[key]} |")
        for label, key in (("Biggest countries", "countries"), ("Biggest sectors", "sectors")):
            if fs.get(key):
                L.append(f"| {label} | " + ", ".join(f"{n} {w:.0f}%" for n, w in fs[key]) + " |")
        L.append(f"| ISIN | {c.get('isin') or 'n/a'} |")
        if fs.get("url"):
            L.append(f"| Factsheet | {fs['url']} |")
        if not fs:
            L += ["", f"_Live factsheet not reachable: cost is from the bundled list ({c.get('source')}, {c.get('as_of')})._"]
    L += ["", "## How it has done, in pounds", "", f"| Period | This | {BENCH[0]} | Difference |", "|---|---|---|---|"]
    for k, _ in PERIODS:
        a, b = f["returns"][k], f["bench"][k]
        diff = "n/a" if a is None or b is None else f"{a - b:+.1f} pts"
        L.append(f"| {k} | {_pp(a)} | {_pp(b)} | {diff} |")
    L += ["", "## The case against", ""] + [f"- {x}" for x in p["against"]]
    L += ["", "## How it was chosen", "",
          "Each candidate gets points for: " + "; ".join(f"{PART_LABEL[k]} (up to {w})" for k, w in WEIGHTS.items())
          + f". The top score wins, unless it was picked in the last {NO_REPEAT} weeks.", "",
          "| Candidate | Area | Score | " + " | ".join(PART_LABEL[k] for k in WEIGHTS) + " |",
          "|---|---|---|" + "---|" * len(WEIGHTS)]
    for r in p["table"]:
        mark = " **(this week)**" if r["ticker"] == c["ticker"] else ""
        L.append(f"| {r['ticker']}{mark} | {r['area']} | {r['score']:.0f} | "
                 + " | ".join(f"{r['parts'][k]:.0f}" for k in WEIGHTS) + " |")
    if p.get("earlier"):
        L += ["", "## Earlier picks", "", "| Picked | Idea | Since then | S&P 500 since |", "|---|---|---|---|"]
        L += [f"| {x['date']} | {x['ticker']} | {_pp(x['since %'])} | {_pp(x['S&P 500 %'])} |" for x in p["earlier"]]
    if p.get("notes"):
        L += ["", "## Notes", ""] + [f"- {n}" for n in p["notes"]]
    L += ["", f"Prices to {f['as_of']}, in pounds, dividends included. Past returns do not predict future ones."]
    return "\n".join(L)


def latest(s) -> dict | None:
    from invterm.db.session import get_setting

    return get_setting(s, "weekly_pick_latest", None)


def write_pick(s, ds, valuation=None, today: date | None = None, send_notification: bool = True) -> dict:
    """Build this week's pick, save the note and the record, and send the short alert."""
    from invterm.config import get_settings
    from invterm.db.session import set_setting
    from invterm.portfolio.valuation import value_portfolio

    today = today or date.today()
    v = valuation if valuation is not None else value_portfolio(s, ds)
    p = build_pick(s, ds, v, today)
    d = get_settings().reports_dir / "weekly_pick"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{today:%Y-%m-%d}_pick.md"
    md = markdown(p)
    path.write_text(md, encoding="utf-8")
    p["path"], p["made_at"] = str(path), datetime.now(timezone.utc).isoformat()
    set_setting(s, "weekly_pick_latest", p)
    if p.get("ok"):
        c = p["pick"]
        past = [x for x in history(s) if x.get("date") != today.isoformat()]
        set_setting(s, "weekly_picks", (past + [{"date": today.isoformat(), "ticker": c["ticker"], "name": c["name"],
                                                 "area": c["area"], "score": c["score"],
                                                 "price": c["facts"]["price"]}])[-60:])
    sent = {}
    if send_notification:
        from invterm.alerts.notify import Message, send

        sent = send(Message("Weekly research pick", short_text(p), md), s=s)
    return {"pick": p, "path": str(path), "summary": headline(p), "sent": sent, "markdown": md}
