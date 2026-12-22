"""Phase 1: database, config, providers, onboarding, manual entry and imports."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest
from sqlalchemy import select

from invterm.db import models as m
from invterm.db.backup import backup_database, integrity_check
from invterm.db.session import get_setting, session_scope
from invterm.portfolio import service as ps
from invterm.portfolio.importers import parse_file, parse_screenshot_text
from invterm.portfolio.parsing import parse_money, parse_number
from invterm.portfolio.validation import validate
from invterm.portfolio.valuation import value_portfolio
from invterm.providers.base import Provenance, ProviderError, QuoteData, Reliability, utcnow
from invterm.providers.markets import market_status, normalise_unit, suffix_of
from invterm.providers.service import DataService

from .conftest import FIXTURES


# ----------------------------------------------------------------------------- config & db
def test_settings_redact_secrets(settings, monkeypatch):
    from invterm import config

    monkeypatch.setenv("INVTERM_FINNHUB_API_KEY", "supersecret")
    config.reset_settings_cache()
    red = config.get_settings().redacted()
    assert red["finnhub_api_key"] == "set"
    assert "supersecret" not in str(red)


def test_init_db_creates_defaults(session):
    assert get_setting(session, "risk_limits")["max_risk_per_trade_pct"] == 1.0
    assert sum(get_setting(session, "long_term_weights").values()) == 100
    assert sum(get_setting(session, "swing_weights").values()) == 100
    names = set(session.scalars(select(m.Watchlist.name)))
    assert {"Long-term opportunities", "Swing trading", "Dividend", "Approaching entry"} <= names


def test_profile_never_assumes_capital(session):
    p = ps.get_profile(session)
    assert p.declared_total_value is None
    assert p.additional_capital is None
    assert p.onboarding_completed is False


def test_scores_and_recommendations_are_append_only(engine):
    with session_scope(engine) as s:
        sc = m.StockScore(ticker="AAPL", strategy="long_term", total=70, confidence="medium", coverage=0.8,
                          categories={}, evidence=[], weaknesses=[], weights={})
        s.add(sc)
    with pytest.raises(m.HistoryOverwriteError):
        with session_scope(engine) as s:
            row = s.scalars(select(m.StockScore)).first()
            row.total = 99
    with pytest.raises(m.HistoryOverwriteError):
        with session_scope(engine) as s:
            s.delete(s.scalars(select(m.StockScore)).first())


def test_initial_stop_cannot_be_moved(engine):
    with session_scope(engine) as s:
        s.add(m.HypotheticalTrade(ticker="AAPL", strategy="swing", entry_date=date(2026, 1, 2), entry_price=100,
                                  shares=10, currency="USD", stop=95, initial_stop=95, target=115))
    with session_scope(engine) as s:
        t = s.scalars(select(m.HypotheticalTrade)).first()
        t.stop = 97  # trailing the working stop up is allowed
    with pytest.raises(m.HistoryOverwriteError):
        with session_scope(engine) as s:
            t = s.scalars(select(m.HypotheticalTrade)).first()
            t.initial_stop = 80


def test_backup_and_integrity(engine, settings):
    path = backup_database(settings.db_path, settings.backup_dir, keep=2)
    assert path.exists() and integrity_check(path)[0]
    for _ in range(3):
        backup_database(settings.db_path, settings.backup_dir, keep=2)
    assert len(list(settings.backup_dir.glob("invterm-*.db"))) == 2


def test_data_persists_between_sessions(engine):
    with session_scope(engine) as s:
        ps.add_or_update_holding(s, "AAPL", 10, "USD", 150.0)
        ps.set_cash(s, "GBP", 2500)
    with session_scope(engine) as s:
        assert [h.ticker for h in ps.active_holdings(s)] == ["AAPL"]
        assert s.scalars(select(m.CashBalance)).first().amount == 2500


# ----------------------------------------------------------------------------- markets & parsing
def test_exchange_suffixes_and_pence():
    assert suffix_of("AAPL") == ""
    assert suffix_of("VOD.L") == ".L"
    assert suffix_of("BRK-B") == ""
    assert suffix_of("FOO.ZZ") == "?"
    assert normalise_unit(250.0, "GBp") == (2.5, "GBP")
    assert normalise_unit(10.0, "USD") == (10.0, "USD")


def test_market_status_uses_exchange_hours():
    sat = datetime(2026, 11, 28, 15, 0, tzinfo=timezone.utc)
    assert market_status("AAPL", sat) == "closed"
    tue_ldn_open = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    assert market_status("VOD.L", tue_ldn_open) == "open"
    assert market_status("AAPL", tue_ldn_open) == "closed"


@pytest.mark.parametrize("raw,expected", [
    ("1,234.56", 1234.56), ("1.234,56", 1234.56), ("12,5", 12.5), ("$1,800.00", 1800.0),
    ("(12.00)", -12.0), ("USD -1.20", -1.2), ("", None), ("n/a", None), (7, 7.0),
])
def test_parse_number(raw, expected):
    assert parse_number(raw) == expected


def test_parse_money():
    assert parse_money("USD 1,800.00") == (1800.0, "USD")
    assert parse_money("£12.30") == (12.30, "GBP")
    assert parse_money("250p") == (2.5, "GBP")


# ----------------------------------------------------------------------------- Revolut import
def test_revolut_statement_reconstruction():
    res = parse_file(FIXTURES / "revolut_statement.csv")
    assert res.source_type == "revolut_statement"
    rows = {r.ticker: r for r in res.rows}
    # AAPL: bought 10@180 + 10@200 -> avg 190; sold 5 -> 15 left at avg 190
    assert rows["AAPL"].shares == pytest.approx(15)
    assert rows["AAPL"].avg_price == pytest.approx(190.0)
    assert res.realised_pl["USD"] == pytest.approx(1050 - 5 * 190)
    # GOOGL 4 shares then 10:1 split (+36): 40 shares, same cost basis 4800
    assert rows["GOOGL"].shares == pytest.approx(40)
    assert rows["GOOGL"].avg_price == pytest.approx(120.0)
    assert rows["MSFT"].shares == pytest.approx(2.5)
    assert len(res.transactions) == 9
    # cash: +5000 -1800 -2000 -1000 +4.8 +1050 -4800 -1.2
    assert res.cash_by_currency["USD"] == pytest.approx(5000 - 1800 - 2000 - 1000 + 4.8 + 1050 - 4800 - 1.2)


def test_revolut_import_commit_records_transactions(session, ds):
    res = parse_file(FIXTURES / "revolut_statement.csv")
    pv = validate(res, ds, set())
    out = ps.commit_preview(session, pv, acknowledge_warnings=True)
    assert set(out.imported) == {"AAPL", "MSFT", "GOOGL"}
    assert session.query(m.Transaction).count() == 9
    assert session.query(m.CashBalance).count() == 0  # cash only imported on request


# ----------------------------------------------------------------------------- validation
def test_validation_detects_problems(ds):
    res = parse_file(FIXTURES / "holdings_messy.csv")
    pv = validate(res, ds, existing_tickers={"MSFT"})
    codes = {(i.row_no, i.code) for i in pv.issues}
    assert (4, "duplicate_in_file") in codes            # AAPL twice
    assert (5, "ticker_not_found") in codes             # INVALID
    assert (6, "non_positive_shares") in codes          # TSLA 0 shares
    assert (7, "missing_ticker") in codes
    assert (8, "missing_avg_price") in codes            # MSFT no avg price
    assert (8, "already_held") in codes
    assert (3, "currency_mismatch") in codes            # SAP.DE in USD
    assert (8, "inconsistent_value") in codes           # 4 x 400 = 1600 vs 1000


def test_value_consistency_row_ok_when_matching(ds):
    df = pd.DataFrame([{"ticker": "AAPL", "shares": "10", "avg price": "150", "currency": "USD",
                        "market value": "1900", "current price": "190"}])
    from invterm.portfolio.importers import parse_holdings_table

    pv = validate(parse_holdings_table(df), ds, set(), check_live=False)
    assert not [i for i in pv.issues if i.code == "inconsistent_value"]


def test_pence_detection_suggests_but_does_not_change(session, ds):
    q = ds.get_quote("VOD.L")
    df = pd.DataFrame([{"ticker": "VOD.L", "shares": "100", "avg price": str(round(q.price * 100, 4)),
                        "currency": "GBP"}])
    from invterm.portfolio.importers import parse_holdings_table

    pv = validate(parse_holdings_table(df), ds, set())
    issue = next(i for i in pv.issues if i.code == "price_unit_pence")
    assert issue.suggestion["avg_price"] == pytest.approx(q.price, rel=1e-4)
    # without accepting, the value is imported exactly as given
    out = ps.commit_preview(session, pv, acknowledge_warnings=True)
    assert out.applied_suggestions == []
    h = ps.active_holdings(session)[0]
    assert h.avg_price == pytest.approx(q.price * 100, rel=1e-6)


def test_accepting_suggestion_applies_it(session, ds):
    q = ds.get_quote("VOD.L")
    df = pd.DataFrame([{"ticker": "VOD.L", "shares": "100", "avg price": str(round(q.price * 100, 4)),
                        "currency": "GBP"}])
    from invterm.portfolio.importers import parse_holdings_table

    pv = validate(parse_holdings_table(df), ds, set())
    out = ps.commit_preview(session, pv, acknowledge_warnings=True, accepted_suggestions={(1, "price_unit_pence")})
    assert out.applied_suggestions
    assert ps.active_holdings(session)[0].avg_price == pytest.approx(q.price, rel=1e-4)


def test_commit_requires_acknowledging_warnings_and_skips_errors(session, ds):
    pv = validate(parse_file(FIXTURES / "holdings_messy.csv"), ds, set())
    with pytest.raises(ps.ImportBlocked):
        ps.commit_preview(session, pv)
    out = ps.commit_preview(session, pv, acknowledge_warnings=True)
    imported = set(out.imported)
    assert "INVALID" not in imported and "TSLA" not in imported
    assert "AAPL" in imported and "MSFT" in imported
    batch = session.scalars(select(m.ImportBatch)).first()
    assert batch.status == "committed" and batch.raw_rows and batch.issues


def test_replace_mode_deactivates_missing(session, ds):
    ps.add_or_update_holding(session, "KO", 5, "USD", 60)
    df = pd.DataFrame([{"ticker": "AAPL", "shares": "1", "avg price": "100", "currency": "USD"}])
    from invterm.portfolio.importers import parse_holdings_table

    pv = validate(parse_holdings_table(df), ds, {"KO"})
    ps.commit_preview(session, pv, mode="replace", acknowledge_warnings=True)
    assert [h.ticker for h in ps.active_holdings(session)] == ["AAPL"]


def test_excel_import(tmp_path, ds):
    p = tmp_path / "h.xlsx"
    pd.DataFrame([{"Ticker": "MSFT", "Shares": 3, "Avg Cost": 300, "Currency": "USD"}]).to_excel(p, index=False)
    res = parse_file(p)
    assert res.source_type == "excel"
    assert res.rows[0].ticker == "MSFT" and res.rows[0].shares == 3 and res.rows[0].avg_price == 300


def test_screenshot_text_parse_is_flagged():
    res = parse_screenshot_text("Apple AAPL  12.5 shares  $2,375.00\nNoise line\nVOD.L Vodafone 1000 shares £720")
    assert [r.ticker for r in res.rows] == ["AAPL", "VOD.L"]
    assert res.rows[0].shares == 12.5
    assert any("OCR" in n for n in res.notes)


def test_manual_entry_validation(session):
    with pytest.raises(ValueError):
        ps.add_or_update_holding(session, "AAPL", 0, "USD", 100)
    with pytest.raises(ValueError):
        ps.add_or_update_holding(session, "AAPL", 1, "USD", -5)
    h = ps.add_or_update_holding(session, "aapl", 1, "usd", 100, category="Growth")
    assert h.ticker == "AAPL" and h.currency == "USD" and h.category_source == "user"


# ----------------------------------------------------------------------------- data service
class _Failing:
    name = "down"

    def get_quote(self, t):
        raise ProviderError("simulated outage")

    def get_history(self, t, start=None, end=None, interval="1d"):
        raise ProviderError("simulated outage")

    def get_rate(self, b, q, on=None):
        raise ProviderError("simulated outage")


class _Fixed:
    name = "fixed"

    def __init__(self, price, as_of):
        self.price, self.as_of = price, as_of

    def get_quote(self, t):
        return QuoteData(t, self.price, "USD", self.price * 0.99,
                         Provenance("fixed", utcnow(), Reliability.UNOFFICIAL, as_of=self.as_of, currency="USD"))


def test_fallback_to_second_provider(session, sample, settings):
    ds = DataService(session, [_Failing(), sample], [sample], [sample], [], settings)
    q = ds.get_quote("AAPL")
    assert q.ok and q.provenance.source == "sample"
    assert any("simulated outage" in e for e in q.errors)


def test_outage_returns_last_price_flagged_stale(session, settings, sample):
    old = utcnow() - timedelta(days=10)
    DataService(session, [_Fixed(123.0, old)], [sample], [sample], [], settings).get_quote("AAPL")
    ds = DataService(session, [_Failing()], [sample], [sample], [], settings)
    q = ds.get_quote("AAPL", max_cache_minutes=0)
    assert q.price == 123.0
    assert q.stale is True
    assert "last verified price" in q.message


def test_no_data_at_all_is_reported(session, settings, sample):
    ds = DataService(session, [_Failing()], [sample], [sample], [], settings)
    q = ds.get_quote("AAPL")
    assert not q.ok and "No price available" in q.message


def test_history_cached_and_resampled(session, ds):
    d, prov, errs = ds.get_history("MSFT", start=date(2025, 1, 1))
    assert len(d) > 200 and prov.reliability == Reliability.SAMPLE
    assert session.query(m.PriceBar).filter_by(ticker="MSFT").count() == len(d)
    w, _, _ = ds.get_history("MSFT", start=date(2025, 1, 1), interval="1wk", refresh=False)
    assert len(w) < len(d) / 4


def test_fundamentals_snapshot_persisted(session, ds):
    f, errs = ds.get_fundamentals("AAPL")
    assert f is not None and f.latest("revenue") > 0
    assert session.query(m.FundamentalsSnapshot).count() == 1
    assert session.get(m.Security, "AAPL").sector is not None
    f2, _ = ds.get_fundamentals("AAPL")
    assert session.query(m.FundamentalsSnapshot).count() == 1  # served from cache
    assert f2.latest("revenue") == pytest.approx(f.latest("revenue"))


def test_fx_stale_fallback(session, sample, settings):
    ok = DataService(session, [sample], [sample], [sample], [], settings)
    r = ok.fx_rate("USD", "GBP")
    # a rate fetched moments ago is reused; age it past the reuse window so the outage is actually hit
    from datetime import datetime, timedelta, timezone
    from invterm.db import models as m
    from invterm.providers import service as svc

    session.flush()
    for row in session.query(m.FxRate):
        row.retrieved_at = datetime.now(timezone.utc) - timedelta(hours=3)
    session.flush()
    svc.reset_caches()
    bad = DataService(session, [sample], [sample], [_Failing()], [], settings)
    r2 = bad.fx_rate("USD", "GBP")
    assert r2.rate == pytest.approx(r.rate)
    assert any("STALE" in n for n in r2.provenance.notes)


def test_portfolio_valuation_in_gbp(session, ds):
    ps.add_or_update_holding(session, "AAPL", 10, "USD", 100.0)
    ps.add_or_update_holding(session, "SAP.DE", 5, "EUR", 150.0)
    ps.add_or_update_holding(session, "VOD.L", 100, "GBP", None)
    ps.set_cash(session, "GBP", 1000)
    ps.set_cash(session, "USD", 500)
    v = value_portfolio(session, ds)
    aapl = v.holdings.set_index("ticker").loc["AAPL"]
    assert aapl["value_base"] == pytest.approx(aapl["market_value"] * 0.79)
    assert v.cash_base == pytest.approx(1000 + 500 * 0.79)
    assert v.total_base == pytest.approx(v.invested_base + v.cash_base)
    assert v.holdings["allocation_pct"].sum() + v.cash_base / v.total_base * 100 == pytest.approx(100)
    assert any("VOD.L" in i and "average purchase price missing" in i for i in v.issues)
    assert v.uses_sample_data


def test_no_trade_execution_code_exists():
    """Guardrail: the codebase must not contain broker order or credential code."""
    import pathlib
    import re

    root = pathlib.Path(__file__).parents[1] / "invterm"
    banned = re.compile(r"place_order|submit_order|execute_trade|revolut_password|otp_code|login_revolut", re.I)
    hits = [str(p) for p in root.rglob("*.py") if banned.search(p.read_text())]
    assert hits == []
