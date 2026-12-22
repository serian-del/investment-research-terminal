"""World economy functions: the economic release calendar (ECO), rate expectations (WIRP), growth and
inflation forecasts (ECFC), government bond yields by country (WB), the currency cross table (FXC) and
the crypto board (CRYP).

Free sources only, each named where its data is shown:
    Forex Factory weekly calendar feed    release times, forecasts, previous values (this week)
    CME fed funds futures via Yahoo       what the market has priced for the Fed, month by month
    IMF World Economic Outlook            growth, inflation, unemployment forecasts (DBnomics mirror as a spare)
    FRED (OECD monthly series)            10-year government yields for the large economies
    Yahoo                                 currency rates
    CoinGecko                             crypto prices

Every fetcher returns an empty frame when its source has nothing (never raises), and the parsing is kept in
separate pure functions so it can be tested without a network.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from invterm.terminal.security import _offline, _safe, ttl_cache

UK = "Europe/London"
BROWSER = {"User-Agent": "Mozilla/5.0 (personal research terminal)"}


def _get_json(url: str, params: dict | None = None, timeout: float = 20, headers: dict | None = None,
              retries: int = 1):
    from invterm.providers import http

    return http.get(url, params=params, headers=headers or BROWSER, timeout=timeout, retries=retries).json()


# --------------------------------------------------------------------------- Nasdaq's public API
NASDAQ_TIMEOUT_S = 4.0  # Nasdaq answers in well under a second when it is up; when it is not, it hangs
NASDAQ_REST_S = 15 * 60  # after one hang, leave it alone for this long so pages do not wait on it again
_nasdaq_down_until = 0.0


def nasdaq_json(url: str, params: dict | None = None):
    """GET from api.nasdaq.com with a short timeout and no retry. One failure marks Nasdaq as down for
    NASDAQ_REST_S seconds, and calls in that time fail at once instead of each waiting for the timeout."""
    import time

    from invterm.providers.http import ProviderError

    global _nasdaq_down_until
    if time.monotonic() < _nasdaq_down_until:
        raise ProviderError("api.nasdaq.com did not answer a few minutes ago; resting it")
    try:
        return _get_json(url, params, timeout=NASDAQ_TIMEOUT_S, retries=0,
                         headers={**BROWSER, "Accept": "application/json"})
    except Exception:
        _nasdaq_down_until = time.monotonic() + NASDAQ_REST_S
        raise


# --------------------------------------------------------------------------- ECO: release calendar
CCY_AREA = {"USD": "US", "GBP": "UK", "EUR": "Euro area", "JPY": "Japan", "CNY": "China", "CAD": "Canada",
            "AUD": "Australia", "NZD": "New Zealand", "CHF": "Switzerland", "All": "World"}
IMPACT_RANK = {"High": 3, "Medium": 2, "Low": 1, "Holiday": 0, "Non-Economic": 0}


def parse_ff_calendar(items: list[dict]) -> pd.DataFrame:
    """Rows of the Forex Factory weekly feed -> when (UK time), area, event, importance, forecast, previous."""
    rows = []
    for it in items or []:
        try:
            when = pd.Timestamp(it["date"])
        except (KeyError, ValueError, TypeError):
            continue
        if when.tzinfo is None:
            when = when.tz_localize("America/New_York")
        ccy = str(it.get("country") or "").upper()
        impact = str(it.get("impact") or "")
        rows.append({"when": when.tz_convert(UK), "area": CCY_AREA.get(ccy, ccy), "ccy": ccy,
                     "event": str(it.get("title") or "").strip(), "importance": impact,
                     "rank": IMPACT_RANK.get(impact, 1), "forecast": (it.get("forecast") or "").strip(),
                     "previous": (it.get("previous") or "").strip()})
    df = pd.DataFrame(rows)
    return df.sort_values("when").reset_index(drop=True) if len(df) else df


@ttl_cache(3600)  # the feed asks for no more than a couple of requests every five minutes
def econ_calendar() -> pd.DataFrame:
    """ECO: this week's economic releases and central-bank speakers, in UK time."""
    if _offline():
        return pd.DataFrame()
    items = _safe(lambda: _get_json("https://nfs.faireconomy.media/ff_calendar_thisweek.json"), [])
    return parse_ff_calendar(items if isinstance(items, list) else [])


def calendar_view(df: pd.DataFrame, areas: list[str] | None = None, min_rank: int = 1,
                  now: datetime | None = None, upcoming_only: bool = False) -> pd.DataFrame:
    """Filter the calendar and add the columns the table shows (day, time, a mark for what is still to come)."""
    if df is None or not len(df):
        return pd.DataFrame(columns=["day", "time", "area", "event", "importance", "forecast", "previous", "due",
                                     "when", "ccy"])
    now = pd.Timestamp(now or datetime.now(timezone.utc))
    if now.tzinfo is None:
        now = now.tz_localize("UTC")
    out = df[df["rank"] >= min_rank]
    if areas:
        out = out[out["area"].isin(areas)]
    if upcoming_only:
        out = out[out["when"] >= now]
    out = out.copy()
    out["day"] = out["when"].dt.strftime("%a %d %b")
    out["time"] = out["when"].dt.strftime("%H:%M")
    out["due"] = ["to come" if w >= now else "out" for w in out["when"]]
    return out[["day", "time", "area", "event", "importance", "forecast", "previous", "due", "when",
                "ccy"]].reset_index(drop=True)


# --------------------------------------------------------------------------- WIRP: what is priced for the Fed
MONTH_CODE = "FGHJKMNQUVXZ"  # futures month letters, January to December


def contract_months(today: date, n: int = 12, start_offset: int = 0) -> list[tuple[date, str]]:
    """The next `n` calendar months as (first day, 'Z26'-style code)."""
    out = []
    y, mth = today.year, today.month + start_offset
    for _ in range(n):
        while mth > 12:
            y, mth = y + 1, mth - 12
        out.append((date(y, mth, 1), f"{MONTH_CODE[mth - 1]}{y % 100:02d}"))
        mth += 1
    return out


def rate_path(prices: dict[str, float], months: list[tuple[date, str]], current: float | None,
              step: float = 0.25) -> pd.DataFrame:
    """Fed funds futures prices -> the average policy rate the market has priced for each month.

    A fed funds future settles at 100 minus the month's average overnight rate, so 100 - price is the rate
    priced for that month. `current` is today's effective rate; when it is unknown the nearest contract stands
    in. `moves` is the change expressed in quarter-point steps (negative = cuts)."""
    rows = []
    for first, code in months:
        px = prices.get(code)
        if px is None or px != px or not 80 < px < 100.5:
            continue
        rows.append({"month": first, "contract": code, "implied": round(100 - float(px), 3)})
    df = pd.DataFrame(rows)
    if not len(df):
        return df
    base = current if current is not None and current == current else float(df["implied"].iloc[0])
    df["change_bp"] = ((df["implied"] - base) * 100).round(0)
    df["moves"] = (df["change_bp"] / (step * 100)).round(1)
    df["label"] = [m.strftime("%b %Y") for m in df["month"]]
    df.attrs["current"] = base
    return df


def path_summary(df: pd.DataFrame, bank: str = "the Fed") -> str:
    """One plain sentence on what is priced."""
    if df is None or not len(df):
        return f"No futures prices for {bank} right now."
    last = df.iloc[-1]
    n = abs(last["moves"])
    way = "cut" if last["change_bp"] < -6 else "rise" if last["change_bp"] > 6 else None
    if way is None:
        return f"Markets expect {bank} to hold rates near {df.attrs.get('current', last['implied']):.2f}% through {last['label']}."
    return (f"Markets have priced about {n:.1f} quarter-point {way}{'' if round(n, 1) == 1 else 's'} from {bank} by "
            f"{last['label']}: {df.attrs.get('current', 0):.2f}% now, {last['implied']:.2f}% then.")


@ttl_cache(900)
def fed_path(n: int = 12) -> pd.DataFrame:
    """WIRP for the Fed, from CME 30-day fed funds futures (Yahoo, delayed)."""
    if _offline():
        return pd.DataFrame()
    import yfinance as yf

    months = contract_months(date.today(), n)
    syms = {f"ZQ{code}.CBT": code for _, code in months}
    raw = _safe(lambda: yf.download(list(syms), period="5d", progress=False, auto_adjust=False)["Close"])
    if raw is None or not len(raw):
        return pd.DataFrame()
    last = raw.ffill().iloc[-1]
    prices = {syms[s]: float(v) for s, v in last.items() if s in syms and v == v}
    current = _safe(_fed_effective)
    out = rate_path(prices, months, current)
    out.attrs["as_of"] = raw.index[-1].date() if len(raw) else None
    return out


def _fed_effective() -> float | None:
    from invterm.terminal.macro import SERIES_BY_KEY, fetch_series

    pts = fetch_series(SERIES_BY_KEY["us_fed_funds"], date.today() - timedelta(days=20))
    return float(pts[-1][1]) if pts else None


def uk_rate_gauge(macro: pd.DataFrame) -> dict | None:
    """A rough read for the Bank of England from the stored macro table: Bank Rate against SONIA and the
    10-year gilt. There is no free futures feed for UK rates, so this is direction only, never a probability."""
    if macro is None or not len(macro) or "key" not in macro:
        return None
    v = {r["key"]: r.get("value") for r in macro.to_dict("records")}
    bank, gilt = v.get("uk_bank_rate"), v.get("uk_10y")
    if bank is None or bank != bank:
        return None
    out = {"bank_rate": float(bank), "sonia": v.get("uk_sonia"), "gilt_10y": gilt}
    if gilt is not None and gilt == gilt:
        gap = float(gilt) - float(bank)
        out["gap"] = gap
        out["read"] = ("Ten-year gilts yield less than Bank Rate, which usually means markets expect cuts."
                       if gap < -0.15 else
                       "Ten-year gilts yield more than Bank Rate: no sharp run of cuts is priced into long rates."
                       if gap > 0.15 else "Ten-year gilts yield about the same as Bank Rate.")
    return out


# --------------------------------------------------------------------------- ECFC: forecasts
WEO_COUNTRIES = {"USA": "United States", "GBR": "United Kingdom", "DEU": "Germany", "FRA": "France",
                 "JPN": "Japan", "CHN": "China", "IND": "India", "CAN": "Canada", "AUS": "Australia",
                 "BRA": "Brazil"}
WEO_GROUPS = {"WEOWORLD": "World", "ADVEC": "Advanced economies", "EURO": "Euro area"}
WEO_SUBJECTS = {"NGDP_RPCH": "GDP growth %", "PCPIPCH": "Inflation %", "LUR": "Unemployment %"}


def parse_imf_datamapper(payload: dict, subject: str, years: list[int]) -> pd.DataFrame:
    """IMF DataMapper JSON -> rows of (code, area, one column per year)."""
    vals = ((payload or {}).get("values") or {}).get(subject) or {}
    names = {**WEO_GROUPS, **WEO_COUNTRIES}
    rows = []
    for code, name in names.items():
        series = vals.get(code)
        if not series:
            continue
        row = {"code": code, "area": name}
        for y in years:
            v = series.get(str(y))
            row[str(y)] = float(v) if v is not None else None
        rows.append(row)
    return pd.DataFrame(rows)


def parse_dbnomics(payload: dict, years: list[int]) -> pd.DataFrame:
    """DBnomics series documents (IMF WEO) -> the same shape as `parse_imf_datamapper`."""
    rows = []
    for doc in (((payload or {}).get("series") or {}).get("docs") or []):
        code = str(doc.get("series_code") or "").split(".")[0]
        if code not in WEO_COUNTRIES:
            continue
        by = dict(zip(doc.get("period") or [], doc.get("value") or []))
        row = {"code": code, "area": WEO_COUNTRIES[code]}
        for y in years:
            v = by.get(str(y))
            row[str(y)] = float(v) if isinstance(v, (int, float)) else None
        rows.append(row)
    order = list(WEO_COUNTRIES)
    return pd.DataFrame(sorted(rows, key=lambda r: order.index(r["code"])))


@ttl_cache(12 * 3600)
def forecasts(subject: str = "NGDP_RPCH") -> pd.DataFrame:
    """ECFC: IMF forecasts for last year, this year and the next two. `attrs['source']` says which copy answered."""
    if _offline() or subject not in WEO_SUBJECTS:
        return pd.DataFrame()
    y0 = date.today().year
    years = [y0 - 1, y0, y0 + 1, y0 + 2]
    codes = "/".join(list(WEO_GROUPS) + list(WEO_COUNTRIES))
    raw = _safe(lambda: _get_json(f"https://www.imf.org/external/datamapper/api/v1/{subject}/{codes}",
                                  {"periods": ",".join(map(str, years))}, timeout=25))
    df = parse_imf_datamapper(raw, subject, years) if isinstance(raw, dict) else pd.DataFrame()
    source = "IMF World Economic Outlook, latest edition"
    if not len(df):
        import json

        dims = json.dumps({"weo-subject": [subject], "weo-country": list(WEO_COUNTRIES)})
        raw = _safe(lambda: _get_json("https://api.db.nomics.world/v22/series/IMF/WEO:latest",
                                      {"dimensions": dims, "observations": 1}, timeout=30))
        df = parse_dbnomics(raw, years) if isinstance(raw, dict) else pd.DataFrame()
        edition = (((raw or {}).get("dataset") or {}).get("code") or "") if isinstance(raw, dict) else ""
        source = f"IMF World Economic Outlook via DBnomics ({edition.replace('WEO:', 'edition ') or 'edition unknown'})"
    df.attrs["source"] = source
    return df


# --------------------------------------------------------------------------- WB: government bond yields
SOVEREIGNS = [("United States", "IRLTLT01USM156N"), ("United Kingdom", "IRLTLT01GBM156N"),
              ("Germany", "IRLTLT01DEM156N"), ("France", "IRLTLT01FRM156N"), ("Italy", "IRLTLT01ITM156N"),
              ("Spain", "IRLTLT01ESM156N"), ("Japan", "IRLTLT01JPM156N"), ("Canada", "IRLTLT01CAM156N"),
              ("Australia", "IRLTLT01AUM156N")]


def sovereign_table(series: dict[str, list[tuple[date, float]]]) -> pd.DataFrame:
    """Monthly 10-year yields by country -> latest, change on a month and a year, gap to Germany and the US."""
    rows = []
    for name, pts in series.items():
        if not pts:
            continue
        pts = sorted(pts)
        last_d, last = pts[-1]
        prev = pts[-2][1] if len(pts) > 1 else None
        year = next((v for d, v in reversed(pts) if (last_d.year - d.year) * 12 + last_d.month - d.month >= 12), None)
        rows.append({"country": name, "yield": last, "chg_1m": None if prev is None else last - prev,
                     "chg_1y": None if year is None else last - year, "month": last_d.strftime("%b %Y")})
    df = pd.DataFrame(rows)
    if not len(df):
        return df
    by = df.set_index("country")["yield"]
    df["vs_germany"] = df["yield"] - by["Germany"] if "Germany" in by else None
    df["vs_us"] = df["yield"] - by["United States"] if "United States" in by else None
    return df


@ttl_cache(6 * 3600)
def sovereign_yields() -> pd.DataFrame:
    """WB: 10-year government bond yields for nine large economies (OECD monthly averages, from FRED)."""
    if _offline():
        return pd.DataFrame()
    from invterm.terminal.macro import Series, fetch_series

    start = date.today() - timedelta(days=500)

    def one(item):
        name, code = item
        return name, _safe(lambda: fetch_series(Series(code, name, name, "fred", code), start), [])

    with ThreadPoolExecutor(max_workers=5) as ex:
        got = dict(ex.map(one, SOVEREIGNS))
    return sovereign_table({n: got.get(n) or [] for n, _ in SOVEREIGNS})


# --------------------------------------------------------------------------- FXC: currency cross table
FX_CCYS = ["GBP", "USD", "EUR", "JPY", "CHF", "CAD", "AUD", "CNY"]


def cross_matrix(usd_value: dict[str, float], ccys: list[str] | None = None) -> pd.DataFrame:
    """`usd_value[c]` is what one unit of currency c is worth in dollars. Cell (row, column) is how many units
    of the column currency one unit of the row currency buys."""
    ccys = [c for c in (ccys or FX_CCYS) if usd_value.get(c)]
    return pd.DataFrame({col: {row: usd_value[row] / usd_value[col] if row != col else None for row in ccys}
                         for col in ccys}, index=ccys)


def cross_changes(now: dict[str, float], before: dict[str, float], ccys: list[str] | None = None) -> pd.DataFrame:
    """Percent change of each cross between two sets of dollar values (positive = the row currency rose)."""
    a, b = cross_matrix(now, ccys), cross_matrix(before, ccys)
    b = b.reindex(index=a.index, columns=a.columns)
    return (a / b - 1) * 100


@ttl_cache(120)
def fx_snapshot() -> dict:
    """Dollar value of each currency now, at the previous close, a week and a year ago (Yahoo)."""
    if _offline():
        return {}
    import yfinance as yf

    syms = {f"{c}USD=X": c for c in FX_CCYS if c != "USD"}
    raw = _safe(lambda: yf.download(list(syms), period="1y", progress=False, auto_adjust=False)["Close"])
    if raw is None or not len(raw):
        return {}
    raw = raw.rename(columns=syms)
    # a day on which only one or two currencies printed (a weekend stub) would make the rest look unchanged
    full = raw.notna().sum(axis=1) >= max(1, raw.shape[1] - 1)
    px = raw.ffill()[full].dropna(how="all")
    if len(px) < 2:
        return {}

    def at(i):
        row = px.iloc[i]
        return {"USD": 1.0, **{c: float(v) for c, v in row.items() if v == v and v > 0}}

    return {"now": at(-1), "prev": at(-2), "week": at(max(-6, -len(px))), "year": at(0), "as_of": px.index[-1]}


def forward_points(spot: float, base_rate: float, quote_rate: float,
                   tenors: tuple[tuple[str, float], ...] = (("1M", 1 / 12), ("3M", 0.25), ("6M", 0.5),
                                                            ("1Y", 1.0))) -> pd.DataFrame:
    """Forward rates from interest-rate parity: forward = spot x (1 + quote rate x t) / (1 + base rate x t).
    Rates in percent a year. An estimate from policy rates, not a dealer quote."""
    rows = []
    for label, t in tenors:
        fwd = spot * (1 + quote_rate / 100 * t) / (1 + base_rate / 100 * t)
        rows.append({"tenor": label, "forward": fwd, "points": (fwd - spot) * 1e4, "vs_spot_pct": (fwd / spot - 1) * 100})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- CRYP: crypto board
def parse_coingecko(items: list[dict]) -> pd.DataFrame:
    rows = []
    for c in items or []:
        if not isinstance(c, dict) or c.get("current_price") is None:
            continue
        rows.append({"rank": c.get("market_cap_rank"), "coin": c.get("name"), "symbol": str(c.get("symbol") or "").upper(),
                     "ticker": f"{str(c.get('symbol') or '').upper()}-USD", "price": c.get("current_price"),
                     "chg_24h": c.get("price_change_percentage_24h_in_currency", c.get("price_change_percentage_24h")),
                     "chg_7d": c.get("price_change_percentage_7d_in_currency"),
                     "chg_30d": c.get("price_change_percentage_30d_in_currency"),
                     "market_cap": c.get("market_cap"), "volume_24h": c.get("total_volume"),
                     "from_high": c.get("ath_change_percentage")})
    return pd.DataFrame(rows)


@ttl_cache(180)
def crypto_board(currency: str = "gbp", count: int = 30) -> pd.DataFrame:
    """Largest coins by market value with 24-hour, 7-day and 30-day moves (CoinGecko, free tier)."""
    if _offline():
        return pd.DataFrame()
    raw = _safe(lambda: _get_json("https://api.coingecko.com/api/v3/coins/markets",
                                  {"vs_currency": currency, "order": "market_cap_desc", "per_page": count, "page": 1,
                                   "price_change_percentage": "24h,7d,30d"}), [])
    return parse_coingecko(raw if isinstance(raw, list) else [])


# --------------------------------------------------------------------------- one row in detail (click-through)
# (words that must all be in the release name, what it is, what markets do with it); the first match wins
RELEASE_NOTES = [
    (("speaks",), "A central banker is speaking in public.",
     "Markets listen for hints about the next rate decision; most speeches move nothing."),
    (("fomc", "minutes"), "The written record of the Fed's last meeting.",
     "Read for how split the committee was; it rarely changes the picture set on decision day."),
    (("federal funds rate",), "The Fed's interest rate decision.",
     "A cut that was not priced lifts shares and bonds and weakens the dollar; a surprise the other way does the "
     "opposite. The Rate odds view shows what is priced."),
    (("fomc",), "The Fed's statement and press conference after its rate decision.",
     "The tone on future cuts or rises often moves markets more than the decision itself."),
    (("bank rate",), "The Bank of England's interest rate decision.",
     "It sets UK savings and mortgage rates and moves the pound and gilts."),
    (("mpc",), "The Bank of England's rate-setting committee: how its nine members voted.",
     "A closer vote than expected moves the pound and gilts."),
    (("refinancing rate",), "The European Central Bank's interest rate decision.",
     "It moves the euro and European bond yields."),
    (("policy rate",), "A central bank's interest rate decision.",
     "A move that was not expected shifts that country's currency and bonds straight away."),
    (("monetary policy",), "A central bank's statement or report on interest rates.",
     "Read for hints about the next move in rates."),
    (("pce",), "The Fed's preferred measure of US inflation.",
     "Above forecast means rates stay higher for longer: bad for growth shares and bonds, good for the dollar."),
    (("cpi",), "Consumer price inflation: how fast shop prices are rising.",
     "Above forecast means rates stay higher for longer: bad for growth shares and bonds, good for the currency."),
    (("ppi",), "Producer prices: what factories charge. An early sign of consumer inflation.",
     "A smaller mover than CPI, pulling the same way."),
    (("non-farm",), "US payrolls: how many jobs the economy added in the month.",
     "The biggest monthly release. Strong jobs push rate cuts further away; very weak jobs raise recession fears."),
    (("employment change",), "The change in the number of people in work.",
     "Strong hiring supports the currency and pushes rate cuts further away."),
    (("unemployment claims",), "New claims for US unemployment benefit in the week.",
     "The most up-to-date reading of the jobs market; a steady rise is an early recession warning."),
    (("claimant count",), "The change in people claiming UK unemployment benefit.",
     "A rise points to a weakening jobs market and earlier Bank of England cuts."),
    (("unemployment rate",), "The share of people looking for work who cannot find it.",
     "A rise brings rate cuts closer; a sharp rise raises recession fears."),
    (("earnings",), "Wage growth.", "Fast wage growth keeps inflation, and so interest rates, higher."),
    (("gdp",), "Growth of the whole economy.",
     "Weak growth helps bonds and hurts the currency; shares want growth that is neither too hot nor too cold."),
    (("retail sales",), "What shoppers spent.", "A read on consumer strength, which is most of the economy."),
    (("pmi",), "A survey of company managers: above 50 means business is expanding, below 50 shrinking.",
     "The quickest signal of the month's growth; a move across 50 gets attention."),
    (("ism",), "A survey of US company managers: above 50 means business is expanding.",
     "The quickest signal of the month's growth; the prices part is watched for inflation."),
    (("consumer confidence",), "A survey of how households feel about money and jobs.",
     "A small mover; confident households spend more."),
    (("sentiment",), "A survey of mood among consumers or investors.", "A small mover unless it shifts sharply."),
    (("jolts",), "Job openings at US employers.", "Fewer openings mean a cooling jobs market and earlier rate cuts."),
    (("home sales",), "House sales.", "Housing reacts first to interest rates, so it is watched as an early signal."),
    (("housing starts",), "New homes begun.", "Housing reacts first to interest rates."),
    (("building permits",), "Permission to build new homes.", "A forward look at housebuilding."),
    (("durable goods",), "Orders for long-lasting goods such as machinery and aircraft.",
     "A sign of business investment; swings a lot with aircraft orders."),
    (("trade balance",), "Exports minus imports.", "Usually a small mover."),
    (("crude oil inventories",), "The weekly change in US crude oil stocks.",
     "A bigger fall than forecast means tight supply and lifts oil prices."),
    (("natural gas storage",), "The weekly change in US natural gas in storage.",
     "A bigger draw than forecast lifts gas prices."),
    (("auction",), "A government bond sale.", "Weak demand pushes yields up."),
    (("bank holiday",), "Markets in this country are closed.", "Thin trading; nothing is released."),
]


def explain_release(title: str) -> tuple[str, str] | None:
    """(what the release is, what markets do with it) in plain words; None when the name is not known."""
    t = (title or "").lower()
    for words, what, why in RELEASE_NOTES:
        if all(w in t for w in words):
            return what, why
    return None


# currency -> [(words in the release name, source, series code, how to turn it into the figure, label)]
RELEASE_SERIES = {
    "USD": [(("core cpi",), "fred", "CPILFESL", "yoy", "US core inflation, % on a year earlier"),
            (("cpi",), "fred", "CPIAUCSL", "yoy", "US inflation, % on a year earlier"),
            (("core pce",), "fred", "PCEPILFE", "yoy", "US core PCE inflation, % on a year earlier"),
            (("pce",), "fred", "PCEPI", "yoy", "US PCE inflation, % on a year earlier"),
            (("ppi",), "fred", "PPIFIS", "yoy", "US producer prices, % on a year earlier"),
            (("adp",), "", "", "", ""), (("gdp price",), "", "", "", ""), (("core retail",), "", "", "", ""),
            (("non-farm",), "fred", "PAYEMS", "diff", "US jobs added in the month, thousands"),
            (("unemployment rate",), "fred", "UNRATE", "level", "US unemployment rate, %"),
            (("unemployment claims",), "fred", "ICSA", "thousands", "New US jobless claims in the week, thousands"),
            (("gdp",), "fred", "A191RL1Q225SBEA", "level", "US growth, % a quarter at a yearly rate"),
            (("retail sales",), "fred", "RSAFS", "mom", "US retail sales, % on the month"),
            (("federal funds rate",), "fred", "DFEDTARU", "level", "Fed funds target (upper bound), %"),
            (("fomc",), "fred", "DFEDTARU", "level", "Fed funds target (upper bound), %"),
            (("speaks",), "fred", "DFEDTARU", "level", "Fed funds target (upper bound), %"),
            (("jolts",), "fred", "JTSJOL", "thousands", "US job openings, millions"),
            (("hourly earnings",), "fred", "CES0500000003", "yoy", "US hourly pay, % on a year earlier"),
            (("consumer sentiment",), "fred", "UMCSENT", "level", "University of Michigan consumer sentiment"),
            (("housing starts",), "fred", "HOUST", "level", "US housing starts, thousands a year"),
            (("building permits",), "fred", "PERMIT", "level", "US building permits, thousands a year"),
            (("industrial production",), "fred", "INDPRO", "yoy", "US industrial output, % on a year earlier"),
            (("durable goods",), "fred", "DGORDER", "mom", "US durable goods orders, % on the month")],
    "GBP": [(("core cpi",), "", "", "", ""),
            (("cpi",), "key", "uk_cpi", "level", "UK inflation, % on a year earlier"),
            (("bank rate",), "key", "uk_bank_rate", "level", "Bank Rate, %"),
            (("mpc",), "key", "uk_bank_rate", "level", "Bank Rate, %"),
            (("monetary policy",), "key", "uk_bank_rate", "level", "Bank Rate, %"),
            (("speaks",), "key", "uk_bank_rate", "level", "Bank Rate, %"),
            (("unemployment rate",), "key", "uk_unemp", "level", "UK unemployment rate, %")],
    "EUR": [(("refinancing rate",), "key", "ez_depo", "level", "ECB deposit rate, %"),
            (("monetary policy",), "key", "ez_depo", "level", "ECB deposit rate, %"),
            (("ecb press",), "key", "ez_depo", "level", "ECB deposit rate, %"),
            (("speaks",), "key", "ez_depo", "level", "ECB deposit rate, %")],
}


def release_series(ccy: str, title: str) -> tuple | None:
    """The stored history that matches a release name, as (source, code, transform, label); None when there
    is no free official series for it."""
    t = (title or "").lower()
    for words, source, code, how, label in RELEASE_SERIES.get((ccy or "").upper(), []):
        if all(w in t for w in words):
            return (source, code, how, label) if code else None
    return None


def shape_history(points: list[tuple[date, float]], how: str) -> pd.Series:
    """Raw official figures -> the number the release reports (level, change on the month, % on a year...)."""
    if not points:
        return pd.Series(dtype=float)
    s = pd.Series({pd.Timestamp(d): float(v) for d, v in sorted(points)})
    s = s[~s.index.duplicated()]
    if how == "yoy":
        per_year = 12 if len(s) < 3 or (s.index[-1] - s.index[-2]).days > 20 else 52
        s = (s / s.shift(per_year) - 1) * 100
    elif how == "mom":
        s = (s / s.shift(1) - 1) * 100
    elif how == "diff":
        s = s.diff()
    elif how == "thousands":
        s = s / 1000
    return s.dropna()


@ttl_cache(6 * 3600)
def release_history(ccy: str, title: str, years: int = 6) -> tuple[str, pd.Series]:
    """(label, history) of the official figure behind a release: what it has printed over the last few years."""
    hit = release_series(ccy, title)
    if _offline() or not hit:
        return "", pd.Series(dtype=float)
    from invterm.terminal.macro import SERIES_BY_KEY, Series, fetch_series

    source, code, how, label = hit
    start = date.today() - timedelta(days=365 * years + 400)
    sr = SERIES_BY_KEY[code] if source == "key" else Series(code, label, "", "fred", code)
    pts = _safe(lambda: fetch_series(sr, start), []) or []
    out = shape_history(pts, how)
    if not len(out):
        return label, out
    return label, out[out.index >= pd.Timestamp(date.today() - timedelta(days=365 * years))]


@ttl_cache(1800)
def contract_history(code: str, period: str = "1y") -> pd.Series:
    """How the rate priced for one month has moved: 100 minus the fed funds future's daily close."""
    if _offline() or not code or not code.isalnum():
        return pd.Series(dtype=float)
    import yfinance as yf

    raw = _safe(lambda: yf.Ticker(f"ZQ{code}.CBT").history(period=period, auto_adjust=False)["Close"])
    if raw is None or not len(raw):
        return pd.Series(dtype=float)
    s = (100 - raw.dropna()).astype(float)
    s.index = pd.DatetimeIndex(s.index).tz_localize(None)
    return s[(s > -1) & (s < 20)]


@ttl_cache(6 * 3600)
def sovereign_history(years: int = 10) -> pd.DataFrame:
    """Monthly 10-year yields for the nine economies, one column each, back `years` years."""
    if _offline():
        return pd.DataFrame()
    from invterm.terminal.macro import Series, fetch_series

    start = date.today() - timedelta(days=365 * years + 40)

    def one(item):
        name, code = item
        pts = _safe(lambda: fetch_series(Series(code, name, name, "fred", code), start), []) or []
        return name, pd.Series({pd.Timestamp(d): v for d, v in pts}, dtype=float)

    with ThreadPoolExecutor(max_workers=5) as ex:
        got = dict(ex.map(one, SOVEREIGNS))
    return pd.DataFrame({k: v for k, v in got.items() if len(v)}).sort_index()


def country_outlook(code: str) -> pd.DataFrame:
    """Every forecast measure for one economy: one row per measure, one column per year."""
    rows = []
    for subject, label in WEO_SUBJECTS.items():
        df = forecasts(subject)
        if not len(df) or code not in set(df["code"]):
            continue
        r = df[df["code"] == code].iloc[0]
        rows.append({"measure": label, **{c: r[c] for c in df.columns if c.isdigit()}})
    return pd.DataFrame(rows)
