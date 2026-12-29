"""Monthly report card: your return each month against the S&P 500 and the FTSE All-World.

Everything is in the base currency (GBP), so a US index includes the move in the dollar, exactly as it
would have if you had owned it. Your own figure is the ACTUAL return wherever daily snapshots cover the
period (it ignores money paid in or taken out). Before the first snapshot there is no record, so the
card shows what TODAY's holdings would have done, and labels it as hypothetical.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd

from invterm.providers.base import ProviderError
from invterm.portfolio import performance as perf

# Both are London-listed funds priced in pounds, so they close at the same time as each other and as UK-listed
# holdings. (A US-listed S&P 500 fund closes five hours later, which alone can shift a month by half a percent.)
CARD_BENCHMARKS: dict[str, dict[str, str]] = {
    "S&P 500": {"ticker": "CSP1.L", "currency": "GBP"},
    "FTSE All-World": {"ticker": "VWRP.L", "currency": "GBP"},
}
IN_LINE_PP = 0.5   # within half a percentage point of a benchmark counts as "in line"


@dataclass
class CardRow:
    label: str                      # "November 2026", "December 2026 so far", "Since you started"
    start: date
    end: date
    you: float | None               # fraction
    basis: str                      # actual | actual (part) | hypothetical | none
    benchmarks: dict[str, float | None] = field(default_factory=dict)
    note: str = ""

    def diff(self, name: str) -> float | None:
        b = self.benchmarks.get(name)
        return None if self.you is None or b is None else (self.you - b) * 100

    @property
    def verdict(self) -> str:
        diffs = [d for d in (self.diff(n) for n in self.benchmarks) if d is not None]
        if not diffs:
            return "no data"
        ahead = sum(d > IN_LINE_PP for d in diffs)
        behind = sum(d < -IN_LINE_PP for d in diffs)
        if ahead == len(diffs):
            return "ahead of both" if len(diffs) > 1 else "ahead"
        if behind == len(diffs):
            return "behind both" if len(diffs) > 1 else "behind"
        if ahead and behind:
            return "mixed"
        if ahead:
            return "ahead of one, level with the other"
        if behind:
            return "behind one, level with the other"
        return "in line"


@dataclass
class ReportCard:
    rows: list[CardRow]             # oldest month first; the last one is the current month so far
    since_start: CardRow | None
    attribution: pd.DataFrame       # latest period: what each holding added or took away
    first_record: date | None
    notes: list[str]
    base: str = "GBP"
    gaps: dict[str, float] = field(default_factory=dict)   # since the record began: £ ahead of the same money there

    @property
    def latest(self) -> CardRow | None:
        return self.rows[-1] if self.rows else None

    def last_complete(self) -> CardRow | None:
        return self.rows[-2] if len(self.rows) >= 2 else None


def ensure_benchmarks(s) -> None:
    """Add the report card's benchmarks to the stored benchmark list (older databases predate them)."""
    from invterm.db.session import get_setting, set_setting

    stored = dict(get_setting(s, "benchmarks") or {})
    missing = {k: v for k, v in CARD_BENCHMARKS.items() if k not in stored}  # an existing entry is left alone
    if missing:
        set_setting(s, "benchmarks", {**stored, **missing})


def _at(level: pd.Series, d: date) -> float | None:
    """The last level on or before a date."""
    if level is None or not len(level):
        return None
    part = level[level.index <= pd.Timestamp(d)]
    return float(part.iloc[-1]) if len(part) else None


def _ret(level: pd.Series, a: date, b: date) -> float | None:
    x, y = _at(level, a), _at(level, b)
    return None if not x or y is None else y / x - 1


def benchmark_levels(ds, start: date, base: str = "GBP") -> tuple[dict[str, pd.Series], list[str]]:
    out, notes = {}, []
    for name, b in CARD_BENCHMARKS.items():
        try:
            df, prov, errs = ds.get_history(b["ticker"], start=start - timedelta(days=10))
        except ProviderError as exc:
            notes.append(f"{name}: no data ({exc})")
            continue
        if df is None or df.empty:
            notes.append(f"{name}: no data")
            continue
        df = perf.usable_bars(df)
        level = df["adj_close"].fillna(df["close"])
        in_base, how = perf.to_base_series(ds, level, (prov.currency if prov else None) or b["currency"], base)
        if in_base is None:
            notes.append(f"{name}: {how}")
            continue
        if how:
            notes.append(f"{name}: {how}")
        in_base.index = pd.to_datetime(in_base.index)
        out[name] = in_base.dropna()
    return out, notes


def actual_level(s) -> pd.Series:
    """Cumulative actual return as a level series starting at 1.0 on the first snapshot date."""
    from sqlalchemy import select

    from invterm.db import models as m

    twr, _ = perf.holdings_based_returns(s)
    if not len(twr):
        return pd.Series(dtype=float)
    first = s.scalars(select(m.PortfolioSnapshot.snapshot_date).order_by(m.PortfolioSnapshot.snapshot_date)).first()
    rows = [r for r in s.scalars(select(m.PortfolioSnapshot).order_by(m.PortfolioSnapshot.snapshot_date))
            if not (r.data_quality or {}).get("sample_data") and r.total_value_base]
    first = rows[0].snapshot_date if rows else first
    level = pd.concat([pd.Series([1.0], index=[pd.Timestamp(first)]),
                       pd.Series((1 + twr).to_numpy(), index=pd.to_datetime(list(twr.index)))])
    return level[~level.index.duplicated(keep="last")].sort_index()


def _month_windows(today: date, months: int) -> list[tuple[str, date, date]]:
    """(label, day before the period starts, last day) for the last `months` complete months and this one."""
    out = []
    first = today.replace(day=1)
    out.append((f"{today:%B %Y} so far", first - timedelta(days=1), today))
    for _ in range(months):
        end = first - timedelta(days=1)
        first = end.replace(day=1)
        out.append((f"{end:%B %Y}", first - timedelta(days=1), end))
    return list(reversed(out))


def _row(label: str, a: date, b: date, actual: pd.Series, hypo: pd.Series, bench: dict[str, pd.Series]) -> CardRow:
    start, basis, you, note = a, "none", None, ""
    first = actual.index[0].date() if len(actual) else None
    last = actual.index[-1].date() if len(actual) else None
    if first is not None and first < b and last > max(a, first):
        if first > a:   # the record starts part-way through: measure everything from that day
            start, basis, note = first, "actual (part)", f"from {first:%d %b}, when your record starts"
        else:
            basis = "actual"
        you = _ret(actual, start, b)
    elif len(hypo):
        you = _ret(hypo, a, b)
        basis = "hypothetical" if you is not None else "none"
        note = "today's holdings, as if held then" if you is not None else ""
    return CardRow(label, start, b, you, basis, {n: _ret(lv, start, b) for n, lv in bench.items()}, note)


def attribution(v, ds, start: date, end: date) -> pd.DataFrame:
    """What each of today's holdings added to or took from the return between two dates (percentage points)."""
    if v.holdings is None or v.holdings.empty:
        return pd.DataFrame()
    rows, total0 = [], 0.0
    for t, g in v.holdings.groupby("ticker"):
        r = g.iloc[0]
        if not r.get("fx_to_base"):
            continue
        try:
            df, prov, _ = ds.get_history(t, start=start - timedelta(days=10))
        except ProviderError:
            continue
        if df is None or df.empty:
            continue
        df = perf.usable_bars(df)
        level = df["adj_close"].fillna(df["close"])
        in_base, _ = perf.to_base_series(ds, level, (prov.currency if prov else None) or r["currency"], v.base_currency)
        if in_base is None:
            continue
        in_base.index = pd.to_datetime(in_base.index)
        ret = _ret(in_base.dropna(), start, end)
        if ret is None:
            continue
        value_now = float(g["value_base"].sum())
        value0 = value_now / (1 + ret) if ret > -1 else 0.0
        total0 += value0
        rows.append({"ticker": t, "name": r.get("name"), "return %": ret * 100, "_v0": value0})
    if not rows or not total0:
        return pd.DataFrame()
    total0 += float(v.cash_base or 0.0)
    df = pd.DataFrame(rows)
    df["weight %"] = df["_v0"] / total0 * 100
    df["added (pp)"] = df["weight %"] * df["return %"] / 100
    return df.drop(columns="_v0").sort_values("added (pp)", ascending=False).reset_index(drop=True)


def build_report_card(s, ds, v, months: int = 6, today: date | None = None) -> ReportCard:
    today = today or date.today()
    ensure_benchmarks(s)
    windows = _month_windows(today, months)
    earliest = windows[0][1]
    bench, notes = benchmark_levels(ds, earliest, v.base_currency)
    actual = actual_level(s)
    first = actual.index[0].date() if len(actual) else None
    need_hypo = first is None or first > earliest
    hypo = pd.Series(dtype=float)
    if need_hypo and v.total_base:
        hypo = perf.current_holdings_backtest(v, ds, days=(today - earliest).days + 20)
        if len(hypo):
            hypo.index = pd.to_datetime(hypo.index)
    rows = [_row(label, a, b, actual, hypo, bench) for label, a, b in windows]
    since, gaps = None, {}
    if first is not None and len(actual) >= 2:
        since = _row("Since your record started", first, today, actual, hypo, bench)
        since.note = f"from {first:%d %b %Y}"
        snaps = perf.snapshot_series(s)["total"]
        snaps.index = pd.to_datetime(list(snaps.index))
        for n, lv in bench.items():
            gap = money_gap(snaps, actual, lv)
            if gap is not None:
                gaps[n] = gap
    latest = rows[-1]
    attr = attribution(v, ds, latest.start, latest.end) if v.total_base else pd.DataFrame()
    if any(r.basis == "hypothetical" for r in rows):
        notes.append("Months before your record started show what today's holdings would have done. That is not "
                     "what you earned: it is a guide to how this mix behaves.")
    notes.append(f"All figures in {v.base_currency}, with dividends reinvested. S&P 500 is measured with the "
                 "iShares S&P 500 fund (CSP1) and FTSE All-World with the Vanguard FTSE All-World fund (VWRP): real "
                 "London-listed funds, after their fees.")
    return ReportCard(rows, since, attr, first, notes, v.base_currency, gaps)


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:+.1f}%"


def money_gap(values: pd.Series, actual: pd.Series, bench: pd.Series) -> float | None:
    """How much more (+) or less (-) the portfolio is worth than if the same money had gone into the benchmark
    on the same days. `values` is the recorded value and `actual` the return level by day; whatever change in
    value the return does not explain is money paid in or taken out."""
    from invterm.portfolio.history import same_money_in

    values = values.reindex(actual.index).dropna()
    if len(values) < 2 or bench is None or not len(bench):
        return None
    growth = (actual / actual.shift(1)).reindex(values.index)
    flow = (values - values.shift(1) * growth).fillna(0.0)
    worth = same_money_in(bench, flow, float(values.iloc[0]))
    return float(values.iloc[-1] - worth.iloc[-1])


def summary_line(row: CardRow | None) -> str:
    """One sentence for a phone alert or the top of a report."""
    if row is None or row.you is None:
        return "Report card: not enough data yet."
    bits = ", ".join(f"{n} {_pct(r)}" for n, r in row.benchmarks.items())
    tag = {"hypothetical": " (hypothetical: today's holdings)", "actual (part)": f" ({row.note})"}.get(row.basis, "")
    return f"Report card, {row.label}: you {_pct(row.you)}{tag}; {bits}. Verdict: {row.verdict}."


def card_frame(card: ReportCard) -> pd.DataFrame:
    rows = []
    for r in card.rows + ([card.since_start] if card.since_start else []):
        d = {"period": r.label, "you %": None if r.you is None else r.you * 100}
        for n, b in r.benchmarks.items():
            d[f"{n} %"] = None if b is None else b * 100
        for n in r.benchmarks:
            d[f"vs {n} (pp)"] = r.diff(n)
        d["verdict"] = r.verdict
        d["measured"] = {"actual": "actual", "actual (part)": f"actual, {r.note}", "hypothetical": "hypothetical",
                         "none": "no data"}[r.basis]
        rows.append(d)
    return pd.DataFrame(rows)


def markdown(card: ReportCard) -> str:
    """The card as a Markdown section for the monthly report."""
    df = card_frame(card)
    if df.empty:
        return "_No report card yet._"
    cols = list(df.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for _, r in df.iterrows():
        lines.append("| " + " | ".join(
            ("" if r[c] is None or r[c] != r[c] else (f"{r[c]:+.2f}" if isinstance(r[c], float) else str(r[c])))
            for c in cols) + " |")
    return "\n".join(lines + [""] + [f"- {n}" for n in card.notes])
