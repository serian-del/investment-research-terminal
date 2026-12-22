"""Daily, weekly and monthly reports as Markdown, built from what is stored.

Every report states its data sources and freshness. Actual and hypothetical
results appear in separate sections.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.db import models as m
from invterm.portfolio import performance as perf
from invterm.portfolio.valuation import value_portfolio
from invterm.providers.base import ProviderError
from invterm.research.news import catalysts_frame, news_frame
from invterm.research.screener import latest_screen_table, load_screen
from invterm.research.watchlists import watchlist_table
from invterm.trades.service import trade_stats, trades_frame

DISCLAIMER = ("_Research and decision support only. Nothing in this report is an order, and nothing was traded. "
              "Labels are research classifications, not instructions._")


def _md_table(df: pd.DataFrame, floatfmt: str = ".2f", max_rows: int = 25) -> str:
    if df is None or df.empty:
        return "_none_"
    d = df.head(max_rows).copy()
    for c in d.columns:
        if pd.api.types.is_float_dtype(d[c]):
            d[c] = d[c].map(lambda x: "—" if x != x or x is None else format(x, floatfmt))
    d = d.fillna("—").astype(str)
    head = "| " + " | ".join(map(str, d.columns)) + " |"
    sep = "|" + "---|" * len(d.columns)
    rows = ["| " + " | ".join(v.replace("|", "/") for v in r) + " |" for r in d.values.tolist()]
    return "\n".join([head, sep, *rows])


def _header(title: str, s: Session, ds) -> list[str]:
    now = datetime.now(timezone.utc)
    lines = [f"# {title}", f"Generated {now:%Y-%m-%d %H:%M} UTC."]
    if getattr(ds, "using_sample_data", False):
        lines.append("> **SAMPLE DATA MODE: figures are synthetic and must not be used for decisions.**")
    return lines


def _portfolio_block(s, ds) -> tuple[list[str], object]:
    v = value_portfolio(s, ds)
    out = ["## Portfolio"]
    if not len(v.holdings):
        return out + ["_No holdings recorded._"], v
    out.append(f"Total **£{v.total_base:,.2f}** · invested £{v.invested_base:,.2f} · cash £{v.cash_base:,.2f} "
               f"({v.cash_base / v.total_base:.1%}) · unrealised P/L "
               f"{'£{:,.2f}'.format(v.unrealised_pl_base) if v.unrealised_pl_base is not None else '—'} · today "
               f"{'£{:,.2f}'.format(v.day_change_base) if v.day_change_base is not None else '—'}")
    h = v.holdings[["account", "ticker", "shares", "price", "currency", "return_pct", "value_base", "allocation_pct"]]
    out.append(_md_table(h.rename(columns={"value_base": "value £", "allocation_pct": "alloc %",
                                           "return_pct": "return %"})))
    for i in v.issues:
        out.append(f"- ⚠️ {i}")
    return out, v


def _holding_changes(s: Session, since: datetime) -> pd.DataFrame:
    rows = list(s.scalars(select(m.Recommendation).where(m.Recommendation.portfolio_action.is_not(None))
                          .order_by(m.Recommendation.created_at.desc())))
    latest, prev = {}, {}
    for r in rows:
        if r.ticker not in latest:
            latest[r.ticker] = r
        elif r.ticker not in prev and r.created_at.replace(tzinfo=r.created_at.tzinfo or timezone.utc) < since:
            prev[r.ticker] = r
    recs = []
    for t, r in latest.items():
        p = prev.get(t)
        recs.append({"ticker": t, "action": r.portfolio_action, "label": r.label, "score": r.score,
                     "previous action": p.portfolio_action if p else "—",
                     "score change": (r.score - p.score) if p and r.score is not None and p.score is not None else None,
                     "flags": "; ".join((r.detail or {}).get("flags", [])[:2])})
    return pd.DataFrame(recs)


def _label_changes(s: Session, since: datetime) -> pd.DataFrame:
    out = []
    q = select(m.Recommendation).where(m.Recommendation.portfolio_action.is_(None)).order_by(m.Recommendation.created_at)
    by = {}
    for r in s.scalars(q):
        by.setdefault((r.ticker, r.strategy), []).append(r)
    for (t, strat), rs in by.items():
        before = [r for r in rs if _aware(r.created_at) < since]
        after = [r for r in rs if _aware(r.created_at) >= since]
        if before and after and before[-1].label != after[-1].label:
            out.append({"ticker": t, "strategy": strat, "from": before[-1].label, "to": after[-1].label,
                        "score": f"{before[-1].score:.0f} → {after[-1].score:.0f}"})
    return pd.DataFrame(out)


def _aware(dt):
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _new_opportunities(s: Session, since: datetime) -> pd.DataFrame:
    t = latest_screen_table(s)
    if t.empty:
        return t
    t = t[pd.to_datetime(t["as_of"], utc=True) >= pd.Timestamp(since)]
    rows = []
    for _, r in t.iterrows():
        if r.get("held"):
            continue
        for pre, name in (("lt", "long-term"), ("swing", "swing")):
            if r.get(f"{pre}_label") in ("BUY", "STRONG BUY"):
                rows.append({"ticker": r["ticker"], "strategy": name, "score": r.get(f"{pre}_score"),
                             "label": r.get(f"{pre}_label"), "confidence": r.get(f"{pre}_confidence"),
                             "entry": f"{r.get(f'{pre}_entry_low') or 0:,.2f}–{r.get(f'{pre}_entry_high') or 0:,.2f}",
                             "target": r.get(f"{pre}_target"), "R/R": r.get(f"{pre}_rr")})
    return pd.DataFrame(rows).sort_values("score", ascending=False) if rows else pd.DataFrame()


def _near_entry(s: Session) -> pd.DataFrame:
    frames = []
    for wl in s.scalars(select(m.Watchlist)):
        df = watchlist_table(s, wl)
        if len(df):
            frames.append(df[df["near_entry"]].assign(watchlist=wl.name))
    if not frames:
        return pd.DataFrame()
    d = pd.concat(frames)
    return d[["watchlist", "ticker", "price", "price_basis", "entry_low", "entry_high", "latest_label"]] if len(d) else d


def _alerts_block(s: Session, since: datetime) -> list[str]:
    rows = list(s.scalars(select(m.AlertEvent).where(m.AlertEvent.created_at >= since)
                          .order_by(m.AlertEvent.created_at.desc())))
    out = ["## Alerts"]
    if not rows:
        return out + ["_No alerts._"]
    icon = {"critical": "🛑", "warning": "⚠️", "info": "ℹ️"}
    return out + [f"- {icon.get(a.severity, '')} {a.message}" for a in rows[:40]]


def _trades_block(s: Session, since: date | None = None) -> list[str]:
    out = []
    for kind in ("actual", "hypothetical"):
        df = trades_frame(s, kind)
        if since is not None and len(df):
            df = df[(df["status"] == "OPEN") | (pd.to_datetime(df["exit_date"]).dt.date >= since)]
        st = trade_stats(df, kind)
        out.append(f"### {kind.title()} trades")
        out.append(f"Closed {st.n_closed} · open {st.n_open} · win rate {st.win_rate if st.win_rate is not None else '—'}% · "
                   f"profit factor {st.profit_factor if st.profit_factor is not None else '—'} · avg hold "
                   f"{st.avg_hold_days if st.avg_hold_days is not None else '—'} d · total return "
                   f"{st.total_return_pct if st.total_return_pct is not None else '—'}%")
        if st.stops_loosened:
            out.append(f"- ⚠️ stops moved further away {st.stops_loosened} time(s)")
        if st.by_strategy is not None and len(st.by_strategy):
            out.append(_md_table(st.by_strategy.reset_index()))
        out += [f"- {n}" for n in st.notes]
    return out


def recommendation_outcomes(s: Session, ds, min_age_days: int = 20) -> pd.DataFrame:
    """How past research labels have done since they were made (from stored prices)."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=min_age_days)
    rows = []
    last_close: dict[str, float | None] = {}
    for r in s.scalars(select(m.Recommendation).where(m.Recommendation.portfolio_action.is_(None),
                                                      m.Recommendation.created_at <= cutoff)):
        if r.price_at_rec is None:
            continue
        if r.ticker not in last_close:
            try:
                df, _, _ = ds.get_history(r.ticker, start=date.today() - timedelta(days=10), refresh=False)
                last_close[r.ticker] = float(df["close"].iloc[-1]) if len(df) else None
            except ProviderError:
                last_close[r.ticker] = None
        px = last_close[r.ticker]
        if px is None:
            continue
        rows.append({"label": r.label, "strategy": r.strategy, "return": px / r.price_at_rec - 1,
                     "hit_target": bool(r.target and px >= r.target), "hit_stop": bool(r.stop and px <= r.stop)})
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    g = df.groupby(["strategy", "label"])
    return pd.DataFrame({"n": g.size(), "avg return %": g["return"].mean() * 100,
                         "share positive %": g["return"].apply(lambda x: (x > 0).mean() * 100),
                         "at target %": g["hit_target"].mean() * 100}).round(1).reset_index()


# ----------------------------------------------------------------------------- reports
def daily_report(s: Session, ds, review=None, new_alerts=None) -> str:
    since = datetime.now(timezone.utc) - timedelta(days=1)
    L = _header("Daily report", s, ds)
    pb, v = _portfolio_block(s, ds)
    L += pb
    L.append("## Changes in existing holdings")
    L.append(_md_table(_holding_changes(s, since)))
    df, meta = load_screen(s)
    L.append("## Global market scan")
    if meta.get("run_at"):
        L.append(f"Last scan {meta['run_at'][:16]} UTC: {len(df)} stocks passed filters, "
                 f"{len(meta.get('excluded', []))} excluded, {len(meta.get('errors', []))} errors.")
    else:
        L.append("_No scan stored._")
    L.append("## New investment opportunities")
    opp = _new_opportunities(s, since)
    L.append(_md_table(opp.head(10)) if len(opp) else "_Nothing new meets the buy criteria. Cash is a valid position._")
    L.append("## Stocks approaching entry ranges")
    L.append(_md_table(_near_entry(s)))
    L.append("## Important news (48h, holdings and watchlists)")
    tickers = list(v.holdings["ticker"]) if len(v.holdings) else None
    nf = news_frame(s, tickers, 2)
    imp = nf[nf["important"]] if len(nf) else nf
    L += [f"- [{r['title']}]({r['url']}) · {r['ticker']} · {r['publisher'] or r['source']} · _{r['verification']}_"
          for _, r in imp.head(15).iterrows()] or ["_none_"]
    L.append("## Upcoming catalysts (14 days)")
    L.append(_md_table(catalysts_frame(s, None, 14)[["date", "ticker", "kind", "description", "verification"]]
                       if len(catalysts_frame(s, None, 14)) else pd.DataFrame()))
    L += _alerts_block(s, since)
    L.append(DISCLAIMER)
    return "\n\n".join(L)


def weekly_report(s: Session, ds) -> str:
    since = datetime.now(timezone.utc) - timedelta(days=7)
    L = _header("Weekly report", s, ds)
    pb, v = _portfolio_block(s, ds)
    L += pb
    snaps = perf.snapshot_series(s)
    L.append("## Portfolio performance (week)")
    if len(snaps) >= 2:
        wk = snaps[pd.to_datetime(snaps.index) >= pd.Timestamp(date.today() - timedelta(days=7))]
        base = snaps[pd.to_datetime(snaps.index) < pd.Timestamp(date.today() - timedelta(days=7))]
        start = base["total"].iloc[-1] if len(base) else snaps["total"].iloc[0]
        end = snaps["total"].iloc[-1]
        twr, _ = perf.holdings_based_returns(s)
        cutoff = date.today() - timedelta(days=7)
        if len(twr):
            before = twr[[d <= cutoff for d in twr.index]]
            ret = (1 + twr.iloc[-1]) / (1 + (before.iloc[-1] if len(before) else 0.0)) - 1
            L.append(f"Value £{start:,.2f} → £{end:,.2f}. Investment return for the week {ret:+.2%} "
                     "(time-weighted: money paid in or taken out is not counted as a gain or loss).")
        else:
            L.append(f"Value £{start:,.2f} → £{end:,.2f}.")
    else:
        L.append("_Fewer than two snapshots; performance starts accumulating from the first daily run._")
    L.append("## Benchmark comparison")
    cmp = perf.benchmark_comparison(s, ds, v) if v.total_base else pd.DataFrame()
    L.append(_md_table((cmp * 100).round(2).reset_index().rename(columns={"index": "series"}) if len(cmp) else cmp))
    L.append("## Watchlist changes")
    rows = []
    for wl in s.scalars(select(m.Watchlist)):
        df = watchlist_table(s, wl)
        if len(df):
            ch = df[df["thesis_change"] != "no material change"]
            rows += [{"watchlist": wl.name, "ticker": r["ticker"], "change": r["thesis_change"]} for _, r in ch.iterrows()]
    L.append(_md_table(pd.DataFrame(rows)))
    L.append("## New opportunities this week")
    L.append(_md_table(_new_opportunities(s, since).head(15)))
    L.append("## Changes in recommendations")
    L.append(_md_table(_label_changes(s, since)))
    L.append("## Trade performance (this week)")
    L += _trades_block(s, date.today() - timedelta(days=7))
    L += _alerts_block(s, since)
    L.append(DISCLAIMER)
    return "\n\n".join(L)


def monthly_report(s: Session, ds, review=None) -> str:
    from invterm.portfolio.analysis import portfolio_limits
    from invterm.risk.portfolio_risk import analyse_portfolio

    L = _header("Monthly strategy review", s, ds)
    pb, v = _portfolio_block(s, ds)
    L += pb
    L.append("## Allocation review")
    risk = analyse_portfolio(v, ds, portfolio_limits(s)) if v.total_base else None
    if risk and risk.exposures:
        for dim in ("account", "region", "sector", "currency", "category"):
            ex = risk.exposures.get(dim)
            if ex:
                L.append(f"**{dim.title()}:** " + ", ".join(f"{k} {val:.1f}%" for k, val in ex.items()))
        L.append(f"**Cash:** {risk.exposures['cash']['Cash']:.1f}%")
    L.append("## Risk analysis")
    if risk:
        L.append(f"Volatility {risk.volatility_annual:.1%} · 1-day VaR95 £{risk.var_95_1d or 0:,.0f} · max drawdown 1y "
                 f"{risk.max_drawdown_1y:.1%} · beta {risk.beta if risk.beta is not None else '—'}"
                 if risk.volatility_annual is not None else "_not enough history_")
        L += [f"- ⚠️ {c['message']}" for c in risk.concentration] + [f"- {n}" for n in risk.notes]
    if v.total_base:
        from invterm.portfolio import report_card as rc

        L.append("## Report card: you against the S&P 500 and the FTSE All-World")
        try:
            card = rc.build_report_card(s, ds, v)
            L += [rc.summary_line(card.last_complete() or card.latest), "", rc.markdown(card)]
        except Exception as exc:  # noqa: BLE001 - the rest of the report is still written
            L.append(f"_Report card unavailable: {type(exc).__name__}: {str(exc)[:120]}_")
    L.append("## Long-term performance")
    cmp = perf.benchmark_comparison(s, ds, v) if v.total_base else pd.DataFrame()
    L.append(_md_table((cmp * 100).round(2).reset_index().rename(columns={"index": "series"}) if len(cmp) else cmp))
    L.append("## Strategy effectiveness")
    L.append("How research labels have done since they were issued (20+ days old):")
    L.append(_md_table(recommendation_outcomes(s, ds)))
    L += _trades_block(s)
    L.append("## Recommendations for portfolio improvements")
    recs = []
    if risk:
        recs += [f"Resolve: {c['message']}" for c in risk.concentration]
    if review is not None:
        recs += [f"{r.ticker}: {r.action} — {'; '.join(r.reasons[:2])}" for r in review.reviews
                 if r.action in ("TRIM", "EXIT", "REVIEW")]
        recs.append(f"Cash: suggested {review.cash.target_cash_pct:.0f}% (now {review.cash.current_cash_pct:.0f}%): "
                    + "; ".join(review.cash.reasons[1:]))
    L += [f"- {x}" for x in recs] or ["_No changes suggested._"]
    L.append(DISCLAIMER)
    return "\n\n".join(L)
