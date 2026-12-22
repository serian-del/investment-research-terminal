"""Readers that turn user files into candidate holdings rows.

Two input shapes:
* a holdings table (CSV/Excel with ticker, shares, average price ...)
* a Revolut trading account statement (transaction history CSV), from which
  holdings are reconstructed with the average-cost method Revolut uses.

Readers only parse. Validation and the preview happen in `validation.py`; nothing
is written to the database until the user commits the preview.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

import pandas as pd

from invterm.portfolio.parsing import map_columns, parse_money, parse_number, read_table


@dataclass
class CandidateRow:
    row_no: int  # 1-based row in the source (after header)
    ticker: str | None
    name: str | None = None
    shares: float | None = None
    avg_price: float | None = None
    currency: str | None = None
    current_price: float | None = None
    market_value: float | None = None
    category: str | None = None
    timeframe: str | None = None
    thesis: str | None = None
    account: str | None = None
    raw: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}


@dataclass
class ParsedTransaction:
    row_no: int
    ts: datetime | None
    ticker: str | None
    type: str
    raw_type: str
    quantity: float | None
    price: float | None
    amount: float | None
    currency: str | None
    fx_rate: float | None
    raw: dict
    fees: float | None = None   # charged on top of the amount (Revolut crypto lists it apart)


@dataclass
class ParseResult:
    source_type: str
    rows: list[CandidateRow]
    transactions: list[ParsedTransaction] = field(default_factory=list)
    column_mapping: dict = field(default_factory=dict)
    unmapped_columns: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    realised_pl: dict[str, float] = field(default_factory=dict)  # by currency
    cash_by_currency: dict[str, float] = field(default_factory=dict)


REVOLUT_COLUMNS = {"date", "ticker", "type", "quantity", "price per share", "total amount", "currency"}


def is_revolut_statement(df: pd.DataFrame) -> bool:
    cols = {str(c).strip().lower() for c in df.columns}
    return REVOLUT_COLUMNS.issubset(cols)


def parse_file(path_or_buffer, filename: str | None = None) -> ParseResult:
    df = read_table(path_or_buffer, filename)
    df = df.dropna(how="all")
    from invterm.portfolio import crypto  # noqa: PLC0415 - crypto imports this module

    if crypto.is_revolut_crypto(df):
        return crypto.parse_revolut_crypto(df)
    if is_revolut_statement(df):
        return parse_revolut_statement(df)
    return parse_holdings_table(df, source_type="excel" if (filename or str(path_or_buffer)).lower()
                                .endswith((".xlsx", ".xls", ".xlsm")) else "csv")


def parse_holdings_table(df: pd.DataFrame, source_type: str = "csv",
                         mapping_override: dict[str, str] | None = None) -> ParseResult:
    mapping, unmapped = map_columns(list(df.columns))
    if mapping_override:
        mapping.update(mapping_override)
        unmapped = [c for c in df.columns if c not in mapping.values()]
    rows = []
    for i, (_, r) in enumerate(df.iterrows(), start=1):
        raw = {str(k): (None if pd.isna(v) else str(v)) for k, v in r.items()}

        def g(key):
            col = mapping.get(key)
            return None if col is None else raw.get(col)

        avg, avg_ccy = parse_money(g("avg_price"))
        cur, cur_ccy = parse_money(g("current_price"))
        mv, mv_ccy = parse_money(g("market_value"))
        ccy = (g("currency") or "").strip() or None
        ticker = (g("ticker") or "").strip().upper() or None
        rows.append(CandidateRow(
            row_no=i, ticker=ticker, name=g("name"), shares=parse_number(g("shares")), avg_price=avg,
            currency=ccy.upper() if ccy and ccy not in ("GBp", "GBX") else ccy or avg_ccy or cur_ccy or mv_ccy,
            current_price=cur, market_value=mv, category=g("category"), timeframe=g("timeframe"),
            thesis=g("thesis"), account=(g("account") or "").strip() or None, raw=raw))
    res = ParseResult(source_type=source_type, rows=rows, column_mapping=mapping, unmapped_columns=unmapped)
    if "ticker" not in mapping:
        res.notes.append("No ticker/symbol column found. Map one manually.")
    if "shares" not in mapping:
        res.notes.append("No quantity/shares column found. Map one manually.")
    return res


def _revolut_type(raw: str) -> str:
    t = raw.upper()
    if t.startswith("BUY"):
        return "BUY"
    if t.startswith("SELL"):
        return "SELL"
    if "DIVIDEND" in t:
        return "DIVIDEND"
    if "TOP-UP" in t or "TOP UP" in t or t.startswith("TRANSFER") and "TO REVOLUT" in t:
        return "CASH_IN"
    if "WITHDRAWAL" in t:
        return "CASH_OUT"
    if "FEE" in t:
        return "FEE"
    if "SPLIT" in t:
        return "SPLIT"
    return "OTHER"


def parse_revolut_statement(df: pd.DataFrame) -> ParseResult:
    cols = {str(c).strip().lower(): c for c in df.columns}
    txs: list[ParsedTransaction] = []
    for i, (_, r) in enumerate(df.iterrows(), start=1):
        raw = {str(k): (None if pd.isna(v) else str(v)) for k, v in r.items()}
        raw_type = (raw.get(cols["type"]) or "").strip()
        ts = None
        d = raw.get(cols["date"])
        if d:
            try:
                ts = pd.Timestamp(d).to_pydatetime()
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
            except (ValueError, TypeError):
                ts = None
        price, pccy = parse_money(raw.get(cols["price per share"]))
        amount, accy = parse_money(raw.get(cols["total amount"]))
        ccy = (raw.get(cols["currency"]) or "").strip().upper() or pccy or accy
        fx = parse_number(raw.get(cols.get("fx rate"))) if cols.get("fx rate") else None
        ticker = (raw.get(cols["ticker"]) or "").strip().upper() or None
        txs.append(ParsedTransaction(i, ts, ticker, _revolut_type(raw_type), raw_type,
                                     parse_number(raw.get(cols["quantity"])), price, amount, ccy, fx, raw))
    rows, realised, cash, notes = reconstruct_holdings(txs)
    return ParseResult(source_type="revolut_statement", rows=rows, transactions=txs, realised_pl=realised,
                       cash_by_currency=cash, notes=notes)


def reconstruct_holdings(txs: list[ParsedTransaction]):
    """Average-cost reconstruction. Returns (rows, realised P/L by ccy, cash by ccy, notes)."""
    pos: dict[str, dict] = {}
    realised: dict[str, float] = {}
    cash: dict[str, float] = {}
    notes: list[str] = []
    ordered = sorted(txs, key=lambda t: (t.ts is None, t.ts or datetime.min.replace(tzinfo=timezone.utc), t.row_no))
    for t in ordered:
        ccy = t.currency or "?"
        if t.type == "BUY" and t.ticker:
            p = pos.setdefault(t.ticker, {"shares": 0.0, "cost": 0.0, "ccy": ccy, "rows": [], "first": t.ts})
            qty = t.quantity or 0.0
            cost = t.amount if t.amount is not None else (qty * (t.price or 0.0))
            p["shares"] += qty
            p["cost"] += abs(cost)
            p["rows"].append(t.row_no)
            cash[ccy] = cash.get(ccy, 0.0) - abs(cost)
        elif t.type == "SELL" and t.ticker:
            p = pos.setdefault(t.ticker, {"shares": 0.0, "cost": 0.0, "ccy": ccy, "rows": [], "first": t.ts})
            qty = abs(t.quantity or 0.0)
            proceeds = abs(t.amount if t.amount is not None else qty * (t.price or 0.0))
            if p["shares"] <= 0:
                notes.append(f"Row {t.row_no}: sell of {t.ticker} with no recorded position (history incomplete?)")
                avg = 0.0
            else:
                avg = p["cost"] / p["shares"]
            sold_cost = avg * min(qty, p["shares"])
            realised[ccy] = realised.get(ccy, 0.0) + proceeds - sold_cost
            p["shares"] -= qty
            p["cost"] -= sold_cost
            p["rows"].append(t.row_no)
            cash[ccy] = cash.get(ccy, 0.0) + proceeds
            if p["shares"] < -1e-9:
                notes.append(f"Row {t.row_no}: {t.ticker} goes short ({p['shares']:.6f}); history may be incomplete")
        elif t.type == "SPLIT" and t.ticker:
            p = pos.get(t.ticker)
            if p is None:
                notes.append(f"Row {t.row_no}: split for {t.ticker} without a position")
            else:
                p["shares"] += t.quantity or 0.0  # cost basis unchanged
                p["rows"].append(t.row_no)
        elif t.type in ("CASH_IN", "CASH_OUT", "DIVIDEND", "FEE"):
            if t.amount is not None:
                sign = 1 if t.type in ("CASH_IN", "DIVIDEND") else -1
                cash[ccy] = cash.get(ccy, 0.0) + sign * abs(t.amount)
        else:
            notes.append(f"Row {t.row_no}: transaction type '{t.raw_type}' not used in reconstruction")
    rows = []
    for i, (tk, p) in enumerate(sorted(pos.items()), start=1):
        if abs(p["shares"]) < 1e-9:
            continue
        avg = p["cost"] / p["shares"] if p["shares"] > 0 else None
        rows.append(CandidateRow(row_no=i, ticker=tk, shares=round(p["shares"], 9), avg_price=avg, currency=p["ccy"],
                                 raw={"source_rows": p["rows"], "first_buy": p["first"].isoformat() if p["first"] else None}))
    notes.append("Holdings reconstructed from transactions with the average-cost method. "
                 "Cash balances cover only movements in this file.")
    return rows, realised, cash, notes


# ----------------------------------------------------------------------------- screenshots
SCREENSHOT_LINE = re.compile(
    r"(?P<ticker>\b[A-Z][A-Z0-9]{0,5}(?:\.[A-Z]{1,2})?\b)\s+.*?(?P<shares>\d+(?:[.,]\d+)?)\s*(?i:shares|sh|units)\b")


def parse_screenshot_text(text: str) -> ParseResult:
    """Best-effort parse of OCR text. Results are low confidence: every row is
    flagged for manual confirmation in the preview."""
    rows = []
    for i, line in enumerate(text.splitlines(), start=1):
        mt = SCREENSHOT_LINE.search(line)
        if not mt:
            continue
        money = re.findall(r"[£$€]\s?[\d,]+(?:\.\d+)?", line)
        mv, ccy = parse_money(money[0]) if money else (None, None)
        rows.append(CandidateRow(row_no=i, ticker=mt.group("ticker").upper(), shares=parse_number(mt.group("shares")),
                                 market_value=mv, currency=ccy, raw={"ocr_line": line}))
    res = ParseResult(source_type="screenshot", rows=rows)
    res.notes.append("Read from a screenshot by OCR. Check every ticker, quantity and price before importing; "
                     "average purchase prices are usually not visible and must be entered.")
    return res


def ocr_image(path) -> str:
    try:
        import pytesseract  # noqa: PLC0415
        from PIL import Image  # noqa: PLC0415
    except ImportError as exc:
        raise RuntimeError("Screenshot OCR needs `pip install invterm[ocr]` and `brew install tesseract`. "
                           "Alternatively paste the screenshot to Claude and ask for a CSV.") from exc
    return pytesseract.image_to_string(Image.open(path))
