"""Buy history: recording past purchases, whether they cover the holding, and the replay built from them."""
from datetime import date, datetime, timezone

import pandas as pd
import pytest

from invterm.db import models as m
from invterm.portfolio import drilldown as dd
from invterm.portfolio import history as hist
from invterm.portfolio import performance as perf
from invterm.portfolio.service import add_or_update_holding, record_buy
from invterm.portfolio.valuation import value_portfolio

ISA, GIA = "Stocks & Shares ISA", "General Investment"
TODAY = date.today()


def when(d: str) -> datetime:
    return datetime.fromisoformat(d + " 12:00").replace(tzinfo=timezone.utc)


def days_ago(n: int) -> datetime:
    return datetime.combine(TODAY - pd.Timedelta(days=n), datetime.min.time(), tzinfo=timezone.utc).replace(hour=12)


@pytest.fixture
def held(session):
    add_or_update_holding(session, "CSP1.L", 10.0, "GBP", 100.0, account=ISA)
    add_or_update_holding(session, "GOOGL", 4.0, "USD", 150.0, account=GIA)
    session.flush()
    return session


def test_a_past_purchase_does_not_change_the_holding(held):
    assert hist.record_past_trade(held, "CSP1.L", 10.0, 100.0, "GBP", ISA, when("2026-03-02"))
    h = held.query(m.Holding).filter_by(ticker="CSP1.L").one()
    assert (h.shares, h.avg_price) == (10.0, 100.0)
    assert h.opened_at == date(2026, 3, 2)
    tx = held.query(m.Transaction).one()
    assert (tx.type, tx.source, tx.quantity, tx.account) == ("BUY", hist.SOURCE, 10.0, ISA)


def test_the_same_purchase_is_not_recorded_twice(held):
    assert hist.record_past_trade(held, "CSP1.L", 4.0, 100.0, "GBP", ISA, when("2026-03-02"))
    assert not hist.record_past_trade(held, "CSP1.L", 4.0, 101.0, "GBP", ISA, when("2026-03-02"))
    assert held.query(m.Transaction).count() == 1


def test_a_purchase_recorded_with_buy_counts_and_is_not_doubled(held):
    record_buy(held, "GOOGL", 1.0, 160.0, "USD", GIA, when("2026-05-05"))
    assert not hist.record_past_trade(held, "GOOGL", 1.0, 160.0, "USD", GIA, when("2026-05-05"))
    c = {x.ticker: x for x in hist.coverage(held)}["GOOGL"]
    assert (c.held, c.recorded, c.complete) == (5.0, 1.0, False)
    assert "1 of 5" in c.text


def test_coverage_is_complete_only_when_the_shares_add_up(held):
    hist.record_past_trade(held, "CSP1.L", 6.0, 95.0, "GBP", ISA, when("2026-02-02"))
    c = {x.ticker: x for x in hist.coverage(held)}
    assert not c["CSP1.L"].complete and c["GOOGL"].recorded == 0 and "no purchases" in c["GOOGL"].text
    hist.record_past_trade(held, "CSP1.L", 4.0, 99.0, "GBP", ISA, when("2026-04-02"))
    c = {x.ticker: x for x in hist.coverage(held)}
    assert c["CSP1.L"].complete and c["CSP1.L"].first == date(2026, 2, 2)
    assert [x.ticker for x in hist.coverage(held, ISA)] == ["CSP1.L"]
    frame = hist.coverage_frame(held)
    assert dict(zip(frame["ticker"], frame["status"])) == {"CSP1.L": "complete", "GOOGL": "none yet"}


def test_a_sale_reduces_the_recorded_shares(held):
    hist.record_past_trade(held, "CSP1.L", 12.0, 95.0, "GBP", ISA, when("2026-02-02"))
    hist.record_past_trade(held, "CSP1.L", 2.0, 99.0, "GBP", ISA, when("2026-04-02"), sell=True)
    assert {x.ticker: x for x in hist.coverage(held)}["CSP1.L"].complete


def test_a_wrong_entry_can_be_removed_but_other_records_cannot(held):
    record_buy(held, "GOOGL", 1.0, 160.0, "USD", GIA, when("2026-05-05"))
    hist.record_past_trade(held, "CSP1.L", 10.0, 95.0, "GBP", ISA, when("2026-02-02"))
    t = hist.trades_frame(held)
    typed = int(t[t["source"] == hist.SOURCE]["id"].iloc[0])
    other = int(t[t["source"] != hist.SOURCE]["id"].iloc[0])
    assert not hist.remove_past_trade(held, other)
    assert hist.remove_past_trade(held, typed)
    assert held.query(m.Holding).filter_by(ticker="CSP1.L").one().opened_at is None
    assert len(hist.trades_frame(held)) == 1


def test_a_revolut_style_ticker_finds_the_london_fund(held):
    assert hist.find_holding(held, "csp1").ticker == "CSP1.L"
    assert hist.find_holding(held, "GOOGL", GIA).account == GIA
    assert hist.find_holding(held, "GOOGL", ISA) is None
    assert hist.find_holding(held, "AAPL") is None


def test_bad_figures_are_refused(held):
    with pytest.raises(ValueError):
        hist.record_past_trade(held, "GOOGL", 0, 100.0, "USD", GIA, when("2026-05-05"))
    with pytest.raises(ValueError):
        hist.record_past_trade(held, "GOOGL", 1, 100.0, "USD", GIA, when("2026-05-05"), fees=-1)


# --------------------------------------------------------------------------- the sums
def test_time_weighted_ignores_money_added():
    idx = pd.date_range("2026-01-01", periods=4)
    total = pd.Series([100.0, 110.0, 220.0, 242.0], index=idx)   # +10%, then £99 added on a flat day, then +10%
    flow = pd.Series([100.0, 0.0, 110.0, 0.0], index=idx)
    r = hist.time_weighted(total, flow)
    assert r.iloc[0] == pytest.approx(0.0)
    assert r.iloc[-1] == pytest.approx(0.21)


def test_same_money_in_a_benchmark_buys_units_on_the_same_days():
    idx = pd.date_range("2026-01-01", periods=3)
    level = pd.Series([10.0, 20.0, 40.0], index=idx)
    flow = pd.Series([100.0, 100.0, 0.0], index=idx)
    worth = hist.same_money_in(level, flow)
    assert list(worth) == [100.0, 300.0, 600.0]                       # 10 units, then 5 more, then doubled
    assert hist.same_money_in(level, flow * 0, opening=50.0).iloc[-1] == pytest.approx(200.0)


# --------------------------------------------------------------------------- the replay
@pytest.fixture
def full(held, ds):
    hist.record_past_trade(held, "CSP1.L", 6.0, 95.0, "GBP", ISA, days_ago(200))
    hist.record_past_trade(held, "CSP1.L", 4.0, 99.0, "GBP", ISA, days_ago(60), fees=1.0)
    hist.record_past_trade(held, "GOOGL", 4.0, 150.0, "USD", GIA, days_ago(120), paid_base=480.0)
    held.flush()
    return held, ds, value_portfolio(held, ds)


def test_no_replay_until_every_holding_is_covered(held, ds):
    hist.record_past_trade(held, "CSP1.L", 10.0, 95.0, "GBP", ISA, days_ago(200))
    v = value_portfolio(held, ds)
    assert hist.replay(held, ds, v) is None
    assert hist.replay(held, ds, v, ISA) is not None   # the ISA alone is covered
    d = dd.build_drill(held, ds, v, "1M")
    assert not d.actual and any("GOOGL" in x for x in d.missing)
    assert dd.build_drill(held, ds, v, "1M", ISA).actual


def test_replay_follows_the_shares_and_the_money(full):
    s, ds, v = full
    rp = hist.replay(s, ds, v)
    assert rp.first == (TODAY - pd.Timedelta(days=200))
    assert rp.total.iloc[-1] == pytest.approx(v.invested_base)        # ends at the live value
    assert rp.put_in.iloc[-1] == pytest.approx(6 * 95 + 4 * 99 + 1 + 480.0)   # fee counted, pounds paid used
    assert rp.values["GOOGL"].loc[pd.Timestamp(TODAY - pd.Timedelta(days=130))] == 0.0   # not bought yet
    assert len(rp.trades) == 3
    early = rp.values["CSP1.L"].iloc[1]
    late = rp.values["CSP1.L"].iloc[-2]
    assert early > 0 and late > early * 1.2                          # ten shares later against six at first


def test_the_period_view_uses_the_replay(full):
    s, ds, v = full
    d = dd.build_drill(s, ds, v, "MAX")
    st = d.stats
    assert d.actual and st["fresh"] and st["start £"] == 0.0
    assert st["put in £"] == pytest.approx(1447.0)
    assert st["change £"] == pytest.approx(v.invested_base - 1447.0)
    assert d.contrib["change £"].sum() == pytest.approx(st["change £"])
    assert d.contrib["added (pp)"].sum() == pytest.approx(st["return %"])
    assert d.put_in.iloc[-1] == pytest.approx(1447.0) and d.pct.iloc[-1] == pytest.approx(st["return %"])
    assert len(d.trades) == 3
    for x in (st.get("benchmarks") or {}).values():
        assert x["gap £"] == pytest.approx(st["change £"] - x["gain £"])
    line = dd.headline(d)
    assert "Since your first purchase" in line and "you have put in £1,447.00" in line


def test_a_shorter_period_starts_from_what_was_held(full):
    s, ds, v = full
    d = dd.build_drill(s, ds, v, "3M")
    st = d.stats
    assert d.actual and not st["fresh"] and st["start £"] > 0
    assert st["put in £"] == pytest.approx(4 * 99 + 1)                 # only the purchase inside the period
    assert st["change £"] == pytest.approx(st["end £"] - st["start £"] - st["put in £"])
    assert st["money £"] == pytest.approx(st["start £"] + 4 * 99 + 1)  # the most that was in
    assert list(d.trades["ticker"]) == ["CSP1.L"]
    assert "more went in" in dd.headline(d)
    one = dd.build_drill(s, ds, v, "1M", ISA)
    assert one.actual and one.stats["put in £"] == 0 and "ISA is" in dd.headline(one)


# --------------------------------------------------------------------------- trades that were never recorded
def snapshot(s, n: int, shares: dict[str, float]):
    acct = {"CSP1.L": ISA, "GOOGL": GIA, "AZN.L": ISA}
    s.add(m.PortfolioSnapshot(snapshot_date=TODAY - pd.Timedelta(days=n), total_value_base=1000.0, cash_base=0.0,
                              invested_base=1000.0, base_currency="GBP", data_quality={},
                              detail={"holdings": [{"ticker": t, "account": acct[t], "shares": q, "value_base": 100.0 * q}
                                                   for t, q in shares.items()]}))
    s.flush()


def test_an_unrecorded_purchase_is_estimated_and_never_counted_as_a_gain(held, ds):
    hist.record_past_trade(held, "CSP1.L", 6.0, 95.0, "GBP", ISA, days_ago(200))
    hist.record_past_trade(held, "GOOGL", 4.0, 150.0, "USD", GIA, days_ago(120), paid_base=480.0)
    snapshot(held, 30, {"CSP1.L": 6.0, "GOOGL": 4.0})
    snapshot(held, 20, {"CSP1.L": 10.0, "GOOGL": 4.0})             # four more, and nobody wrote it down
    v = value_portfolio(held, ds)
    d = dd.build_drill(held, ds, v, "MAX")
    assert d.actual and d.start == TODAY - pd.Timedelta(days=200)
    assert len(d.estimated) == 1 and d.estimated[0].startswith("CSP1.L: 4 shares bought around")
    guess = d.trades[d.trades["estimated"]].iloc[0]
    assert guess["date"] == TODAY - pd.Timedelta(days=20)
    assert guess["price"] == pytest.approx((10 * 100 - 6 * 95) / 4)   # what makes the average come out right
    assert d.stats["put in £"] == pytest.approx(1000.0 + 480.0)
    assert d.stats["change £"] == pytest.approx(v.invested_base - 1480.0)
    day = pd.Timestamp(TODAY - pd.Timedelta(days=20))
    for name, line in d.bench.items():                                # the index gets the same money the same day
        step = line.loc[day] - line[line.index < day].iloc[-1]
        assert step == pytest.approx(1000 - 6 * 95, rel=0.2), name


def test_a_purchase_since_the_last_snapshot_counts_from_today(held, ds):
    hist.record_past_trade(held, "CSP1.L", 6.0, 95.0, "GBP", ISA, days_ago(200))
    snapshot(held, 3, {"CSP1.L": 6.0})
    trades, said, ok = hist.fill_gaps(held)
    assert ok and len(said) == 2 and set(trades[trades["source"] == hist.ESTIMATED]["date"]) == {TODAY}


def test_an_unrecorded_sale_is_dated_by_the_snapshots(full):
    s, ds, v = full
    hist.record_past_trade(s, "AZN.L", 3.0, 100.0, "GBP", ISA, days_ago(100))
    for n, azn in ((30, True), (20, True), (10, False)):
        snapshot(s, n, {"CSP1.L": 10.0, "GOOGL": 4.0, **({"AZN.L": 3.0} if azn else {})})
    rp = hist.replay(s, ds, v)
    assert rp.sold == ["AZN.L"] and "AZN.L: 3 shares sold around" in rp.estimates[0]
    assert rp.values["AZN.L"].iloc[-1] == 0.0
    assert rp.flows["AZN.L"].loc[pd.Timestamp(TODAY - pd.Timedelta(days=10))] < 0


def test_a_gap_older_than_the_first_snapshot_is_not_guessed(held, ds):
    hist.record_past_trade(held, "CSP1.L", 6.0, 95.0, "GBP", ISA, days_ago(200))
    snapshot(held, 30, {"CSP1.L": 10.0, "GOOGL": 4.0})
    v = value_portfolio(held, ds)
    assert hist.replay(held, ds, v) is None
    d = dd.build_drill(held, ds, v, "MAX")
    assert not d.actual and "what-if" in dd.headline(d)
    assert (d.start - (TODAY - pd.Timedelta(days=200))).days >= -7    # no credit for years before anything was held


def test_wrong_currency_and_wrong_unit_bars_are_left_out():
    idx = pd.date_range("2026-01-01", periods=7)
    close = [0.05, 0.05, 5.0, 5.1, 6.5, 5.1, 6.4]
    vol = [9.0, 9.0, 9.0, 9.0, 0.0, 9.0, 9.0]                         # the 6.5 never traded; the 6.4 did
    df = pd.DataFrame({k: close for k in ("open", "high", "low", "close")}, index=idx).assign(volume=vol)
    assert list(perf.usable_bars(df)["close"]) == [5.0, 5.1, 5.1, 6.4]


# --------------------------------------------------------------------------- a Revolut statement
def statement(rows: list[str]):
    import io

    from invterm.portfolio.importers import parse_file

    head = "Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate\n"
    return parse_file(io.BytesIO((head + "\n".join(rows) + "\n").encode()), "statement.csv")


def day(n: int) -> str:
    return f"{TODAY - pd.Timedelta(days=n):%Y-%m-%d}T07:00:30Z"


@pytest.fixture
def isa_rows():
    return [f"{day(201)},,CASH TOP-UP,,,GBP 1100,GBP,1.0000",
            f"{day(200)},CSP1,BUY - MARKET,6,GBP 95.00,GBP 571.43,GBP,1.0000",      # 0.25% fee on top
            f"{day(150)},AZN,BUY - MARKET,3,GBP 100.00,GBP 300,GBP,1.0000",
            f"{day(90)},AZN,SELL - MARKET,3,GBP 110.00,GBP 330,GBP,1.0000",
            f"{day(60)},CSP1,BUY - MARKET,4,GBP 99.13,GBP 396.5,GBP,1.0000",        # price rounded, no fee
            f"{day(59)},,CASH WITHDRAWAL,,,GBP -330,GBP,1.0000"]


@pytest.fixture
def gia_rows():
    return [f"{day(120)},GOOGL,BUY - MARKET,3,USD 150.00,USD 451.13,USD,1.2500",
            f"{day(40)},GOOGL,DIVIDEND,,,USD 0.50,USD,1.2500",
            f"{day(2)},GOOGL,BUY - MARKET,1,USD 160.00,USD 160.4,USD,1.3000"]


def test_a_statement_adds_history_and_sets_holdings_to_it(held, ds, isa_rows):
    r = hist.import_statement(held, ds, statement(isa_rows))
    assert (r.account, r.added, r.updated, r.already, r.other) == (ISA, 4, 0, 0, 2)
    assert r.tickers["CSP1"] == "CSP1.L" and r.tickers["AZN"] == "AZN.L"
    assert any("AZN.L" in n and "sold" in n for n in r.notes)
    h = held.query(m.Holding).filter_by(ticker="CSP1.L").one()
    # Revolut's average: price per share weighted by shares, the fee left out ((6 x 95 + 396.5) / 10)
    assert h.shares == 10.0 and h.avg_price == pytest.approx(96.65)
    assert any("CSP1.L" in x and "96.65" in x for x in r.holdings) and "match the statement" in r.text
    assert h.opened_at == (TODAY - pd.Timedelta(days=200))
    assert held.query(m.Holding).count() == 2                         # the sold fund did not become a holding
    t = hist.trades_frame(held)
    first, second = t[t["ticker"] == "CSP1.L"].iloc[0], t[t["ticker"] == "CSP1.L"].iloc[1]
    assert (first["price"], first["fees"]) == (95.0, pytest.approx(1.43))
    assert second["fees"] == 0.0 and second["price"] == pytest.approx(396.5 / 4)   # a rounded price is not a fee
    assert {x.ticker: x for x in hist.coverage(held)}["CSP1.L"].complete


def test_a_statement_can_add_history_only(held, ds, isa_rows):
    r = hist.import_statement(held, ds, statement(isa_rows), update_holdings=False)
    h = held.query(m.Holding).filter_by(ticker="CSP1.L").one()
    assert (h.shares, h.avg_price) == (10.0, 100.0) and r.holdings == []


def test_importing_the_same_statement_again_changes_nothing(held, ds, isa_rows):
    hist.import_statement(held, ds, statement(isa_rows))
    n = held.query(m.Transaction).count()
    again = hist.import_statement(held, ds, statement(isa_rows))
    assert (again.added, again.updated, again.already, again.other) == (0, 0, 4, 0)
    assert held.query(m.Transaction).count() == n


def test_a_purchase_typed_in_earlier_is_matched_not_doubled(session, ds, gia_rows):
    add_or_update_holding(session, "GOOGL", 3.0, "USD", 150.0, account=GIA)
    record_buy(session, "GOOGL", 1.0, 158.0, "USD", GIA, days_ago(1))   # typed a day late, at a guessed price
    session.flush()
    r = hist.import_statement(session, ds, statement(gia_rows))
    assert (r.account, r.added, r.updated) == (GIA, 1, 1)
    h = session.query(m.Holding).filter_by(ticker="GOOGL").one()
    assert h.shares == 4.0                                            # the statement did not add shares again
    t = hist.trades_frame(session)
    assert len(t) == 2 and t["quantity"].sum() == 4.0
    late = t.iloc[-1]
    assert late["date"] == (TODAY - pd.Timedelta(days=2)) and late["price"] == 160.0
    assert late["fees"] == pytest.approx(0.4) and late["paid_fx"] == pytest.approx(1 / 1.3)
    assert {x.ticker: x for x in hist.coverage(session)}["GOOGL"].complete


def test_the_account_must_be_clear(held, ds):
    mixed = statement([f"{day(10)},TSLA,BUY - MARKET,1,USD 100,USD 100,USD,1.2500"])
    assert hist.statement_account(held, mixed) is None
    with pytest.raises(ValueError):
        hist.import_statement(held, ds, mixed)
    assert hist.import_statement(held, ds, mixed, GIA).added == 1


def test_replay_from_statements_counts_sold_positions_and_dividends(session, ds, isa_rows, gia_rows):
    add_or_update_holding(session, "CSP1.L", 10.0, "GBP", 96.6, account=ISA)
    add_or_update_holding(session, "GOOGL", 4.0, "USD", 152.5, account=GIA)
    session.flush()
    hist.import_statement(session, ds, statement(isa_rows))
    hist.import_statement(session, ds, statement(gia_rows))
    v = value_portfolio(session, ds)
    rp = hist.replay(session, ds, v)
    assert rp.sold == ["AZN.L"]
    isa = hist.replay(session, ds, v, ISA)
    assert isa.put_in.iloc[-1] == pytest.approx(571.43 + 300 - 330 + 396.5)   # what went in less what came out
    gia = hist.replay(session, ds, v, GIA)
    assert gia.put_in.iloc[-1] == pytest.approx(451.13 / 1.25 - 0.5 / 1.25 + 160.4 / 1.3)   # Revolut's own rates
    assert rp.values["AZN.L"].iloc[-1] == 0.0 and rp.values["AZN.L"].max() > 0
    d = dd.build_drill(session, ds, v, "MAX", ISA)
    row = d.contrib[d.contrib["ticker"] == "AZN.L"].iloc[0]
    assert row["change £"] == pytest.approx(30.0) and row["return %"] == pytest.approx(10.0)
    assert d.stats["money £"] == pytest.approx(d.put_in.max())
    assert set(d.trades["type"]) == {"BUY", "SELL"}
    week = dd.build_drill(session, ds, v, "1W", ISA)
    assert "AZN.L" not in set(week.contrib["ticker"])                 # sold long before this week


# --------------------------------------------------------------------------- the commands and the page
def test_history_commands(settings, engine, tmp_path, isa_rows):
    from typer.testing import CliRunner

    from invterm.cli import app
    from invterm.db.session import session_scope

    with session_scope(engine) as s:
        add_or_update_holding(s, "CSP1.L", 10.0, "GBP", 100.0, account=ISA)
        add_or_update_holding(s, "GOOGL", 4.0, "USD", 150.0, account=GIA)
    run = CliRunner().invoke
    r = run(app, ["history-add", "googl", "4", "150", "--on", "2026-08-03", "--paid", "450"])
    assert r.exit_code == 0 and "Recorded: bought 4 GOOGL" in r.output and "every share" in r.output
    assert "Already recorded" in run(app, ["history-add", "GOOGL", "4", "150", "--on", "2026-08-03"]).output
    assert run(app, ["history-add", "AAPL", "1", "100", "--on", "2026-08-03"]).exit_code == 1
    assert run(app, ["history-add", "GOOGL", "1", "100", "--on", "3 Aug"]).exit_code == 1
    f = tmp_path / "isa statement.csv"
    f.write_text("Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate\n" + "\n".join(isa_rows) + "\n")
    r = run(app, ["history-import", str(f)])
    assert r.exit_code == 0 and f"{ISA}: 4 new." in r.output and "Every share is accounted for" in r.output
    bad = tmp_path / "holdings.csv"
    bad.write_text("ticker,shares\nGOOGL,1\n")
    r = run(app, ["history-import", str(bad)])
    assert r.exit_code == 1 and "not a Revolut account statement" in r.output
    out = run(app, ["history"]).output
    assert "✓ GOOGL" in out and "bought" in out and "sold" in out
    with session_scope(engine) as s:
        typed = int(hist.trades_frame(s).query("source == 'history'")["id"].iloc[0])
        assert {h.ticker: (h.shares, h.avg_price) for h in s.query(m.Holding)} == {"CSP1.L": (10.0, pytest.approx(96.65)),
                                                                                   "GOOGL": (4.0, 150.0)}
    assert "Removed" in run(app, ["history-remove", str(typed)]).output
    assert "left alone" in run(app, ["history-remove", "9999"]).output
    assert "… GOOGL" in run(app, ["history"]).output


def test_buy_history_tab_and_window(settings, engine, isa_rows, gia_rows):
    from streamlit.testing.v1 import AppTest

    from invterm.db.session import session_scope
    from invterm.providers.service import build_data_service

    with session_scope(engine) as s:
        add_or_update_holding(s, "CSP1.L", 10.0, "GBP", 96.6, account=ISA)
        add_or_update_holding(s, "GOOGL", 4.0, "USD", 152.5, account=GIA)
    at = AppTest.from_string("from invterm.app.pages import portfolio as p\np.render()", default_timeout=120)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("Add a Revolut statement" in x.value for x in at.markdown)
    assert not at.success
    with session_scope(engine) as s:
        ds = build_data_service(s)
        hist.import_statement(s, ds, statement(isa_rows))
        hist.import_statement(s, ds, statement(gia_rows))
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("Every share has a recorded purchase" in x.value for x in at.success)
    win = AppTest.from_string(
        "from invterm.app import ui\nui.apply_theme()\nui.request_open('portfolio', {'view': 'Performance', "
        "'range': 'MAX'})\nui.open_pending()", default_timeout=120)
    win.run()
    assert not win.exception, [e.value for e in win.exception]
    text = " ".join(x.value for x in win.markdown)
    assert "Since your first purchase" in text
    assert any(x.label == "Gain or loss since you started" for x in win.metric)
    assert any("green triangle is a purchase" in x.value for x in win.caption)


def test_sales_in_a_statement_count_as_realised_profit(held, ds, isa_rows):
    from invterm.portfolio.valuation import value_portfolio

    hist.import_statement(held, ds, statement(isa_rows))
    total, n = hist.realised_from_sales(held, lambda c: 1.0)
    assert n == 1 and total == pytest.approx(30.0)                    # AZN: 3 bought at 100, sold at 110
    # logged in the Trade Journal as well: counted once
    assert hist.realised_from_sales(held, lambda c: 1.0, skip=[("AZN.L", TODAY - pd.Timedelta(days=90), 3.0)]) == (0.0, 0)
    v = value_portfolio(held, ds)
    assert v.realised_pl_base == pytest.approx(30.0)
