"""Technical indicators and signal detection on OHLCV bars.

All functions are causal: a value at bar t uses only bars <= t, so the same code
is safe to use inside the backtester without look-ahead.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd


# ----------------------------------------------------------------------------- indicators
def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def _wilder_smooth(x: np.ndarray, n: int) -> np.ndarray:
    """Wilder's smoothing: seed with the simple mean of the first n values, then
    avg_t = (avg_{t-1} * (n-1) + x_t) / n. Causal."""
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    out[n - 1] = np.mean(x[:n])
    for i in range(n, len(x)):
        out[i] = (out[i - 1] * (n - 1) + x[i]) / n
    return out


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    """Wilder's RSI (matches the 1978 reference calculation)."""
    d = close.diff().to_numpy()[1:]
    up, dn = np.clip(d, 0, None), np.clip(-d, 0, None)
    au, ad = _wilder_smooth(up, n), _wilder_smooth(dn, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        r = 100 - 100 / (1 + au / ad)
    r = np.where((ad == 0) & (au > 0), 100.0, r)
    r = np.where((ad == 0) & (au == 0), 50.0, r)
    return pd.Series(np.concatenate([[np.nan], r]), index=close.index)


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(close, fast) - ema(close, slow)
    sig = line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    return pd.DataFrame({"macd": line, "signal": sig, "hist": line - sig})


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    mid = sma(close, n)
    sd = close.rolling(n, min_periods=n).std(ddof=0)
    up, lo = mid + k * sd, mid - k * sd
    return pd.DataFrame({"mid": mid, "upper": up, "lower": lo, "pct_b": (close - lo) / (up - lo),
                         "width": (up - lo) / mid})


def true_range(df: pd.DataFrame) -> pd.Series:
    pc = df["close"].shift()
    return pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return true_range(df).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def adx(df: pd.DataFrame, n: int = 14) -> pd.Series:
    up = df["high"].diff()
    dn = -df["low"].diff()
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = true_range(df).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    pdi = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1 / n, adjust=False, min_periods=n).mean() / tr
    mdi = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1 / n, adjust=False, min_periods=n).mean() / tr
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi)
    return dx.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def rolling_vwap(df: pd.DataFrame, n: int = 20) -> pd.Series:
    """Volume-weighted typical price over n bars (daily-bar proxy for VWAP; true
    intraday VWAP needs intraday bars)."""
    tp = (df["high"] + df["low"] + df["close"]) / 3
    v = df["volume"].fillna(0)
    return (tp * v).rolling(n, min_periods=n).sum() / v.rolling(n, min_periods=n).sum()


def anchored_vwap(df: pd.DataFrame, anchor_idx) -> pd.Series:
    sub = df.loc[anchor_idx:]
    tp = (sub["high"] + sub["low"] + sub["close"]) / 3
    return (tp * sub["volume"]).cumsum() / sub["volume"].cumsum()


def obv(df: pd.DataFrame) -> pd.Series:
    sign = np.sign(df["close"].diff()).fillna(0)
    return (sign * df["volume"].fillna(0)).cumsum()


def fibonacci_levels(df: pd.DataFrame, lookback: int = 126) -> dict:
    w = df.tail(lookback)
    hi_i, lo_i = w["high"].idxmax(), w["low"].idxmin()
    hi, lo = float(w["high"].max()), float(w["low"].min())
    up_move = lo_i < hi_i  # swing low came first: retracements measured down from the high
    rng = hi - lo
    ratios = [0.236, 0.382, 0.5, 0.618, 0.786]
    levels = {f"{r:.3f}": (hi - r * rng) if up_move else (lo + r * rng) for r in ratios}
    return {"swing_high": hi, "swing_low": lo, "direction": "up" if up_move else "down", "levels": levels}


def pivots(df: pd.DataFrame, left: int = 5, right: int = 5) -> tuple[pd.Series, pd.Series]:
    """Confirmed swing highs/lows (needs `right` bars after the pivot, so recent
    pivots appear with a delay, as they would in real time)."""
    h, l_ = df["high"], df["low"]
    win = left + right + 1
    is_hi = h == h.rolling(win, center=True, min_periods=win).max()
    is_lo = l_ == l_.rolling(win, center=True, min_periods=win).min()
    return h[is_hi], l_[is_lo]


def support_resistance(df: pd.DataFrame, lookback: int = 252, tolerance: float = 0.02, max_levels: int = 4) -> dict:
    w = df.tail(lookback)
    if len(w) < 30:
        return {"support": [], "resistance": []}
    ph, pl = pivots(w)
    pts = sorted([float(x) for x in pd.concat([ph, pl]).values])
    clusters: list[list[float]] = []
    for p in pts:
        if clusters and abs(p - np.mean(clusters[-1])) / np.mean(clusters[-1]) <= tolerance:
            clusters[-1].append(p)
        else:
            clusters.append([p])
    levels = [(float(np.mean(c)), len(c)) for c in clusters]
    price = float(w["close"].iloc[-1])
    sup = sorted([lv for lv in levels if lv[0] < price], key=lambda x: (-x[0]))[:max_levels]
    res = sorted([lv for lv in levels if lv[0] > price], key=lambda x: x[0])[:max_levels]
    return {"support": [{"level": a, "touches": b} for a, b in sup],
            "resistance": [{"level": a, "touches": b} for a, b in res]}


# ----------------------------------------------------------------------------- candlesticks
def candlestick_patterns(df: pd.DataFrame) -> list[str]:
    if len(df) < 3:
        return []
    o, h, l_, c = (df[k].iloc[-3:].to_numpy() for k in ("open", "high", "low", "close"))
    out = []
    body = abs(c[-1] - o[-1])
    rng = h[-1] - l_[-1] or 1e-9
    upper = h[-1] - max(c[-1], o[-1])
    lower = min(c[-1], o[-1]) - l_[-1]
    if body / rng < 0.1:
        out.append("doji")
    if lower > 2 * body and upper < body and body / rng > 0.1:
        out.append("hammer" if c[-2] < o[-2] else "hanging_man")
    if upper > 2 * body and lower < body and body / rng > 0.1:
        out.append("shooting_star" if c[-2] > o[-2] else "inverted_hammer")
    if c[-2] < o[-2] and c[-1] > o[-1] and c[-1] >= o[-2] and o[-1] <= c[-2]:
        out.append("bullish_engulfing")
    if c[-2] > o[-2] and c[-1] < o[-1] and c[-1] <= o[-2] and o[-1] >= c[-2]:
        out.append("bearish_engulfing")
    b0 = abs(c[0] - o[0])
    if c[0] < o[0] and abs(c[1] - o[1]) < 0.3 * b0 and c[2] > o[2] and c[2] > (o[0] + c[0]) / 2:
        out.append("morning_star")
    if c[0] > o[0] and abs(c[1] - o[1]) < 0.3 * b0 and c[2] < o[2] and c[2] < (o[0] + c[0]) / 2:
        out.append("evening_star")
    return out


# ----------------------------------------------------------------------------- snapshot
@dataclass
class TechnicalSnapshot:
    ticker: str
    last_date: date | None
    bars: int
    price: float | None
    values: dict = field(default_factory=dict)
    signals: dict = field(default_factory=dict)
    levels: dict = field(default_factory=dict)
    patterns: list[str] = field(default_factory=list)
    trend: str = "unknown"
    limitations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["last_date"] = self.last_date.isoformat() if self.last_date else None
        return d


def _last(s: pd.Series):
    if s is None or len(s) == 0:
        return None
    v = s.iloc[-1]
    return None if pd.isna(v) else float(v)


def _ret(close: pd.Series, n: int):
    if len(close) <= n:
        return None
    return float(close.iloc[-1] / close.iloc[-1 - n] - 1)


def analyse(ticker: str, df: pd.DataFrame, benchmark: pd.Series | None = None,
            stale: bool = False) -> TechnicalSnapshot:
    """Compute indicators and classify the setup from daily bars."""
    df = df.dropna(subset=["close"]).copy()
    for c in ("open", "high", "low"):
        df[c] = df[c].fillna(df["close"])
    snap = TechnicalSnapshot(ticker, df.index[-1].date() if len(df) else None, len(df),
                             float(df["close"].iloc[-1]) if len(df) else None)
    if len(df) < 60:
        snap.limitations.append(f"only {len(df)} daily bars; technical analysis unreliable")
        return snap
    if stale:
        snap.limitations.append("price data is stale; signals may be out of date")
    if df["volume"].isna().all() or (df["volume"].fillna(0) == 0).all():
        snap.limitations.append("no volume data; volume-based signals unavailable")
    close = df["close"]
    v = snap.values
    v["sma20"], v["sma50"], v["sma200"] = _last(sma(close, 20)), _last(sma(close, 50)), _last(sma(close, 200))
    v["ema21"] = _last(ema(close, 21))
    r = rsi(close)
    v["rsi14"] = _last(r)
    m = macd(close)
    v["macd"], v["macd_signal"], v["macd_hist"] = _last(m["macd"]), _last(m["signal"]), _last(m["hist"])
    v["macd_hist_prev"] = float(m["hist"].iloc[-2]) if len(m) > 1 and not pd.isna(m["hist"].iloc[-2]) else None
    bb = bollinger(close)
    v["bb_upper"], v["bb_lower"], v["bb_pct_b"], v["bb_width"] = (_last(bb["upper"]), _last(bb["lower"]),
                                                                    _last(bb["pct_b"]), _last(bb["width"]))
    bw = bb["width"].dropna().tail(126)
    v["bb_width_pctile"] = float((bw < bw.iloc[-1]).mean()) if len(bw) > 20 else None
    a = atr(df)
    v["atr14"] = _last(a)
    v["atr_pct"] = v["atr14"] / snap.price if v["atr14"] else None
    v["adx14"] = _last(adx(df))
    v["vwap20"] = _last(rolling_vwap(df))
    vol = df["volume"].fillna(0)
    avg20 = vol.rolling(20, min_periods=20).mean()
    v["avg_volume20"] = _last(avg20)
    v["volume_ratio"] = float(vol.iloc[-1] / avg20.iloc[-2]) if len(avg20) > 1 and avg20.iloc[-2] else None
    v["avg_daily_value20"] = float((close * vol).tail(20).mean())
    ups = df.tail(20)
    upvol = ups.loc[ups["close"] > ups["close"].shift(), "volume"].sum()
    dnvol = ups.loc[ups["close"] < ups["close"].shift(), "volume"].sum()
    v["up_down_volume"] = float(upvol / dnvol) if dnvol else None
    ob = obv(df)
    v["obv_slope20"] = float((ob.iloc[-1] - ob.iloc[-21]) / (avg20.iloc[-1] * 20)) if len(ob) > 21 and avg20.iloc[-1] else None
    for n, k in ((21, "ret_1m"), (63, "ret_3m"), (126, "ret_6m"), (252, "ret_12m")):
        v[k] = _ret(close, n)
    v["high_52w"] = float(df["high"].tail(252).max())
    v["low_52w"] = float(df["low"].tail(252).min())
    v["pct_from_52w_high"] = snap.price / v["high_52w"] - 1
    v["sma50_slope"] = (float(sma(close, 50).iloc[-1] / sma(close, 50).iloc[-11] - 1)
                        if len(close) > 61 else None)
    v["sma200_slope"] = (float(sma(close, 200).iloc[-1] / sma(close, 200).iloc[-21] - 1)
                         if len(close) > 221 else None)
    if len(close) < 200:
        snap.limitations.append("fewer than 200 bars: 200-day average unavailable")

    # relative strength
    if benchmark is not None and len(benchmark.dropna()) > 63:
        b = benchmark.reindex(close.index).ffill()
        rs_line = close / b
        for n, k in ((63, "rs_3m"), (126, "rs_6m")):
            if len(rs_line.dropna()) > n:
                v[k] = float(rs_line.iloc[-1] / rs_line.iloc[-1 - n] - 1)
        v["rs_at_high"] = bool(rs_line.iloc[-1] >= rs_line.tail(126).max() * 0.995)
    else:
        snap.limitations.append("no benchmark series: relative strength unavailable")

    # levels
    snap.levels = support_resistance(df)
    snap.levels["fibonacci"] = fibonacci_levels(df)
    snap.patterns = candlestick_patterns(df)

    # signals
    sg = snap.signals
    p, s50, s200 = snap.price, v["sma50"], v["sma200"]
    if s50 and s200:
        if p > s50 > s200 and (v["sma50_slope"] or 0) > 0:
            snap.trend = "uptrend"
        elif p < s50 < s200 and (v["sma50_slope"] or 0) < 0:
            snap.trend = "downtrend"
        else:
            snap.trend = "sideways"
    elif s50:
        snap.trend = "uptrend" if p > s50 and (v["sma50_slope"] or 0) > 0 else "sideways"
    sg["golden_cross_recent"] = _cross_recent(sma(close, 50), sma(close, 200), 20, up=True)
    sg["death_cross_recent"] = _cross_recent(sma(close, 50), sma(close, 200), 20, up=False)
    hi55 = df["high"].shift(1).rolling(55, min_periods=55).max()
    lo55 = df["low"].shift(1).rolling(55, min_periods=55).min()
    sg["breakout"] = bool(p > (_last(hi55) or np.inf))
    sg["breakout_volume_confirmed"] = bool(sg["breakout"] and (v["volume_ratio"] or 0) >= 1.5)
    sg["breakdown"] = bool(p < (_last(lo55) or -np.inf))
    sup = snap.levels["support"]
    sg["near_support"] = bool(sup and (p - sup[0]["level"]) / p < 0.03)
    sg["breakdown_risk"] = bool(sg["breakdown"] or (s200 and p < s200 and snap.trend != "uptrend")
                                or (sup and p < sup[0]["level"] * 1.01 and (v["macd_hist"] or 0) < 0))
    sg["consolidation"] = bool(v["bb_width_pctile"] is not None and v["bb_width_pctile"] < 0.2
                               and (v["adx14"] or 30) < 20)
    rsi_now = v["rsi14"] if v["rsi14"] is not None else 50.0
    sg["oversold"] = bool(rsi_now < 30)
    sg["overbought"] = bool(rsi_now > 70)
    sg["pullback_in_uptrend"] = bool(snap.trend == "uptrend" and s50 and abs(p / s50 - 1) < 0.03
                                     and 40 <= rsi_now <= 55)
    sg["unusual_volume"] = bool((v["volume_ratio"] or 0) >= 2.0)
    sg["volume_confirmation"] = bool((v["up_down_volume"] or 0) > 1.2 and (v["obv_slope20"] or 0) > 0)
    sg["macd_bullish_cross"] = bool(v["macd_hist"] is not None and v["macd_hist_prev"] is not None
                                    and v["macd_hist"] > 0 >= v["macd_hist_prev"])
    div = momentum_divergence(close, r)
    sg["bearish_divergence"], sg["bullish_divergence"] = div
    return snap


def _cross_recent(a: pd.Series, b: pd.Series, within: int, up: bool) -> bool:
    d = (a - b).dropna().tail(within + 1)
    if len(d) < 2:
        return False
    s = np.sign(d.to_numpy())
    return bool(((s[1:] > 0) & (s[:-1] <= 0)).any()) if up else bool(((s[1:] < 0) & (s[:-1] >= 0)).any())


def momentum_divergence(close: pd.Series, r: pd.Series, lookback: int = 60) -> tuple[bool, bool]:
    """Bearish: price makes a higher high while RSI makes a lower high (and vice versa)."""
    c, rr = close.tail(lookback), r.tail(lookback)
    if len(c) < lookback or rr.isna().any():
        return False, False
    half = lookback // 2
    a, b = c.iloc[:half], c.iloc[half:]
    bear = b.max() > a.max() and rr.loc[b.idxmax()] < rr.loc[a.idxmax()] - 3
    bull = b.min() < a.min() and rr.loc[b.idxmin()] > rr.loc[a.idxmin()] + 3
    return bool(bear), bool(bull)


def multi_timeframe(ticker: str, daily: pd.DataFrame, benchmark: pd.Series | None = None) -> dict:
    from invterm.providers.service import resample_bars

    out = {"daily": analyse(ticker, daily, benchmark)}
    wk = resample_bars(daily, "W-FRI")
    mo = resample_bars(daily, "ME")
    out["weekly"] = analyse(ticker, wk)
    out["monthly"] = analyse(ticker, mo)
    for k in ("weekly", "monthly"):
        out[k].limitations = [x for x in out[k].limitations if "benchmark" not in x]
    return out
