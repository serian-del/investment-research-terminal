"""The terminal's own verdict on a security, in plain words, built from the scores it already computes.

Pure: takes the flat row `screener.analysis_row` makes from a `StockAnalysis`. No model is asked; the AI
advisor <ASK> is a separate, optional second opinion.
"""
from __future__ import annotations

ORDER = ["STRONG BUY", "BUY", "HOLD", "REDUCE", "SELL"]


def _ok(v) -> bool:
    return v is not None and v == v


def verdict(row: dict, swing_expectation: str | None = None, is_fund: bool = False) -> dict:
    """{"stance", "headline", "lines": [...], "caveats": [...]} for one security."""
    lines: list[str] = []
    caveats: list[str] = []
    lt, sw = row.get("lt_label"), row.get("swing_label")
    price, cur = row.get("price"), row.get("currency") or ""
    if is_fund:
        lt = None  # a fund has no revenue or margins: the company score would only say "data missing"
    if lt:
        stance = lt
        lines.append(f"Long-term view: {lt}, score {row.get('lt_score') or 0:.0f} out of 100 "
                     f"({(row.get('lt_confidence') or 'unknown').lower()} confidence).")
    elif is_fund:
        stance = "FUND"
        lines.append("This is a fund, so there is no company score. Judge it by what it tracks, what it costs "
                     "and how much of it you already own through other funds (see the Fund tab).")
    else:
        stance = "NO VIEW"
        lines.append("Not enough fundamental data from the free sources to form a long-term view.")
    vl = str(row.get("valuation_label") or "").lower()
    val = next((k for k in ("undervalued", "overvalued", "fair") if vl.startswith(k)), None)
    fv, up = row.get("fair_value"), row.get("upside")
    if _ok(fv) and _ok(up) and _ok(price):
        word = {"undervalued": "below", "overvalued": "above", "fair": "close to"}.get(val, "against")
        low = " Low confidence: only one valuation method had the data it needs." if "low confidence" in vl else ""
        lines.append(f"Valuation: the price ({price:,.2f} {cur}) is {word} the model's fair value of {fv:,.2f} "
                     f"({up * 100:+.0f}% to fair value). A model estimate, not a fact.{low}")
    trend = row.get("trend")
    if trend:
        bits = [f"trend {str(trend).lower()}"]
        if row.get("above_sma200") is not None:
            bits.append("above its 200-day average" if row["above_sma200"] else "below its 200-day average")
        if _ok(row.get("rsi14")):
            r = row["rsi14"]
            bits.append(f"RSI {r:.0f}" + (" (overbought)" if r >= 70 else " (oversold)" if r <= 30 else ""))
        lines.append("Chart: " + ", ".join(bits) + ".")
    if sw:
        s = f"Short-term (swing) view: {sw}, score {row.get('swing_score') or 0:.0f} out of 100."
        if _ok(row.get("swing_entry_low")) and _ok(row.get("swing_stop")) and _ok(row.get("swing_target")):
            s += (f" Plan if taken: buy {row['swing_entry_low']:,.2f}-{row.get('swing_entry_high') or row['swing_entry_low']:,.2f}, "
                  f"stop {row['swing_stop']:,.2f}, target {row['swing_target']:,.2f}"
                  + (f" (reward {row['swing_rr']:.1f}x the risk)." if _ok(row.get("swing_rr")) else "."))
        lines.append(s)
        if swing_expectation:
            caveats.append(swing_expectation)
    if row.get("held"):
        lines.append("You already hold this.")
    if lt and str(row.get("lt_confidence") or "").lower() == "low":
        caveats.append("Low confidence: much of the data this score needs was missing from the free sources.")
    if row.get("price_stale"):
        caveats.append("The price used for this verdict is stale.")
    head = {"STRONG BUY": "Strong buy", "BUY": "Buy", "HOLD": "Hold / wait", "REDUCE": "Reduce", "SELL": "Sell",
            "FUND": "Fund: no score", "NO VIEW": "No view"}.get(stance, stance.title())
    if stance in ORDER and val:
        head += {"undervalued": " · looks cheap on the model", "fair": " · fairly priced on the model",
                 "overvalued": " · looks expensive on the model"}[val]
    return {"stance": stance, "headline": head, "lines": lines, "caveats": caveats}
