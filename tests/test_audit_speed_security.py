"""Speed and security audit, 25 December 2026: one test per fix."""
from __future__ import annotations

import plistlib
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest


# --------------------------------------------------------------------------- security
def test_no_secret_setting_can_reach_a_launchd_file(tmp_path, monkeypatch):
    from invterm.config import Settings
    from invterm.jobs import scheduler as sch
    from invterm.mac import install

    names = Settings.secret_env_names()
    assert {"INVTERM_TELEGRAM_BOT_TOKEN", "INVTERM_SMTP_PASSWORD", "INVTERM_NTFY_TOPIC",
            "INVTERM_OPENSKY_CLIENT_SECRET", "INVTERM_ANTHROPIC_API_KEY"} <= names
    for n in names:
        monkeypatch.setenv(n, "do-not-write-me")
    monkeypatch.setenv("INVTERM_DATA_DIR", "/x/var")
    for raw in (sch.launchd_plist("daily", sch.SCHEDULE[0][1], tmp_path, tmp_path),
                install.ticker_plist(tmp_path, tmp_path, python="/p")):
        assert b"do-not-write-me" not in raw
        assert plistlib.loads(raw)["EnvironmentVariables"]["INVTERM_DATA_DIR"] == "/x/var"


def test_data_folder_and_env_file_are_private(settings, tmp_path, monkeypatch):
    from invterm import config

    settings.data_dir.chmod(0o755)
    settings.ensure_dirs()
    assert settings.data_dir.stat().st_mode & 0o777 == 0o700
    env = tmp_path / ".env"
    monkeypatch.setattr(config, "env_file", lambda: env)
    config.save_env({"INVTERM_FINNHUB_API_KEY": "abc"})
    assert env.stat().st_mode & 0o777 == 0o600 and env.read_text() == "INVTERM_FINNHUB_API_KEY=abc\n"


def test_advisor_key_command_keeps_other_settings(settings, tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from invterm import cli, config

    env = tmp_path / ".env"
    env.write_text("INVTERM_MAP_CONTACT=a\nINVTERM_ANTHROPIC_API_KEY=old\n")
    monkeypatch.setattr(config, "env_file", lambda: env)
    key = "sk-ant-" + "x" * 40
    r = CliRunner().invoke(cli.app, ["advisor-key"], input=key + "\n")
    assert r.exit_code == 0 and key not in r.output
    assert env.read_text() == f"INVTERM_MAP_CONTACT=a\nINVTERM_ANTHROPIC_API_KEY={key}\n"


def test_pictures_in_outside_text_become_links():
    from invterm.app.theme import no_images, no_images_stream

    bad = "Buy! ![x](https://evil.example/?total=1) done!"
    assert no_images(bad) == "Buy! [x](https://evil.example/?total=1) done!" and no_images(None) == ""
    for size in (1, 2, 5):
        pieces = [bad[i:i + size] for i in range(0, len(bad), size)]
        assert "".join(no_images_stream(pieces)) == no_images(bad)


def test_only_web_links_are_stored_from_feeds(session):
    from invterm.db import models as m
    from invterm.research.news import _store_articles

    def art(url):
        return SimpleNamespace(ticker=None, title="t", url=url, publisher=None, published_at=None, category=None,
                               verification="reported", source="rss:x", summary=None)

    assert _store_articles(session, [art("javascript:alert(1)"), art("file:///etc/passwd"), art(None),
                                     art("https://ok.example/a")]) == 1
    assert [n.url for n in session.query(m.NewsItem)] == ["https://ok.example/a"]


def test_an_answer_stopped_half_way_still_counts_towards_the_cap():
    from invterm.advisor import core as A

    class Stream:
        current_message_snapshot = SimpleNamespace(usage=SimpleNamespace(
            input_tokens=3000, output_tokens=1, cache_read_input_tokens=0, cache_creation_input_tokens=0))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        @property
        def text_stream(self):
            yield "word " * 60
            yield "never read"

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=lambda **kw: Stream())))
    box: dict = {}
    reply = A.stream_answer([{"role": "user", "content": "x"}], "low", client, box)
    next(reply)
    reply.close()  # what leaving the page does
    assert "answer" not in box and box["partial"]["input"] == 3000 and box["partial"]["output"] == 100
    assert A.cost_usd(box["partial"]) > 0


# --------------------------------------------------------------------------- speed
def test_a_source_that_is_down_is_not_asked_on_every_click(monkeypatch):
    from invterm.terminal import security as sec

    monkeypatch.setattr(sec, "_CACHE", {})
    calls = []

    @sec.ttl_cache(60, failure_seconds=60)
    def down():
        calls.append(1)
        raise ValueError("no answer")

    @sec.ttl_cache(60)
    def plain():
        calls.append(1)
        raise ValueError("no answer")

    for _ in range(3):
        with pytest.raises(Exception, match="no answer"):
            down()
    assert len(calls) == 1
    key = next(iter(sec._CACHE))
    sec._CACHE[key] = (time.time() - 61, *sec._CACHE[key][1:])
    with pytest.raises(ValueError):
        down()                                      # asked again once the pause is over
    calls.clear()
    for _ in range(2):
        with pytest.raises(ValueError):
            plain()                                 # other sources: failures are still never kept
    assert len(calls) == 2


def test_answer_cache_does_not_grow_for_ever(monkeypatch):
    from invterm.terminal import security as sec

    monkeypatch.setattr(sec, "_CACHE", {})
    f = sec.ttl_cache(60)(lambda i: i)
    for i in range(sec._CACHE_MAX * 2):
        f(i)
    assert len(sec._CACHE) <= sec._CACHE_MAX and f(sec._CACHE_MAX * 2 - 1) == sec._CACHE_MAX * 2 - 1


def test_board_is_refreshed_behind_the_page_one_at_a_time(engine, monkeypatch):
    from invterm.terminal import monitor as M

    gate, calls = threading.Event(), []

    def slow(s, held):
        calls.append(held)
        assert gate.wait(5)

    monkeypatch.setattr(M, "refresh_monitor", slow)
    assert M.refresh_in_background(engine, ["AAPL"]) is True
    assert M.refresh_in_background(engine, ["AAPL"]) is False   # joined, not doubled
    gate.set()
    for _ in range(100):
        if not M._refreshing.locked():
            break
        time.sleep(0.02)
    assert calls == [["AAPL"]] and not M._refreshing.locked()


@pytest.mark.parametrize("age_min, live, behind", [(5, True, True), (5, False, False), (45, True, False)])
def test_live_page_draws_the_stored_board_at_once(engine, monkeypatch, age_min, live, behind):
    from invterm.app.pages import terminal as T
    from invterm.db import models as m
    from invterm.db.session import session_scope
    from invterm.terminal import monitor as M

    with session_scope(engine) as s:
        s.add(m.MarketSnapshot(source="yahoo", errors=[], taken_at=datetime.now(timezone.utc) - timedelta(minutes=age_min),
                               rows=[{"group": "US", "label": "S&P", "ticker": "^GSPC", "unit": "", "last": 1.0}]))
    fetched, queued = [], []
    monkeypatch.setattr(T, "get_settings", lambda: SimpleNamespace(offline=False))
    monkeypatch.setattr(M, "yahoo_batch", lambda syms: ({}, ["down"]))
    monkeypatch.setattr(M, "default_fetcher", lambda: lambda syms: (fetched.append(1), ({}, ["down"]))[1])
    monkeypatch.setattr(M, "refresh_in_background", lambda e, held: queued.append(held))
    d = T._load(0.5, live=live)
    assert len(d["board"]) == 1
    if behind:
        assert not fetched and queued
    else:
        assert fetched                             # live off, or a board over half an hour old: wait for new prices


def test_job_keeps_the_mac_awake_only_while_it_runs(monkeypatch):
    from invterm.jobs import awake

    started = []

    class Proc:
        def __init__(self, cmd, **kw):
            self.cmd, self.ended = cmd, False
            started.append(self)

        def terminate(self):
            self.ended = True

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(awake.subprocess, "Popen", Proc)
    monkeypatch.setattr(awake.platform, "system", lambda: "Linux")
    with awake.keep_awake():
        assert not started
    monkeypatch.setattr(awake.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(awake.os.path, "exists", lambda p: True)
    with pytest.raises(ValueError):
        with awake.keep_awake():
            assert started[0].cmd[:2] == [awake.CAFFEINATE, "-i"] and not started[0].ended
            raise ValueError
    assert started[0].ended
