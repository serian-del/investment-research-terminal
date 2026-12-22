"""Reusable interactive blocks: position sizing calculator, opportunities table."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from invterm.app.common import banner, money
from invterm.risk.sizing import SizingInput, size_position


def sizing_calculator(key: str, s, ds, ticker: str | None = None, entry: float | None = None,
                      stop: float | None = None, target: float | None = None, currency: str | None = None,
                      sector: str | None = None, timeframe: str = "swing"):
    """Interactive position sizing within the configured limits. Uses the recorded
    portfolio value and cash; never assumes capital that hasn't been entered."""
    from invterm.portfolio.analysis import portfolio_limits
    from invterm.portfolio.valuation import value_portfolio

    lim = portfolio_limits(s)
    v = value_portfolio(s, ds)
    base = v.base_currency
    c = st.columns(4)
    pv = c[0].number_input(f"Portfolio value ({base})", min_value=0.0, value=float(round(v.total_base or 0.0, 2)),
                           step=100.0, key=f"{key}_pv",
                           help="From your recorded holdings and cash. Change it here only for a what-if.")
    cash = c[1].number_input(f"Available cash ({base})", min_value=0.0, value=float(round(v.cash_base or 0.0, 2)),
                             step=100.0, key=f"{key}_cash")
    risk_pct = c[2].number_input("Risk per trade %", min_value=0.05, max_value=5.0,
                                 value=float(lim["max_risk_per_trade_pct"]), step=0.05, key=f"{key}_risk",
                                 help=f"Capped at your limit of {lim['max_risk_per_trade_pct']}% whatever is entered.")
    frac = c[3].toggle("Fractional shares", value=True, key=f"{key}_frac")
    c = st.columns(4)
    tk = c[0].text_input("Ticker", value=ticker or "", key=f"{key}_tk").upper().strip()
    e = c[1].number_input(f"Entry ({currency or 'trading ccy'})", min_value=0.0, value=float(entry or 0.0),
                          format="%.4f", key=f"{key}_e")
    sp = c[2].number_input("Stop-loss", min_value=0.0, value=float(stop or 0.0), format="%.4f", key=f"{key}_s")
    tg = c[3].number_input("Target (optional)", min_value=0.0, value=float(target or 0.0), format="%.4f",
                           key=f"{key}_t")
    if not pv:
        banner("Enter your portfolio (onboarding or Holdings & Import) or type a value above. Nothing is assumed.", "info")
        return None
    if not e or not sp:
        st.caption("Enter an entry and a stop to size the position.")
        return None
    fx = 1.0
    ccy = currency
    if tk and not ccy:
        q = ds.get_quote(tk)
        ccy = q.currency
    if ccy and ccy != base:
        try:
            fx = ds.fx_rate(ccy, base).rate
        except Exception:  # noqa: BLE001
            banner(f"No FX rate for {ccy}→{base}; sizing in {ccy} as if it were {base}.", "stale")
    h = v.holdings
    existing = float(h.loc[h["ticker"] == tk, "value_base"].sum()) if len(h) and tk else 0.0
    sec_val = float(h.loc[h["sector"] == sector, "value_base"].sum()) if len(h) and sector else 0.0
    spec_val = float(h.loc[h["category"] == "Speculative", "value_base"].sum()) if len(h) else 0.0
    r = size_position(SizingInput(portfolio_value=pv, available_cash=cash, entry=e, stop=sp, fx_to_base=fx,
                                  target=tg or None, risk_pct=risk_pct, existing_position_value=existing,
                                  existing_sector_value=sec_val, timeframe=timeframe, allow_fractional=frac,
                                  existing_speculative_value=spec_val), lim)
    if not r.ok:
        for w in r.warnings:
            banner(w, "stale")
        return r
    m = st.columns(6)
    m[0].metric("Shares", f"{r.shares:,.4f}".rstrip("0").rstrip("."))
    m[1].metric("Capital required", money(r.capital_required, base))
    m[2].metric("Max planned loss", money(r.max_loss, base), f"{r.risk_pct_of_portfolio:.2f}% of portfolio",
                delta_color="off")
    m[3].metric("Potential profit", money(r.potential_profit, base) if r.potential_profit is not None else "—")
    m[4].metric("Risk/reward", f"{r.risk_reward:.2f}" if r.risk_reward else "—")
    m[5].metric("Allocation after", f"{r.allocation_after_pct:.1f}%")
    st.caption(f"Limited by: **{r.binding_constraint}**. Existing position {money(existing, base)}. "
               f"FX {ccy or base}→{base} {fx:.4f}. Research only: no order is placed.")
    for w in r.warnings:
        banner(w, "stale")
    return r


OPP_COLS = {
    "name": "Company", "ticker": "Ticker", "price": st.column_config.NumberColumn("Price", format="%.2f"),
    "currency": "Ccy", "strategy": "Strategy", "score": st.column_config.ProgressColumn("Score", min_value=0,
                                                                                      max_value=100, format="%.0f"),
    "label": "Label", "upside_%": st.column_config.NumberColumn("Exp. upside", format="%.1f%%"),
    "entry_range": "Entry range", "entry_status": "Price vs entry", "target": st.column_config.NumberColumn("Target", format="%.2f"),
    "stop": st.column_config.NumberColumn("Stop", format="%.2f"),
    "rr": st.column_config.NumberColumn("R/R", format="%.2f"), "confidence": "Confidence",
    "sector": "Sector", "region": "Region", "as_of": st.column_config.DatetimeColumn("Analysed", format="YYYY-MM-DD HH:mm"),
}


def entry_status(price, low, high) -> str:
    """Where the analysed price sat against the entry range, so a high score is not read as 'buy now'."""
    try:
        price, low, high = float(price), float(low), float(high)
    except (TypeError, ValueError):
        return "—"
    if any(x != x for x in (price, low, high)):
        return "—"
    if price > high * 1.001:
        return f"above by {price / high - 1:.0%}: wait"
    if price < low * 0.999:
        return "below range"
    return "in range"


def opportunities_frame(table: pd.DataFrame, strategy: str, include_held: bool = False,
                        min_label: tuple = ("STRONG BUY", "BUY")) -> pd.DataFrame:
    """Flatten the latest screen into one row per (ticker, strategy) idea, ranked."""
    if table is None or table.empty:
        return pd.DataFrame()
    pre = "lt" if strategy == "long_term" else "swing"
    if f"{pre}_score" not in table:
        return pd.DataFrame()
    df = table[table[f"{pre}_score"].notna()].copy()
    if not include_held and "held" in df:
        df = df[~df["held"].fillna(False).astype(bool)]
    if min_label:
        df = df[df[f"{pre}_label"].isin(min_label)]

    def col(c):
        return df[c] if c in df else pd.Series([None] * len(df), index=df.index)

    out = pd.DataFrame({
        "name": col("name"), "ticker": df["ticker"], "price": col("price"), "currency": col("currency"),
        "strategy": "Long-term" if pre == "lt" else "Swing", "score": df[f"{pre}_score"], "label": df[f"{pre}_label"],
        "upside_%": col(f"{pre}_upside").astype(float) * 100,
        "entry_range": [f"{lo:,.2f} – {hi:,.2f}" if lo == lo and hi == hi and lo is not None and hi is not None else "—"
                        for lo, hi in zip(col(f"{pre}_entry_low"), col(f"{pre}_entry_high"))],
        "entry_status": [entry_status(p, lo, hi) for p, lo, hi in
                         zip(col("price"), col(f"{pre}_entry_low"), col(f"{pre}_entry_high"))],
        "target": col(f"{pre}_target"), "stop": col(f"{pre}_stop"), "rr": col(f"{pre}_rr"),
        "confidence": col(f"{pre}_confidence"), "sector": col("sector"), "region": col("region"), "as_of": col("as_of"),
    })
    conf_rank = out["confidence"].map({"high": 2, "medium": 1, "low": 0}).fillna(0)
    out = out.assign(_c=conf_rank).sort_values(["score", "_c"], ascending=False).drop(columns="_c")
    return out.reset_index(drop=True)
