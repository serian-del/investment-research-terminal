"""Crypto bought on Revolut: its own account statement, holdings in a separate "Crypto" account, live prices.

Revolut keeps crypto apart from shares. Its crypto account statement (Crypto, ..., Statement, CSV) looks like:

    Symbol,Type,Quantity,Price,Value,Fees,Date
    ETH,Buy,0.1,"£3,000.00",£300.00,£3.00,"Nov 5, 2026, 2:15:30 PM"

* `Value` is quantity x price; `Fees` are charged on top of it, and Revolut takes them out of the coins:
  0.1 ETH bought with a £3.00 fee leaves 0.1 - 3.00 / 3,000.00 = 0.099 ETH in the
  balance. The average entry price Revolut shows is the trade price (fee left out).
* `Date` is UK local time and may use a narrow no-break space before AM/PM.
* A coin bought in pounds becomes the ticker ETH-GBP, which has a live price round the clock.

Crypto is not allowed in an ISA, so it sits in a general account of its own (CRYPTO_ACCOUNT) and counts as
swing money, never as ISA money. Unlike a share statement, this file is the only record of crypto, so
importing it adds the coins to your holdings (a trade imported before is never counted twice).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import select

from invterm.db import models as m
from invterm.portfolio.importers import ParsedTransaction, ParseResult, reconstruct_holdings
from invterm.portfolio.parsing import parse_money, parse_number
from invterm.providers.markets import crypto_ticker, is_crypto

SOURCE = "revolut_crypto"
CRYPTO_ACCOUNT = "Crypto"
CATEGORY = "Swing trading"
COLUMNS = {"symbol", "type", "quantity", "price", "value", "fees", "date"}
UK = ZoneInfo("Europe/London")
NAMES = {"BTC": "Bitcoin", "ETH": "Ether", "SOL": "Solana", "XRP": "XRP", "ADA": "Cardano", "DOGE": "Dogecoin"}


def is_revolut_crypto(df: pd.DataFrame) -> bool:
    cols = {str(c).strip().lower() for c in df.columns}
    return COLUMNS.issubset(cols) and "ticker" not in cols


def coin_name(ticker: str) -> str:
    sym = ticker.upper().split("-")[0]
    return NAMES.get(sym, sym)


def _when(text: str | None) -> datetime | None:
    """'Nov 5, 2026, 2:15:30 PM' (UK time) as a UTC time."""
    if not text:
        return None
    clean = " ".join(str(text).replace(" ", " ").replace(" ", " ").split())
    try:
        ts = pd.Timestamp(clean).to_pydatetime()
    except (ValueError, TypeError):
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UK)
    return ts.astimezone(timezone.utc)


def _kind(raw: str) -> str:
    t = raw.strip().upper()
    if t.startswith("BUY"):
        return "BUY"
    if t.startswith("SELL"):
        return "SELL"
    return "OTHER"   # sends, receives, staking rewards: listed, not used


def parse_revolut_crypto(df: pd.DataFrame) -> ParseResult:
    cols = {str(c).strip().lower(): c for c in df.columns}
    txs: list[ParsedTransaction] = []
    for i, (_, r) in enumerate(df.iterrows(), start=1):
        raw = {str(k): (None if pd.isna(v) else str(v)) for k, v in r.items()}
        sym = (raw.get(cols["symbol"]) or "").strip().upper()
        raw_type = (raw.get(cols["type"]) or "").strip()
        price, pccy = parse_money(raw.get(cols["price"]))
        value, vccy = parse_money(raw.get(cols["value"]))
        fees, fccy = parse_money(raw.get(cols["fees"]))
        ccy = (pccy or vccy or fccy or "GBP").upper()
        qty = parse_number(raw.get(cols["quantity"]))
        txs.append(ParsedTransaction(i, _when(raw.get(cols["date"])), crypto_ticker(sym, ccy) if sym else None,
                                     _kind(raw_type), raw_type, abs(qty) if qty is not None else None, price,
                                     value, ccy, None, raw, fees=abs(fees) if fees else None))
    rows, realised, _, notes = reconstruct_holdings([t for t in txs if t.type in ("BUY", "SELL")])
    for r in rows:
        r.account, r.name = CRYPTO_ACCOUNT, coin_name(r.ticker or "")
    other = [t for t in txs if t.type == "OTHER"]
    if other:
        notes.append(f"{len(other)} row(s) that are not a buy or a sell (e.g. "
                     f"{other[0].raw_type or 'blank'}) were left out.")
    return ParseResult(source_type=SOURCE, rows=rows, transactions=txs, realised_pl=realised, notes=notes)


@dataclass
class CryptoImport:
    account: str = CRYPTO_ACCOUNT
    added: int = 0
    already: int = 0
    holdings: dict[str, float] = field(default_factory=dict)   # ticker -> coins held after the import
    notes: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        held = ", ".join(f"{q:.8f} {t.split('-')[0]}" for t, q in self.holdings.items()) or "no coins"
        return (f"{self.account}: {self.added} new" + (f", {self.already} already there" if self.already else "")
                + f". You now hold {held}.")


def coins_after_fee(coins: float, price: float, fee: float) -> float:
    """The coins left after Revolut takes its fee (in pounds) out of them, at the trade price."""
    return max(0.0, coins - (fee or 0.0) / price) if price > 0 else coins


def net_old_buys_of_fees(s, *, dry_run: bool = False) -> list[tuple[str, float, float | None]]:
    """Crypto buys stored before fees came out of the coins: take the fee out of each one, then rebuild the
    coin holding from its trades (coins net of fees, average = share-weighted trade price, as Revolut shows).
    Returns (ticker, coins, average) for each holding it changed. Safe to run again: a trade already done is
    marked "net of fee" and left alone."""
    from invterm.portfolio.service import NET_OF_FEE

    fee_coins: dict[tuple[str, str], float] = {}
    for tx in s.scalars(select(m.Transaction).where(m.Transaction.type == "BUY")):
        if not (tx.ticker and is_crypto(tx.ticker) and tx.fees and tx.price and tx.quantity):
            continue
        if NET_OF_FEE in (tx.raw_type or ""):
            continue
        k = (tx.ticker, tx.account or CRYPTO_ACCOUNT)
        fee_coins[k] = fee_coins.get(k, 0.0) + tx.quantity - coins_after_fee(tx.quantity, tx.price, tx.fees)
        if dry_run:
            continue
        tx.quantity = coins_after_fee(tx.quantity, tx.price, tx.fees)
        tx.amount = tx.quantity * tx.price
        tx.raw_type = f"{tx.raw_type or 'BUY'} {NET_OF_FEE}"[:64]
    s.flush()
    out = []
    for (ticker, account), less in fee_coins.items():
        h = s.scalars(select(m.Holding).where(m.Holding.ticker == ticker, m.Holding.account == account,
                                              m.Holding.is_active.is_(True))).first()
        if h is None:
            continue
        coins, avg = max(0.0, (h.shares or 0.0) - less), h.avg_price
        if not dry_run:
            # when the stored trades account for every coin, the average is their weighted price, as Revolut
            # works it out; otherwise the average already held is kept
            buys = coins_from_trades(s, ticker, account)
            if buys is not None and abs(buys[0] - coins) < 1e-9:
                avg = buys[1]
            h.shares, h.avg_price, h.declared_market_value = coins, avg, None
        out.append((ticker, coins, avg))
    s.flush()
    return out


def coins_from_trades(s, ticker: str, account: str) -> tuple[float, float | None] | None:
    """(coins, average price) worked out from the stored buys and sells, oldest first; None with no trades."""
    coins, cost, seen = 0.0, 0.0, False
    for tx in s.scalars(select(m.Transaction).where(m.Transaction.ticker == ticker,
                                                    m.Transaction.type.in_(("BUY", "SELL")))
                        .order_by(m.Transaction.ts)):
        if tx.account and tx.account != account:
            continue
        seen, q = True, tx.quantity or 0.0
        if tx.type == "BUY":
            coins, cost = coins + q, cost + q * (tx.price or 0.0)
        else:   # a sale keeps the average
            avg = cost / coins if coins else 0.0
            coins = max(0.0, coins - q)
            cost = avg * coins
    return (coins, cost / coins if coins else None) if seen else None


def record_sell(s, ticker: str, qty: float, price: float, currency: str, account: str, when: datetime,
                fees: float = 0.0) -> bool:
    """A sale of coins: fewer held, average price unchanged. False if it was recorded before."""
    from invterm.portfolio.service import _tx_key

    key = _tx_key(when, ticker, "SELL", qty, None)
    if any(_tx_key(x.ts, x.ticker, x.type, x.quantity, x.amount) == key
           for x in s.scalars(select(m.Transaction).where(m.Transaction.ticker == ticker))):
        return False
    h = s.scalars(select(m.Holding).where(m.Holding.ticker == ticker, m.Holding.account == account,
                                          m.Holding.is_active.is_(True))).first()
    if h is not None:
        h.shares = max(0.0, (h.shares or 0.0) - qty)
        if h.shares <= 1e-12:
            h.is_active = False
    s.add(m.Transaction(ts=when, ticker=ticker, type="SELL", quantity=qty, price=price, amount=qty * price,
                        currency=currency, fees=fees or None, account=account, source=SOURCE, raw_type="SELL"))
    s.flush()
    return True


def import_crypto(s, parse: ParseResult, account: str = CRYPTO_ACCOUNT) -> CryptoImport:
    """Add a Revolut crypto statement's buys and sells to your holdings and buy history, oldest first."""
    from invterm.portfolio.service import record_buy

    rep = CryptoImport(account)
    trades = [t for t in parse.transactions if t.type in ("BUY", "SELL") and t.ticker and t.ts and t.quantity]
    for t in sorted(trades, key=lambda t: t.ts):
        price = t.price or ((t.amount or 0.0) / t.quantity)
        if price <= 0:
            rep.notes.append(f"Row {t.row_no}: no price, left out.")
            continue
        if t.type == "BUY":
            r = record_buy(s, t.ticker, t.quantity, price, t.currency or "GBP", account, t.ts, t.fees or 0.0,
                           name=coin_name(t.ticker))
            new = r.transaction_recorded
            if new:
                tx = s.scalars(select(m.Transaction).where(m.Transaction.ticker == t.ticker)
                               .order_by(m.Transaction.id.desc())).first()
                from invterm.portfolio.service import NET_OF_FEE

                tx.source = SOURCE
                tx.raw_type = (t.raw_type or "Buy") + (f" {NET_OF_FEE}" if t.fees else "")
                h = r.holding
                if h.category_source != "user":
                    h.category, h.category_source = CATEGORY, "user"
        else:
            new = record_sell(s, t.ticker, t.quantity, price, t.currency or "GBP", account, t.ts, t.fees or 0.0)
        rep.added += int(new)
        rep.already += int(not new)
    s.flush()
    for h in s.scalars(select(m.Holding).where(m.Holding.account == account, m.Holding.is_active.is_(True))):
        if is_crypto(h.ticker):
            rep.holdings[h.ticker] = float(h.shares)
    rep.notes += [n for n in parse.notes if "left out" in n]
    return rep
