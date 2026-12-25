"""Every page renders without exceptions against a test database (sample data)."""
from __future__ import annotations

import pathlib

import pytest
from streamlit.testing.v1 import AppTest

ROOT = pathlib.Path(__file__).parents[1]
PAGES = ["terminal", "overview", "portfolio", "screener", "opportunities", "swing", "long_term", "watchlists", "news",
         "trades", "performance", "research", "settings", "onboarding", "planning", "tax", "thesis", "arb", "calendar",
         "weekly_pick", "launchpad", "heatmap", "des", "ask", "eco", "fxc", "nrg", "bmap", "ds", "calc", "risk", "dcf"]


@pytest.fixture()
def seeded(settings, engine):
    from invterm.db.session import session_scope
    from invterm.portfolio import service as ps

    with session_scope(engine) as s:
        ps.add_or_update_holding(s, "AAPL", 10, "USD", 150.0, thesis="Services growth")
        ps.add_or_update_holding(s, "VOD.L", 500, "GBP", 0.80)
        ps.set_cash(s, "GBP", 1000)
    return settings


@pytest.mark.parametrize("page", PAGES)
def test_page_renders(seeded, page):
    import importlib.util

    if importlib.util.find_spec(f"invterm.app.pages.{page}") is None:
        pytest.skip(f"page {page} not built yet")
    script = f"""
import streamlit as st
from invterm.app import ui
ui.install_table_clicks()
ui.start_run("{page}")
from invterm.app.pages import {page} as p
p.render()
ui.open_pending()
"""
    at = AppTest.from_string(script, default_timeout=60)
    at.run()
    assert not at.exception, [e.value for e in at.exception]


def test_main_navigation_loads(seeded):
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    at.run()
    assert not at.exception, [e.value for e in at.exception]


TERMINAL_FUNCS = ["HELP", "PORT", "WEI", "MON", "GOVT", "FX", "CMDTY", "EVTS", "TOP", "ALRT", "BRIEF", "AUTO", "ECO",
                  "MOST", "GC"]


@pytest.mark.parametrize("func", TERMINAL_FUNCS)
def test_terminal_functions_render(seeded, func):
    script = f"""
import streamlit as st
from invterm.app import ui
ui.install_table_clicks()
st.session_state["term_cmd"] = "{func}"
from invterm.app.pages import terminal as p
p.render()
"""
    at = AppTest.from_string(script, default_timeout=90)
    at.run()
    assert not at.exception, [e.value for e in at.exception]


@pytest.mark.parametrize("section", ["Overview", "Chart", "News", "Sentiment", "Analysts", "Estimates", "Financials",
                                     "Holders", "Fund", "Dividends", "Options", "Peers", "History"])
def test_security_window_renders(seeded, section):
    script = f"""
import streamlit as st
from invterm.app import ui
ui.request_open("security", "AAPL", "{section}")
ui.open_pending()
"""
    at = AppTest.from_string(script, default_timeout=90)
    at.run()
    assert not at.exception, [e.value for e in at.exception]


def test_news_and_alert_windows_render(seeded):
    script = """
import streamlit as st
from invterm.app import ui
ui.news_dialog({"title": "Apple beats", "url": "https://example.org/a", "ticker": "AAPL", "publisher": "X",
                "time": "09:00", "verification": "unverified"})
"""
    at = AppTest.from_string(script, default_timeout=60)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    script = """
import streamlit as st
from invterm.app import ui
ui.alert_dialog({"id": 1, "ticker": "AAPL", "severity": "warning", "kind": "price", "message": "AAPL fell below 150",
                 "full": "AAPL fell below 150", "created": "04 Dec 09:00", "time": "09:00"})
"""
    at = AppTest.from_string(script, default_timeout=60)
    at.run()
    assert not at.exception, [e.value for e in at.exception]


def test_pair_window_renders(seeded):
    script = """
import streamlit as st
from invterm.app import ui
ui.request_open("pair", {"y": "AAPL", "x": "MSFT", "group": "Custom"})
ui.open_pending()
"""
    at = AppTest.from_string(script, default_timeout=90)
    at.run()
    assert not at.exception, [e.value for e in at.exception]


def test_arb_page_after_scan(seeded):
    from invterm.db.session import session_scope, get_engine, init_db
    from invterm.providers.service import build_data_service
    from invterm.research import pairs as P

    with session_scope(init_db(get_engine())) as s:
        P.scan(s, build_data_service(s), ["Mega-cap tech"])
    at = AppTest.from_string("from invterm.app.pages import arb\narb.render()", default_timeout=90)
    at.run()
    assert not at.exception, [e.value for e in at.exception]


def test_slow_source_does_not_freeze_the_security_window(seeded, monkeypatch):
    """A source that hangs (Yahoo can take minutes) must not hold the page: the tab shows a 'still loading'
    note within a few seconds, and the answer appears once it lands."""
    import threading
    import time

    from invterm.app import ui
    from invterm.terminal import security as sec

    gate = threading.Event()
    real = sec.analysts

    def hanging(symbol):
        gate.wait(60)
        return real(symbol)

    monkeypatch.setattr(sec, "analysts", hanging)
    monkeypatch.setattr(ui, "FETCH_WAIT_S", 1.0)
    script = """
import streamlit as st
from invterm.app import ui
ui.request_open("security", "AAPL", "Analysts")
ui.open_pending()
"""
    at = AppTest.from_string(script, default_timeout=30)
    t0 = time.monotonic()
    at.run()
    assert time.monotonic() - t0 < 20
    assert not at.exception, [e.value for e in at.exception]
    assert any("slow to answer" in i.value for i in at.info)
    gate.set()


def test_background_fetch_joins_and_returns():
    import threading
    import time

    from invterm.app import ui

    calls = []
    gate = threading.Event()

    def slow():
        calls.append(1)
        gate.wait(10)
        return 42

    assert ui.background_fetch(("t", 1), slow, 0.2) is ui._PENDING
    assert ui.background_fetch(("t", 1), slow, 0.2) is ui._PENDING   # joins the running fetch
    gate.set()
    assert ui.background_fetch(("t", 1), slow, 5) == 42
    assert len(calls) == 1
    assert ui.background_fetch(("t", 2), lambda: 7) == 7
    try:
        ui.background_fetch(("t", 3), lambda: 1 / 0)
    except ZeroDivisionError:
        pass
    else:
        raise AssertionError("errors must reach the caller")
    time.sleep(0)
    assert ("t", 3) not in ui._INFLIGHT
