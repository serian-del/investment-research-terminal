"""The always-visible ticker: a menu bar item and a floating strip of sliding prices (macOS only).

Run with `invterm mac ticker`; `invterm mac install` makes it start at login.

- Menu bar: the headline holding and the portfolio total with today's move; the dropdown lists every
  holding, cash and a few markets, with Refresh, Open terminal, strip options and Quit.
- Strip: a thin panel that floats above every window, on every Space and over full-screen apps. Drag
  it by its left edge, or pin it to the top or bottom of the screen from the menu.

Prices come from `feed.snapshot()` once a minute on a background thread, so the menu never blocks.
Research display only: nothing here can trade.
"""
from __future__ import annotations

import logging
import subprocess
import threading

import objc
from AppKit import (
    NSApplication,
    NSApplicationActivationPolicyAccessory,
    NSAttributedString,
    NSBackingStoreBuffered,
    NSColor,
    NSFont,
    NSFontAttributeName,
    NSForegroundColorAttributeName,
    NSMenu,
    NSMenuItem,
    NSMutableAttributedString,
    NSPanel,
    NSScreen,
    NSStatusBar,
    NSView,
)
from Foundation import NSMakeRect, NSNotificationCenter, NSObject, NSTimer
from PyObjCTools import AppHelper
from WebKit import WKWebView, WKWebViewConfiguration

from invterm.mac import APP_NAME, feed
from invterm.mac.prefs import load_prefs, save_prefs

log = logging.getLogger("invterm.mac")

REFRESH_SECONDS = 60.0
GRIP_WIDTH = 16.0
# AppKit constants by value, so a renamed symbol in a future SDK cannot stop the ticker starting
STYLE_BORDERLESS, STYLE_NONACTIVATING = 0, 1 << 7
LEVEL_STATUS = 25                    # NSStatusWindowLevel: above normal windows and full-screen apps
ALL_SPACES, STATIONARY, IGNORES_CYCLE, FULLSCREEN_AUX = 1 << 0, 1 << 4, 1 << 6, 1 << 8
VIEW_WIDTH_SIZABLE, VIEW_HEIGHT_SIZABLE = 2, 16
VARIABLE_LENGTH = -1.0               # NSVariableStatusItemLength
STATE_ON, STATE_OFF = 1, 0


def _attributed(segments, font) -> NSMutableAttributedString:
    """Coloured text: up is green, down is red, muted is grey; plain text keeps the system colour."""
    colours = {"up": NSColor.systemGreenColor(), "down": NSColor.systemRedColor(),
               "muted": NSColor.secondaryLabelColor()}
    out = NSMutableAttributedString.alloc().init()
    for text, role in segments:
        if not text:
            continue
        attrs = {NSFontAttributeName: font}
        if role in colours:
            attrs[NSForegroundColorAttributeName] = colours[role]
        out.appendAttributedString_(NSAttributedString.alloc().initWithString_attributes_(text, attrs))
    return out


def _mono(size: float):
    try:
        return NSFont.monospacedSystemFontOfSize_weight_(size, 0.0)
    except Exception:  # noqa: BLE001 - before macOS 10.15
        return NSFont.userFixedPitchFontOfSize_(size)


def _digits(size: float):
    return NSFont.monospacedDigitSystemFontOfSize_weight_(size, 0.0)


def _safely(fn, *args) -> None:
    """Run a menu or timer action; a failure is logged, never shown as a dialog or left to stop the ticker."""
    try:
        fn(*args)
    except Exception:  # noqa: BLE001
        log.exception("ticker action failed")


class _Target(NSObject):
    """Receives menu clicks, the timer and window notifications, and passes them to the Ticker."""

    def initWithOwner_(self, owner):
        self = objc.super(_Target, self).init()
        if self is None:
            return None
        self.owner = owner
        return self

    def tick_(self, _timer):
        _safely(self.owner.refresh)

    def refresh_(self, _sender):
        _safely(self.owner.refresh)

    def openTerminal_(self, _sender):
        _safely(self.owner.open_terminal)

    def toggleStrip_(self, _sender):
        _safely(self.owner.toggle_strip)

    def stripTop_(self, _sender):
        _safely(self.owner.place_strip, "top")

    def stripBottom_(self, _sender):
        _safely(self.owner.place_strip, "bottom")

    def toggleShort_(self, _sender):
        _safely(self.owner.toggle_short)

    def quit_(self, _sender):
        NSApplication.sharedApplication().terminate_(None)

    def windowDidMove_(self, _notification):
        _safely(self.owner.strip_moved)

    def screensChanged_(self, _notification):
        _safely(self.owner.screens_changed)

    def togglePause_(self, _sender):
        _safely(self.owner.toggle_pause)

    def setSpeed_(self, sender):
        _safely(self.owner.set_speed, sender.representedObject())

    def userContentController_didReceiveScriptMessage_(self, _controller, message):
        # the strip was clicked: it reports "paused" or "running"
        _safely(self.owner.strip_reported, message.body())


class Ticker:
    def __init__(self):
        self.app = NSApplication.sharedApplication()
        self.app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)  # no Dock icon, no app menu
        self.prefs = load_prefs()
        self.snap: dict | None = None
        self.error: str | None = None
        self._busy = False
        self._placing = False
        self.target = _Target.alloc().initWithOwner_(self)

        self.item = NSStatusBar.systemStatusBar().statusItemWithLength_(VARIABLE_LENGTH)
        self.menu = NSMenu.alloc().init()
        self.menu.setAutoenablesItems_(False)
        self.item.setMenu_(self.menu)
        self.panel = None
        self.web = None
        try:
            self._build_strip()
        except Exception:  # noqa: BLE001 - the menu bar item still works without the strip
            log.exception("could not create the ticker strip")
        self._render()
        self.timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            REFRESH_SECONDS, self.target, "tick:", None, True)
        try:
            NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(
                self.target, "screensChanged:", "NSApplicationDidChangeScreenParametersNotification", None)
        except Exception:  # noqa: BLE001
            log.exception("could not watch for display changes")
        self.refresh()

    # ------------------------------------------------------------------ data
    def refresh(self) -> None:
        if self._busy:
            return
        self._busy = True
        threading.Thread(target=self._work, name="invterm-ticker", daemon=True).start()

    def _work(self) -> None:
        snap, error = None, None
        try:
            snap = feed.snapshot()
        except Exception as exc:  # noqa: BLE001 - shown in the menu; the last prices stay up
            log.exception("ticker refresh failed")
            error = "database busy, will retry" if "locked" in str(exc).lower() else f"{type(exc).__name__}: {exc}"
        AppHelper.callAfter(self._apply, snap, error)

    def _apply(self, snap, error) -> None:
        self._busy = False
        self.error = error
        if snap is not None:
            self.snap = snap
        _safely(self._render)

    # ------------------------------------------------------------------ menu bar
    def _render(self) -> None:
        try:
            title = _attributed(feed.menubar_segments(self.snap, bool(self.prefs.get("short"))), _digits(13.0))
            self.item.button().setAttributedTitle_(title)
        except Exception:  # noqa: BLE001
            log.exception("could not set the menu bar title")
        try:
            self._rebuild_menu()
        except Exception:  # noqa: BLE001
            log.exception("could not rebuild the ticker menu")
        self._push_strip()

    def _add(self, title: str, action: str | None = None, key: str = "", checked: bool | None = None,
             segments=None, menu=None, value=None):
        mi = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, key)
        if action:
            mi.setTarget_(self.target)
        if segments is not None:
            mi.setAttributedTitle_(_attributed(segments, _mono(12.0)))
        if checked is not None:
            mi.setState_(STATE_ON if checked else STATE_OFF)
        if value is not None:
            mi.setRepresentedObject_(value)
        (menu if menu is not None else self.menu).addItem_(mi)
        return mi

    def _rebuild_menu(self) -> None:
        self.menu.removeAllItems()
        for row in feed.menu_rows(self.snap):
            if row["kind"] == "sep":
                self.menu.addItem_(NSMenuItem.separatorItem())
            else:  # rows open the terminal, which also keeps them drawn at full strength
                self._add("".join(t for t, _ in row["segments"]), "openTerminal:", segments=row["segments"])
        if self.error:
            self._add(f"Last refresh failed: {self.error[:80]}")
        self.menu.addItem_(NSMenuItem.separatorItem())
        self._add("Refresh now", "refresh:", "r")
        self._add("Open terminal", "openTerminal:", "o")
        self.menu.addItem_(NSMenuItem.separatorItem())
        self._add("Show sliding ticker strip", "toggleStrip:", checked=bool(self.prefs.get("strip")))
        self._add("Strip at top of screen", "stripTop:", checked=self.prefs.get("pos") == "top")
        self._add("Strip at bottom of screen", "stripBottom:", checked=self.prefs.get("pos") == "bottom")
        paused = bool(self.prefs.get("paused"))
        self._add("Resume sliding (paused now)" if paused else "Pause sliding", "togglePause:", "p")
        current = self.prefs.get("speed") if self.prefs.get("speed") in feed.SPEEDS else feed.DEFAULT_SPEED
        try:
            speeds = NSMenu.alloc().init()
            speeds.setAutoenablesItems_(False)
            for name in feed.SPEEDS:
                self._add(name.capitalize(), "setSpeed:", checked=name == current, menu=speeds, value=name)
            self._add(f"Sliding speed: {current}").setSubmenu_(speeds)
        except Exception:  # noqa: BLE001 - the rest of the menu still works
            log.exception("could not build the speed menu")
        self._add("Short menu bar text", "toggleShort:", checked=bool(self.prefs.get("short")))
        self.menu.addItem_(NSMenuItem.separatorItem())
        self._add("Quit ticker (switch it back on in the terminal's sidebar)", "quit:", "q")

    def toggle_short(self) -> None:
        self.prefs["short"] = not self.prefs.get("short")
        save_prefs(self.prefs)
        self._render()

    def toggle_pause(self) -> None:
        self.prefs["paused"] = not self.prefs.get("paused")
        save_prefs(self.prefs)
        self._run_js(feed.paused_js(self.prefs["paused"]))
        self._rebuild_menu()

    def strip_reported(self, state) -> None:
        """The strip was clicked and paused or resumed itself: keep the menu and the saved choice in step."""
        paused = str(state) == "paused"
        if paused != bool(self.prefs.get("paused")):
            self.prefs["paused"] = paused
            save_prefs(self.prefs)
            self._rebuild_menu()

    def set_speed(self, name) -> None:
        name = str(name).lower()
        if name not in feed.SPEEDS:
            return
        self.prefs["speed"] = name
        save_prefs(self.prefs)
        self._run_js(feed.speed_js(name))
        self._rebuild_menu()

    def _run_js(self, js: str) -> None:
        if self.web is None:
            return
        try:
            self.web.evaluateJavaScript_completionHandler_(js, None)
        except Exception:  # noqa: BLE001
            log.exception("could not update the ticker strip")

    def open_terminal(self) -> None:
        from invterm.mac.install import app_bundle_path

        bundle = app_bundle_path()
        try:
            if bundle.exists():
                subprocess.Popen(["open", str(bundle)])
            else:  # the app bundle is not installed: fall back to the browser
                subprocess.Popen(["open", "http://localhost:8501"])
        except OSError:
            log.exception("could not open %s", APP_NAME)

    # ------------------------------------------------------------------ strip
    def _preset_frame(self, pos: str):
        vf = NSScreen.mainScreen().visibleFrame()  # excludes the menu bar and the Dock
        y = vf.origin.y + vf.size.height - feed.STRIP_HEIGHT if pos == "top" else vf.origin.y
        return NSMakeRect(vf.origin.x, y, vf.size.width, float(feed.STRIP_HEIGHT))

    def _on_a_screen(self, frame) -> bool:
        x, y, w, h = frame
        for sc in NSScreen.screens():
            f = sc.frame()
            if (x < f.origin.x + f.size.width and x + w > f.origin.x
                    and y < f.origin.y + f.size.height and y + h > f.origin.y):
                return True
        return False

    def _build_strip(self) -> None:
        saved = self.prefs.get("frame")
        if self.prefs.get("pos") == "custom" and saved and len(saved) == 4 and self._on_a_screen(saved):
            rect = NSMakeRect(*[float(v) for v in saved])
        else:
            if self.prefs.get("pos") not in ("top", "bottom"):
                self.prefs["pos"] = "bottom"
            rect = self._preset_frame(self.prefs["pos"])
        panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            rect, STYLE_BORDERLESS | STYLE_NONACTIVATING, NSBackingStoreBuffered, False)
        panel.setLevel_(LEVEL_STATUS)
        panel.setCollectionBehavior_(ALL_SPACES | STATIONARY | IGNORES_CYCLE | FULLSCREEN_AUX)
        panel.setFloatingPanel_(True)
        panel.setHidesOnDeactivate_(False)
        panel.setBecomesKeyOnlyIfNeeded_(True)
        panel.setReleasedWhenClosed_(False)
        panel.setHasShadow_(False)
        panel.setOpaque_(True)
        panel.setBackgroundColor_(NSColor.colorWithSRGBRed_green_blue_alpha_(0.110, 0.118, 0.133, 1.0))
        panel.setMovableByWindowBackground_(True)  # the grip on the left is plain background: drag it
        content = panel.contentView()
        h, w = rect.size.height, rect.size.width
        try:  # amber bar marking the grip, like the app's panel headers
            bar = NSView.alloc().initWithFrame_(NSMakeRect(5.0, 5.0, 3.0, h - 10.0))
            bar.setWantsLayer_(True)
            bar.layer().setBackgroundColor_(NSColor.colorWithSRGBRed_green_blue_alpha_(1.0, 0.627, 0.157, 1.0).CGColor())
            content.addSubview_(bar)
        except Exception:  # noqa: BLE001 - decoration only
            log.exception("could not draw the strip grip")
        config = WKWebViewConfiguration.alloc().init()
        try:  # clicks on the strip pause and resume it; this tells the menu which it is
            config.userContentController().addScriptMessageHandler_name_(self.target, "ticker")
        except Exception:  # noqa: BLE001 - the strip still pauses and resumes by itself
            log.exception("could not listen to the ticker strip")
        web = WKWebView.alloc().initWithFrame_configuration_(NSMakeRect(GRIP_WIDTH, 0.0, w - GRIP_WIDTH, h), config)
        web.setAutoresizingMask_(VIEW_WIDTH_SIZABLE | VIEW_HEIGHT_SIZABLE)
        content.addSubview_(web)
        web.loadHTMLString_baseURL_(
            feed.strip_html(self.snap, self.prefs.get("speed"), bool(self.prefs.get("paused"))), None)
        panel.setDelegate_(self.target)
        self.panel, self.web = panel, web
        if self.prefs.get("strip"):
            panel.orderFrontRegardless()

    def _push_strip(self) -> None:
        if self.web is None or self.snap is None:
            return
        js = feed.strip_js(self.snap)
        try:
            self.web.evaluateJavaScript_completionHandler_(js, None)
            # the page may still be loading on the very first snapshot: hand it over again shortly
            AppHelper.callLater(3.0, self.web.evaluateJavaScript_completionHandler_, js, None)
        except Exception:  # noqa: BLE001
            log.exception("could not update the ticker strip")

    def toggle_strip(self) -> None:
        self.prefs["strip"] = not self.prefs.get("strip")
        save_prefs(self.prefs)
        if self.panel is not None:
            if self.prefs["strip"]:
                self.panel.orderFrontRegardless()
            else:
                self.panel.orderOut_(None)
        self._rebuild_menu()

    def place_strip(self, pos: str) -> None:
        self.prefs.update(pos=pos, frame=None, strip=True)
        save_prefs(self.prefs)
        if self.panel is not None:
            self._placing = True
            try:
                self.panel.setFrame_display_(self._preset_frame(pos), True)
                self.panel.orderFrontRegardless()
            finally:
                self._placing = False
        self._rebuild_menu()

    def strip_moved(self) -> None:
        """Dragged by hand: remember where it was left."""
        if self._placing or self.panel is None:
            return
        f = self.panel.frame()
        self.prefs.update(pos="custom", frame=[f.origin.x, f.origin.y, f.size.width, f.size.height])
        save_prefs(self.prefs)

    def screens_changed(self) -> None:
        """A display was plugged in, removed or resized: keep a pinned strip fitted to the screen."""
        if self.panel is None:
            return
        pos = self.prefs.get("pos")
        if pos in ("top", "bottom"):
            self._placing = True
            try:
                self.panel.setFrame_display_(self._preset_frame(pos), True)
            finally:
                self._placing = False
        elif not self._on_a_screen(self.prefs.get("frame") or (0, 0, 0, 0)):
            self.place_strip("bottom")


def main(argv: list[str] | None = None) -> None:
    import sys

    from invterm.config import get_settings
    from invterm.db.session import set_busy_timeout
    from invterm.logging_setup import setup_logging

    try:
        get_settings().ensure_dirs()
        setup_logging()
    except OSError:
        pass
    argv = sys.argv[1:] if argv is None else argv
    if "--login" in argv and not load_prefs().get("enabled", True):
        return  # switched off in the terminal: stay off. A clean exit, so launchd does not restart it
    set_busy_timeout(8)  # never sit behind a long job: skip this minute and try the next
    global _ticker  # noqa: PLW0603 - keeps the status item alive for the life of the process
    _ticker = Ticker()
    try:
        AppHelper.installMachInterrupt()  # Ctrl+C when run from a terminal
    except Exception:  # noqa: BLE001
        pass
    _ticker.app.run()


_ticker = None

if __name__ == "__main__":
    main()
