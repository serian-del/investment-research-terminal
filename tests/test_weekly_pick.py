"""Weekly research pick: the fund list, the score, what it does to the US weighting, rotation and the write-up."""
from datetime import date, datetime, timedelta, timezone

import pytest

from invterm.db import models as m
from invterm.db.session import set_setting
from invterm.portfolio.service import add_or_update_holding
from invterm.portfolio.valuation import value_portfolio
from invterm.research import weekly_pick as wp

ISA, GIA = "Stocks & Shares ISA", "General Investment"
TODAY = date.today()


@pytest.fixture
def us_heavy(session, ds):
    """One big US share and an S&P 500 fund: the shape the pick is meant to help with."""
    add_or_update_holding(session, "GOOGL", 5.0, "USD", 150.0, account=GIA, name="Alphabet")
    add_or_update_holding(session, "CSP1.L", 6.0, "GBP", 100.0, account=ISA, name="iShares Core S&P 500 UCITS ETF Acc")
    session.flush()
    return session, ds, value_portfolio(session, ds)


def test_the_fund_list_is_complete_and_holds_no_us_shares():
    from invterm.providers.extra_sources import KNOWN_ISIN
    from invterm.providers.markets import INDEX_US_WEIGHT, tracked_index

    u = wp.universe()
    assert len(u) >= 6 and len({c["ticker"] for c in u}) == len(u)
    for c in u:
        assert c["ticker"].endswith(".L") and c["us_pct"] == 0 and 0 < c["ocf_pct"] <= 0.25
        assert KNOWN_ISIN[c["ticker"]] == c["isin"] and len(c["isin"]) == 12
        assert c["area"] in wp.AREAS and wp.AREAS[c["area"]]["against"]
        assert INDEX_US_WEIGHT[tracked_index(c["name"])] == 0.0, c["name"]   # the look-through agrees
    assert tracked_index("Xtrackers MSCI World ex USA UCITS ETF 1C") == "World ex US"
    assert tracked_index("iShares Core MSCI World UCITS ETF") == "MSCI World"
    assert tracked_index("Vanguard FTSE Developed Asia Pacific ex Japan UCITS ETF") == "Asia Pacific ex Japan"


def test_us_weighting_arithmetic():
    assert wp.us_after(90.0, 2000.0, 500.0) == pytest.approx(72.0)
    assert wp.us_after(90.0, 2000.0, 500.0, us_pct=100.0) == pytest.approx(92.0)
    need = wp.to_reach(90.0, 2000.0, 80.0)
    assert need == pytest.approx(250.0) and wp.us_after(90.0, 2000.0, need) == pytest.approx(80.0)
    assert wp.to_reach(70.0, 2000.0, 80.0) is None                 # already below the target
    assert wp.to_reach(90.0, 2000.0, 80.0, us_pct=85.0) is None    # this could never get there


def test_score_rewards_spread_trend_steadiness_and_low_cost():
    base = {"returns": {"6 months": 5.0}, "bench": {"6 months": 5.0}, "above_200d": True, "vol": 15.0, "corr": 0.5}
    fund = {"us_pct": 0.0, "ocf_pct": 0.10}
    total, parts = wp.score(fund, base, area_pct=1.0)
    assert total == pytest.approx(sum(parts.values())) and set(parts) == set(wp.WEIGHTS)
    assert all(0 <= parts[k] <= wp.WEIGHTS[k] for k in parts)
    assert wp.score({**fund, "us_pct": 60.0}, base, 1.0)[0] < total                      # more US, less spread
    assert wp.score(fund, {**base, "corr": 0.95}, 1.0)[0] < total                        # moves with what you hold
    assert wp.score(fund, {**base, "above_200d": False}, 1.0)[0] < total
    assert wp.score(fund, {**base, "returns": {"6 months": -5.0}}, 1.0)[0] < total       # lagging the S&P 500
    assert wp.score(fund, {**base, "vol": 30.0}, 1.0)[0] < total
    assert wp.score({**fund, "ocf_pct": 0.35}, base, 1.0)[0] < total
    assert wp.score(fund, base, area_pct=20.0)[0] < total                                # you already have plenty there


def test_pick_is_a_non_us_fund_and_shares_wait_while_one_share_is_too_big(us_heavy):
    s, ds, v = us_heavy
    p = wp.build_pick(s, ds, v)
    assert p["ok"] and p["pick"]["ticker"] in {c["ticker"] for c in wp.universe()}
    assert p["pick"]["score"] == max(r["score"] for r in p["table"]) and p["rank"] == 1
    e = p["effect"]
    assert e["us_now"] > 85 and e["us_after"] < e["us_now"] and e["per_100"] > 0
    assert e["top"][0] == "GOOGL" and e["top_after"] < e["top"][1]
    assert any("Single shares are left out" in n for n in p["notes"])
    assert all(r["kind"] == "fund" for r in p["table"])
    assert p["why"] and p["against"] and any("Revolut ISA has not been checked" in x for x in p["against"])
    md = wp.markdown(p)
    for part in ("## Why this one, this week", "## What it would do to your portfolio", "## The case against",
                 "## How it was chosen", "Research only"):
        assert part in md
    assert "£" not in wp.short_text(p) and "Research only" in wp.short_text(p)           # nothing about your money


def test_a_fund_you_hold_is_not_suggested(session, ds):
    add_or_update_holding(session, "CSP1.L", 6.0, "GBP", 100.0, account=ISA, name="iShares Core S&P 500 UCITS ETF Acc")
    add_or_update_holding(session, "VJPB.L", 6.0, "GBP", 30.0, account=ISA, name="Vanguard FTSE Japan UCITS ETF")
    session.flush()
    p = wp.build_pick(session, ds, value_portfolio(session, ds))
    assert "VJPB.L" not in {r["ticker"] for r in p["table"]}
    assert any("VJPB.L is left out because you already hold it" in n for n in p["notes"])


def test_screened_shares_join_when_no_share_is_over_the_limit(session, ds):
    add_or_update_holding(session, "CSP1.L", 6.0, "GBP", 100.0, account=ISA, name="iShares Core S&P 500 UCITS ETF Acc")
    session.flush()
    set_setting(session, "last_screen", {"rows": [
        {"ticker": "AZN.L", "name": "AstraZeneca", "region": "UK", "sector": "Healthcare", "lt_score": 81.0,
         "lt_label": "BUY"},
        {"ticker": "MSFT", "name": "Microsoft", "region": "US", "lt_score": 90.0, "lt_label": "STRONG BUY"},
        {"ticker": "SAP.DE", "name": "SAP", "region": "EU", "lt_score": 60.0, "lt_label": "HOLD"}]})
    p = wp.build_pick(session, ds, value_portfolio(session, ds))
    shares = [r["ticker"] for r in p["table"] if r["kind"] == "share"]
    assert shares == ["AZN.L"]                       # not the US one, not the one rated HOLD
    assert not any("Single shares are left out" in n for n in p["notes"])


def test_picks_rotate_and_are_recorded(us_heavy, settings):
    s, ds, v = us_heavy
    first = wp.write_pick(s, ds, v, today=TODAY - timedelta(days=7), send_notification=False)
    again = wp.write_pick(s, ds, v, today=TODAY - timedelta(days=7), send_notification=False)   # same day: no double
    second = wp.write_pick(s, ds, v, today=TODAY, send_notification=False)
    a, b = first["pick"]["pick"]["ticker"], second["pick"]["pick"]["ticker"]
    assert a == again["pick"]["pick"]["ticker"] and a != b
    assert any(a in n and "picked in the last" in n for n in second["pick"]["notes"])
    hist = wp.history(s)
    assert [h["ticker"] for h in hist] == [a, b] and all(h["price"] > 0 for h in hist)
    assert wp.latest(s)["pick"]["ticker"] == b and second["pick"]["rank"] == 2
    assert [x["ticker"] for x in second["pick"]["earlier"]] == [a]
    assert "## Earlier picks" in second["markdown"]
    from pathlib import Path

    assert Path(second["path"]).read_text(encoding="utf-8") == second["markdown"]


def test_something_just_sold_is_not_suggested_back(us_heavy):
    s, ds, v = us_heavy
    top = wp.build_pick(s, ds, v)["pick"]["ticker"]
    s.add(m.Transaction(ts=datetime.now(timezone.utc) - timedelta(days=4), ticker=top, type="SELL", quantity=5.0,
                        price=50.0, amount=250.0, currency="GBP", account=ISA, source="revolut_statement"))
    s.flush()
    p = wp.build_pick(s, ds, v)
    assert p["pick"]["ticker"] != top and p["rank"] == 2
    assert any(top in n and "you sold it" in n for n in p["notes"])


def test_pick_page_and_command(settings, engine):
    from streamlit.testing.v1 import AppTest
    from typer.testing import CliRunner

    from invterm.cli import app
    from invterm.db.session import session_scope

    at = AppTest.from_string("from invterm.app.pages import weekly_pick as p\np.render()", default_timeout=120)
    at.run()
    assert not at.exception and any("No pick has been worked out yet" in x.value for x in at.info)
    with session_scope(engine) as s:
        add_or_update_holding(s, "GOOGL", 5.0, "USD", 150.0, account=GIA, name="Alphabet")
        add_or_update_holding(s, "CSP1.L", 6.0, "GBP", 100.0, account=ISA, name="iShares Core S&P 500 UCITS ETF Acc")
    r = CliRunner().invoke(app, ["pick"])
    assert r.exit_code == 0 and "# Weekly research pick" in r.output and "Saved to" in r.output
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    labels = [x.label for x in at.metric]
    assert "Score" in labels and "US weighting now" in labels and "After" in labels
    assert any("The case against" in x.value for x in at.markdown)


def test_the_saturday_job_writes_a_pick():
    import inspect

    from invterm.jobs import runner

    assert any("Weekly research pick" in row[0] for row in runner.AUTOMATION_MATRIX)
    assert "weekly research pick" in inspect.getsource(runner.run_job)
