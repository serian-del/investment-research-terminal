"""The app, the CLI and the scheduler share one SQLite file: a cache write must not hold the write lock
for the rest of a page render, and the CLI must explain a locked database instead of hanging."""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.exc import OperationalError


def _other_writer(db_path):
    """A second connection that refuses to wait: any write lock still held makes it fail at once."""
    c = sqlite3.connect(str(db_path), timeout=0)
    c.execute("PRAGMA busy_timeout=0")
    return c


def test_quote_write_releases_the_lock_before_the_page_ends(ds, session, settings):
    ds.get_quote("GOOGL")  # stores a quote row inside the page's session
    other = _other_writer(settings.db_path)
    try:
        other.execute("INSERT INTO settings (key, value, updated_at) VALUES ('lock_probe', '1', '2026-01-01')")  # would raise "locked"
        other.commit()
    finally:
        other.close()


def test_history_write_releases_the_lock(ds, session, settings):
    bars, _, _ = ds.get_history("GOOGL", start=date.today() - timedelta(days=120))
    assert len(bars) > 50
    other = _other_writer(settings.db_path)
    try:
        other.execute("INSERT INTO settings (key, value, updated_at) VALUES ('lock_probe2', '1', '2026-01-01')")
        other.commit()
    finally:
        other.close()


def test_pending_user_write_still_blocks_as_expected(session, settings):
    """Sanity check of the probe: a write the session has not committed does hold the lock."""
    from invterm.db.session import set_setting

    set_setting(session, "probe_pending", {"x": 1})
    session.flush()
    other = _other_writer(settings.db_path)
    try:
        with pytest.raises(sqlite3.OperationalError):
            other.execute("INSERT INTO settings (key, value, updated_at) VALUES ('lock_probe3', '1', '2026-01-01')")
    finally:
        other.close()
    session.rollback()


def test_cli_explains_a_locked_database(monkeypatch, capsys):
    from invterm import cli

    def boom():
        raise OperationalError("INSERT", {}, Exception("database is locked"))

    monkeypatch.setattr(cli, "app", boom)
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
    assert "app is open" in capsys.readouterr().err


def test_cli_busy_timeout_is_short():
    from invterm import cli

    assert cli.CLI_BUSY_TIMEOUT_S <= 10


def test_after_hours_price_counts_until_the_next_session():
    """Revolut shows Friday's after-hours price all weekend; a pre-market bar only counts on its own day."""
    from invterm.providers.yahoo import extended_session

    ny = ZoneInfo("America/New_York")
    now = datetime.now(ny)
    last_friday = now - timedelta(days=(now.weekday() - 4) % 7 or 7)
    friday_post = last_friday.replace(hour=19, minute=59)
    assert extended_session("GOOGL", friday_post) == "post"
    assert extended_session("CSP1.L", friday_post) is None
    yesterday_pre = (now - timedelta(days=1)).replace(hour=8, minute=0)
    if yesterday_pre.weekday() < 5:
        assert extended_session("GOOGL", yesterday_pre) is None
    assert extended_session("GOOGL", last_friday.replace(hour=12, minute=0)) is None


def test_live_fx_source_never_answers_for_a_past_date():
    from invterm.providers.base import ProviderError
    from invterm.providers.service import _LatestOnly

    class Fake:
        name = "fake"

        def get_rate(self, base, quote, on=None):
            from invterm.providers.base import FxQuote, Provenance, Reliability
            from invterm.providers.service import utcnow

            return FxQuote(base, quote, 0.77, date.today(), Provenance("fake", utcnow(), Reliability.UNOFFICIAL))

    live = _LatestOnly(Fake())
    assert live.get_rate("USD", "GBP").rate == 0.77
    with pytest.raises(ProviderError):
        live.get_rate("USD", "GBP", date(2026, 1, 2))
