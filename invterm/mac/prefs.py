"""The ticker's saved choices (a small JSON file in the data folder). No macOS imports, so the terminal
and the command line can read and change them too."""
from __future__ import annotations

import json
import logging
from pathlib import Path

log = logging.getLogger("invterm.mac")

DEFAULTS = {"enabled": True, "strip": True, "short": False, "pos": "bottom", "frame": None, "speed": "normal",
            "paused": False}


def prefs_path() -> Path:
    from invterm.config import get_settings

    return get_settings().data_dir / "ticker_prefs.json"


def load_prefs() -> dict:
    prefs = dict(DEFAULTS)
    try:
        prefs.update(json.loads(prefs_path().read_text()))
    except (OSError, ValueError):
        pass
    return prefs


def save_prefs(prefs: dict) -> None:
    try:
        path = prefs_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(prefs))
    except OSError as exc:
        log.warning("could not save ticker preferences: %s", exc)


def set_pref(key: str, value) -> dict:
    """Change one choice without disturbing the others (the ticker may have saved since we last read)."""
    prefs = load_prefs()
    prefs[key] = value
    save_prefs(prefs)
    return prefs
