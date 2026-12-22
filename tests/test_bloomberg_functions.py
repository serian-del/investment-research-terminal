"""The Bloomberg-style functions added on free data: ECO, WIRP, ECFC, WB, FXC, CRYP, NRG, BMAP, DS, SPLC, OVDV,
EQS, IPO, the risk page (VaR, crash replays, shocks) and the calculators (YAS, OVME).

Parsing and maths are tested on small hand-made inputs; no test touches the network."""
from __future__ import annotations

from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from invterm.risk import var as V
from invterm.terminal import calc as C
from invterm.terminal import docsearch as D
from invterm.terminal import energy as N
from invterm.terminal import equity_plus as E
from invterm.terminal import world as W
from invterm.terminal import worldmap as M


# --------------------------------------------------------------------------- economics
FF = [{"title": "CPI y/y", "country": "USD", "date": "2026-12-10T08:30:00-05:00", "impact": "High",
       "forecast": "3.7%", "previous": "3.7%"},
      {"title": "GDP m/m", "country": "GBP", "date": "2026-12-11T02:00:00-05:00", "impact": "High",
       "forecast": "0.1%", "previous": "0.2%"},
      {"title": "Bank Holiday", "country": "JPY", "date": "2026-12-08T00:00:00-05:00", "impact": "Holiday",
       "forecast": "", "previous": ""},
      {"title": "broken row", "country": "USD", "date": "not a date"}]


def test_release_calendar_is_in_uk_time_and_filters():
    df = W.parse_ff_calendar(FF)
    assert len(df) == 3 and list(df["event"]) == ["Bank Holiday", "CPI y/y", "GDP m/m"]  # sorted, bad row dropped
    cpi = df[df["event"] == "CPI y/y"].iloc[0]
    assert cpi["when"].strftime("%H:%M") == "13:30" and cpi["area"] == "US"  # 08:30 New York is 13:30 London
    now = datetime(2026, 12, 10, 14, 0, tzinfo=timezone.utc)
    high = W.calendar_view(df, ["US", "UK"], 3, now)
    assert list(high["due"]) == ["out", "to come"] and list(high["time"]) == ["13:30", "07:00"]
    assert list(W.calendar_view(df, None, 3, now, upcoming_only=True)["event"]) == ["GDP m/m"]
    assert W.calendar_view(pd.DataFrame(), None).empty


def test_rate_path_counts_cuts_and_rises():
    months = W.contract_months(date(2026, 12, 6), 4)
    assert [c for _, c in months] == ["Z26", "F27", "G27", "H27"]  # the year rolls over
    cuts = W.rate_path({"Z26": 96.00, "F27": 96.10, "G27": 96.25, "H27": 96.50}, months, current=4.00)
    assert list(cuts["implied"]) == [4.0, 3.9, 3.75, 3.5]
    assert cuts["change_bp"].iloc[-1] == -50 and cuts["moves"].iloc[-1] == -2.0
    assert "2.0 quarter-point cuts" in W.path_summary(cuts) and "Mar 2027" in W.path_summary(cuts)
    rises = W.rate_path({"Z26": 95.75, "H27": 95.50}, months, current=4.00)
    assert "1 rise" not in W.path_summary(rises) and "rises" in W.path_summary(rises)
    flat = W.rate_path({"Z26": 96.0, "F27": 96.02}, months, current=4.0)
    assert "hold" in W.path_summary(flat)
    assert W.rate_path({"Z26": float("nan"), "F27": 5.0}, months, 4.0).empty  # nonsense prices are ignored


def test_uk_gauge_reads_direction_only():
    mt = pd.DataFrame([{"key": "uk_bank_rate", "value": 4.0}, {"key": "uk_10y", "value": 3.5},
                       {"key": "uk_sonia", "value": 3.97}])
    g = W.uk_rate_gauge(mt)
    assert g["gap"] == pytest.approx(-0.5) and "expect cuts" in g["read"]
    assert W.uk_rate_gauge(pd.DataFrame()) is None


def test_forecast_parsers_agree_on_shape():
    imf = {"values": {"NGDP_RPCH": {"GBR": {"2026": 1.4, "2027": 1.5}, "WEOWORLD": {"2026": 3.1, "2027": 3.2}}}}
    a = W.parse_imf_datamapper(imf, "NGDP_RPCH", [2026, 2027])
    assert list(a["area"]) == ["World", "United Kingdom"] and a.iloc[1]["2027"] == 1.5
    dbn = {"series": {"docs": [{"series_code": "USA.NGDP_RPCH.pcent_change", "period": ["2026", "2027"],
                                "value": [1.7, "NA"]},
                               {"series_code": "GBR.NGDP_RPCH.pcent_change", "period": ["2026"], "value": [1.4]}]}}
    b = W.parse_dbnomics(dbn, [2026, 2027])
    assert list(b["area"]) == ["United States", "United Kingdom"]
    assert b.iloc[0]["2027"] is None or b.iloc[0]["2027"] != b.iloc[0]["2027"]


def test_sovereign_table_changes_and_spreads():
    mk = lambda *v: [(date(2025, 10, 1) if i == 0 else date(2026, 9 + i - 1, 1), x)  # noqa: E731
                     for i, x in enumerate(v)]
    t = W.sovereign_table({"Germany": mk(2.6, 3.4, 3.42), "United Kingdom": mk(4.5, 5.2, 5.34),
                           "United States": mk(4.1, 5.0, 5.13), "Nowhere": []})
    uk = t.set_index("country").loc["United Kingdom"]
    assert uk["chg_1m"] == pytest.approx(0.14) and uk["chg_1y"] == pytest.approx(0.84)
    assert uk["vs_germany"] == pytest.approx(1.92) and uk["vs_us"] == pytest.approx(0.21)
    assert uk["month"] == "Oct 2026" and "Nowhere" not in set(t["country"])


def test_currency_cross_table():
    now = {"USD": 1.0, "GBP": 1.30, "EUR": 1.08, "JPY": 0.0065}
    m = W.cross_matrix(now, ["GBP", "USD", "EUR", "JPY"])
    assert m.loc["GBP", "USD"] == pytest.approx(1.30) and m.loc["USD", "GBP"] == pytest.approx(1 / 1.30)
    assert m.loc["GBP", "JPY"] == pytest.approx(200.0) and pd.isna(m.loc["GBP", "GBP"])
    ch = W.cross_changes(now, {**now, "GBP": 1.287129})
    assert ch.loc["GBP", "USD"] == pytest.approx(1.0, abs=1e-3) and ch.loc["USD", "GBP"] == pytest.approx(-0.99, abs=1e-2)
    assert ch.loc["EUR", "USD"] == pytest.approx(0.0)


def test_forward_points_follow_the_rate_gap():
    f = W.forward_points(1.30, base_rate=4.0, quote_rate=4.0)
    assert (f["points"].abs() < 1e-9).all()
    f = W.forward_points(1.30, base_rate=4.0, quote_rate=5.0)  # the higher-rate currency is cheaper forward
    assert f["forward"].iloc[-1] == pytest.approx(1.30 * 1.05 / 1.04) and (f["points"] > 0).all()


def test_crypto_board_parser():
    df = W.parse_coingecko([{"name": "Bitcoin", "symbol": "btc", "current_price": 35803, "market_cap_rank": 1,
                             "price_change_percentage_24h_in_currency": 9.7, "market_cap": 7.2e11},
                            {"name": "No price", "symbol": "x"}, "junk"])
    assert len(df) == 1 and df.iloc[0]["ticker"] == "BTC-USD" and df.iloc[0]["chg_24h"] == 9.7


# --------------------------------------------------------------------------- energy
def test_futures_curve_shape_and_weather():
    months = W.contract_months(date(2026, 12, 6), 4, start_offset=1)
    assert months[0][1] == "F27"
    back = N.curve_frame({"F27": 83.0, "G27": 82.0, "H27": 81.0, "J27": 70.0}, months)
    assert N.curve_shape(back)[0] == "Backwardation" and back["vs_front_pct"].iloc[0] == 0
    con = N.curve_frame({"F27": 3.0, "G27": 3.2, "H27": 3.4}, months)
    assert N.curve_shape(con)[0] == "Contango" and len(con) == 3
    assert N.curve_shape(N.curve_frame({"F27": 80.0, "G27": 80.2, "H27": 80.4}, months))[0] == "Flat"
    assert N.heating_degree_days([18, 20, 8, None]) == 10
    wx = N.weather_table([{"daily": {"temperature_2m_mean": [10] * 7 + [5] * 7}},
                          {"daily": {"temperature_2m_mean": [1, 2]}}])
    assert len(wx) == 1 and wx.iloc[0]["city"] == "London" and wx.iloc[0]["trend"] == "colder"
    assert wx.iloc[0]["hdd_next_7d"] == 56 and wx.iloc[0]["hdd_following_7d"] == 91


# --------------------------------------------------------------------------- world map
def test_sites_file_is_sane():
    s = M.sites()
    assert len(s) > 40 and s["lat"].between(-60, 75).all() and s["lon"].between(-180, 180).all()
    assert {"Chokepoint", "Oil port", "LNG terminal", "Refinery"} <= set(s["kind"]) and s["name"].is_unique
    assert set(M.REGIONS) >= {"World", "Baltic and Gulf of Finland", "Strait of Hormuz and the Gulf"}


def test_aircraft_parsers_and_classes():
    assert M.classify_aircraft("FDX12", "B77L") == "Cargo" and M.classify_aircraft("GTI8", "B74F") == "Cargo"
    assert M.classify_aircraft("N1KE", "GLF6") == "Business jet" and M.classify_aircraft("BAW1", "A388") != "Cargo"
    assert M.classify_aircraft("RCH1", "C17", military=True) == "Military"
    df = M.parse_adsb({"ac": [{"hex": "a", "flight": "UPS9 ", "t": "B763", "lat": 51.0, "lon": 0.1, "alt_baro": 32000,
                               "gs": 450, "track": 90, "dbFlags": 0},
                              {"hex": "b", "flight": "X", "t": "C17", "lat": 50, "lon": 1, "alt_baro": "ground",
                               "dbFlags": 1}, {"hex": "c", "flight": "NOPOS"}]})
    assert list(df["class"]) == ["Cargo", "Military"] and list(df["on_ground"]) == [False, True]
    assert M.parse_adsb({"aircraft": [{"hex": "z", "lat": 1, "lon": 2}]}).iloc[0]["callsign"] == "z"  # adsb.fi shape
    os_ = M.parse_opensky({"states": [["abc", "BAW1  ", "United Kingdom", 0, 0, -0.5, 51.5, 10000.0, False, 200.0,
                                       45.0], ["nopos", "", "", 0, 0, None, None, 0, False, 0, 0]]})
    assert len(os_) == 1 and os_.iloc[0]["altitude_ft"] == 32808 and os_.iloc[0]["speed_kt"] == 389


def test_ship_parsers():
    assert [M.ship_class(x) for x in (80, 89, 70, 60, 30, None, "x")] == ["Tanker", "Tanker", "Cargo", "Passenger",
                                                                           "Fishing", "Other", "Other"]
    now = 1_800_000_000_000
    loc = {"features": [{"mmsi": 1, "geometry": {"coordinates": [28.6, 60.3]},
                         "properties": {"mmsi": 1, "sog": 11.2, "cog": 250, "navStat": 0, "timestampExternal": now}},
                        {"mmsi": 2, "geometry": {"coordinates": [24.9, 60.1]},
                         "properties": {"mmsi": 2, "sog": 0, "navStat": 1, "timestampExternal": now - 5 * 3600_000}}]}
    ves = [{"mmsi": 1, "name": "NORDIC STAR ", "shipType": 81, "destination": "ROTTERDAM", "draught": 142}]
    df = M.parse_digitraffic(loc, ves, now_ms=now)
    assert len(df) == 1  # the five-hour-old position is dropped
    r = df.iloc[0]
    assert (r["name"], r["class"], r["status"], r["draught_m"]) == ("NORDIC STAR", "Tanker", "under way", 14.2)


def test_map_feeds_stay_quiet_offline(settings):
    assert M.ships("nowhere")[1:] == ("", "")
    for region in ("World", "Strait of Hormuz and the Gulf", "Baltic and Gulf of Finland"):   # offline: no fetch
        assert M.ships(region)[0].empty and M.aircraft(region)[0].empty
    assert M.world_aircraft()[0].empty and M.world_ships()[0].empty and M.ship_record(538004111) == {}
    assert not M.still_loading("World") and M.check_feeds() == ["Offline mode is on, so no feed was asked."]


# --------------------------------------------------------------------------- filings
EFTS = {"hits": {"total": {"value": 2}, "hits": [
    {"_id": "0001652044-26-000021:goog-10k.htm",
     "_source": {"display_names": ["ALPHABET INC  (GOOGL)  (CIK 0001652044)"], "form": "10-K", "file_date": "2026-02-25",
                 "file_description": "10-K", "ciks": ["0001652044"]}},
    {"_id": "0000002488-26-000012:amd-10k.htm",
     "_source": {"display_names": ["ADVANCED MICRO DEVICES INC  (AMD)  (CIK 0000002488)"], "form": "10-K",
                 "file_date": "2026-02-04", "file_type": "10-K", "ciks": ["0000002488"]}},
    {"_id": "0000002488-26-000012:ex21.htm",
     "_source": {"display_names": ["ADVANCED MICRO DEVICES INC  (AMD)  (CIK 0000002488)"], "form": "10-K",
                 "file_date": "2026-02-04", "ciks": ["0000002488"]}},
    {"_id": "0001000000-26-000001:p.htm",
     "_source": {"display_names": ["Private Supplier LLC  (CIK 0001000000)"], "form": "10-K",
                 "file_date": "2026-03-01"}}]}}


def test_filing_search_parser_and_links():
    assert D.split_display_name("ALPHABET INC  (GOOGL)  (CIK 0001652044)") == ("ALPHABET INC", "GOOGL", "0001652044")
    assert D.split_display_name("Shell plc  (SHEL, SHELL)  (CIK 0001306965)")[1] == "SHEL"
    df = D.parse_efts(EFTS)
    assert df.attrs["total"] == 2 and list(df["ticker"]) == ["GOOGL", "AMD", "AMD", ""]
    assert df.iloc[0]["url"] == "https://www.sec.gov/Archives/edgar/data/1652044/000165204426000021/goog-10k.htm"
    assert D.build_query("export controls", exact=True) == '"export controls"'
    assert D.build_query('"already quoted"', exact=True) == '"already quoted"' and D.build_query(" a b ") == "a b"
    assert D.parse_efts({}).empty


def test_supply_chain_leaves_out_the_company_itself():
    assert D.short_name("Alphabet Corporation") == "Alphabet" and D.short_name("Shell plc") == "Shell"
    assert D.short_name("The Coca-Cola Company") == "Coca-Cola"
    t = D.mention_table(D.parse_efts(EFTS), "GOOGL", "Alphabet Corporation")
    assert list(t["company"]) == ["ADVANCED MICRO DEVICES INC", "Private Supplier LLC"]
    assert t.iloc[0]["documents"] == 2 and t.iloc[0]["ticker"] == "AMD"
    assert D.mention_table(pd.DataFrame()).empty


def test_search_is_quiet_offline(settings):
    assert D.search_sec("export controls").empty and D.who_mentions("Alphabet Corporation", "GOOGL").empty
    assert D.search_rns("SHEL").empty


# --------------------------------------------------------------------------- equity extras
def _chain(spot, ivs):
    strikes = [spot * k / 100 for k in (80, 90, 95, 100, 105, 110, 120)]
    return pd.DataFrame({"strike": strikes, "impliedVolatility": ivs})


def test_vol_surface_uses_puts_below_and_calls_above():
    calls = _chain(100, [0.9, 0.9, 0.9, 0.50, 0.48, 0.47, 0.49])
    puts = _chain(100, [0.70, 0.60, 0.55, 0.52, 0.9, 0.9, 0.9])
    sm = E.smile_row(calls, puts, 100)
    assert sm[80] == pytest.approx(70) and sm[110] == pytest.approx(47) and sm[100] == pytest.approx(51)
    assert E.smile_row(calls.iloc[:0], puts.iloc[:0], 100)[100] is None
    assert E.smile_row(_chain(100, [0.5] * 7), _chain(100, [0.5] * 7), 300)[100] is None  # no strike near the price
    df = E.surface_frame([("2027-01-08", calls, puts), ("2026-12-01", calls, puts)], 100, today=date(2026, 12, 6))
    assert len(df) == 1 and df.iloc[0]["days"] == 33  # the expired chain is dropped
    assert df.iloc[0]["skew"] == pytest.approx(13) and df.iloc[0]["expected_move_pct"] == pytest.approx(
        51 * (33 / 365) ** 0.5)
    exps = ["2026-12-08", "2026-12-14", "2027-01-08", "2027-03-19", "2027-12-17", "2028-12-15"]
    picked = E.pick_expiries(exps, today=date(2026, 12, 6))
    assert picked == sorted(set(picked)) and "2026-12-08" not in picked and "2028-12-15" in picked


def test_live_screen_criteria_and_parser():
    c = E.eqs_criteria("gb", ["Energy"], min_cap_bn=10, max_cap_bn=100, max_pe=15, min_yield=3, max_day_move=-3)
    assert ("eq", "region", ["gb"]) in c and ("is-in", "sector", ["Energy"]) in c
    assert ("gt", "intradaymarketcap", [10e9 * 100]) in c  # London sizes are in pence
    assert ("gt", "intradaymarketcap", [10e9]) in E.eqs_criteria("us", min_cap_bn=10)
    assert ("btwn", "peratio.lasttwelvemonths", [0, 15]) in c and ("lt", "percentchange", [-3]) in c
    assert hash(E.freeze(c))  # usable as a cache key
    df = E.parse_screen({"total": 3, "quotes": [
        {"symbol": "SHEL.L", "shortName": "SHELL PLC", "regularMarketPrice": 3757.5, "fiftyTwoWeekHigh": 4110,
         "marketCap": 2.1e13, "trailingPE": 8.7, "averageAnalystRating": "1.8 - Buy"},
        {"symbol": "0JC3.L", "shortName": "INTERCONTINENTAL EXCHANGE", "regularMarketPrice": 175.9},
        {"symbol": "BP-A.L", "shortName": "BP PLC 8% PRF"}, {"shortName": "no symbol"},
        {"symbol": "KNM.L", "shortName": "KONAMI GROUP", "currency": "JPY", "regularMarketPrice": 29975}]})
    assert len(df) == 4 and df.iloc[0]["rating"] == "Buy" and df.iloc[0]["from_high_pct"] == pytest.approx(-8.58, abs=.01)
    assert df["pe"].dtype.kind == "f"  # missing figures are numbers, so the table shows a dash, not "None"
    assert list(E.home_lines(df, "gb")["ticker"]) == ["SHEL.L"] and len(E.home_lines(df, "us")) == 4


def test_ipo_calendar_parser():
    df = E.parse_nasdaq_ipos({"data": {
        "priced": {"rows": [{"proposedTickerSymbol": "RACV", "companyName": "Research Alliance Corp V",
                             "proposedExchange": "NASDAQ Capital", "proposedSharePrice": "10.00",
                             "sharesOffered": "6,200,000", "pricedDate": "12/02/2026",
                             "dollarValueOfSharesOffered": "$62,000,000"}]},
        "upcoming": {"upcomingTable": {"rows": [{"proposedTickerSymbol": "NEWC", "companyName": "New Co",
                                                 "proposedSharePrice": "14.00-16.00", "expectedPriceDate": "12/15/2026",
                                                 "sharesOffered": "bad"}]}},
        "filed": {"rows": None}, "withdrawn": {"rows": [{"companyName": "Gone Ltd", "withdrawDate": ""}]}}})
    assert list(df["stage"]) == ["Expected", "Priced", "Withdrawn"]
    p = df[df["stage"] == "Priced"].iloc[0]
    assert p["date"] == date(2026, 12, 2) and p["raising_usd"] == 62e6 and p["shares"] == 6.2e6
    assert df.iloc[0]["price"] == "14.00-16.00" and pd.isna(df.iloc[0]["shares"]) and df.iloc[2]["date"] is None
    assert E.parse_nasdaq_ipos({}).empty


def _bars(n=80):
    idx = pd.date_range("2026-08-03", periods=n, freq="B")
    close = pd.Series(100 + np.sin(np.arange(n) / 5) * 8 + np.arange(n) * 0.1, index=idx)
    return pd.DataFrame({"open": close - 0.5, "high": close + 1, "low": close - 1, "close": close,
                         "volume": 1_000_000})


def test_chart_studies_add_their_own_strips():
    from invterm.app import ui

    df = _bars()
    st_ = E.studies(df, ["Bollinger", "RSI", "MACD"])
    assert set(st_) == {"Bollinger", "RSI", "MACD"} and E.studies(df.head(10), ["RSI"]) == {}
    plain = ui.price_figure(df, "Candle")
    full = ui.price_figure(df, "Candle", studies=st_)
    names = [t.name for t in full.data]
    assert {"Bollinger upper", "Bollinger lower", "RSI", "MACD", "SIGNAL", "MACD gap"} <= set(names)
    rows = lambda f: len({t.yaxis for t in f.data})  # noqa: E731
    assert rows(plain) == 2 and rows(full) == 4  # price + volume, then one strip each for RSI and MACD
    assert rows(ui.price_figure(df, "Line", studies=E.studies(df, ["Bollinger"]))) == 2  # bands sit on the price


# --------------------------------------------------------------------------- calculators
def test_bond_maths():
    assert C.bond_price(5, 10, 5) == pytest.approx(100.0)  # a bond priced at its coupon is worth par
    assert C.bond_price(0, 10, 5, freq=1) == pytest.approx(100 / 1.05 ** 10)
    y = C.bond_yield(4.25, 10, 98.5)
    assert C.bond_price(4.25, 10, y) == pytest.approx(98.5, abs=1e-6) and 4.4 < y < 4.5
    r = C.bond_analytics(4.25, 10, clean_price=98.5)
    assert r.yield_pct == pytest.approx(y) and 7.5 < r.modified < 8.5 and r.total_coupons == pytest.approx(42.5)
    # duration predicts the price change for a small move in yield
    up = C.bond_price(4.25, 10, y + 0.01)
    assert (up - 98.5) == pytest.approx(-r.dv01, rel=0.01)
    part = C.bond_analytics(4.0, 9.75, yield_pct=4.0)  # three months into a coupon period
    assert C.accrued(4.0, 9.75) == pytest.approx(1.0) and part.price == pytest.approx(100.0, abs=0.05)
    with pytest.raises(ValueError):
        C.bond_analytics(4, 0, yield_pct=4)
    with pytest.raises(ValueError):
        C.bond_analytics(4, 5)


def test_option_maths():
    c = C.black_scholes(100, 100, 365, 20, 5, 0, "call")
    p = C.black_scholes(100, 100, 365, 20, 5, 0, "put")
    assert c.price == pytest.approx(10.4506, abs=1e-3) and p.price == pytest.approx(5.5735, abs=1e-3)  # textbook
    assert c.price - p.price == pytest.approx(100 - 100 * np.exp(-0.05), abs=1e-6)  # put-call parity
    assert c.delta - p.delta == pytest.approx(1.0) and c.gamma == pytest.approx(p.gamma)
    assert c.theta_day < 0 and c.vega_pt > 0 and 0 < c.prob_itm < 1 and c.breakeven == pytest.approx(110.4506, abs=1e-3)
    assert C.implied_vol(c.price, 100, 100, 365, 5, 0, "call") == pytest.approx(20, abs=1e-3)
    assert C.implied_vol(0.0001, 100, 50, 30, 5, 0, "call") is None  # below what it is already worth
    dead = C.black_scholes(120, 100, 0, 30, kind="call")
    assert dead.price == 20 and dead.time_value == 0 and dead.delta == 1
    pay = C.payoff_table(100, 105, 2.0, "call", moves=(-10, 0, 10))
    assert [round(x["profit"]) for x in pay] == [-200, -200, 300] and pay[-1]["return_pct"] == pytest.approx(150)
    with pytest.raises(ValueError):
        C.black_scholes(0, 100, 30, 20)


# --------------------------------------------------------------------------- risk
def _prices():
    idx = pd.bdate_range("2019-01-01", "2026-12-04")
    rng = np.random.default_rng(7)
    mk = pd.Series(np.cumprod(1 + rng.normal(0.0004, 0.01, len(idx))) * 100, index=idx)
    nv = pd.Series(np.cumprod(1 + mk.pct_change().fillna(0) * 2 + rng.normal(0, 0.008, len(idx))) * 50, index=idx)
    fund = (mk * 0.1).loc["2023-07-01":]            # a young fund: no history for the 2020 crash
    fx = pd.Series(1.30, index=idx)
    return {"^GSPC": mk, "GOOGL": nv, "CSP1.L": fund, "ACWI": mk * 1.1, "GBPUSD=X": fx}, fx


POS = [V.Position("GOOGL", "Alphabet", 700.0, "USD", 1.0, False, "Technology", "^GSPC"),
       V.Position("CSP1.L", "Vanguard S&P 500 UCITS ETF", 1300.0, "GBP", 1.0, True, "", "^GSPC")]


def test_positions_from_valuation_rows():
    h = pd.DataFrame([{"ticker": "GOOGL", "name": "Alphabet", "value_base": 700.0, "currency": "USD", "sector": "Technology"},
                      {"ticker": "CSP1.L", "name": "iShares Core S&P 500 UCITS ETF Acc", "value_base": 400.0, "currency": "GBP"},
                      {"ticker": "CSP1.L", "name": "iShares Core S&P 500 UCITS ETF Acc", "value_base": 100.0, "currency": "GBP"},
                      {"ticker": "VWRP.L", "name": "Vanguard FTSE All-World UCITS ETF Acc", "value_base": 500.0,
                       "currency": "GBP", "sector": float("nan")},
                      {"ticker": "DEAD", "name": "x", "value_base": None, "currency": "GBP"}])
    pos = {p.ticker: p for p in V.positions_from(h)}
    assert set(pos) == {"GOOGL", "CSP1.L", "VWRP.L"} and pos["CSP1.L"].value == 500.0
    assert (pos["GOOGL"].usd_share, pos["GOOGL"].fund, pos["GOOGL"].proxy) == (1.0, False, "^GSPC")
    assert (pos["CSP1.L"].usd_share, pos["CSP1.L"].proxy) == (1.0, "^GSPC")  # quoted in pounds, dollars underneath
    assert pos["VWRP.L"].usd_share == pytest.approx(0.62) and pos["VWRP.L"].proxy == "ACWI" and pos["VWRP.L"].sector == ""
    assert V.positions_from(pd.DataFrame()) == []


def test_currency_moves_count_as_risk():
    idx = pd.bdate_range("2026-01-01", periods=5)
    flat = pd.Series(100.0, index=idx)
    fx = pd.Series([1.25, 1.25, 1.30, 1.30, 1.30], index=idx)  # the pound rises 4%
    assert V.to_gbp(flat, "USD", fx).iloc[-1] == pytest.approx(100 / 1.30)
    assert V.to_gbp(flat, "GBP", fx).equals(flat) and V.to_gbp(flat, "USD", None).equals(flat)


def test_var_report():
    prices, fx = _prices()
    rets = V.returns_frame(prices, POS, fx)
    rep = V.var_report(rets, POS)
    assert rep.days == 750 and rep.covered == 2000.0
    assert 0 < rep.var[(95, 1)] < rep.var[(99, 1)] and rep.var[(95, 10)] == pytest.approx(rep.var[(95, 1)] * 10 ** 0.5)
    assert rep.shortfall[95] >= rep.var[(95, 1)] and rep.worst_day[1] < 0 < rep.best_day[1]
    c = rep.contributions.set_index("ticker")
    assert c["risk_pct"].sum() == pytest.approx(100) and c.loc["GOOGL", "risk_pct"] > c.loc["GOOGL", "weight_pct"]
    thin = V.var_report(rets.tail(20), POS)
    assert not thin.var and "Not enough" in thin.notes[0]
    gone = V.var_report(rets[["GOOGL"]], POS)
    assert gone.covered == 700.0 and any("CSP1.L" in n for n in gone.notes)


def test_crash_replay_uses_a_stand_in_for_a_young_fund():
    prices, fx = _prices()
    ev = [V.Event("Then", date(2020, 2, 19), date(2020, 3, 23), "x"), V.Event("Recent", date(2024, 7, 16), date(2024, 8, 5), "y"),
          V.Event("Before history", date(2008, 9, 12), date(2009, 3, 9), "z")]
    summary, detail = V.stress_table(POS, prices, fx, ev)
    then = summary.set_index("event").loc["Then"]
    assert then["stand_ins"] == "CSP1.L" and then["skipped"] == ""
    d = detail[detail["event"] == "Then"].set_index("ticker")
    assert d.loc["CSP1.L", "measured_with"] == "^GSPC" and d.loc["GOOGL", "measured_with"] == "GOOGL"
    mk = V.window_return(prices["^GSPC"], date(2020, 2, 19), date(2020, 3, 23))
    assert d.loc["CSP1.L", "pounds"] == pytest.approx(1300 * mk) and then["pounds"] == pytest.approx(d["pounds"].sum())
    assert summary.set_index("event").loc["Recent", "stand_ins"] == ""
    assert summary.set_index("event").loc["Before history", "skipped"] == "GOOGL, CSP1.L"
    assert V.window_return(prices["CSP1.L"], date(2020, 2, 19), date(2020, 3, 23)) is None


def test_what_if_shocks():
    res = V.shock(POS, V.Scenario("x", market_pct=-20), {"GOOGL": 2.0}).set_index("ticker")
    assert res.loc["GOOGL", "pounds"] == pytest.approx(-280) and res.loc["CSP1.L", "pounds"] == pytest.approx(-260)
    fx = V.shock(POS, V.Scenario("x", pound_pct=10)).set_index("ticker")
    assert fx.loc["GOOGL", "after"] == pytest.approx(700 / 1.1) and fx.loc["CSP1.L", "price_move_pct"] == 0
    tech = V.shock(POS, V.Scenario("x", -12, 0, {"Technology": -50})).set_index("ticker")
    assert tech.loc["GOOGL", "price_move_pct"] == -50 and tech.loc["CSP1.L", "price_move_pct"] == -12  # funds are not "tech"
    half = V.shock([V.Position("VWRP.L", "f", 1000, "GBP", 0.62, True)], V.Scenario("x", pound_pct=-10)).iloc[0]
    assert half["after"] == pytest.approx(1000 * (0.62 / 0.9 + 0.38))
    prices, fxs = _prices()
    b = V.betas(V.returns_frame(prices, POS, fxs), prices["^GSPC"])
    assert 1.6 < b["GOOGL"] < 2.4 and 0.9 < b["CSP1.L"] < 1.1 and V.betas(pd.DataFrame(), None) == {}


# --------------------------------------------------------------------------- menu and typed codes
def test_new_codes_route_to_their_pages_and_views():
    from invterm.app.navigation import PAGE_CODES, VIEW_CODES, route

    assert route("ECO") == {"page": "eco"} and route("macro") == {"page": "eco", "view": "Macro board"}
    assert route("WIRP") == {"page": "eco", "view": "Rate odds"} and route("wb") == {"page": "eco", "view": "Bond yields"}
    assert route("BMAP") == {"page": "bmap"} and route("map") == {"page": "bmap"}
    assert route("CRYP") == {"page": "fxc", "view": "Crypto"} and route("NRG") == {"page": "nrg"}
    assert route("IPO") == {"page": "calendar", "view": "IPOs"}
    assert route("EQS") == {"page": "screener", "view": "Live market screen"}
    assert route("VAR") == {"page": "risk", "view": "Value at risk"} and route("RISK") == {"page": "risk"}
    assert route("YAS") == {"page": "calc", "view": "Bond yield"}
    assert route("GOOGL OVME") == {"page": "calc", "view": "Option value", "ticker": "GOOGL"}
    assert route("DS") == {"page": "ds"} and route("DS export controls") == {"page": "ds", "query": "export controls"}
    assert route("GOOGL SPLC") == {"security": "GOOGL", "section": "Supply chain"}
    assert route("GOOGL OVDV") == {"security": "GOOGL", "section": "Options", "view": "Volatility surface"}
    assert route("GOOGL OMON") == {"security": "GOOGL", "section": "Options"}
    assert route("GOOGL HS") == {"security": "GOOGL", "section": "Peers"} and route("GOOGL G")["section"] == "Chart"
    for code, (page, _) in VIEW_CODES.items():
        assert page in PAGE_CODES and code not in PAGE_CODES, code


def test_view_names_in_codes_exist_on_their_pages():
    """A typed code must name a view its page really has, or it would silently open the first one."""
    import importlib

    from invterm.app.navigation import PAGE_CODES, VIEW_CODES

    for code, (page, view) in VIEW_CODES.items():
        mod = importlib.import_module(f"invterm.app.pages.{PAGE_CODES[page][1]}")
        src = open(mod.__file__, encoding="utf-8").read()
        assert f'"{view}"' in src, (code, view)


# --------------------------------------------------------------------------- pages with data on them
@pytest.fixture()
def fed(monkeypatch, settings, engine):
    """Stand-ins for every network fetch, so each view draws its tables and charts."""
    months = W.contract_months(date(2026, 12, 6), 6)
    path = W.rate_path({c: 96.0 - i * 0.05 for i, (_, c) in enumerate(months)}, months, 3.89)
    path.attrs["as_of"] = date(2026, 12, 4)
    monkeypatch.setattr(W, "econ_calendar", lambda: W.parse_ff_calendar(FF))
    monkeypatch.setattr(W, "fed_path", lambda n=12: path)
    fc = W.parse_imf_datamapper({"values": {"NGDP_RPCH": {"GBR": {"2026": 1.4, "2027": 1.5},
                                                           "USA": {"2026": 1.7, "2027": 2.0}}}}, "NGDP_RPCH", [2026, 2027])
    fc.attrs["source"] = "IMF World Economic Outlook via DBnomics (edition 2025-04)"
    monkeypatch.setattr(W, "forecasts", lambda subject="NGDP_RPCH": fc)
    monkeypatch.setattr(W, "sovereign_yields", lambda: W.sovereign_table(
        {"Germany": [(date(2026, 9, 1), 3.4), (date(2026, 10, 1), 3.42)],
         "United Kingdom": [(date(2026, 9, 1), 5.2), (date(2026, 10, 1), 5.34)]}))
    usd = {"USD": 1.0, "GBP": 1.30, "EUR": 1.08, "JPY": 0.0065, "CHF": 1.17, "CAD": 0.70, "AUD": 0.66, "CNY": 0.15}
    monkeypatch.setattr(W, "fx_snapshot", lambda: {"now": usd, "prev": {**usd, "GBP": 1.29}, "week": usd, "year": usd,
                                                   "as_of": pd.Timestamp("2026-12-04")})
    monkeypatch.setattr(W, "crypto_board", lambda currency="gbp", count=30: W.parse_coingecko(
        [{"name": "Bitcoin", "symbol": "btc", "current_price": 35803, "market_cap_rank": 1, "market_cap": 7e11,
          "total_volume": 4e10, "price_change_percentage_24h_in_currency": 9.7}]))
    cm = W.contract_months(date(2026, 12, 6), 5, start_offset=1)
    curve = N.curve_frame({c: 83.0 - i for i, (_, c) in enumerate(cm)}, cm)
    curve.attrs["as_of"] = date(2026, 12, 4)
    monkeypatch.setattr(N, "futures_curve", lambda name, n=13: curve)
    monkeypatch.setattr(N, "weather", lambda: N.weather_table([{"daily": {"temperature_2m_mean": [10] * 7 + [5] * 7}}]))
    planes = M.parse_adsb({"ac": [{"hex": "a", "flight": "UPS9", "t": "B763", "lat": 60.0, "lon": 25.0,
                                   "alt_baro": 32000, "gs": 450}]})
    monkeypatch.setattr(M, "aircraft", lambda region: (planes, "adsb.lol"))
    monkeypatch.setattr(M, "military_aircraft", lambda: (planes, "adsb.lol"))
    ships = pd.DataFrame([{"lat": 60.3, "lon": 28.6, "name": "NORDIC STAR", "class": "Tanker", "destination": "ROTTERDAM",
                           "speed_kt": 11.2, "heading": 250, "status": "under way", "draught_m": 14.2, "mmsi": 1}])
    monkeypatch.setattr(M, "world_aircraft", lambda wait=0.0: (planes.assign(via="adsb.lol"), {"areas": 33, "typed": 1}))
    monkeypatch.setattr(M, "ships", lambda region, which="Tankers and cargo": (ships, "Digitraffic", ""))
    monkeypatch.setattr(D, "search_sec", lambda *a, **k: D.parse_efts(EFTS))
    monkeypatch.setattr(E, "eqs", lambda criteria, sort="Largest first", size=100: E.parse_screen(
        {"quotes": [{"symbol": "SHEL.L", "shortName": "SHELL PLC", "regularMarketPrice": 3757.5, "marketCap": 2.1e13}]}))
    monkeypatch.setattr(E, "ipo_calendar", lambda months=2: E.parse_nasdaq_ipos({"data": {"priced": {"rows": [
        {"proposedTickerSymbol": "RACV", "companyName": "Research Alliance Corp V", "pricedDate": "12/02/2026",
         "proposedSharePrice": "10.00", "sharesOffered": "6,200,000"}]}}}))
    from invterm.db.session import session_scope
    from invterm.portfolio import service as ps

    with session_scope(engine) as s:
        ps.add_or_update_holding(s, "AAPL", 10, "USD", 150.0)
        ps.add_or_update_holding(s, "VOD.L", 500, "GBP", 0.80)
    return settings


VIEWS = [("eco", v) for v in ("Releases", "Rate odds", "Forecasts", "Bond yields", "Macro board")] + \
        [("fxc", v) for v in ("Currency crosses", "Pound forwards", "Crypto")] + \
        [("nrg", v) for v in ("Futures curves", "Weather and demand")] + \
        [("risk", v) for v in ("Value at risk", "Crash replays", "What-if shocks")] + \
        [("calc", v) for v in ("Bond yield", "Option value")] + \
        [("ds", v) for v in ("US filings (SEC)", "UK announcements (RNS)")] + \
        [("screener", "Live market screen"), ("calendar", "IPOs"), ("bmap", "")]


@pytest.mark.parametrize("page,view", VIEWS)
def test_each_view_draws_with_data(fed, page, view):
    script = f"""
import streamlit as st
from invterm.app import ui
ui.install_table_clicks()
ui.start_run("{page}")
if {view!r}:
    st.session_state["{page}_goto_view"] = {view!r}
st.session_state["ds_goto_q"] = "export controls"
from invterm.app.pages import {page} as p
p.render()
ui.open_pending()
"""
    at = AppTest.from_string(script, default_timeout=90)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    if view:
        assert at.session_state[f"{page}_view"] == view  # the typed code really opened that view
    assert not [w.value for w in at.warning], [w.value for w in at.warning]
