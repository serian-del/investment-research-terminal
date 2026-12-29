"""Earnings and dividend calendar; monthly report card."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

TODAY = date(2026, 12, 5)
GOOGL = {"earnings": [date(2027, 2, 24)], "earnings_estimate": False, "eps_avg": 2.88, "eps_low": 2.8, "eps_high": 3.11,
        "revenue_avg": 130.8e9, "ex_div": date(2026, 12, 2), "pay": date(2026, 12, 23), "per_share": 0.25,
        "annual_rate": 1.0, "currency": "USD",
        "history": [(date(2026, 3, 11), 0.25), (date(2026, 6, 4), 0.25), (date(2026, 9, 10), 0.25),
                    (date(2026, 12, 2), 0.25)], "name": "Alphabet Corporation"}


def test_dividend_cash_counts_only_shares_held_before_the_ex_date():
    from invterm.research.calendar import eligible_shares, events_for

    trades = [(date(2026, 11, 10), "BUY", 3.0), (date(2026, 12, 4), "BUY", 5.0)]
    assert eligible_shares(8.0, date(2026, 12, 2), trades) == pytest.approx(3.0)
    assert eligible_shares(8.0, date(2026, 12, 2), None) == pytest.approx(8.0)
    assert eligible_shares(1.0, date(2026, 12, 2), [(date(2026, 12, 2), "SELL", 2.0)]) == pytest.approx(3.0)
    ev = events_for("GOOGL", GOOGL, 8.0, 0.77, trades, TODAY)
    by = {(e.kind, e.date): e for e in ev}
    paid = by[("dividend paid", date(2026, 12, 23))]
    assert paid.cash_base == pytest.approx(3.0 * 0.25 * 0.77) and paid.confirmed
    assert by[("ex-dividend", date(2026, 12, 2))].cash_base == pytest.approx(paid.cash_base)  # 3 days ago: still listed
    earn = by[("earnings", date(2027, 2, 24))]
    assert earn.confirmed and "2.88" in earn.detail and "130.8bn USD" in earn.detail
    later = [e for e in ev if e.kind == "ex-dividend" and not e.confirmed]
    assert later and all(e.date > TODAY and "estimate" in e.title.lower() for e in later)
    assert later[0].cash_base == pytest.approx(8.0 * 0.25 * 0.77)  # a future payout counts every share


def test_unconfirmed_earnings_date_is_flagged_and_watchlist_names_carry_no_cash():
    from invterm.research.calendar import events_for

    ev = events_for("GOOGL", {**GOOGL, "earnings_estimate": True}, today=TODAY, held=False)
    earn = next(e for e in ev if e.kind == "earnings")
    assert not earn.confirmed and "not yet confirmed" in earn.detail.lower()
    assert all(e.cash_base is None and not e.held for e in ev)


def test_accumulating_funds_and_reminders():
    from invterm.research import calendar as cal

    assert cal.is_accumulating("iShares Core S&P 500 UCITS ETF Acc") and cal.is_accumulating("... USD Accumulation")
    assert not cal.is_accumulating("Vanguard S&P 500 UCITS ETF Dist") and not cal.is_accumulating(None)
    ev = cal.events_for("GOOGL", GOOGL, 8.0, 0.75, None, date(2026, 12, 1))
    alerts = cal.upcoming_alerts(ev, date(2026, 12, 1))
    assert [a[0] for a in alerts] == ["ex_dividend"] and alerts[0][4] == "exdiv|GOOGL|2026-12-02"
    assert "in 1 day" in alerts[0][3] and alerts[0][3].endswith("(About £1.50 before tax on your shares.)")
    assert alerts[0][3].split(" (")[0].count("£") == 0  # the phone push drops the bracket: no amount leaves
    paid = cal.upcoming_alerts(ev, date(2026, 12, 23))
    assert [a[0] for a in paid] == ["dividend_paid"]
    assert cal.upcoming_alerts(ev, date(2026, 11, 20)) == []
    isa = cal.isa_events(TODAY)
    assert isa[0].date == date(2027, 4, 5) and cal.isa_events(date(2027, 4, 6))[0].date == date(2028, 4, 5)
    weeks = cal.month_grid(ev, 2026, 12)
    assert weeks[0][0][0] is None and weeks[0][1][0] == date(2026, 12, 1)  # December 2026 starts on a Tuesday
    assert any(e.kind == "ex-dividend" for day, evs in weeks[0] for e in evs if day == date(2026, 12, 2))


def test_build_calendar_from_holdings(session, ds):
    from invterm.db import models as m
    from invterm.portfolio.service import add_or_update_holding
    from invterm.portfolio.valuation import value_portfolio
    from invterm.research import calendar as cal
    from invterm.research.news import add_manual_catalyst

    add_or_update_holding(session, "AAPL", 10, "USD", 150.0, name="Apple Inc")
    add_or_update_holding(session, "CSP1.L", 9, "GBP", 100.0, name="iShares Core S&P 500 UCITS ETF Acc")
    session.add(m.WatchlistItem(watchlist_id=_watchlist(session), ticker="MSFT"))
    add_manual_catalyst(session, "AAPL", "event", date.today() + timedelta(days=9), "Product launch")
    session.flush()
    v = value_portfolio(session, ds)
    events, income, notes = cal.build_calendar(session, ds, v, include_watchlists=True)
    assert events == sorted(events, key=lambda e: e.date)
    assert {"earnings", "ex-dividend", "dividend paid", "deadline", "event"} <= {e.kind for e in events}
    assert any(e.ticker == "MSFT" and not e.held for e in events)
    assert any(e.source == "you" and "Product launch" in e.title for e in events)
    inc = income.set_index("ticker")
    assert "accumulating" in inc.loc["CSP1.L", "pays"] and inc.loc["CSP1.L", "cash per year"] != inc.loc["CSP1.L", "cash per year"]
    assert inc.loc["AAPL", "cash per year"] > 0 and inc.loc["AAPL", "after US tax"] == pytest.approx(
        inc.loc["AAPL", "cash per year"] * 0.85)
    assert any("before tax" in n for n in notes) and any("no buys are recorded" in n for n in notes)
    df = cal.events_frame(events)
    assert {"date", "ticker", "kind", "in_days", "cash_base"} <= set(df.columns)


def _watchlist(session) -> int:
    from invterm.db import models as m

    w = m.Watchlist(name="Test", kind="manual")
    session.add(w)
    session.flush()
    return w.id


# --------------------------------------------------------------------------- report card
def _level(points: dict) -> pd.Series:
    return pd.Series(list(points.values()), index=pd.to_datetime(list(points.keys())), dtype=float)


def test_report_card_rows_and_verdicts():
    from invterm.portfolio import report_card as rc

    bench = {"S&P 500": _level({"2026-09-30": 100, "2026-10-30": 102, "2026-11-30": 101, "2026-12-04": 103}),
             "FTSE All-World": _level({"2026-09-30": 50, "2026-10-30": 50.5, "2026-11-30": 50.5, "2026-12-04": 50})}
    hypo = _level({"2026-09-30": 1000, "2026-10-30": 1050, "2026-11-30": 1000, "2026-12-04": 1010})
    actual = _level({"2026-12-02": 1.0, "2026-12-03": 0.99, "2026-12-04": 1.02})
    wins = rc._month_windows(TODAY, 2)
    assert [w[0] for w in wins] == ["October 2026", "November 2026", "December 2026 so far"]
    assert wins[0][1:] == (date(2026, 9, 30), date(2026, 10, 31)) and wins[2][1:] == (date(2026, 11, 30), TODAY)
    oct_, nov, dec = [rc._row(lbl, a, b, actual, hypo, bench) for lbl, a, b in wins]
    assert oct_.basis == "hypothetical" and oct_.you == pytest.approx(0.05)
    assert oct_.benchmarks["S&P 500"] == pytest.approx(0.02) and oct_.diff("S&P 500") == pytest.approx(3.0)
    assert oct_.verdict == "ahead of both"
    assert nov.you == pytest.approx(1000 / 1050 - 1) and nov.verdict == "behind both"
    # the record starts on 2 Dec: you and the benchmarks are all measured from that day
    assert dec.basis == "actual (part)" and dec.start == date(2026, 12, 2) and dec.you == pytest.approx(0.02)
    assert dec.benchmarks["S&P 500"] == pytest.approx(103 / 101 - 1) and "02 Dec" in dec.note
    assert dec.verdict == "ahead of one, level with the other"
    line = rc.summary_line(dec)
    assert "December 2026 so far" in line and "you +2.0%" in line and "S&P 500 +2.0%" in line
    assert "hypothetical" in rc.summary_line(oct_)
    assert rc.summary_line(None).startswith("Report card: not enough data")
    idx = pd.date_range("2026-01-01", periods=3)
    flat = pd.Series([1.0, 1.0, 1.0], index=idx)
    level = pd.Series([1.0, 1.02, 1.02], index=idx)             # 2% on the first day, nothing after
    assert rc.money_gap(pd.Series([1000.0, 1020.0, 1020.0], index=idx), level, flat) == pytest.approx(20.0)
    # 5,000 added after the gain was made: still 20 ahead, not 2% of everything
    assert rc.money_gap(pd.Series([1000.0, 1020.0, 6020.0], index=idx), level, flat) == pytest.approx(20.0)
    assert rc.money_gap(pd.Series([1000.0], index=idx[:1]), level, flat) is None
    row = rc.CardRow("x", TODAY, TODAY, 0.010, "actual", {"A": 0.008, "B": 0.012})
    assert row.verdict == "in line"
    assert rc.CardRow("x", TODAY, TODAY, 0.03, "actual", {"A": 0.0, "B": 0.05}).verdict == "mixed"
    assert rc.CardRow("x", TODAY, TODAY, None, "none", {"A": 0.0}).verdict == "no data"


def test_report_card_builds_from_the_database(session, ds):
    from invterm.db import models as m
    from invterm.db.session import get_setting
    from invterm.portfolio import report_card as rc
    from invterm.portfolio.service import add_or_update_holding, set_cash
    from invterm.portfolio.valuation import value_portfolio

    add_or_update_holding(session, "AAPL", 10, "USD", 150.0, name="Apple Inc")
    add_or_update_holding(session, "VOD.L", 500, "GBP", 0.8, name="Vodafone Group")
    set_cash(session, "GBP", 100)
    v = value_portfolio(session, ds)
    today = date(2026, 11, 27)  # the sample provider's last day
    card = rc.build_report_card(session, ds, v, months=3, today=today)
    assert [r.label for r in card.rows] == ["August 2026", "September 2026", "October 2026", "November 2026 so far"]
    assert all(r.basis == "hypothetical" and r.you is not None for r in card.rows)
    assert all(set(r.benchmarks) == {"S&P 500", "FTSE All-World"} for r in card.rows)
    assert card.since_start is None and card.first_record is None
    assert "FTSE All-World" in get_setting(session, "benchmarks")  # added to an existing benchmark list
    assert set(card.attribution["ticker"]) == {"AAPL", "VOD.L"}
    assert card.attribution["added (pp)"].sum() == pytest.approx(card.latest.you * 100, abs=0.05)
    assert any("not what you earned" in n for n in card.notes)
    # two real snapshots: the current month switches to the actual record, measured from its first day
    aapl = float(v.holdings.set_index("ticker").loc["AAPL", "value_base"])
    for d, k in ((date(2026, 11, 24), 1.00), (date(2026, 11, 27), 1.10)):
        session.add(m.PortfolioSnapshot(
            snapshot_date=d, total_value_base=aapl * k + 100, cash_base=100, invested_base=aapl * k, base_currency="GBP",
            detail={"holdings": [{"ticker": "AAPL", "shares": 10, "value_base": aapl * k}]}, data_quality={}))
    session.flush()
    card = rc.build_report_card(session, ds, v, months=3, today=today)
    assert card.first_record == date(2026, 11, 24) and card.latest.basis == "actual (part)"
    assert card.latest.you == pytest.approx(aapl * 0.10 / (aapl + 100))
    assert card.since_start is not None and card.since_start.you == pytest.approx(card.latest.you)
    assert card.rows[0].basis == "hypothetical"
    df = rc.card_frame(card)
    assert list(df["period"])[-1] == "Since your record started" and "vs FTSE All-World (pp)" in df.columns
    md = rc.markdown(card)
    assert md.startswith("| period | you % |") and "November 2026 so far" in md


def test_monthly_report_includes_the_report_card(session, ds):
    from invterm.portfolio.service import add_or_update_holding
    from invterm.reports import builder

    add_or_update_holding(session, "AAPL", 10, "USD", 150.0, name="Apple Inc")
    text = builder.monthly_report(session, ds)
    assert "## Report card: you against the S&P 500 and the FTSE All-World" in text
    assert "Report card," in text and "| period | you % |" in text
