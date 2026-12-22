"""Bloomberg-style command line: type a ticker and/or a function code, e.g. `AAPL GP`, `WEI`, `ECO`.

Parsing is pure (no data access) so it is easy to test and to reuse from the CLI.
"""
from __future__ import annotations

from dataclasses import dataclass

# code -> (needs a ticker, description)
FUNCTIONS: dict[str, tuple[bool, str]] = {
    "DES": (True, "Full research page: price, the terminal's verdict, chart, key facts, news"),
    "GP": (True, "Price chart (1 year, daily) with your average cost and alert levels"),
    "GIP": (True, "Intraday chart (today, 5-minute bars)"),
    "N": (True, "News for the security"),
    "CF": (True, "Company filings from SEC EDGAR (US companies)"),
    "ERN": (True, "Key dates for the security: earnings, dividends, your own dates, past reports"),
    "RV": (True, "Relative value: the security against its peers"),
    "COMP": (True, "Comparison chart: returns against peers and indices"),
    "FA": (True, "Financial statements: income, balance sheet, cash flow"),
    "ANR": (True, "Analyst ratings, price targets, upgrades and downgrades"),
    "EE": (True, "Earnings estimates, surprises and estimate trend"),
    "HDS": (True, "Holders: institutions, funds, insider transactions"),
    "DVD": (True, "Dividend history and yield"),
    "OMON": (True, "Options chain with implied volatility (US listings)"),
    "OVDV": (True, "Volatility surface: implied volatility by strike and expiry, and the move the market expects"),
    "SPLC": (True, "Supply chain: the companies whose annual reports name this one (US filings)"),
    "HP": (True, "Historical prices, day by day"),
    "SENT": (True, "Sentiment: news tone (GDELT, Marketaux), StockTwits, Reddit mentions"),
    "FUND": (True, "ETF factsheet: cost, size, replication, top holdings, sectors, countries"),
    "RNS": (True, "London Stock Exchange regulatory announcements (UK listings)"),
    "RES": (True, "Full research report (scores, levels, sizing)"),
    "PORT": (False, "Portfolio blotter by account"),
    "WEI": (False, "World equity indices and futures"),
    "MON": (False, "Full market monitor (indices, yields, FX, commodities, crypto, peers)"),
    "GOVT": (False, "Government bond yields (US and UK)"),
    "FX": (False, "Currencies"),
    "CMDTY": (False, "Commodities"),
    "MOST": (False, "Market movers: top gainers, losers, most active (US)"),
    "GC": (False, "Yield curves: US Treasuries and UK gilts, now vs 1 month and 1 year ago"),
    "ECO": (False, "Economics: this week's releases, rate odds, forecasts, bond yields, the macro board"),
    "EVTS": (False, "Market calendar: the week's economic releases and the biggest earnings reports"),
    "TOP": (False, "World market news by region and topic, with your holdings marked"),
    "ALRT": (False, "Open alerts"),
    "BRIEF": (False, "Today's morning brief"),
    "AUTO": (False, "What runs on its own, and when it last ran"),
    "HELP": (False, "List of commands"),
}
ALIASES = {"Q": "DES", "CHART": "GP", "NEWS": "N", "FIL": "CF", "FILINGS": "CF", "EARN": "ERN", "DATES": "ERN", "EVT": "ERN", "PEERS": "RV",
           "MARKETS": "MON", "MACRO": "ECO", "CAL": "EVTS", "ALERTS": "ALRT", "?": "HELP", "RATES": "GOVT",
           "PF": "PORT", "MORNING": "BRIEF", "MOVERS": "MOST", "CURVE": "GC", "OPTIONS": "OMON",
           "ANALYSTS": "ANR", "DIV": "DVD", "HOLDERS": "HDS", "EST": "EE", "REPORT": "RES",
           "SENTIMENT": "SENT", "MOOD": "SENT", "ETF": "FUND", "FACTSHEET": "FUND", "ANNOUNCEMENTS": "RNS", "HS": "COMP",
           "G": "GP", "VOL": "OVDV", "SKEW": "OVDV", "SUPPLY": "SPLC", "CHAIN": "SPLC"}


@dataclass
class Command:
    func: str
    ticker: str | None = None
    error: str | None = None


def resolve_ticker(raw: str, known: list[str] | None = None) -> str:
    """`csp1` -> `CSP1.L` when you hold CSP1.L; otherwise upper-cased as typed."""
    t = raw.strip().upper().replace(" EQUITY", "").replace(" US", "").replace(" LN", ".L")
    for k in known or []:
        if k.upper() == t or k.upper().split(".")[0] == t:
            return k.upper()
    return t


def parse(text: str, known: list[str] | None = None) -> Command:
    words = [w for w in (text or "").replace("<GO>", " ").replace("<go>", " ").split() if w]
    if not words:
        return Command("HELP")
    up = [w.upper() for w in words]
    up = [ALIASES.get(w, w) for w in up]
    # function alone
    if len(up) == 1 and up[0] in FUNCTIONS:
        need, _ = FUNCTIONS[up[0]]
        if need:
            return Command(up[0], None, f"{up[0]} needs a ticker first, e.g. AAPL {up[0]}")
        return Command(up[0])
    # function anywhere, ticker = the remaining word(s)
    func = next((w for w in reversed(up) if w in FUNCTIONS), None)
    rest = [w for w, u in zip(words, up) if u != func] if func else words
    if not rest:
        return Command(func or "HELP")
    ticker = resolve_ticker(" ".join(rest), known)
    if not func:
        func = "DES"
    elif not FUNCTIONS[func][0]:
        return Command(func)  # e.g. "AAPL PORT" -> just the portfolio
    return Command(func, ticker)


def help_rows() -> list[dict]:
    return [{"command": (f"<ticker> {k}" if need else k), "what it shows": d} for k, (need, d) in FUNCTIONS.items()]
