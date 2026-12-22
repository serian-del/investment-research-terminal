"""When a phone message makes sense, so the phone gets a tidy, predictable rhythm.

launchd runs a job that was missed while the Mac slept as soon as it wakes. Left alone that sends
last night's wrap at 06:29 the next morning, next to stale "today" alerts. The rules here:

  evening wrap   sent 21:15-23:59 UK on a weekday (scheduled for 21:30, after the US close). Later than that it is held and
                 folded into the next morning brief instead.
  morning brief  sent 08:30-12:00 UK on a weekday (scheduled for 09:00). Later than that it is written
                 to the report folder but not pushed: by then the intraday alerts have taken over.
  intraday       a move only counts as "today" when the price itself is from today.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

LONDON = ZoneInfo("Europe/London")
EVENING_WINDOW = (time(21, 15), time(23, 59, 59))
MORNING_WINDOW = (time(8, 30), time(12, 0))
SESSION_STARTS = time(7, 0)   # before this, the last session is still the previous weekday's


def _local(now: datetime | None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(LONDON)


def evening_on_time(now: datetime | None = None) -> bool:
    t = _local(now)
    return t.weekday() < 5 and EVENING_WINDOW[0] <= t.time() <= EVENING_WINDOW[1]


def morning_on_time(now: datetime | None = None) -> bool:
    t = _local(now)
    return t.weekday() < 5 and MORNING_WINDOW[0] <= t.time() <= MORNING_WINDOW[1]


def previous_weekday(d: date) -> date:
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def session_date(now: datetime | None = None) -> date:
    """The trading day the latest closing prices belong to, in UK dates."""
    t = _local(now)
    d = t.date()
    if t.weekday() >= 5 or t.time() < SESSION_STARTS:
        return previous_weekday(d)
    return d


def day_label(d: date, now: datetime | None = None) -> str:
    """'today', 'yesterday' or the weekday name, for message text."""
    today = _local(now).date()
    if d == today:
        return "today"
    if d == today - timedelta(days=1):
        return "yesterday"
    return f"on {d:%A}"


def is_today(as_of, now: datetime | None = None) -> bool:
    """True when a price time (datetime, date or ISO string) is from today, UK date.

    Unknown times count as today, so a missing timestamp never hides a real alert."""
    if as_of is None or as_of != as_of:
        return True
    if isinstance(as_of, str):
        try:
            as_of = datetime.fromisoformat(as_of)
        except ValueError:
            return True
    if isinstance(as_of, datetime):
        if as_of.tzinfo is None:
            as_of = as_of.replace(tzinfo=timezone.utc)
        # a daily bar stamped midnight UTC carries only its date
        d = as_of.date() if (as_of.hour, as_of.minute) == (0, 0) else as_of.astimezone(LONDON).date()
    else:
        d = as_of
    return d >= _local(now).date()
