"""Small free sources: Stooq (daily prices), Frankfurter/ECB (FX), SEC EDGAR
(US filings and XBRL facts), Finnhub (news, earnings calendar, insiders)."""
from __future__ import annotations

import io
import logging
import time
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import requests

from invterm.config import get_settings
from invterm.providers.base import (
    CalendarEvent,
    Fundamentals,
    FxQuote,
    NewsArticle,
    PriceHistory,
    Provenance,
    ProviderError,
    QuoteData,
    Reliability,
    utcnow,
)
from invterm.providers.markets import exchange_for, market_status, suffix_of

log = logging.getLogger(__name__)


def _get(url: str, *, params=None, headers=None, timeout=None) -> requests.Response:
    """GET through the shared client: timeout, backoff, circuit breaker, key-safe errors."""
    from invterm.providers import http

    return http.get(url, params=params, headers=headers, timeout=timeout)


# ----------------------------------------------------------------------------- Stooq
STOOQ_SUFFIX = {"": ".us", ".L": ".uk", ".DE": ".de", ".F": ".de", ".HK": ".hk", ".T": ".jp"}


class StooqProvider:
    """Daily OHLCV fallback. Coverage outside US/UK/DE is patchy."""

    name = "stooq"

    def _symbol(self, ticker: str) -> str:
        suf = suffix_of(ticker)
        if suf not in STOOQ_SUFFIX:
            raise ProviderError(f"stooq has no mapping for {ticker}")
        base = ticker.rsplit(".", 1)[0] if suf else ticker
        return (base.replace("-", ".") + STOOQ_SUFFIX[suf]).lower()

    def get_history(self, ticker: str, start: date | None = None, end: date | None = None,
                    interval: str = "1d") -> PriceHistory:
        if interval not in ("1d", "1wk", "1mo"):
            raise ProviderError("stooq supports daily/weekly/monthly only")
        i = {"1d": "d", "1wk": "w", "1mo": "m"}[interval]
        params = {"s": self._symbol(ticker), "i": i}
        if start:
            params["d1"] = start.strftime("%Y%m%d")
        if end:
            params["d2"] = end.strftime("%Y%m%d")
        r = _get("https://stooq.com/q/d/l/", params=params)
        if "verify your browser" in r.text[:2000].lower() or r.text.lstrip().startswith("<!DOCTYPE"):
            raise ProviderError("stooq now requires browser verification; automated downloads blocked")
        if not r.text or r.text.strip().lower().startswith(("no data", "<")):
            raise ProviderError(f"stooq returned no data for {ticker}")
        df = pd.read_csv(io.StringIO(r.text))
        if "Close" not in df:
            raise ProviderError(f"stooq response for {ticker} not understood")
        df = df.rename(columns=str.lower).set_index("date")
        df.index = pd.to_datetime(df.index)
        df["adj_close"] = df["close"]
        if "volume" not in df:
            df["volume"] = float("nan")
        ex = exchange_for(ticker)
        ccy = ex.currency if ex else "USD"
        if suffix_of(ticker) == ".L":  # Stooq quotes LSE in pence
            for c in ("open", "high", "low", "close", "adj_close"):
                df[c] = df[c] / 100.0
        prov = Provenance(self.name, utcnow(), Reliability.UNOFFICIAL,
                          as_of=df.index[-1].to_pydatetime().replace(tzinfo=timezone.utc), currency=ccy,
                          market_status=market_status(ticker))
        prov.notes.append("adjusted close not supplied by Stooq; close used")
        return PriceHistory(ticker, df[["open", "high", "low", "close", "adj_close", "volume"]], ccy,
                            interval, prov)

    def get_quote(self, ticker: str) -> QuoteData:
        h = self.get_history(ticker, start=date.today() - timedelta(days=10))
        bars = h.bars
        prev = float(bars["close"].iloc[-2]) if len(bars) > 1 else None
        h.provenance.notes.append("last daily close used as quote")
        return QuoteData(ticker, float(bars["close"].iloc[-1]), h.currency, prev, h.provenance,
                         volume=float(bars["volume"].iloc[-1]))


# ----------------------------------------------------------------------------- Frankfurter (ECB)
class FrankfurterProvider:
    """ECB reference rates via frankfurter. Published once per working day ~16:00 CET."""

    name = "ecb_frankfurter"
    HOSTS = ("https://api.frankfurter.dev/v1", "https://api.frankfurter.app")

    def _fetch(self, path: str, params: dict) -> dict:
        last = None
        for host in self.HOSTS:
            try:
                return _get(f"{host}/{path}", params=params).json()
            except ProviderError as exc:
                last = exc
        raise ProviderError(str(last))

    def get_rate(self, base: str, quote: str, on: date | None = None) -> FxQuote:
        if base == quote:
            d = on or date.today()
            return FxQuote(base, quote, 1.0, d, Provenance(self.name, utcnow(), Reliability.DERIVED))
        data = self._fetch(on.isoformat() if on else "latest", {"from": base, "to": quote})
        rate = data.get("rates", {}).get(quote)
        if rate is None:
            raise ProviderError(f"no ECB rate for {base}/{quote}")
        d = date.fromisoformat(data["date"])
        return FxQuote(base, quote, float(rate), d,
                       Provenance(self.name, utcnow(), Reliability.OFFICIAL,
                                  as_of=datetime(d.year, d.month, d.day, 16, tzinfo=timezone.utc)))

    def get_series(self, base: str, quote: str, start: date, end: date | None = None) -> pd.Series:
        rng = f"{start.isoformat()}..{(end or date.today()).isoformat()}"
        data = self._fetch(rng, {"from": base, "to": quote})
        s = pd.Series({pd.Timestamp(k): v[quote] for k, v in data.get("rates", {}).items() if quote in v})
        if s.empty:
            raise ProviderError(f"no ECB series for {base}/{quote}")
        return s.sort_index()


# ----------------------------------------------------------------------------- SEC EDGAR
SEC_TAGS = {
    "revenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"],
    "gross_profit": ["GrossProfit"],
    "operating_income": ["OperatingIncomeLoss"],
    "net_income": ["NetIncomeLoss"],
    "diluted_eps": ["EarningsPerShareDiluted"],
    "interest_expense": ["InterestExpense", "InterestExpenseNonoperating"],
    "pretax_income": ["IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"],
    "tax_provision": ["IncomeTaxExpenseBenefit"],
    "total_assets": ["Assets"],
    "total_liabilities": ["Liabilities"],
    "total_equity": ["StockholdersEquity"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue"],
    "current_assets": ["AssetsCurrent"],
    "current_liabilities": ["LiabilitiesCurrent"],
    "long_term_debt": ["LongTermDebt", "LongTermDebtNoncurrent"],
    "operating_cash_flow": ["NetCashProvidedByUsedInOperatingActivities"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets",
              "PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets"],
    "dividends_paid": ["PaymentsOfDividends", "PaymentsOfDividendsCommonStock"],
    "buybacks": ["PaymentsForRepurchaseOfCommonStock"],
    "shares_outstanding": ["EntityCommonStockSharesOutstanding"],
}


class SecEdgarProvider:
    """US issuers only. Official XBRL data from 10-K filings. SEC asks for a
    descriptive User-Agent with contact details and max 10 requests/second."""

    name = "sec_edgar"
    _ticker_map: dict[str, int] | None = None

    def _headers(self) -> dict:
        return {"User-Agent": get_settings().sec_user_agent, "Accept-Encoding": "gzip, deflate"}

    def cik_for(self, ticker: str) -> int:
        if suffix_of(ticker) != "":
            raise ProviderError("SEC EDGAR covers US-listed issuers only")
        if SecEdgarProvider._ticker_map is None:
            data = _get("https://www.sec.gov/files/company_tickers.json", headers=self._headers()).json()
            SecEdgarProvider._ticker_map = {v["ticker"].upper(): int(v["cik_str"]) for v in data.values()}
        cik = SecEdgarProvider._ticker_map.get(ticker.upper().replace("-", "."))
        if cik is None:
            cik = SecEdgarProvider._ticker_map.get(ticker.upper())
        if cik is None:
            raise ProviderError(f"{ticker} not found in SEC ticker list")
        return cik

    def get_fundamentals(self, ticker: str) -> Fundamentals:
        cik = self.cik_for(ticker)
        time.sleep(0.12)
        facts = _get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json", headers=self._headers()).json()
        gaap = facts.get("facts", {}).get("us-gaap", {})
        dei = facts.get("facts", {}).get("dei", {})
        annual: dict[str, list] = {}
        for canon, tags in SEC_TAGS.items():
            for tag in tags:
                node = gaap.get(tag) or dei.get(tag)
                if not node:
                    continue
                unit_key = next(iter(node.get("units", {})), None)
                if unit_key is None:
                    continue
                pts = {}
                for f in node["units"][unit_key]:
                    if f.get("form") not in ("10-K", "10-K/A") or f.get("fp") != "FY":
                        continue
                    # keep full-year duration facts only (approx 1 year) for flow items
                    if "start" in f:
                        days = (date.fromisoformat(f["end"]) - date.fromisoformat(f["start"])).days
                        if not 350 <= days <= 380:
                            continue
                    pts[f["end"]] = float(f["val"])  # later filings overwrite restated values
                if pts:
                    cand = sorted(pts.items(), reverse=True)[:10]
                    # companies switch XBRL tags over time: keep the tag with the most recent period
                    if canon not in annual or cand[0][0] > annual[canon][0][0]:
                        annual[canon] = cand
        if "operating_cash_flow" in annual and "capex" in annual:
            capex = dict(annual["capex"])
            annual["free_cash_flow"] = [(p, v - capex[p]) for p, v in annual["operating_cash_flow"] if p in capex]
            annual["capex"] = [(p, -v) for p, v in annual["capex"]]  # outflow negative, as Yahoo
        if "dividends_paid" in annual:
            annual["dividends_paid"] = [(p, -abs(v)) for p, v in annual["dividends_paid"]]
        latest = max((v[0][0] for v in annual.values() if v), default=None)
        prov = Provenance(self.name, utcnow(), Reliability.OFFICIAL,
                          as_of=datetime.fromisoformat(latest).replace(tzinfo=timezone.utc) if latest else None,
                          currency="USD")
        prov.notes.append(f"SEC companyfacts CIK {cik}")
        return Fundamentals(ticker, {"name": facts.get("entityName"), "financial_currency": "USD", "cik": cik},
                            {}, annual, {}, prov)

    def get_filings(self, ticker: str, forms=("10-K", "10-Q", "8-K", "4", "SC 13D", "SC 13G")) -> list[NewsArticle]:
        cik = self.cik_for(ticker)
        data = _get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", headers=self._headers()).json()
        recent = data.get("filings", {}).get("recent", {})
        out = []
        for i, form in enumerate(recent.get("form", [])):
            if form not in forms:
                continue
            acc = recent["accessionNumber"][i].replace("-", "")
            doc = recent["primaryDocument"][i]
            url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{doc}"
            d = date.fromisoformat(recent["filingDate"][i])
            out.append(NewsArticle(
                ticker, f"{form} filed {d.isoformat()}" + (f": {recent['primaryDocDescription'][i]}"
                                                           if recent.get("primaryDocDescription") else ""),
                url, "SEC EDGAR", datetime(d.year, d.month, d.day, tzinfo=timezone.utc),
                "insider" if form == "4" else "filing", "verified", self.name))
            if len(out) >= 40:
                break
        return out


# ----------------------------------------------------------------------------- Finnhub
class FinnhubProvider:
    name = "finnhub"
    BASE = "https://finnhub.io/api/v1"

    def __init__(self, api_key: str | None = None):
        key = api_key or (get_settings().finnhub_api_key.get_secret_value()
                          if get_settings().finnhub_api_key else None)
        if not key:
            raise ProviderError("Finnhub key not configured (INVTERM_FINNHUB_API_KEY)")
        self._key = key

    def _call(self, path: str, **params):
        params["token"] = self._key
        try:
            return _get(f"{self.BASE}/{path}", params=params).json()
        except ProviderError as exc:  # never leak the token in messages
            raise ProviderError(str(exc).replace(self._key, "***")) from None

    def get_news(self, ticker: str, days: int = 14) -> list[NewsArticle]:
        sym = ticker if suffix_of(ticker) == "" else ticker  # Finnhub free news is mostly US
        to = date.today()
        data = self._call("company-news", symbol=sym, **{"from": (to - timedelta(days=days)).isoformat(),
                                                         "to": to.isoformat()})
        return [NewsArticle(ticker, d.get("headline", ""), d.get("url", ""), d.get("source"),
                            datetime.fromtimestamp(d["datetime"], tz=timezone.utc) if d.get("datetime") else None,
                            "news", "reported", self.name, d.get("summary"))
                for d in data if d.get("url")]

    def get_earnings_calendar(self, start: date, end: date) -> list[CalendarEvent]:
        data = self._call("calendar/earnings", **{"from": start.isoformat(), "to": end.isoformat()})
        return [CalendarEvent(e.get("symbol"), "earnings", date.fromisoformat(e["date"]) if e.get("date") else None,
                              f"Earnings ({e.get('hour') or 'time n/a'}); EPS est {e.get('epsEstimate')}",
                              self.name)
                for e in data.get("earningsCalendar", [])]

    def get_insider_transactions(self, ticker: str) -> list[NewsArticle]:
        data = self._call("stock/insider-transactions", symbol=ticker)
        out = []
        for d in data.get("data", [])[:30]:
            txt = f"{d.get('name')} {'bought' if (d.get('change') or 0) > 0 else 'sold'} {abs(d.get('change') or 0):,.0f} shares"
            dt = d.get("transactionDate")
            out.append(NewsArticle(ticker, txt, f"https://finnhub.io/insider/{ticker}#{d.get('id', dt)}", "Finnhub",
                                   datetime.fromisoformat(dt).replace(tzinfo=timezone.utc) if dt else None,
                                   "insider", "reported", self.name))
        return out
