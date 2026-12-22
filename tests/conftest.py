from __future__ import annotations

from datetime import date

import pytest

from invterm.config import Settings
from invterm.db.session import dispose_engines, get_engine, init_db, session_scope
from invterm.providers.sample import SampleProvider
from invterm.providers.service import DataService

FIXTURES = __import__("pathlib").Path(__file__).parent / "fixtures"


@pytest.fixture()
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("INVTERM_DATA_DIR", str(tmp_path / "var"))
    monkeypatch.setenv("INVTERM_OFFLINE", "true")
    monkeypatch.setenv("INVTERM_HTTP_RETRIES", "0")
    from invterm.providers import http as _http

    _http.reset_breakers()
    from invterm import config

    config.reset_settings_cache()
    from invterm.providers import service as _svc

    _svc.reset_caches()
    s = config.get_settings()
    s.ensure_dirs()
    yield s
    config.reset_settings_cache()


@pytest.fixture()
def engine(settings):
    eng = init_db(get_engine(settings.db_path))
    yield eng
    dispose_engines()


@pytest.fixture()
def session(engine):
    with session_scope(engine) as s:
        yield s


@pytest.fixture()
def sample():
    return SampleProvider(end=date(2026, 11, 27))


@pytest.fixture()
def ds(session, sample, settings):
    return DataService(session, [sample], [sample], [sample], [], settings)
