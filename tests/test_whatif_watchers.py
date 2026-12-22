"""What-if planner; insider, analyst and dividend watchers."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest


def _valuation():
    h = pd.DataFrame([
        {"ticker": "GOOGL", "name": "Alphabet", "value_base": 700.0, "sector": "Technology", "country": "United States",
         "region": "US", "currency": "USD", "category": "stock", "account": "GIA"},
        {"ticker": "CSP1.L", "name": "iShares Core S&P 500 UCITS ETF Acc", "value_base": 800.0, "sector": None,
         "country": "United Kingdom", "region": "UK", "currency": "GBP", "category": "core", "account": "ISA"},
        {"ticker": "VWRP.L", "name": "Vanguard FTSE All-World UCITS ETF Acc", "value_base": 500.0, "sector": None,
         "country": "United Kingdom", "region": "UK", "currency": "GBP", "category": "core", "account": "ISA"},
    ])
    return SimpleNamespace(holdings=h, total_base=2000.0, cash_base=0.0, base_currency="GBP")


def test_what_if_shows_the_new_mix_and_us_weighting():
    from invterm.planning import whatif as wi

    v = _valuation()
    assert wi.us_weight(v.holdings, 2000.0) == pytest.approx((700 + 800 + 500 * 0.62) / 2000 * 100)
    w = wi.what_if(v, {"vwrp.l": 500.0}, 500.0)
    assert w.total_before == 2000.0 and w.total_after == 2500.0 and w.cash_after == 0.0
    rows = w.holdings.set_index("ticker")
    assert rows.loc["VWRP.L", "after"] == 1000.0 and rows.loc["VWRP.L", "after %"] == pytest.approx(40.0)
    assert rows.loc["GOOGL", "before %"] == pytest.approx(35.0) and rows.loc["GOOGL", "after %"] == pytest.approx(28.0)
    assert rows["after %"].sum() == pytest.approx(100.0) and rows["before %"].sum() == pytest.approx(100.0)
    assert w.us_before == pytest.approx(90.5) and w.us_after == pytest.approx((1500 + 1000 * 0.62) / 2500 * 100)
    assert w.top_before == ("GOOGL", pytest.approx(35.0)) and w.top_after == ("GOOGL", pytest.approx(28.0))
    assert w.warnings == [] and any("above your 15% limit" in n for n in w.notes)  # already over; this helps
    regions = w.regions.set_index("region")
    assert regions.loc["US", "after %"] < regions.loc["US", "before %"]
    assert regions["after %"].sum() == pytest.approx(100.0, abs=0.1)
    text = " ".join(wi.summary(w))
    assert "£2,000.00 to £2,500.00" in text and "down" in text and "GOOGL at 28.0%" in text


def test_what_if_warns_when_one_share_goes_over_the_limit_and_counts_spare_money_as_cash():
    from invterm.planning import whatif as wi

    v = _valuation()
    w = wi.what_if(v, {"GOOGL": 300.0}, 500.0)
    assert w.cash_after == pytest.approx(200.0) and any("not allocated" in n for n in w.notes)
    assert w.holdings.set_index("ticker").loc["Cash", "after %"] == pytest.approx(8.0)
    assert len(w.warnings) == 1 and "GOOGL would be 40.0%" in w.warnings[0] and "now 35.0%" in w.warnings[0]
    with pytest.raises(ValueError, match="more than"):
        wi.what_if(v, {"GOOGL": 600.0}, 500.0)
    with pytest.raises(ValueError, match="nothing is assumed"):
        wi.what_if(v, {}, 0.0)
    assert wi.split_evenly(300.0, ["googl", " csp1.l ", ""]) == {"GOOGL": 150.0, "CSP1.L": 150.0}


def test_what_if_with_a_ticker_not_owned_yet():
    from invterm.planning import whatif as wi

    class Ds:
        def get_fundamentals(self, ticker):
            return SimpleNamespace(profile={"name": "Shell plc", "sector": "Energy", "country": "United Kingdom",
                                            "currency": "GBP"}), []

    w = wi.what_if(_valuation(), {"SHEL.L": 250.0}, 250.0, Ds())
    rows = w.holdings.set_index("ticker")
    assert rows.loc["SHEL.L", "before"] == 0.0 and rows.loc["SHEL.L", "after %"] == pytest.approx(250 / 2250 * 100)
    assert rows.loc["SHEL.L", "name"] == "Shell plc"
    assert w.sectors.set_index("sector").loc["Energy", "change (pp)"] > 0
    assert w.us_after < w.us_before and w.regions.set_index("region").loc["UK", "change (pp)"] > 0
    assert w.warnings == []  # 11% is under the limit


def test_what_if_tab_renders(settings, engine):
    from streamlit.testing.v1 import AppTest

    from invterm.db.session import session_scope
    from invterm.portfolio import service as ps

    with session_scope(engine) as s:
        ps.add_or_update_holding(s, "AAPL", 10, "USD", 150.0, name="Apple Inc")
        ps.add_or_update_holding(s, "CSP1.L", 5, "GBP", 100.0, name="iShares Core S&P 500 UCITS ETF Acc")
    script = """
import streamlit as st
st.session_state["wi_amount"] = 500.0
st.session_state["wi_way"] = "One holding"
from invterm.app.pages import planning
planning._what_if()
"""
    at = AppTest.from_string(script, default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    labels = [m.label for m in at.metric]
    assert "US weighting" in labels and "Portfolio" in labels


# --------------------------------------------------------------------------- watchers
def _insiders(rows):
    return pd.DataFrame(rows, columns=["Start Date", "Insider", "Position", "Text", "Transaction", "Shares", "Value"])


BASE_INSIDERS = [
    ("2026-10-01", "DOE JOHN", "Chief Executive Officer", "Sale at price 146.03 - 157.49 per share.", "", 240000, 36.0e6),
    ("2026-09-15", "SMITH JANE", "Chief Financial Officer", "Stock Award(Grant) at price 0.00 per share.", "", 5000, 0),
]


def test_insider_classification_and_message():
    from invterm.alerts import watchers as w

    assert w.classify_insider("Sale at price 146.03 - 157.49 per share.") == "sale"
    assert w.classify_insider("Purchase at price 120.00 per share.") == "purchase"
    assert w.classify_insider("Stock Award(Grant) at price 0.00 per share.") == "award"
    assert w.classify_insider("Conversion of Exercise of derivative security") == "exercise"
    assert w.classify_insider("Stock Gift at price 0.00 per share.") == "gift" and w.classify_insider(None) == "other"
    rows = w.insider_rows(_insiders(BASE_INSIDERS))
    assert [r["kind"] for r in rows] == ["sale", "award"] and rows[0]["who"] == "Doe John"
    sev, msg = w.insider_message("GOOGL", rows)
    assert sev == "info" and "1 insider sale worth $36.0m (Doe John $36.0m)" in msg and "pre-arranged" in msg
    assert w.insider_message("GOOGL", [r for r in rows if r["kind"] == "award"]) is None  # awards are not news
    buy = w.insider_rows(_insiders([("2026-12-01", "BROWN ALEX", "Director", "Purchase at price 130.00 per share.",
                                     "", 10000, 1.3e6)]))
    sev, msg = w.insider_message("GOOGL", buy)
    assert sev == "warning" and "1 insider purchase worth $1.3m" in msg and "rarely buy" in msg
    big = w.insider_rows(_insiders([("2026-12-01", "DOE JOHN", "CEO", "Sale", "", 1, 60e6)]))
    assert w.insider_message("GOOGL", big)[0] == "warning"


def test_insider_watcher_takes_a_baseline_then_reports_only_new_trades(session):
    from invterm.alerts import watchers as w

    today = date(2026, 12, 5)
    table = {"rows": list(BASE_INSIDERS)}
    fetch = lambda t: _insiders(table["rows"])  # noqa: E731
    first = w.check_insiders(session, ["GOOGL"], fetch, today)
    assert len(first) == 1 and first[0]["key"] == "insider|GOOGL|baseline" and "last 6 months: 1 sales worth $36.0m" in first[0]["message"]
    assert w.check_insiders(session, ["GOOGL"], fetch, today) == []  # nothing new
    table["rows"] = [("2026-12-03", "DOE JOHN", "CEO", "Sale at price 133.00 per share.", "", 75000, 9.975e6),
                     ("2026-12-02", "SMITH JANE", "CFO", "Stock Gift at price 0.00 per share.", "", 100, 0),
                     ("2025-01-10", "OLD ROW", "Director", "Sale", "", 1, 5e6)] + table["rows"]
    new = w.check_insiders(session, ["GOOGL"], fetch, today)
    assert len(new) == 1 and "1 insider sale worth $10.0m" in new[0]["message"] and "Old Row" not in new[0]["message"]
    stored = w.raise_alerts(session, new)
    assert len(stored) == 1 and stored[0].kind == "insider" and stored[0].ticker == "GOOGL"
    assert w.raise_alerts(session, new) == []  # the same batch is never raised twice
    assert w.check_insiders(session, ["GOOGL"], fetch, today) == []
    assert w.check_insiders(session, ["GOOGL"], lambda t: None, today) == []  # the source is down: silence, no error


def _changes(rows):
    return pd.DataFrame(rows, columns=["GradeDate", "Firm", "ToGrade", "FromGrade", "Action", "priceTargetAction",
                                       "currentPriceTarget", "priorPriceTarget"])


def test_analyst_watcher_reports_target_and_rating_changes(session):
    from invterm.alerts import watchers as w

    today = date(2026, 12, 5)
    state = {"targets": {"current": 138.81, "mean": 240.0, "low": 130.0, "high": 369.0},
             "changes": _changes([("2026-11-20", "Morgan Stanley", "Overweight", "Overweight", "main", "Maintains", 250.0, 250.0)])}
    fetch = lambda t: state  # noqa: E731
    first = w.check_analysts(session, ["GOOGL"], fetch, today=today)
    assert len(first) == 1 and "average target $240, +73% from the price of $138.81" in first[0]["message"]
    assert "(lowest $130, highest $369)" in first[0]["message"] and first[0]["severity"] == "info"
    assert w.check_analysts(session, ["GOOGL"], fetch, today=today) == []
    state["changes"] = _changes([
        ("2026-12-04", "Melius Research", "Hold", "Buy", "down", "Lowers", 185.0, 315.0),
        ("2026-12-03", "DA Davidson", "Buy", "Buy", "main", "Lowers", 200.0, 300.0),
        ("2026-12-03", "New Street", "Buy", "", "init", "Announces", 260.0, 0.0),
        ("2026-11-20", "Morgan Stanley", "Overweight", "Overweight", "main", "Maintains", 250.0, 250.0)])
    state["targets"]["mean"] = 228.0
    new = w.check_analysts(session, ["GOOGL"], fetch, today=today)
    assert len(new) == 1 and new[0]["severity"] == "warning"
    msg = new[0]["message"]
    assert "Melius Research downgraded from Buy to Hold and cut its target from $315 to $185" in msg
    assert "DA Davidson cut its target from $300 to $200 (Buy)" in msg
    assert "New Street started coverage at Buy and set a target of $260" in msg
    assert "Average target now $228 (was $240, -5.0%)" in msg
    assert w.check_analysts(session, ["GOOGL"], fetch, today=today) == []
    # no new notes, but the average drifts by more than 3%: one alert for the move itself
    state["targets"]["mean"] = 218.0
    moved = w.check_analysts(session, ["GOOGL"], fetch, today=today)
    assert len(moved) == 1 and "the average target moved -4.4%" in moved[0]["message"] and moved[0]["severity"] == "warning"
    state["targets"]["mean"] = 217.0  # a small wobble: nothing
    assert w.check_analysts(session, ["GOOGL"], fetch, today=today) == []
    text, rating = w.describe_analyst(w.analyst_rows(_changes([("2026-12-04", "Citi", "Buy", "Buy", "main", "Raises", 210.0, 190.0)]))[0])
    assert text == "Citi raised its target from $190 to $210 (Buy)" and rating is False


def test_watchers_run_stores_and_pushes_once(session, ds, monkeypatch):
    from sqlalchemy import select

    from invterm.alerts import watchers as w
    from invterm.db import models as m
    from invterm.portfolio.service import add_or_update_holding
    from invterm.terminal import intraday

    add_or_update_holding(session, "GOOGL", 5, "USD", 150.0, name="Alphabet")
    add_or_update_holding(session, "CSP1.L", 5, "GBP", 100.0, name="iShares Core S&P 500 UCITS ETF Acc")
    assert w.single_stocks(session) == ["GOOGL"]  # funds have no insiders or analysts to watch
    monkeypatch.setattr(w, "check_insiders", lambda s: [{"kind": "insider", "ticker": "GOOGL", "severity": "warning",
                                                         "message": "GOOGL insiders: 1 insider purchase worth $1.3m", "key": "insider|GOOGL|x"}])
    monkeypatch.setattr(w, "check_analysts", lambda s: (_ for _ in ()).throw(RuntimeError("yahoo down")))
    monkeypatch.setattr(w, "check_dividends", lambda s, ds: [])
    pushed = []
    monkeypatch.setattr(intraday, "push_new", lambda s, new: pushed.append([a.message for a in new]) or "telegram ok")
    out = w.run_watchers(session, ds)
    assert out.startswith("1 new alert(s); push: telegram ok") and "analysts: RuntimeError: yahoo down" in out
    assert pushed == [["GOOGL insiders: 1 insider purchase worth $1.3m"]]
    assert w.run_watchers(session, ds).startswith("0 new alert(s); push: nothing new")
    assert len(list(session.scalars(select(m.AlertEvent).where(m.AlertEvent.kind == "insider")))) == 1
    assert w.run_watchers(session, ds, only_if_due=True) == "checked recently"  # the half-hourly job holds back
    assert w.due(session, minutes=0) is True


def test_dividend_reminder_is_raised_once_and_the_push_leaves_the_amount_out(session, ds):
    from invterm.alerts import watchers as w
    from invterm.portfolio.service import add_or_update_holding
    from invterm.research import calendar as cal
    from invterm.terminal.intraday import _short

    add_or_update_holding(session, "AAPL", 10, "USD", 150.0, name="Apple Inc")
    ex = cal.security_calendar("AAPL")["ex_div"]
    items = w.check_dividends(session, ds, today=ex - pd.Timedelta(days=2).to_pytimedelta())
    assert [i["kind"] for i in items] == ["ex_dividend"] and items[0]["key"] == f"exdiv|AAPL|{ex.isoformat()}"
    new = w.raise_alerts(session, items)
    assert len(new) == 1 and "before tax on your shares" in new[0].message
    assert "£" not in _short(new[0]) and "ex-dividend in 2 days" in _short(new[0])
    again = w.check_dividends(session, ds, today=ex - pd.Timedelta(days=1).to_pytimedelta())
    assert w.raise_alerts(session, again) == []  # one reminder per dividend, not one a day
