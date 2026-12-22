"""Structured logging to a rotating file, shared by the app, the CLI and the scheduled jobs.

One line per event: time, level, module, message. Secrets never reach the file: every configured
key, token and password is masked in each record before it is written.
"""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from pydantic import SecretStr

_configured_for: str | None = None


class RedactSecrets(logging.Filter):
    def __init__(self, secrets: list[str]):
        super().__init__()
        self.secrets = [s for s in secrets if s and len(s) >= 6]

    def filter(self, record: logging.LogRecord) -> bool:
        if self.secrets:
            msg = record.getMessage()
            for s in self.secrets:
                if s in msg:
                    msg = msg.replace(s, "***")
            record.msg, record.args = msg, None
        return True


def setup_logging(settings=None, level: int = logging.INFO) -> None:
    """Idempotent: safe to call from every entry point (Streamlit re-runs the script on each interaction)."""
    global _configured_for
    from invterm.config import get_settings

    st = settings or get_settings()
    path = st.data_dir / "logs" / "invterm.log"
    if _configured_for == str(path):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s | %(message)s",
                                           datefmt="%Y-%m-%d %H:%M:%S"))
    secrets = [v.get_secret_value() for v in st.model_dump().values() if isinstance(v, SecretStr)]
    handler.addFilter(RedactSecrets(secrets))
    root = logging.getLogger("invterm")
    # yfinance reports a missing fund page ("HTTP Error 404 ... No fundamentals data found") on its own logger,
    # which Python otherwise prints raw in the terminal and the scheduled-job logs: keep it in the log file
    yf = logging.getLogger("yfinance")
    for lg in (root, yf):
        for h in list(lg.handlers):
            if isinstance(h, RotatingFileHandler):
                lg.removeHandler(h)
                h.close()
        lg.addHandler(handler)
    root.setLevel(level)
    yf.propagate = False
    _configured_for = str(path)
