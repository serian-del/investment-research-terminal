"""Exchange metadata keyed by Yahoo ticker suffix: currency, hours, typical delay
on free feeds, and a simple market-status calculation (weekday + session hours;
exchange holidays are not modelled, so status is 'closed?' rather than certain)."""
from __future__ import annotations

import re

from dataclasses import dataclass
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class Exchange:
    code: str
    name: str
    country: str
    region: str  # US, UK, EU, Other
    currency: str
    tz: str
    open: time
    close: time
    free_feed_delay_min: int
    quote_unit: str | None = None  # e.g. GBp


EXCHANGES: dict[str, Exchange] = {
    "": Exchange("US", "NYSE/Nasdaq", "United States", "US", "USD", "America/New_York", time(9, 30), time(16, 0), 0),
    ".L": Exchange("LSE", "London Stock Exchange", "United Kingdom", "UK", "GBP", "Europe/London", time(8, 0), time(16, 30), 15, "GBp"),
    ".IL": Exchange("LSE-IOB", "LSE International Order Book", "United Kingdom", "UK", "USD", "Europe/London", time(8, 0), time(16, 30), 15),
    ".DE": Exchange("XETRA", "Xetra", "Germany", "EU", "EUR", "Europe/Berlin", time(9, 0), time(17, 30), 15),
    ".F": Exchange("FRA", "Frankfurt", "Germany", "EU", "EUR", "Europe/Berlin", time(8, 0), time(22, 0), 15),
    ".PA": Exchange("EPA", "Euronext Paris", "France", "EU", "EUR", "Europe/Paris", time(9, 0), time(17, 30), 15),
    ".AS": Exchange("AMS", "Euronext Amsterdam", "Netherlands", "EU", "EUR", "Europe/Amsterdam", time(9, 0), time(17, 30), 15),
    ".BR": Exchange("EBR", "Euronext Brussels", "Belgium", "EU", "EUR", "Europe/Brussels", time(9, 0), time(17, 30), 15),
    ".LS": Exchange("ELI", "Euronext Lisbon", "Portugal", "EU", "EUR", "Europe/Lisbon", time(8, 0), time(16, 30), 15),
    ".IR": Exchange("ISE", "Euronext Dublin", "Ireland", "EU", "EUR", "Europe/Dublin", time(8, 0), time(16, 30), 15),
    ".MI": Exchange("BIT", "Borsa Italiana", "Italy", "EU", "EUR", "Europe/Rome", time(9, 0), time(17, 30), 15),
    ".MC": Exchange("BME", "Bolsa de Madrid", "Spain", "EU", "EUR", "Europe/Madrid", time(9, 0), time(17, 30), 15),
    ".VI": Exchange("VIE", "Wiener Börse", "Austria", "EU", "EUR", "Europe/Vienna", time(9, 0), time(17, 30), 15),
    ".HE": Exchange("HEL", "Nasdaq Helsinki", "Finland", "EU", "EUR", "Europe/Helsinki", time(10, 0), time(18, 30), 15),
    ".SW": Exchange("SIX", "SIX Swiss Exchange", "Switzerland", "EU", "CHF", "Europe/Zurich", time(9, 0), time(17, 30), 15),
    ".ST": Exchange("STO", "Nasdaq Stockholm", "Sweden", "EU", "SEK", "Europe/Stockholm", time(9, 0), time(17, 30), 15),
    ".CO": Exchange("CPH", "Nasdaq Copenhagen", "Denmark", "EU", "DKK", "Europe/Copenhagen", time(9, 0), time(17, 0), 15),
    ".OL": Exchange("OSL", "Oslo Børs", "Norway", "EU", "NOK", "Europe/Oslo", time(9, 0), time(16, 20), 15),
    ".TO": Exchange("TSX", "Toronto Stock Exchange", "Canada", "Other", "CAD", "America/Toronto", time(9, 30), time(16, 0), 15),
    ".AX": Exchange("ASX", "ASX", "Australia", "Other", "AUD", "Australia/Sydney", time(10, 0), time(16, 0), 20),
    ".HK": Exchange("HKEX", "Hong Kong", "Hong Kong", "Other", "HKD", "Asia/Hong_Kong", time(9, 30), time(16, 0), 15),
    ".T": Exchange("TSE", "Tokyo", "Japan", "Other", "JPY", "Asia/Tokyo", time(9, 0), time(15, 0), 20),
}

# Sub-unit currencies some exchanges quote in: unit -> (major currency, divisor)
SUBUNITS = {"GBp": ("GBP", 100.0), "GBX": ("GBP", 100.0), "ZAc": ("ZAR", 100.0), "ILA": ("ILS", 100.0)}


CRYPTO_QUOTES = ("GBP", "USD", "EUR")
_CRYPTO_RE = re.compile(r"^[A-Z0-9]{2,10}-(" + "|".join(CRYPTO_QUOTES) + r")$")


def is_crypto(ticker: str | None) -> bool:
    """A coin priced in a currency, written the Yahoo way: ETH-GBP, SOL-USD. (BRK-B, a US share class, is not.)"""
    return bool(ticker) and bool(_CRYPTO_RE.match(ticker.strip().upper()))


def crypto_ticker(symbol: str, currency: str = "GBP") -> str:
    """The app's ticker for a coin as Revolut writes it: ETH bought in pounds is ETH-GBP."""
    sym = symbol.strip().upper()
    return sym if is_crypto(sym) else f"{sym}-{(currency or 'GBP').upper()}"


def suffix_of(ticker: str) -> str:
    t = ticker.upper()
    if t.endswith("=X") or t.startswith("^") or is_crypto(t):
        return "?"
    if "." in t:
        suf = "." + t.rsplit(".", 1)[1]
        # US share classes like BRK.B are written BRK-B on Yahoo; treat unknown 1-letter suffix as US
        if suf.upper() in {k.upper() for k in EXCHANGES}:
            return next(k for k in EXCHANGES if k.upper() == suf.upper())
        return "?"
    return ""


def exchange_for(ticker: str) -> Exchange | None:
    return EXCHANGES.get(suffix_of(ticker))


def region_for(ticker: str) -> str:
    ex = exchange_for(ticker)
    return ex.region if ex else "Other"


def normalise_unit(price: float | None, unit: str | None) -> tuple[float | None, str | None]:
    """Convert a price in a sub-unit (GBp) to its major currency. Returns (price, currency)."""
    if unit in SUBUNITS:
        major, div = SUBUNITS[unit]
        return (None if price is None else price / div), major
    return price, unit


def market_status(ticker: str, now: datetime | None = None) -> str:
    if is_crypto(ticker):
        return "open"  # coins trade round the clock, weekends included
    ex = exchange_for(ticker)
    if ex is None:
        return "unknown"
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(ZoneInfo(ex.tz))
    if local.weekday() >= 5:
        return "closed"
    t = local.time()
    if ex.open <= t < ex.close:
        return "open"
    return "closed"


def is_plausible_ticker(ticker: str) -> bool:
    import re

    return bool(re.fullmatch(r"[A-Z0-9][A-Z0-9\-&]{0,9}(\.[A-Z]{1,3})?", ticker.upper()))


# --------------------------------------------------------------------------- funds
_FUND_WORDS = re.compile(r"\b(ETF|ETC|UCITS|INDEX FUND|TRACKER|ACC\)?$|OEIC|UNIT TRUST)\b", re.I)
_INDEX_PATTERNS = [
    ("S&P 500", re.compile(r"S&?P\s*500", re.I)),
    ("NASDAQ-100", re.compile(r"NASDAQ[\s-]*100", re.I)),
    ("FTSE All-World", re.compile(r"FTSE\s*ALL[\s-]*WORLD", re.I)),
    ("World ex US", re.compile(r"WORLD\s*EX[\s-]*USA?\b", re.I)),          # before "MSCI World": it holds no US
    ("MSCI World", re.compile(r"MSCI\s*WORLD|ALL\s*COUNTRY\s*WORLD|ACWI", re.I)),
    ("Europe ex UK", re.compile(r"EUROPE\s*EX[\s-]*UK", re.I)),
    ("Developed Europe", re.compile(r"DEVELOPED\s*EUROPE|MSCI\s*EUROPE", re.I)),
    ("Asia Pacific ex Japan", re.compile(r"ASIA\s*PACIFIC\s*EX[\s-]*JAPAN", re.I)),   # before "Japan"
    ("Japan", re.compile(r"\b(FTSE|MSCI)\s*JAPAN", re.I)),
    ("Emerging Markets", re.compile(r"EMERGING\s*MARKETS|\bMSCI\s*EM\b", re.I)),
    ("FTSE 100", re.compile(r"FTSE\s*100", re.I)),
    ("FTSE 250", re.compile(r"FTSE\s*250", re.I)),
    ("STOXX 600", re.compile(r"STOXX\s*(EUROPE\s*)?600", re.I)),
]
# approximate US weight of each index, used only for look-through warnings
INDEX_US_WEIGHT = {"S&P 500": 1.0, "NASDAQ-100": 0.97, "FTSE All-World": 0.62, "MSCI World": 0.72,
                   "FTSE 100": 0.0, "FTSE 250": 0.0, "STOXX 600": 0.0, "World ex US": 0.0, "Europe ex UK": 0.0,
                   "Developed Europe": 0.0, "Asia Pacific ex Japan": 0.0, "Japan": 0.0, "Emerging Markets": 0.0}


# Approximate index composition (rounded, late-2025 factsheets) for look-through charts only.
# Labelled as approximate wherever shown; never used for valuation or scoring.
_SP500_SECTORS = {"Technology": 34, "Financial Services": 13, "Communication Services": 10, "Consumer Cyclical": 10,
                  "Healthcare": 9, "Industrials": 8, "Consumer Defensive": 5, "Energy": 3, "Utilities": 3,
                  "Real Estate": 2, "Basic Materials": 2}
_WORLD_SECTORS = {"Technology": 27, "Financial Services": 16, "Industrials": 11, "Consumer Cyclical": 10,
                  "Healthcare": 9, "Communication Services": 8, "Consumer Defensive": 5, "Energy": 4,
                  "Basic Materials": 4, "Utilities": 3, "Real Estate": 3}
_UK_SECTORS = {"Financial Services": 23, "Consumer Defensive": 15, "Healthcare": 12, "Industrials": 12,
               "Energy": 11, "Basic Materials": 7, "Consumer Cyclical": 7, "Utilities": 5,
               "Communication Services": 4, "Technology": 2, "Real Estate": 2}
INDEX_LOOKTHROUGH = {
    "S&P 500": {"region": {"US": 100}, "sector": _SP500_SECTORS},
    "NASDAQ-100": {"region": {"US": 97, "Other": 3},
                   "sector": {"Technology": 60, "Communication Services": 16, "Consumer Cyclical": 13,
                              "Healthcare": 5, "Consumer Defensive": 4, "Industrials": 2}},
    "FTSE All-World": {"region": {"US": 62, "EU": 12, "UK": 3, "Japan": 5, "Emerging": 10, "Other": 8},
                       "sector": _WORLD_SECTORS},
    "MSCI World": {"region": {"US": 72, "EU": 13, "UK": 3, "Japan": 5, "Other": 7}, "sector": _WORLD_SECTORS},
    "FTSE 100": {"region": {"UK": 100}, "sector": _UK_SECTORS},
    "FTSE 250": {"region": {"UK": 100}, "sector": _UK_SECTORS},
    "STOXX 600": {"region": {"EU": 78, "UK": 22}, "sector": _WORLD_SECTORS},
    # regional funds: where the money sits (rounded from December 2026 factsheets); sectors are not broken out
    "World ex US": {"region": {"EU": 45, "Japan": 21, "UK": 12, "Other": 22}},
    "Europe ex UK": {"region": {"EU": 100}},
    "Developed Europe": {"region": {"EU": 78, "UK": 22}},
    "Asia Pacific ex Japan": {"region": {"Other": 100}},
    "Japan": {"region": {"Japan": 100}},
    "Emerging Markets": {"region": {"Emerging": 100}},
}


def fund_split(name: str | None, dim: str) -> dict[str, float] | None:
    """Approximate breakdown of a tracked index along `dim` ("region" or "sector"), as fractions summing to 1."""
    idx = tracked_index(name)
    w = INDEX_LOOKTHROUGH.get(idx or "", {}).get(dim)
    if not w:
        return None
    tot = sum(w.values())
    return {k: v / tot for k, v in w.items()}


def _text(v) -> str | None:
    """Names can arrive as NaN from DataFrames (pandas 3 string columns): treat anything non-text as missing."""
    return v if isinstance(v, str) and v else None


def is_fund(name: str | None, quote_type: str | None = None) -> bool:
    name, quote_type = _text(name), _text(quote_type)
    if quote_type and quote_type.upper() in ("ETF", "MUTUALFUND"):
        return True
    return bool(name and re.search(r"\b(ETF|ETC|UCITS|INDEX FUND|TRACKER|OEIC|UNIT TRUST)\b", name, re.I))


def tracked_index(name: str | None) -> str | None:
    name = _text(name)
    for label, pat in _INDEX_PATTERNS:
        if name and pat.search(name):
            return label
    return None
