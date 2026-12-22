"""NRG: energy futures curves and the weather that drives heating demand.

    Futures curves   NYMEX contracts month by month, from Yahoo (delayed about 10 minutes, unofficial)
    Weather          Open-Meteo forecast (free, no key): daily mean temperature for the big demand centres,
                     turned into heating degree days (how far below 18°C each day is; more = more gas burned)
"""
from __future__ import annotations

from datetime import date

import pandas as pd

from invterm.terminal.security import _offline, _safe, ttl_cache
from invterm.terminal.world import _get_json, contract_months

# name -> (Yahoo root, exchange suffix, unit, front-month symbol)
CURVES = {"WTI crude": ("CL", "NYM", "$/bbl", "CL=F"), "Brent crude": ("BZ", "NYM", "$/bbl", "BZ=F"),
          "US natural gas": ("NG", "NYM", "$/MMBtu", "NG=F"), "Gasoline": ("RB", "NYM", "$/gal", "RB=F"),
          "Heating oil": ("HO", "NYM", "$/gal", "HO=F")}
SPOT = {**{k: v[3] for k, v in CURVES.items()}, "Dutch gas (TTF)": "TTF=F"}


def curve_frame(prices: dict[str, float], months: list[tuple[date, str]]) -> pd.DataFrame:
    """Contract prices -> a curve with each month's gap to the first."""
    rows = [{"month": first, "label": first.strftime("%b %y"), "contract": code, "price": float(prices[code])}
            for first, code in months if prices.get(code) == prices.get(code) and prices.get(code)]
    df = pd.DataFrame(rows)
    if len(df):
        df["vs_front_pct"] = (df["price"] / df["price"].iloc[0] - 1) * 100
    return df


def curve_shape(df: pd.DataFrame) -> tuple[str, str]:
    """(shape, what it means) for a futures curve."""
    if df is None or len(df) < 3:
        return "", ""
    gap = float(df["vs_front_pct"].iloc[-1])
    far = df["label"].iloc[-1]
    if gap <= -2:
        return "Backwardation", (f"Later months are cheaper ({gap:+.1f}% by {far}). Buyers are paying up for supply "
                                 "now, which usually means the market is tight.")
    if gap >= 2:
        return "Contango", (f"Later months cost more ({gap:+.1f}% by {far}). There is plenty of supply today, and "
                            "holding a fund that rolls futures loses a little each month.")
    return "Flat", f"Later months are priced close to today's ({gap:+.1f}% by {far})."


@ttl_cache(600)
def futures_curve(name: str, n: int = 13) -> pd.DataFrame:
    if _offline() or name not in CURVES:
        return pd.DataFrame()
    import yfinance as yf

    root, exch, _, _ = CURVES[name]
    months = contract_months(date.today(), n + 2, start_offset=1)  # the current month's contract has expired
    syms = {f"{root}{code}.{exch}": code for _, code in months}
    raw = _safe(lambda: yf.download(list(syms), period="5d", progress=False, auto_adjust=False)["Close"])
    if raw is None or not len(raw):
        return pd.DataFrame()
    last = raw.ffill().iloc[-1]
    df = curve_frame({syms[s]: float(v) for s, v in last.items() if s in syms and v == v}, months).head(n)
    df.attrs["as_of"] = raw.index[-1].date()
    return df


# --------------------------------------------------------------------------- weather
CITIES = [("London", 51.51, -0.13, "UK and European gas"), ("Frankfurt", 50.11, 8.68, "European gas"),
          ("New York", 40.71, -74.01, "US heating oil and gas"), ("Chicago", 41.88, -87.63, "US natural gas"),
          ("Houston", 29.76, -95.37, "US Gulf refining"), ("Tokyo", 35.68, 139.69, "Asian LNG"),
          ("Beijing", 39.90, 116.40, "Asian LNG and coal")]
HDD_BASE_C = 18.0


def heating_degree_days(temps: list[float]) -> float:
    return float(sum(max(0.0, HDD_BASE_C - t) for t in temps if t is not None and t == t))


def weather_table(payload, cities=CITIES) -> pd.DataFrame:
    """Open-Meteo multi-location answer -> one row per city: the week ahead against the week after."""
    items = payload if isinstance(payload, list) else [payload] if isinstance(payload, dict) else []
    rows = []
    for (name, _, _, matters), it in zip(cities, items):
        temps = ((it or {}).get("daily") or {}).get("temperature_2m_mean") or []
        temps = [t for t in temps if t is not None]
        if len(temps) < 7:
            continue
        w1, w2 = temps[:7], temps[7:14]
        row = {"city": name, "matters_for": matters, "next_7d_c": sum(w1) / len(w1),
               "hdd_next_7d": heating_degree_days(w1)}
        if len(w2) >= 5:
            row["following_7d_c"] = sum(w2) / len(w2)
            row["hdd_following_7d"] = heating_degree_days(w2) * 7 / len(w2)
            row["trend"] = "colder" if row["following_7d_c"] < row["next_7d_c"] - 1 else \
                "warmer" if row["following_7d_c"] > row["next_7d_c"] + 1 else "steady"
        rows.append(row)
    return pd.DataFrame(rows)


def city_days(payload, city: str, cities=CITIES) -> pd.DataFrame:
    """One city's daily outlook from the same answer: date, mean temperature, heating degree days."""
    items = payload if isinstance(payload, list) else [payload] if isinstance(payload, dict) else []
    for (name, _, _, _), it in zip(cities, items):
        if name != city:
            continue
        daily = (it or {}).get("daily") or {}
        rows = [{"date": pd.Timestamp(d), "temp_c": float(t), "hdd": max(0.0, HDD_BASE_C - float(t))}
                for d, t in zip(daily.get("time") or [], daily.get("temperature_2m_mean") or []) if t is not None]
        return pd.DataFrame(rows)
    return pd.DataFrame()


@ttl_cache(3 * 3600)
def _weather_raw():
    if _offline():
        return None
    return _safe(lambda: _get_json("https://api.open-meteo.com/v1/forecast",
                                   {"latitude": ",".join(str(c[1]) for c in CITIES),
                                    "longitude": ",".join(str(c[2]) for c in CITIES),
                                    "daily": "temperature_2m_mean", "forecast_days": 14, "timezone": "UTC"}))


def weather() -> pd.DataFrame:
    return weather_table(_weather_raw())


def weather_city(city: str) -> pd.DataFrame:
    return city_days(_weather_raw(), city)
