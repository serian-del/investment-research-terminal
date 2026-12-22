"""ISA allowance tracker: the statement as the record, the flexible-ISA rule, the monthly plan and its reminder."""
from datetime import date, datetime, timezone

import pytest

from invterm.db import models as m
from invterm.db.session import set_setting
from invterm.planning import isa

ISA, GIA = "Stocks & Shares ISA", "General Investment"
ON = date(2026, 12, 5)


def cash(s, day: str, amount: float, account: str = ISA, source: str = "revolut_statement"):
    s.add(m.Transaction(ts=datetime.fromisoformat(day + "T12:00:00").replace(tzinfo=timezone.utc), ticker=None,
                        type="CASH_IN" if amount > 0 else "CASH_OUT", amount=amount, currency="GBP",
                        account=account, source=source))
    s.flush()


@pytest.fixture
def stated(session):
    for d, a in (("2026-06-10", 500), ("2026-07-14", 200), ("2026-09-02", 600), ("2026-10-20", 800),
                 ("2026-11-11", -150.5)):
        cash(session, d, a)
    cash(session, "2026-08-03", 500, account=GIA)        # not an ISA: must not count
    cash(session, "2026-03-01", 900)                      # last tax year: must not count
    return session


def test_statement_is_the_record_and_withdrawals_give_allowance_back(stated):
    st = isa.isa_status(stated, ON)
    assert (st.paid_in, st.taken_out, st.subscribed) == (2100.0, 150.5, 1949.5)
    assert st.remaining == pytest.approx(20000 - 1949.5)
    assert st.through == date(2026, 11, 11) and "Revolut statement up to 11 Nov 2026" in st.source
    assert [e["amount"] for e in st.entries] == [500, 200, 600, 800, -150.5]
    assert st.tax_year == "2026/27" and st.days_left == (date(2027, 4, 5) - ON).days


def test_a_figure_typed_in_earlier_is_not_counted_twice(stated):
    isa.record_subscription(stated, 1949.5, date(2026, 11, 12))       # typed from the Revolut screen a day later
    st = isa.isa_status(stated, ON)
    assert st.subscribed == 1949.5 and [e["amount"] for e in st.covered] == [1949.5]
    isa.record_subscription(stated, 200.0, date(2026, 12, 20))        # paid in after the statement ends
    later = isa.isa_status(stated, date(2026, 12, 21))
    assert later.subscribed == pytest.approx(2149.5) and "what you recorded since" in later.source


def test_without_a_statement_the_recorded_payments_count(session):
    isa.record_subscription(session, 500.0, date(2026, 6, 1))
    st = isa.isa_status(session, ON)
    assert (st.subscribed, st.through, st.source, st.covered) == (500.0, None, "what you recorded", [])


def test_taking_out_more_than_went_in_this_year_does_not_go_negative(session):
    cash(session, "2026-05-01", 100)
    cash(session, "2026-06-01", -400)        # older money leaving: this year's use cannot fall below nothing
    assert isa.isa_status(session, ON).subscribed == 0.0


def test_pay_dates_run_to_the_deadline():
    end = date(2027, 4, 5)
    assert isa.pay_dates(ON, end, 1) == [date(2027, 1, 1), date(2027, 2, 1), date(2027, 3, 1), date(2027, 4, 1)]
    assert isa.pay_dates(ON, end, 28)[0] == date(2026, 12, 28) and len(isa.pay_dates(ON, end, 28)) == 4
    assert isa.pay_dates(ON, end, 5) == [date(2027, 1, 5), date(2027, 2, 5), date(2027, 3, 5), date(2027, 4, 5)]
    assert isa.pay_dates(date(2027, 4, 5), end, 1) == []


def test_the_plan_adds_up_and_never_passes_the_allowance(stated):
    st = isa.isa_status(stated, ON)
    p = isa.build_plan(st, 300.0, ON)
    assert [r["pay in £"] for r in p.schedule] == [300.0] * 4
    assert p.projected == pytest.approx(1949.5 + 1200) and p.unused == pytest.approx(20000 - p.projected)
    assert p.schedule[-1]["allowance left £"] == pytest.approx(p.unused) and not p.fills
    assert p.to_fill == pytest.approx(round((20000 - 1949.5) / 4, 2))
    assert p.pace == pytest.approx(1949.5 / ((ON - date(2026, 6, 10)).days / 30.44), abs=0.01)
    big = isa.build_plan(st, 9000.0, ON)
    assert [r["pay in £"] for r in big.schedule] == [9000.0, 9000.0, pytest.approx(50.5), 0.0]
    assert big.fills and big.projected == 20000.0
    none = isa.build_plan(st, None, ON)
    assert none.schedule == [] and none.to_fill and none.projected == st.subscribed


def test_topup_reminder_needs_a_plan_and_fires_once_a_month(stated):
    assert not isa.topup_alert(stated, date(2027, 1, 2))              # no plan set: never nag
    set_setting(stated, "isa_monthly_plan", 300.0)
    set_setting(stated, "isa_pay_day", 5)
    assert not isa.topup_alert(stated, date(2027, 1, 4))              # before the pay day
    assert isa.topup_alert(stated, date(2027, 1, 5))
    assert not isa.topup_alert(stated, date(2027, 1, 6))              # once a month
    msg = stated.query(m.AlertEvent).filter_by(kind="isa_topup").one().message
    assert "£300 this month" in msg and "4 monthly payments to go" in msg
    cash(stated, "2027-02-02", 300)
    assert not isa.topup_alert(stated, date(2027, 2, 5))              # already paid in this month
    assert isa.topup_alert(stated, date(2027, 3, 9))
    assert isa.plan_settings(stated) == (300.0, 5)


def test_isa_commands(settings, engine):
    from typer.testing import CliRunner

    from invterm.cli import app
    from invterm.db.session import session_scope

    with session_scope(engine) as s:
        cash(s, f"{date.today():%Y-%m-%d}", 300)
    run = CliRunner().invoke
    out = run(app, ["isa"]).output
    assert "paid in £300.00" in out and "no monthly plan set" in out
    out = run(app, ["isa-plan", "250", "--day", "3"]).output
    assert "Monthly ISA plan set to £250.00" in out and "your plan: £250.00 a month" in out
    assert run(app, ["isa-plan", "250", "--day", "31"]).exit_code == 1
    assert "cleared" in run(app, ["isa-plan", "0"]).output


def test_planning_page_shows_the_tracker(settings, engine):
    from streamlit.testing.v1 import AppTest

    from invterm.db.session import session_scope

    with session_scope(engine) as s:
        cash(s, f"{date.today():%Y-%m-%d}", 300)
        set_setting(s, "isa_monthly_plan", 200.0)
    at = AppTest.from_string("from invterm.app.pages import planning as p\np.render()", default_timeout=120)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    labels = {x.label: x.value for x in at.metric}
    assert labels["Used this tax year"] == "£300.00" and "Left to use" in labels
    assert any("Monthly plan to" in x.value for x in at.markdown)
    assert any("On this plan you will have used" in x.value for x in at.caption)
