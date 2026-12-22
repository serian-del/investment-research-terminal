"""Terminal layer: command parsing, market board, macro, intraday alerts, morning brief, jobs, page."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from invterm.db import models as m
from invterm.portfolio import service as ps
from invterm.portfolio.valuation import value_portfolio
from invterm.terminal import commands as cmd


def _sample_holdings(s):
    ps.add_or_update_holding(s, "GOOGL", 5.0, "USD", 120.0, name="Alphabet", account="General Investment")
    ps.add_or_update_holding(s, "CSP1.L", 12.0, "GBP", 90.0, name="iShares Core S&P 500 UCITS ETF Acc",
                             account="Stocks & Shares ISA")


# ----------------------------------------------------------------------------- commands
@pytest.mark.parametrize("text,func,ticker", [
    ("GOOGL", "DES", "GOOGL"), ("googl gp", "GP", "GOOGL"), ("GOOGL GP <GO>", "GP", "GOOGL"), ("GP GOOGL", "GP", "GOOGL"),
    ("csp1", "DES", "CSP1.L"), ("csp1 n", "N", "CSP1.L"), ("wei", "WEI", None), ("ECO", "ECO", None),
    ("", "HELP", None), ("?", "HELP", None), ("googl news", "N", "GOOGL"), ("GOOGL PORT", "PORT", None),
    ("brk-b cf", "CF", "BRK-B"),
])
def test_parse(text, func, ticker):
    c = cmd.parse(text, ["GOOGL", "CSP1.L"])
    assert (c.func, c.ticker, c.error) == (func, ticker, None)


def test_parse_function_needing_ticker():
    c = cmd.parse("GP")
    assert c.error and "ticker" in c.error
    assert {r["command"] for r in cmd.help_rows()} >= {"<ticker> GP", "WEI", "ECO"}


# ----------------------------------------------------------------------------- monitor
def fake_fetch(symbols):
    out = {s: {"last": 100.0 + i, "prev": 100.0, "as_of": "2026-12-04", "spark": [100.0, 100.0 + i]}
           for i, s in enumerate(symbols)}
    out.pop("^MOVE", None)
    return out, ["^MOVE: no data"]


def test_board_layout_and_snapshot(session):
    from invterm.terminal.monitor import get_board, refresh_monitor

    snap = refresh_monitor(session, ["GOOGL"], fake_fetch)
    groups = {r["group"] for r in snap.rows}
    assert {"US", "US yields", "FX", "Peers of your stocks", "Inside your ETFs"} <= groups
    assert "^MOVE" not in {r["ticker"] for r in snap.rows} and snap.errors == ["^MOVE: no data"]
    gspc = next(r for r in snap.rows if r["ticker"] == "^GSPC")
    assert gspc["chg"] == pytest.approx(gspc["last"] - 100) and gspc["chg_pct"] == pytest.approx(gspc["chg"])
    # fresh board is reused; a failed refresh keeps the last good board and reports it stale-aware
    df, taken, stale, errs = get_board(session, ["GOOGL"], timedelta(minutes=5), fetcher=lambda s: ({}, ["down"]))
    assert len(df) == len(snap.rows) and not stale and errs == []
    df2, _, _, errs2 = get_board(session, ["GOOGL"], timedelta(seconds=0), fetcher=lambda s: ({}, ["down"]))
    assert len(df2) == len(snap.rows) and errs2 == ["down"]


# ----------------------------------------------------------------------------- macro
FRED = "observation_date,X\n2025-10-01,100\n2025-11-01,101\n2026-10-01,103\n2026-11-01,104.03\n"
BOE = "DATE,IUDBEDR\n01 Dec 2026,3.75\n02 Dec 2026,4\n03 Dec 2026,4\n"
ONS = '{"months":[{"date":"2026 SEP","value":"3.5"},{"date":"2026 OCT","value":"3.6"}]}'


def fake_get(url, params=None):
    if "stlouisfed" in url:
        return FRED
    if "bankofengland" in url:
        return BOE
    return ONS


def test_macro_refresh_and_table(session):
    from invterm.terminal.macro import fetch_series, macro_table, refresh_macro, SERIES_BY_KEY

    cpi = fetch_series(SERIES_BY_KEY["us_cpi"], date(2025, 1, 1), fake_get)
    assert cpi[-1][0] == date(2026, 11, 1) and cpi[-1][1] == pytest.approx(3.0)
    r = refresh_macro(session, fake_get)
    assert r["errors"] == [] and r["observations"] > 0
    t = macro_table(session).set_index("key")
    br = t.loc["uk_bank_rate"]
    assert br["value"] == 4 and br["prev"] == 3.75 and br["changed_on"] == date(2026, 12, 2)
    assert t.loc["uk_cpi", "value"] == 3.6
    # refreshing again is idempotent
    refresh_macro(session, fake_get)
    assert session.query(m.MacroObservation).filter_by(series="uk_bank_rate").count() == 3


def test_boe_check_page_is_an_error(session, monkeypatch):
    from invterm.terminal import macro

    monkeypatch.setattr("time.sleep", lambda *_: None)
    with pytest.raises(ValueError):
        macro.fetch_series(macro.SERIES_BY_KEY["uk_bank_rate"], date(2026, 1, 1), lambda u, p=None: "<html>")


# ----------------------------------------------------------------------------- intraday
def test_intraday_alerts(session, ds):
    from invterm.terminal import intraday
    from invterm.terminal.monitor import refresh_monitor

    _sample_holdings(session)
    board = pd.DataFrame([
        {"group": "US", "label": "S&P 500", "ticker": "^GSPC", "unit": "", "last": 7000, "prev": 7230, "chg": -230,
         "chg_pct": -3.2},
        {"group": "Futures & vol", "label": "VIX", "ticker": "^VIX", "unit": "", "last": 31, "prev": 24, "chg": 7,
         "chg_pct": 29},
        {"group": "FX", "label": "GBP/USD", "ticker": "GBPUSD=X", "unit": "x", "last": 1.27, "prev": 1.29,
         "chg": -0.02, "chg_pct": -1.5},
        {"group": "US yields", "label": "10Y", "ticker": "^TNX", "unit": "%", "last": 5.3, "prev": 5.1, "chg": 0.2,
         "chg_pct": 3.9},
    ])
    hold = pd.DataFrame([{"ticker": "GOOGL", "day_pct": -6.0, "day_change_base": -50.0},
                         {"ticker": "CSP1.L", "day_pct": -1.0, "day_change_base": -4.0}])
    now = datetime.now(timezone.utc)
    session.add(m.NewsItem(ticker="GOOGL", title="8-K filed", url="https://sec.gov/x", category="filing",
                           verification="verified", source="sec_edgar", published_at=now - timedelta(hours=2)))
    session.add(m.Catalyst(ticker="GOOGL", kind="earnings", event_date=now.astimezone(intraday.LONDON).date(),
                           description="Q4", source="yahoo"))
    session.flush()
    c = intraday.evaluate(session, board, hold, now)
    kinds = {(x.kind, x.ticker, x.severity) for x in c}
    assert ("big_move", "GOOGL", "warning") in kinds and not any(k[1] == "CSP1.L" for k in kinds)
    assert {"index_move", "vix_high", "fx_move", "yield_move", "new_filing", "earnings_today"} <= {k[0] for k in kinds}
    nv = next(x for x in c if x.kind == "big_move")
    assert "down 6.0%" in nv.message and "£50" in nv.message and "£" not in intraday._short(
        type("A", (), {"kind": "big_move", "message": nv.message})())
    new = intraday.store(session, c, now)
    assert len(new) == len(c) and intraday.store(session, c, now) == []  # once per day


def test_intraday_window():
    from invterm.terminal.intraday import in_window

    assert in_window(datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc))      # Fri 10:00 UK
    assert not in_window(datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc))  # Saturday
    assert not in_window(datetime(2026, 12, 4, 23, 0, tzinfo=timezone.utc))


# ----------------------------------------------------------------------------- brief
def test_morning_brief(session, ds):
    from invterm.alerts.engine import add_price_rule
    from invterm.terminal.brief import build_brief
    from invterm.terminal.macro import refresh_macro
    from invterm.terminal.monitor import refresh_monitor

    _sample_holdings(session)
    add_price_rule(session, "GOOGL", 100, "below", "thesis review level")
    refresh_macro(session, fake_get)
    snap = refresh_monitor(session, ["GOOGL", "CSP1.L"], fake_fetch)
    today = date.today()
    session.add(m.Catalyst(ticker="GOOGL", kind="earnings", event_date=today + timedelta(days=3), description="Q4",
                           source="yahoo"))
    session.add(m.NewsItem(ticker="GOOGL", title="Form 4 filed", url="https://sec.gov/f4", category="insider",
                           verification="verified", source="sec_edgar",
                           published_at=datetime.now(timezone.utc) - timedelta(hours=3)))
    for pub, url in (("Yahoo", "https://a.example/s"), ("The Telegraph", "https://b.example/s")):   # one story, two sites
        session.add(m.NewsItem(ticker="GOOGL", title="Tories pledge to axe stamp duty on most shares", url=url,
                               publisher=pub, category="news", source="yahoo",
                               published_at=datetime.now(timezone.utc) - timedelta(hours=2)))
    session.flush()
    v = value_portfolio(session, ds)
    md, short = build_brief(session, v, pd.DataFrame(snap.rows))
    assert md.count("Tories pledge to axe stamp duty") == 1
    assert "Last session" not in md and "| Today |" in md   # the 09:00 figure mixes London today with US pre-market
    for part in ("## Your portfolio", "| GOOGL |", "S&P futures", "## Your levels", "thesis review level",
                 "GOOGL earnings **(you own this)**", "Form 4 filed", "What moved the things you own"):
        assert part in md, part
    assert "£" not in short and "GOOGL earnings" in short and "S&P futures" in short


# ----------------------------------------------------------------------------- jobs + schedule
def test_jobs_registered_and_schedule():
    from invterm.jobs import scheduler
    from invterm.jobs.runner import JOBS

    assert {"morning", "intraday"} <= set(JOBS)
    sched = {j: (cal, cron) for j, cal, cron, _ in scheduler.SCHEDULE}
    assert sched["morning"][1] == "0 9 * * 1-5" and len(sched["morning"][0]) == 5
    assert len(sched["intraday"][0]) == 5 * 26
    assert sched["daily"][1] == "30 21 * * 1-5"
    assert not any((c["Hour"], c["Minute"]) == (21, 30) for c in sched["intraday"][0])  # nor with the evening wrap
    assert not any((c["Hour"], c["Minute"]) == (9, 0) for c in sched["intraday"][0])  # never collides with the brief


def test_intraday_job_skips_outside_window(engine, monkeypatch):
    from invterm.jobs.runner import run_job
    from invterm.terminal import intraday

    monkeypatch.setattr(intraday, "in_window", lambda now=None: False)
    res = run_job("intraday", "scheduled", engine=engine)
    assert res["steps"][0][1].startswith("skipped")


def test_morning_job_offline(engine, monkeypatch):
    from invterm.db.session import session_scope
    from invterm.jobs.runner import run_job

    with session_scope(engine) as s:
        _sample_holdings(s)
    monkeypatch.setattr("invterm.alerts.notify.channels", lambda settings=None: {"macos": False, "email": False,
                                                                                 "ntfy": False})
    res = run_job("morning", "manual", engine=engine)
    st = dict(res["steps"])
    assert st["market board"].startswith("ok") and st["morning brief"].startswith("ok"), res["steps"]
    assert res["report"] and res["report"].endswith("_morning.md")


# ----------------------------------------------------------------------------- page
def test_terminal_commands_render(engine, settings):
    from invterm.db.session import session_scope

    with session_scope(engine) as s:
        _sample_holdings(s)
    for c in ["", "HELP", "PORT", "WEI", "ECO", "EVTS", "TOP", "ALRT", "BRIEF", "AUTO", "GOOGL DES", "GOOGL GP",
              "GOOGL RV"]:
        script = f"""
import streamlit as st
st.session_state["term_cmd"] = {c!r}
from invterm.app.pages import terminal as p
p.render()
"""
        at = AppTest.from_string(script, default_timeout=90)
        at.run()
        assert not at.exception, (c, [e.value for e in at.exception])


# ----------------------------------------------------------------------------- concurrency
def test_second_writer_waits_instead_of_failing(settings, engine):
    """The app starting while a scan or scheduled job is writing must wait, not crash with 'database is locked'."""
    import threading
    import time

    from sqlalchemy import text

    from invterm.db.session import get_engine, init_db, session_scope

    started = threading.Event()

    def long_writer():
        with engine.connect() as c:
            c.execute(text("BEGIN IMMEDIATE"))
            c.execute(text("INSERT INTO settings (key, value, updated_at) "
                           "VALUES ('lock_test', '1', CURRENT_TIMESTAMP)"))
            started.set()
            time.sleep(2)
            c.execute(text("COMMIT"))

    th = threading.Thread(target=long_writer)
    th.start()
    started.wait(5)
    with session_scope(engine) as s:  # a write from a second connection
        s.add(m.Setting(key="other_writer", value=1))
    init_db(get_engine(settings.db_path))
    th.join()
    assert started.is_set(), "the first writer never took the lock, so nothing was tested"
    with session_scope(engine) as s:
        assert s.get(m.Setting, "other_writer") is not None
        assert s.get(m.Setting, "lock_test") is not None


def test_scan_commits_per_ticker(session, ds, monkeypatch):
    from invterm.research import screener

    calls = []
    monkeypatch.setattr(session, "commit", lambda: calls.append(1))
    screener.run_screen(session, ds, tickers=["AAPL", "MSFT"], limit=2)
    assert len(calls) >= 2


def test_ntfy_sends_priority(settings, monkeypatch):
    from invterm.alerts import notify

    seen = {}

    class R:
        def raise_for_status(self):
            pass

    def fake_post(url, data=None, headers=None, timeout=None):
        seen.update(headers)
        return R()

    monkeypatch.setattr(notify.requests, "post", fake_post)
    monkeypatch.setenv("INVTERM_NTFY_TOPIC", "t-" + "x" * 20)
    from invterm.config import reset_settings_cache, get_settings

    reset_settings_cache()
    notify.send_ntfy(notify.Message("Terminal: 1 alert", "GOOGL -5%", "detail", priority=4), False, get_settings())
    assert seen["Priority"] == "4" and seen["Title"] == "Terminal: 1 alert"
    notify.send_ntfy(notify.Message("Morning brief", "short", "detail"), False, get_settings())
    assert seen["Priority"] == "4"  # every message is high priority unless it asks for urgent
    notify.send_ntfy(notify.Message("Quiet", "short", "detail", priority=1), False, get_settings())
    assert seen["Priority"] == "4"
    notify.send_ntfy(notify.Message("Urgent", "short", "detail", priority=5), False, get_settings())
    assert seen["Priority"] == "5"


def test_telegram_channel(settings, monkeypatch):
    from invterm.alerts import notify
    from invterm.config import get_settings, reset_settings_cache

    calls = []

    class R:
        def __init__(self, data):
            self._d = data

        def json(self):
            return self._d

    def fake_post(url, json=None, timeout=None):
        calls.append((url.rsplit("/", 1)[-1], json))
        if url.endswith("getUpdates"):
            return R({"ok": True, "result": [{"message": {"chat": {"id": 42, "type": "private", "first_name": "M"}}}]})
        return R({"ok": True})

    monkeypatch.setattr(notify.requests, "post", fake_post)
    assert notify.telegram_find_chat("123:abc") == ("42", "M")
    monkeypatch.setenv("INVTERM_TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("INVTERM_TELEGRAM_CHAT_ID", "42")
    reset_settings_cache()
    st = get_settings()
    assert notify.channels(st)["telegram"]
    res = notify.send(notify.Message("Terminal: 1 alert", "GOOGL -5% today", "GOOGL £785 ...", priority=4), st,
                      only={"telegram"})
    assert res == {"telegram": "sent"}
    method, body = calls[-1]
    assert method == "sendMessage" and body["chat_id"] == "42" and "£" not in body["text"]  # no amounts by default
    assert body["disable_notification"] is False
    notify.send(notify.Message("Morning brief", "s", "d", priority=1), st, only={"telegram"})
    assert calls[-1][1]["disable_notification"] is False  # never silent, even at the lowest priority
    assert st.redacted()["telegram_bot_token"] == "set"

    monkeypatch.setattr(notify.requests, "post", lambda *a, **k: R({"ok": False, "description": "chat not found"}))
    res = notify.send(notify.Message("t", "s", "d"), st, only={"telegram"})
    assert res["telegram"] == "error: Telegram said: chat not found" and "abc" not in res["telegram"]
