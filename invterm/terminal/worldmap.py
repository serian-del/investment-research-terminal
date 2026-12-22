"""BMAP: the world map of things that move markets: aircraft in the air, ships at sea, and the ports,
refineries, mines and narrow sea lanes that commodity prices depend on.

Free sources:
    aircraft   OpenSky Network: every aircraft in the world in one request (no key for about 100 requests a
               day; a free account gives ten times that). adsb.lol and adsb.fi (community receivers, no key):
               everything within about 460 km of a point, with the aircraft type, asked for the busiest areas
               and merged in, plus military aircraft worldwide.
    ships      Open Waters AIS (no key): tankers, cargo and passenger ships worldwide from land receivers,
               read as map tiles for the world view and as a list for one region. Digitraffic, the Finnish
               transport agency's open feed (no key), adds every ship in the Baltic.
    sites      a short list kept in `data/map_sites.csv` (approximate positions).
    details    adsbdb.com (no key): the scheduled route of a flight number and the register entry of an
               airframe. Open Waters: one ship's destination, draught and particulars. Both are looked up only
               for the one aircraft or ship the user clicks.

Ships far from land are heard only by satellites, and that data is sold, not given away.
"""
from __future__ import annotations

import csv
import math
import re
import struct
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import pandas as pd

from invterm.terminal.security import _offline, _safe, ttl_cache
from invterm.terminal.world import BROWSER, _get_json


@dataclass(frozen=True)
class Region:
    name: str
    lat: float
    lon: float
    zoom: float
    ships: str = ""   # "digitraffic" where a keyless ship feed covers the region


REGIONS: dict[str, Region] = {r.name: r for r in [
    Region("World", 22.0, 15.0, 0.8),
    Region("Baltic and Gulf of Finland", 59.6, 23.5, 4.6, "digitraffic"),
    Region("English Channel and North Sea", 51.6, 2.0, 5.0),
    Region("Strait of Hormuz and the Gulf", 26.3, 54.0, 5.0),
    Region("Suez and the Red Sea", 27.5, 34.0, 4.6),
    Region("Singapore and Malacca", 2.2, 102.8, 5.2),
    Region("US Gulf Coast", 28.8, -92.5, 5.0),
    Region("Panama Canal", 9.1, -79.7, 6.0),
    Region("Bosporus and Black Sea", 42.5, 31.5, 4.8),
    Region("Taiwan Strait", 24.3, 120.3, 5.2),
]}
RADIUS_NM = 250  # the widest circle the free aircraft feeds answer


@lru_cache(maxsize=1)
def sites() -> pd.DataFrame:
    path = Path(__file__).resolve().parents[1] / "data" / "map_sites.csv"
    with path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    df = pd.DataFrame(rows)
    df["lat"], df["lon"] = df["lat"].astype(float), df["lon"].astype(float)
    df["moves"] = df["moves"].fillna("")
    return df


# --------------------------------------------------------------------------- aircraft
CARGO_CALLSIGNS = ("FDX", "UPS", "GTI", "CLX", "BOX", "DHK", "BCS", "CKS", "ABW", "PAC", "CJT", "MPH", "NCA",
                   "ABX", "ATN", "GEC", "DHL", "EIA", "SQC", "CKK", "TAY", "CAO")
FREIGHTER_TYPES = {"MD11", "AN12", "A124", "IL76", "A30B"}  # types flown almost only as freighters today
BIZJET_TYPES = {"GLF4", "GLF5", "GLF6", "GLEX", "GL5T", "GL6T", "GL7T", "G280", "GA5C", "GA6C", "GA7C", "GA8C",
                "CL30", "CL35", "CL60", "C25A", "C25B", "C25C", "C510", "C525", "C550", "C560", "C56X", "C680",
                "C68A", "C700", "C750", "E35L", "E50P", "E55P", "E545", "E550", "F2TH", "F900", "FA50", "FA7X",
                "FA8X", "F7X", "H25B", "H25C", "LJ35", "LJ45", "LJ60", "LJ75", "PC24", "BE40", "PRM1", "HDJT"}


def classify_aircraft(callsign: str | None, type_code: str | None, military: bool = False) -> str:
    cs, tc = (callsign or "").strip().upper(), (type_code or "").strip().upper()
    if military:
        return "Military"
    if tc in BIZJET_TYPES:
        return "Business jet"
    if cs[:3] in CARGO_CALLSIGNS or tc in FREIGHTER_TYPES or (len(tc) == 4 and tc.endswith("F")):
        return "Cargo"
    return "Passenger and other"


def parse_adsb(payload: dict) -> pd.DataFrame:
    """adsb.lol / adsb.fi (readsb format) -> one row per aircraft with a position."""
    rows = []
    for a in (payload or {}).get("ac") or (payload or {}).get("aircraft") or []:
        lat, lon = a.get("lat"), a.get("lon")
        if lat is None or lon is None:
            continue
        alt = a.get("alt_baro")
        ground = alt == "ground"
        cs, tc = (a.get("flight") or "").strip(), a.get("t") or ""
        rows.append({"hex": str(a.get("hex") or "").lower().lstrip("~"),
                     "lat": float(lat), "lon": float(lon), "callsign": cs or a.get("r") or a.get("hex") or "",
                     "registration": a.get("r") or "", "type": tc, "model": a.get("desc") or tc,
                     "climb_fpm": a.get("baro_rate") if a.get("baro_rate") is not None else a.get("geom_rate"),
                     "squawk": str(a.get("squawk") or ""), "operator": a.get("ownOp") or "",
                     "altitude_ft": 0 if ground else alt if isinstance(alt, (int, float)) else None,
                     "speed_kt": a.get("gs"), "heading": a.get("track"), "on_ground": ground,
                     "class": classify_aircraft(cs, tc, bool(int(a.get("dbFlags") or 0) & 1))})
    return pd.DataFrame(rows)


def parse_opensky(payload: dict) -> pd.DataFrame:
    """OpenSky `states/all` -> the same columns (no aircraft type in this feed)."""
    rows = []
    for s in (payload or {}).get("states") or []:
        if len(s) < 11 or s[5] is None or s[6] is None:
            continue
        cs = (s[1] or "").strip()
        rows.append({"hex": str(s[0] or "").lower(),
                     "lat": float(s[6]), "lon": float(s[5]), "callsign": cs or s[0], "registration": "",
                     "type": "", "model": f"registered in {s[2]}" if s[2] else "",
                     "climb_fpm": None if len(s) < 12 or s[11] is None else round(s[11] * 196.85),
                     "squawk": str(s[14] or "") if len(s) > 14 else "", "operator": "",
                     "altitude_ft": None if s[7] is None else round(s[7] * 3.28084),
                     "speed_kt": None if s[9] is None else round(s[9] * 1.94384), "heading": s[10],
                     "on_ground": bool(s[8]), "class": classify_aircraft(cs, None)})
    return pd.DataFrame(rows)


def _adsb(path_lol: str, path_fi: str | None) -> tuple[pd.DataFrame, str]:
    raw = _safe(lambda: _get_json(f"https://api.adsb.lol/v2/{path_lol}", timeout=20))
    df = parse_adsb(raw) if isinstance(raw, dict) else pd.DataFrame()
    if len(df) or not path_fi:
        return df, "adsb.lol"
    raw = _safe(lambda: _get_json(f"https://opendata.adsb.fi/api/{path_fi}", timeout=20))
    return (parse_adsb(raw) if isinstance(raw, dict) else pd.DataFrame()), "adsb.fi"


@ttl_cache(45)
def aircraft(region: str) -> tuple[pd.DataFrame, str]:
    """(aircraft, source name) for one region: everything within 250 nautical miles of its centre."""
    if _offline() or region not in REGIONS or region == "World":
        return pd.DataFrame(), ""
    r = REGIONS[region]
    df, src = _adsb(f"point/{r.lat}/{r.lon}/{RADIUS_NM}", f"v2/lat/{r.lat}/lon/{r.lon}/dist/{RADIUS_NM}")
    return (df[~df["on_ground"]] if len(df) else df), src


@ttl_cache(120)
def military_aircraft() -> tuple[pd.DataFrame, str]:
    """Military aircraft that are broadcasting, worldwide."""
    if _offline():
        return pd.DataFrame(), ""
    df, src = _adsb("mil", "v2/mil")
    if len(df):
        df = df.assign(**{"class": "Military"})
    return df, src


# --------------------------------------------------------------------------- a picture built from many requests
class Feed:
    """A picture of the world built from many small requests (map tiles, circles of sky). The requests run in
    the background: lanes side by side, the parts of one lane one after another with a pause, so no source is
    asked faster than it allows. Each answer is kept until a fresher one replaces it, so after the first look
    asking for the picture never waits on the network. The work stops a few minutes after the last look.

    `jobs()` returns (lane, part name, function) triples in order of preference: where two parts hold the same
    aircraft or ship, the earlier part's row is the one kept. A function returns a frame, or None for
    "nothing new, keep what you have", and raises when its source did not answer."""

    def __init__(self, name: str, jobs, ident: str, every: float, keep: float, gaps: dict | None = None,
                 idle: float = 240.0, background: bool = True):
        self.name, self.jobs, self.ident = name, jobs, ident
        self.every, self.keep, self.gaps, self.idle, self.background = every, keep, gaps or {}, idle, background
        self._parts: dict[str, tuple[float, pd.DataFrame]] = {}
        self._failed: dict[str, str] = {}
        self._order: list[str] = []
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._asked, self._rounds, self._sweeping = 0.0, 0, False

    def _lane(self, lane: str, items: list):
        gap = self.gaps.get(lane, 0.0)
        for i, (key, fn) in enumerate(items):
            if i and gap:
                time.sleep(gap)
            try:
                df = fn()
            except Exception as exc:  # noqa: BLE001 - one part failing must not stop the others
                with self._lock:
                    self._failed[key] = type(exc).__name__
                continue
            with self._lock:
                self._failed.pop(key, None)
                if df is not None:
                    self._parts[key] = (time.time(), df)

    def sweep(self) -> None:
        """Ask every part once."""
        jobs = list(self.jobs())
        lanes: dict[str, list] = {}
        for lane, key, fn in jobs:
            lanes.setdefault(lane, []).append((key, fn))
        with self._lock:
            self._order, self._sweeping = [key for _, key, _ in jobs], True
        threads = [threading.Thread(target=self._lane, args=(lane, items), daemon=True)
                   for lane, items in lanes.items()]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        with self._lock:
            self._rounds, self._sweeping = self._rounds + 1, False

    def _work(self):
        while time.time() - self._asked < self.idle:
            began = time.time()
            self.sweep()
            while time.time() - began < self.every and time.time() - self._asked < self.idle:
                time.sleep(0.5)

    def _fresh(self) -> dict:
        now = time.time()
        with self._lock:
            return {k: v for k, v in self._parts.items() if now - v[0] <= self.keep}

    def frame(self, wait: float = 0.0) -> tuple[pd.DataFrame, dict]:
        """(the picture, how complete it is). Waits up to `wait` seconds only while the first pass is under way;
        after that it answers at once with what it holds."""
        self._asked = time.time()
        if self.background:
            with self._lock:
                if not (self._thread and self._thread.is_alive()):
                    self._thread = threading.Thread(target=self._work, daemon=True, name=f"feed-{self.name}")
                    self._thread.start()
        fresh, start, end = self._fresh(), self._rounds, time.time() + wait
        if self.background and (not fresh or start == 0):   # nothing whole to show yet: give the first pass time
            while self._rounds == start and time.time() < end:
                time.sleep(0.2)
            fresh = self._fresh()
        with self._lock:
            order, failed, sweeping = list(self._order), sorted(self._failed), self._sweeping
        frames = [fresh[k][1] for k in order if k in fresh and len(fresh[k][1])]
        df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        if len(df) and self.ident in df:
            df = df[df[self.ident].astype(str) != ""].drop_duplicates(self.ident, keep="first").reset_index(drop=True)
        return df, {"parts": len(order), "answered": len(fresh), "failed": failed,
                    "loading": bool(sweeping and len(fresh) < len(order)),
                    "age": (time.time() - max(v[0] for v in fresh.values())) if fresh else None}


# --------------------------------------------------------------------------- aircraft, whole world
# The busiest pieces of sky. Each is asked for as one 250 nautical mile circle from the community feeds, which
# (unlike the whole-world snapshot) say what type each aircraft is, so cargo and business jets can be told apart.
HUBS = [("New York", 40.7, -74.0), ("Atlanta", 33.6, -84.4), ("Miami", 26.0, -80.3), ("Chicago", 41.9, -87.9),
        ("Memphis and Louisville", 36.6, -87.9), ("Dallas and Houston", 31.3, -96.2), ("Denver", 39.8, -104.7),
        ("Los Angeles", 34.0, -118.2), ("San Francisco", 37.6, -122.4), ("Seattle", 47.4, -122.3),
        ("Anchorage", 61.2, -150.0), ("Toronto", 43.7, -79.6), ("Mexico City", 19.4, -99.1),
        # Canada and the far north: OpenSky has few receivers here, so these circles are most of what shows
        ("Calgary and Edmonton", 52.3, -113.8), ("Saskatoon and Regina", 51.3, -105.6), ("Winnipeg", 49.9, -97.2),
        ("Thunder Bay", 48.4, -89.3), ("Montreal and Quebec", 46.8, -72.0), ("Halifax", 44.9, -63.5),
        ("Labrador and the Gulf of St Lawrence", 51.5, -63.0), ("Newfoundland", 48.9, -54.6),
        ("Juneau and Whitehorse", 59.5, -135.0), ("Fairbanks", 64.8, -147.9), ("Yellowknife", 62.5, -114.4),
        ("Greenland west coast", 65.5, -50.5), ("Iceland", 64.5, -20.5), ("Faroe and Shetland", 61.0, -4.0),
        ("Northern Norway", 69.0, 18.0), ("Northern Sweden and Finland", 65.5, 24.0),
        ("Sao Paulo", -23.4, -46.5), ("London", 51.5, -0.5), ("Paris and Geneva", 47.5, 4.0),
        ("Frankfurt and Leipzig", 50.5, 10.0), ("Madrid", 40.5, -3.6), ("Rome and Milan", 43.5, 11.0),
        ("Istanbul", 41.0, 28.8), ("Moscow", 55.8, 37.6), ("Dubai and Doha", 25.3, 53.5), ("Delhi", 28.6, 77.1),
        ("Mumbai", 19.1, 72.9), ("Singapore", 1.4, 103.9), ("Bangkok", 13.7, 100.7),
        ("Hong Kong and Shenzhen", 22.3, 113.9), ("Shanghai", 31.2, 121.5), ("Beijing", 40.0, 116.5),
        ("Seoul", 37.5, 126.5), ("Tokyo", 35.6, 139.8), ("Sydney", -33.9, 151.2), ("Johannesburg", -26.1, 28.2)]
ADSB_FEEDS = ("adsb.lol", "adsb.fi")
OPENSKY_API = "https://opensky-network.org/api/states/all"
OPENSKY_TOKEN_URL = "https://auth.opensky-network.org/auth/realms/opensky-network/protocol/openid-connect/token"
OPENSKY_ACCOUNT_PAGE = "https://opensky-network.org/my-opensky/account"
# A whole-world request costs 4 of OpenSky's daily credits: 400 a day without an account, 4,000 with one.
OPENSKY_GAP = {False: 300.0, True: 120.0}   # seconds between requests: without an account, with one
_OPENSKY: dict = {"token": None, "token_until": 0.0, "at": 0.0, "rows": 0, "note": "", "left": None}


def _adsb_circle(feed: str, lat: float, lon: float) -> pd.DataFrame:
    url = (f"https://api.adsb.lol/v2/point/{lat}/{lon}/{RADIUS_NM}" if feed == "adsb.lol"
           else f"https://opendata.adsb.fi/api/v2/lat/{lat}/lon/{lon}/dist/{RADIUS_NM}")
    return parse_adsb(_get_json(url, timeout=20))


def _airborne(df: pd.DataFrame, via: str) -> pd.DataFrame:
    return df[~df["on_ground"]].assign(via=via) if len(df) else df


def _hub_part(feed: str, lat: float, lon: float) -> pd.DataFrame:
    """One circle of sky from one community feed, or from the other when the first does not answer."""
    try:
        return _airborne(_adsb_circle(feed, lat, lon), feed)
    except Exception:  # noqa: BLE001
        other = ADSB_FEEDS[1 - ADSB_FEEDS.index(feed)]
        return _airborne(_adsb_circle(other, lat, lon), other)


def _military_part() -> pd.DataFrame:
    try:
        df = parse_adsb(_get_json("https://opendata.adsb.fi/api/v2/mil", timeout=20))
    except Exception:  # noqa: BLE001
        df = parse_adsb(_get_json("https://api.adsb.lol/v2/mil", timeout=20))
    return _airborne(df.assign(**{"class": "Military"}) if len(df) else df, "military list")


def opensky_login() -> tuple[str, str] | None:
    from invterm.config import get_settings

    st = get_settings()
    cid, secret = getattr(st, "opensky_client_id", None), getattr(st, "opensky_client_secret", None)
    return ((cid or "").strip(), secret.get_secret_value().strip()) if cid and secret else None


def opensky_token(force: bool = False) -> str | None:
    """A 30-minute pass from OpenSky for the account in .env, or None without one (or when it is refused)."""
    login = opensky_login()
    if not login:
        return None
    if not force and _OPENSKY["token"] and time.time() < _OPENSKY["token_until"]:
        return _OPENSKY["token"]
    import requests

    try:
        r = requests.post(OPENSKY_TOKEN_URL, timeout=15, data={"grant_type": "client_credentials",
                                                              "client_id": login[0], "client_secret": login[1]})
        body = r.json() if r.status_code == 200 else {}
    except Exception:  # noqa: BLE001 - never let a secret reach an error message
        body = {}
    if not body.get("access_token"):
        _OPENSKY["token"], _OPENSKY["note"] = None, "OpenSky did not accept the account details in .env"
        return None
    _OPENSKY["token"] = body["access_token"]
    _OPENSKY["token_until"] = time.time() + max(60.0, float(body.get("expires_in") or 1800) - 120)
    return _OPENSKY["token"]


def opensky_fetch() -> pd.DataFrame:
    """Every aircraft OpenSky can see, in one request. Raises when it does not answer; says why in the note."""
    import requests

    token = opensky_token()
    for attempt in range(2):
        head = {**BROWSER, **({"Authorization": f"Bearer {token}"} if token else {})}
        try:
            r = requests.get(OPENSKY_API, headers=head, timeout=25)
        except requests.RequestException as exc:
            _OPENSKY["note"] = "OpenSky Network did not answer"
            raise RuntimeError(type(exc).__name__) from None
        if r.status_code == 401 and token and attempt == 0:
            token = opensky_token(force=True)   # the pass ran out early: fetch a new one and ask once more
            continue
        break
    left = r.headers.get("X-Rate-Limit-Remaining")
    _OPENSKY["left"] = int(left) if left and left.isdigit() else _OPENSKY["left"]
    if r.status_code == 429:
        _OPENSKY["note"] = ("OpenSky's daily allowance is used up" if token else
                            "OpenSky's daily allowance without an account is used up")
        raise RuntimeError("HTTP 429")
    if r.status_code != 200:
        _OPENSKY["note"] = f"OpenSky Network answered with an error ({r.status_code})"
        raise RuntimeError(f"HTTP {r.status_code}")
    df = parse_opensky(r.json())
    _OPENSKY["note"] = ""
    return df


def _opensky_part() -> pd.DataFrame | None:
    gap = OPENSKY_GAP[bool(opensky_login())]
    if time.time() - _OPENSKY["at"] < gap - 5:
        return None   # asked recently: spend no credit, keep the last answer
    _OPENSKY["at"] = time.time()
    df = _airborne(opensky_fetch(), "OpenSky")
    _OPENSKY["rows"] = len(df)
    return df


def _world_plane_jobs() -> list:
    jobs = [("adsb.fi", "military", _military_part)]
    for i, (name, lat, lon) in enumerate(HUBS):
        feed = ADSB_FEEDS[i % 2]
        jobs.append((feed, f"hub:{name}", lambda feed=feed, lat=lat, lon=lon: _hub_part(feed, lat, lon)))
    return jobs + [("opensky", "opensky", _opensky_part)]


_PLANES = Feed("planes", _world_plane_jobs, "hex", every=180.0, keep=720.0, gaps={"adsb.lol": 1.5, "adsb.fi": 1.5})


def world_aircraft(wait: float = 6.0) -> tuple[pd.DataFrame, dict]:
    """(aircraft in the air worldwide, how the picture was built). Rows that came with an aircraft type (the
    busy areas and the military list) win over the same aircraft from the whole-world snapshot."""
    if _offline():
        return pd.DataFrame(), {}
    df, info = _PLANES.frame(wait)
    via = df["via"] if len(df) and "via" in df else pd.Series(dtype=str)
    info.update(opensky=int((via == "OpenSky").sum()), typed=int((via != "OpenSky").sum()),
                opensky_note=_OPENSKY["note"], opensky_left=_OPENSKY["left"], account=bool(opensky_login()),
                areas=len(HUBS))
    return df, info


# --------------------------------------------------------------------------- ships
def ship_class(ship_type) -> str:
    try:
        t = int(ship_type)
    except (TypeError, ValueError):
        return "Other"
    if 80 <= t <= 89:
        return "Tanker"
    if 70 <= t <= 79:
        return "Cargo"
    if 60 <= t <= 69:
        return "Passenger"
    if t == 30:
        return "Fishing"
    if t in (31, 32, 52):
        return "Tug"
    return "Other"


def _span(a, b):
    try:
        v = float(a or 0) + float(b or 0)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


NAV_STATUS = {0: "under way", 1: "at anchor", 2: "not under command", 3: "restricted", 4: "slowed by its draught",
              5: "moored", 6: "aground", 7: "fishing", 8: "sailing"}


def parse_digitraffic(locations: dict, vessels: list[dict], now_ms: float | None = None,
                      max_age_min: float = 90) -> pd.DataFrame:
    """Digitraffic AIS positions joined to the vessel register -> one row per ship seen recently."""
    meta = {v.get("mmsi"): v for v in vessels or [] if isinstance(v, dict)}
    now_ms = now_ms or time.time() * 1000
    rows = []
    for f in (locations or {}).get("features") or []:
        p = f.get("properties") or {}
        xy = (f.get("geometry") or {}).get("coordinates") or []
        ts = p.get("timestampExternal")
        if len(xy) < 2 or (ts and now_ms - ts > max_age_min * 60_000):
            continue
        v = meta.get(p.get("mmsi") or f.get("mmsi")) or {}
        draught = v.get("draught")
        rows.append({"lat": float(xy[1]), "lon": float(xy[0]), "name": (v.get("name") or "").strip() or str(p.get("mmsi")),
                     "class": ship_class(v.get("shipType")), "destination": (v.get("destination") or "").strip(),
                     "speed_kt": p.get("sog"), "heading": p.get("cog"),
                     "status": NAV_STATUS.get(p.get("navStat"), ""),
                     "draught_m": draught / 10 if isinstance(draught, (int, float)) and draught else None,
                     "mmsi": p.get("mmsi") or f.get("mmsi"), "imo": v.get("imo") or None,
                     "radio_callsign": (v.get("callSign") or "").strip(), "eta_raw": v.get("eta"),
                     "length_m": _span(v.get("referencePointA"), v.get("referencePointB")),
                     "beam_m": _span(v.get("referencePointC"), v.get("referencePointD"))})
    return pd.DataFrame(rows)


@ttl_cache(300)
def baltic_ships() -> pd.DataFrame:
    if _offline():
        return pd.DataFrame()
    head = {**BROWSER, "Accept-Encoding": "gzip", "Digitraffic-User": "invterm"}
    loc = _safe(lambda: _get_json("https://meri.digitraffic.fi/api/ais/v1/locations", timeout=40, headers=head))
    ves = _safe(lambda: _get_json("https://meri.digitraffic.fi/api/ais/v1/vessels", timeout=40, headers=head), [])
    if not isinstance(loc, dict):
        return pd.DataFrame()
    return parse_digitraffic(loc, ves if isinstance(ves, list) else [])


# ---- Open Waters AIS: ships heard by land receivers worldwide (AISHub, volunteers, Norway, Finland), no key
OPENWATERS = "https://ais.openwaters.io/v1"
SHIP_TILE_Z = 3            # 8 x 8 tiles for the world; with one kind of ship per request nothing is thinned out
SHIP_TILE_ROWS = range(1, 6)   # the top and bottom rows are polar ice
SHIP_CODES = {"Tanker": "80-89", "Cargo": "70-79", "Passenger": "60-69"}
SHIP_SOURCE = "Open Waters AIS (AISHub and volunteer receivers)"


def map_agent() -> dict:
    """How the app names itself to Open Waters, which asks every app for a name, a version and a contact.
    The contact is whatever `invterm map-setup` stored; nothing personal is sent unless it was typed there."""
    from invterm import __version__
    from invterm.config import get_settings

    contact = (getattr(get_settings(), "map_contact", None) or "").strip()
    ok = contact and len(contact) <= 120 and all(32 < ord(ch) < 127 for ch in contact) and ("@" in contact or "." in contact)
    return {"User-Agent": f"invterm/{__version__} ({contact if ok else 'personal use; contact not set'})"}


def _varint(data: bytes, i: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        c = data[i]
        i += 1
        n |= (c & 0x7F) << shift
        shift += 7
        if c < 0x80:
            return n, i


def _fields(data: bytes):
    """(field number, value) pairs of one protobuf message; nested messages and text come back as bytes."""
    i = 0
    while i < len(data):
        key, i = _varint(data, i)
        wire = key & 7
        if wire == 0:
            val, i = _varint(data, i)
        elif wire == 1:
            val, i = data[i:i + 8], i + 8
        elif wire == 2:
            n, i = _varint(data, i)
            val, i = data[i:i + n], i + n
        elif wire == 5:
            val, i = data[i:i + 4], i + 4
        else:
            raise ValueError("not a vector tile")
        yield key >> 3, val


def _zigzag(n: int) -> int:
    return (n >> 1) ^ -(n & 1)


def _tile_value(data: bytes):
    for field, val in _fields(data):
        if field == 1:
            return val.decode("utf-8", "replace")
        if field == 2:
            return struct.unpack("<f", val)[0]
        if field == 3:
            return struct.unpack("<d", val)[0]
        if field in (4, 5):
            return val
        if field == 6:
            return _zigzag(val)
        if field == 7:
            return bool(val)
    return None


def decode_vessel_tile(data: bytes, z: int, x: int, y: int, layer: str = "vessels") -> list[dict]:
    """One map tile of ship positions (Mapbox vector tile format) -> a dict of properties per ship, with the
    position worked back from the tile's own grid into latitude and longitude."""
    out = []
    for field, raw in _fields(data or b""):
        if field != 3:
            continue
        name, keys, vals, feats, extent = "", [], [], [], 4096
        for f, v in _fields(raw):
            if f == 1:
                name = v.decode("utf-8", "replace")
            elif f == 2:
                feats.append(v)
            elif f == 3:
                keys.append(v.decode("utf-8", "replace"))
            elif f == 4:
                vals.append(_tile_value(v))
            elif f == 5:
                extent = v
        if name != layer:
            continue
        n = 2 ** z
        for feat in feats:
            fid, tags, geom = None, [], []
            for f, v in _fields(feat):
                if f == 1:
                    fid = v
                elif f in (2, 4):
                    nums, i = [], 0
                    while i < len(v):
                        num, i = _varint(v, i)
                        nums.append(num)
                    tags, geom = (nums, geom) if f == 2 else (tags, nums)
            if len(geom) < 3:
                continue
            wx, wy = (x + _zigzag(geom[1]) / extent) / n, (y + _zigzag(geom[2]) / extent) / n
            props = {keys[tags[i]]: vals[tags[i + 1]] for i in range(0, len(tags) - 1, 2)
                     if tags[i] < len(keys) and tags[i + 1] < len(vals)}
            props.setdefault("mmsi", fid)
            props["lon"] = wx * 360 - 180
            props["lat"] = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * wy))))
            out.append(props)
    return out


def _ow_row(p: dict, lat: float, lon: float, now: float | None = None) -> dict:
    """One ship as Open Waters describes it (tile or list) -> the columns every ship feed here shares."""
    mmsi, age = p.get("mmsi"), p.get("age_s")
    if age is None and p.get("seen"):
        seen = pd.to_datetime(p["seen"], utc=True, errors="coerce")
        age = None if pd.isna(seen) else max(0.0, (now or time.time()) - seen.timestamp())
    return {"lat": float(lat), "lon": float(lon), "name": str(p.get("name") or "").strip() or str(mmsi),
            "class": ship_class(p.get("type")), "destination": str(p.get("destination") or "").strip(),
            "speed_kt": p.get("sog"), "heading": p.get("cog") if p.get("cog") is not None else p.get("heading"),
            "status": NAV_STATUS.get(p.get("nav_status"), ""), "draught_m": p.get("draught") or None,
            "mmsi": mmsi, "imo": p.get("imo") or None, "radio_callsign": str(p.get("callsign") or "").strip(),
            "eta_raw": p.get("eta"), "length_m": p.get("length") or _span(p.get("to_bow"), p.get("to_stern")),
            "beam_m": p.get("beam") or _span(p.get("to_port"), p.get("to_starboard")),
            "flag_code": str(p.get("flag") or ""), "age_min": None if age is None else round(float(age) / 60)}


def tile_frame(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame([_ow_row(r, r["lat"], r["lon"]) for r in rows or [] if r.get("mmsi")])


def parse_openwaters(payload: dict, now: float | None = None) -> pd.DataFrame:
    """Open Waters' list of ships in an area (GeoJSON) -> one row per ship."""
    rows = []
    for f in (payload or {}).get("features") or []:
        xy = (f.get("geometry") or {}).get("coordinates") or []
        p = f.get("properties") or {}
        if len(xy) >= 2 and (p.get("mmsi") or f.get("id")):
            rows.append(_ow_row({**p, "mmsi": p.get("mmsi") or f.get("id")}, xy[1], xy[0], now))
    return pd.DataFrame(rows)


def parse_ship_record(feature: dict, now: float | None = None) -> dict:
    """Open Waters' page for one ship -> its latest row plus what the registers say about it."""
    p = (feature or {}).get("properties") or {}
    xy = ((feature or {}).get("geometry") or {}).get("coordinates") or []
    if not p or len(xy) < 2:
        return {}
    part = p.get("particulars") or {}
    return {**_ow_row({**p, "mmsi": p.get("mmsi") or feature.get("id")}, xy[1], xy[0], now),
            "near": str(p.get("near") or ""), "built": part.get("year_built"), "deadweight_t": part.get("deadweight"),
            "gross_tonnage": part.get("gross_tonnage"), "ship_type": str(part.get("ship_type") or ""),
            "registry": str(part.get("registry") or "")}


@ttl_cache(300)
def ship_record(mmsi) -> dict:
    """Destination, draught, arrival time and particulars of the one ship the user clicked."""
    code = str(mmsi or "").split(".")[0]
    if _offline() or not (code.isdigit() and len(code) == 9):
        return {}
    raw = _safe(lambda: _get_json(f"{OPENWATERS}/vessels/{code}", timeout=15, headers=map_agent()))
    return parse_ship_record(raw) if isinstance(raw, dict) else {}


def _tile_part(codes: str, x: int, y: int) -> pd.DataFrame:
    from invterm.providers import http

    r = http.get(f"{OPENWATERS}/vessels/tiles/{SHIP_TILE_Z}/{x}/{y}", headers=map_agent(), timeout=25, retries=1,
                 params={"type": codes, "kind": "vessel", "max_age": "12h"})
    return tile_frame(decode_vessel_tile(r.content, SHIP_TILE_Z, x, y))


def _ship_tile_jobs(codes: str) -> list:
    return [(f"tiles-{(x + y) % 3}", f"{x}/{y}", lambda x=x, y=y: _tile_part(codes, x, y))
            for x in range(2 ** SHIP_TILE_Z) for y in SHIP_TILE_ROWS]


_SHIPS = {cls: Feed(f"ships-{cls}", lambda codes=codes: _ship_tile_jobs(codes), "mmsi", every=300.0, keep=1500.0,
                    gaps={f"tiles-{i}": 0.15 for i in range(3)})
          for cls, codes in SHIP_CODES.items()}


def world_ships(classes: tuple[str, ...] = ("Tanker", "Cargo"), wait: float = 10.0) -> tuple[pd.DataFrame, dict]:
    """(ships of these kinds worldwide, how complete the picture is)."""
    if _offline():
        return pd.DataFrame(), {}
    feeds = [_SHIPS[c] for c in classes if c in _SHIPS]
    for f in feeds:   # start them all, so they load side by side, before waiting on any
        f.frame(0.0)
    got = [f.frame(wait) for f in feeds]
    frames = [df for df, _ in got if len(df)]
    df = pd.concat(frames, ignore_index=True).drop_duplicates("mmsi") if frames else pd.DataFrame()
    return df, {"parts": sum(i["parts"] for _, i in got), "answered": sum(i["answered"] for _, i in got),
                "loading": any(i["loading"] for _, i in got)}


@ttl_cache(120)
def region_ships(region: str, everything: bool = False) -> pd.DataFrame:
    """Ships in one region, with destination and draught: two side-by-side boxes, each within the 100 square
    degrees Open Waters answers without a token. Passenger, cargo and tanker ships unless `everything`."""
    if _offline() or region not in REGIONS:
        return pd.DataFrame()
    r = REGIONS[region]
    lo, hi = max(-89.0, r.lat - 4), min(89.0, r.lat + 4)
    frames = []
    for west in (r.lon - 12, r.lon):
        params = {"bbox": f"{lo},{west},{hi},{west + 12}", "kind": "vessel", "max_age": "12h"}
        if not everything:
            params["type"] = "60-89"
        raw = _safe(lambda: _get_json(f"{OPENWATERS}/vessels", params=params, timeout=30, headers=map_agent()))
        if isinstance(raw, dict):
            frames.append(parse_openwaters(raw))
    frames = [f for f in frames if len(f)]
    return pd.concat(frames, ignore_index=True).drop_duplicates("mmsi") if frames else pd.DataFrame()


WORLD_SHIP_CLASSES = {"Tankers only": ("Tanker",), "Tankers and cargo": ("Tanker", "Cargo"),
                      "All ships": ("Tanker", "Cargo", "Passenger")}


def _whole_ids(df: pd.DataFrame) -> pd.DataFrame:
    """Radio numbers as whole numbers, whichever feeds the rows came from."""
    if len(df) and "mmsi" in df:
        df = df.assign(mmsi=pd.to_numeric(df["mmsi"], errors="coerce").astype("Int64"))
        df = df[df["mmsi"].notna()].reset_index(drop=True)
    return df


def ships(region: str, which: str = "Tankers and cargo") -> tuple[pd.DataFrame, str, str]:
    """(ships, source, note) for a region. The world view holds tankers, cargo and passenger ships; a region
    holds every kind when asked for all ships."""
    if region not in REGIONS or _offline():
        return pd.DataFrame(), "", ""
    if region == "World":
        df, info = world_ships(WORLD_SHIP_CLASSES.get(which, ("Tanker", "Cargo")))
        note = ("Ships are still arriving: the picture fills in over the next few seconds." if info.get("loading")
                else "" if len(df) else "The free ship feed did not answer; it is tried again every few minutes.")
        return _whole_ids(df), SHIP_SOURCE, note
    df, src = region_ships(region, which == "All ships"), SHIP_SOURCE
    if REGIONS[region].ships == "digitraffic":
        local = baltic_ships()
        if len(local):
            df = pd.concat([local, df], ignore_index=True).drop_duplicates("mmsi") if len(df) else local
            src = "Digitraffic (Finnish Transport Infrastructure Agency) and Open Waters AIS"
    return (_whole_ids(df), src,
            "" if len(df) else "The free ship feeds did not answer for this region; try again in a minute.")


def setup_values(client_id: str = "", secret: str = "", contact: str = "") -> tuple[dict, list[str]]:
    """What a person typed for the map's feeds -> (the .env settings to save, plain reasons for anything left
    out). Blank answers change nothing."""
    cid, secret, contact = (client_id or "").strip(), (secret or "").strip(), (contact or "").strip()
    values, problems = {}, []
    if cid and secret:
        if any(ch.isspace() or not ch.isprintable() for ch in cid + secret) or len(cid) > 200 or len(secret) > 200:
            problems.append("The client id and secret must not contain spaces, so the OpenSky account was not saved.")
        else:
            values |= {"INVTERM_OPENSKY_CLIENT_ID": cid, "INVTERM_OPENSKY_CLIENT_SECRET": secret}
    elif cid or secret:
        problems.append("OpenSky needs both the client id and the client secret, so the account was not saved.")
    if contact:
        if (not ("@" in contact or "." in contact) or len(contact) > 120
                or any(ch.isspace() or not 32 < ord(ch) < 127 for ch in contact)):
            problems.append("That does not look like an email or web address, so the contact was not saved.")
        else:
            values["INVTERM_MAP_CONTACT"] = contact
    return values, problems


def forget_opensky() -> None:
    """After new account details are saved: drop the old pass and ask OpenSky again at the next refresh."""
    _OPENSKY.update(token=None, token_until=0.0, at=0.0, note="")


def check_feeds() -> list[str]:
    """Ask each of the map's feeds once and say in plain words what came back (for `invterm map-setup`)."""
    if _offline():
        return ["Offline mode is on, so no feed was asked."]
    out = []
    login = opensky_login()
    if login and not opensky_token(force=True):
        out.append("OpenSky account: NOT accepted. Check the client id and secret and run map-setup again.")
    try:
        df = opensky_fetch()
        left = _OPENSKY["left"]
        out.append(f"OpenSky Network ({'your account' if login and _OPENSKY['token'] else 'no account'}): "
                   f"{len(df):,} aircraft worldwide" + (f", {left:,} credits left today." if left is not None else "."))
    except Exception:  # noqa: BLE001
        out.append((_OPENSKY["note"] or "OpenSky Network did not answer") + " (the map then shows the busiest "
                   "areas only).")
    for feed in ADSB_FEEDS:
        try:
            out.append(f"{feed}: {len(_adsb_circle(feed, 51.5, -0.5)):,} aircraft around London.")
        except Exception as exc:  # noqa: BLE001
            out.append(f"{feed}: no answer ({type(exc).__name__}).")
    try:
        n = sum(len(_tile_part(SHIP_CODES["Tanker"], x, y)) for x, y in ((5, 3), (6, 3), (4, 2)))
        out.append(f"Open Waters AIS: {n:,} tankers in three sample areas (the Gulf and India, East Asia, "
                   f"Europe). It is told the app is: {map_agent()['User-Agent']}")
    except Exception as exc:  # noqa: BLE001
        out.append(f"Open Waters AIS: no answer ({type(exc).__name__}).")
    return out


def still_loading(region: str) -> bool:
    """True while the first whole-world picture is being put together."""
    if region != "World" or _offline():
        return False
    feeds = [_PLANES] + list(_SHIPS.values())
    return any(f._sweeping and f._rounds == 0 for f in feeds)


# --------------------------------------------------------------------------- one aircraft, ship or site in detail
EARTH_NM = 3440.065
COMPASS = ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"]


def distance_nm(lat1, lon1, lat2, lon2) -> float:
    """Great-circle distance in nautical miles."""
    from math import asin, cos, radians, sin, sqrt

    p1, p2 = radians(float(lat1)), radians(float(lat2))
    h = sin((p2 - p1) / 2) ** 2 + cos(p1) * cos(p2) * sin(radians(float(lon2) - float(lon1)) / 2) ** 2
    return 2 * EARTH_NM * asin(min(1.0, sqrt(h)))


def compass(heading) -> str:
    """A heading in degrees as a word: 262 -> 'west'."""
    try:
        h = float(heading)
    except (TypeError, ValueError):
        return ""
    if h != h:
        return ""
    return COMPASS[int(((h % 360) + 22.5) // 45) % 8]


def climb_word(fpm) -> str:
    try:
        v = float(fpm)
    except (TypeError, ValueError):
        return ""
    if v != v:
        return ""
    return "climbing" if v > 300 else "descending" if v < -300 else "level"


SQUAWKS = {"7500": "hijack code", "7600": "radio failure code", "7700": "general emergency code"}


def parse_adsbdb_route(payload: dict) -> dict:
    """adsbdb `callsign` answer -> airline and the two airports of the scheduled route ({} when unknown)."""
    fr = ((payload or {}).get("response") or {})
    fr = fr.get("flightroute") if isinstance(fr, dict) else None
    if not isinstance(fr, dict):
        return {}

    def airport(a):
        if not isinstance(a, dict) or a.get("latitude") is None or a.get("longitude") is None:
            return None
        return {"code": a.get("iata_code") or a.get("icao_code") or "", "name": a.get("name") or "",
                "city": a.get("municipality") or "", "country": a.get("country_name") or "",
                "lat": float(a["latitude"]), "lon": float(a["longitude"])}

    o, d = airport(fr.get("origin")), airport(fr.get("destination"))
    if not o or not d:
        return {}
    al = fr.get("airline") or {}
    return {"airline": al.get("name") or "", "airline_country": al.get("country") or "",
            "flight": fr.get("callsign_iata") or "", "callsign": fr.get("callsign_icao") or "",
            "origin": o, "destination": d}


def parse_adsbdb_aircraft(payload: dict) -> dict:
    """adsbdb `aircraft` answer -> maker, type, owner, country and a photo ({} when unknown)."""
    a = ((payload or {}).get("response") or {})
    a = a.get("aircraft") if isinstance(a, dict) else None
    if not isinstance(a, dict):
        return {}
    photo = a.get("url_photo_thumbnail") or ""
    return {"maker": a.get("manufacturer") or "", "type_name": a.get("type") or "",
            "registration": a.get("registration") or "", "owner": a.get("registered_owner") or "",
            "country": a.get("registered_owner_country_name") or "",
            "photo": photo if str(photo).startswith("https://") else ""}


@ttl_cache(6 * 3600)
def flight_route(callsign: str) -> dict:
    """Where a callsign's scheduled flight goes from and to (adsbdb, free, no key). A scheduled route: a
    diverted or chartered flight can differ."""
    cs = (callsign or "").strip().upper()
    if _offline() or not cs or not cs.isalnum() or len(cs) > 8:
        return {}
    raw = _safe(lambda: _get_json(f"https://api.adsbdb.com/v0/callsign/{cs}", timeout=12))
    return parse_adsbdb_route(raw) if isinstance(raw, dict) else {}


@ttl_cache(24 * 3600)
def aircraft_record(hex_code: str) -> dict:
    """The register entry for one airframe (adsbdb, free, no key)."""
    hx = (hex_code or "").strip().lower()
    if _offline() or not hx or not all(c in "0123456789abcdef" for c in hx) or len(hx) != 6:
        return {}
    raw = _safe(lambda: _get_json(f"https://api.adsbdb.com/v0/aircraft/{hx}", timeout=12))
    return parse_adsbdb_aircraft(raw) if isinstance(raw, dict) else {}


def route_progress(route: dict, lat, lon, speed_kt=None) -> dict:
    """How far along its route an aircraft is. {} when the position is far off the straight line, which means
    the stored route is not the flight being flown today."""
    if not route or lat is None or lon is None:
        return {}
    o, d = route["origin"], route["destination"]
    total = distance_nm(o["lat"], o["lon"], d["lat"], d["lon"])
    done = distance_nm(o["lat"], o["lon"], lat, lon)
    left = distance_nm(lat, lon, d["lat"], d["lon"])
    if total < 20 or done + left > total * 1.35 + 150:
        return {}
    out = {"total_nm": total, "flown_nm": done, "left_nm": left, "pct": max(0.0, min(100.0, done / (done + left) * 100))}
    try:
        gs = float(speed_kt)
    except (TypeError, ValueError):
        gs = 0.0
    if gs == gs and gs > 120:
        out["minutes_left"] = left / gs * 60
    return out


# the first three digits of a ship's radio number (MMSI) are the country it is registered in
FLAGS = {"201": "Albania", "205": "Belgium", "209": "Cyprus", "210": "Cyprus", "212": "Cyprus", "211": "Germany",
         "218": "Germany", "215": "Malta", "229": "Malta", "248": "Malta", "249": "Malta", "256": "Malta",
         "219": "Denmark", "220": "Denmark", "224": "Spain", "225": "Spain", "226": "France", "227": "France",
         "228": "France", "230": "Finland", "231": "Faroe Islands", "232": "United Kingdom",
         "233": "United Kingdom", "234": "United Kingdom", "235": "United Kingdom", "236": "Gibraltar",
         "237": "Greece", "239": "Greece", "240": "Greece", "241": "Greece", "244": "Netherlands",
         "245": "Netherlands", "246": "Netherlands", "247": "Italy", "250": "Ireland", "255": "Portugal (Madeira)",
         "257": "Norway", "258": "Norway", "259": "Norway", "261": "Poland", "263": "Portugal", "265": "Sweden",
         "266": "Sweden", "271": "Turkey", "272": "Ukraine", "273": "Russia", "275": "Latvia", "276": "Estonia",
         "277": "Lithuania", "304": "Antigua and Barbuda", "305": "Antigua and Barbuda", "308": "Bahamas",
         "309": "Bahamas", "311": "Bahamas", "310": "Bermuda", "312": "Belize", "314": "Barbados", "316": "Canada",
         "319": "Cayman Islands", "338": "United States", "366": "United States", "367": "United States",
         "368": "United States", "369": "United States", "341": "St Kitts and Nevis",
         "351": "Panama", "352": "Panama", "353": "Panama", "354": "Panama", "355": "Panama", "356": "Panama",
         "357": "Panama", "370": "Panama", "371": "Panama", "372": "Panama", "373": "Panama", "374": "Panama",
         "375": "St Vincent", "376": "St Vincent", "377": "St Vincent", "403": "Saudi Arabia", "412": "China",
         "413": "China", "414": "China", "419": "India", "422": "Iran", "431": "Japan", "432": "Japan",
         "440": "South Korea", "441": "South Korea", "447": "Kuwait", "457": "Mongolia", "461": "Oman",
         "466": "Qatar", "470": "United Arab Emirates", "471": "United Arab Emirates", "477": "Hong Kong",
         "511": "Palau", "518": "Cook Islands", "525": "Indonesia", "533": "Malaysia", "538": "Marshall Islands",
         "548": "Philippines", "563": "Singapore", "564": "Singapore", "565": "Singapore", "566": "Singapore",
         "572": "Tuvalu", "574": "Vietnam", "577": "Vanuatu", "613": "Cameroon", "616": "Comoros", "620": "Comoros",
         "626": "Gabon", "636": "Liberia", "637": "Liberia", "657": "Nigeria", "667": "Sierra Leone",
         "671": "Togo", "677": "Tanzania"}
# small registers that sanctions trackers report as common among tankers carrying Russian oil
FLAGS_OF_NOTE = {"Cameroon", "Comoros", "Gabon", "Palau", "Cook Islands", "Tuvalu", "Sierra Leone", "Togo",
                 "Tanzania", "Mongolia", "St Kitts and Nevis"}
PORTS = {"RULED": "St Petersburg, Russia", "RUPRI": "Primorsk, Russia (oil)", "RUULU": "Ust-Luga, Russia (oil, coal)",
         "RUVYS": "Vysotsk, Russia", "RUKGD": "Kaliningrad, Russia", "RUVYG": "Vyborg, Russia",
         "FIHEL": "Helsinki, Finland", "FISKV": "Porvoo, Finland (refinery)", "FIPRV": "Porvoo, Finland (refinery)",
         "FIKTK": "Kotka, Finland", "FIHMN": "Hamina, Finland", "FITKU": "Turku, Finland", "FINLI": "Naantali, Finland",
         "EETLL": "Tallinn, Estonia", "EEMUG": "Muuga, Estonia", "EESLM": "Sillamae, Estonia",
         "LVRIX": "Riga, Latvia", "LVVNT": "Ventspils, Latvia", "LTKLJ": "Klaipeda, Lithuania",
         "PLGDN": "Gdansk, Poland", "PLGDY": "Gdynia, Poland", "SEGOT": "Gothenburg, Sweden",
         "SESTO": "Stockholm, Sweden", "SEBRO": "Brofjorden, Sweden (refinery)", "DKSKA": "Skagen, Denmark",
         "DKCPH": "Copenhagen, Denmark", "DKFRC": "Fredericia, Denmark", "DEHAM": "Hamburg, Germany",
         "DEWVN": "Wilhelmshaven, Germany", "DERSK": "Rostock, Germany", "NLRTM": "Rotterdam, Netherlands",
         "NLAMS": "Amsterdam, Netherlands", "BEANR": "Antwerp, Belgium", "GBIMM": "Immingham, UK",
         "GBMLF": "Milford Haven, UK", "EGSUZ": "Suez, Egypt", "EGPSD": "Port Said, Egypt", "TRIST": "Istanbul, Turkey",
         "INSIK": "Sikka, India (refinery)", "INVAD": "Vadinar, India (refinery)", "CNQDG": "Qingdao, China",
         "SGSIN": "Singapore", "AEFJR": "Fujairah, UAE", "USHOU": "Houston, US", "GIGIB": "Gibraltar",
         "ESALG": "Algeciras, Spain", "MTMAR": "Marsaxlokk, Malta", "GRPIR": "Piraeus, Greece"}


ISO_FLAGS = {"PA": "Panama", "LR": "Liberia", "MH": "Marshall Islands", "MT": "Malta", "SG": "Singapore",
             "HK": "Hong Kong", "BS": "Bahamas", "GR": "Greece", "CY": "Cyprus", "CN": "China", "JP": "Japan",
             "KR": "South Korea", "NO": "Norway", "DK": "Denmark", "GB": "United Kingdom", "US": "United States",
             "IT": "Italy", "DE": "Germany", "NL": "Netherlands", "FR": "France", "ES": "Spain", "PT": "Portugal",
             "BE": "Belgium", "SE": "Sweden", "FI": "Finland", "RU": "Russia", "TR": "Turkey", "IN": "India",
             "ID": "Indonesia", "MY": "Malaysia", "TH": "Thailand", "VN": "Vietnam", "PH": "Philippines",
             "AE": "United Arab Emirates", "SA": "Saudi Arabia", "QA": "Qatar", "KW": "Kuwait", "OM": "Oman",
             "IR": "Iran", "IQ": "Iraq", "EG": "Egypt", "NG": "Nigeria", "ZA": "South Africa", "BR": "Brazil",
             "MX": "Mexico", "CA": "Canada", "AU": "Australia", "NZ": "New Zealand", "BM": "Bermuda",
             "KY": "Cayman Islands", "GI": "Gibraltar", "IM": "Isle of Man", "AG": "Antigua and Barbuda",
             "BB": "Barbados", "BZ": "Belize", "VC": "St Vincent", "KN": "St Kitts and Nevis", "VU": "Vanuatu",
             "TV": "Tuvalu", "PW": "Palau", "CK": "Cook Islands", "KM": "Comoros", "CM": "Cameroon", "GA": "Gabon",
             "SL": "Sierra Leone", "TG": "Togo", "TZ": "Tanzania", "MN": "Mongolia", "TW": "Taiwan",
             "HR": "Croatia", "PL": "Poland", "EE": "Estonia", "LV": "Latvia", "LT": "Lithuania", "IE": "Ireland",
             "IL": "Israel", "UA": "Ukraine", "BD": "Bangladesh", "PK": "Pakistan", "LK": "Sri Lanka",
             "CL": "Chile", "AR": "Argentina", "CO": "Colombia", "PE": "Peru", "VE": "Venezuela", "AO": "Angola"}


def flag_of(mmsi, code: str | None = None) -> str:
    """The country a ship is registered in: from the first three digits of its radio number, else from the
    two-letter code some feeds carry (shown as it is when the country is not in the short list here)."""
    text = str(mmsi or "").split(".")[0]
    name = FLAGS.get(text[:3], "") if len(text) == 9 else ""
    code = code if isinstance(code, str) else ""
    return name or ISO_FLAGS.get(code.upper(), code.upper())


def port_name(destination: str) -> str:
    """'RU LED' or 'RULED' -> 'St Petersburg, Russia'. '' when the crew typed something else."""
    code = "".join(ch for ch in (destination or "").upper() if ch.isalnum())
    return PORTS.get(code[:5], "") if len(code) >= 5 else ""


def decode_ais_eta(raw, now=None):
    """The arrival time a ship's crew typed into its transponder (month, day, hour, minute, packed in one
    number or written as text) -> a datetime in UTC, or None when it is empty or already well past."""
    from datetime import datetime, timedelta, timezone

    if isinstance(raw, str) and "-" in raw:   # Open Waters writes it out: "12-06 14:30"
        try:
            (month, day), (hour, minute) = (map(int, part.split(sep)) for part, sep in
                                            zip(raw.strip().split(" "), "-:"))
        except (TypeError, ValueError):
            return None
    else:
        try:
            n = int(raw)
        except (TypeError, ValueError):
            return None
        month, day, hour, minute = (n >> 16) & 15, (n >> 11) & 31, (n >> 6) & 31, n & 63
    if not 1 <= month <= 12 or not 1 <= day <= 31 or hour > 23 or minute > 59:
        return None
    now = now or datetime.now(timezone.utc)
    for year in (now.year, now.year + 1):
        try:
            when = datetime(year, month, day, hour, minute, tzinfo=timezone.utc)
        except ValueError:
            return None
        if now - timedelta(days=2) <= when <= now + timedelta(days=120):
            return when
    return None


# --------------------------------------------------------------------------- finding one flight or ship
def _compact(text) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(text or "").upper())


def _digits(v) -> str:
    """A radio or IMO number as plain digits, whether it arrived as a number, a float or nothing at all."""
    try:
        return "" if v is None or pd.isna(v) else str(v).split(".")[0]
    except (TypeError, ValueError):
        return ""


def search_local(text: str, planes: pd.DataFrame, ships: pd.DataFrame, limit: int = 12) -> tuple[pd.DataFrame, pd.DataFrame]:
    """What is already on the map that matches: aircraft whose callsign or registration starts with the text
    (or whose address is exactly it), ships whose name holds it or whose radio or IMO number is exactly it."""
    q = _compact(text)
    if len(q) < 2:
        return planes.iloc[0:0], ships.iloc[0:0]
    if len(planes) and "callsign" in planes:
        cs = planes["callsign"].map(_compact)
        reg = planes["registration"].map(_compact) if "registration" in planes else pd.Series("", index=planes.index)
        hx = planes["hex"].astype(str).str.upper() if "hex" in planes else pd.Series("", index=planes.index)
        hit = planes[cs.str.startswith(q) | ((reg != "") & reg.str.startswith(q)) | (hx == q)]
        exact = hit["callsign"].map(_compact) == q
        planes = pd.concat([hit[exact], hit[~exact]]).head(limit)
    else:
        planes = planes.iloc[0:0]
    if len(ships) and "name" in ships:
        name = ships["name"].astype(str).str.upper()
        words = " ".join(str(text or "").upper().split())
        num = ships["mmsi"].map(_digits)
        imo = ships["imo"].map(_digits) if "imo" in ships else pd.Series("", index=ships.index)
        hit = ships[name.str.contains(words, regex=False) | (num == q) | (imo == q)] if len(words) >= 3 else ships.iloc[0:0]
        starts = hit["name"].astype(str).str.upper().str.startswith(words)
        ships = pd.concat([hit[starts], hit[~starts]]).head(limit)
    else:
        ships = ships.iloc[0:0]
    return planes, ships


def _adsb_lookup(kind: str, value: str) -> pd.DataFrame:
    """One aircraft (or the few sharing a callsign) by callsign, registration or address, anywhere the
    community receivers reach: adsb.fi first, adsb.lol when it does not answer."""
    fi = {"callsign": "callsign", "registration": "registration", "hex": "hex"}[kind]
    lol = {"callsign": "callsign", "registration": "reg", "hex": "hex"}[kind]
    try:
        return parse_adsb(_get_json(f"https://opendata.adsb.fi/api/v2/{fi}/{value}", timeout=12))
    except Exception:  # noqa: BLE001
        return parse_adsb(_get_json(f"https://api.adsb.lol/v2/{lol}/{value}", timeout=12))


FLIGHT_NUMBER = re.compile(r"^[A-Z0-9]{2}\d{1,4}[A-Z]?$")      # a ticket's flight number: BA117, U28001


@ttl_cache(30)
def find_aircraft(text: str) -> pd.DataFrame:
    """Aircraft in the air anywhere that match a flight number (BA117), a callsign (BAW117), a registration
    (G-XLEA) or a 24-bit address. A flight number is first turned into the airline's callsign."""
    typed = str(text or "").strip().upper()
    q = _compact(typed)
    if _offline() or not 3 <= len(q) <= 9:
        return pd.DataFrame()
    asks = [("callsign", q)]
    if FLIGHT_NUMBER.match(q):
        icao = _compact(flight_route(q).get("callsign"))
        if icao and icao != q:
            asks.insert(0, ("callsign", icao))
    if re.fullmatch(r"[0-9A-F]{6}", q) and not q.isdigit():
        asks.append(("hex", q.lower()))
    if len(q) >= 4:
        asks.append(("registration", typed if re.fullmatch(r"[A-Z0-9-]{4,9}", typed) else q))
    frames = []
    for i, (kind, value) in enumerate(asks):
        if i:
            time.sleep(0.4)   # the community feeds ask for about one request a second
        df = _safe(lambda kind=kind, value=value: _adsb_lookup(kind, value))
        if isinstance(df, pd.DataFrame) and len(df):
            frames.append(df.assign(via="search"))
    return pd.concat(frames, ignore_index=True).drop_duplicates("hex") if frames else pd.DataFrame()


@ttl_cache(30)
def aircraft_by_address(hex_code: str) -> dict:
    """The latest row for one aircraft, wherever it is: keeps a picked aircraft on the map after it has left
    the view. {} when no receiver hears it."""
    code = str(hex_code or "").strip().lower()
    if _offline() or not re.fullmatch(r"[0-9a-f]{6}", code):
        return {}
    df = _safe(lambda: _adsb_lookup("hex", code))
    return df.assign(via="search").iloc[0].to_dict() if isinstance(df, pd.DataFrame) and len(df) else {}


@ttl_cache(120)
def find_ships(text: str) -> pd.DataFrame:
    """Ships anywhere whose name starts with the text (or whose radio number does), most recently heard
    first, with the place each is near."""
    q = " ".join(str(text or "").upper().split())
    if _offline() or not 3 <= len(q) <= 30 or not re.fullmatch(r"[A-Z0-9 .'&-]+", q):
        return pd.DataFrame()
    raw = _safe(lambda: _get_json(f"{OPENWATERS}/vessels", params={"q": q, "kind": "vessel"}, timeout=15,
                                  headers=map_agent()))
    if not isinstance(raw, dict):
        return pd.DataFrame()
    df = parse_openwaters(raw)
    near = {(f.get("properties") or {}).get("mmsi") or f.get("id"): (f.get("properties") or {}).get("near") or ""
            for f in raw.get("features") or []}
    return df.assign(near=df["mmsi"].map(near).fillna("")) if len(df) else df


def nearby(df: pd.DataFrame, lat: float, lon: float, nm: float = 30.0) -> pd.DataFrame:
    """Rows of `df` (aircraft or ships) within `nm` nautical miles of a point, nearest first."""
    if df is None or not len(df):
        return pd.DataFrame()
    d = df.assign(distance_nm=[distance_nm(lat, lon, a, b) for a, b in zip(df["lat"], df["lon"])])
    return d[d["distance_nm"] <= nm].sort_values("distance_nm").reset_index(drop=True)


def site_activity(site_rows: pd.DataFrame, ship_rows: pd.DataFrame, nm: float = 30.0) -> pd.DataFrame:
    """Ships within `nm` of each site right now: how many, how many tankers, how many of those are waiting."""
    if site_rows is None or not len(site_rows) or ship_rows is None or not len(ship_rows):
        return pd.DataFrame(columns=["name", "kind", "ships", "tankers", "waiting"])
    rows = []
    for s in site_rows.to_dict("records"):
        near = nearby(ship_rows, s["lat"], s["lon"], nm)
        if not len(near):
            continue
        tank = near[near["class"] == "Tanker"]
        rows.append({"name": s["name"], "kind": s["kind"], "ships": len(near), "tankers": len(tank),
                     "waiting": int(tank["status"].isin(["at anchor", "moored"]).sum()) if len(tank) else 0})
    out = pd.DataFrame(rows, columns=["name", "kind", "ships", "tankers", "waiting"])
    return out.sort_values(["tankers", "ships"], ascending=False).reset_index(drop=True)
