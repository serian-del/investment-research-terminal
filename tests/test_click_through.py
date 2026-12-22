"""Click-through on the World, Risk, Filing Search and IPO pages: picking an aircraft, ship or site on the map,
and the detail windows behind the tables. Parsing, maths and the selection rules are tested on hand-made
inputs; every window is drawn once with stand-in data. No test touches the network."""
from __future__ import annotations

from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from invterm.risk import var as V
from invterm.terminal import docsearch as D
from invterm.terminal import energy as N
from invterm.terminal import equity_plus as E
from invterm.terminal import world as W
from invterm.terminal import worldmap as M

ROUTE = {"response": {"flightroute": {
    "callsign": "SAS1408", "callsign_iata": "SK1408", "airline": {"name": "Scandinavian Airlines System", "country": "Sweden"},
    "origin": {"iata_code": "CPH", "name": "Copenhagen Kastrup Airport", "municipality": "Copenhagen",
               "country_name": "Denmark", "latitude": 55.6179, "longitude": 12.656},
    "destination": {"iata_code": "ARN", "name": "Stockholm-Arlanda Airport", "municipality": "Stockholm",
                    "country_name": "Sweden", "latitude": 59.6519, "longitude": 17.9186}}}}


# --------------------------------------------------------------------------- the map's data
def test_aircraft_keep_their_identity_and_extra_fields():
    df = M.parse_adsb({"ac": [{"hex": "~4CAFCE", "flight": "SAS1408 ", "t": "A20N", "lat": 58.7, "lon": 17.4,
                               "alt_baro": 19125, "gs": 335, "track": 44, "baro_rate": -900, "squawk": "7700"}]})
    r = df.iloc[0]
    assert r["hex"] == "4cafce" and r["squawk"] == "7700" and r["climb_fpm"] == -900
    assert M.climb_word(r["climb_fpm"]) == "descending" and M.climb_word(50) == "level" and M.climb_word(None) == ""
    assert M.compass(44) == "north-east" and M.compass(359) == "north" and M.compass("x") == ""
    assert "7700" in M.SQUAWKS
    sky = M.parse_opensky({"states": [["ABC123", "BAW1  ", "United Kingdom", 0, 0, -0.5, 51.5, 10000, False, 200,
                                       90, 5.0, None, None, "1234"]]})
    assert sky.iloc[0]["hex"] == "abc123" and sky.iloc[0]["squawk"] == "1234" and sky.iloc[0]["climb_fpm"] == 984


def test_route_lookup_parsing_and_progress():
    route = M.parse_adsbdb_route(ROUTE)
    assert route["origin"]["code"] == "CPH" and route["destination"]["city"] == "Stockholm"
    assert route["airline"].startswith("Scandinavian") and route["flight"] == "SK1408"
    assert M.parse_adsbdb_route({"response": "unknown callsign"}) == {} and M.parse_adsbdb_route({}) == {}
    half = M.route_progress(route, 57.7, 15.2, 400)
    assert 40 < half["pct"] < 60 and half["minutes_left"] > 10
    assert abs(half["flown_nm"] + half["left_nm"] - half["total_nm"]) < 15
    # an aircraft nowhere near the line is not flying this route today: draw nothing rather than a wrong line
    assert M.route_progress(route, 40.0, -70.0, 400) == {}
    assert M.route_progress({}, 57.7, 15.2) == {} and M.route_progress(route, None, None) == {}
    assert "minutes_left" not in M.route_progress(route, 57.7, 15.2, None)


def test_aircraft_register_parsing():
    rec = M.parse_adsbdb_aircraft({"response": {"aircraft": {
        "type": "A320 251NSL", "manufacturer": "Airbus", "registration": "EI-SII", "registered_owner": "SAS",
        "registered_owner_country_name": "Ireland", "url_photo_thumbnail": "https://example.org/a.jpg"}}})
    assert rec["maker"] == "Airbus" and rec["country"] == "Ireland" and rec["photo"].startswith("https://")
    plain = M.parse_adsbdb_aircraft({"response": {"aircraft": {"url_photo_thumbnail": "javascript:alert(1)"}}})
    assert plain["photo"] == ""                      # only https pictures are ever shown
    assert M.parse_adsbdb_aircraft({"response": "unknown aircraft"}) == {}


def test_lookups_refuse_odd_input_without_calling_out(monkeypatch):
    called = []
    monkeypatch.setattr(M, "_get_json", lambda *a, **k: called.append(a) or {})
    monkeypatch.setattr(M, "_offline", lambda: False)
    assert M.flight_route("../x") == {} and M.flight_route("") == {} and M.flight_route("TOOLONGCALL") == {}
    assert M.aircraft_record("zzzzzz") == {} and M.aircraft_record("12") == {}
    assert called == []


def test_ship_details_flag_port_and_arrival():
    assert M.flag_of(636019539) == "Liberia" and M.flag_of(273127330) == "Russia" and M.flag_of(12) == ""
    assert M.port_name("RU LED") == "St Petersburg, Russia" and M.port_name("ruprI") == "Primorsk, Russia (oil)"
    assert M.port_name("FOR ORDERS") == "" and M.port_name("") == ""
    now = datetime(2026, 12, 6, tzinfo=timezone.utc)
    eta = M.decode_ais_eta((12 << 16) | (21 << 11) | (1 << 6) | 0, now)
    assert eta == datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc)
    assert M.decode_ais_eta((1 << 16) | (5 << 11) | (9 << 6) | 30, now) == datetime(2027, 1, 5, 9, 30, tzinfo=timezone.utc)
    assert M.decode_ais_eta((5 << 16) | (12 << 11) | (15 << 6), now) is None      # months old: the crew never updated it
    assert M.decode_ais_eta(0, now) is None and M.decode_ais_eta(None, now) is None
    assert M.decode_ais_eta((2 << 16) | (31 << 11), now) is None                  # 31 February
    ships = M.parse_digitraffic(
        {"features": [{"mmsi": 636019539, "geometry": {"coordinates": [28.5, 60.3]},
                       "properties": {"mmsi": 636019539, "sog": 0.1, "cog": 10, "navStat": 1, "timestampExternal": 1000}}]},
        [{"mmsi": 636019539, "name": "E PIONEER", "shipType": 80, "destination": "RU LED", "draught": 68, "imo": 9278686,
          "callSign": "D5UY7", "eta": 353216, "referencePointA": 147, "referencePointB": 32, "referencePointC": 18,
          "referencePointD": 14}], now_ms=2000)
    r = ships.iloc[0]
    assert r["imo"] == 9278686 and r["length_m"] == 179 and r["beam_m"] == 32 and r["radio_callsign"] == "D5UY7"


def test_ships_near_a_site_and_the_busiest_sites():
    ships = pd.DataFrame([
        {"lat": 60.36, "lon": 28.70, "name": "A", "class": "Tanker", "status": "at anchor", "mmsi": 1},
        {"lat": 60.40, "lon": 28.60, "name": "B", "class": "Tanker", "status": "under way", "mmsi": 2},
        {"lat": 60.30, "lon": 28.50, "name": "C", "class": "Cargo", "status": "moored", "mmsi": 3},
        {"lat": 55.00, "lon": 15.00, "name": "FAR", "class": "Tanker", "status": "under way", "mmsi": 4}])
    near = M.nearby(ships, 60.36, 28.61, 30)
    assert list(near["name"])[0] in ("A", "B") and "FAR" not in set(near["name"]) and len(near) == 3
    assert near["distance_nm"].is_monotonic_increasing
    assert M.nearby(pd.DataFrame(), 0, 0).empty
    sites = pd.DataFrame([{"name": "Primorsk", "kind": "Oil port", "lat": 60.36, "lon": 28.61},
                          {"name": "Nowhere", "kind": "Mine", "lat": -30.0, "lon": 120.0}])
    act = M.site_activity(sites, ships, 30)
    assert list(act["name"]) == ["Primorsk"] and act.iloc[0]["tankers"] == 2 and act.iloc[0]["waiting"] == 1
    assert M.site_activity(sites, pd.DataFrame()).empty
    assert 4980 < M.distance_nm(51.47, -0.46, 31.14, 121.8) < 5000        # London to Shanghai


# --------------------------------------------------------------------------- the map page
PLANES = M.parse_adsb({"ac": [
    {"hex": "aaa111", "flight": "UPS9", "t": "B763", "lat": 60.0, "lon": 25.0, "alt_baro": 32000, "gs": 450, "track": 90},
    {"hex": "bbb222", "flight": "SAS1408", "t": "A20N", "lat": 58.7, "lon": 17.4, "alt_baro": 19000, "gs": 335}]})
SHIPS = pd.DataFrame([{"lat": 60.3, "lon": 28.6, "name": "NORDIC STAR", "class": "Tanker", "destination": "RU PRI",
                       "speed_kt": 11.2, "heading": 250, "status": "under way", "draught_m": 14.2, "mmsi": 273000001,
                       "imo": 9000001.0, "eta_raw": None, "length_m": 250.0, "beam_m": float("nan")}])


def test_map_points_are_clean_json_and_carry_ids():
    import json

    from invterm.app.pages import bmap

    pts = bmap.plane_points(PLANES) + bmap.ship_points(SHIPS) + bmap.site_points(M.sites())
    json.dumps(pts, allow_nan=False)                 # a NaN would break the map in the browser
    assert {p["id"] for p in bmap.plane_points(PLANES)} == {"aaa111", "bbb222"}
    by_id = {p["id"]: p for p in bmap.plane_points(PLANES)}
    assert by_id["aaa111"]["angle"] == -90.0 and by_id["bbb222"]["angle"] == 0.0
    assert bmap.plane_points(PLANES)[-1]["id"] == "aaa111"     # the cargo flight is drawn last, on top
    assert bmap.ship_points(SHIPS)[0]["id"] == "273000001" and "RU PRI" in bmap.ship_points(SHIPS)[0]["sub"]
    assert bmap.plane_points(pd.DataFrame()) == [] and bmap.ship_points(pd.DataFrame()) == []


def test_map_layers_and_the_highlight():
    from invterm.app.pages import bmap

    region = M.REGIONS["Baltic and Gulf of Finland"]
    plain = bmap.figure(region, M.sites(), PLANES, SHIPS)
    ids = [layer.id for layer in plain.layers]
    assert {"plane", "ship", "site"} <= set(ids) and "ring" not in ids
    assert all(layer.pickable for layer in plain.layers if layer.id in bmap.KINDS)
    assert not any(getattr(layer, "pickable", False) for layer in plain.layers if layer.id not in bmap.KINDS)
    sel = {"kind": "plane", "id": "bbb222", "lat": 58.7, "lon": 17.4, "label": "SAS1408",
           "trail": [(58.6, 17.2), (58.7, 17.4)], "route": M.parse_adsbdb_route(ROUTE)}
    lit = bmap.figure(region, M.sites(), PLANES, SHIPS, selected=sel, view={"lat": 58.7, "lon": 17.4, "zoom": 6.5})
    ids = [layer.id for layer in lit.layers]
    assert {"ring", "ring_name", "trail", "route", "airports"} <= set(ids)
    assert lit.initial_view_state.zoom == 6.5 and plain.initial_view_state.zoom == region.zoom
    assert "Tanker ship (1)" in bmap.legend_html(PLANES, SHIPS, M.sites())


def test_reading_a_click_from_the_map():
    from invterm.app.pages import bmap

    state = {"selection": {"indices": {"plane": [1]}, "objects": {"plane": [{"id": "bbb222", "lat": 58.7}]}}}
    assert bmap.clicked_object(state) == ("plane", 1, "bbb222")
    assert bmap.clicked_object({"selection": {"indices": {}, "objects": {}}}) is None
    assert bmap.clicked_object(None) is None and bmap.clicked_object({"selection": {"objects": {"route": [{}]}}}) is None


def test_click_selects_refresh_does_not_and_a_second_click_lets_go(monkeypatch):
    from invterm.app.pages import bmap

    ss: dict = {}
    monkeypatch.setattr(bmap.st, "session_state", ss)

    def state(kind, idx, ident):
        ss[bmap.fig_key()] = {"selection": {"indices": {kind: [idx]}, "objects": {kind: [{"id": ident}]}}}

    state("plane", 1, "bbb222")
    bmap._sync_map_click()
    assert ss[bmap.SEL]["id"] == "bbb222" and ss[bmap.SEL]["origin"] == "map"
    ss[bmap.SEL]["trail"] = [(1.0, 2.0)]
    bmap._sync_map_click()                                    # nothing new: the trail is kept
    assert ss[bmap.SEL]["trail"] == [(1.0, 2.0)]
    state("plane", 1, "ccc333")                               # fresh data put another aircraft in the same slot
    bmap._sync_map_click()
    assert ss[bmap.SEL]["id"] == "bbb222"
    state("ship", 0, "273000001")                             # a real click on something else
    bmap._sync_map_click()
    assert ss[bmap.SEL] == {"kind": "ship", "id": "273000001", "origin": "map", "trail": []}
    ss[bmap.fig_key()] = {"selection": {"indices": {}, "objects": {}}}
    bmap._sync_map_click()                                    # clicked again, or clicked empty sea
    assert bmap.SEL not in ss
    key_before = bmap.fig_key()
    bmap.select("site", "Primorsk", "table")                  # a table pick redraws the map centred on it
    assert bmap.fig_key() != key_before and ss[bmap.SEL]["origin"] == "table"


def test_selection_follows_the_data_and_survives_leaving_the_view():
    from invterm.app.pages import bmap

    sel = {"kind": "plane", "id": "bbb222", "origin": "map", "trail": []}
    got = bmap.resolve(sel, PLANES, SHIPS, M.sites())
    assert got["label"] == "SAS1408" and got["gone"] is False and got["trail"] == [(58.7, 17.4)]
    moved = PLANES.assign(lat=[60.0, 58.9])
    assert bmap.resolve(sel, moved, SHIPS, M.sites())["trail"] == [(58.7, 17.4), (58.9, 17.4)]
    left = bmap.resolve(sel, PLANES.iloc[:1], SHIPS, M.sites())
    assert left["gone"] is True and left["lat"] == 58.9       # last known position is kept
    assert bmap.resolve({"kind": "ship", "id": "999", "origin": "map", "trail": []}, PLANES, SHIPS, M.sites()) is None
    site = bmap.resolve({"kind": "site", "id": "Primorsk", "origin": "table", "trail": []}, PLANES, SHIPS, M.sites())
    assert site["label"] == "Primorsk" and site["trail"] == []
    assert bmap.resolve(None, PLANES, SHIPS, M.sites()) is None


# --------------------------------------------------------------------------- economics
def test_release_notes_and_the_series_behind_a_release():
    what, why = W.explain_release("Core CPI m/m")
    assert "inflation" in what and "rates" in why
    assert W.explain_release("FOMC Member Waller Speaks")[0].startswith("A central banker")
    assert W.explain_release("Federal Funds Rate")[0].startswith("The Fed's interest rate decision")
    assert W.explain_release("Something Nobody Knows") is None
    assert W.release_series("USD", "Core CPI m/m")[1] == "CPILFESL" and W.release_series("USD", "CPI y/y")[1] == "CPIAUCSL"
    assert W.release_series("USD", "Non-Farm Employment Change")[1] == "PAYEMS"
    assert W.release_series("USD", "ADP Non-Farm Employment Change") is None      # a private survey, not payrolls
    assert W.release_series("USD", "Prelim GDP Price Index q/q") is None and W.release_series("GBP", "Core CPI y/y") is None
    assert W.release_series("GBP", "CPI y/y")[1] == "uk_cpi" and W.release_series("JPY", "CPI y/y") is None
    assert W.release_series("EUR", "ECB President Lagarde Speaks")[1] == "ez_depo"


def test_history_is_shaped_into_the_figure_the_release_reports():
    monthly = [(date(2025, m, 1), 100.0 + m) for m in range(1, 13)] + [(date(2026, m, 1), 104.0 + m) for m in range(1, 4)]
    yoy = W.shape_history(monthly, "yoy")
    assert len(yoy) == 3 and abs(yoy.iloc[0] - (105 / 101 - 1) * 100) < 1e-9
    assert list(W.shape_history(monthly[:3], "diff")) == [1.0, 1.0]
    assert abs(W.shape_history(monthly[:2], "mom").iloc[0] - (102 / 101 - 1) * 100) < 1e-9
    assert list(W.shape_history([(date(2026, 1, 3), 181000.0)], "thousands")) == [181.0]
    assert W.shape_history([], "yoy").empty


def test_release_history_uses_the_stored_series(monkeypatch):
    from invterm.terminal import macro

    seen = []

    def fake(sr, start, get=None):
        seen.append((sr.source, sr.code))
        return [(date(2026, 9, 1), 4.0), (date(2026, 10, 1), 4.1)]

    monkeypatch.setattr(macro, "fetch_series", fake)
    monkeypatch.setattr(W, "_offline", lambda: False)
    label, hist = W.release_history("USD", "Unemployment Rate")
    assert label == "US unemployment rate, %" and list(hist) == [4.0, 4.1] and seen == [("fred", "UNRATE")]
    label, hist = W.release_history("USD", "Something Nobody Knows")
    assert label == "" and hist.empty and len(seen) == 1


def test_calendar_rows_carry_what_the_window_needs():
    from tests.test_bloomberg_functions import FF

    view = W.calendar_view(W.parse_ff_calendar(FF), None, 3, datetime(2026, 12, 7, tzinfo=timezone.utc))
    assert {"when", "ccy"} <= set(view.columns) and view.iloc[0]["ccy"] == "USD"
    assert {"when", "ccy"} <= set(W.calendar_view(pd.DataFrame(), None).columns)


def test_country_outlook_gathers_every_measure(monkeypatch):
    def fc(subject="NGDP_RPCH"):
        return pd.DataFrame([{"code": "GBR", "area": "United Kingdom", "2026": 1.4, "2027": 1.5},
                             {"code": "USA", "area": "United States", "2026": 1.7, "2027": 2.0}])

    monkeypatch.setattr(W, "forecasts", fc)
    out = W.country_outlook("GBR")
    assert list(out["measure"]) == list(W.WEO_SUBJECTS.values()) and out.iloc[0]["2027"] == 1.5
    assert W.country_outlook("XXX").empty


def test_city_days():
    payload = [{"daily": {"time": ["2026-12-07", "2026-12-08"], "temperature_2m_mean": [10.0, 20.0]}},
               {"daily": {"time": ["2026-12-07"], "temperature_2m_mean": [None]}}]
    df = N.city_days(payload, "London")
    assert list(df["hdd"]) == [8.0, 0.0] and df["date"].iloc[0] == pd.Timestamp("2026-12-07")
    assert N.city_days(payload, "Frankfurt").empty and N.city_days(None, "London").empty


# --------------------------------------------------------------------------- risk
def _risk_inputs():
    idx = pd.bdate_range("2019-06-03", "2021-06-30")
    rng = np.random.default_rng(3)
    steps = rng.normal(0.0004, 0.01, len(idx))
    crash = (idx >= "2020-02-19") & (idx <= "2020-03-23")
    steps[crash] = -0.012
    a = pd.Series(100 * np.exp(np.cumsum(steps)), index=idx)
    b = pd.Series(50 * np.exp(np.cumsum(steps * 0.5)), index=idx)
    pos = [V.Position("AAA", "Alpha", 1000.0, "GBP"), V.Position("BBB", "Beta", 500.0, "GBP")]
    return pos, {"AAA": a, "BBB": b}


def test_worst_days_split_by_holding():
    pos, prices = _risk_inputs()
    rets = V.returns_frame(prices, pos, None, days=400)
    worst = V.worst_days(rets, pos, 5)
    assert len(worst) == 5 and worst["pounds"].is_monotonic_increasing and worst["pounds"].iloc[0] < 0
    assert np.allclose(worst["AAA"] + worst["BBB"], worst["pounds"])
    assert np.allclose(worst["pct"], worst["pounds"] / 1500 * 100)
    assert V.worst_days(pd.DataFrame(), pos).empty


def test_event_path_follows_the_fall_and_the_year_after():
    pos, prices = _risk_inputs()
    ev = next(e for e in V.EVENTS if e.name == "Covid crash")
    path = V.event_path(pos, prices, None, ev)
    assert path.iloc[0] == 0 and path.index[0] <= pd.Timestamp(ev.start)
    low = path[path.index <= pd.Timestamp(ev.end)].iloc[-1]
    summary, _ = V.stress_table(pos, prices, None, [ev])
    assert abs(low - summary.iloc[0]["pct"]) < 0.5            # the line's low agrees with the table's figure
    assert path.index[-1] > pd.Timestamp(ev.end) + pd.Timedelta(days=300)
    old = next(e for e in V.EVENTS if e.name == "Financial crisis")
    assert V.event_path(pos, prices, None, old).empty          # no history that far back: nothing invented


# --------------------------------------------------------------------------- filings and IPOs
HTML = """<html><head><title>x</title><style>p{color:red}</style></head><body>
<ix:header><ix:hidden>SECRET-XBRL</ix:hidden></ix:header>
<p>Our business depends on <b>export&nbsp;controls</b> imposed by the U.S. government &amp; others.</p>
<script>var a = "export controls";</script>
<p>In fiscal 2026, new Export   Controls limited sales to China. We can&#8217;t predict further rules.</p></body></html>"""


def test_filing_text_and_passages():
    text = D.strip_html(HTML)
    assert "SECRET-XBRL" not in text and "var a" not in text and "color:red" not in text
    assert "government & others" in text and "can’t predict" in text
    hits = D.passages(text, "export controls", exact=True, width=30)
    assert len(hits) == 2 and hits[0]["match"] == "export controls" and hits[1]["match"] == "Export Controls"
    assert hits[0]["before"].endswith("depends on ") and hits[0]["after"].startswith(" imposed")
    assert D.count_matches(text, '"export controls"') == 2
    loose = D.passages(text, "china tariffs", exact=False)
    assert len(loose) == 1 and loose[0]["match"] == "China"
    assert D.passages(text, "going concern") == [] and D.passages("", "x") == [] and D.passages(text, "") == []
    assert len(D.passages("a b " * 500 + "needle " + "c d " * 500, "needle", width=40)[0]["before"]) < 50


def test_only_sec_documents_are_fetched(monkeypatch):
    from invterm.providers import http

    called = []
    monkeypatch.setattr(http, "get", lambda *a, **k: called.append(a))
    monkeypatch.setattr(D, "_offline", lambda: False)
    assert D.filing_text("https://example.org/Archives/x.htm") == ""
    assert D.filing_text("https://www.sec.gov/Archives/edgar/data/1/x.pdf") == ""
    assert called == []


def test_ipo_detail_parsing():
    df = E.parse_nasdaq_ipos({"data": {"priced": {"rows": [{"dealID": "1409384-119879", "proposedTickerSymbol": "RACV",
                                                           "companyName": "Research Alliance Corp V",
                                                           "pricedDate": "12/02/2026"}]}}})
    assert df.iloc[0]["deal_id"] == "1409384-119879"
    ov = E.parse_ipo_overview({"data": {
        "poOverview": {"Exchange": {"label": "Exchange", "value": "NASDAQ Capital"},
                       "SharesOffered": {"label": "Shares Offered", "value": 6200000.0},
                       "CompanyWebsite": {"label": "Company Website", "value": "--"},
                       "LockupPeriodExpirationDate": {"label": "Lockup Expiration", "value": "05/31/2027"},
                       "SECCIK": {"label": "CIK", "value": "0002137779"}, "DealStatus": {"label": "Status", "value": "Priced"}},
        "companyInformation": {"companyDescription": "We are a newly organized blank check\ncompany.\n\nSecond part.\n---\n\nOur offices are at 1 Main St."}}})
    facts = dict(ov["facts"])
    assert facts["Shares Offered"] == "6,200,000" and facts["Lockup Expiration"] == "31 May 2027"
    assert "Company Website" not in facts and ov["cik"] == "0002137779" and ov["status"] == "Priced"
    assert ov["about"].startswith("We are a newly organized blank check company.") and "offices" not in ov["about"]
    assert E.parse_ipo_overview({}) == {} and E.parse_ipo_overview({"data": {}}) == {}


def test_ipo_lookup_refuses_odd_ids(monkeypatch):
    called = []
    monkeypatch.setattr(E, "nasdaq_json", lambda *a, **k: called.append(a) or {})
    monkeypatch.setattr(E, "_offline", lambda: False)
    assert E.ipo_overview("") == {} and E.ipo_overview("1; drop") == {} and called == []


# --------------------------------------------------------------------------- the windows
def test_countdown_words():
    from invterm.app import drill

    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    assert drill.countdown(pd.Timestamp("2026-12-06 12:45", tz="UTC"), now) == "in 45 min"
    assert drill.countdown(pd.Timestamp("2026-12-06 15:20", tz="UTC"), now) == "in 3 h 20 min"
    assert drill.countdown(pd.Timestamp("2026-12-09 12:00", tz="UTC"), now) == "in 3 days"
    assert drill.countdown(pd.Timestamp("2026-12-06 08:00", tz="UTC"), now) == "out 4 h ago"
    assert drill.countdown(None, now) == ""


@pytest.fixture()
def fake(monkeypatch, settings, engine):
    """Stand-ins for every fetch a window makes."""
    months = pd.date_range("2021-01-01", "2026-10-01", freq="MS")
    monkeypatch.setattr(W, "release_history", lambda ccy, title, years=6: (
        "US inflation, % on a year earlier", pd.Series(np.linspace(1.4, 4.1, len(months)), index=months)))
    days = pd.bdate_range("2026-01-02", "2026-12-04")
    monkeypatch.setattr(W, "contract_history", lambda code, period="1y": pd.Series(np.linspace(3.1, 4.39, len(days)), index=days))

    def fc(subject="NGDP_RPCH"):
        df = pd.DataFrame([{"code": "WEOWORLD", "area": "World", "2025": 3.2, "2026": 3.1, "2027": 3.2, "2028": 3.2},
                           {"code": "GBR", "area": "United Kingdom", "2025": 1.1, "2026": 1.4, "2027": 1.5, "2028": 1.5}])
        df.attrs["source"] = "IMF World Economic Outlook, latest edition"
        return df

    monkeypatch.setattr(W, "forecasts", fc)
    hist = pd.DataFrame({"United Kingdom": np.linspace(1.2, 5.3, 120), "Germany": np.linspace(0.3, 3.4, 120),
                         "United States": np.linspace(2.3, 4.6, 120)}, index=pd.date_range("2016-11-01", periods=120, freq="MS"))
    monkeypatch.setattr(W, "sovereign_history", lambda years=10: hist)
    monkeypatch.setattr(N, "weather_city", lambda city: N.city_days(
        [{"daily": {"time": [f"2026-12-{d:02d}" for d in range(7, 21)], "temperature_2m_mean": [1.0] * 7 + [-2.0] * 7}}], "London"))
    monkeypatch.setattr(D, "filing_text", lambda url: D.strip_html(HTML))
    monkeypatch.setattr(E, "ipo_overview", lambda deal_id: {
        "facts": [("Exchange", "NASDAQ Capital"), ("Lockup Expiration", "31 May 2027")], "cik": "0002137779",
        "about": "We are a newly organized blank check company.", "status": "Priced", "symbol": "RACV", "company": "RAC V"})
    return settings


WINDOWS = [
    ("release", {"event": "CPI y/y", "area": "US", "ccy": "USD", "importance": "High", "forecast": "3.7%",
                 "previous": "3.7%", "when": "2026-12-10T13:30:00+00:00"}, "US INFLATION"),
    ("release", {"event": "Mystery Index", "area": "US", "ccy": "XXX", "importance": "Low", "forecast": "",
                 "previous": "", "when": "not a date"}, None),
    ("ratemonth", {"label": "Mar 2027", "contract": "H27", "implied": 4.39, "current": 3.89}, None),
    ("forecast", {"code": "GBR", "area": "United Kingdom"}, None),
    ("sovereign", {"country": "United Kingdom"}, None),
    ("weather", {"city": "London", "matters_for": "UK and European gas"}, None),
    ("filing", {"company": "ALPHABET INC", "ticker": "GOOGL", "form": "10-K", "document": "Annual report",
                "filed": "2026-02-25", "url": "https://www.sec.gov/Archives/edgar/data/1/x.htm",
                "words": "export controls", "exact": True}, "WHERE “EXPORT CONTROLS” APPEARS"),
    ("ipo", {"deal_id": "1409384-119879", "company": "Research Alliance Corp V", "ticker": "RACV",
             "stage": "Priced", "date": "02 Dec 2026", "price": "10.00", "shares": "6.20M", "raising": "62.00M"}, "THE DEAL"),
]


@pytest.mark.parametrize("kind,payload,expect", WINDOWS)
def test_each_window_opens_from_a_click(fake, kind, payload, expect):
    script = f"""
import streamlit as st
from invterm.app import ui
ui.apply_theme()
ui.request_open({kind!r}, {payload!r})
ui.open_pending()
"""
    at = AppTest.from_string(script, default_timeout=60)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert not [w.value for w in at.warning]
    text = " ".join(m.value for m in at.markdown)
    assert (payload.get("event") or payload.get("company") or payload.get("label") or payload.get("area")
            or payload.get("country") or payload.get("city")) in text
    if expect:
        assert expect in text
    assert "_open" not in at.session_state                    # the request is spent: it will not reopen by itself


def test_risk_windows_use_the_loaded_prices(fake):
    script = """
import streamlit as st
from invterm.app import ui
from invterm.risk import var as V
from tests.test_click_through import _risk_inputs
pos, prices = _risk_inputs()
rets = V.returns_frame(prices, pos, None, days=400)
st.session_state["_risk_cache"] = {"at": 0, "pos": pos, "prices": prices, "fx": None, "rets": rets, "base": "GBP",
                                   "cash": 0.0, "report": V.var_report(rets, pos), "betas": {}}
ui.apply_theme()
ui.request_open(st.session_state.get("want", "riskdays"), {"event": "Covid crash"})
ui.open_pending()
"""
    for want, expect in (("riskdays", "worst days for what you hold today"), ("crash", "Covid crash")):
        at = AppTest.from_string(script, default_timeout=60)
        at.session_state["want"] = want
        at.run()
        assert not at.exception, [e.value for e in at.exception]
        assert expect in " ".join(m.value for m in at.markdown)
    at = AppTest.from_string("from invterm.app import ui\nui.request_open('crash', {'event': 'Covid crash'})\nui.open_pending()")
    at.run()                                                   # opened before the risk page ever ran
    assert not at.exception and any("Open Portfolio Risk first" in i.value for i in at.info)


def test_unknown_window_kind_is_ignored():
    from invterm.app import drill

    assert drill.open_window("nonsense", {}) is False
    assert set(drill.WINDOWS) == {"release", "ratemonth", "forecast", "sovereign", "weather", "riskdays", "crash",
                                  "filing", "ipo", "mapsetup"}


def test_map_page_shows_the_picked_ship(fake, monkeypatch):
    monkeypatch.setattr(M, "aircraft", lambda region: (PLANES, "adsb.lol"))
    monkeypatch.setattr(M, "world_aircraft", lambda wait=0.0: (PLANES.assign(via="adsb.fi"),
                                                               {"areas": 33, "typed": 2, "opensky": 0}))
    monkeypatch.setattr(M, "ships", lambda region, which="Tankers and cargo": (SHIPS, "Open Waters AIS", ""))
    monkeypatch.setattr(M, "flight_route", lambda cs: M.parse_adsbdb_route(ROUTE) if cs == "SAS1408" else {})
    monkeypatch.setattr(M, "aircraft_record", lambda hx: {})
    script = """
import streamlit as st
from invterm.app import ui
ui.start_run("bmap")
from invterm.app.pages import bmap
if "pick" in st.session_state:
    bmap.select(*st.session_state.pop("pick"), "table")
bmap.render()
"""
    at = AppTest.from_string(script, default_timeout=90)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert "CLICK ANYTHING ON THE MAP" in " ".join(m.value for m in at.markdown)
    assert at.selectbox(key="bmap_region").value == "World"   # the page opens on the whole world
    assert any("only the 33 busiest areas" in c.value for c in at.caption)   # and says what the picture lacks
    for pick, expect in ((("ship", "273000001"), "Primorsk, Russia (oil)"), (("plane", "bbb222"), "CPH"),
                         (("site", "Primorsk"), "Why it matters")):
        at.session_state["pick"] = pick
        at.run()
        assert not at.exception, [e.value for e in at.exception]
        assert expect in " ".join(m.value for m in at.markdown), pick
    at.session_state["bmap_region"] = "Taiwan Strait"          # a new region starts with nothing selected
    at.run()
    assert "CLICK ANYTHING ON THE MAP" in " ".join(m.value for m in at.markdown)
