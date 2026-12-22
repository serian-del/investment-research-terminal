"""One HTTP entry point for every keyless/REST data source.

* a timeout on every request (settings.http_timeout unless the caller needs longer);
* retries with exponential backoff, only for failures that can clear on their own
  (connection errors, timeouts, HTTP 429 and 5xx), honouring a short Retry-After;
* a circuit breaker per host: after repeated failures the host is skipped for a few minutes, so one
  provider being down costs one timeout, not one per page element;
* errors are logged with the host and status only. Query strings can carry API keys and are never
  written to a log or an error message.
"""
from __future__ import annotations

import logging
import threading
import time
from urllib.parse import urlsplit

import requests

from invterm.config import get_settings
from invterm.providers.base import ProviderError

log = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}
BREAKER_FAILURES = 3          # consecutive failed calls before a host is rested
BREAKER_REST_S = 180.0
MAX_RETRY_AFTER_S = 5.0

_lock = threading.Lock()
_failures: dict[str, int] = {}
_open_until: dict[str, float] = {}


def reset_breakers() -> None:
    with _lock:
        _failures.clear()
        _open_until.clear()


def _host(url: str) -> str:
    return urlsplit(url).netloc.lower()


def _safe(url: str) -> str:
    return url.split("?")[0]


def _record(host: str, ok: bool) -> None:
    with _lock:
        if ok:
            _failures.pop(host, None)
            _open_until.pop(host, None)
            return
        _failures[host] = _failures.get(host, 0) + 1
        if _failures[host] >= BREAKER_FAILURES:
            _open_until[host] = time.monotonic() + BREAKER_REST_S
            log.warning("data source %s rested for %.0fs after %d failed calls", host, BREAKER_REST_S, _failures[host])


def get(url: str, *, params=None, headers=None, timeout: float | None = None, retries: int | None = None,
        ok_status: tuple[int, ...] = (200,)) -> requests.Response:
    """GET with timeout, backoff and circuit breaker. Raises ProviderError on any failure."""
    st = get_settings()
    host = _host(url)
    with _lock:
        until = _open_until.get(host)
        if until and time.monotonic() < until:
            raise ProviderError(f"{host} is being rested after repeated failures (retry in "
                                f"{until - time.monotonic():.0f}s)")
    attempts = 1 + max(0, st.http_retries if retries is None else retries)
    last = "no attempt made"
    for i in range(attempts):
        wait = st.http_backoff * (2 ** i)
        try:
            r = requests.get(url, params=params, headers=headers, timeout=timeout or st.http_timeout)
        except requests.RequestException as exc:
            last = f"request failed: {_safe(url)}: {type(exc).__name__}"
            if isinstance(exc, requests.Timeout) and i >= 1:
                break  # a source that has timed out twice is down: stop waiting on it
        else:
            if r.status_code in ok_status:
                _record(host, True)
                return r
            last = f"{_safe(url)} returned HTTP {r.status_code}"
            if r.status_code not in RETRY_STATUS:
                # the source answered: it is up, it just refused this request (bad symbol, no access ...)
                _record(host, True)
                raise ProviderError(last)
            try:
                wait = min(float(r.headers.get("Retry-After", wait)), MAX_RETRY_AFTER_S)
            except (TypeError, ValueError):
                pass
        if i + 1 < attempts:
            time.sleep(wait)
    _record(host, False)
    log.warning("%s (after %d attempt%s)", last, attempts, "" if attempts == 1 else "s")
    raise ProviderError(last)
