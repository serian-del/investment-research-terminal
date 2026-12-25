"""Market monitor: one batched pull of indices, futures, yields, FX, commodities, crypto, peers and the
names inside your ETFs. Stored as a MarketSnapshot so the board survives a failed refresh (shown with its
time and marked stale)."""
from __future__ import annotations

import hashlib
import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Callable

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.config import get_settings
from invterm.db import models as m
from invterm.terminal.universe import coverage, lookthrough, monitor_config, peers_for

log = logging.getLogger(__name__)

Fetcher = Callable[[list[str]], tuple[dict[str, dict], list[str]]]
STALE_AFTER = timedelta(minutes=30)


def yahoo_batch(symbols: list[str]) -> tuple[dict[str, dict], list[str]]:
    """Last and previous close for many symbols in one request (Yahoo, unofficial, ~15 min delayed)."""
    import yfinance as yf

    out, errors = {}, []
    if not symbols:
        return out, errors
    try:
        df = yf.download(symbols, period="7d", interval="1d", progress=False, auto_adjust=False,
                         group_by="column", threads=True)
    except Exception as exc:  # noqa: BLE001
        return out, [f"yahoo batch failed: {type(exc).__name__}: {exc}"]
    if df is None or df.empty:
        return out, ["yahoo batch returned nothing"]
    close = df["Close"] if "Close" in df else df
    if isinstance(close, pd.Series):
        close = close.to_frame(symbols[0])
    for sym in symbols:
        if sym not in close:
            errors.append(f"{sym}: no data")
            continue
        s = close[sym].dropna()
        if s.empty:
            errors.append(f"{sym}: no data")
            continue
        last = float(s.iloc[-1])
        prev = float(s.iloc[-2]) if len(s) > 1 else None
        out[sym] = {"last": last, "prev": prev, "as_of": pd.Timestamp(s.index[-1]).date().isoformat(),
                    "spark": [round(float(x), 6) for x in s.tail(7)]}
    return out, errors


def sample_batch(symbols: list[str]) -> tuple[dict[str, dict], list[str]]:
    """Synthetic, deterministic numbers for offline mode and tests. Never real."""
    out = {}
    day = datetime.now(timezone.utc).date().isoformat()
    for sym in symbols:
        h = int(hashlib.sha256(f"{sym}{day}".encode()).hexdigest()[:8], 16)
        from invterm.providers.sample import sample_level

        base = sample_level(sym) or 10 + (h % 5000)               # a believable level where we have one
        chg = ((h >> 8) % 600 - 300) / 10000
        if sym.upper().endswith("=X"):                              # currencies move far less in a day
            chg /= 5
        prev = float(base)
        out[sym] = {"last": round(prev * (1 + chg), 4), "prev": prev, "as_of": day, "spark": [prev, prev * (1 + chg)]}
    return out, []


def default_fetcher() -> Fetcher:
    return sample_batch if get_settings().offline else yahoo_batch


def board_layout(s: Session, held: list[str]) -> dict[str, list[tuple[str, str, str]]]:
    groups = dict(monitor_config(s))
    peers = []
    for t in held:
        peers += [p for p in peers_for(t, s) if p not in held]
    if peers:
        groups["Peers of your stocks"] = [(p.replace("^SOX", "Semis index"), p, "") for p in dict.fromkeys(peers)]
    lt = [t for t in lookthrough(s)]
    if lt:
        groups["Inside your ETFs"] = [(t, t, "") for t in lt]
    return groups


def refresh_monitor(s: Session, held: list[str], fetcher: Fetcher | None = None) -> m.MarketSnapshot:
    fetcher = fetcher or default_fetcher()
    layout = board_layout(s, held)
    symbols = list(dict.fromkeys(sym for items in layout.values() for _, sym, _ in items))
    data, errors = fetcher(symbols)
    rows = []
    for group, items in layout.items():
        for label, sym, unit in items:
            d = data.get(sym)
            if not d:
                continue
            prev = d.get("prev")
            chg = d["last"] - prev if prev else None
            rows.append({"group": group, "label": label, "ticker": sym, "unit": unit, "last": d["last"],
                         "prev": prev, "chg": chg,
                         "chg_pct": (chg / prev * 100) if (chg is not None and prev) else None,
                         "as_of": d.get("as_of"), "spark": d.get("spark")})
    snap = m.MarketSnapshot(source="sample" if fetcher is sample_batch else "yahoo", rows=rows, errors=errors[:50],
                            taken_at=datetime.now(timezone.utc))
    s.add(snap)
    s.flush()
    # keep the table small: the last 500 boards are plenty for the terminal and the brief
    old = list(s.scalars(select(m.MarketSnapshot.id).order_by(m.MarketSnapshot.id.desc()).offset(500)))
    for i in old:
        s.delete(s.get(m.MarketSnapshot, i))
    return snap


def latest_snapshot(s: Session) -> m.MarketSnapshot | None:
    for snap in s.scalars(select(m.MarketSnapshot).order_by(m.MarketSnapshot.taken_at.desc()).limit(10)):
        if snap.rows:
            return snap
    return None


def snapshot_before(s: Session, when: datetime) -> m.MarketSnapshot | None:
    return s.scalars(select(m.MarketSnapshot).where(m.MarketSnapshot.taken_at <= when)
                     .order_by(m.MarketSnapshot.taken_at.desc()).limit(1)).first()


def get_board(s: Session, held: list[str], max_age: timedelta = timedelta(minutes=5),
              fetcher: Fetcher | None = None) -> tuple[pd.DataFrame, datetime | None, bool, list[str]]:
    """Return (rows, taken_at, stale, errors). Refreshes when the stored board is older than `max_age`."""
    snap = latest_snapshot(s)
    errors: list[str] = []
    if snap is None or _age(snap) > max_age:
        try:
            new = refresh_monitor(s, held, fetcher)
            errors = list(new.errors or [])
            if new.rows:
                snap = new
        except Exception as exc:  # noqa: BLE001
            errors.append(f"refresh failed: {type(exc).__name__}: {exc}")
    if snap is None:
        return pd.DataFrame(), None, True, errors
    return pd.DataFrame(snap.rows), _aware(snap.taken_at), _age(snap) > STALE_AFTER, errors


_refreshing = threading.Lock()


def refresh_in_background(engine, held: list[str]) -> bool:
    """Fetch a new board on its own thread and store it, so a page can draw the stored one meanwhile.
    One fetch at a time: False when one is already running."""
    if not _refreshing.acquire(blocking=False):
        return False

    def run():
        from invterm.db.session import session_scope

        try:
            with session_scope(engine) as s:
                refresh_monitor(s, held)
        except Exception as exc:  # noqa: BLE001 - the stored board stays on screen with its time
            log.warning("market board refresh failed: %s", type(exc).__name__)
        finally:
            _refreshing.release()

    try:
        threading.Thread(target=run, name="invterm-board", daemon=True).start()
    except RuntimeError:
        _refreshing.release()
        return False
    return True


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _age(snap: m.MarketSnapshot) -> timedelta:
    return datetime.now(timezone.utc) - _aware(snap.taken_at)


def coverage_tickers(s: Session, held: list[str]) -> list[str]:
    return coverage(s, held)


def intraday_bars(symbol: str, period: str = "1d", interval: str = "5m") -> pd.DataFrame:
    """Intraday bars for the chart panel (Yahoo, unofficial, delayed). Empty frame when unavailable."""
    if get_settings().offline:
        return pd.DataFrame()
    try:
        import yfinance as yf

        df = yf.Ticker(symbol).history(period=period, interval=interval)
    except Exception:  # noqa: BLE001
        return pd.DataFrame()
    if df is None or df.empty:
        return pd.DataFrame()
    df = df.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]]
    if getattr(df.index, "tz", None) is not None:  # show UK time, as everywhere else in the app
        df.index = df.index.tz_convert("Europe/London").tz_localize(None)
    if symbol.upper().endswith(".L"):  # LSE lines are usually quoted in pence: show pounds like the rest
        try:
            if yf.Ticker(symbol).fast_info.currency == "GBp":
                df[["open", "high", "low", "close"]] = df[["open", "high", "low", "close"]] / 100.0
        except Exception:  # noqa: BLE001
            pass
    return df
