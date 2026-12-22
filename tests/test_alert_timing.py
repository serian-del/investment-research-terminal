"""Phone message timing: no evening wrap at 06:30, no yesterday's move sold as today's, one morning figure."""
from __future__ import annotations

from datetime import date, datetime, timezone

import pandas as pd

from invterm.db.session import get_setting, set_setting
from invterm.jobs import timing as T

MON_2215 = datetime(2026, 12, 7, 21, 30, tzinfo=timezone.utc)
TUE_0629 = datetime(2026, 12, 8, 6, 29, tzinfo=timezone.utc)
TUE_0827 = datetime(2026, 12, 8, 8, 27, tzinfo=timezone.utc)
TUE_0901 = datetime(2026, 12, 8, 9, 1, tzinfo=timezone.utc)
TUE_1500 = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)
SAT_0800 = datetime(2026, 12, 12, 8, 0, tzinfo=timezone.utc)


def test_windows():
    assert T.evening_on_time(MON_2215) and not T.evening_on_time(TUE_0629)
    assert T.morning_on_time(TUE_0901) and not T.morning_on_time(TUE_1500) and not T.morning_on_time(TUE_0629)


def test_session_date_and_labels():
    assert T.session_date(MON_2215) == date(2026, 12, 7)
    assert T.session_date(TUE_0629) == date(2026, 12, 7)        # before the day starts: still Monday's prices
    assert T.session_date(TUE_0901) == date(2026, 12, 8)
    assert T.session_date(SAT_0800) == date(2026, 12, 11)       # weekend: Friday
    assert T.day_label(date(2026, 12, 7), TUE_0629) == "yesterday"
    assert T.day_label(date(2026, 12, 11), datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc)) == "on Friday"
    assert T.previous_weekday(date(2026, 12, 14)) == date(2026, 12, 11)


def test_is_today():
    assert T.is_today("2026-12-08", TUE_0827)
    assert not T.is_today("2026-12-07", TUE_0827)
    assert not T.is_today(datetime(2026, 12, 7, 21, 0, tzinfo=timezone.utc), TUE_0827)
    assert T.is_today(datetime(2026, 12, 8, 8, 5, tzinfo=timezone.utc), TUE_0827)
    assert T.is_today(None, TUE_0827)                            # unknown time never hides an alert


def test_intraday_ignores_yesterdays_move_before_the_open(session):
    from invterm.terminal import intraday

    board = pd.DataFrame([{"ticker": "^NDX", "last": 26454, "chg_pct": -1.6, "as_of": "2026-12-07"},
                          {"ticker": "^FTSE", "last": 9000, "chg_pct": 1.7, "as_of": "2026-12-08"}])
    hold = pd.DataFrame([{"ticker": "GOOGL", "day_pct": -6.1, "day_change_base": -40.0,
                          "priced_at": datetime(2026, 12, 7, 21, 0, tzinfo=timezone.utc)}])
    c = intraday.evaluate(session, board, hold, TUE_0827)
    assert [(x.kind, x.ticker) for x in c] == [("index_move", "^FTSE")]   # GOOGL and Nasdaq are Monday's moves
    later = pd.DataFrame([{**hold.iloc[0].to_dict(), "priced_at": datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)}])
    assert any(x.kind == "big_move" for x in intraday.evaluate(session, board, later, TUE_1500))


def test_evening_alert_line_skips_alerts_already_pushed(session):
    from invterm.alerts.notify import build_daily_message
    from invterm.db import models as m

    session.add(m.AlertEvent(ticker="GOOGL", kind="big_move", severity="warning", message="GOOGL is down 6.1% today.",
                             dedupe_key="a"))
    session.flush()
    assert build_daily_message(session) is None


def test_morning_brief_uses_the_evening_figure_or_the_held_wrap(session):
    from invterm.terminal.brief import _yesterday_lines

    local = TUE_0901.astimezone(T.LONDON)
    set_setting(session, "daily_summary_latest", {"session": "2026-12-07", "pct": -2.9})
    assert _yesterday_lines(session, local) == ["Portfolio -2.9% yesterday"]
    set_setting(session, "held_evening_wrap", {"session": "2026-12-07", "title": "Evening wrap, Mon 7 Dec: -2.9%",
                                               "short": "Your portfolio fell 2.9% yesterday."})
    assert _yesterday_lines(session, local)[0] == "Evening wrap, Mon 7 Dec: -2.9%"
    set_setting(session, "daily_summary_latest", {"session": "2026-12-03", "pct": 1.0})
    set_setting(session, "held_evening_wrap", None)
    assert _yesterday_lines(session, local) == []              # an old figure is not "yesterday"
    assert get_setting(session, "held_evening_wrap") is None


TUE_1400 = datetime(2026, 12, 8, 14, 0, tzinfo=timezone.utc)


class _V:
    def __init__(self, rows, total):
        self.holdings = pd.DataFrame(rows)
        self.total_base = total


def test_hourly_is_due_once_an_hour_in_market_hours(session):
    from invterm.terminal import intraday as I

    assert I.hourly_due(session, TUE_1400)
    assert not I.hourly_due(session, datetime(2026, 12, 8, 14, 30, tzinfo=timezone.utc))  # the :30 run
    assert not I.hourly_due(session, TUE_0901) and not I.hourly_due(session, datetime(2026, 12, 8, 21, 0, tzinfo=timezone.utc))
    assert not I.hourly_due(session, datetime(2026, 12, 12, 14, 0, tzinfo=timezone.utc))  # Saturday
    set_setting(session, "hourly_last", "2026-12-08T14")
    assert not I.hourly_due(session, datetime(2026, 12, 8, 14, 10, tzinfo=timezone.utc))
    set_setting(session, "hourly_update", False)
    assert not I.hourly_due(session, datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc))


def test_hourly_message_is_short_dated_and_ignores_yesterday(session):
    from invterm.terminal import intraday as I

    v = _V([{"ticker": "GOOGL", "value_base": 700.0, "day_change_base": -40.0,
             "priced_at": datetime(2026, 12, 7, 21, 0, tzinfo=timezone.utc)},
            {"ticker": "CSP1.L", "value_base": 1000.0, "day_change_base": 10.0,
             "priced_at": datetime(2026, 12, 8, 13, 55, tzinfo=timezone.utc)}], 1700.0)
    board = pd.DataFrame([{"ticker": "^NDX", "last": 26454, "chg_pct": -1.6, "as_of": "2026-12-07"},
                          {"ticker": "^FTSE", "last": 9000, "chg_pct": 0.4, "as_of": "2026-12-08"},
                          {"ticker": "GBPUSD=X", "last": 1.2712, "chg_pct": 0.1, "as_of": "2026-12-08"}])
    msg = I.build_hourly(v, board, [], TUE_1400)
    assert msg.title == "Markets 14:00, Tue 8 Dec"
    assert "Your portfolio +0.6% today (1 of 2 holdings trading so far)." in msg.short
    assert "Biggest mover: CSP1 +1.0%." in msg.short and "GOOGL" not in msg.short
    assert "FTSE 100 +0.4%." in msg.short and "Nasdaq" not in msg.short and "US markets open at 14:30." in msg.short
    assert "£" not in msg.short
