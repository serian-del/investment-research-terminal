"""What the terminal watches besides your holdings. Editable from Settings (stored as `terminal_universe`)."""
from __future__ import annotations

# group -> [(label, yahoo symbol, unit)]  unit: "" price, "%" yield in percent, "x" fx rate
DEFAULT_MONITOR: dict[str, list[tuple[str, str, str]]] = {
    "US": [("S&P 500", "^GSPC", ""), ("Nasdaq 100", "^NDX", ""), ("Dow Jones", "^DJI", ""),
           ("Russell 2000", "^RUT", "")],
    "UK & Europe": [("FTSE 100", "^FTSE", ""), ("FTSE 250", "^FTMC", ""), ("Euro Stoxx 50", "^STOXX50E", ""),
                    ("STOXX Europe 600", "^STOXX", ""), ("DAX (Germany)", "^GDAXI", ""),
                    ("CAC 40 (France)", "^FCHI", ""), ("SMI (Switzerland)", "^SSMI", ""),
                    ("AEX (Netherlands)", "^AEX", ""), ("IBEX 35 (Spain)", "^IBEX", ""),
                    ("FTSE MIB (Italy)", "FTSEMIB.MI", "")],
    "Asia-Pacific": [("Nikkei 225 (Japan)", "^N225", ""), ("Hang Seng (Hong Kong)", "^HSI", ""),
                     ("Shanghai Composite", "000001.SS", ""),
                     ("Nifty 50 (India)", "^NSEI", ""), ("KOSPI (South Korea)", "^KS11", ""),
                     ("Taiwan Weighted", "^TWII", ""), ("ASX 200 (Australia)", "^AXJO", ""),
                     ("Straits Times (Singapore)", "^STI", "")],
    "Americas & emerging": [("TSX (Canada)", "^GSPTSE", ""), ("Bovespa (Brazil)", "^BVSP", ""),
                            ("IPC (Mexico)", "^MXX", ""), ("Emerging markets fund", "EEM", ""),
                            ("World ex-US fund", "ACWX", "")],
    "Futures & vol": [("S&P fut", "ES=F", ""), ("Nasdaq fut", "NQ=F", ""), ("VIX", "^VIX", ""),
                      ("MOVE (bond vol)", "^MOVE", "")],
    # The eleven sectors of the S&P 500, each through its SPDR fund: which parts of the market are leading.
    "US sectors": [("Technology", "XLK", ""), ("Communication", "XLC", ""), ("Consumer discretionary", "XLY", ""),
                   ("Financials", "XLF", ""), ("Health care", "XLV", ""), ("Industrials", "XLI", ""),
                   ("Consumer staples", "XLP", ""), ("Energy", "XLE", ""), ("Materials", "XLB", ""),
                   ("Utilities", "XLU", ""), ("Real estate", "XLRE", "")],
    "US yields": [("3M T-bill", "^IRX", "%"), ("5Y", "^FVX", "%"), ("10Y", "^TNX", "%"), ("30Y", "^TYX", "%")],
    "FX": [("GBP/USD", "GBPUSD=X", "x"), ("GBP/EUR", "GBPEUR=X", "x"), ("EUR/USD", "EURUSD=X", "x"),
           ("USD/JPY", "USDJPY=X", "x"), ("Dollar index", "DX-Y.NYB", "")],
    "Commodities": [("Gold", "GC=F", ""), ("Silver", "SI=F", ""), ("WTI crude", "CL=F", ""),
                    ("Brent", "BZ=F", ""), ("Nat gas", "NG=F", ""), ("Copper", "HG=F", "")],
    "Crypto": [("Bitcoin", "BTC-USD", ""), ("Ether", "ETH-USD", "")],
}

# The groups that make up the world equity board, in display order ("Europe & Asia" is the name boards stored
# before the regions were split, and customised layouts may still use it), and a short label for each.
INDEX_GROUPS = ["US", "UK & Europe", "Europe & Asia", "Asia-Pacific", "Americas & emerging", "Futures & vol"]
SECTOR_GROUP = "US sectors"
# The home screen has room for about twenty: the headline index or two for each part of the world. <WEI> has all.
HOME_INDICES = ["^GSPC", "^NDX", "^DJI", "^RUT", "^FTSE", "^FTMC", "^STOXX50E", "^GDAXI", "^N225", "^HSI",
                "000001.SS", "^NSEI", "^KS11", "^GSPTSE", "^BVSP", "EEM", "ES=F", "NQ=F", "^VIX", "^MOVE"]
AREA = {"US": "US", "UK & Europe": "Europe", "Europe & Asia": "Eur/Asia", "Asia-Pacific": "Asia",
        "Americas & emerging": "Americas", "Futures & vol": "Futures", "US sectors": "Sector"}

# Peers shown on your own dashboard for a holding. Any other security
# gets its peers from `equity_plus.peers`.
DEFAULT_PEERS: dict[str, list[str]] = {
    "GOOGL": ["META", "MSFT", "AMZN", "AAPL", "NFLX", "XLC", "^NDX"],
}

# The biggest names inside S&P 500 / FTSE All-World trackers: what actually moves your ETFs day to day.
DEFAULT_LOOKTHROUGH = ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "AVGO", "TSLA", "BRK-B", "JPM", "LLY"]


def monitor_config(s=None) -> dict[str, list[tuple[str, str, str]]]:
    cfg = None
    if s is not None:
        from invterm.db.session import get_setting

        cfg = get_setting(s, "terminal_monitor", None)
    if not cfg:
        return DEFAULT_MONITOR
    return {g: [tuple(x) for x in items] for g, items in cfg.items()}


def peers_for(ticker: str, s=None) -> list[str]:
    cfg = None
    if s is not None:
        from invterm.db.session import get_setting

        cfg = get_setting(s, "terminal_peers", None)
    return list((cfg or DEFAULT_PEERS).get(ticker.upper(), []))


def lookthrough(s=None) -> list[str]:
    if s is not None:
        from invterm.db.session import get_setting

        v = get_setting(s, "terminal_lookthrough", None)
        if v:
            return list(v)
    return list(DEFAULT_LOOKTHROUGH)


def coverage(s, held: list[str]) -> list[str]:
    """Every equity the terminal follows for news, filings and earnings: holdings, their peers, ETF look-through."""
    out = list(dict.fromkeys(held))
    for t in held:
        out += peers_for(t, s)
    out += lookthrough(s)
    return [t for t in dict.fromkeys(out) if not t.startswith("^")]


# --------------------------------------------------------------------------- heatmaps <HMAP>
# group -> [(label, yahoo symbol)]. Sectors are shown through the fund that tracks each one, so one price says
# how the whole sector moved. Europe uses the iShares STOXX Europe 600 sector funds listed on Xetra.
HEATMAPS: dict[str, list[tuple[str, str]]] = {
    "US sectors": [(lab, sym) for lab, sym, _ in DEFAULT_MONITOR["US sectors"]],
    "Europe sectors": [("Banks", "EXV1.DE"), ("Technology", "EXV3.DE"), ("Health care", "EXV4.DE"),
                       ("Oil & gas", "EXH1.DE"), ("Basic resources", "EXV6.DE"), ("Industrials", "EXH4.DE"),
                       ("Autos", "EXV5.DE"), ("Utilities", "EXH9.DE"), ("Food & drink", "EXH3.DE"),
                       ("Telecoms", "EXV2.DE"), ("Insurance", "EXH5.DE"), ("Construction", "EXV8.DE"),
                       ("Personal goods", "EXH7.DE"), ("Real estate", "EXI5.DE"), ("Travel & leisure", "EXV9.DE")],
    "Themes": [("Semiconductors", "SMH"), ("Software", "IGV"), ("Cyber security", "CIBR"), ("Robotics & AI", "BOTZ"),
               ("Innovation (ARK)", "ARKK"), ("Clean energy", "ICLN"), ("Solar", "TAN"), ("Uranium", "URA"),
               ("Lithium & batteries", "LIT"), ("Defence", "ITA"), ("Gold miners", "GDX"), ("Biotech", "XBI"),
               ("China internet", "KWEB"), ("Home builders", "XHB"), ("Regional banks", "KRE")],
    "US leaders": [(t, t) for t in ("AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "AVGO", "TSLA", "BRK-B", "LLY",
                                    "JPM", "V", "XOM", "WMT", "COST", "NFLX", "AMD", "ORCL", "PLTR", "UNH")],
    "UK leaders": [(lab, sym) for lab, sym in (
        ("AstraZeneca", "AZN.L"), ("HSBC", "HSBA.L"), ("Shell", "SHEL.L"), ("Unilever", "ULVR.L"), ("BP", "BP.L"),
        ("Rolls-Royce", "RR.L"), ("RELX", "REL.L"), ("GSK", "GSK.L"), ("BAT", "BATS.L"), ("Rio Tinto", "RIO.L"),
        ("BAE Systems", "BA.L"), ("LSE Group", "LSEG.L"), ("Barclays", "BARC.L"), ("Lloyds", "LLOY.L"),
        ("National Grid", "NG.L"), ("Diageo", "DGE.L"), ("Glencore", "GLEN.L"), ("Tesco", "TSCO.L"),
        ("3i", "III.L"), ("Prudential", "PRU.L"))],
    "Europe leaders": [(lab, sym) for lab, sym in (
        ("ASML", "ASML.AS"), ("SAP", "SAP.DE"), ("LVMH", "MC.PA"), ("Novo Nordisk", "NOVO-B.CO"),
        ("Nestlé", "NESN.SW"), ("Roche", "ROG.SW"), ("Novartis", "NOVN.SW"), ("Siemens", "SIE.DE"),
        ("TotalEnergies", "TTE.PA"), ("Schneider", "SU.PA"), ("Allianz", "ALV.DE"), ("L'Oréal", "OR.PA"),
        ("Airbus", "AIR.PA"), ("Deutsche Telekom", "DTE.DE"), ("Santander", "SAN.MC"), ("Rheinmetall", "RHM.DE"),
        ("Hermès", "RMS.PA"), ("Inditex", "ITX.MC"), ("UniCredit", "UCG.MI"), ("Ferrari", "RACE.MI"))],
}
HEATMAP_HOME = ["US sectors", "Europe sectors", "Themes"]
