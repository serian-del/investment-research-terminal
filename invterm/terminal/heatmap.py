"""Sector and theme heatmaps <HMAP>: how each part of the market moved today and over the last week.

One batch of quotes per group (same source as the market board). Pure functions, no database.
"""
from __future__ import annotations

import time
from typing import Callable

import pandas as pd

from invterm.terminal.universe import HEATMAPS

COLUMNS = ["group", "label", "ticker", "last", "chg_pct", "wk_pct", "as_of"]
_CACHE: dict[tuple, tuple[float, pd.DataFrame, list[str]]] = {}
TTL = 60.0


def rows_from(groups: dict[str, list[tuple[str, str]]], quotes: dict[str, dict]) -> pd.DataFrame:
    """Turn a batch of quotes ({symbol: {last, prev, as_of, spark}}) into one row per tile."""
    out = []
    for group, items in groups.items():
        for label, sym in items:
            q = quotes.get(sym)
            if not q or not q.get("last"):
                continue
            last, prev = q["last"], q.get("prev")
            spark = [x for x in (q.get("spark") or []) if x]
            base = spark[-6] if len(spark) >= 6 else (spark[0] if len(spark) >= 2 else None)
            out.append({"group": group, "label": label, "ticker": sym, "last": last,
                        "chg_pct": (last / prev - 1) * 100 if prev else None,
                        "wk_pct": (last / base - 1) * 100 if base else None, "as_of": q.get("as_of")})
    return pd.DataFrame(out, columns=COLUMNS)


def heat_rows(names: list[str] | None = None, fetcher: Callable | None = None,
              max_age: float = TTL) -> tuple[pd.DataFrame, list[str], float]:
    """(rows, errors, fetched_at epoch seconds) for the named heatmap groups; cached for a minute."""
    names = [n for n in (names or list(HEATMAPS)) if n in HEATMAPS]
    key = tuple(names)
    hit = _CACHE.get(key)
    if hit and fetcher is None and time.time() - hit[0] < max_age:
        return hit[1], hit[2], hit[0]
    if fetcher is None:
        from invterm.terminal.monitor import default_fetcher

        fetcher = default_fetcher()
    groups = {n: HEATMAPS[n] for n in names}
    syms = list(dict.fromkeys(sym for items in groups.values() for _, sym in items))
    try:
        quotes, errors = fetcher(syms)
    except Exception as exc:  # noqa: BLE001 - show the last good map with a note instead of failing the page
        if hit:
            return hit[1], [f"refresh failed: {type(exc).__name__}"], hit[0]
        return pd.DataFrame(columns=COLUMNS), [f"refresh failed: {type(exc).__name__}"], time.time()
    df = rows_from(groups, quotes)
    now = time.time()
    if len(df) or not hit:
        _CACHE[key] = (now, df, list(errors))
        return df, list(errors), now
    return hit[1], list(errors), hit[0]


def leaders(df: pd.DataFrame, col: str = "chg_pct", n: int = 3) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The n strongest and n weakest tiles."""
    d = df.dropna(subset=[col]).sort_values(col, ascending=False)
    return d.head(n), d.tail(n).iloc[::-1]
