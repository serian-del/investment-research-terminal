"""Earnings beat screen: the odds, the parsers, the price-move maths and the track-record check (no network)."""
from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from invterm.research import earnings_beat as eb


def _rep(d, exp, rep, after=True):
    return eb.Report(d, exp, rep, (rep - exp) / abs(exp) * 100 if exp else None, after)


def test_is_beat_ignores_rounding():
    assert eb.is_beat(1.00, 1.10)
    assert not eb.is_beat(1.00, 1.00)
    assert not eb.is_beat(1.00, 1.004)  # within half a cent: in line, not a beat
    assert not eb.is_beat(1.00, 0.90)
    assert eb.is_beat(-0.20, -0.10)  # a smaller loss than expected is a beat
    assert not eb.is_beat(None, 1.0)


def test_record_odds_pulls_short_records_to_the_average():
    assert eb.record_odds([], 0.7) == pytest.approx(0.7)
    three = eb.record_odds([True] * 3, 0.7)
    twenty = eb.record_odds([True] * 20, 0.7)
    assert 0.7 < three < twenty < 1.0  # 3 of 3 is good, not certain
    assert eb.record_odds([False] * 12, 0.7) < 0.3


def test_recent_quarters_count_more():
    recent_miss = eb.record_odds([False, False] + [True] * 10, 0.7)
    old_miss = eb.record_odds([True] * 10 + [False, False], 0.7)
    assert recent_miss < old_miss


def test_revision_nudge_is_small_and_signed():
    up, why_up = eb.revision_nudge(eb.Revisions(current=1.06, d30=1.0, up30=5, down30=0))
    down, why_down = eb.revision_nudge(eb.Revisions(current=0.94, d30=1.0, up30=0, down30=5))
    flat, why_flat = eb.revision_nudge(eb.Revisions(current=1.0, d30=1.0))
    assert up == pytest.approx(eb.NUDGE) and "raising" in why_up
    assert down == pytest.approx(-eb.NUDGE) and "cutting" in why_down
    assert flat == 0 and why_flat == "estimate steady"


def test_odds_are_capped_and_explained():
    c = eb.Company("ABC", [_rep(date(2026, 1, 1), 1, 2)] * 20, eb.Revisions(1.1, 1.0, None, 9, 0))
    o = eb.odds(c, 0.7)
    assert o["odds"] <= 0.95
    assert "beat 12 of the last 12" in o["why"] and "20 beats in a row" in o["why"]
    assert eb.label_for(o["odds"]) == "Likely beat"
    assert eb.label_for(0.5) == "Coin flip" and eb.label_for(0.2) == "Leans miss"


def test_parse_earnings_dates_keeps_past_reports_newest_first():
    idx = pd.DatetimeIndex(["2027-01-20 16:00", "2026-10-20 16:00", "2026-07-20 07:00", "2026-04-20 00:00"],
                           tz="America/New_York")
    df = pd.DataFrame({"EPS Estimate": [1.2, 1.0, 0.9, 0.8], "Reported EPS": [None, 1.1, 0.85, 0.9],
                       "Surprise(%)": [None, 10.0, -5.5, 12.5]}, index=idx)
    out = eb.parse_earnings_dates(df, today=date(2026, 12, 8))
    assert [r.date for r in out] == [date(2026, 10, 20), date(2026, 7, 20), date(2026, 4, 20)]
    assert [r.after_close for r in out] == [True, False, None]
    assert [r.beat for r in out] == [True, False, True]
    assert eb.parse_earnings_dates(None) == []


def test_parse_revisions():
    trend = pd.DataFrame({"current": [1.05], "30daysAgo": [1.0], "90daysAgo": [0.9]}, index=["0q"])
    revs = pd.DataFrame({"upLast30days": [4], "downLast30days": [1]}, index=["0q"])
    r = eb.parse_revisions(trend, revs)
    assert r.change_30d == pytest.approx(0.05) and (r.up30, r.down30) == (4, 1)
    assert eb.parse_revisions(None, None).change_30d is None


def test_reaction_moves_uses_the_right_day():
    closes = pd.Series([100.0, 110.0, 99.0, 120.0],
                       index=pd.to_datetime(["2026-10-19", "2026-10-20", "2026-10-21", "2026-10-22"]))
    after = _rep(date(2026, 10, 20), 1, 2, after=True)  # after the close: 110 -> 99
    before = _rep(date(2026, 10, 22), 1, 2, after=False)  # before the open: 99 -> 120
    moves = eb.reaction_moves([before, after], closes)
    assert moves[0][1] == pytest.approx(120 / 99 - 1)
    assert moves[1][1] == pytest.approx(99 / 110 - 1)
    assert eb.reaction_moves([after], pd.Series(dtype=float)) == []


def test_walk_forward_uses_only_earlier_reports():
    good = eb.Company("G", [_rep(date(2026, 1, 1), 1, 2)] * 12)
    bad = eb.Company("B", [_rep(date(2026, 1, 1), 1, 0.5)] * 12)
    chk = eb.walk_forward([good, bad], 0.7)
    rows = chk.set_index("band")
    assert rows.loc["Likely beat", "beat"] == 1.0
    assert rows.loc["Leans miss", "beat"] == 0.0
    assert rows["reports"].sum() == 2 * (12 - 6)


def test_run_ranks_by_odds_and_never_looks_at_holdings(monkeypatch):
    cal = pd.DataFrame([
        {"date": date(2026, 12, 9), "ticker": "AAA", "company": "A", "market_cap": 50e9, "session": "after the close",
         "eps_forecast": 1.0, "eps_last_year": 0.9, "quarter": "Nov/2026", "analysts": 10},
        {"date": date(2026, 12, 10), "ticker": "BBB", "company": "B", "market_cap": 80e9, "session": "before the open",
         "eps_forecast": 1.0, "eps_last_year": 0.9, "quarter": "Nov/2026", "analysts": 10},
        {"date": date(2026, 12, 10), "ticker": "TINY", "company": "T", "market_cap": 1e8, "session": "",
         "eps_forecast": 1.0, "eps_last_year": 0.9, "quarter": "Nov/2026", "analysts": 10}])
    fake = {"AAA": eb.Company("AAA", [_rep(date(2026, 9, 1), 1, 1.2)] * 12),
            "BBB": eb.Company("BBB", [_rep(date(2026, 9, 1), 1, 0.8)] * 12)}
    monkeypatch.setattr(eb, "company", lambda t: fake[t])
    monkeypatch.setattr(eb, "_offline", lambda: False)
    sc = eb.run(cal, min_cap=2e9)
    assert list(sc.rows["ticker"]) == ["AAA", "BBB"]  # TINY is below the size floor
    assert sc.rows.iloc[0]["label"] == "Likely beat" and sc.rows.iloc[1]["label"] == "Leans miss"
    assert sc.rows.iloc[0]["record"] == "12 of 12" and sc.rows.iloc[0]["last4"] == "✓ ✓ ✓ ✓"
    lines = eb.summary_lines(sc)
    assert lines[0].startswith("Earnings beat screen: 2 US companies")


def test_run_with_no_calendar():
    sc = eb.run(pd.DataFrame(), 2e9)
    assert not len(sc.rows) and sc.note


def test_beat_page_is_in_the_menu():
    from invterm.app.navigation import PAGE_CODES, route

    assert PAGE_CODES["BEAT"][1] == "earnings_beat"
    assert route("BEAT") == {"page": "earnings_beat"}
    assert route("BEATS") == {"page": "earnings_beat"}
