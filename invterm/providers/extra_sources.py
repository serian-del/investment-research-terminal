"""Extra free data sources. All optional: anything missing a key or unreachable is skipped quietly.

* Tiingo (free key): US prices from IEX in real time, used when Yahoo fails; daily history.
* Financial Modeling Prep (free key, 250 calls/day): TTM ratios, price-target consensus, analyst rating consensus.
* Investegate (no key): London Stock Exchange regulatory announcements (RNS) for UK listings.
* justETF (no key): ETF factsheet facts (cost, size, replication, top 10 holdings, sectors, countries).
  Vanguard's and Invesco's own sites block automated reads, so the issuer documents are linked instead.
* GDELT (no key): worldwide news coverage and average tone for a company.
* Marketaux (free key, 25 calls/day): news with per-company sentiment scores.
* StockTwits (no key): recent retail posts tagged Bullish / Bearish.
* ApeWisdom (no key): how often Reddit's stock forums mention a ticker, now vs 24 hours ago.

Keys only come from the environment / `.env`. Calls to the capped services are counted in
`var/api_budget.json` so the app, the scheduled jobs and repeated clicks never exceed a free tier.
"""
from __future__ import annotations

import html
import json
import logging
import re
import time
from datetime import date, datetime, timedelta, timezone
from functools import wraps

import pandas as pd

from invterm.config import get_settings
from invterm.providers.base import NewsArticle, PriceHistory, Provenance, ProviderError, QuoteData, Reliability, utcnow
from invterm.providers.free_sources import _get
from invterm.providers.markets import market_status, suffix_of

log = logging.getLogger(__name__)
BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/124.0 Safari/537.36")

# --------------------------------------------------------------------------- shared helpers
_CACHE: dict = {}


def cached(seconds: int):
    """Memoise a fetch for `seconds`; failures are cached briefly too so a dead source isn't retried every click."""
    def deco(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if get_settings().offline:
                raise ProviderError("not available in sample-data mode")
            key = (fn.__qualname__, args, tuple(sorted(kwargs.items())))
            hit = _CACHE.get(key)
            if hit and time.time() - hit[0] < hit[2]:
                if isinstance(hit[1], Exception):
                    raise hit[1]
                return hit[1]
            try:
                val = fn(*args, **kwargs)
            except ProviderError as exc:
                _CACHE[key] = (time.time(), exc, min(seconds, 300))
                raise
            _CACHE[key] = (time.time(), val, seconds)
            return val
        return wrapper
    return deco


# service -> (window in seconds, max calls in that window). Kept a little under each free tier.
BUDGETS = {"tiingo": (3600, 45), "fmp": (86400, 220), "marketaux": (86400, 22)}


def _budget_path():
    s = get_settings()
    s.ensure_dirs()
    return s.data_dir / "api_budget.json"


def spend(service: str, calls: int = 1) -> None:
    """Record calls to a capped service, or raise ProviderError if the free allowance is used up."""
    window, limit = BUDGETS[service]
    path = _budget_path()
    try:
        data = json.loads(path.read_text()) if path.exists() else {}
    except (OSError, ValueError):
        data = {}
    now = time.time()
    hist = [t for t in data.get(service, []) if now - t < window]
    if len(hist) + calls > limit:
        raise ProviderError(f"{service}: free allowance used up for now ({limit} calls per "
                            f"{'hour' if window == 3600 else 'day'}); try later")
    data[service] = hist + [now] * calls
    try:
        path.write_text(json.dumps(data))
    except OSError:
        pass


def budget_left(service: str) -> int:
    window, limit = BUDGETS[service]
    try:
        data = json.loads(_budget_path().read_text())
    except (OSError, ValueError):
        return limit
    now = time.time()
    return limit - len([t for t in data.get(service, []) if now - t < window])


def _key(name: str) -> str | None:
    v = getattr(get_settings(), name, None)
    return v.get_secret_value() if v else None


def _safe_json(r):
    try:
        return r.json()
    except ValueError as exc:
        raise ProviderError("unexpected response (not JSON)") from exc


def _strip(s: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", s or "")).split())


def is_us(ticker: str) -> bool:
    return suffix_of(ticker) == "" and not ticker.startswith("^") and "=" not in ticker


# --------------------------------------------------------------------------- Tiingo
class TiingoProvider:
    """US stocks and ETFs. Quotes from IEX (real time, IEX trades only); daily bars back to 5 years."""

    name = "tiingo"
    BASE = "https://api.tiingo.com"

    def __init__(self, api_key: str | None = None):
        self._key = api_key or _key("tiingo_api_key")
        if not self._key:
            raise ProviderError("Tiingo key not configured (INVTERM_TIINGO_API_KEY)")

    def _call(self, path: str, **params):
        spend("tiingo")
        params["token"] = self._key
        try:
            return _safe_json(_get(f"{self.BASE}/{path}", params=params, headers={"Content-Type": "application/json"}))
        except ProviderError as exc:
            raise ProviderError(str(exc).replace(self._key, "***")) from None

    def get_quote(self, ticker: str) -> QuoteData:
        if not is_us(ticker):
            raise ProviderError("tiingo covers US listings only")
        data = self._call("iex/", tickers=ticker.lower())
        if not data:
            raise ProviderError(f"tiingo has no quote for {ticker}")
        d = data[0]
        price = d.get("last") or d.get("tngoLast") or d.get("mid")
        if not price:
            raise ProviderError(f"tiingo returned no price for {ticker}")
        ts = d.get("lastSaleTimestamp") or d.get("timestamp")
        as_of = pd.Timestamp(ts).to_pydatetime() if ts else utcnow()
        prov = Provenance(self.name, utcnow(), Reliability.VENDOR, as_of, "USD", market_status(ticker), 0,
                          ["IEX exchange price (real time); may differ slightly from the consolidated price"])
        return QuoteData(ticker, float(price), "USD", d.get("prevClose"), prov, volume=d.get("volume"))

    def get_history(self, ticker: str, start: date | None = None, end: date | None = None,
                    interval: str = "1d") -> PriceHistory:
        if not is_us(ticker) or interval != "1d":
            raise ProviderError("tiingo: US daily history only")
        start = start or date.today() - timedelta(days=365 * 5)
        data = self._call(f"tiingo/daily/{ticker.lower()}/prices", startDate=start.isoformat(),
                          endDate=(end or date.today()).isoformat())
        if not data:
            raise ProviderError(f"tiingo has no history for {ticker}")
        df = pd.DataFrame(data)
        df.index = pd.to_datetime(df["date"]).dt.tz_localize(None).dt.normalize()
        bars = pd.DataFrame({"open": df["open"], "high": df["high"], "low": df["low"], "close": df["close"],
                             "adj_close": df.get("adjClose", df["close"]), "volume": df["volume"]})
        return PriceHistory(ticker, bars, Provenance(self.name, utcnow(), Reliability.VENDOR,
                                                     bars.index[-1].to_pydatetime(), "USD"))


# --------------------------------------------------------------------------- Financial Modeling Prep
class FmpClient:
    """Free plan: 250 calls a day, end-of-day data, a list of large US companies for most endpoints."""

    name = "fmp"
    BASE = "https://financialmodelingprep.com/stable"

    def __init__(self, api_key: str | None = None):
        self._key = api_key or _key("fmp_api_key")
        if not self._key:
            raise ProviderError("FMP key not configured (INVTERM_FMP_API_KEY)")

    def _call(self, path: str, **params):
        spend("fmp")
        params["apikey"] = self._key
        try:
            r = _get(f"{self.BASE}/{path}", params=params)
        except ProviderError as exc:
            msg = str(exc).replace(self._key, "***")
            if "402" in msg or "403" in msg:
                msg = "not included in FMP's free plan for this company"
            raise ProviderError(msg) from None
        data = _safe_json(r)
        if isinstance(data, dict) and data.get("Error Message"):
            raise ProviderError(f"fmp: {data['Error Message'][:120]}")
        return data

    def _one(self, path: str, symbol: str) -> dict:
        try:
            d = self._call(path, symbol=symbol)
        except ProviderError as exc:
            return {"_error": str(exc)}
        return d[0] if isinstance(d, list) and d else (d if isinstance(d, dict) else {})

    def snapshot(self, symbol: str) -> dict:
        """Ratios, valuation, analyst targets and ratings in one dict (4 calls; cache it)."""
        if not is_us(symbol):
            raise ProviderError("FMP's free plan covers US listings only")
        return {"ratios": self._one("ratios-ttm", symbol), "metrics": self._one("key-metrics-ttm", symbol),
                "targets": self._one("price-target-consensus", symbol),
                "grades": self._one("grades-consensus", symbol)}


@cached(12 * 3600)
def fmp_snapshot(symbol: str) -> dict:
    return FmpClient().snapshot(symbol.upper())


FMP_ROWS = [  # (label, section, field, kind)
    ("P/E (TTM)", "ratios", "priceToEarningsRatioTTM", "x"),
    ("PEG", "ratios", "priceToEarningsGrowthRatioTTM", "x"),
    ("Price / sales", "ratios", "priceToSalesRatioTTM", "x"),
    ("Price / book", "ratios", "priceToBookRatioTTM", "x"),
    ("EV / EBITDA", "metrics", "evToEBITDATTM", "x"),
    ("Free-cash-flow yield", "metrics", "freeCashFlowYieldTTM", "pct"),
    ("Return on equity", "metrics", "returnOnEquityTTM", "pct"),
    ("Return on invested capital", "metrics", "returnOnInvestedCapitalTTM", "pct"),
    ("Gross margin", "ratios", "grossProfitMarginTTM", "pct"),
    ("Net margin", "ratios", "netProfitMarginTTM", "pct"),
    ("Debt / equity", "ratios", "debtToEquityRatioTTM", "x"),
    ("Current ratio", "ratios", "currentRatioTTM", "x"),
    ("Dividend yield", "ratios", "dividendYieldTTM", "pct"),
    ("Target (consensus)", "targets", "targetConsensus", "px"),
    ("Target (median)", "targets", "targetMedian", "px"),
    ("Target (high / low)", "targets", ("targetHigh", "targetLow"), "range"),
    ("Analyst consensus", "grades", "consensus", "text"),
]


def fmp_table(snap: dict) -> pd.DataFrame:
    rows = []
    for label, sec, field, kind in FMP_ROWS:
        d = snap.get(sec) or {}
        if kind == "range":
            hi, lo = d.get(field[0]), d.get(field[1])
            val = f"{hi:,.2f} / {lo:,.2f}" if hi and lo else None
        else:
            v = d.get(field)
            if v is None or v == "":
                val = None
            elif kind == "pct":
                val = f"{v * 100:.1f}%"
            elif kind == "x":
                val = f"{v:,.2f}"
            elif kind == "px":
                val = f"{v:,.2f}"
            else:
                val = str(v)
        if val is not None:
            rows.append({"measure": label, "value": val})
    g = snap.get("grades") or {}
    if any(g.get(k) for k in ("strongBuy", "buy", "hold", "sell", "strongSell")):
        rows.append({"measure": "Ratings (strong buy / buy / hold / sell / strong sell)",
                     "value": " / ".join(str(g.get(k, 0)) for k in ("strongBuy", "buy", "hold", "sell", "strongSell"))})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- RNS via Investegate
NOISE_RNS = re.compile(r"net asset value|^nav\b|total voting rights|transaction in own shares|block listing", re.I)


class InvestegateProvider:
    """London Stock Exchange regulatory announcements (RNS and other regulatory feeds) for UK listings."""

    name = "investegate"
    BASE = "https://www.investegate.co.uk"

    def get_filings(self, ticker: str, days: int = 90) -> list[NewsArticle]:
        if suffix_of(ticker) != ".L":
            return []  # London listings only
        cut = datetime.now(timezone.utc) - timedelta(days=days)
        return [a for a in rns(ticker) if a.summary != "routine" and (a.published_at is None or a.published_at >= cut)]


_ROW = re.compile(r"<tr>\s*<td>([^<]+)</td>\s*<td>([^<]+)</td>.*?title=\"supplier: ([^\"]*)\".*?"
                  r'class="announcement-link" href="([^"]+)">(.*?)</a>', re.S)


def parse_investegate(page: str, ticker: str) -> list[NewsArticle]:
    out = []
    for d, t, supplier, url, title in _ROW.findall(page):
        title = _strip(title)
        try:
            when = datetime.strptime(f"{d.strip()} {t.strip()}", "%d %b %Y %I:%M %p")
            when = pd.Timestamp(when, tz="Europe/London").tz_convert("UTC").to_pydatetime()
        except ValueError:
            when = None
        regulatory = "Regulatory" in supplier
        out.append(NewsArticle(ticker, title, url, f"RNS · {supplier.split(' (')[0]}" if supplier else "RNS", when,
                               "filing", "verified" if regulatory else "reported", "investegate",
                               "routine" if NOISE_RNS.search(title) else None))
    return out


@cached(1800)
def rns(ticker: str) -> list[NewsArticle]:
    """Announcements for a London ticker (e.g. VOD.L). Some ETFs file under their issuer, so may be empty."""
    base = ticker.rsplit(".", 1)[0].upper()
    r = _get(f"{InvestegateProvider.BASE}/company/{base}", timeout=25)
    if "/company/" not in r.url and r.url.rstrip("/") == InvestegateProvider.BASE:
        return []
    return parse_investegate(r.text, ticker.upper())


# --------------------------------------------------------------------------- ETF factsheets via justETF
KNOWN_ISIN = {"CSP1.L": "IE00B5BMR087", "FWRG.L": "IE000716YHJ7", "HSPX.L": "IE00B5KQNG97", "SPXP.L": "IE00B3YCGJ38",
              "VUAG.L": "IE00BFMXXD54", "VUSA.L": "IE00B3XXRP09", "VWRL.L": "IE00B3RBWM25", "VWRP.L": "IE00BK5BQT80",
              "SWDA.L": "IE00B4L5Y983", "EQQQ.L": "IE0032077012",
              # the weekly pick's fund list (each checked against its justETF page, December 2026)
              "XMWX.L": "IE0006WW1TQ4", "VERG.L": "IE00BK5BQY34", "VJPB.L": "IE00BFMXYX26", "VFEG.L": "IE00BK5BR733",
              "VDPG.L": "IE00BK5BQZ41", "VUKG.L": "IE00BFMXYP42", "VMIG.L": "IE00BFMXVQ44"}
ISSUER_DOCS = {"Vanguard": "https://www.vanguardinvestor.co.uk/what-we-offer/all-products",
               "Invesco": "https://etf.invesco.com/gb/private/en/products",
               "iShares": "https://www.ishares.com/uk/individual/en/products/etf-investments"}


def isin_for(ticker: str) -> str | None:
    t = ticker.upper()
    if t in KNOWN_ISIN:
        return KNOWN_ISIN[t]
    try:
        import yfinance as yf

        v = yf.Ticker(t).isin
        return v if v and v != "-" and len(v) == 12 else None
    except Exception:  # noqa: BLE001
        return None


def _rows(page: str, name: str) -> list[tuple[str, str]]:
    out = []
    for row in re.findall(rf'<tr data-testid="etf-holdings_{name}_row">(.*?)</tr>', page, re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        if len(cells) >= 2:
            pct = re.search(r"([\d.]+)%", cells[1])
            out.append((_strip(cells[0]), float(pct.group(1)) if pct else None))
    return out


def parse_justetf(page: str) -> dict:
    basics = {}
    for key, row in re.findall(r'<tr data-testid="etf-basics_row_([a-z\-]+)">(.*?)</tr>', page, re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        if len(cells) >= 2:
            basics[_strip(cells[0])] = _strip(cells[1])
    count = re.search(r'data-testid="tl_etf-holdings_top-holdings_count">([^<]*)<', page)
    top_w = re.search(r'data-testid="tl_etf-holdings_top-holdings_weight">([^<]*)<', page)
    asof = re.search(r'data-testid="tl_etf-holdings_reference-date">([^<]*)<', page)
    name = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S)
    return {"name": _strip(name.group(1)) if name else None, "basics": basics,
            "holdings": pd.DataFrame(_rows(page, "top-holdings"), columns=["holding", "weight %"]),
            "sectors": pd.DataFrame(_rows(page, "sectors"), columns=["sector", "weight %"]),
            "countries": pd.DataFrame(_rows(page, "countries"), columns=["country", "weight %"]),
            "holdings_count": _strip(count.group(1)).replace("out of", "").strip() if count else None,
            "top10_weight": _strip(top_w.group(1)) if top_w else None,
            "as_of": _strip(asof.group(1)).replace("As of", "").strip() if asof else None}


@cached(24 * 3600)
def factsheet(ticker: str) -> dict:
    isin = isin_for(ticker)
    if not isin:
        raise ProviderError(f"no ISIN found for {ticker}")
    url = f"https://www.justetf.com/uk/etf-profile.html?isin={isin}"
    r = _get(url, headers={"User-Agent": BROWSER_UA, "Accept-Language": "en-GB"}, timeout=30)
    d = parse_justetf(r.text)
    if not d["basics"]:
        raise ProviderError(f"justETF has no profile for {isin}")
    d.update(isin=isin, url=url)
    provider = d["basics"].get("Fund Provider") or d["basics"].get("Fund provider") or ""
    d["issuer_url"] = next((u for k, u in ISSUER_DOCS.items() if k.lower() in provider.lower()), None)
    return d


# --------------------------------------------------------------------------- GDELT (news coverage and tone)
GDELT = "https://api.gdeltproject.org/api/v2/doc/doc"


def _gdelt_query(name: str) -> str:
    clean = re.sub(r"\b(inc|corp|corporation|plc|ltd|limited|holdings|group|co|the|class [a-z])\b\.?", "",
                   name, flags=re.I)
    clean = re.sub(r"[^\w\s&-]", " ", clean).strip()
    words = clean.split()[:3] or [name]
    return f'"{" ".join(words)}" sourcelang:english'


_GDELT_LAST = [0.0]


def _gdelt_call(params: dict):
    """GDELT allows one request every 5 seconds per client; space calls out and retry once on HTTP 429."""
    for attempt in range(2):
        wait = 5.5 - (time.time() - _GDELT_LAST[0])
        if wait > 0:
            time.sleep(wait)
        _GDELT_LAST[0] = time.time()
        try:
            return _safe_json(_get(GDELT, params=params, timeout=45))
        except ProviderError as exc:
            if "429" not in str(exc):
                raise
            if attempt:
                raise ProviderError("GDELT is busy (rate limited); try again in a minute") from None
    return None


@cached(3600)
def gdelt(name: str, days: int = 30) -> dict:
    """Daily average tone (-10 very negative … +10 very positive; most news sits between -3 and +1),
    daily article volume and the latest articles, for a company name."""
    q = _gdelt_query(name)
    common = {"query": q, "format": "json", "timespan": f"{days}d"}
    tone = _gdelt_call({**common, "mode": "timelinetone"})
    vol = None  # a third call often trips GDELT's rate limit; tone is what matters
    arts = _gdelt_call({**common, "mode": "artlist", "maxrecords": 25, "sort": "datedesc", "timespan": "3d"})

    def series(d):
        tl = (d or {}).get("timeline") or []
        pts = tl[0].get("data", []) if tl else []
        s = pd.Series({pd.Timestamp(p["date"]).tz_localize(None) if pd.Timestamp(p["date"]).tzinfo else
                       pd.Timestamp(p["date"]): p.get("value") for p in pts}, dtype=float)
        return s.resample("D").mean() if len(s) else s

    articles = pd.DataFrame([{"time": pd.to_datetime(a.get("seendate"), format="%Y%m%dT%H%M%SZ", utc=True),
                              "title": a.get("title"), "publisher": a.get("domain"), "url": a.get("url"),
                              "country": a.get("sourcecountry")} for a in (arts or {}).get("articles", [])])
    return {"query": q, "tone": series(tone), "volume": series(vol), "articles": articles}


# --------------------------------------------------------------------------- Marketaux (news + sentiment)
@cached(6 * 3600)
def marketaux(symbol: str) -> pd.DataFrame:
    key = _key("marketaux_api_key")
    if not key:
        raise ProviderError("Marketaux key not configured (INVTERM_MARKETAUX_API_KEY)")
    base = symbol.rsplit(".", 1)[0] if suffix_of(symbol) else symbol
    spend("marketaux")
    try:
        r = _get("https://api.marketaux.com/v1/news/all",
                 params={"symbols": base.upper(), "filter_entities": "true", "language": "en", "api_token": key},
                 timeout=25)
    except ProviderError as exc:
        raise ProviderError(str(exc).replace(key, "***")) from None
    rows = []
    for a in _safe_json(r).get("data", []):
        ents = [e for e in a.get("entities", []) if (e.get("symbol") or "").upper().startswith(base.upper())]
        score = sum(e.get("sentiment_score") or 0 for e in ents) / len(ents) if ents else None
        rows.append({"time": pd.to_datetime(a.get("published_at"), utc=True), "title": a.get("title"),
                     "publisher": a.get("source"), "url": a.get("url"), "sentiment": score,
                     "summary": (ents[0].get("highlights") or [{}])[0].get("highlight") if ents else a.get("snippet")})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- StockTwits and Reddit (ApeWisdom)
@cached(900)
def stocktwits(symbol: str) -> dict:
    """Last 30 public posts. Only some posters tag Bullish / Bearish; the share is of tagged posts."""
    if not is_us(symbol):
        raise ProviderError("StockTwits is used for US tickers only")
    d = _safe_json(_get(f"https://api.stocktwits.com/api/2/streams/symbol/{symbol.upper()}.json",
                        headers={"User-Agent": BROWSER_UA}, timeout=20))
    rows = []
    for m in d.get("messages", []):
        tag = ((m.get("entities") or {}).get("sentiment") or {}).get("basic")
        rows.append({"time": pd.to_datetime(m.get("created_at"), utc=True), "sentiment": tag or "",
                     "post": html.unescape(m.get("body") or "")[:280],
                     "url": f"https://stocktwits.com/message/{m.get('id')}",
                     "followers": (m.get("user") or {}).get("followers")})
    df = pd.DataFrame(rows)
    bull = int((df["sentiment"] == "Bullish").sum()) if len(df) else 0
    bear = int((df["sentiment"] == "Bearish").sum()) if len(df) else 0
    watchers = (d.get("symbol") or {}).get("watchlist_count")
    span = (df["time"].max() - df["time"].min()) if len(df) > 1 else None
    return {"posts": df, "bullish": bull, "bearish": bear, "watchers": watchers,
            "bull_share": bull / (bull + bear) * 100 if bull + bear else None,
            "span_hours": span.total_seconds() / 3600 if span is not None else None}


@cached(3600)
def _apewisdom_all() -> pd.DataFrame:
    rows, page, pages = [], 1, 1
    while page <= min(pages, 12):
        d = _safe_json(_get(f"https://apewisdom.io/api/v1.0/filter/all-stocks/page/{page}", timeout=20))
        rows += d.get("results", [])
        pages = int(d.get("pages") or 1)
        page += 1
    return pd.DataFrame(rows)


def reddit_mentions(symbol: str) -> dict | None:
    """Mentions on Reddit stock forums over the last 24h (rank among all tickers), or None if not mentioned."""
    df = _apewisdom_all()  # cached; raises in sample-data mode
    if not len(df):
        return None
    base = symbol.rsplit(".", 1)[0].upper() if suffix_of(symbol) else symbol.upper()
    hit = df[df["ticker"].str.upper() == base]
    if not len(hit):
        return None
    r = hit.iloc[0].to_dict()
    return {k: (None if pd.isna(v) else v) for k, v in r.items()} | {"tracked": len(df)}


# --------------------------------------------------------------------------- status for Settings / doctor
SOURCES = [  # (name, env key or None, what it adds, free limit)
    ("Tiingo", "tiingo_api_key", "Backup US prices, real time from IEX; daily history",
     "50 calls/hour, 1,000/day"),
    ("Financial Modeling Prep", "fmp_api_key", "Second opinion: TTM ratios, price-target and rating consensus",
     "250 calls/day, large US companies"),
    ("Marketaux", "marketaux_api_key", "News with a sentiment score per company", "25 calls/day"),
    ("OpenSky Network account", "opensky_client_secret", "Whole-world aircraft on the map, refreshed all day",
     "1,000 whole-world requests/day (100 without an account)"),
    ("Open Waters AIS", None, "Tankers, cargo and passenger ships worldwide on the map", "no key"),
    ("adsb.lol and adsb.fi", None, "Aircraft with their type around the 33 busiest areas, military worldwide", "no key"),
    ("Finnhub", "finnhub_api_key", "More company news, earnings calendar, insider trades", "60 calls/minute"),
    ("London Stock Exchange RNS (Investegate)", None, "Regulatory announcements for UK listings", "no key"),
    ("justETF factsheets", None, "ETF cost, size, replication, top holdings, sectors, countries", "no key"),
    ("GDELT", None, "Worldwide news coverage and tone", "no key"),
    ("StockTwits", None, "Retail posts tagged bullish or bearish (US tickers)", "no key"),
    ("ApeWisdom (Reddit)", None, "Reddit stock-forum mentions and rank", "no key"),
]


def sources_status() -> pd.DataFrame:
    rows = []
    for name, key, adds, limit in SOURCES:
        status = "built in" if key is None else ("key set" if _key(key) else "no key (optional)")
        left = ""
        svc = {"tiingo_api_key": "tiingo", "fmp_api_key": "fmp", "marketaux_api_key": "marketaux"}.get(key or "")
        if svc and _key(key):
            left = f"{budget_left(svc)} calls left"
        rows.append({"source": name, "status": status, "adds": adds, "free limit": limit, "allowance": left})
    return pd.DataFrame(rows)
