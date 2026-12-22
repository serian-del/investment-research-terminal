"""Per-security and market-wide equity functions added on top of `security.py`:

    OVDV   volatility surface from the listed options (US listings, Yahoo, about 15 minutes behind)
    EQS    live screen of whole markets by size, value, yield and momentum (Yahoo's screener)
    IPO    new listings calendar (Nasdaq's public calendar: US listings)
    G      chart studies (Bollinger bands, RSI, MACD) computed from the bars on screen
"""
from __future__ import annotations

import re
from datetime import date, datetime

import pandas as pd

from invterm.terminal.security import _offline, _safe, _t, ttl_cache
from invterm.terminal.world import nasdaq_json

# --------------------------------------------------------------------------- OVDV
MONEYNESS = [80, 90, 95, 100, 105, 110, 120]


def smile_row(calls: pd.DataFrame, puts: pd.DataFrame, spot: float, levels=MONEYNESS) -> dict[int, float | None]:
    """Implied volatility (percent) at each strike level, as a percent of the share price. Out-of-the-money
    options are used on each side (puts below the price, calls above) because they trade the most."""
    def clean(df):
        if df is None or not len(df) or "impliedVolatility" not in df:
            return pd.DataFrame(columns=["strike", "iv"])
        d = df[["strike", "impliedVolatility"]].rename(columns={"impliedVolatility": "iv"}).dropna()
        return d[(d["iv"] > 0.01) & (d["iv"] < 5)].sort_values("strike")

    c, p = clean(calls), clean(puts)
    out = {}
    for lv in levels:
        k = spot * lv / 100
        src = p if lv < 100 else c if lv > 100 else pd.concat([c, p])
        if not len(src):
            out[lv] = None
            continue
        near = src.assign(gap=(src["strike"] - k).abs()).sort_values("gap")
        best = near.iloc[0]
        out[lv] = float(near[near["gap"] <= best["gap"] + 1e-9]["iv"].mean() * 100) \
            if best["gap"] <= spot * 0.035 else None
    return out


def surface_frame(chains: list[tuple[str, pd.DataFrame, pd.DataFrame]], spot: float,
                  today: date | None = None) -> pd.DataFrame:
    """One row per expiry: days to go, volatility at each strike level, and the move the market expects by then."""
    today = today or date.today()
    rows = []
    for expiry, calls, puts in chains:
        days = (date.fromisoformat(expiry) - today).days
        if days <= 0:
            continue
        sm = smile_row(calls, puts, spot)
        atm = sm.get(100)
        row = {"expiry": expiry, "days": days, **{f"{k}%": v for k, v in sm.items()}}
        row["expected_move_pct"] = atm * (days / 365) ** 0.5 if atm else None
        row["skew"] = (sm[90] - sm[110]) if sm.get(90) and sm.get(110) else None
        rows.append(row)
    return pd.DataFrame(rows)


def pick_expiries(expiries: list[str], today: date | None = None, n: int = 7) -> list[str]:
    """A spread of expiries from next week to about two years out (not just the nearest weeklies)."""
    today = today or date.today()
    wanted = [7, 30, 60, 90, 180, 365, 730]
    live = [e for e in expiries if (date.fromisoformat(e) - today).days >= 3]
    out = []
    for w in wanted[:n]:
        if not live:
            break
        best = min(live, key=lambda e: abs((date.fromisoformat(e) - today).days - w))
        if best not in out:
            out.append(best)
    return sorted(out)


@ttl_cache(900)
def vol_surface(symbol: str) -> pd.DataFrame:
    if _offline():
        return pd.DataFrame()
    t = _t(symbol)
    exps = list(_safe(lambda: t.options, ()) or ())
    spot = _safe(lambda: float(t.fast_info.last_price))
    if not exps or not spot:
        return pd.DataFrame()
    chains = []
    for e in pick_expiries(exps):
        ch = _safe(lambda: t.option_chain(e))
        if ch is not None:
            chains.append((e, ch.calls, ch.puts))
    df = surface_frame(chains, spot)
    df.attrs["spot"] = spot
    return df


# --------------------------------------------------------------------------- EQS
EQS_REGIONS = {"United States": "us", "United Kingdom": "gb", "Germany": "de", "France": "fr",
               "Netherlands": "nl", "Switzerland": "ch", "Japan": "jp", "Hong Kong": "hk", "India": "in",
               "Canada": "ca", "Australia": "au"}
EQS_SECTORS = ["Technology", "Financial Services", "Healthcare", "Consumer Cyclical", "Industrials",
               "Communication Services", "Consumer Defensive", "Energy", "Basic Materials", "Real Estate",
               "Utilities"]
# Yahoo's screener filters London companies on a size in pence (the figure it returns is in pounds), so the
# filter has to be scaled to match
CAP_UNIT = {"gb": 100.0}
EQS_SORTS = {"Largest first": ("intradaymarketcap", False), "Biggest gain today": ("percentchange", False),
             "Biggest fall today": ("percentchange", True), "Most traded today": ("dayvolume", False),
             "Cheapest on earnings": ("peratio.lasttwelvemonths", True)}


def eqs_criteria(region: str, sectors: list[str] | None = None, min_cap_bn: float = 0, max_cap_bn: float = 0,
                 max_pe: float = 0, min_yield: float = 0, min_growth: float = 0, min_roe: float = 0,
                 min_day_move: float | None = None, max_day_move: float | None = None,
                 max_from_high: float = 0) -> list[tuple[str, str, list]]:
    """The filters as (operator, field, values) triples: testable without Yahoo's query classes."""
    out: list[tuple[str, str, list]] = [("eq", "region", [region])]
    if sectors:
        out.append(("is-in", "sector", list(sectors)))
    unit = CAP_UNIT.get(region, 1.0)
    if min_cap_bn:
        out.append(("gt", "intradaymarketcap", [min_cap_bn * 1e9 * unit]))
    if max_cap_bn:
        out.append(("lt", "intradaymarketcap", [max_cap_bn * 1e9 * unit]))
    if max_pe:
        out.append(("btwn", "peratio.lasttwelvemonths", [0, max_pe]))
    if min_yield:
        out.append(("gt", "forward_dividend_yield", [min_yield]))
    if min_growth:
        out.append(("gt", "totalrevenues1yrgrowth.lasttwelvemonths", [min_growth]))
    if min_roe:
        out.append(("gt", "returnonequity.lasttwelvemonths", [min_roe]))
    if min_day_move is not None:
        out.append(("gt", "percentchange", [min_day_move]))
    if max_day_move is not None:
        out.append(("lt", "percentchange", [max_day_move]))
    if max_from_high:
        out.append(("lt", "fiftytwowkpercentchange", [max_from_high]))
    return out


def parse_screen(payload: dict) -> pd.DataFrame:
    rows = []
    for q in (payload or {}).get("quotes") or []:
        hi, px = q.get("fiftyTwoWeekHigh"), q.get("regularMarketPrice")
        rows.append({"ticker": q.get("symbol"), "name": q.get("shortName") or q.get("longName"),
                     "exchange": q.get("fullExchangeName") or q.get("exchange"), "ccy": q.get("currency"),
                     "price": px, "day_pct": q.get("regularMarketChangePercent"),
                     "market_cap": q.get("marketCap"), "pe": q.get("trailingPE"), "fwd_pe": q.get("forwardPE"),
                     "div_yield": q.get("dividendYield"), "yr_pct": q.get("fiftyTwoWeekChangePercent"),
                     "from_high_pct": (px / hi - 1) * 100 if hi and px else None,
                     "rating": (q.get("averageAnalystRating") or "").split(" - ")[-1]})
    df = pd.DataFrame(rows)
    if len(df):
        df = df[df["ticker"].notna()].reset_index(drop=True)
        for c in ("price", "day_pct", "market_cap", "pe", "fwd_pe", "div_yield", "yr_pct", "from_high_pct"):
            df[c] = pd.to_numeric(df[c], errors="coerce")
        df.attrs["total"] = (payload or {}).get("total")
    return df


def home_lines(df: pd.DataFrame, region: str) -> pd.DataFrame:
    """Drop the foreign shares that also trade on London's international order book (tickers like 0JC3.L) and
    preference lines (BP-A.L), which a UK screen would otherwise be full of."""
    if region != "gb" or df is None or not len(df):
        return df
    t = df["ticker"].astype(str)
    keep = t.str.endswith(".L") & ~t.str.contains("-") & ~t.str[0].str.isdigit()
    if "ccy" in df:  # a Japanese or Swiss company's London line is quoted in its home currency
        keep &= df["ccy"].isna() | df["ccy"].isin(["GBp", "GBP", "USD", "EUR"])
    out = df[keep].reset_index(drop=True)
    out.attrs.update(df.attrs)
    return out


@ttl_cache(300)
def eqs(criteria: tuple, sort: str = "Largest first", size: int = 100) -> pd.DataFrame:
    """Run a live screen. `criteria` is a tuple of (operator, field, tuple(values))."""
    if _offline():
        return pd.DataFrame()
    import yfinance as yf

    def build():
        parts = []
        for op, field, vals in criteria:
            vals = list(vals)
            if op == "is-in":
                parts.append(yf.EquityQuery("or", [yf.EquityQuery("eq", [field, v]) for v in vals])
                             if len(vals) > 1 else yf.EquityQuery("eq", [field, vals[0]]))
            else:
                parts.append(yf.EquityQuery(op, [field, *vals]))
        q = parts[0] if len(parts) == 1 else yf.EquityQuery("and", parts)
        field, asc = EQS_SORTS.get(sort, EQS_SORTS["Largest first"])
        return yf.screen(q, size=size, sortField=field, sortAsc=asc)

    res = _safe(build, {})
    return parse_screen(res if isinstance(res, dict) else {})


def freeze(criteria: list[tuple[str, str, list]]) -> tuple:
    return tuple((op, f, tuple(v)) for op, f, v in criteria)


# --------------------------------------------------------------------------- IPO
def _money(text) -> float | None:
    try:
        return float(str(text).replace("$", "").replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _us_date(text) -> date | None:
    try:
        return datetime.strptime(str(text).strip(), "%m/%d/%Y").date()
    except (TypeError, ValueError):
        return None


def parse_nasdaq_ipos(payload: dict) -> pd.DataFrame:
    """Nasdaq IPO calendar for one month -> one table with a stage per row (expected, priced, filed, withdrawn)."""
    d = (payload or {}).get("data") or {}
    rows = []

    def add(stage, items, date_key, price_key="proposedSharePrice"):
        for r in items or []:
            rows.append({"stage": stage, "deal_id": str(r.get("dealID") or ""), "date": _us_date(r.get(date_key)),
                         "ticker": r.get("proposedTickerSymbol") or "", "company": r.get("companyName") or "",
                         "exchange": r.get("proposedExchange") or "", "price": str(r.get(price_key) or ""),
                         "shares": _money(r.get("sharesOffered")),
                         "raising_usd": _money(r.get("dollarValueOfSharesOffered"))})

    add("Expected", (((d.get("upcoming") or {}).get("upcomingTable") or {}).get("rows")), "expectedPriceDate")
    add("Priced", ((d.get("priced") or {}).get("rows")), "pricedDate")
    add("Filed", ((d.get("filed") or {}).get("rows")), "filedDate")
    add("Withdrawn", ((d.get("withdrawn") or {}).get("rows")), "withdrawDate")
    return pd.DataFrame(rows)


IPO_FIELDS = ["Exchange", "ProposedSharePrice", "SharesOffered", "DollarValueOfSharesOffered", "SharesOutstanding",
              "NumberOfEmployees", "CEO", "Address", "CompanyWebsite", "LockupPeriodNumberofDays",
              "LockupPeriodExpirationDate", "QuietPeriodExpirationDate", "TotalExpenseOfTheOffering", "FiscalYearEnd"]


def parse_ipo_overview(payload: dict) -> dict:
    """Nasdaq's page for one IPO -> {'facts': [(label, value)], 'about': text, 'cik': ..., 'status': ...}."""
    d = (payload or {}).get("data") or {}
    po = d.get("poOverview") or {}

    def val(key):
        v = (po.get(key) or {}).get("value")
        if isinstance(v, float) and v == int(v):
            v = f"{int(v):,}"
        v = "" if v is None else str(v).strip()
        us = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", v)   # Nasdaq writes dates the US way: say them plainly
        if us:
            try:
                v = f"{date(int(us.group(3)), int(us.group(1)), int(us.group(2))):%d %b %Y}"
            except ValueError:
                pass
        return "" if v in ("--", "N/A") else re.sub(r"\s+", " ", v)

    facts = [((po.get(k) or {}).get("label") or k, val(k)) for k in IPO_FIELDS if val(k)]
    about = ((d.get("companyInformation") or {}).get("companyDescription") or "").strip()
    about = re.sub(r"(?<!\n)\n(?!\n)", " ", about.split("\n---")[0]).strip()
    if not facts and not about:
        return {}
    return {"facts": facts, "about": about, "cik": val("SECCIK"), "status": val("DealStatus"),
            "symbol": val("Symbol"), "company": val("CompanyName")}


@ttl_cache(6 * 3600)
def ipo_overview(deal_id: str) -> dict:
    """Everything Nasdaq publishes about one listing (free, no key)."""
    if _offline() or not deal_id or not re.fullmatch(r"[0-9\-]{3,30}", deal_id):
        return {}
    raw = _safe(lambda: nasdaq_json("https://api.nasdaq.com/api/ipo/overview/", {"dealId": deal_id}))
    return parse_ipo_overview(raw) if isinstance(raw, dict) else {}


@ttl_cache(3 * 3600)
def ipo_calendar(months: int = 2) -> pd.DataFrame:
    """This month's and next month's US listings."""
    if _offline():
        return pd.DataFrame()
    today = date.today()
    frames = []
    y, mth = today.year, today.month
    for _ in range(months):
        raw = _safe(lambda: nasdaq_json("https://api.nasdaq.com/api/ipo/calendar", {"date": f"{y}-{mth:02d}"}))
        if isinstance(raw, dict):
            frames.append(parse_nasdaq_ipos(raw))
        y, mth = (y + 1, 1) if mth == 12 else (y, mth + 1)
    frames = [f for f in frames if len(f)]
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True).drop_duplicates(["stage", "ticker", "company", "date"])
    order = {"Expected": 0, "Priced": 1, "Filed": 2, "Withdrawn": 3}
    return df.sort_values(by=["stage", "date"], key=lambda c: c.map(order) if c.name == "stage" else c,
                          ascending=[True, False]).reset_index(drop=True)


# --------------------------------------------------------------------------- RV / COMP: peers for any security
def group_peers(symbol: str) -> tuple[list[str], str]:
    """Peers from the terminal's own lists of linked companies (the ones the pairs page uses)."""
    from invterm.research.pairs import DEFAULT_GROUPS

    sym = symbol.upper()
    for name, members in DEFAULT_GROUPS.items():
        if sym in members and not name.lower().startswith("your "):
            return [m for m in members if m != sym], name
    return [], ""


def parse_industry_peers(index, symbol: str, limit: int = 7) -> list[str]:
    """The biggest companies of an industry, as Yahoo lists them, without the security itself."""
    sym = symbol.upper()
    return [str(t).upper() for t in list(index) if str(t).upper() != sym][:limit]


@ttl_cache(6 * 3600)
def industry_peers(symbol: str, limit: int = 7) -> tuple[list[str], str]:
    """The largest US-listed companies in the same industry, from Yahoo (works for any company it classifies)."""
    if _offline():
        return [], ""
    import yfinance as yf

    from invterm.terminal.security import info

    inf = info(symbol) or {}
    key = inf.get("industryKey")
    if not key:
        return [], ""
    top = _safe(lambda: yf.Industry(key).top_companies, None)
    if top is None or not len(top):
        return [], ""
    return parse_industry_peers(top.index, symbol, limit), str(inf.get("industry") or key)


def peers(symbol: str, s=None, limit: int = 7) -> tuple[list[str], str]:
    """(peers, where the list came from) for ANY security, held or not: your own list in Settings if you made
    one, then the terminal's groups of linked companies, then the biggest names in its industry."""
    cfg = None
    if s is not None:
        from invterm.db.session import get_setting

        cfg = get_setting(s, "terminal_peers", None)
    own = [p for p in (cfg or {}).get(symbol.upper(), []) if p.upper() != symbol.upper()]
    if own:
        return own[:limit], "your peer list"
    got, name = group_peers(symbol)
    if got:
        return got[:limit], f"the terminal's {name} group"
    got, name = industry_peers(symbol, limit)
    if got:
        return got, f"the largest US-listed companies in {name} (Yahoo)"
    return [], ""


# --------------------------------------------------------------------------- G: chart studies
STUDIES = ["Bollinger", "RSI", "MACD"]


def studies(df: pd.DataFrame, which: list[str] | tuple[str, ...]) -> dict:
    """Study lines for the bars on screen. Needs about 30 bars; returns {} for a shorter frame."""
    from invterm.analysis import technicals as ta

    out: dict = {}
    if df is None or len(df) < 30:
        return out
    close = df["close"]
    if "Bollinger" in which:
        out["Bollinger"] = ta.bollinger(close)
    if "RSI" in which:
        out["RSI"] = ta.rsi(close)
    if "MACD" in which:
        out["MACD"] = ta.macd(close)
    return out
