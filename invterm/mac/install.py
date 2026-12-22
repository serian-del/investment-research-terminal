"""Set the Mac pieces up: the app bundle (own window, Dock icon) and the ticker that starts at login.

Everything is written with the standard library, so it can be built and checked on any system;
only `launchctl` and `open` are macOS commands, and they are skipped elsewhere.
"""
from __future__ import annotations

import os
import platform
import plistlib
import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path

from invterm.mac import APP_NAME, BUNDLE_ID, TICKER_LABEL

EXECUTABLE = "InvestmentTerminal"
ICON_SIZES = {"ic07": 128, "ic08": 256, "ic09": 512, "ic10": 1024}  # ICNS entries that hold PNG data


# --------------------------------------------------------------------------- icon
def _png(rgba) -> bytes:
    """Encode an (h, w, 4) uint8 array as a PNG."""
    h, w, _ = rgba.shape
    raw = b"".join(b"\x00" + rgba[y].tobytes() for y in range(h))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def icon_rgba(size: int = 1024):
    """The app icon: a dark rounded tile with amber, green and red candlesticks. Drawn at 2x and averaged
    down so edges are smooth."""
    import numpy as np

    n = size * 2
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32) / n  # 0..1, y down
    img = np.zeros((n, n, 4), dtype=np.float32)

    def paint(mask, colour, alpha=1.0):
        a = mask.astype(np.float32) * alpha
        for i, c in enumerate(colour):
            img[..., i] = img[..., i] * (1 - a) + c * a
        img[..., 3] = np.maximum(img[..., 3], a)

    def rounded(x0, y0, x1, y1, r):
        cx = np.clip(xx, x0 + r, x1 - r)
        cy = np.clip(yy, y0 + r, y1 - r)
        return ((xx - cx) ** 2 + (yy - cy) ** 2 <= r * r) & (xx >= x0) & (xx <= x1) & (yy >= y0) & (yy <= y1)

    tile = rounded(0.085, 0.085, 0.915, 0.915, 0.185)  # macOS icon grid: tile inset with rounded corners
    paint(tile, (0.110, 0.118, 0.133))
    paint(tile & (yy < 0.5), (0.137, 0.149, 0.169), 0.55)
    paint(rounded(0.085, 0.085, 0.915, 0.915, 0.185) & (yy > 0.845), (1.0, 0.627, 0.157))  # amber footer rule
    up, down, amber = (0.239, 0.863, 0.518), (1.0, 0.361, 0.361), (1.0, 0.627, 0.157)
    # (centre x, wick top, body top, body bottom, wick bottom, colour)
    candles = [(0.26, 0.50, 0.56, 0.72, 0.77, down), (0.42, 0.40, 0.46, 0.64, 0.70, up),
               (0.58, 0.28, 0.33, 0.52, 0.58, up), (0.74, 0.19, 0.24, 0.45, 0.52, amber)]
    for cx, wt, bt, bb, wb, col in candles:
        paint(tile & (np.abs(xx - cx) <= 0.011) & (yy >= wt) & (yy <= wb), col)
        paint(tile & rounded(cx - 0.052, bt, cx + 0.052, bb, 0.012), col)
    small = img.reshape(size, 2, size, 2, 4).mean(axis=(1, 3))
    return (np.clip(small, 0, 1) * 255).round().astype(np.uint8)


def _downscale(rgba, size: int):
    f = rgba.shape[0] // size
    return rgba.reshape(size, f, size, f, 4).astype("float32").mean(axis=(1, 3)).round().astype("uint8")


def icon_png(size: int = 512) -> bytes:
    return _png(_downscale(icon_rgba(1024), size) if size != 1024 else icon_rgba(1024))


def icon_icns() -> bytes:
    """An .icns file holding the icon at 128, 256, 512 and 1024 pixels."""
    full = icon_rgba(1024)
    body = b""
    for kind, size in ICON_SIZES.items():
        png = _png(full if size == 1024 else _downscale(full, size))
        body += kind.encode() + struct.pack(">I", len(png) + 8) + png
    return b"icns" + struct.pack(">I", len(body) + 8) + body


# --------------------------------------------------------------------------- paths
def applications_dir() -> Path:
    return Path.home() / "Applications"  # the user's own Applications folder: no admin password needed


def app_bundle_path(dest: Path | None = None) -> Path:
    return (dest or applications_dir()) / f"{APP_NAME}.app"


def icon_png_path() -> Path:
    from invterm.config import get_settings

    return get_settings().data_dir / "app-icon.png"


def agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{TICKER_LABEL}.plist"


def _quote(p) -> str:
    return "'" + str(p).replace("'", "'\\''") + "'"


# --------------------------------------------------------------------------- app bundle
def build_app_bundle(workdir: Path, logdir: Path, python: str | None = None, dest: Path | None = None) -> Path:
    """Create "Investment Terminal.app": double-click it (or keep it in the Dock) to open the terminal
    in its own window. The bundle is a small launcher for this project's Python, so updating the
    project with `git pull` updates the app too."""
    python = python or sys.executable
    bundle = app_bundle_path(dest)
    if bundle.exists():
        shutil.rmtree(bundle)
    macos, res = bundle / "Contents" / "MacOS", bundle / "Contents" / "Resources"
    macos.mkdir(parents=True)
    res.mkdir(parents=True)
    logdir.mkdir(parents=True, exist_ok=True)
    launcher = macos / EXECUTABLE
    launcher.write_text(
        "#!/bin/zsh\n"
        f"# Opens the investment terminal in its own window. Made by `invterm mac install`.\n"
        f"cd {_quote(workdir)} || exit 1\n"
        f"exec {_quote(python)} -m invterm.mac.app >> {_quote(logdir / 'app.log')} 2>&1\n")
    launcher.chmod(0o755)
    (res / "AppIcon.icns").write_bytes(icon_icns())
    (bundle / "Contents" / "Info.plist").write_bytes(plistlib.dumps({
        "CFBundleName": APP_NAME, "CFBundleDisplayName": APP_NAME, "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleExecutable": EXECUTABLE, "CFBundleIconFile": "AppIcon", "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": "1.0", "CFBundleVersion": "1", "CFBundleInfoDictionaryVersion": "6.0",
        "LSMinimumSystemVersion": "11.0", "NSHighResolutionCapable": True,
        "LSApplicationCategoryType": "public.app-category.finance",
        "NSHumanReadableCopyright": "Personal research tool. Never places trades.",
    }))
    try:
        icon_png_path().write_bytes(icon_png(512))  # the window process uses this for its Dock icon
    except OSError:
        pass
    return bundle


# --------------------------------------------------------------------------- ticker at login
def ticker_plist(workdir: Path, logdir: Path, python: str | None = None) -> bytes:
    """launchd agent: start the ticker at login and restart it if it crashes. Choosing Quit from its
    menu ends it cleanly, and then it stays closed until the next login."""
    env = {k: v for k, v in os.environ.items() if k.startswith("INVTERM_") and "KEY" not in k and "TOKEN" not in k}
    env["PATH"] = os.environ.get("PATH", "/usr/bin:/bin")  # keys stay in .env, never in the plist
    return plistlib.dumps({
        "Label": TICKER_LABEL,
        "ProgramArguments": [python or sys.executable, "-m", "invterm.mac.ticker", "--login"],
        "WorkingDirectory": str(workdir),
        "EnvironmentVariables": env,
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 20,
        "ProcessType": "Interactive",
        "LimitLoadToSessionType": "Aqua",
        "StandardOutPath": str(logdir / "ticker.log"),
        "StandardErrorPath": str(logdir / "ticker.err.log"),
    })


def is_mac() -> bool:
    return platform.system() == "Darwin"


def missing_modules() -> list[str]:
    """Which of the Mac-only packages are not installed."""
    import importlib.util

    return [name for name, mod in (("pyobjc-framework-Cocoa", "AppKit"), ("pyobjc-framework-WebKit", "WebKit"),
                                   ("pywebview", "webview")) if importlib.util.find_spec(mod) is None]


def install(workdir: Path, logdir: Path, dry_run: bool = False) -> list[str]:
    if not is_mac():
        return ["This sets up the Mac menu bar ticker and app, so it only runs on macOS."]
    missing = missing_modules()
    if missing:
        return [f"Missing: {', '.join(missing)}.", 'Run this first, then try again:  pip install -e ".[mac]"']
    msgs = []
    if dry_run:
        return [f"would create {app_bundle_path()}", f"would write {agent_path()} and start the ticker"]
    bundle = build_app_bundle(workdir, logdir)
    msgs.append(f"App: {bundle}")
    lsregister = ("/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/"
                  "Support/lsregister")
    if Path(lsregister).exists():  # so Spotlight and the Dock pick up the name and icon straight away
        subprocess.run([lsregister, "-f", str(bundle)], capture_output=True)
    ok, note = start_ticker(workdir, logdir)
    msgs.append("Ticker: started, and it will start by itself at login" if ok else f"Ticker: {note}")
    msgs.append("Switch the ticker off and on from the terminal's sidebar, or with: invterm mac off / invterm mac on")
    msgs.append(f'Open the app from Spotlight (type "{APP_NAME}") or Finder > Go > Home > Applications.')
    msgs.append("To keep it in the Dock: open it, then right-click its Dock icon > Options > Keep in Dock.")
    return msgs


def ticker_running() -> bool:
    if not is_mac():
        return False
    try:
        r = subprocess.run(["launchctl", "list", TICKER_LABEL], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and '"PID"' in r.stdout


def start_ticker(workdir: Path, logdir: Path, wait: float = 3.0) -> tuple[bool, str]:
    """Switch the ticker on (and keep it on at login). Safe to call when it is already running: it restarts."""
    import time

    from invterm.mac.prefs import set_pref

    if not is_mac():
        return False, "the ticker needs macOS"
    missing = missing_modules()
    if missing:
        return False, f'missing {", ".join(missing)}: run  pip install -e ".[mac]"'
    set_pref("enabled", True)
    agent = agent_path()
    agent.parent.mkdir(parents=True, exist_ok=True)
    logdir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["launchctl", "unload", str(agent)], capture_output=True)
    agent.write_bytes(ticker_plist(workdir, logdir))
    r = subprocess.run(["launchctl", "load", str(agent)], capture_output=True, text=True)
    deadline = time.time() + wait
    while time.time() < deadline:
        if ticker_running():
            return True, "on"
        time.sleep(0.25)
    said = (r.stderr or r.stdout or "").strip()
    return False, "did not start" + (f" (launchctl said: {said})" if said else f"; see {logdir / 'ticker.err.log'}")


def stop_ticker() -> tuple[bool, str]:
    """Switch the ticker off. It stays off, also after a restart of the Mac, until it is switched on again."""
    from invterm.mac.prefs import set_pref

    if not is_mac():
        return False, "the ticker needs macOS"
    set_pref("enabled", False)
    agent = agent_path()
    if agent.exists():
        subprocess.run(["launchctl", "unload", str(agent)], capture_output=True)
    return (not ticker_running()), "off"


def uninstall() -> list[str]:
    if not is_mac():
        return ["Nothing to remove: this is not macOS."]
    out = []
    agent = agent_path()
    if agent.exists():
        subprocess.run(["launchctl", "unload", str(agent)], capture_output=True)
        agent.unlink()
        out.append("ticker stopped and removed from login")
    bundle = app_bundle_path()
    if bundle.exists():
        shutil.rmtree(bundle)
        out.append(f"removed {bundle}")
    return out or ["nothing installed"]


def status(logdir: Path, tail: int = 15) -> list[str]:
    """What is installed and running, with the end of the ticker's error log for troubleshooting."""
    out = [f"macOS: {'yes' if is_mac() else 'no'}"]
    missing = missing_modules()
    out.append("Mac packages: " + ("installed" if not missing else f"MISSING {', '.join(missing)}"))
    out.append(f"App bundle: {'installed at ' + str(app_bundle_path()) if app_bundle_path().exists() else 'not installed'}")
    out.append(f"Ticker at login: {'yes' if agent_path().exists() else 'no'}")
    if is_mac():
        from invterm.mac.prefs import load_prefs

        out.append(f"Ticker running: {'yes' if ticker_running() else 'no'}"
                   + ("" if load_prefs().get("enabled", True) else " (switched off)"))
    for name in ("ticker.err.log", "app.log"):
        p = logdir / name
        if p.exists() and p.stat().st_size:
            lines = p.read_text(errors="replace").splitlines()[-tail:]
            out.append(f"--- last lines of {name} ---")
            out.extend(lines)
    return out
