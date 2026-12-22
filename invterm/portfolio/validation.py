"""Import validation and preview.

Rules:
* Nothing is changed silently. Suggestions (e.g. "LSE trades in GBP") are shown
  as issues with a `suggestion`; they apply only if the user accepts them.
* Errors block a row; warnings need explicit acknowledgement at commit.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from invterm.defaults import SUPPORTED_CURRENCIES
from invterm.portfolio.importers import CandidateRow, ParseResult
from invterm.providers.markets import exchange_for, is_plausible_ticker, suffix_of

MV_TOLERANCE = 0.03  # 3% between declared value and shares x price


@dataclass
class Issue:
    severity: str  # error | warning | info
    code: str
    message: str
    row_no: int | None = None
    ticker: str | None = None
    field: str | None = None
    suggestion: dict | None = None  # e.g. {"currency": "GBP"} – applied only if accepted

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class ImportPreview:
    parse: ParseResult
    issues: list[Issue] = field(default_factory=list)
    live_prices: dict[str, dict] = field(default_factory=dict)
    existing_tickers: set[str] = field(default_factory=set)

    @property
    def rows(self) -> list[CandidateRow]:
        return self.parse.rows

    def issues_for(self, row_no: int) -> list[Issue]:
        return [i for i in self.issues if i.row_no == row_no]

    def blocked_rows(self) -> set[int]:
        return {i.row_no for i in self.issues if i.severity == "error" and i.row_no is not None}

    @property
    def counts(self) -> dict[str, int]:
        out = {"error": 0, "warning": 0, "info": 0}
        for i in self.issues:
            out[i.severity] += 1
        return out


def validate(parse: ParseResult, data_service=None, existing_tickers: set[str] | None = None,
             check_live: bool = True) -> ImportPreview:
    pv = ImportPreview(parse=parse, existing_tickers=set(existing_tickers or ()))
    add = pv.issues.append
    for note in parse.notes:
        add(Issue("info", "parser_note", note))
    seen: dict[str, int] = {}
    for r in parse.rows:
        t = r.ticker
        if not t:
            add(Issue("error", "missing_ticker", "No ticker on this row.", r.row_no, field="ticker"))
            continue
        if not is_plausible_ticker(t):
            add(Issue("error", "invalid_ticker_format", f"'{t}' does not look like a ticker symbol.", r.row_no, t,
                      "ticker"))
        key = f"{t}|{r.account or ''}"
        if key in seen:
            add(Issue("error", "duplicate_in_file",
                      f"{t} appears more than once{' in ' + r.account if r.account else ''} "
                      f"(rows {seen[key]} and {r.row_no}). Merge or remove one.", r.row_no, t, "ticker"))
        else:
            seen[key] = r.row_no
        if t in pv.existing_tickers:
            add(Issue("warning", "already_held",
                      f"{t} is already in your portfolio. Choose whether this import replaces or adds to it.",
                      r.row_no, t))
        # quantities
        if r.shares is None:
            add(Issue("error", "missing_shares", "Number of shares is missing or unreadable.", r.row_no, t, "shares"))
        elif r.shares <= 0:
            add(Issue("error", "non_positive_shares", f"Share quantity {r.shares} is not positive.", r.row_no, t,
                      "shares"))
        # purchase price
        if r.avg_price is None:
            add(Issue("warning", "missing_avg_price",
                      "Average purchase price missing: profit/loss cannot be calculated until it is added.",
                      r.row_no, t, "avg_price"))
        elif r.avg_price <= 0:
            add(Issue("error", "non_positive_avg_price", f"Average price {r.avg_price} is not positive.", r.row_no,
                      t, "avg_price"))
        # currency
        ex = exchange_for(t)
        if suffix_of(t) == "?":
            add(Issue("warning", "unknown_exchange",
                      f"Exchange suffix of {t} is not recognised; currency and market hours unknown.", r.row_no, t))
        if r.currency is None:
            sug = {"currency": ex.currency} if ex else None
            add(Issue("warning", "missing_currency",
                      "Trading currency not given" + (f"; {ex.name} trades in {ex.currency}." if ex else "."),
                      r.row_no, t, "currency", sug))
        elif r.currency.upper() not in SUPPORTED_CURRENCIES:
            add(Issue("error", "unsupported_currency", f"Currency '{r.currency}' is not recognised.", r.row_no, t,
                      "currency"))
        elif ex and r.currency.upper() != ex.currency:
            add(Issue("warning", "currency_mismatch",
                      f"{t} trades on {ex.name} in {ex.currency}, but the file says {r.currency}. "
                      f"If the price is in {r.currency}, P/L will be converted; otherwise correct it.",
                      r.row_no, t, "currency", {"currency": ex.currency}))
        if ex and ex.code == "US" and r.currency and r.currency.upper() not in ("USD",):
            add(Issue("warning", "possible_missing_suffix",
                      f"{t} has no exchange suffix (treated as US-listed) but is priced in {r.currency}. "
                      f"Non-US listings need a suffix such as .L, .DE, .PA, .AS.", r.row_no, t, "ticker"))
        # internal consistency
        if r.shares and r.current_price and r.market_value:
            implied = r.shares * r.current_price
            if implied and abs(implied - r.market_value) / max(abs(r.market_value), 1e-9) > MV_TOLERANCE:
                add(Issue("warning", "inconsistent_value",
                          f"Shares × price = {implied:,.2f} but market value says {r.market_value:,.2f}. "
                          "Check the share quantity.", r.row_no, t, "shares"))
    # live checks
    if check_live and data_service is not None:
        for r in parse.rows:
            t = r.ticker
            if not t or not is_plausible_ticker(t) or t in pv.live_prices:
                continue
            q = data_service.get_quote(t)
            pv.live_prices[t] = {"price": q.price, "currency": q.currency, "label": q.label, "stale": q.stale}
            if not q.ok:
                add(Issue("error", "ticker_not_found",
                          f"No market data found for {t}. It may be invalid, delisted or need an exchange suffix. "
                          f"({q.message})", r.row_no, t, "ticker"))
                continue
            if q.stale:
                add(Issue("warning", "stale_price", f"Only a stale price is available for {t}: {q.label}.",
                          r.row_no, t))
            if r.currency and q.currency and r.currency.upper() != q.currency.upper():
                add(Issue("warning", "currency_differs_from_market",
                          f"Market data quotes {t} in {q.currency}; the file says {r.currency}.", r.row_no, t,
                          "currency", {"currency": q.currency}))
            ref_price = r.avg_price
            if ref_price and q.price and r.currency and r.currency.upper() == (q.currency or "").upper():
                ratio = ref_price / q.price
                if 60 <= ratio <= 160:
                    add(Issue("warning", "price_unit_pence",
                              f"Average price {ref_price:,.2f} is ~100× the market price {q.price:,.2f}. "
                              "It may be in pence rather than pounds.", r.row_no, t, "avg_price",
                              {"avg_price": round(ref_price / 100.0, 6)}))
                elif ratio > 20 or ratio < 0.02:
                    add(Issue("warning", "price_out_of_range",
                              f"Average price {ref_price:,.2f} is far from market price {q.price:,.2f}. "
                              "Check the ticker, currency or for a share split.", r.row_no, t, "avg_price"))
            if r.shares and r.market_value and q.price and not r.current_price:
                implied = r.shares * q.price
                if abs(implied - r.market_value) / max(abs(r.market_value), 1e-9) > 0.10:
                    add(Issue("warning", "inconsistent_value_live",
                              f"Shares × live price = {implied:,.2f} vs stated value {r.market_value:,.2f} (>10% apart). "
                              "Prices may have moved, or the share count may be wrong.", r.row_no, t, "shares"))
        missing = [r.ticker for r in parse.rows if r.ticker and not pv.live_prices.get(r.ticker, {}).get("price")]
        if missing:
            add(Issue("info", "missing_prices", f"No current price for: {', '.join(sorted(set(missing)))}."))
    return pv
