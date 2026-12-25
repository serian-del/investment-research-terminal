"""The DCF takes debt off once, and the DCF page lets every assumption be changed and put back."""
from __future__ import annotations

from dataclasses import replace

import pytest
from streamlit.testing.v1 import AppTest

from invterm.analysis import fundamentals as fa
from invterm.analysis import valuation as va
from invterm.providers.base import Fundamentals, Provenance, Reliability, utcnow

YEARS = ["2025-12-31", "2024-12-31", "2023-12-31", "2022-12-31"]


def _fm(price=10.0, metrics=None, sector="Industrials", **lines):
    annual = {"revenue": [(y, 1000.0) for y in YEARS], "free_cash_flow": [(y, 100.0) for y in YEARS],
              "net_income": [(y, 100.0) for y in YEARS], "pretax_income": [(y, 125.0) for y in YEARS],
              "tax_provision": [(y, 25.0) for y in YEARS]}
    annual.update({k: [(y, v) for y in YEARS] for k, v in lines.items()})
    annual = {k: v for k, v in annual.items() if v and v[0][1] is not None}
    f = Fundamentals("T", {"sector": sector, "shares_outstanding": 100.0}, {"beta": 1.0, **(metrics or {})}, annual,
                     {}, Provenance("test", utcnow(), Reliability.OFFICIAL))
    return fa.compute(f, price)


def _inputs(**kw):
    base = va.DcfInputs(fcf_reported=100.0, interest_paid=0.0, interest_earned=0.0, tax_rate=0.2, growth=0.0, years=5,
                        terminal_growth=0.0, risk_free=0.05, beta=1.0, equity_premium=0.05, cost_of_debt=0.05,
                        debt_weight=0.0, debt=0.0, cash=0.0, shares=100.0)
    return replace(base, **kw)


def test_flat_cash_flow_is_worth_cash_flow_over_rate():
    # no growth, 10% rate: 100 a year forever is worth 1,000 whatever the forecast length
    for years in (1, 5, 10):
        s = va.run_dcf(_inputs(years=years))
        assert s.enterprise_value == pytest.approx(1000.0) and s.per_share == pytest.approx(10.0)


def test_debt_is_counted_once():
    # The same business, half funded by a 500 loan at 10% (no tax). Its owners receive 50 a year instead of 100 and
    # the business is still worth 1,000, so the shares are worth 500: not 0, which subtracting debt twice would give.
    geared = va.run_dcf(_inputs(fcf_reported=50.0, interest_paid=50.0, tax_rate=0.0, debt=500.0, debt_weight=0.5,
                                cost_of_debt=0.10))
    assert geared.enterprise_value == pytest.approx(1000.0)
    assert geared.equity_value == pytest.approx(500.0)


def test_steps_add_up():
    i = _inputs(growth=0.10, terminal_growth=0.025, interest_paid=10.0, interest_earned=5.0, debt=200.0, cash=50.0,
                debt_weight=0.2, years=3, fx=0.8)
    s = va.run_dcf(i)
    assert i.fcf == pytest.approx(104.0)
    r = 0.8 * 0.10 + 0.2 * 0.05 * 0.8
    assert i.discount_rate == pytest.approx(r)
    c1 = 104 * 1.10
    c2 = c1 * 1.075
    c3 = c2 * 1.05
    pv = c1 / (1 + r) + c2 / (1 + r) ** 2 + c3 / (1 + r) ** 3
    tv = c3 * 1.025 / (r - 0.025) / (1 + r) ** 3
    assert [x["cash_flow"] for x in s.rows] == pytest.approx([c1, c2, c3])
    assert s.per_share == pytest.approx((pv + tv - 200 + 50) / 100 * 0.8)


def test_interest_and_tax_come_from_the_accounts():
    fm = _fm(total_debt=400.0, cash=100.0, interest_expense=-20.0, interest_income=4.0)
    i, a, notes = va.dcf_inputs(fm, 100.0, "USD")
    assert (i.interest_paid, i.interest_earned, i.tax_rate) == (20.0, 4.0, pytest.approx(0.2))
    assert i.fcf == pytest.approx(100 + 16 * 0.8)
    assert i.cost_of_debt == pytest.approx(0.05) and i.debt_weight == pytest.approx(400 / 1400)
    assert notes == []


def test_missing_interest_is_estimated_and_said():
    i, a, notes = va.dcf_inputs(_fm(total_debt=400.0, cash=0.0), 100.0, "USD")
    assert i.interest_paid == pytest.approx(400 * (0.0425 + va.DEBT_SPREAD))
    assert any("estimated" in n for n in notes)


def test_interest_on_investments_outside_the_cash_figure_stays_in():
    i, _, _ = va.dcf_inputs(_fm(total_debt=0.0, cash=100.0, interest_income=50.0), 100.0, "USD")
    assert i.interest_earned == pytest.approx(100 * (0.0425 + va.DEBT_SPREAD))


def test_only_net_debt_known():
    i, _, _ = va.dcf_inputs(_fm(net_debt=300.0, interest_expense=15.0), 100.0, "USD")
    assert (i.debt, i.cash) == (300.0, 0.0)


def test_debt_above_business_value_gives_no_fair_value():
    r = va.dcf(_fm(total_debt=9000.0, cash=0.0, interest_expense=1.0), 100.0, "USD")
    assert r.value_per_share is None and "debt is larger" in r.notes[0]


def test_bear_and_bull_use_the_same_years_and_bracket_the_base():
    fm = _fm(metrics={"forward_eps": 1.2, "trailing_eps": 1.0}, total_debt=100.0, cash=50.0, interest_expense=5.0)
    val = va.summarise(fm, 10.0, "USD", "USD", 100.0)
    i = val.dcf_inputs
    bear, bull = va.dcf_scenarios(i)
    assert i.growth > 0.08 and bear.growth < 0.08 and bear.years == bull.years == i.years == 10
    assert val.bear < val.fair_value < val.bull
    assert val.methods[0].value_per_share == pytest.approx(va.run_dcf(i).per_share)


def test_sec_bank_cash_does_not_replace_cash_with_investments(session):
    from invterm.providers.service import DataService

    def provider(name, reliability, cash, revenue):
        class P:
            def get_fundamentals(self, ticker):
                return Fundamentals(ticker, {}, {}, {"cash": [("2026-01-31", cash)], "revenue": [("2026-01-31", revenue)]},
                                    {}, Provenance(name, utcnow(), reliability))
        P.name = name
        return P()

    ds = DataService(session, [], [provider("yahoo", Reliability.UNOFFICIAL, 60.0, 1.0),
                                   provider("sec_edgar", Reliability.OFFICIAL, 10.0, 2.0)], [])
    f, _ = ds._download_fundamentals("NVDA")
    assert f.latest("cash") == 60.0 and f.latest("revenue") == 2.0


def test_command_bar_opens_the_page():
    from invterm.app.navigation import route

    assert route("DCF") == {"page": "dcf"} == route("VAL")
    assert route("AAPL DCF") == route("DCF AAPL") == {"page": "dcf", "ticker": "AAPL"}


# --------------------------------------------------------------------------- the page
SCRIPT = """
import streamlit as st
from invterm.app import ui
ui.install_table_clicks()
st.session_state.setdefault("des_ticker", "{t}")
from invterm.app.pages import dcf as p
p.render()
"""


def _page(monkeypatch, ticker="TST", **lines):
    from invterm.app.pages import dcf as page

    lines = {"total_debt": 400e6, "cash": 100e6, "interest_expense": 20e6, "free_cash_flow": 100e6, **lines}
    f_lines = {k: v for k, v in lines.items() if k != "sector"}
    fm = _fm(sector=lines.get("sector", "Industrials"), **f_lines)
    fm.values["market_cap"] = 1000e6
    val = va.summarise(fm, 10.0, "USD", "USD", 100e6)
    monkeypatch.setattr(page, "_company", lambda t: {"val": val, "name": "Test Co", "price": 10.0, "stale": False,
                                                     "currency": "USD", "errors": [], "fund": False})
    at = AppTest.from_string(SCRIPT.format(t=ticker), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    return at, val


def _value(at):
    return next(m.value for m in at.metric if m.label == "Value per share")


def test_page_starts_on_the_terminals_own_value_then_changes_and_resets(settings, engine, monkeypatch):
    at, val = _page(monkeypatch)
    own = f"${val.methods[0].value_per_share:,.2f}"
    assert _value(at) == own
    assert not any("Changed:" in c.value for c in at.caption)

    at.number_input(key="dcf_TST_growth").set_value(12.0).run()
    want = va.run_dcf(replace(val.dcf_inputs, growth=0.12)).per_share
    assert _value(at) == f"${want:,.2f}" != own
    assert any("Growth in year 1 % 0.00 → 12.00" in c.value for c in at.caption)

    at.number_input(key="dcf_TST_own_rate").set_value(12.0).run()
    want = va.run_dcf(replace(val.dcf_inputs, growth=0.12, discount_override=0.12)).per_share
    assert _value(at) == f"${want:,.2f}"

    at.button(key="dcf_reset").click().run()
    assert not at.exception and _value(at) == own
    assert at.number_input(key="dcf_TST_own_rate").value is None


def test_page_says_why_a_bank_has_no_cash_flow_value(settings, engine, monkeypatch):
    at, _ = _page(monkeypatch, sector="Financial Services")
    assert any("DCF not used for bank" in x.value for x in at.info)
    assert not at.number_input


def test_page_copes_with_debt_above_the_business_value(settings, engine, monkeypatch):
    at, _ = _page(monkeypatch)
    at.number_input(key="dcf_TST_debt").set_value(90000.0).run()
    assert not at.exception and any("no value here" in w.value for w in at.warning)
