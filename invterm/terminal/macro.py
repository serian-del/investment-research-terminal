"""Macro board from official, free sources (no keys): FRED (St. Louis Fed), Bank of England, ONS.

Each observation is stored with its source. When a source fails, the last stored value is shown with its
date, so nothing old is ever passed off as new.
"""
from __future__ import annotations

import io
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Callable

import pandas as pd
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from invterm.config import get_settings
from invterm.db import models as m

# FRED stalls on browser-like or unknown User-Agents but answers the standard client one; the Bank of
# England rejects the standard client one. Each source gets what it accepts.
BROWSER_UA = {"User-Agent": "Mozilla/5.0 (personal research terminal)"}


@dataclass(frozen=True)
class Series:
    key: str
    label: str
    region: str
    source: str        # fred | boe | ons
    code: str          # FRED id, BoE series code, or ONS "timeseries/dataset" path
    unit: str = "%"
    transform: str = ""  # "yoy" = percent change on 12 months earlier
    why: str = ""


SERIES: list[Series] = [
    Series("us_fed_funds", "Fed funds rate", "US", "fred", "DFF", why="Price of money in the US; drives the dollar and what shares are worth"),
    Series("us_2y", "US 2Y Treasury", "US", "fred", "DGS2", why="Where markets think Fed rates go"),
    Series("us_10y", "US 10Y Treasury", "US", "fred", "DGS10", why="Discount rate for shares: a higher yield weighs most on fast-growing companies"),
    Series("us_curve", "US 10Y minus 2Y", "US", "fred", "T10Y2Y", unit="pp", why="Below zero has preceded recessions"),
    Series("us_cpi", "US CPI inflation", "US", "fred", "CPIAUCSL", transform="yoy", why="Fed target is 2%"),
    Series("us_unemp", "US unemployment", "US", "fred", "UNRATE"),
    Series("us_hy", "US high-yield spread", "US", "fred", "BAMLH0A0HYM2", unit="pp", why="Credit stress gauge; spikes in sell-offs"),
    Series("uk_bank_rate", "BoE Bank Rate", "UK", "boe", "IUDBEDR", why="UK base rate; drives cash and gilt yields"),
    Series("uk_10y", "UK 10Y gilt (zero-coupon)", "UK", "boe", "IUDMNZC"),
    Series("uk_sonia", "SONIA", "UK", "fred", "IUDSOIA"),
    Series("uk_cpi", "UK CPI inflation", "UK", "ons", "economy/inflationandpriceindices/timeseries/d7g7/mm23",
           why="BoE target is 2%"),
    Series("uk_unemp", "UK unemployment", "UK", "ons", "employmentandlabourmarket/peoplenotinwork/unemployment/timeseries/mgsx/lms"),
    Series("ez_depo", "ECB deposit rate", "Euro area", "fred", "ECBDFR"),
]
SERIES_BY_KEY = {x.key: x for x in SERIES}

Getter = Callable[[str, dict | None], str]


def _http_get(url: str, params: dict | None = None) -> str:
    from invterm.providers import http
    from invterm.providers.base import ProviderError

    headers = None if "stlouisfed.org" in url else BROWSER_UA
    try:
        return http.get(url, params=params, headers=headers).text
    except ProviderError as exc:  # callers of this module expect ValueError / requests errors
        raise ValueError(str(exc)) from exc


def _boe_get(get: Getter, url: str, params: dict) -> str:
    """The Bank of England sometimes answers with a check page; one polite retry usually clears it."""
    import time

    for attempt in range(3):
        txt = get(url, params)
        if not txt.lstrip().startswith("<"):
            return txt
        time.sleep(1.5 * (attempt + 1))
    raise ValueError("Bank of England returned a web page instead of data")


def fetch_series(sr: Series, start: date, get: Getter = _http_get) -> list[tuple[date, float]]:
    if sr.source == "fred":
        txt = get("https://fred.stlouisfed.org/graph/fredgraph.csv", {"id": sr.code, "cosd": start.isoformat()})
        df = pd.read_csv(io.StringIO(txt))
        df.columns = ["date", "value"]
        df["value"] = pd.to_numeric(df["value"], errors="coerce")
        df = df.dropna()
        pts = [(date.fromisoformat(str(d)[:10]), float(v)) for d, v in zip(df["date"], df["value"])]
    elif sr.source == "boe":
        txt = _boe_get(get, "https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp",
                  {"csv.x": "yes", "Datefrom": start.strftime("%d/%b/%Y"), "Dateto": "now", "SeriesCodes": sr.code,
                   "CSVF": "TN", "UsingCodes": "Y", "VPD": "Y", "VFD": "N"})
        df = pd.read_csv(io.StringIO(txt))
        pts = [(datetime.strptime(d.strip(), "%d %b %Y").date(), float(v)) for d, v in zip(df.iloc[:, 0], df.iloc[:, 1])
               if pd.notna(v)]
    elif sr.source == "ons":
        import json

        data = json.loads(get(f"https://www.ons.gov.uk/{sr.code}/data", None))
        pts = []
        for row in data.get("months", []):
            try:
                d = datetime.strptime(row["date"], "%Y %b").date()
                pts.append((d, float(row["value"])))
            except (KeyError, ValueError):
                continue
        pts = [p for p in pts if p[0] >= start]
    else:
        raise ValueError(f"unknown source {sr.source}")
    if sr.transform == "yoy":
        by = dict(pts)
        out = []
        for d, v in pts:
            prior = by.get(date(d.year - 1, d.month, d.day))
            if prior is None:  # a missing month (e.g. the 2025 US shutdown): average its neighbours
                before = by.get(_month_shift(d, -13))
                after = by.get(_month_shift(d, -11))
                prior = (before + after) / 2 if before and after else None
            if prior:
                out.append((d, (v / prior - 1) * 100))
        pts = out
    return sorted(pts)


def _month_shift(d: date, months: int) -> date:
    y, mth = divmod(d.year * 12 + d.month - 1 + months, 12)
    return date(y, mth + 1, 1)


def refresh_macro(s: Session, get: Getter = _http_get, years: int = 3) -> dict:
    if get is _http_get and get_settings().offline:
        return {"observations": 0, "errors": ["offline mode: macro not fetched"]}
    start = date.today() - timedelta(days=365 * years)
    stored, errors = 0, []
    now = datetime.now(timezone.utc)

    def fetch(sr):
        try:
            return fetch_series(sr, start, get), None
        except Exception as exc:  # noqa: BLE001 - one bad source must not stop the rest
            return None, f"{sr.label}: {type(exc).__name__}: {exc}"[:200]

    if get is _http_get:  # live: the sources are independent, so ask them side by side
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(fetch, SERIES))
    else:
        results = [fetch(sr) for sr in SERIES]
    stmt = sqlite_insert(m.MacroObservation)
    stmt = stmt.on_conflict_do_update(index_elements=["series", "obs_date"],
                                      set_={"value": stmt.excluded.value, "retrieved_at": stmt.excluded.retrieved_at})
    for sr, (pts, err) in zip(SERIES, results):
        if err:
            errors.append(err)
            continue
        rows = [{"series": sr.key, "obs_date": d, "value": v, "source": sr.source, "retrieved_at": now}
                for d, v in dict(pts).items()]  # one row per date: a repeated date keeps its last value
        if rows:
            s.execute(stmt, rows)  # one prepared statement for the whole series
            stored += len(rows)
    s.commit()  # release the write lock now rather than at the end of the page or job
    return {"observations": stored, "errors": errors}


def macro_table(s: Session) -> pd.DataFrame:
    """Latest value per series with the change versus the previous reading and versus ~1 year ago."""
    rows = []
    for sr in SERIES:
        obs = list(s.scalars(select(m.MacroObservation).where(m.MacroObservation.series == sr.key)
                             .order_by(m.MacroObservation.obs_date.desc()).limit(400)))
        if not obs:
            rows.append({"key": sr.key, "region": sr.region, "indicator": sr.label, "value": None, "unit": sr.unit,
                         "as_of": None, "prev": None, "change": None, "changed_on": None, "year_ago": None, "source": sr.source,
                         "why": sr.why})
            continue
        last = obs[0]
        idx = next((i for i, o in enumerate(obs[1:], 1) if abs(o.value - last.value) >= 0.005), None)
        prev = obs[idx] if idx is not None else None
        changed_on = obs[idx - 1].obs_date if idx is not None else None
        target = last.obs_date - timedelta(days=365)
        ya = next((o for o in obs if o.obs_date <= target), None)
        rows.append({"key": sr.key, "region": sr.region, "indicator": sr.label, "value": last.value, "unit": sr.unit,
                     "as_of": last.obs_date, "prev": prev.value if prev else None,
                     "change": (last.value - prev.value) if prev else None, "changed_on": changed_on,
                     "year_ago": ya.value if ya else None, "source": sr.source, "why": sr.why})
    return pd.DataFrame(rows)


def macro_history(s: Session, key: str, days: int = 730) -> pd.Series:
    since = date.today() - timedelta(days=days)
    obs = s.scalars(select(m.MacroObservation).where(m.MacroObservation.series == key,
                                                     m.MacroObservation.obs_date >= since)
                    .order_by(m.MacroObservation.obs_date))
    return pd.Series({pd.Timestamp(o.obs_date): o.value for o in obs}, dtype=float)


def last_macro_refresh(s: Session) -> datetime | None:
    v = s.scalar(select(m.MacroObservation.retrieved_at).order_by(m.MacroObservation.retrieved_at.desc()).limit(1))
    return v if v is None or v.tzinfo else v.replace(tzinfo=timezone.utc)


SOURCE_NAMES = {"fred": "FRED (St. Louis Fed)", "boe": "Bank of England", "ons": "ONS"}
