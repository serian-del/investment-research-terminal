"""The detail behind the portfolio tiles, and the tiles that open it."""
from __future__ import annotations

from datetime import date

import pytest
from streamlit.testing.v1 import AppTest

from invterm.portfolio import drilldown as dd
from invterm.portfolio import service as ps
from invterm.portfolio.valuation import value_portfolio

ISA, GIA = "Stocks & Shares ISA", "General Investment"


@pytest.fixture()
def held(session):
    ps.add_or_update_holding(session, "AAPL", 10, "USD", 150.0, name="Apple", account=GIA)
    ps.add_or_update_holding(session, "MSFT", 4, "USD", 300.0, name="Microsoft", account=ISA)
    ps.add_or_update_holding(session, "VOD.L", 500, "GBP", 0.80, name="Vodafone", account=ISA)
    ps.set_cash(session, "GBP", 250.0, account=ISA)
    session.commit()
    return session


def test_range_start_and_short_names():
    today = date(2026, 12, 5)
    assert dd.range_start("1W", today) == date(2026, 11, 28) and dd.range_start("YTD", today) == date(2025, 12, 31)
    assert dd.range_start("1Y", today) == date(2025, 12, 5) and dd.range_start("?", today) == date(2026, 11, 5)
    assert dd.short(ISA) == "ISA" and dd.short(GIA) == "GIA" and dd.short("Main") == "Main"


def test_today_and_since_bought_add_up(held, ds):
    v = value_portfolio(held, ds)
    mv = dd.today_moves(v)
    assert set(mv["ticker"]) == {"AAPL", "MSFT", "VOD.L"}
    assert mv["today £"].sum() == pytest.approx(v.day_change_base)
    assert list(mv["today £"].abs()) == sorted(mv["today £"].abs(), reverse=True)  # biggest mover first
    assert mv["of the move (pp)"].sum() == pytest.approx(v.day_change_base / (v.total_base - v.cash_base
                                                                             - v.day_change_base) * 100)
    sb = dd.since_bought(v)
    assert sb["gain/loss £"].sum() == pytest.approx(v.unrealised_pl_base)
    assert (sb["value £"] - sb["cost £"]).tolist() == pytest.approx(sb["gain/loss £"].tolist())
    assert sb["share of gain/loss %"].sum() == pytest.approx(100.0)
    only = dd.since_bought(v, ISA)
    assert set(only["ticker"]) == {"MSFT", "VOD.L"} and set(dd.today_moves(v, GIA)["ticker"]) == {"AAPL"}


def test_accounts_and_cash(held, ds):
    v = value_portfolio(held, ds)
    assert dd.accounts_of(v) and set(dd.accounts_of(v)) == {ISA, GIA}
    acc = dd.accounts_frame(held, v).set_index("account")
    assert acc["total £"].sum() == pytest.approx(v.total_base) and acc.loc[ISA, "cash £"] == 250.0
    assert acc.loc[GIA, "cash £"] == 0.0 and acc["of portfolio %"].sum() == pytest.approx(100.0)
    assert acc["gain/loss £"].sum() == pytest.approx(v.unrealised_pl_base)
    assert acc["today £"].sum() == pytest.approx(v.day_change_base)
    assert dd.account_cash(held, v) == {ISA: 250.0}
    cash = dd.cash_frame(held, v)
    assert list(cash["account"]) == [ISA] and cash["in GBP"].iloc[0] == 250.0


def test_period_view_ends_at_the_live_value_and_adds_up(held, ds):
    v = value_portfolio(held, ds)
    d = dd.build_drill(held, ds, v, "3M")
    assert d.ok and d.scope == dd.WHOLE and d.cash == 250.0
    assert d.total.iloc[-1] == pytest.approx(v.total_base)  # the line ends at what the tiles show
    assert d.total.index.is_monotonic_increasing and d.total.index[-1].date() == date.today()
    assert (date.today() - d.start).days in range(85, 100)
    st = d.stats
    assert st["change £"] == pytest.approx(d.total.iloc[-1] - d.total.iloc[0])
    assert d.contrib["change £"].sum() == pytest.approx(st["change £"])  # cash does not move
    assert d.contrib["added (pp)"].sum() == pytest.approx(st["return %"])
    assert list(d.contrib["change £"]) == sorted(d.contrib["change £"], reverse=True)
    assert st["biggest fall %"] <= 0 and st["up days"] <= st["days"] and "volatility %" in st
    assert set(d.bench) == {"S&P 500", "FTSE All-World"}
    for name, line in d.bench.items():
        assert line.iloc[0] == pytest.approx(d.total.iloc[0])  # the same money, invested in the index
        assert line.index[-1] == d.total.index[-1]
        b = st["benchmarks"][name]
        assert b["gap (pp)"] == pytest.approx(st["return %"] - b["return %"])
        assert b["gap £"] == pytest.approx(d.total.iloc[0] * b["gap (pp)"] / 100)
    text = dd.headline(d)
    assert text.startswith("What you hold today is ") and "S&P 500" in text and f"{d.start:%d %b %Y}" in text


def test_period_view_for_one_account(held, settings):
    from invterm.providers.sample import SampleProvider
    from invterm.providers.service import DataService

    p = SampleProvider()  # prices up to today: the one-week view needs some from the last few weeks
    ds = DataService(held, [p], [p], [p], [], settings)
    v = value_portfolio(held, ds)
    d = dd.build_drill(held, ds, v, "1M", ISA)
    assert d.ok and list(d.values.columns) == ["MSFT", "VOD.L"] and d.cash == 250.0
    isa = dd.accounts_frame(held, v).set_index("account").loc[ISA]
    assert d.total.iloc[-1] == pytest.approx(isa["total £"])
    assert dd.headline(d).startswith("What your ISA holds today is ")
    g = dd.build_drill(held, ds, v, "1W", GIA)
    assert g.cash == 0.0 and list(g.contrib["ticker"]) == ["AAPL"]
    assert g.contrib["added (pp)"].iloc[0] == pytest.approx(g.stats["return %"])


def test_recorded_values_come_back_with_the_whole_portfolio(held, ds):
    from datetime import timedelta

    from invterm.db import models as m

    v = value_portfolio(held, ds)
    for back, total in ((3, 5000.0), (2, 5100.0)):
        held.add(m.PortfolioSnapshot(snapshot_date=date.today() - timedelta(days=back), total_value_base=total,
                                     cash_base=250.0, invested_base=total - 250.0, base_currency="GBP",
                                     detail={"holdings": []}, data_quality={}))
    held.flush()
    d = dd.build_drill(held, ds, v, "1M")
    assert list(d.recorded) == [5000.0, 5100.0]
    assert not len(dd.build_drill(held, ds, v, "1M", ISA).recorded)  # snapshots are whole-portfolio totals


def test_empty_portfolio_is_handled(session, ds):
    v = value_portfolio(session, ds)
    d = dd.build_drill(session, ds, v, "1M")
    assert not d.ok and "not enough price history" in dd.headline(d)
    assert dd.today_moves(v).empty and dd.since_bought(v).empty and dd.accounts_frame(session, v).empty


PAGE = """
import streamlit as st
from invterm.app import ui
ui.install_table_clicks()
ui.start_run("{page}")
from invterm.app.pages import {page} as p
p.render()
ui.open_pending()
"""


@pytest.mark.parametrize("page,key,view", [
    ("overview", "ov_total", "Performance"), ("overview", "ov_today", "Today"),
    ("overview", "ov_gain", "Since you bought"), ("terminal", "t_cash", "Accounts & cash"),
])
def test_clicking_a_tile_opens_the_portfolio_window(held, settings, page, key, view):
    at = AppTest.from_string(PAGE.format(page=page), default_timeout=120).run()
    assert not at.exception, [e.value for e in at.exception]
    assert not [m for m in at.metric if m.label == "Value now"]  # closed until a tile is clicked
    at.button(key=f"tilebtn_{key}").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert [m for m in at.metric if m.label == "Value now"]
    assert at.session_state["pfd_view"] == view
    if view == "Performance":
        assert [m for m in at.metric if m.label == "Change over 1M"]
        assert any(m.label.startswith("Against S&P 500") for m in at.metric)


@pytest.mark.parametrize("payload", [
    {"view": "Performance", "range": "1Y"}, {"view": "Today"}, {"view": "Since you bought", "account": ISA},
    {"view": "Accounts & cash"}, {"view": "nonsense", "account": "No such account"}, {},
])
def test_portfolio_window_renders_every_view(held, settings, payload):
    at = AppTest.from_string(f"""
import streamlit as st
from invterm.app import ui
ui.apply_theme()
ui.request_open("portfolio", {payload!r})
ui.open_pending()
""", default_timeout=120).run()
    assert not at.exception, [e.value for e in at.exception]
    value = next(m.value for m in at.metric if m.label == "Value now")
    assert value.startswith("£")
    if payload.get("range"):
        assert [m for m in at.metric if m.label == "Change over 1Y"]


def test_portfolio_window_with_no_holdings(session, settings):
    at = AppTest.from_string("""
from invterm.app import ui
ui.request_open("portfolio", {})
ui.open_pending()
""", default_timeout=60).run()
    assert not at.exception and any("No holdings recorded yet" in i.value for i in at.info)


def test_a_tile_with_nothing_to_open_is_an_ordinary_tile(settings):
    at = AppTest.from_string("""
import streamlit as st
from invterm.app import ui
ui.tile("Plain", "1", key="plain")
ui.tile("No such page", "2", key="nopage", goto="does-not-exist")
ui.tile("Opens", "3", key="opens", open=("portfolio", {}))
""", default_timeout=60).run()
    assert not at.exception and [m.label for m in at.metric] == ["Plain", "No such page", "Opens"]
    assert [b.key for b in at.button] == ["tilebtn_opens"]
