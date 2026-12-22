"""Deterministic synthetic data for tests and offline demos.

Every value here is invented. It is labelled Reliability.SAMPLE and the UI shows
a banner whenever sample data is in use. It must never be used for decisions.
"""
from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd

from invterm.providers.base import (
    Fundamentals,
    FxQuote,
    PriceHistory,
    Provenance,
    ProviderError,
    QuoteData,
    Reliability,
    SearchResult,
    utcnow,
)
from invterm.providers.markets import exchange_for

SAMPLE_FX_TO_GBP = {"GBP": 1.0, "USD": 0.79, "EUR": 0.85, "CHF": 0.90, "SEK": 0.073, "DKK": 0.114,
                    "NOK": 0.072, "CAD": 0.57, "AUD": 0.52, "JPY": 0.0052, "HKD": 0.10}

SAMPLE_SECTORS = ["Technology", "Healthcare", "Financial Services", "Industrials", "Consumer Cyclical",
                  "Consumer Defensive", "Energy", "Utilities", "Communication Services", "Basic Materials",
                  "Real Estate"]


# Rough, believable price levels for the names the demo shows, so sample mode does not show an S&P 500 at 2,000
# or Apple at $800. The made-up path is scaled to end near this level; its daily moves are unchanged. These are
# approximate, invented levels, not quotes. Yields are in percent, as Yahoo quotes them.
SAMPLE_LEVELS = {
    # indices
    "^GSPC": 6800, "^NDX": 25000, "^DJI": 47000, "^RUT": 2450, "^FTSE": 9600, "^FTMC": 22000,
    "^STOXX50E": 5700, "^STOXX": 570, "^GDAXI": 24000, "^FCHI": 8100, "^SSMI": 12800, "^AEX": 950,
    "^IBEX": 16000, "FTSEMIB.MI": 43000, "^N225": 49000, "^HSI": 25500, "000001.SS": 3900, "^NSEI": 26000,
    "^KS11": 3900, "^TWII": 27000, "^AXJO": 8700, "^STI": 4400, "^GSPTSE": 30500, "^BVSP": 155000,
    "^MXX": 63000, "EEM": 54, "ACWX": 66, "ES=F": 6830, "NQ=F": 25100, "^VIX": 16, "^MOVE": 80,
    "^SOX": 7000, "DX-Y.NYB": 99,
    # US sector funds
    "XLK": 290, "XLC": 115, "XLY": 235, "XLF": 53, "XLV": 150, "XLI": 155, "XLP": 79, "XLE": 90, "XLB": 90,
    "XLU": 85, "XLRE": 41,
    # US yields (percent)
    "^IRX": 3.6, "^FVX": 3.7, "^TNX": 4.1, "^TYX": 4.7,
    # currencies
    "GBPUSD=X": 1.33, "GBPEUR=X": 1.14, "EURUSD=X": 1.17, "USDJPY=X": 155, "GBPJPY=X": 206, "EURGBP=X": 0.88,
    # commodities and crypto
    "GC=F": 4200, "SI=F": 50, "CL=F": 60, "BZ=F": 64, "NG=F": 4.2, "HG=F": 5.1, "BTC-USD": 90000,
    "ETH-USD": 3100,
    # large US shares (demo holdings, movers, look-through)
    "AAPL": 270, "MSFT": 480, "NVDA": 180, "AMZN": 230, "GOOGL": 300, "META": 650, "TSLA": 430, "JPM": 310,
    "V": 340, "XOM": 117, "UNH": 330, "JNJ": 205, "WMT": 110, "PG": 147, "MA": 560, "HD": 350, "KO": 70,
    "PEP": 147, "BAC": 53, "COST": 900, "NFLX": 95, "AMD": 220, "DIS": 112, "NKE": 63, "INTC": 37,
    "AVGO": 380, "TSM": 290, "ASML": 1050, "MU": 240, "SMH": 360, "BRK-B": 500, "LLY": 1050,
    "ORCL": 200, "PLTR": 180,
    # theme funds (US)
    "IGV": 105, "CIBR": 72, "BOTZ": 35, "ARKK": 80, "ICLN": 16, "TAN": 45, "URA": 45, "LIT": 60, "ITA": 210,
    "GDX": 80, "XBI": 115, "KWEB": 38, "XHB": 105, "KRE": 62,
    # European sector funds on Xetra (euros)
    "EXV1.DE": 30, "EXV3.DE": 95, "EXV4.DE": 105, "EXH1.DE": 38, "EXV6.DE": 60, "EXH4.DE": 95, "EXV5.DE": 60,
    "EXH9.DE": 42, "EXH3.DE": 75, "EXV2.DE": 26, "EXH5.DE": 45, "EXV8.DE": 80, "EXH7.DE": 110, "EXI5.DE": 16,
    "EXV9.DE": 27,
    # European leaders (local currency)
    "ASML.AS": 900, "SAP.DE": 210, "MC.PA": 620, "NOVO-B.CO": 320, "NESN.SW": 80, "ROG.SW": 300,
    "NOVN.SW": 105, "SIE.DE": 240, "TTE.PA": 55, "SU.PA": 235, "ALV.DE": 360, "OR.PA": 370, "AIR.PA": 200,
    "DTE.DE": 27, "SAN.MC": 9.5, "RHM.DE": 1600, "RMS.PA": 2100, "ITX.MC": 52, "UCG.MI": 70, "RACE.MI": 330,
    # common London listings (sample mode prices these in pounds)
    "CSP1.L": 560, "HSPX.L": 52, "VUAG.L": 96, "VWRP.L": 125, "SHEL.L": 27, "HSBA.L": 11, "AZN.L": 135, "ULVR.L": 45, "BP.L": 4.4,
    "RR.L": 11.5, "REL.L": 32, "GSK.L": 17, "BATS.L": 42, "RIO.L": 55, "BA.L": 17, "LSEG.L": 90, "BARC.L": 4.2,
    "LLOY.L": 0.95, "NG.L": 11, "DGE.L": 18, "GLEN.L": 3.6, "TSCO.L": 4.4, "III.L": 36, "PRU.L": 10.5,
}


def _seed(ticker: str) -> int:
    return int(hashlib.sha256(ticker.upper().encode()).hexdigest()[:8], 16)


def sample_level(ticker: str) -> float | None:
    """The believable level for a ticker, nudged by a fixed amount (within 2%) so it does not land on a round
    number. None when the ticker has no level."""
    level = SAMPLE_LEVELS.get(ticker.upper())
    if level is None:
        return None
    nudge = ((_seed(ticker) >> 4) % 4001 - 2000) / 100000      # -2% .. +2%, the same every time
    return round(level * (1 + nudge), 4)


class SampleProvider:
    name = "sample"

    def __init__(self, end: date | None = None, unknown: set[str] | None = None):
        self.end = end or date.today()
        self.unknown = {u.upper() for u in (unknown or {"INVALID", "XXXX", "NOTREAL"})}

    def _check(self, ticker: str):
        if ticker.upper() in self.unknown or exchange_for(ticker) is None:
            raise ProviderError(f"sample provider: unknown ticker {ticker}")

    def _prov(self, ticker: str, ccy: str, as_of=None) -> Provenance:
        p = Provenance(self.name, utcnow(), Reliability.SAMPLE, as_of=as_of, currency=ccy,
                       market_status="sample", delayed_minutes=None)
        p.notes.append("SYNTHETIC SAMPLE DATA - not real market data")
        return p

    def get_history(self, ticker: str, start: date | None = None, end: date | None = None,
                    interval: str = "1d") -> PriceHistory:
        self._check(ticker)
        end = end or self.end
        start = start or (end - timedelta(days=365 * 5))
        rng = np.random.default_rng(_seed(ticker))
        full_idx = pd.bdate_range(end - timedelta(days=365 * 6), end)
        n = len(full_idx)
        drift = rng.uniform(-0.0002, 0.0009)
        vol = rng.uniform(0.012, 0.03)
        rets = rng.normal(drift, vol, n)
        price0 = rng.uniform(8, 400)
        close = price0 * np.exp(np.cumsum(rets))
        level = sample_level(ticker)
        if level:                                    # same moves, believable level
            close = close * (level / close[-1])
        spread = np.abs(rng.normal(0, vol / 2, n))
        open_ = close * (1 + rng.normal(0, vol / 3, n))
        high = np.maximum(open_, close) * (1 + spread)
        low = np.minimum(open_, close) * (1 - spread)
        volume = rng.lognormal(13, 0.5, n)
        df = pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "adj_close": close,
                           "volume": volume}, index=full_idx)
        df = df.loc[pd.Timestamp(start):pd.Timestamp(end)]
        if interval == "1wk":
            df = df.resample("W-FRI").agg({"open": "first", "high": "max", "low": "min", "close": "last",
                                           "adj_close": "last", "volume": "sum"}).dropna()
        elif interval == "1mo":
            df = df.resample("ME").agg({"open": "first", "high": "max", "low": "min", "close": "last",
                                        "adj_close": "last", "volume": "sum"}).dropna()
        ccy = exchange_for(ticker).currency
        # A range with no trading days (a weekend, a holiday) has no bars: return an empty history, as the
        # real providers do, dated at the last trading day on or before the end of the range.
        last = df.index[-1] if len(df) else full_idx[-1]
        return PriceHistory(ticker, df, ccy, interval,
                            self._prov(ticker, ccy, last.to_pydatetime().replace(tzinfo=timezone.utc)))

    def get_quote(self, ticker: str) -> QuoteData:
        h = self.get_history(ticker, start=self.end - timedelta(days=10))
        b = h.bars
        return QuoteData(ticker, float(b["close"].iloc[-1]), h.currency, float(b["close"].iloc[-2]),
                         h.provenance, volume=float(b["volume"].iloc[-1]), name=f"{ticker} Sample Co")

    def get_fundamentals(self, ticker: str) -> Fundamentals:
        self._check(ticker)
        rng = np.random.default_rng(_seed(ticker) + 1)
        ccy = exchange_for(ticker).currency
        price = self.get_quote(ticker).price
        shares = float(rng.uniform(5e7, 3e9))
        rev0 = float(rng.uniform(2e8, 5e10))
        g = rng.uniform(-0.05, 0.30)
        gm = rng.uniform(0.2, 0.75)
        om = gm * rng.uniform(0.15, 0.6)
        years = [date(self.end.year - i - 1, 12, 31).isoformat() for i in range(5)]
        rev = [rev0 / ((1 + g) ** i) for i in range(5)]
        annual = {
            "revenue": list(zip(years, rev)),
            "gross_profit": [(y, r * gm) for y, r in zip(years, rev)],
            "operating_income": [(y, r * om) for y, r in zip(years, rev)],
            "ebit": [(y, r * om) for y, r in zip(years, rev)],
            "ebitda": [(y, r * om * 1.25) for y, r in zip(years, rev)],
            "net_income": [(y, r * om * 0.75) for y, r in zip(years, rev)],
            "diluted_eps": [(y, r * om * 0.75 / shares) for y, r in zip(years, rev)],
            "interest_expense": [(y, r * 0.01) for y, r in zip(years, rev)],
            "pretax_income": [(y, r * om * 0.95) for y, r in zip(years, rev)],
            "tax_provision": [(y, r * om * 0.2) for y, r in zip(years, rev)],
            "total_assets": [(y, r * 1.5) for y, r in zip(years, rev)],
            "total_liabilities": [(y, r * 0.8) for y, r in zip(years, rev)],
            "total_equity": [(y, r * 0.7) for y, r in zip(years, rev)],
            "total_debt": [(y, r * rng.uniform(0.05, 0.6)) for y, r in zip(years, rev)],
            "cash": [(y, r * 0.15) for y, r in zip(years, rev)],
            "current_assets": [(y, r * 0.5) for y, r in zip(years, rev)],
            "current_liabilities": [(y, r * 0.3) for y, r in zip(years, rev)],
            "invested_capital": [(y, r * 1.0) for y, r in zip(years, rev)],
            "shares_outstanding": [(y, shares) for y in years],
            "operating_cash_flow": [(y, r * om * 1.1) for y, r in zip(years, rev)],
            "capex": [(y, -r * 0.05) for y, r in zip(years, rev)],
            "free_cash_flow": [(y, r * (om * 1.1 - 0.05)) for y, r in zip(years, rev)],
            "dividends_paid": [(y, -r * om * 0.2) for y, r in zip(years, rev)],
        }
        eps = annual["diluted_eps"][0][1]
        mcap = price * shares
        metrics = {
            "trailing_pe": price / eps if eps > 0 else None, "forward_pe": price / (eps * (1 + g)) if eps > 0 else None,
            "price_to_sales": mcap / rev0, "price_to_book": mcap / (rev0 * 0.7),
            "dividend_yield": (rev0 * om * 0.2) / mcap, "payout_ratio": 0.27, "beta": float(rng.uniform(0.6, 1.8)),
            "gross_margin": gm, "operating_margin": om, "net_margin": om * 0.75, "revenue_growth": g,
            "avg_volume_3m": float(rng.lognormal(13, 0.5)), "analyst_count": int(rng.integers(0, 30)),
        }
        sector = SAMPLE_SECTORS[_seed(ticker) % len(SAMPLE_SECTORS)]
        profile = {"name": f"{ticker} Sample Co", "sector": sector, "industry": f"{sector} (sample)",
                   "country": exchange_for(ticker).country, "currency": ccy, "financial_currency": ccy,
                   "market_cap": mcap, "shares_outstanding": shares, "quote_type": "EQUITY",
                   "summary": "Synthetic company used for testing. Not a real business."}
        return Fundamentals(ticker, profile, {k: v for k, v in metrics.items() if v is not None}, annual, {},
                            self._prov(ticker, ccy, datetime.fromisoformat(years[0]).replace(tzinfo=timezone.utc)))

    def get_rate(self, base: str, quote: str, on: date | None = None) -> FxQuote:
        if base not in SAMPLE_FX_TO_GBP or quote not in SAMPLE_FX_TO_GBP:
            raise ProviderError(f"sample fx missing {base}/{quote}")
        rate = SAMPLE_FX_TO_GBP[base] / SAMPLE_FX_TO_GBP[quote]
        d = on or self.end
        return FxQuote(base, quote, rate, d, self._prov(f"{base}{quote}", quote))

    def search(self, query: str, limit: int = 10) -> list[SearchResult]:
        q = query.upper().strip()
        if not q or q in self.unknown:
            return []
        return [SearchResult(q, f"{q} Sample Co", "SAMPLE", "EQUITY")]
