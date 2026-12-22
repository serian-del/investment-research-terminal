"""The terminal in its own window (macOS; also works on Windows and Linux where pywebview does).

Starts the Streamlit server in the background if it is not already running, shows it in a native
window and stops the server again when the window is closed. Opened by the app bundle that
`invterm mac install` creates, or directly with `invterm mac app`.

Only one window runs at a time: a second launch (Dock, Spotlight, the ticker's "Open terminal" or the
command) brings the open window to the front and exits, instead of opening another copy.
"""
from __future__ import annotations

import logging
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path

from invterm.mac import APP_NAME

log = logging.getLogger("invterm.mac")

HOST = "127.0.0.1"
PORTS = (8501, 8502, 8503, 8510)  # 8501 is Streamlit's usual port: a server already there is reused
ROOT = Path(__file__).resolve().parents[2]

LOADING_HTML = """<!doctype html><html><body style="margin:0;height:100vh;display:flex;align-items:center;
justify-content:center;background:#1C1E22;color:#FFA028;font:600 15px 'SF Mono',Menlo,monospace;
letter-spacing:.08em">__MSG__</body></html>"""


SHOW = b"show\n"


class InstanceLock:
    """Holds the one-window lock for as long as this process lives.

    The lock is an OS file lock (`flock`) on `app.lock` in the data folder, so it disappears by itself
    when the process ends, even after a crash: a stale lock can never stop the app opening. The file
    also holds the port of a small local listener, which a second launch uses to ask this window to
    come to the front.
    """

    def __init__(self, fh, path: Path):
        self._fh, self.path = fh, path
        self._server: socket.socket | None = None

    def listen(self, on_show: Callable[[], None]) -> int:
        """Accept "show" requests from later launches on a free localhost port; returns the port."""
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind((HOST, 0))
        srv.listen(4)
        self._server = srv
        port = srv.getsockname()[1]
        self._fh.seek(0)
        self._fh.truncate()
        self._fh.write(f"{port} {os.getpid()}\n")
        self._fh.flush()

        def serve():
            while True:
                try:
                    conn, _ = srv.accept()
                except OSError:
                    return  # closed
                with conn:
                    conn.settimeout(2)
                    try:
                        msg = conn.recv(16)
                    except OSError:
                        continue
                if msg.startswith(SHOW.strip()):
                    try:
                        on_show()
                    except Exception:  # noqa: BLE001 - never let a bad request stop the listener
                        log.debug("could not bring the window forward", exc_info=True)

        threading.Thread(target=serve, name="invterm-app-single", daemon=True).start()
        return port

    def release(self) -> None:
        if self._server is not None:
            try:
                self._server.close()
            except OSError:
                pass
            self._server = None
        try:
            _unlock(self._fh)
            self._fh.close()
        except (OSError, ValueError):
            pass


def _try_lock(fh) -> bool:
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(fh) -> None:
    if sys.platform == "win32":
        import msvcrt

        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def claim_single_instance(folder: Path) -> InstanceLock | None:
    """The lock if no other terminal window is open, else None."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "app.lock"
    fh = open(path, "a+")  # noqa: SIM115 - held open for the life of the window
    if not _try_lock(fh):
        fh.close()
        return None
    return InstanceLock(fh, path)


def ask_open_window_to_show(folder: Path, wait: float = 5.0) -> bool:
    """Ask the window that holds the lock to come to the front. True if it answered."""
    path = folder / "app.lock"
    deadline = time.time() + wait
    while True:
        try:
            port = int(path.read_text().split()[0])
            with socket.create_connection((HOST, port), timeout=1.0) as sk:
                sk.sendall(SHOW)
            return True
        except (OSError, ValueError, IndexError):
            if time.time() >= deadline:  # the other window is still starting and has no listener yet
                return False
            time.sleep(0.2)


def bring_to_front(window) -> None:
    """Un-minimise the window and make it the active app."""
    for step in ("restore", "show"):
        try:
            getattr(window, step)()
        except Exception:  # noqa: BLE001 - older pywebview or not minimised
            log.debug("window.%s failed", step, exc_info=True)
    if sys.platform != "darwin":
        return
    try:
        from AppKit import NSApplication
        from PyObjCTools import AppHelper

        AppHelper.callAfter(lambda: NSApplication.sharedApplication().activateIgnoringOtherApps_(True))
    except Exception:  # noqa: BLE001 - cosmetic
        log.debug("could not activate the app", exc_info=True)


def is_terminal(port: int, timeout: float = 1.0) -> bool:
    """True if a Streamlit server answers on this port."""
    try:
        with urllib.request.urlopen(f"http://{HOST}:{port}/_stcore/health", timeout=timeout) as r:  # noqa: S310
            return r.status == 200 and b"ok" in r.read(16).lower()
    except Exception:  # noqa: BLE001
        return False


def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
        sk.settimeout(0.5)
        return sk.connect_ex((HOST, port)) != 0


def server_command(port: int) -> list[str]:
    return [sys.executable, "-m", "streamlit", "run", str(ROOT / "app.py"), "--server.port", str(port),
            "--server.address", HOST, "--server.headless", "true", "--browser.gatherUsageStats", "false"]


def ensure_server(log_path: Path | None = None, wait: float = 60.0) -> tuple[str, subprocess.Popen | None]:
    """URL of a running terminal, starting one if needed. Returns (url, process we started or None)."""
    for port in PORTS:
        if is_terminal(port):
            return f"http://{HOST}:{port}", None
    port = next((p for p in PORTS if port_free(p)), None)
    if port is None:
        raise RuntimeError(f"ports {PORTS} are all in use by other programs")
    out = open(log_path, "ab") if log_path else subprocess.DEVNULL  # noqa: SIM115 - lives as long as the server
    proc = subprocess.Popen(server_command(port), cwd=str(ROOT), stdout=out, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL)
    deadline = time.time() + wait
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"the terminal server stopped while starting (exit {proc.returncode}); "
                               f"see {log_path}" if log_path else "the terminal server stopped while starting")
        if is_terminal(port):
            return f"http://{HOST}:{port}", proc
        time.sleep(0.4)
    proc.terminate()
    raise RuntimeError("the terminal server did not start within a minute")


def stop_server(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=8)
    except subprocess.TimeoutExpired:
        proc.kill()


def _brand_mac_process() -> None:
    """Menu bar name and Dock icon for a Python process (the bundle supplies them when launched from it)."""
    if sys.platform != "darwin":
        return
    try:
        from Foundation import NSBundle

        bundle = NSBundle.mainBundle()
        info = bundle.localizedInfoDictionary() or bundle.infoDictionary()
        if info is not None:
            info["CFBundleName"] = APP_NAME
    except Exception:  # noqa: BLE001 - cosmetic
        log.debug("could not set the app name", exc_info=True)


def _icon_file() -> str | None:
    """The icon as a PNG file, for the Dock when the window is started outside the app bundle."""
    try:
        from invterm.mac.install import icon_png, icon_png_path

        png = icon_png_path()
        if not png.exists():
            png.write_bytes(icon_png(512))
        return str(png)
    except Exception:  # noqa: BLE001 - cosmetic
        log.debug("could not prepare the Dock icon", exc_info=True)
        return None


def main() -> None:
    from invterm.config import get_settings
    from invterm.logging_setup import setup_logging

    settings = get_settings()
    try:
        settings.ensure_dirs()
        setup_logging()
    except OSError:
        pass
    lock_dir = settings.data_dir
    lock = claim_single_instance(lock_dir)
    if lock is None:  # a terminal window is already open: show that one instead of opening a second
        shown = ask_open_window_to_show(lock_dir)
        log.info("terminal already open; %s", "brought it to the front" if shown else "it did not answer")
        print(f"{APP_NAME} is already open" + ("; brought it to the front." if shown else "."))  # noqa: T201
        return
    try:
        import webview
    except ImportError:
        raise SystemExit('The app window needs one extra install. Run:  pip install -e ".[mac]"') from None

    try:
        _run_window(webview, settings, lock)
    finally:
        lock.release()


def _run_window(webview, settings, lock: InstanceLock) -> None:
    _brand_mac_process()
    state: dict = {"proc": None}
    window = webview.create_window(APP_NAME, html=LOADING_HTML.replace("__MSG__", "STARTING TERMINAL…"),
                                   width=1480, height=940, min_size=(980, 640), background_color="#1C1E22",
                                   text_select=True)
    lock.listen(lambda: bring_to_front(window))

    def boot():
        try:
            url, proc = ensure_server(settings.data_dir / "logs" / "app-server.log")
        except Exception as exc:  # noqa: BLE001 - shown in the window
            log.exception("could not start the terminal server")
            window.load_html(LOADING_HTML.replace("__MSG__", f"COULD NOT START: {str(exc)[:160]}"))
            return
        state["proc"] = proc
        window.load_url(url)

    def closed():
        stop_server(state["proc"])

    window.events.closed += closed
    try:
        webview.settings["ALLOW_DOWNLOADS"] = True  # CSV and report downloads
    except Exception:  # noqa: BLE001 - older pywebview
        pass
    try:
        webview.start(boot, icon=_icon_file())
    finally:
        stop_server(state["proc"])


if __name__ == "__main__":
    main()
