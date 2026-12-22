"""The World Map's whole-world feeds: ships from Open Waters AIS map tiles, aircraft from OpenSky plus the
community feeds around the busiest areas, the background loader that keeps both fresh, and the command that
stores the one account and tests the feeds. No test touches the network."""
from __future__ import annotations

import math
import struct
import time
from datetime import datetime, timezone

import pandas as pd
import pytest

from invterm.terminal import worldmap as M


# --------------------------------------------------------------------------- a tiny vector-tile writer
def _vi(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _zz(n: int) -> int:
    return (n << 1) ^ (n >> 63)


def _msg(field: int, payload: bytes) -> bytes:
    return _vi((field << 3) | 2) + _vi(len(payload)) + payload


def _val(v) -> bytes:
    if isinstance(v, bool):
        return _vi((7 << 3) | 0) + _vi(int(v))
    if isinstance(v, str):
        return _msg(1, v.encode())
    if isinstance(v, float):
        return _vi((3 << 3) | 1) + struct.pack("<d", v)
    return _vi((4 << 3) | 0) + _vi(v) if v >= 0 else _vi((6 << 3) | 0) + _vi(_zz(v))


def make_tile(ships: list[dict], layer: str = "vessels", extent: int = 4096) -> bytes:
    """Ships as {"id", "px", "py", **properties} -> the bytes of a Mapbox vector tile with one layer."""
    keys, vals, feats = [], [], b""
    for s in ships:
        tags = []
        for k, v in s.items():
            if k in ("id", "px", "py"):
                continue
            if k not in keys:
                keys.append(k)
            vals.append(v)
            tags += [keys.index(k), len(vals) - 1]
        geom = [(1 << 3) | 1, _zz(s["px"]), _zz(s["py"])]
        feat = (_vi((1 << 3) | 0) + _vi(s["id"]) + _msg(2, b"".join(_vi(t) for t in tags))
                + _vi((3 << 3) | 0) + _vi(1) + _msg(4, b"".join(_vi(g) for g in geom)))
        feats += _msg(2, feat)
    body = (_msg(1, layer.encode()) + feats + b"".join(_msg(3, k.encode()) for k in keys)
            + b"".join(_msg(4, _val(v)) for v in vals) + _vi((5 << 3) | 0) + _vi(extent) + _vi((15 << 3) | 0) + _vi(2))
    return _msg(3, body)


def test_vessel_tile_is_read_back_into_ships_with_positions():
    tile = make_tile([
        {"id": 538004111, "px": 1024, "py": 2048, "name": "LUCKY PIONEER", "type": 89, "sog": 12.8, "cog": 143.8,
         "nav_status": 0, "flag": "MH", "length": 330, "beam": 60, "age_s": 125, "kind": "vessel"},
        {"id": 228463800, "px": 0, "py": 0, "name": "WADI AL SAIL", "type": 84, "sog": 0.0, "nav_status": 1,
         "to_bow": 235, "to_stern": 65, "age_s": 7200}])
    rows = M.decode_vessel_tile(tile, 3, 5, 3)
    assert [r["mmsi"] for r in rows] == [538004111, 228463800]      # the feature id is the ship's radio number
    a, b = rows
    assert a["lon"] == pytest.approx(45 + 45 / 4) and b["lon"] == pytest.approx(45.0)   # tile 5 of 8 starts at 45 E
    top = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * 3 / 8))))
    assert b["lat"] == pytest.approx(top) and 0 < a["lat"] < top     # row 3 runs from about 41 N down to the equator
    assert a["name"] == "LUCKY PIONEER" and a["sog"] == pytest.approx(12.8) and a["type"] == 89
    df = M.tile_frame(rows)
    r = df.set_index("mmsi").loc[538004111]
    assert (r["class"], r["status"], r["flag_code"], r["length_m"], r["age_min"]) == ("Tanker", "under way", "MH", 330, 2)
    assert df.set_index("mmsi").loc[228463800, "length_m"] == 300    # bow plus stern when no length is given
    assert df.set_index("mmsi").loc[228463800, "status"] == "at anchor"
    assert M.decode_vessel_tile(make_tile([{"id": 1, "px": 5, "py": 5}], layer="stations"), 3, 0, 0) == []
    assert M.decode_vessel_tile(b"", 3, 0, 0) == [] and M.tile_frame([]).empty


FEATURE = {"type": "Feature", "id": 538004111, "geometry": {"type": "Point", "coordinates": [56.967, 24.922]},
           "properties": {"beam": 60, "callsign": "V7VF7", "cog": 147.4, "destination": "LKGAL ", "draught": 11,
                          "eta": "12-18 22:00", "flag": "MH", "heading": 149, "imo": 9530228, "kind": "vessel",
                          "length": 330, "mmsi": 538004111, "name": "LUCKY PIONEER", "nav_status": 0,
                          "near": "Al Batinah North, Oman", "seen": "2026-12-06T17:51:26Z", "sog": 12.8, "type": 89,
                          "particulars": {"ship_type": "oil tanker", "year_built": 2011, "deadweight": 296971,
                                          "gross_tonnage": 157048, "registry": "Marshall Islands"}}}


def test_open_waters_list_and_one_ship_record():
    now = datetime(2026, 12, 6, 18, 0, tzinfo=timezone.utc).timestamp()
    df = M.parse_openwaters({"features": [FEATURE, {"geometry": None, "properties": {"mmsi": 2}},
                                          {"geometry": {"coordinates": [1.0, 2.0]}, "properties": {}}]}, now)
    assert len(df) == 1                                              # no position or no radio number: left out
    r = df.iloc[0]
    assert (r["name"], r["class"], r["destination"], r["draught_m"], r["imo"]) == ("LUCKY PIONEER", "Tanker", "LKGAL", 11, 9530228)
    assert (r["lat"], r["lon"], r["heading"], r["radio_callsign"]) == (24.922, 56.967, 147.4, "V7VF7")
    assert r["age_min"] == 9                                         # heard 8 minutes 34 seconds before `now`
    assert M.decode_ais_eta(r["eta_raw"], datetime(2026, 12, 6, tzinfo=timezone.utc)) == \
        datetime(2026, 12, 18, 22, 0, tzinfo=timezone.utc)
    assert M.decode_ais_eta("11-05 22:00", datetime(2026, 12, 6, tzinfo=timezone.utc)) is None   # a month stale
    assert M.decode_ais_eta("soon", datetime(2026, 12, 6, tzinfo=timezone.utc)) is None
    rec = M.parse_ship_record(FEATURE, now)
    assert (rec["built"], rec["deadweight_t"], rec["ship_type"], rec["near"]) == \
        (2011, 296971, "oil tanker", "Al Batinah North, Oman")
    assert rec["destination"] == "LKGAL" and rec["flag_code"] == "MH"
    assert M.parse_ship_record({}) == {} and M.parse_ship_record({"properties": {"mmsi": 1}, "geometry": None}) == {}
    assert M.parse_openwaters({}).empty and M.parse_openwaters(None).empty


def test_flag_from_radio_number_or_two_letter_code():
    assert M.flag_of(538004111, "MH") == "Marshall Islands" and M.flag_of(None, "pa") == "Panama"
    assert M.flag_of(999000111, "LR") == "Liberia"      # radio number not in the short list: the code decides
    assert M.flag_of(999000111, "XX") == "XX" and M.flag_of(999000111, None) == "" and M.flag_of(12, float("nan")) == ""
    assert M.flag_of(538004111.0) == "Marshall Islands"                # a radio number that arrived as a float


# --------------------------------------------------------------------------- the background loader
def _frame(*ids, **extra):
    return pd.DataFrame([{"hex": i, **extra} for i in ids])


def test_feed_keeps_the_preferred_row_and_survives_a_failing_part():
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("down")
        return _frame("a", "b", via="typed")

    feed = M.Feed("t", lambda: [("one", "typed", flaky), ("two", "wide", lambda: _frame("b", "c", "", via="wide")),
                                ("two", "same", lambda: None)],
                  "hex", every=60, keep=60, background=False)
    assert feed.frame()[0].empty and feed.frame()[1]["answered"] == 0   # nothing asked yet, and it does not wait
    feed.sweep()
    df, info = feed.frame()
    assert list(df["hex"]) == ["a", "b", "c"]                # the row without an id is dropped
    assert df.set_index("hex").loc["b", "via"] == "typed"   # the earlier part wins where two hold the same aircraft
    assert (info["parts"], info["answered"], info["failed"], info["loading"]) == (3, 2, [], False)
    feed.sweep()                                             # the first part now fails: its last answer is kept
    df, info = feed.frame()
    assert list(df["hex"]) == ["a", "b", "c"] and info["failed"] == ["typed"]
    feed.keep = 0.0                                          # ... until it is too old to show
    time.sleep(0.01)
    assert feed.frame()[0].empty


def test_feed_loads_in_the_background_and_waits_only_for_the_first_pass():
    def slow():
        time.sleep(0.15)
        return _frame("a")

    feed = M.Feed("bg", lambda: [("x", "p", slow)], "hex", every=30, keep=60, idle=0.5)
    t = time.time()
    df, info = feed.frame(wait=5.0)                          # first look: waits for the first pass, not 5 seconds
    assert list(df["hex"]) == ["a"] and time.time() - t < 2 and not info["loading"]
    t = time.time()
    assert len(feed.frame(wait=5.0)[0]) == 1 and time.time() - t < 0.1   # after that it answers at once
    feed._thread.join(3)
    assert not feed._thread.is_alive()                       # and the work stops when nobody is looking


def test_lanes_run_side_by_side_with_a_pause_inside_each():
    seen = []

    def part(name):
        def run():
            seen.append((name, time.time()))
            return _frame(name)
        return run

    feed = M.Feed("lanes", lambda: [("a", "a1", part("a1")), ("b", "b1", part("b1")), ("a", "a2", part("a2"))],
                  "hex", every=60, keep=60, gaps={"a": 0.12}, background=False)
    feed.sweep()
    at = dict(seen)
    assert at["a2"] - at["a1"] >= 0.11 and abs(at["b1"] - at["a1"]) < 0.08
    assert sorted(feed.frame()[0]["hex"]) == ["a1", "a2", "b1"]


# --------------------------------------------------------------------------- aircraft, whole world
class _Resp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body or {}, headers or {}

    def json(self):
        return self._body


STATES = {"states": [["4ca123", "RYR1  ", "Ireland", 0, 0, -6.2, 53.4, 10000, False, 200, 90, 0, None, 0, "1234"],
                     ["a1b2c3", "N1     ", "United States", 0, 0, -74.0, 40.6, None, True, 0, 0, 0, None, 0, None]]}


@pytest.fixture()
def online(settings, monkeypatch):
    from invterm.terminal import security

    security._CACHE.clear()                     # answers remembered by earlier tests must not leak in
    monkeypatch.setattr(M, "_offline", lambda: False)
    monkeypatch.setattr(M, "_OPENSKY", {"token": None, "token_until": 0.0, "at": 0.0, "rows": 0, "note": "", "left": None})
    return monkeypatch


def _account(monkeypatch):
    from invterm import config

    monkeypatch.setenv("INVTERM_OPENSKY_CLIENT_ID", "me-api-client")
    monkeypatch.setenv("INVTERM_OPENSKY_CLIENT_SECRET", "s3cret")
    config.reset_settings_cache()


def test_opensky_without_an_account_sends_no_pass_and_reads_the_allowance(online):
    import requests

    got = {}

    def fake_get(url, headers=None, timeout=None):
        got["url"], got["headers"] = url, headers
        return _Resp(200, STATES, {"X-Rate-Limit-Remaining": "396"})

    online.setattr(requests, "get", fake_get)
    online.setattr(requests, "post", lambda *a, **k: pytest.fail("no account: no pass should be asked for"))
    assert M.opensky_login() is None and M.opensky_token() is None
    df = M.opensky_fetch()
    assert got["url"] == M.OPENSKY_API and "Authorization" not in got["headers"]
    assert len(df) == 2 and M._OPENSKY["left"] == 396 and M._OPENSKY["note"] == ""
    part = M._opensky_part()
    assert list(part["hex"]) == ["4ca123"] and set(part["via"]) == {"OpenSky"}     # the one on the ground is left out
    assert M._opensky_part() is None            # asked a moment ago: no second request, no credit spent


def test_opensky_account_gets_a_pass_and_renews_it_once_when_refused(online):
    import requests

    _account(online)
    posts, gets = [], []

    def fake_post(url, timeout=None, data=None):
        posts.append((url, dict(data)))
        return _Resp(200, {"access_token": f"tok{len(posts)}", "expires_in": 1800})

    def fake_get(url, headers=None, timeout=None):
        gets.append(headers.get("Authorization"))
        return _Resp(401) if len(gets) == 1 else _Resp(200, STATES, {"X-Rate-Limit-Remaining": "3996"})

    online.setattr(requests, "post", fake_post)
    online.setattr(requests, "get", fake_get)
    assert M.opensky_login() == ("me-api-client", "s3cret")
    assert len(M.opensky_fetch()) == 2
    assert posts[0] == (M.OPENSKY_TOKEN_URL, {"grant_type": "client_credentials", "client_id": "me-api-client",
                                              "client_secret": "s3cret"})
    assert gets == ["Bearer tok1", "Bearer tok2"] and len(posts) == 2      # refused once, renewed, asked again
    assert M.opensky_token() == "tok2" and len(posts) == 2                 # and the pass is reused after that
    assert M.OPENSKY_GAP[True] < M.OPENSKY_GAP[False]                      # an account is asked more often


def test_opensky_says_why_it_gave_nothing(online):
    import requests

    online.setattr(requests, "get", lambda *a, **k: _Resp(429))
    with pytest.raises(RuntimeError):
        M.opensky_fetch()
    assert "allowance without an account is used up" in M._OPENSKY["note"]

    def boom(*a, **k):
        raise requests.ConnectionError("no route to opensky secret=abc")

    online.setattr(requests, "get", boom)
    with pytest.raises(RuntimeError) as err:
        M.opensky_fetch()
    assert "secret" not in str(err.value) and M._OPENSKY["note"] == "OpenSky Network did not answer"
    _account(online)
    online.setattr(requests, "post", lambda *a, **k: _Resp(401, {"error": "invalid_client"}))
    assert M.opensky_token() is None and "did not accept" in M._OPENSKY["note"]


def test_world_aircraft_merges_typed_areas_military_and_the_whole_world(online):
    typed = M.parse_adsb({"ac": [
        {"hex": "4ca123", "flight": "RYR1", "t": "B738", "lat": 53.4, "lon": -6.2, "alt_baro": 33000, "gs": 440},
        {"hex": "abc999", "flight": "N650GD", "t": "GLF6", "lat": 51.0, "lon": -1.0, "alt_baro": 41000, "gs": 480},
        {"hex": "ddd000", "flight": "TAXI1", "t": "A320", "lat": 51.5, "lon": -0.4, "alt_baro": "ground"}]})
    mil = M.parse_adsb({"ac": [{"hex": "ae1234", "flight": "RCH101", "t": "C17", "lat": 38.0, "lon": -77.0,
                                "alt_baro": 30000, "dbFlags": 1}]})
    asked = []

    def circle(feed, lat, lon):
        asked.append(feed)
        if feed == "adsb.lol" and lat == M.HUBS[0][1]:
            raise RuntimeError("429")                    # one feed refuses: the other is asked for that area
        return typed

    online.setattr(M, "_adsb_circle", circle)
    online.setattr(M, "_military_part", lambda: mil.assign(via="military list"))
    online.setattr(M, "opensky_fetch", lambda: M.parse_opensky(STATES))
    online.setattr(M, "_PLANES", M.Feed("planes", M._world_plane_jobs, "hex", every=60, keep=60, background=False))
    jobs = M._world_plane_jobs()
    assert [j[1] for j in jobs][0] == "military" and jobs[-1][1] == "opensky" and len(jobs) == len(M.HUBS) + 2
    assert {j[0] for j in jobs} == {"adsb.lol", "adsb.fi", "opensky"}
    M._PLANES.sweep()
    df, info = M.world_aircraft()
    rows = df.set_index("hex")
    assert set(rows.index) == {"ae1234", "4ca123", "abc999"}          # nothing on the ground, nobody twice
    assert rows.loc["4ca123", "type"] == "B738"                       # the typed row wins over OpenSky's bare one
    assert rows.loc["abc999", "class"] == "Business jet" and rows.loc["ae1234", "class"] == "Military"
    assert (info["opensky"], info["typed"], info["account"], info["areas"]) == (0, 3, False, len(M.HUBS))
    assert asked.count("adsb.fi") == asked.count("adsb.lol")          # the refused area was asked again elsewhere
    assert len(M.HUBS) == len({name for name, _, _ in M.HUBS}) >= 30
    assert all(-60 <= lat <= 70 and -180 <= lon <= 180 for _, lat, lon in M.HUBS)
    canada = [n for n, lat, lon in M.HUBS if lat >= 44 and -141 <= lon <= -52]     # owner: "don't show much around
    assert len(canada) >= 8 and {"Winnipeg", "Halifax", "Newfoundland"} <= set(canada)   # Greenland and Canada"
    assert {"Iceland", "Greenland west coast", "Fairbanks"} <= {n for n, _, _ in M.HUBS}


# --------------------------------------------------------------------------- ships, whole world and one region
def test_world_ships_reads_tiles_by_kind_and_region_ships_stays_inside_the_free_box(online):
    asked = []

    def tile(codes, x, y):
        asked.append((codes, x, y))
        if (x, y) != (5, 3):
            return pd.DataFrame()
        cls = {"80-89": 84, "70-79": 71, "60-69": 60}[codes]
        return M.tile_frame([{"mmsi": 500000000 + cls, "lat": 25.0, "lon": 56.0, "name": f"SHIP {cls}", "type": cls}])

    online.setattr(M, "_tile_part", tile)
    online.setattr(M, "_SHIPS", {c: M.Feed(c, lambda codes=codes: M._ship_tile_jobs(codes), "mmsi", every=60, keep=60,
                                           background=False) for c, codes in M.SHIP_CODES.items()})
    for f in M._SHIPS.values():
        f.sweep()
    assert len(M._ship_tile_jobs("80-89")) == 8 * len(M.SHIP_TILE_ROWS) == 40    # the whole world bar the polar rows
    assert {c for c, _, _ in asked} == {"80-89", "70-79", "60-69"}
    for which, want in (("Tankers only", ["Tanker"]), ("Tankers and cargo", ["Cargo", "Tanker"]),
                        ("All ships", ["Cargo", "Passenger", "Tanker"])):
        df, src, note = M.ships("World", which)
        assert sorted(df["class"]) == want and "Open Waters" in src and note == ""
        assert str(df["mmsi"].dtype) == "Int64"

    seen = []

    def get_json(url, params=None, timeout=20, headers=None):
        seen.append((url, params, headers))
        return {"features": [FEATURE]}

    online.setattr(M, "_get_json", get_json)
    online.setattr(M, "baltic_ships", lambda: pd.DataFrame())
    df, src, note = M.ships("Strait of Hormuz and the Gulf", "Tankers and cargo")
    assert len(df) == 1 and note == "" and df.iloc[0]["destination"] == "LKGAL"     # one ship, though both boxes hold it
    assert len(seen) == 2 and all(u == f"{M.OPENWATERS}/vessels" for u, _, _ in seen)
    for _, params, headers in seen:
        lo, west, hi, east = map(float, params["bbox"].split(","))
        assert (hi - lo) * (east - west) <= 100 and params["type"] == "60-89"     # within the area answered for free
        assert headers["User-Agent"].startswith("invterm/")
    M.region_ships("Suez and the Red Sea", True)
    assert "type" not in seen[-1][1]                                   # asked for all ships: no kind filter

    local = M.tile_frame([{"mmsi": 230000001, "lat": 60.1, "lon": 25.0, "name": "FINN", "type": 80}])
    online.setattr(M, "baltic_ships", lambda: local)
    df, src, _ = M.ships("Baltic and Gulf of Finland", "All ships")
    assert set(df["name"]) == {"FINN", "LUCKY PIONEER"} and src.startswith("Digitraffic")


def test_the_app_names_itself_without_personal_details_unless_told(settings, monkeypatch):
    from invterm import config

    assert M.map_agent()["User-Agent"] == "invterm/0.1.0 (personal use; contact not set)"
    monkeypatch.setenv("INVTERM_MAP_CONTACT", "me@example.org")
    config.reset_settings_cache()
    assert M.map_agent()["User-Agent"] == "invterm/0.1.0 (me@example.org)"
    monkeypatch.setenv("INVTERM_MAP_CONTACT", "two words\r\nX-Evil: 1")
    config.reset_settings_cache()
    assert "contact not set" in M.map_agent()["User-Agent"]            # nothing that could break out of the header


def test_one_ship_lookup_takes_only_a_radio_number(online):
    online.setattr(M, "_get_json", lambda url, **k: FEATURE if url.endswith("/vessels/538004111") else pytest.fail(url))
    assert M.ship_record(538004111.0)["built"] == 2011
    assert M.ship_record("../keys") == {} and M.ship_record(12) == {} and M.ship_record(None) == {}


# --------------------------------------------------------------------------- the page
def test_plane_note_says_what_the_picture_holds_and_lacks():
    from invterm.app.pages import bmap

    full = bmap.plane_note({"opensky": 9000, "typed": 6000, "areas": 33, "account": True})
    assert full.startswith("Aircraft: OpenSky Network for the whole world") and "account" not in full
    bare = bmap.plane_note({"opensky": 0, "areas": 33, "account": False, "loading": True, "answered": 4, "parts": 35,
                            "opensky_note": "OpenSky's daily allowance without an account is used up"})
    assert "allowance without an account is used up, so only the 33 busiest areas" in bare
    assert "free OpenSky account" in bare and "4 of 35 pieces" in bare
    assert "has not answered yet" in bmap.plane_note({"opensky": 0, "areas": 33, "account": True})
    assert bmap.plane_note({}) == ""


def test_ship_details_fill_the_blanks_and_ids_compare_safely(monkeypatch):
    from invterm.app.pages import bmap

    monkeypatch.setattr(M, "ship_record", lambda mmsi: M.parse_ship_record(FEATURE))
    row = {"mmsi": 538004111, "name": "LUCKY PIONEER", "class": "Tanker", "destination": "", "draught_m": None,
           "lat": 25.5, "lon": 57.5, "speed_kt": 13.1, "flag_code": "MH", "imo": float("nan")}
    r = bmap.ship_details(row)
    assert (r["destination"], r["draught_m"], r["built"], r["imo"]) == ("LKGAL", 11, 2011, 9530228)   # from its page
    assert (r["lat"], r["speed_kt"]) == (25.5, 13.1)                  # the live row keeps its own position and speed
    assert bmap._heard(1) == "just now" and bmap._heard(34) == "34 minutes ago" and bmap._heard(240) == "4 hours ago"
    assert bmap._heard(None) is None
    # an aircraft address can look like a number ("3e1234" reads as 3 x 10^1234); it must still match itself
    planes = pd.DataFrame([{"hex": "3e1234", "lat": 1.0, "lon": 2.0, "callsign": "X1"},
                           {"hex": "0012e3", "lat": 3.0, "lon": 4.0, "callsign": "X2"}])
    ships = pd.DataFrame([{"mmsi": pd.array([538004111], dtype="Int64")[0], "lat": 5.0, "lon": 6.0, "name": "S"}])
    for kind, ident, lat in (("plane", "3e1234", 1.0), ("plane", "0012e3", 3.0), ("ship", "538004111", 5.0)):
        sel = bmap.resolve({"kind": kind, "id": ident, "trail": []}, planes, ships, M.sites())
        assert sel and sel["lat"] == lat and not sel["gone"]
    world = [p for p in bmap.ship_points(M.tile_frame([{"mmsi": 538004111, "lat": 1.0, "lon": 2.0, "name": "LP",
                                                        "type": 89, "flag": "MH"}]))]
    assert world[0]["id"] == "538004111" and world[0]["sub"] == "Tanker · Marshall Islands"   # no destination yet


# --------------------------------------------------------------------------- the setup command
def test_map_setup_stores_the_account_and_contact_and_tests_the_feeds(settings, tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from invterm import cli, config

    env = tmp_path / ".env"
    env.write_text("INVTERM_FINNHUB_API_KEY=keep-me\nINVTERM_MAP_CONTACT=old@example.org\n")
    monkeypatch.setattr(config, "env_file", lambda: env)
    monkeypatch.setattr(M, "check_feeds", lambda: ["OpenSky Network (your account): 9,812 aircraft worldwide."])
    run = CliRunner()
    out = run.invoke(cli.app, ["map-setup"], input="my-client\ns3cret-value\nme@example.org\n")
    assert out.exit_code == 0, out.output
    text = env.read_text()
    assert "INVTERM_FINNHUB_API_KEY=keep-me" in text and text.count("INVTERM_MAP_CONTACT=") == 1
    assert "INVTERM_OPENSKY_CLIENT_ID=my-client" in text and "INVTERM_OPENSKY_CLIENT_SECRET=s3cret-value" in text
    assert "INVTERM_MAP_CONTACT=me@example.org" in text
    assert "s3cret-value" not in out.output and "9,812 aircraft" in out.output   # the secret is never echoed
    before = env.read_text()
    out = run.invoke(cli.app, ["map-setup"], input="\n\n")            # Enter at every question: nothing changes
    assert out.exit_code == 0 and env.read_text() == before and "Nothing changed" in out.output
    out = run.invoke(cli.app, ["map-setup"], input="\nnot an address\n")
    assert env.read_text() == before and "was not saved" in out.output
    out = run.invoke(cli.app, ["map-setup", "--check"])
    assert out.exit_code == 0 and env.read_text() == before and "9,812 aircraft" in out.output
    config.reset_settings_cache()


def test_check_feeds_reports_each_feed_in_plain_words(online):
    online.setattr(M, "opensky_fetch", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    M._OPENSKY["note"] = "OpenSky Network did not answer"
    online.setattr(M, "_adsb_circle", lambda feed, lat, lon: pd.DataFrame({"hex": ["a"] * 501}))
    online.setattr(M, "_tile_part", lambda codes, x, y: pd.DataFrame({"mmsi": range(100)}))
    lines = M.check_feeds()
    assert lines[0].startswith("OpenSky Network did not answer") and "busiest areas only" in lines[0]
    assert lines[1] == "adsb.lol: 501 aircraft around London." and lines[2].startswith("adsb.fi: 501")
    assert "300 tankers in three sample areas" in lines[3] and "personal use; contact not set" in lines[3]


# --------------------------------------------------------------------------- the same setup, inside the app
def test_setup_values_keep_only_what_is_usable():
    assert M.setup_values("", "", "") == ({}, [])
    values, problems = M.setup_values(" my-client ", " s3cret ", " me@example.org ")
    assert values == {"INVTERM_OPENSKY_CLIENT_ID": "my-client", "INVTERM_OPENSKY_CLIENT_SECRET": "s3cret",
                      "INVTERM_MAP_CONTACT": "me@example.org"} and problems == []
    assert M.setup_values("my-client", "", "")[0] == {} and "both" in M.setup_values("my-client", "", "")[1][0]
    assert M.setup_values("", "s3cret", "")[0] == {}
    bad, why = M.setup_values("my client", "s3\ncret", "not an address")
    assert bad == {} and len(why) == 2                       # nothing that could add a second line to .env
    assert M.setup_values("", "", "x@y.org\nINVTERM_OFFLINE=true")[0] == {}


def test_save_env_replaces_lines_and_refuses_anything_but_single_settings(settings, tmp_path, monkeypatch):
    from invterm import config

    env = tmp_path / ".env"
    env.write_text("INVTERM_FINNHUB_API_KEY=keep\nINVTERM_MAP_CONTACT=old@example.org\n")
    monkeypatch.setattr(config, "env_file", lambda: env)
    config.save_env({"INVTERM_MAP_CONTACT": "new@example.org"})
    assert env.read_text() == "INVTERM_FINNHUB_API_KEY=keep\nINVTERM_MAP_CONTACT=new@example.org\n"
    assert oct(env.stat().st_mode)[-3:] == "600"
    for bad in ({"PATH": "x"}, {"INVTERM_MAP_CONTACT": "a\nINVTERM_OFFLINE=true"}):
        with pytest.raises(ValueError):
            config.save_env(bad)
    assert env.read_text().count("\n") == 2
    config.reset_settings_cache()


def test_key_window_in_the_app_saves_tests_and_never_shows_the_secret(settings, tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    from invterm import config

    env = tmp_path / ".env"
    monkeypatch.setattr(config, "env_file", lambda: env)
    monkeypatch.setattr(M, "check_feeds", lambda: ["OpenSky Network (your account): 9,812 aircraft worldwide."])
    forgot = []
    monkeypatch.setattr(M, "forget_opensky", lambda: forgot.append(1))
    script = "from invterm.app import ui\nui.apply_theme()\nui.request_open('mapsetup', {})\nui.open_pending()"
    at = AppTest.from_string(script, default_timeout=60)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    shown = " ".join(m.value for m in at.markdown) + " ".join(c.value for c in at.caption)
    assert "create an API client" in shown and "No OpenSky account is saved yet" in shown
    at.text_input(key="map_setup_cid").set_value("my-client")
    at.text_input(key="map_setup_secret").set_value("s3cret-value")
    at.text_input(key="map_setup_contact").set_value("me@example.org")
    at.button[0].click().run()
    assert not at.exception, [e.value for e in at.exception]
    text = env.read_text()
    assert "INVTERM_OPENSKY_CLIENT_ID=my-client" in text and "INVTERM_OPENSKY_CLIENT_SECRET=s3cret-value" in text
    assert "INVTERM_MAP_CONTACT=me@example.org" in text and forgot == [1]
    page = " ".join(m.value for m in at.markdown) + " ".join(s.value for s in at.success)
    assert "9,812 aircraft worldwide" in page and "client secret" in page and "s3cret-value" not in page
    # a half-filled form saves nothing and says why, and still tests the feeds
    before = env.read_text()
    at2 = AppTest.from_string(script, default_timeout=60)
    at2.run()
    at2.text_input(key="map_setup_cid").set_value("only-the-id")
    at2.button[0].click().run()
    assert env.read_text() == before and any("both" in w.value for w in at2.warning)
    config.reset_settings_cache()


def test_map_page_offers_the_key_button_until_an_account_is_saved(settings, monkeypatch):
    from streamlit.testing.v1 import AppTest

    from invterm import config

    script = "from invterm.app import ui\nui.start_run('bmap')\nfrom invterm.app.pages import bmap\nbmap.render()"
    at = AppTest.from_string(script, default_timeout=90)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    labels = [b.label for b in at.button]
    assert "Add your OpenSky key" in labels and any(l.startswith("Add your OpenSky key (free)") for l in labels)
    at.button(key="bmap_setup").click().run()
    assert at.session_state["_open"][0] == "mapsetup" or any("API client" in m.value for m in at.markdown)
    monkeypatch.setenv("INVTERM_OPENSKY_CLIENT_ID", "me")
    monkeypatch.setenv("INVTERM_OPENSKY_CLIENT_SECRET", "s")
    config.reset_settings_cache()
    at = AppTest.from_string(script, default_timeout=90)
    at.run()
    labels = [b.label for b in at.button]
    assert "Map keys and feed test" in labels and not any(l.startswith("Add your OpenSky key") for l in labels)
    config.reset_settings_cache()


# --------------------------------------------------------------------------- finding one flight or ship
SKY = M.parse_adsb({"ac": [
    {"hex": "40688b", "flight": "BAW3G   ", "r": "G-XLEA", "t": "A388", "desc": "AIRBUS A-380-800", "lat": 25.7,
     "lon": -80.3, "alt_baro": 7400, "gs": 262},
    {"hex": "400aaa", "flight": "BAW117", "r": "G-STBA", "t": "B77W", "lat": 52.0, "lon": -20.0, "alt_baro": 36000},
    {"hex": "400bbb", "flight": "BAW1170", "r": "G-EUUA", "t": "A320", "lat": 51.0, "lon": 0.0, "alt_baro": 9000},
    {"hex": "4ca123", "flight": "RYR1", "r": "EI-DCL", "t": "B738", "lat": 53.4, "lon": -6.2, "alt_baro": 33000}]})
SEA = M.tile_frame([{"mmsi": 257000001, "lat": 59.0, "lon": 10.0, "name": "FRONT ALTAIR", "type": 80},
                    {"mmsi": 538004111, "lat": 25.0, "lon": 57.0, "name": "LUCKY PIONEER", "type": 89, "imo": 9530228},
                    {"mmsi": 311000001, "lat": 1.2, "lon": 103.9, "name": "SEA FRONTIER", "type": 70}])


def test_search_local_matches_callsign_registration_address_and_ship_names():
    planes, ships = M.search_local("baw117", SKY, SEA)
    assert list(planes["callsign"]) == ["BAW117", "BAW1170"] and ships.empty        # the exact flight comes first
    assert list(M.search_local("g-xlea", SKY, SEA)[0]["hex"]) == ["40688b"]         # registration, hyphen or not
    assert list(M.search_local("GXLEA", SKY, SEA)[0]["hex"]) == ["40688b"]
    assert list(M.search_local("4CA123", SKY, SEA)[0]["callsign"]) == ["RYR1"]      # the aircraft's address
    assert len(M.search_local("BAW", SKY, SEA)[0]) == 3                             # an airline's three letters
    assert list(M.search_local("front", SKY, SEA)[1]["name"]) == ["FRONT ALTAIR", "SEA FRONTIER"]   # starts-with first
    assert list(M.search_local("538004111", SKY, SEA)[1]["name"]) == ["LUCKY PIONEER"]
    assert list(M.search_local("9530228", SKY, SEA)[1]["name"]) == ["LUCKY PIONEER"]  # IMO number
    for nothing in ("", "b", "zzzz"):
        a, b = M.search_local(nothing, SKY, SEA)
        assert a.empty and b.empty
    a, b = M.search_local("baw", pd.DataFrame(), pd.DataFrame())
    assert a.empty and b.empty
    # the world view's ships carry no IMO number and no destination at all: searching them must still work
    bare = M.tile_frame([{"mmsi": 257000001, "lat": 59.0, "lon": 10.0, "name": "FRONT ALTAIR", "type": 80}])
    assert bare["imo"].isna().all() and list(M.search_local("front alt", SKY, bare)[1]["name"]) == ["FRONT ALTAIR"]
    mixed = bare.assign(mmsi=pd.array([257000001], dtype="Int64"), imo=float("nan"), name=[None])
    assert M.search_local("257000001", SKY, mixed)[1].shape[0] == 1 and M.search_local("front", SKY, mixed)[1].empty


def test_find_aircraft_turns_a_flight_number_into_the_callsign_and_asks_politely(online):
    asked = []

    def lookup(kind, value):
        asked.append((kind, value))
        if (kind, value) == ("callsign", "BAW117"):
            return SKY[SKY["hex"] == "400aaa"]
        if (kind, value) in (("registration", "G-XLEA"), ("hex", "40688b")):
            return SKY[SKY["hex"] == "40688b"]
        if value == "BOOM":
            raise RuntimeError("down")
        return pd.DataFrame()

    online.setattr(M, "_adsb_lookup", lookup)
    online.setattr(M, "flight_route", lambda cs: {"callsign": "BAW117"} if cs == "BA117" else {})
    online.setattr(M.time, "sleep", lambda s: None)
    df = M.find_aircraft("ba 117")
    assert list(df["hex"]) == ["400aaa"] and set(df["via"]) == {"search"}
    assert asked[:2] == [("callsign", "BAW117"), ("callsign", "BA117")]      # the airline's callsign is asked first
    asked.clear()
    assert list(M.find_aircraft("g-xlea")["registration"]) == ["G-XLEA"]
    assert ("registration", "G-XLEA") in asked and not any(k == "hex" for k, _ in asked)
    asked.clear()
    assert list(M.find_aircraft("40688B")["hex"]) == ["40688b"] and ("hex", "40688b") in asked
    assert M.find_aircraft("boom").empty                                     # a feed that is down finds nothing
    asked.clear()
    for bad in ("", "ab", "../../etc/passwd", "WAYTOOLONGTEXT"):
        assert M.find_aircraft(bad).empty
    assert all("/" not in v and "." not in v for _, v in asked)              # nothing typed can change the address
    assert M.aircraft_by_address("40688b")["callsign"] == "BAW3G"
    assert M.aircraft_by_address("zzzzzz") == {} and M.aircraft_by_address("../x") == {}


def test_find_ships_asks_by_name_and_keeps_where_each_is(online):
    seen = {}

    def get_json(url, params=None, timeout=20, headers=None):
        seen.update(url=url, params=params)
        return {"features": [FEATURE]}

    online.setattr(M, "_get_json", get_json)
    df = M.find_ships("  lucky   pio ")
    assert seen == {"url": f"{M.OPENWATERS}/vessels", "params": {"q": "LUCKY PIO", "kind": "vessel"}}
    assert df.iloc[0]["name"] == "LUCKY PIONEER" and df.iloc[0]["near"] == "Al Batinah North, Oman"
    seen.clear()
    for bad in ("ab", "x" * 40, "DROP;TABLE", "a/b/c"):
        assert M.find_ships(bad).empty
    assert seen == {}


def test_search_results_table_follow_and_the_no_match_note(monkeypatch):
    from invterm.app.pages import bmap

    monkeypatch.setattr(M, "find_aircraft", lambda text: SKY[SKY["hex"] == "40688b"].assign(via="search"))
    monkeypatch.setattr(M, "find_ships", lambda text: M.parse_openwaters({"features": [FEATURE]}).assign(near="Oman"))
    monkeypatch.setattr(M, "flight_route", lambda cs: {})
    found = bmap.search("baw", SKY, SEA)
    assert len(found["planes"]) == 3 and len(found["ships"]) == 1         # the map's own matches and the world's, once each
    table, idents = bmap.result_rows(found)
    assert idents[0] == ("plane", "40688b") or ("plane", "40688b") in idents
    assert idents[-1] == ("ship", "538004111") and table.iloc[-1]["Where"] == "Oman"
    assert table.iloc[0]["Found"].startswith("✈ ") and "ft" in table.iloc[0]["Where"]
    # the picked aircraft is not in this view: it is fetched by its address and stays on the map
    monkeypatch.setattr(M, "aircraft_by_address", lambda h: SKY[SKY["hex"] == h].iloc[0].to_dict() if h == "40688b" else {})
    monkeypatch.setattr(M, "ship_record", lambda m: M.parse_ship_record(FEATURE) if str(m) == "538004111" else {})
    here = SKY[SKY["hex"] == "4ca123"]
    planes, ships = bmap.follow({"kind": "plane", "id": "40688b"}, here, SEA.iloc[0:1])
    assert list(planes["hex"]) == ["4ca123", "40688b"] and len(ships) == 1
    planes, ships = bmap.follow({"kind": "plane", "id": "4ca123"}, here, SEA.iloc[0:1])
    assert len(planes) == 1                                                # already in view: nothing is fetched
    planes, ships = bmap.follow({"kind": "ship", "id": "538004111"}, pd.DataFrame(), pd.DataFrame())
    assert list(ships["name"]) == ["LUCKY PIONEER"] and list(ships.columns) == bmap.SHIP_COLUMNS
    sel = bmap.resolve({"kind": "ship", "id": "538004111", "trail": []}, planes, ships, M.sites())
    assert sel and sel["label"] == "LUCKY PIONEER"
    assert bmap.follow({"kind": "plane", "id": "ffffff"}, here, SEA)[0] is here   # nobody hears it: left as it is
    assert bmap.follow(None, here, SEA) == (here, SEA) and bmap.follow({"kind": "site", "id": "x"}, here, SEA)[0] is here
    route = {"airline": "British Airways", "callsign": "BAW117", "origin": {"city": "London", "name": "Heathrow"},
             "destination": {"city": "New York", "name": "JFK"}}
    note = bmap.no_match_note({"q": "ba117", "route": route})
    assert "BA117 is British Airways flight from London to New York" in note and "type BAW" in note
    assert "Try a flight number" in bmap.no_match_note({"q": "zz", "route": {}})


def test_typing_in_the_search_box_selects_the_one_match(settings, monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setattr(M, "world_aircraft", lambda wait=0.0: (SKY.assign(via="OpenSky"), {"areas": 33, "opensky": 4}))
    monkeypatch.setattr(M, "ships", lambda region, which="Tankers and cargo": (SEA, "Open Waters AIS", ""))
    monkeypatch.setattr(M, "find_aircraft", lambda text: pd.DataFrame())
    monkeypatch.setattr(M, "find_ships", lambda text: pd.DataFrame())
    script = "from invterm.app import ui\nui.start_run('bmap')\nfrom invterm.app.pages import bmap\nbmap.render()"
    at = AppTest.from_string(script, default_timeout=90)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    at.text_input(key="bmap_find").set_value("g-xlea").run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.session_state["bmap_sel"]["id"] == "40688b" and at.session_state["bmap_sel"]["origin"] == "table"
    assert "✈ BAW3G" in " ".join(m.value for m in at.markdown)             # its panel is open beside the map
    at.text_input(key="bmap_find").set_value("baw").run()                  # several: listed, the pick is kept
    assert not at.exception, [e.value for e in at.exception]
    assert any("3 matches" in c.value for c in at.caption) and at.session_state["bmap_sel"]["id"] == "40688b"
    at.text_input(key="bmap_find").set_value("qqqq").run()
    assert any("Nothing in the air or at sea matches" in c.value for c in at.caption)
