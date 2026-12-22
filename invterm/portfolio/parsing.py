"""Tolerant parsing of numbers, money strings and column names from user files.
Parsing never guesses silently: anything it cannot read becomes None and the
validator reports it."""
from __future__ import annotations

import re

import pandas as pd

CURRENCY_SYMBOLS = {"$": "USD", "£": "GBP", "€": "EUR", "CHF": "CHF", "p": "GBp"}
ISO_RE = re.compile(r"\b([A-Z]{3})\b")


def parse_number(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        return None if f != f else f
    s = str(value).strip()
    if not s or s.lower() in {"nan", "none", "-", "—", "n/a", "na"}:
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    s = re.sub(r"[A-Za-z£$€\s ]", "", s)
    if s.startswith("-"):
        neg, s = True, s[1:]
    if not s:
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):  # 1.234,56 (European)
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts) == 2 and len(parts[1]) != 3:  # 12,5 -> decimal comma
            s = s.replace(",", ".")
        else:
            s = s.replace(",", "")
    try:
        f = float(s)
    except ValueError:
        return None
    return -f if neg else f


def parse_money(value) -> tuple[float | None, str | None]:
    """'USD 12.30' -> (12.30, 'USD'); '£5' -> (5, 'GBP'); '120p' -> (1.20, 'GBP')."""
    if value is None or (isinstance(value, float) and value != value):
        return None, None
    if isinstance(value, (int, float)):
        return float(value), None
    s = str(value).strip()
    ccy = None
    m = ISO_RE.search(s.upper())
    if m and m.group(1) not in {"NAN"}:
        ccy = m.group(1)
    for sym, code in CURRENCY_SYMBOLS.items():
        if sym in ("p", "CHF"):
            continue
        if sym in s:
            ccy = ccy or code
    num = parse_number(s)
    if num is not None and re.fullmatch(r"\s*-?[\d.,]+\s*p\s*", s):
        return num / 100.0, "GBP"
    return num, ccy


COLUMN_SYNONYMS = {
    "ticker": ["ticker", "symbol", "instrument", "ticker symbol", "code", "epic"],
    "name": ["name", "company", "security", "description", "company name", "instrument name"],
    "shares": ["shares", "quantity", "qty", "units", "number of shares", "no. of shares", "holding"],
    "avg_price": ["average price", "avg price", "average cost", "avg cost", "cost per share", "purchase price",
                  "average purchase price", "avg. price", "average buy price", "book cost per share"],
    "current_price": ["current price", "last price", "price", "market price", "last"],
    "market_value": ["market value", "value", "current value", "position value", "total value"],
    "currency": ["currency", "ccy", "trading currency"],
    "category": ["category", "classification", "bucket", "allocation category"],
    "timeframe": ["timeframe", "horizon", "investment timeframe", "time horizon"],
    "thesis": ["thesis", "investment thesis", "notes", "reason"],
    "account": ["account", "account name", "portfolio", "wrapper", "account type"],
}


def map_columns(columns: list[str]) -> tuple[dict[str, str], list[str]]:
    """Return ({canonical: original}, unmapped_original_columns)."""
    norm = {c: re.sub(r"[_\s]+", " ", str(c).strip().lower()) for c in columns}
    mapping: dict[str, str] = {}
    for canon, syns in COLUMN_SYNONYMS.items():
        for orig, n in norm.items():
            if orig in mapping.values():
                continue
            if n in syns:
                mapping[canon] = orig
                break
    unmapped = [c for c in columns if c not in mapping.values()]
    return mapping, unmapped


def read_table(path_or_buffer, filename: str | None = None) -> pd.DataFrame:
    name = (filename or str(path_or_buffer)).lower()
    if name.endswith((".xlsx", ".xlsm", ".xls")):
        return pd.read_excel(path_or_buffer, dtype=str)
    return pd.read_csv(path_or_buffer, dtype=str, sep=None, engine="python", encoding_errors="replace")
