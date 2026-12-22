"""Statistical arbitrage: find pairs of securities whose prices move together over the long run
(cointegration) and flag when the gap between them is unusually wide.

Research only. A classic pairs trade sells the expensive leg short and buys the cheap one; Revolut ISAs can't
short, so in practice this is used to see which of two similar holdings is temporarily cheap, or to watch
relationships. Nothing here places orders.

Method (Engle-Granger, the textbook approach):
1. Regress log price of Y on log price of X over the formation window: log Y = a + b log X + spread.
2. Test the spread for a unit root with an augmented Dickey-Fuller test; compare the t-statistic with
   MacKinnon's (2010) critical values for a two-variable cointegration test with a constant.
3. Half-life of mean reversion from an AR(1) fit of the spread: how many days a gap typically takes to halve.
4. z-score: how many standard deviations today's spread is from its mean (rolling window).
5. Stability: the test is repeated on each half of the window. Testing many pairs finds some by chance, so a
   pair only counts as an opportunity if it passes on the whole window and both halves.
6. Back-test: hedge ratio estimated on the first two thirds, rules run on the last third (out of sample),
   with trading costs. Past behaviour can and does break down.
"""
from __future__ import annotations

import itertools
import math
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd

# Groups of economically linked securities in the same currency. Pairs are only formed inside a group.
DEFAULT_GROUPS: dict[str, list[str]] = {
    "Your S&P 500 / world trackers": ["CSP1.L", "FWRG.L", "HSPX.L", "SPXP.L", "VUAG.L", "VUSA.L", "VWRP.L"],
    "Semiconductors": ["NVDA", "AMD", "AVGO", "TSM", "MU", "QCOM", "INTC", "TXN", "AMAT", "LRCX", "KLAC"],
    "Mega-cap tech": ["AAPL", "MSFT", "GOOGL", "META", "AMZN"],
    "US banks": ["JPM", "BAC", "C", "WFC", "GS", "MS"],
    "Oil majors (US)": ["XOM", "CVX", "COP", "OXY"],
    "Payments": ["V", "MA", "AXP", "PYPL"],
    "Consumer staples": ["KO", "PEP", "PG", "CL"],
    "US retail": ["WMT", "COST", "TGT", "HD", "LOW"],
    "Pharma": ["JNJ", "PFE", "MRK", "ABBV", "LLY"],
    "US telecoms": ["VZ", "T", "TMUS"],
    "US index ETFs": ["SPY", "VOO", "IVV", "QQQ"],
    "Gold": ["GLD", "IAU", "GDX"],
    "UK banks": ["LLOY.L", "BARC.L", "HSBA.L", "NWG.L"],
    "UK oil & miners": ["SHEL.L", "BP.L", "RIO.L", "GLEN.L", "AAL.L"],
}

LOOKBACK_DAYS = 365 * 2
ENTRY_Z, EXIT_Z, STOP_Z = 2.0, 0.0, 3.5
COST_PER_LEG = 0.001  # 0.1% per leg per trade (spread + FX/fees), deliberately not zero


# --------------------------------------------------------------------------- statistics
def _ols(y: np.ndarray, X: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Coefficients, residuals and coefficient standard errors."""
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    dof = max(len(y) - X.shape[1], 1)
    s2 = resid @ resid / dof
    try:
        cov = s2 * np.linalg.inv(X.T @ X)
        se = np.sqrt(np.clip(np.diag(cov), 0, None))
    except np.linalg.LinAlgError:
        se = np.full(X.shape[1], np.nan)
    return beta, resid, se


def adf_tstat(x: np.ndarray, max_lag: int = 5) -> tuple[float, int]:
    """Augmented Dickey-Fuller t-statistic (constant, no trend); lag length chosen by AIC."""
    x = np.asarray(x, dtype=float)
    dx = np.diff(x)
    best = None
    max_lag = max(0, min(max_lag, len(x) // 10))
    n = len(dx) - max_lag  # same sample for every lag so AIC is comparable
    if n < 20:
        return float("nan"), 0
    for lag in range(max_lag + 1):
        y = dx[max_lag:]
        cols = [x[max_lag:-1], np.ones(n)]
        for i in range(1, lag + 1):
            cols.append(dx[max_lag - i:-i])
        X = np.column_stack(cols)
        beta, resid, se = _ols(y, X)
        rss = float(resid @ resid)
        aic = n * math.log(rss / n) + 2 * X.shape[1] if rss > 0 else -np.inf
        t = beta[0] / se[0] if se[0] > 0 else float("nan")
        if best is None or aic < best[0]:
            best = (aic, t, lag)
    return float(best[1]), int(best[2])


def coint_critical(nobs: int) -> dict[str, float]:
    """MacKinnon (2010) critical values: Engle-Granger, 2 variables, constant, no trend."""
    t = max(nobs, 20)
    return {"1%": -3.89644 - 10.9519 / t - 22.527 / t ** 2,
            "5%": -3.33613 - 6.1101 / t - 6.823 / t ** 2,
            "10%": -3.04445 - 4.2412 / t - 2.720 / t ** 2}


def coint_level(tstat: float, nobs: int) -> str | None:
    if tstat != tstat:
        return None
    crit = coint_critical(nobs)
    for lvl in ("1%", "5%", "10%"):
        if tstat < crit[lvl]:
            return lvl
    return None


def engle_granger(ly: np.ndarray, lx: np.ndarray) -> dict:
    X = np.column_stack([lx, np.ones(len(lx))])
    beta, resid, _ = _ols(ly, X)
    t, lag = adf_tstat(resid)
    return {"beta": float(beta[0]), "alpha": float(beta[1]), "t": t, "lag": lag, "resid": resid,
            "level": coint_level(t, len(ly))}


def half_life(spread: np.ndarray) -> float | None:
    s = np.asarray(spread, dtype=float)
    if len(s) < 20:
        return None
    ds, lag = np.diff(s), s[:-1]
    X = np.column_stack([lag, np.ones(len(lag))])
    beta, _, _ = _ols(ds, X)
    lam = beta[0]
    if lam >= 0:
        return None  # not mean-reverting
    return float(-math.log(2) / math.log(1 + lam)) if lam > -1 else 0.5


def rolling_z(spread: pd.Series, window: int) -> pd.Series:
    m = spread.rolling(window, min_periods=max(10, window // 2)).mean()
    sd = spread.rolling(window, min_periods=max(10, window // 2)).std()
    return (spread - m) / sd.replace(0, np.nan)


def z_window(hl: float | None) -> int:
    """Rolling window for the z-score: about three half-lives, between 20 and 120 trading days."""
    return int(min(max(round(3 * (hl or 20)), 20), 120))


# --------------------------------------------------------------------------- pair analysis
@dataclass
class PairResult:
    group: str
    y: str
    x: str
    nobs: int
    beta: float
    alpha: float
    tstat: float
    level: str | None
    stable: bool
    half_life: float | None
    corr: float
    z: float | None
    z_window: int
    spread_now: float
    signal: str
    note: str
    bt_trades: int = 0
    bt_win_rate: float | None = None
    bt_return_pct: float | None = None
    as_of: str = ""
    errors: list[str] = field(default_factory=list)

    @property
    def opportunity(self) -> bool:
        return (self.level in ("1%", "5%") and self.stable and self.half_life is not None
                and 1 <= self.half_life <= 60 and self.z is not None and abs(self.z) >= ENTRY_Z)

    def row(self) -> dict:
        d = asdict(self)
        d.pop("errors")
        d["opportunity"] = self.opportunity
        return d


def describe(y: str, x: str, z: float | None, beta: float) -> tuple[str, str]:
    """(signal, plain-English note)."""
    if z is None or z != z:
        return "—", "Not enough history for a z-score."
    if z >= STOP_Z or z <= -STOP_Z:
        return "BROKEN?", (f"The gap is {abs(z):.1f} standard deviations wide: beyond the usual stop. The relationship "
                           "may have broken (news, earnings, index change). Check before reading anything into it.")
    if z >= ENTRY_Z:
        return f"{y} RICH", (f"{y} is expensive relative to {x} ({z:+.1f} sd). A pairs trader would sell {y} and buy "
                              f"{beta:.2f}x as much {x}, expecting the gap to close.")
    if z <= -ENTRY_Z:
        return f"{y} CHEAP", (f"{y} is cheap relative to {x} ({z:+.1f} sd). A pairs trader would buy {y} and sell "
                               f"{beta:.2f}x as much {x}, expecting the gap to close.")
    if abs(z) >= 1.5:
        return "WATCH", f"The gap is widening ({z:+.1f} sd); a signal usually needs 2 sd."
    return "—", f"The gap is normal ({z:+.1f} sd)."


def backtest(ly: pd.Series, lx: pd.Series, formation_share: float = 2 / 3) -> dict:
    """Out-of-sample test: estimate on the first part, trade the rules on the rest.

    Position: when z >= +2 short the spread (sell Y, buy b*X); when z <= -2 long it. Exit when z crosses 0,
    stop at |z| >= 3.5, or after 3 half-lives. Returns are on gross exposure (1 + |b|), after costs."""
    n = len(ly)
    cut = int(n * formation_share)
    if cut < 120 or n - cut < 40:
        return {"trades": [], "n": 0, "win_rate": None, "total_pct": None}
    eg = engle_granger(ly.values[:cut], lx.values[:cut])
    b, a = eg["beta"], eg["alpha"]
    spread = ly - (a + b * lx)
    hl = half_life(spread.values[:cut]) or 20
    w = z_window(hl)
    z = rolling_z(spread, w)
    ry, rx = ly.diff(), lx.diff()  # log returns
    pos, entry_i, trades, cur = 0, None, [], 0.0
    dates = ly.index
    for i in range(cut, n):
        zi = z.iloc[i]
        if pos != 0:
            # P&L of yesterday's position over today: long spread = +Y - b*X
            cur += pos * (ry.iloc[i] - b * rx.iloc[i]) / (1 + abs(b))
            held = i - entry_i
            if (pos == 1 and zi >= EXIT_Z) or (pos == -1 and zi <= EXIT_Z) or abs(zi) >= STOP_Z or held >= 3 * hl:
                cur -= 2 * COST_PER_LEG  # closing both legs
                why = "stop" if abs(zi) >= STOP_Z else ("time" if held >= 3 * hl else "converged")
                trades.append({"opened": dates[entry_i].date(), "closed": dates[i].date(),
                               "side": "long spread" if pos == 1 else "short spread", "days": held,
                               "return %": cur * 100, "exit": why})
                pos, cur = 0, 0.0
            continue
        if zi == zi and zi >= ENTRY_Z and zi < STOP_Z:
            pos, entry_i, cur = -1, i, -2 * COST_PER_LEG
        elif zi == zi and zi <= -ENTRY_Z and zi > -STOP_Z:
            pos, entry_i, cur = 1, i, -2 * COST_PER_LEG
    if pos != 0:
        trades.append({"opened": dates[entry_i].date(), "closed": None,
                       "side": "long spread" if pos == 1 else "short spread", "days": n - 1 - entry_i,
                       "return %": cur * 100, "exit": "open"})
    closed = [t for t in trades if t["closed"] is not None]
    total = float(np.prod([1 + t["return %"] / 100 for t in closed]) - 1) * 100 if closed else None
    return {"trades": trades, "n": len(closed), "win_rate": (sum(t["return %"] > 0 for t in closed) / len(closed) * 100
                                                            if closed else None),
            "total_pct": total, "test_from": dates[cut].date()}


def analyse_pair(py: pd.Series, px: pd.Series, y: str, x: str, group: str = "Custom") -> PairResult:
    """Both price series indexed by date (same currency)."""
    df = pd.concat([py.rename("y"), px.rename("x")], axis=1).dropna()
    df = df[(df["y"] > 0) & (df["x"] > 0)]
    if len(df) < 120:
        return PairResult(group, y, x, len(df), float("nan"), float("nan"), float("nan"), None, False, None,
                          float("nan"), None, 20, float("nan"), "—", "Not enough shared price history (need ~6 months).",
                          errors=["short history"])
    ly, lx = np.log(df["y"]), np.log(df["x"])
    eg = engle_granger(ly.values, lx.values)
    half = len(df) // 2
    halves = [engle_granger(ly.values[:half], lx.values[:half]), engle_granger(ly.values[half:], lx.values[half:])]
    stable = all(h["level"] is not None for h in halves) and all(h["beta"] > 0 for h in halves)
    spread = pd.Series(eg["resid"], index=df.index)
    hl = half_life(spread.values)
    w = z_window(hl)
    z_series = rolling_z(spread, w)
    z = float(z_series.iloc[-1]) if z_series.iloc[-1] == z_series.iloc[-1] else None
    corr = float(np.corrcoef(ly.diff().dropna(), lx.diff().dropna())[0, 1])
    signal, note = describe(y, x, z, eg["beta"])
    if eg["level"] is None:
        signal, note = "NO LINK", ("These two haven't moved together reliably over two years (not cointegrated), "
                                   "so a wide gap here says little about it closing.")
    elif not stable:
        note += " Caution: the link didn't hold on both halves of the period."
    if eg["beta"] <= 0:
        signal, note = "—", "Negative hedge ratio: these move in opposite directions, so not a pair."
    bt = backtest(ly, lx)
    return PairResult(group, y, x, len(df), eg["beta"], eg["alpha"], eg["t"], eg["level"], stable, hl, corr, z, w,
                      float(spread.iloc[-1]), signal, note, bt["n"], bt["win_rate"], bt["total_pct"],
                      df.index[-1].strftime("%Y-%m-%d"))


def pair_detail(py: pd.Series, px: pd.Series, y: str, x: str) -> dict:
    """Series for charts: normalised prices, spread, rolling z, and the back-test trades."""
    df = pd.concat([py.rename("y"), px.rename("x")], axis=1).dropna()
    df = df[(df["y"] > 0) & (df["x"] > 0)]
    ly, lx = np.log(df["y"]), np.log(df["x"])
    eg = engle_granger(ly.values, lx.values)
    spread = pd.Series(eg["resid"], index=df.index)
    w = z_window(half_life(spread.values))
    return {"prices": pd.DataFrame({y: df["y"] / df["y"].iloc[0] * 100, x: df["x"] / df["x"].iloc[0] * 100}),
            "spread": spread, "z": rolling_z(spread, w), "window": w, "backtest": backtest(ly, lx)}


# --------------------------------------------------------------------------- scanning
def groups(s=None) -> dict[str, list[str]]:
    from invterm.db.session import get_setting

    g = get_setting(s, "arb_groups", None) if s is not None else None
    return dict(g or DEFAULT_GROUPS)


def closes(ds, ticker: str, days: int = LOOKBACK_DAYS) -> pd.Series:
    df, _, _ = ds.get_history(ticker, start=date.today() - timedelta(days=days))
    if df is None or not len(df):
        return pd.Series(dtype=float)
    col = "adj_close" if "adj_close" in df and df["adj_close"].notna().sum() > len(df) * 0.9 else "close"
    sr = df[col].astype(float)
    sr.index = pd.to_datetime(sr.index).normalize()
    return sr[~sr.index.duplicated(keep="last")]


def best_direction(py: pd.Series, px: pd.Series, a: str, b: str, group: str) -> PairResult:
    """Engle-Granger depends on which leg is Y: test both ways and keep the stronger result."""
    r1 = analyse_pair(py, px, a, b, group)
    r2 = analyse_pair(px, py, b, a, group)
    key = lambda r: r.tstat if r.tstat == r.tstat else 0  # noqa: E731 - more negative is stronger
    return r1 if key(r1) <= key(r2) else r2


def scan(s, ds, only_groups: list[str] | None = None, progress=None) -> dict:
    """Test every pair inside each group. Stores the results (setting `arb_scan`) and returns them."""
    g = groups(s)
    if only_groups:
        g = {k: v for k, v in g.items() if k in only_groups}
    prices, errors = {}, []
    tickers = sorted({t for v in g.values() for t in v})
    for i, t in enumerate(tickers):
        try:
            sr = closes(ds, t)
        except Exception as exc:  # noqa: BLE001 - one bad ticker must not stop the scan
            sr = pd.Series(dtype=float)
            errors.append(f"{t}: {type(exc).__name__}")
        if len(sr):
            prices[t] = sr
        else:
            errors.append(f"{t}: no price history")
        if progress:
            progress((i + 1) / len(tickers) * 0.6, f"Prices: {t}")
    results = []
    pairs = [(grp, a, b) for grp, members in g.items() for a, b in itertools.combinations(members, 2)
             if a in prices and b in prices]
    for i, (grp, a, b) in enumerate(pairs):
        results.append(best_direction(prices[a], prices[b], a, b, grp))
        if progress:
            progress(0.6 + (i + 1) / max(len(pairs), 1) * 0.4, f"Testing {a} / {b}")
    rows = [r.row() for r in results]
    out = {"scanned_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "pairs": rows,
           "tested": len(rows), "errors": errors[:40]}
    from invterm.db.session import set_setting

    set_setting(s, "arb_scan", out)
    s.flush()
    return out


def last_scan(s) -> dict | None:
    from invterm.db.session import get_setting

    return get_setting(s, "arb_scan", None)


def scan_frame(scan_result: dict | None) -> pd.DataFrame:
    if not scan_result or not scan_result.get("pairs"):
        return pd.DataFrame()
    df = pd.DataFrame(scan_result["pairs"])
    df["strength"] = df["level"].fillna("none")
    df["abs_z"] = df["z"].abs()
    return df.sort_values(["opportunity", "abs_z"], ascending=[False, False])


def alert_new_opportunities(s, scan_result: dict) -> int:
    """One info alert per pair per day when it becomes an opportunity."""
    from sqlalchemy import select

    from invterm.db import models as m

    n = 0
    today = date.today().isoformat()
    for r in scan_result.get("pairs", []):
        if not r.get("opportunity"):
            continue
        key = f"arb:{r['y']}:{r['x']}:{today}"
        if s.scalars(select(m.AlertEvent).where(m.AlertEvent.dedupe_key == key)).first():
            continue
        s.add(m.AlertEvent(ticker=r["y"], kind="pairs", severity="info", dedupe_key=key,
                           message=f"Pairs: {r['signal']} vs {r['x']} (z {r['z']:+.1f}, half-life "
                                   f"{r['half_life']:.0f} days, {r['group']}). Research only."))
        n += 1
    return n
