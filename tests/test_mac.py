"""Mac ticker and app: the data feed, the wording, the tape page, the installer files, and the AppKit
controller run against stand-in AppKit modules (the real ones only exist on macOS)."""
from __future__ import annotations

import io
import json
import plistlib
import struct
import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

SNAP = {
    "as_of": "2026-12-05T12:15:40+00:00", "base": "GBP", "total": 5200.4, "day_change": -145.6, "day_pct": -2.72,
    "cash": 250.75, "unrealised": 312.5, "unrealised_pct": 6.39, "issues": [], "sample": False, "headline": None,
    "holdings": [
        {"symbol": "GOOGL", "name": "Alphabet", "price": 125.5, "ccy": "USD", "day_pct": -6.25, "value": 2425.0,
         "day_change": -161.7, "return_pct": 4.6, "stale": False, "note": "after hours"},
        {"symbol": "CSP1.L", "name": "Vanguard S&P 500", "price": 105.2, "ccy": "GBP", "day_pct": 0.31, "value": 2524.65,
         "day_change": 7.8, "return_pct": 8.2, "stale": False, "note": None}],
    "markets": [{"label": "S&P 500", "symbol": "^GSPC", "price": 7297.07, "ccy": "USD", "day_pct": -1.5,
                 "stale": False, "dp": 2},
                {"label": "GBP/USD", "symbol": "GBPUSD=X", "price": 1.29658, "ccy": "USD", "day_pct": 0.0,
                 "stale": False, "dp": 4}],
    "watching": [],
}


# --------------------------------------------------------------------------- wording
def test_menu_bar_text_names_the_headline_holding_and_the_total():
    from invterm.mac import feed

    text = "".join(t for t, _ in feed.menubar_segments(SNAP))
    assert text == "GOOGL 125.50 ▼6.2%  £5,200 ▼2.7%"
    roles = [r for _, r in feed.menubar_segments(SNAP)]
    assert roles.count("down") == 2
    assert "".join(t for t, _ in feed.menubar_segments(SNAP, short=True)) == "£5,200 ▼2.7%"
    assert feed.menubar_segments(None)[0][1] == "muted"
    picked = feed.headline_holding({**SNAP, "headline": "csp1.l"})
    assert picked["symbol"] == "CSP1.L"


def test_dropdown_lists_every_holding_cash_and_markets():
    from invterm.mac import feed

    rows = feed.menu_rows(SNAP)
    text = ["".join(t for t, _ in r["segments"]) for r in rows if r["kind"] != "sep"]
    assert text[0].startswith("Portfolio") and "£5,200.40" in text[0] and "-£145.60 today" in text[0]
    assert any(t.startswith("GOOGL") and "$125.50" in t and "after hours" in t for t in text)
    assert any(t.startswith("CSP1.L") and "▲0.3%" in t for t in text)
    assert any(t.startswith("Cash") and "£250.75" in t for t in text)
    assert any("GBP/USD" in t and "1.2966" in t for t in text)
    assert any(t.startswith("Updated") for t in text)
    assert feed.menu_rows(None)[0]["segments"][0][0].startswith("Loading")


def test_strip_items_and_page():
    from invterm.mac import feed

    items = feed.strip_items(SNAP)
    assert [i["id"] for i in items] == ["h:GOOGL", "h:CSP1.L", "total", "m:^GSPC", "m:GBPUSD=X"]
    assert items[0] == {"id": "h:GOOGL", "k": "GOOGL", "own": True, "p": "$125.50", "c": "▼6.2%", "d": "down",
                        "tag": "AH", "stale": False}
    assert items[1]["k"] == "CSP1" and items[1]["d"] == "up"
    assert items[2]["p"] == "£5,200.40" and items[2]["tag"] == "-£145.60 today"
    assert items[4]["d"] == "flat"
    html = feed.strip_html(SNAP)
    assert "__" not in html.replace("__before", "")  # every placeholder was filled in
    assert "window.setItems" in html and "h:GOOGL" in html and "<script src" not in html and "http" not in html
    assert json.loads(feed.strip_js(SNAP)[len("window.setItems("):-2])[0]["k"] == "GOOGL"
    assert feed.strip_items(None) == []


def test_snapshot_uses_the_portfolio_valuation(settings, engine):
    from invterm.db.session import session_scope
    from invterm.mac import feed
    from invterm.portfolio.service import add_or_update_holding, set_cash

    with session_scope(engine) as s:
        add_or_update_holding(s, "AAPL", 3, "USD", avg_price=100.0, account="GIA")
        add_or_update_holding(s, "MSFT", 1, "USD", avg_price=100.0, account="GIA")
        set_cash(s, "GBP", 50.0, account="GIA")
    snap = feed.snapshot(offline=True)
    assert snap["sample"] is True and snap["base"] == "GBP"
    assert {h["symbol"] for h in snap["holdings"]} == {"AAPL", "MSFT"}
    assert snap["holdings"][0]["value"] >= snap["holdings"][1]["value"]  # largest first
    assert snap["cash"] == pytest.approx(50.0)
    assert snap["total"] == pytest.approx(sum(h["value"] for h in snap["holdings"]) + 50.0)
    assert feed.strip_items(snap)[-1]["id"].startswith(("m:", "total"))
    json.dumps(snap)  # everything in it can be sent to the strip


# --------------------------------------------------------------------------- installer files
def test_icon_files_are_valid():
    from invterm.mac import install

    png = install.icon_png(128)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    w, h = struct.unpack(">II", png[16:24])
    assert (w, h) == (128, 128)
    icns = install.icon_icns()
    assert icns[:4] == b"icns" and struct.unpack(">I", icns[4:8])[0] == len(icns)
    kinds, pos = [], 8
    while pos < len(icns):
        kind, size = icns[pos:pos + 4].decode(), struct.unpack(">I", icns[pos + 4:pos + 8])[0]
        assert icns[pos + 8:pos + 16] == b"\x89PNG\r\n\x1a\n"
        kinds.append(kind)
        pos += size
    assert kinds == ["ic07", "ic08", "ic09", "ic10"]
    pil = pytest.importorskip("PIL.Image")
    img = pil.open(io.BytesIO(png)).convert("RGBA")
    assert img.getpixel((0, 0))[3] == 0 and img.getpixel((64, 30))[3] == 255  # clear corners, solid tile


def test_app_bundle_layout(tmp_path, settings):
    from invterm.mac import APP_NAME, install

    work = tmp_path / "my project"
    work.mkdir()
    bundle = install.build_app_bundle(work, tmp_path / "logs", python="/opt/py thon/bin/python", dest=tmp_path / "Apps")
    assert bundle.name == f"{APP_NAME}.app"
    info = plistlib.loads((bundle / "Contents" / "Info.plist").read_bytes())
    assert info["CFBundleName"] == APP_NAME and info["CFBundleExecutable"] == install.EXECUTABLE
    assert info["CFBundleIconFile"] == "AppIcon" and info["CFBundlePackageType"] == "APPL"
    launcher = bundle / "Contents" / "MacOS" / install.EXECUTABLE
    assert launcher.stat().st_mode & 0o111
    text = launcher.read_text()
    assert text.startswith("#!/bin/zsh\n")
    assert f"cd '{work}'" in text and "exec '/opt/py thon/bin/python' -m invterm.mac.app" in text
    assert (bundle / "Contents" / "Resources" / "AppIcon.icns").read_bytes()[:4] == b"icns"
    install.build_app_bundle(work, tmp_path / "logs", python="/usr/bin/python3", dest=tmp_path / "Apps")  # rebuild


def test_ticker_agent_starts_at_login_and_holds_no_secrets(tmp_path, monkeypatch):
    from invterm.mac import TICKER_LABEL, install

    monkeypatch.setenv("INVTERM_FINNHUB_API_KEY", "secret-key")
    monkeypatch.setenv("INVTERM_TELEGRAM_BOT_TOKEN", "secret-token")
    monkeypatch.setenv("INVTERM_DATA_DIR", str(tmp_path / "var"))
    pl = plistlib.loads(install.ticker_plist(tmp_path, tmp_path / "logs", python="/venv/bin/python"))
    assert pl["Label"] == TICKER_LABEL and pl["RunAtLoad"] is True
    assert pl["ProgramArguments"] == ["/venv/bin/python", "-m", "invterm.mac.ticker", "--login"]
    assert pl["KeepAlive"] == {"SuccessfulExit": False}  # restarts after a crash, not after Quit
    assert pl["LimitLoadToSessionType"] == "Aqua"
    assert "secret" not in json.dumps(pl) and pl["EnvironmentVariables"]["INVTERM_DATA_DIR"]


def test_install_explains_itself_off_the_mac(monkeypatch, tmp_path):
    from invterm.mac import install

    monkeypatch.setattr(install, "is_mac", lambda: False)
    assert "macOS" in install.install(tmp_path, tmp_path)[0]
    monkeypatch.setattr(install, "is_mac", lambda: True)
    monkeypatch.setattr(install, "missing_modules", lambda: ["pywebview"])
    out = install.install(tmp_path, tmp_path)
    assert "pywebview" in out[0] and 'pip install -e ".[mac]"' in out[1]
    monkeypatch.setattr(install, "is_mac", lambda: False)
    assert any(line.startswith("Mac packages") for line in install.status(tmp_path))


# --------------------------------------------------------------------------- app window helpers
def test_app_server_command_and_reuse(monkeypatch):
    from invterm.mac import app

    cmd = app.server_command(8502)
    assert cmd[1:4] == ["-m", "streamlit", "run"] and cmd[4].endswith("app.py")
    assert cmd[cmd.index("--server.port") + 1] == "8502" and cmd[cmd.index("--server.address") + 1] == "127.0.0.1"
    monkeypatch.setattr(app, "is_terminal", lambda port, timeout=1.0: port == 8501)
    assert app.ensure_server() == ("http://127.0.0.1:8501", None)  # a running terminal is reused, not restarted
    app.stop_server(None)


# --------------------------------------------------------------------------- AppKit controller
@pytest.fixture()
def fake_appkit(monkeypatch, settings):
    """Stand-ins for the macOS frameworks: every AppKit object is a recording mock."""
    rect = lambda x, y, w, h: SimpleNamespace(origin=SimpleNamespace(x=x, y=y), size=SimpleNamespace(width=w, height=h))  # noqa: E731

    class NSObject:
        @classmethod
        def alloc(cls):
            return cls.__new__(cls)

        def init(self):
            return self

    appkit = MagicMock(name="AppKit")
    screen = MagicMock()
    screen.visibleFrame.return_value = rect(0.0, 70.0, 1470.0, 860.0)
    screen.frame.return_value = rect(0.0, 0.0, 1470.0, 956.0)
    appkit.NSScreen.mainScreen.return_value = screen
    appkit.NSScreen.screens.return_value = [screen]
    foundation = types.SimpleNamespace(NSMakeRect=rect, NSNotificationCenter=MagicMock(), NSObject=NSObject,
                                       NSTimer=MagicMock())
    helper = types.SimpleNamespace(callAfter=lambda fn, *a: fn(*a), callLater=lambda delay, fn, *a: None,
                                   runEventLoop=lambda: None)
    for name, mod in (("AppKit", appkit), ("Foundation", foundation), ("WebKit", MagicMock(name="WebKit")),
                      ("objc", types.SimpleNamespace(super=super)),
                      ("PyObjCTools", types.SimpleNamespace(AppHelper=helper)), ("PyObjCTools.AppHelper", helper)):
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.delitem(sys.modules, "invterm.mac.ticker", raising=False)
    import invterm.mac.ticker as ticker

    class Now:  # run the "background" refresh straight away
        def __init__(self, target, **_):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(ticker.threading, "Thread", Now)
    monkeypatch.setattr(ticker.feed, "snapshot", lambda: dict(SNAP))
    yield ticker
    sys.modules.pop("invterm.mac.ticker", None)


def test_ticker_controller_builds_menu_and_strip(fake_appkit):
    ticker = fake_appkit
    t = ticker.Ticker()
    assert t.snap["total"] == SNAP["total"] and t.error is None and t._busy is False
    assert t.panel is not None and t.web is not None
    t.panel.setLevel_.assert_called_with(ticker.LEVEL_STATUS)
    behaviour = t.panel.setCollectionBehavior_.call_args[0][0]
    assert behaviour & ticker.ALL_SPACES and behaviour & ticker.FULLSCREEN_AUX  # every Space, over full screen
    t.panel.orderFrontRegardless.assert_called()
    js = t.web.evaluateJavaScript_completionHandler_.call_args[0][0]
    assert js.startswith("window.setItems(") and "GOOGL" in js
    titles = [c.args[0] for c in ticker.NSMenuItem.alloc.return_value.initWithTitle_action_keyEquivalent_.call_args_list]
    for wanted in ("Refresh now", "Open terminal", "Show sliding ticker strip", "Strip at top of screen",
                   "Short menu bar text", "Pause sliding", "Sliding speed: normal", "Fast"):
        assert wanted in titles
    assert any(x.startswith("GOOGL") for x in titles)
    # bottom of the visible screen by default, full width
    frame = ticker.NSPanel.alloc.return_value.initWithContentRect_styleMask_backing_defer_.call_args[0][0]
    assert (frame.origin.y, frame.size.width, frame.size.height) == (70.0, 1470.0, float(ticker.feed.STRIP_HEIGHT))


def test_ticker_controller_options_are_remembered(fake_appkit):
    ticker = fake_appkit
    t = ticker.Ticker()
    t.place_strip("top")
    top = t.panel.setFrame_display_.call_args[0][0]
    assert top.origin.y == 70.0 + 860.0 - ticker.feed.STRIP_HEIGHT
    assert ticker.load_prefs()["pos"] == "top"
    t.toggle_strip()
    t.panel.orderOut_.assert_called()
    assert ticker.load_prefs()["strip"] is False
    t.toggle_short()
    assert ticker.load_prefs()["short"] is True
    t.panel.frame.return_value = SimpleNamespace(origin=SimpleNamespace(x=10.0, y=300.0),
                                                 size=SimpleNamespace(width=900.0, height=26.0))
    t.strip_moved()
    assert ticker.load_prefs()["pos"] == "custom" and ticker.load_prefs()["frame"] == [10.0, 300.0, 900.0, 26.0]
    t.screens_changed()  # still on a screen: left where it was
    assert ticker.load_prefs()["pos"] == "custom"
    # the menu actions reach the controller
    t.target.refresh_(None)
    t.target.stripBottom_(None)
    assert ticker.load_prefs()["pos"] == "bottom"


def test_ticker_keeps_last_prices_when_a_refresh_fails(fake_appkit, monkeypatch):
    ticker = fake_appkit
    t = ticker.Ticker()

    def boom():
        raise RuntimeError("database is locked")

    monkeypatch.setattr(ticker.feed, "snapshot", boom)
    t.refresh()
    assert t.snap["total"] == SNAP["total"] and "busy" in t.error and t._busy is False


def test_strip_pauses_only_when_asked_and_speed_can_change():
    from invterm.mac import feed

    html = feed.strip_html(SNAP)
    assert ":hover" not in html  # the pointer passing over the strip must never stop it
    assert "PAUSED · CLICK TO RESUME" in html and "window.setPaused(false)" in html
    assert f"SPEED = {feed.SPEEDS['normal']}" in html
    fast = feed.strip_html(SNAP, speed="very fast", paused=True)
    assert f"SPEED = {feed.SPEEDS['very fast']}" in fast and "window.setPaused(true)" in fast
    assert feed.speed_px("FAST") == feed.SPEEDS["fast"] and feed.speed_px("warp") == feed.SPEEDS["normal"]
    assert feed.speed_js("slow") == f"window.setSpeed({feed.SPEEDS['slow']});"
    assert feed.paused_js(True) == "window.setPaused(true);" and feed.paused_js(False) == "window.setPaused(false);"


def test_ticker_pause_and_speed_from_the_menu(fake_appkit):
    ticker = fake_appkit
    t = ticker.Ticker()
    run = t.web.evaluateJavaScript_completionHandler_
    t.target.togglePause_(None)
    assert run.call_args[0][0] == "window.setPaused(true);" and ticker.load_prefs()["paused"] is True
    titles = [c.args[0] for c in ticker.NSMenuItem.alloc.return_value.initWithTitle_action_keyEquivalent_.call_args_list]
    assert "Resume sliding (paused now)" in titles
    t.toggle_pause()
    assert run.call_args[0][0] == "window.setPaused(false);" and ticker.load_prefs()["paused"] is False
    # the strip itself was clicked: the saved choice follows what it reports
    t.target.userContentController_didReceiveScriptMessage_(None, SimpleNamespace(body=lambda: "paused"))
    assert ticker.load_prefs()["paused"] is True
    t.target.setSpeed_(SimpleNamespace(representedObject=lambda: "fast"))
    assert run.call_args[0][0] == f"window.setSpeed({ticker.feed.SPEEDS['fast']});"
    assert ticker.load_prefs()["speed"] == "fast"
    t.set_speed("ludicrous")  # unknown names are ignored
    assert ticker.load_prefs()["speed"] == "fast"
    # a restart opens the strip at the saved speed, still paused
    t2 = ticker.Ticker()
    html = t2.web.loadHTMLString_baseURL_.call_args[0][0]
    assert f"SPEED = {ticker.feed.SPEEDS['fast']}" in html and "window.setPaused(true)" in html


def test_ticker_stays_off_at_login_when_switched_off(fake_appkit, monkeypatch):
    ticker = fake_appkit
    from invterm.mac.prefs import set_pref

    made = []
    monkeypatch.setattr(ticker, "Ticker", lambda: made.append(1) or SimpleNamespace(app=SimpleNamespace(run=lambda: None)))
    set_pref("enabled", False)
    ticker.main(["--login"])
    assert made == []  # launchd started it at login, but it was switched off: it leaves again
    ticker.main([])    # started by hand: runs regardless
    assert made == [1]
    set_pref("enabled", True)
    ticker.main(["--login"])
    assert made == [1, 1]


def test_switching_the_ticker_on_and_off(monkeypatch, tmp_path, settings):
    from invterm.mac import install as mi
    from invterm.mac.prefs import load_prefs

    calls, state = [], {"running": False}

    def fake_run(cmd, **_):
        calls.append(cmd[:2])
        if cmd[:2] == ["launchctl", "load"]:
            state["running"] = True
        elif cmd[:2] == ["launchctl", "unload"]:
            state["running"] = False
        out = '{ "PID" = 4242; }' if state["running"] else ""
        return SimpleNamespace(returncode=0 if (cmd[1] != "list" or state["running"]) else 113, stdout=out, stderr="")

    monkeypatch.setattr(mi, "is_mac", lambda: True)
    monkeypatch.setattr(mi, "missing_modules", lambda: [])
    monkeypatch.setattr(mi, "agent_path", lambda: tmp_path / "LaunchAgents" / "com.invterm.ticker.plist")
    monkeypatch.setattr(mi.subprocess, "run", fake_run)
    assert mi.ticker_running() is False
    ok, note = mi.start_ticker(tmp_path, tmp_path / "logs")
    assert ok and note == "on" and mi.ticker_running() and load_prefs()["enabled"] is True
    assert ["launchctl", "unload"] in calls and ["launchctl", "load"] in calls
    plist = plistlib.loads(mi.agent_path().read_bytes())
    assert plist["ProgramArguments"][-1] == "--login"
    ok, note = mi.stop_ticker()
    assert ok and note == "off" and not mi.ticker_running() and load_prefs()["enabled"] is False
    assert mi.agent_path().exists()  # still installed: the switch only turns it off
    # missing packages: a plain explanation, nothing started
    monkeypatch.setattr(mi, "missing_modules", lambda: ["pywebview"])
    ok, note = mi.start_ticker(tmp_path, tmp_path / "logs")
    assert not ok and "pip install" in note


def test_sidebar_switch_follows_and_controls_the_ticker(monkeypatch, settings):
    from streamlit.testing.v1 import AppTest

    from invterm.mac import install as mi

    state = {"running": False, "calls": []}
    monkeypatch.setattr(mi, "is_mac", lambda: True)
    monkeypatch.setattr(mi, "missing_modules", lambda: [])
    monkeypatch.setattr(mi, "ticker_running", lambda: state["running"])

    def start(*_a, **_k):
        state["calls"].append("start")
        state["running"] = True
        return True, "on"

    def stop():
        state["calls"].append("stop")
        state["running"] = False
        return True, "off"

    monkeypatch.setattr(mi, "start_ticker", start)
    monkeypatch.setattr(mi, "stop_ticker", stop)

    def page():
        from invterm.app import ui

        ui.desktop_ticker_switch()

    at = AppTest.from_function(page).run()
    assert not at.exception and at.sidebar.toggle[0].label == "Desktop ticker" and at.sidebar.toggle[0].value is False
    at.sidebar.toggle[0].set_value(True).run()
    assert state["calls"] == ["start"] and at.sidebar.toggle[0].value is True
    state["running"] = False  # quit from the ticker's own menu: the switch shows it as off on the next run
    at.run()
    assert at.sidebar.toggle[0].value is False
    at.sidebar.toggle[0].set_value(True).run()
    at.sidebar.toggle[0].set_value(False).run()
    assert state["calls"] == ["start", "start", "stop"]
    # off the Mac there is no switch at all
    monkeypatch.setattr(mi, "is_mac", lambda: False)
    assert len(AppTest.from_function(page).run().sidebar.toggle) == 0


# --------------------------------------------------------------------------- one window at a time
def test_only_one_terminal_window_and_a_second_launch_brings_it_forward(tmp_path):
    import threading

    from invterm.mac import app

    first = app.claim_single_instance(tmp_path)
    assert first is not None
    shown = threading.Event()
    first.listen(shown.set)
    assert app.claim_single_instance(tmp_path) is None  # a second launch does not get its own window
    assert app.ask_open_window_to_show(tmp_path, wait=1.0)
    assert shown.wait(2.0)
    first.release()
    again = app.claim_single_instance(tmp_path)  # once the window closes the app opens normally again
    assert again is not None
    again.release()


def test_second_launch_exits_without_opening_a_window(tmp_path, monkeypatch):
    from invterm.mac import app

    holder = app.claim_single_instance(tmp_path)
    calls = []
    holder.listen(lambda: calls.append("show"))
    monkeypatch.setattr("invterm.config.get_settings", lambda: SimpleNamespace(
        data_dir=tmp_path, ensure_dirs=lambda: None))
    monkeypatch.setattr("invterm.logging_setup.setup_logging", lambda: None)
    monkeypatch.setitem(sys.modules, "webview", None)  # would raise ImportError if main tried to open a window
    app.main()
    import time

    deadline = time.time() + 2
    while not calls and time.time() < deadline:
        time.sleep(0.05)
    assert calls == ["show"]
    holder.release()


def test_no_answer_from_a_window_that_is_still_starting(tmp_path):
    from invterm.mac import app

    holder = app.claim_single_instance(tmp_path)  # holds the lock but has no listener yet
    assert app.ask_open_window_to_show(tmp_path, wait=0.3) is False
    holder.release()
