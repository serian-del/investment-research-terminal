"""BMAP · World Map: aircraft in the air, ships at sea, and the ports, refineries, mines and narrow sea lanes
that commodity prices depend on."""
from __future__ import annotations

import base64
import time

import pandas as pd
import pydeck as pdk
import streamlit as st

from invterm.app import ui
from invterm.app.common import page_title
from invterm.app.theme import AMBER, DOWN, INFO, MUTED, PANEL, TEXT, UP
from invterm.terminal import worldmap as M

SITE_COLOUR = {"Chokepoint": AMBER, "Oil port": "#F78C6C", "Oil storage": "#F78C6C", "LNG terminal": "#7FDBCA",
               "Refinery": "#C792EA", "Mine": "#B0B7C3", "Bulk port": "#B0B7C3", "Container port": "#8899AA"}
PLANE_COLOUR = {"Cargo": UP, "Business jet": "#C792EA", "Military": DOWN, "Passenger and other": "#93A1B3"}
SHIP_COLOUR = {"Tanker": AMBER, "Cargo": INFO, "Passenger": "#7FDBCA", "Other": "#5E6B7A", "Fishing": "#5E6B7A",
               "Tug": "#5E6B7A"}
PLANE_FILTERS = ["All aircraft", "Cargo", "Business jets", "Military (worldwide)"]
SHIP_FILTERS = ["Tankers and cargo", "Tankers only", "All ships"]


PLANE_ORDER = ["Passenger and other", "Cargo", "Business jet", "Military"]   # drawn in this order, last on top


def plane_note(info: dict) -> str:
    """One line on how the whole-world aircraft picture was put together, and what is missing from it."""
    if not info:
        return ""
    areas = f"adsb.lol and adsb.fi add the aircraft type around the {info.get('areas', 0)} busiest areas"
    if info.get("opensky"):
        text = f"Aircraft: OpenSky Network for the whole world; {areas}."
    else:
        why = info.get("opensky_note") or "OpenSky Network has not answered yet"
        text = (f"Aircraft: {why}, so only the {info.get('areas', 0)} busiest areas and military aircraft are "
                "shown (adsb.lol and adsb.fi).")
        if not info.get("account"):
            text += " A free OpenSky account makes the whole-world picture dependable."
    if info.get("loading"):
        text += f" Still loading: {info.get('answered', 0)} of {info.get('parts', 0)} pieces so far."
    return text


def _planes(region: str, which: str) -> tuple[pd.DataFrame, str]:
    """(aircraft, the line that says where they came from)."""
    if which == "Military (worldwide)":
        df, src = M.military_aircraft()
        return df, f"Aircraft: {src}." if len(df) else ""
    if region == "World":
        df, info = M.world_aircraft(0.0)
        note = plane_note(info)
    else:
        df, src = M.aircraft(region)
        note = f"Aircraft: {src}." if len(df) else ""
    if len(df) and which == "Cargo":
        df = df[df["class"] == "Cargo"]
    elif len(df) and which == "Business jets":
        df = df[df["class"] == "Business jet"]
    return df, note


def _ships(region: str, which: str) -> tuple[pd.DataFrame, str, str]:
    df, src, note = M.ships(region, which)
    if len(df) and which == "Tankers only":
        df = df[df["class"] == "Tanker"]
    elif len(df) and which == "Tankers and cargo":
        df = df[df["class"].isin(["Tanker", "Cargo"])]
    return df, src, note


def _num(v):
    return None if v is None or v != v else float(v)


def _whole(v):
    try:
        return str(int(float(v))) if v not in (None, "") and float(v) == float(v) else None
    except (TypeError, ValueError, OverflowError):
        return str(v)


def _rgb(colour: str, alpha: int = 235) -> list[int]:
    c = colour.lstrip("#")
    return [int(c[i:i + 2], 16) for i in (0, 2, 4)] + [alpha]


# one small white aircraft drawn pointing north; the map tints it by kind and turns it to the heading
_PLANE_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64"><path fill="white" '
              'd="M32 2c-2.600 0-4 3-4 7v15L4 38v6l24-7v13l-7 5v5l11-3 11 3v-5l-7-5V37l24 7v-6L36 24V9c0-4-1.400-7-4-7z"/>'
              '</svg>')
PLANE_ICON = "data:image/svg+xml;base64," + base64.b64encode(_PLANE_SVG.encode()).decode()
# sizes are distances on the ground, so marks shrink as the map zooms out to the whole world and grow as it
# zooms in; the layers set the smallest and largest they may be drawn
PLANE_SIZE = {"Passenger and other": 42_000}
PLANE_SIZE_NOTABLE = 60_000
SHIP_ORDER = ["Other", "Fishing", "Tug", "Passenger", "Cargo", "Tanker"]


def plane_points(planes: pd.DataFrame) -> list[dict]:
    """One dict per aircraft for the map: where it is, which way it points, and the three hover lines."""
    out = []
    order = {c: i for i, c in enumerate(PLANE_ORDER)}   # cargo, business and military are drawn last, on top
    rows = sorted(planes.to_dict("records"), key=lambda r: order.get(r.get("class"), 0)) if len(planes) else []
    for r in rows:
        alt, spd, hdg = _num(r.get("altitude_ft")), _num(r.get("speed_kt")), _num(r.get("heading"))
        cls = r.get("class") or "Passenger and other"
        out.append({"id": str(r.get("hex") or ""), "lat": round(float(r["lat"]), 4), "lon": round(float(r["lon"]), 4),
                    "title": f"✈ {r.get('callsign') or ''}", "sub": str(r.get("model") or r.get("type") or cls),
                    "more": " · ".join(x for x in ["" if alt is None else f"{int(alt):,} ft",
                                                   "" if spd is None else f"{int(spd)} kt"] if x),
                    "color": _rgb(PLANE_COLOUR.get(cls, MUTED), 170 if cls == "Passenger and other" else 255),
                    "size": PLANE_SIZE.get(cls, PLANE_SIZE_NOTABLE), "angle": 0.0 if hdg is None else -hdg, "icon": "plane"})
    return out


def ship_points(ships: pd.DataFrame) -> list[dict]:
    out = []
    order = {c: i for i, c in enumerate(SHIP_ORDER)}   # tankers and cargo ships are drawn last, on top
    rows = sorted(ships.to_dict("records"), key=lambda r: order.get(r.get("class"), 0)) if len(ships) else []
    for r in rows:
        spd, dr = _num(r.get("speed_kt")), _num(r.get("draught_m"))
        cls = r.get("class") or "Other"
        flag = "" if r.get("destination") else M.flag_of(r.get("mmsi"), r.get("flag_code"))
        out.append({"id": _whole(r.get("mmsi")) or "", "lat": round(float(r["lat"]), 4),
                    "lon": round(float(r["lon"]), 4),
                    "title": f"⛴ {r.get('name') or ''}",
                    "sub": cls + (f" → {r['destination']}" if r.get("destination") else f" · {flag}" if flag else ""),
                    "more": " · ".join(x for x in [r.get("status") or "", "" if spd is None else f"{spd:.1f} kt",
                                                   "" if not dr else f"draught {dr:.1f} m"] if x),
                    "color": _rgb(SHIP_COLOUR.get(cls, MUTED), 230),
                    "size": 3_400 if cls == "Tanker" else 2_900 if cls == "Cargo" else 2_200})
    return out


def site_points(sites: pd.DataFrame) -> list[dict]:
    return [{"id": str(r["name"]), "lat": float(r["lat"]), "lon": float(r["lon"]), "title": f"◉ {r['name']}",
             "sub": str(r["kind"]), "more": str(r.get("note") or ""),
             "color": _rgb(SITE_COLOUR.get(r["kind"], MUTED), 245),
             "size": 26_000 if r["kind"] == "Chokepoint" else 20_000,
             "label": r["name"] if r["kind"] == "Chokepoint" else ""}
            for r in (sites.to_dict("records") if len(sites) else [])]


def figure(region: M.Region, sites: pd.DataFrame, planes: pd.DataFrame, ships: pd.DataFrame,
           selected: dict | None = None, view: dict | None = None) -> pdk.Deck:
    """The map. Aircraft are small aircraft shapes pointing the way they fly; ships and sites are dots.
    `selected` is what the user clicked: it gets a ring and a label, the path it has flown or sailed while
    selected, and (for a flight with a known route) the line between its two airports. The three clickable
    layers are named after what they hold, and every point carries its id, so a click leads back to its row."""
    px = pdk.types.String("pixels")
    layers = []
    if selected and selected.get("route"):
        o, d = selected["route"]["origin"], selected["route"]["destination"]
        here = [selected["lon"], selected["lat"]]
        legs = [{"a": [o["lon"], o["lat"]], "b": here, "c": _rgb(AMBER, 230)},
                {"a": here, "b": [d["lon"], d["lat"]], "c": _rgb(AMBER, 110)}]
        layers.append(pdk.Layer("GreatCircleLayer", id="route", data=legs, get_source_position="a",
                                get_target_position="b", get_source_color="c", get_target_color="c", get_width=2))
        ends = [{"lon": o["lon"], "lat": o["lat"], "label": o["code"]}, {"lon": d["lon"], "lat": d["lat"], "label": d["code"]}]
        layers.append(pdk.Layer("ScatterplotLayer", id="airports", data=ends, get_position="[lon, lat]",
                                get_fill_color=_rgb(AMBER), get_radius=5, radius_units=px))
        layers.append(pdk.Layer("TextLayer", id="airport_names", data=ends, get_position="[lon, lat]",
                                get_text="label", get_size=13, get_color=_rgb(AMBER), get_pixel_offset=[20, -12]))
    if selected and len(selected.get("trail") or []) > 1:
        layers.append(pdk.Layer("PathLayer", id="trail", data=[{"path": [[b, a] for a, b in selected["trail"]]}],
                                get_path="path", get_color=_rgb(TEXT, 230), width_min_pixels=2.5, get_width=2))
    if len(ships):
        layers.append(pdk.Layer("ScatterplotLayer", id="ship", data=ship_points(ships), get_position="[lon, lat]",
                                get_fill_color="color", get_radius="size", radius_min_pixels=1.7,
                                radius_max_pixels=5, pickable=True, auto_highlight=True))
    if len(sites):
        pts = site_points(sites)
        layers.append(pdk.Layer("ScatterplotLayer", id="site", data=pts, get_position="[lon, lat]",
                                get_fill_color="color", get_radius="size", radius_min_pixels=3.2,
                                radius_max_pixels=7.5, stroked=True,
                                get_line_color=[17, 17, 17, 255], line_width_min_pixels=1, pickable=True,
                                auto_highlight=True))
        layers.append(pdk.Layer("TextLayer", id="site_names", data=[p for p in pts if p["label"]],
                                get_position="[lon, lat]", get_text="label", get_size=70_000,
                                size_units=pdk.types.String("meters"), size_min_pixels=8.5, size_max_pixels=12.5,
                                get_color=_rgb(TEXT, 215), get_text_anchor=pdk.types.String("start"),
                                get_pixel_offset=[9, -8]))
    if len(planes):
        layers.append(pdk.Layer("IconLayer", id="plane", data=plane_points(planes), get_position="[lon, lat]",
                                get_icon="icon", get_size="size", size_units=pdk.types.String("meters"),
                                size_min_pixels=4.5, size_max_pixels=24, get_color="color", get_angle="angle",
                                icon_atlas=pdk.types.String(PLANE_ICON),
                                icon_mapping={"plane": {"x": 0, "y": 0, "width": 64, "height": 64, "anchorY": 32,
                                                        "mask": True}},
                                pickable=True, auto_highlight=True))
    if selected:
        mark = [{"lon": selected["lon"], "lat": selected["lat"], "label": selected["label"]}]
        layers.append(pdk.Layer("ScatterplotLayer", id="ring", data=mark, get_position="[lon, lat]", stroked=True,
                                filled=False, get_line_color=_rgb(AMBER, 255), get_radius=17, radius_units=px,
                                line_width_min_pixels=2.5))
        layers.append(pdk.Layer("TextLayer", id="ring_name", data=mark, get_position="[lon, lat]", get_text="label",
                                get_size=14, get_color=_rgb(AMBER, 255), get_text_anchor=pdk.types.String("start"),
                                get_pixel_offset=[22, -16]))
    v = view or {}
    return pdk.Deck(layers=layers, map_style="dark",
                    initial_view_state=pdk.ViewState(latitude=v.get("lat", region.lat), longitude=v.get("lon", region.lon),
                                                     zoom=v.get("zoom", region.zoom)),
                    tooltip={"html": "<b>{title}</b><br/>{sub}<br/>{more}<br/><i>click for details</i>",
                             "style": {"backgroundColor": PANEL, "color": TEXT, "fontSize": "12px",
                                       "border": f"1px solid {AMBER}", "maxWidth": "320px"}})


def legend_html(planes: pd.DataFrame, ships: pd.DataFrame, sites: pd.DataFrame) -> str:
    """The key under the map: one coloured mark per kind that is on it, with a count for aircraft and ships."""
    bits = []

    def add(mark, colour, text):
        bits.append(f'<span style="white-space:nowrap"><span style="color:{colour}">{mark}</span> '
                    f'{ui.esc(text)}</span>')

    for cls, col in PLANE_COLOUR.items():
        n = int((planes["class"] == cls).sum()) if len(planes) else 0
        if n:
            add("✈", col, f"{cls} ({n:,})")
    for cls in reversed(SHIP_ORDER):
        n = int((ships["class"] == cls).sum()) if len(ships) else 0
        if n and cls in ("Tanker", "Cargo", "Passenger"):
            add("●", SHIP_COLOUR[cls], f"{cls} ship ({n:,})")
    other = int((~ships["class"].isin(["Tanker", "Cargo", "Passenger"])).sum()) if len(ships) else 0
    if other:
        add("●", SHIP_COLOUR["Other"], f"Other ship ({other:,})")
    for kind in (dict.fromkeys(sites["kind"]) if len(sites) else []):
        add("◉", SITE_COLOUR.get(kind, MUTED), kind)
    return (f'<div style="display:flex;flex-wrap:wrap;gap:2px 18px;font-size:12px;color:{MUTED};margin:2px 0 6px">'
            + "".join(bits) + "</div>")


def _summary(planes: pd.DataFrame, ships: pd.DataFrame, sites: pd.DataFrame):
    k = st.columns(5)
    k[0].metric("Aircraft shown", f"{len(planes):,}")
    k[1].metric("Cargo flights", f"{int((planes['class'] == 'Cargo').sum()):,}" if len(planes) else "0")
    k[2].metric("Business jets", f"{int((planes['class'] == 'Business jet').sum()):,}" if len(planes) else "0")
    tankers = ships[ships["class"] == "Tanker"] if len(ships) else ships
    k[3].metric("Tankers shown", f"{len(tankers):,}")
    waiting = int(tankers["status"].isin(["at anchor", "moored"]).sum()) if len(tankers) else 0
    k[4].metric("Tankers at anchor or moored", f"{waiting:,}")


# --------------------------------------------------------------------------- what is selected
KINDS = ("plane", "ship", "site")
SEL, MAP_SIG, VIEW, FIG_N, TBL_N = "bmap_sel", "bmap_map_sig", "bmap_view", "bmap_fig_n", "bmap_tbl_n"


def fig_key() -> str:
    return f"bmap_fig_{st.session_state.get(FIG_N, 0)}"


def clicked_object(state) -> tuple | None:
    """What the map says is picked: (kind, position in its layer, id), or None when nothing is."""
    try:
        sel = (state or {}).get("selection") or {}
        objs, idx = sel.get("objects") or {}, sel.get("indices") or {}
    except AttributeError:
        return None
    for kind in KINDS:
        got = objs.get(kind) or []
        if got and hasattr(got[0], "get") and got[0].get("id") not in (None, ""):
            return kind, (list(idx.get(kind) or [None]))[0], str(got[0]["id"])
    return None


def select(kind: str, ident: str, origin: str):
    """Make one aircraft, ship or site the selected one. Picked from a table, the map moves to it."""
    st.session_state[SEL] = {"kind": kind, "id": str(ident), "origin": origin, "trail": []}
    if origin == "table":
        st.session_state[FIG_N] = st.session_state.get(FIG_N, 0) + 1   # a fresh map, centred on it
        st.session_state.pop(MAP_SIG, None)


def _sync_map_click():
    """Turn a click on the map into the selection. The map remembers its pick as a position in a layer, so
    when fresh data arrives it can report a different aircraft in the same slot: that is not a click and is
    ignored. Clicking the selected thing again, or empty map, lets go."""
    sig, last = clicked_object(st.session_state.get(fig_key())), st.session_state.get(MAP_SIG)
    if sig == last:
        return
    st.session_state[MAP_SIG] = sig
    cur = st.session_state.get(SEL)
    if sig is None:   # the map had a pick and now has none: the user let go
        st.session_state.pop(SEL, None)
        return
    if last and sig[:2] == last[:2]:
        return
    if not (cur and cur["kind"] == sig[0] and cur["id"] == sig[2]):
        select(sig[0], sig[2], "map")


def resolve(sel: dict | None, planes: pd.DataFrame, ships: pd.DataFrame, sites: pd.DataFrame) -> dict | None:
    """Find the selected thing in the fresh data and remember where it has been. When it has left the view
    (out of range, landed, filtered away) the last known row is kept and marked as gone."""
    if not sel:
        return None
    frame, col = {"plane": (planes, "hex"), "ship": (ships, "mmsi"), "site": (sites, "name")}[sel["kind"]]
    if len(frame) and col in frame:   # a ship's radio number is compared as a whole number, the rest as text
        ids = frame[col].map(_whole) if sel["kind"] == "ship" else frame[col].astype(str)
        hit = frame[ids == sel["id"]]
    else:
        hit = frame.iloc[0:0]
    if len(hit):
        sel["row"] = {k: (None if isinstance(v, float) and v != v else v) for k, v in hit.iloc[0].to_dict().items()}
        sel["gone"] = False
    elif sel.get("row"):
        sel["gone"] = True
    else:
        return None
    row = sel["row"]
    sel["lat"], sel["lon"] = float(row["lat"]), float(row["lon"])
    sel["label"] = str(row.get("callsign") or row.get("name") or sel["id"])
    if sel["kind"] != "site":
        here = (round(sel["lat"], 4), round(sel["lon"], 4))
        if not sel["trail"] or sel["trail"][-1] != here:
            sel["trail"] = (sel["trail"] + [here])[-240:]
    return sel


def _view(region: M.Region, sel: dict | None) -> dict:
    """Where the map is centred. It stays put (so your own zoom and pan survive each refresh) until a row is
    picked from a table, which moves it to that aircraft, ship or site."""
    v = st.session_state.get(VIEW)
    if not v or v.get("region") != region.name:
        v = {"region": region.name, "lat": region.lat, "lon": region.lon, "zoom": region.zoom}
    if sel and sel.get("origin") == "table" and v.get("focus") != (sel["kind"], sel["id"]):
        v = {"region": region.name, "lat": sel["lat"], "lon": sel["lon"], "zoom": max(region.zoom, 6.5),
             "focus": (sel["kind"], sel["id"])}
    st.session_state[VIEW] = v
    return v


# --------------------------------------------------------------------------- the side panel
def _kv(rows: list[tuple[str, object]]):
    rows = [(k, ui.esc(str(v))) for k, v in rows if v not in (None, "", "—")]
    if rows:
        st.markdown(ui.kv(rows), unsafe_allow_html=True)


def _let_go(label: str = "Clear selection"):
    if st.button(label, key="bmap_clear", width="stretch"):
        st.session_state.pop(SEL, None)
        st.rerun(scope="fragment")


def _gone_note(sel: dict, what: str):
    if sel.get("gone"):
        st.caption(f"This {what} is no longer in the view (out of range of the receivers, or filtered out). "
                   "These are its last known details.")


def plane_panel(sel: dict):
    r = sel["row"]
    rec = M.aircraft_record(r.get("hex") or "")
    route = M.flight_route(r.get("callsign") or "") if not sel.get("gone") else sel.get("route") or {}
    prog = M.route_progress(route, sel["lat"], sel["lon"], r.get("speed_kt"))
    sel["route"] = route if prog else None   # a stored route that the position contradicts is not drawn
    ui.panel_head(f"✈ {r.get('callsign') or r.get('hex')}", right=r.get("class") or "")
    _gone_note(sel, "aircraft")
    if prog:
        o, d = route["origin"], route["destination"]
        st.markdown(f'<div class="verdict"><div class="head">{ui.esc(o["code"])} → {ui.esc(d["code"])}</div><ul>'
                    f'<li>{ui.esc(o["city"] or o["name"])} to {ui.esc(d["city"] or d["name"])}</li></ul></div>',
                    unsafe_allow_html=True)
        st.progress(min(1.0, prog["pct"] / 100), text=f"{prog['pct']:.0f}% of the way · {prog['left_nm']:,.0f} nm to go"
                    + (f" · about {prog['minutes_left'] / 60:.1f} h" if prog.get("minutes_left", 0) >= 90
                       else f" · about {prog['minutes_left']:.0f} min" if prog.get("minutes_left") else ""))
    alt, spd = _num(r.get("altitude_ft")), _num(r.get("speed_kt"))
    climb = M.climb_word(r.get("climb_fpm"))
    squawk = str(r.get("squawk") or "")
    _kv([("Airline or operator", (route or {}).get("airline") or r.get("operator") or rec.get("owner")),
         ("Flight number", (route or {}).get("flight") if prog else ""),
         ("Aircraft", " ".join(x for x in [rec.get("maker"), rec.get("type_name")] if x) or r.get("model")),
         ("Type code", r.get("type")), ("Registration", r.get("registration") or rec.get("registration")),
         ("Registered in", rec.get("country")),
         ("Altitude", None if alt is None else f"{int(alt):,} ft" + (f", {climb}" if climb else "")),
         ("Speed over ground", None if spd is None else f"{int(spd)} kt ({spd * 1.852:,.0f} km/h)"),
         ("Heading", M.compass(r.get("heading"))),
         ("Transponder code", squawk + (f" · {M.SQUAWKS[squawk]}" if squawk in M.SQUAWKS else "")),
         ("Position", f"{sel['lat']:.3f}, {sel['lon']:.3f}")])
    if squawk in M.SQUAWKS:
        st.warning(f"This aircraft is sending the {M.SQUAWKS[squawk]} ({squawk}).")
    if rec.get("photo"):
        st.image(rec["photo"], caption="Photo: airport-data.com", width=220)
    c = st.columns(2)
    if r.get("hex"):
        c[0].link_button("Follow it live", f"https://globe.adsb.lol/?icao={r['hex']}", width="stretch",
                         help="Opens the free tracker with this aircraft's full path.")
    with c[1]:
        _let_go()
    st.caption("The route is the one scheduled for this flight number; a charter or a diversion can differ. "
               "The white line is where it has flown since you picked it."
               if prog else "No scheduled route is published for this callsign (usual for private, cargo charter "
                            "and military flights). The white line is where it has flown since you picked it.")


def ship_details(row: dict) -> dict:
    """The selected ship's row, filled in from its own page on the ship feed where the row is blank: the
    world view carries only position, name, kind and size, so destination and draught arrive here."""
    rec = M.ship_record(row.get("mmsi"))
    known = {k: v for k, v in row.items() if v not in (None, "") and v == v}
    return {**rec, **known}


def _heard(minutes) -> str | None:
    m = _num(minutes)
    if m is None:
        return None
    return "just now" if m < 2 else f"{m:.0f} minutes ago" if m < 90 else f"{m / 60:.0f} hours ago"


def ship_panel(sel: dict):
    r = ship_details(sel["row"])
    ui.panel_head(f"⛴ {r.get('name') or r.get('mmsi')}", right=r.get("class") or "")
    _gone_note(sel, "ship")
    dest, port = r.get("destination") or "", M.port_name(r.get("destination") or "")
    if dest:
        st.markdown(f'<div class="verdict"><div class="head">→ {ui.esc(port or dest)}</div><ul>'
                    f'<li>{ui.esc("Destination as typed by the crew" + (f": {dest}" if port else ""))}</li></ul></div>',
                    unsafe_allow_html=True)
    spd, dr = _num(r.get("speed_kt")), _num(r.get("draught_m"))
    ln, bm = _num(r.get("length_m")), _num(r.get("beam_m"))
    eta = M.decode_ais_eta(r.get("eta_raw"))
    flag = M.flag_of(r.get("mmsi"), r.get("flag_code"))
    dwt = _num(r.get("deadweight_t"))
    _kv([("Doing", r.get("status")), ("Near", r.get("near")),
         ("Speed", None if spd is None else f"{spd:.1f} kt"),
         ("Heading", M.compass(r.get("heading"))),
         ("Arrival (crew's entry)", None if eta is None else pd.Timestamp(eta).tz_convert("Europe/London")
          .strftime("%a %d %b %H:%M UK")),
         ("Draught", None if not dr else f"{dr:.1f} m"),
         ("Size", None if not ln else f"{ln:.0f} m long" + (f", {bm:.0f} m wide" if bm else "")),
         ("Kind of ship", str(r.get("ship_type") or "").capitalize()),
         ("Can carry", None if not dwt else f"{dwt:,.0f} tonnes"), ("Built", _whole(r.get("built"))),
         ("Flag", flag), ("IMO number", _whole(r.get("imo"))), ("Radio number (MMSI)", _whole(r.get("mmsi"))),
         ("Radio callsign", r.get("radio_callsign")), ("Position", f"{sel['lat']:.3f}, {sel['lon']:.3f}"),
         ("Last heard", _heard(r.get("age_min")))])
    if r.get("class") == "Tanker" and flag in M.FLAGS_OF_NOTE:
        st.caption(f"{flag} is a small ship register. Sanctions trackers report that many older tankers carrying "
                   "Russian oil sail under registers like it. That is a reason to look closer, not proof of anything.")
    c = st.columns(2)
    if r.get("mmsi"):
        c[0].link_button("Ship's page", f"https://www.marinetraffic.com/en/ais/details/ships/mmsi:{_whole(r['mmsi'])}",
                         width="stretch", help="Opens MarineTraffic's free page for this ship (photos, past ports).")
    with c[1]:
        _let_go()
    st.caption("Draught is how deep the ship sits: a tanker with a deep draught is loaded, a shallow one is empty "
               "or part-loaded. Destination, arrival time and draught are typed in by the crew and can be out of "
               "date. The white line is where it has sailed since you picked it.")


def site_panel(sel: dict, planes: pd.DataFrame, ships: pd.DataFrame):
    r = sel["row"]
    ui.panel_head(f"◉ {r.get('name')}", right=r.get("kind") or "")
    st.markdown(f'<div class="verdict"><div class="head">Why it matters</div><ul><li>{ui.esc(r.get("note") or "")}'
                '</li></ul></div>', unsafe_allow_html=True)
    tkr = str(r.get("moves") or "").strip()
    if tkr:
        from invterm.terminal import security as sec

        q = sec.live_quote(tkr) or {}
        px, prev = q.get("price"), q.get("prev")
        c = st.columns([1.2, 1])
        c[0].metric(f"Moves with {tkr}", "—" if not px else f"{px:,.2f}",
                    None if not (px and prev) else f"{(px / prev - 1) * 100:+.2f}% today")
        c[1].markdown("&nbsp;")
        if c[1].button("Open chart", key="bmap_site_chart", width="stretch"):
            ui.request_open("security", tkr)
            st.rerun()
    near = M.nearby(ships, sel["lat"], sel["lon"], NEAR_NM)
    air = M.nearby(planes, sel["lat"], sel["lon"], NEAR_NM)
    tank = near[near["class"] == "Tanker"] if len(near) else near
    k = st.columns(3)
    k[0].metric("Ships near", f"{len(near):,}")
    k[1].metric("Tankers", f"{len(tank):,}",
                f"{int(tank['status'].isin(['at anchor', 'moored']).sum())} waiting" if len(tank) else None,
                delta_color="off", delta_arrow="off")
    k[2].metric("Aircraft", f"{len(air):,}")
    if len(near):
        out = near.head(40).rename(columns={"name": "Ship", "class": "Kind", "status": "Doing",
                                            "distance_nm": "Away nm"}).round({"Away nm": 1})
        _pick_table(out[["Ship", "Kind", "Doing", "Away nm"]], [("ship", _whole(m) or "") for m in near.head(40)["mmsi"]],
                    "bmap_near", 260)
        st.caption(f"Ships within {NEAR_NM:.0f} nautical miles, nearest first. Click one to select it.")
    elif not len(ships):
        st.caption("No live ship feed covers this site in the current view, so nearby ships are not counted.")
    _let_go()


def guide_panel(sites: pd.DataFrame, ships: pd.DataFrame):
    ui.panel_head("CLICK ANYTHING ON THE MAP")
    st.caption("Type a flight number, callsign, registration or ship's name above to find it anywhere in the "
               "world. Or click an aircraft, a ship or a site to ring it on the map and see its details here: "
               "where a flight is going, where a tanker is headed and how deep it sits, what a port moves. Click "
               "it again to let go. The tables under the map work the same way.")
    act = M.site_activity(sites, ships, NEAR_NM) if len(sites) and len(ships) else pd.DataFrame()
    if len(act):
        ui.panel_head("BUSIEST SITES NOW", right=f"ships within {NEAR_NM:.0f} nm")
        top = act.head(8).rename(columns={"name": "Site", "ships": "Ships", "tankers": "Tankers",
                                          "waiting": "Tankers waiting"})
        _pick_table(top[["Site", "Ships", "Tankers", "Tankers waiting"]],
                    [("site", n) for n in act.head(8)["name"]], "bmap_busy", 330)
        st.caption("A queue of tankers waiting off an oil port can mean a loading delay, bad weather or buyers "
                   "holding back.")


# --------------------------------------------------------------------------- find one flight or ship
FIND, FOUND = "bmap_find", "bmap_found"
SHIP_COLUMNS = ["lat", "lon", "name", "class", "destination", "speed_kt", "heading", "status", "draught_m", "mmsi",
                "imo", "radio_callsign", "eta_raw", "length_m", "beam_m", "flag_code", "age_min"]


def search(text: str, planes: pd.DataFrame, ships: pd.DataFrame) -> dict:
    """Everything that matches what was typed: first what is already on the map, then aircraft and ships
    anywhere in the world from the free feeds. Returns the two result frames and the flight's route."""
    lp, ls = M.search_local(text, planes, ships)
    wp, ws = M.find_aircraft(text), M.find_ships(text)
    fp = pd.concat([f for f in (lp, wp) if len(f)], ignore_index=True) if len(lp) or len(wp) else pd.DataFrame()
    fs = pd.concat([f for f in (ls, ws) if len(f)], ignore_index=True) if len(ls) or len(ws) else pd.DataFrame()
    if len(fp):
        fp = fp.drop_duplicates("hex").head(12)
    if len(fs):
        fs = fs.assign(mmsi=fs["mmsi"].map(_whole)).drop_duplicates("mmsi").head(12)
    q = M._compact(text)
    return {"q": text, "planes": fp, "ships": fs, "route": M.flight_route(q) if M.FLIGHT_NUMBER.match(q) else {}}


def result_rows(found: dict) -> tuple[pd.DataFrame, list[tuple[str, str]]]:
    """The search results as one small table, and what each row selects."""
    rows, idents = [], []
    for r in found["planes"].to_dict("records") if len(found["planes"]) else []:
        alt = _num(r.get("altitude_ft"))
        rows.append({"Found": f"✈ {r.get('callsign') or r.get('hex')}",
                     "What": " ".join(str(x) for x in [r.get("registration"), r.get("model") or r.get("type")] if x),
                     "Where": "on the ground" if r.get("on_ground") else "" if alt is None else f"{int(alt):,} ft"})
        idents.append(("plane", str(r.get("hex") or "")))
    for r in found["ships"].to_dict("records") if len(found["ships"]) else []:
        near = r.get("near") if isinstance(r.get("near"), str) else ""
        rows.append({"Found": f"⛴ {r.get('name')}", "What": r.get("class") or "",
                     "Where": near or (f"→ {r['destination']}" if r.get("destination") else r.get("status") or "")})
        idents.append(("ship", _whole(r.get("mmsi")) or ""))
    return pd.DataFrame(rows), idents


def no_match_note(found: dict) -> str:
    route = found.get("route") or {}
    if route:
        o, d = route["origin"], route["destination"]
        return (f"{found['q'].upper()} is {route.get('airline') or 'a scheduled'} flight from "
                f"{o['city'] or o['name']} to {d['city'] or d['name']}. No aircraft is flying under that number "
                f"right now. Airlines sometimes fly under a different callsign: type "
                f"{(route.get('callsign') or '')[:3] or 'the airline code'} to list its flights on the map.")
    return ("Nothing in the air or at sea matches that right now. Try a flight number (BA117), a callsign "
            "(BAW117), a registration (G-XLEA), an airline's three letters (BAW) or the start of a ship's name.")


def search_box(planes: pd.DataFrame, ships: pd.DataFrame):
    """The box above the side panel. One match is selected straight away and the map moves to it; several
    are listed to choose from."""
    ui.panel_head("FIND A FLIGHT OR SHIP")
    text = (st.text_input("Find a flight or ship", key=FIND, label_visibility="collapsed",
                          placeholder="e.g. BA117 or a ship's name") or "").strip()
    if len(M._compact(text)) < 2:
        st.session_state.pop(FOUND, None)
        return
    found = st.session_state.get(FOUND)
    if not found or found["q"] != text:
        with st.spinner("Looking everywhere..."):
            found = st.session_state[FOUND] = search(text, planes, ships)
        table, idents = result_rows(found)
        if len(idents) == 1:
            select(*idents[0], "table")
            try:
                st.rerun(scope="fragment")
            except st.errors.StreamlitAPIException:   # the whole page is running, not just the map
                st.rerun()
    table, idents = result_rows(found)
    if not idents:
        st.caption(no_match_note(found))
    elif len(idents) > 1:
        _pick_table(table, idents, "bmap_found_tbl", 250)
        st.caption(f"{len(idents)} matches. Click one to ring it and move the map to it.")


def follow(sel: dict | None, planes: pd.DataFrame, ships: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Keep the picked aircraft or ship on the map when the view in front of you does not hold it: one found
    by search on the far side of the world, or one that has flown out of the region."""
    if not sel or sel.get("kind") not in ("plane", "ship"):
        return planes, ships
    if sel["kind"] == "plane":
        if not (len(planes) and "hex" in planes and (planes["hex"].astype(str) == sel["id"]).any()):
            row = M.aircraft_by_address(sel["id"])
            if row:
                planes = pd.concat([planes, pd.DataFrame([row])], ignore_index=True)
    elif not (len(ships) and "mmsi" in ships and (ships["mmsi"].map(_whole) == sel["id"]).any()):
        row = M.ship_record(sel["id"])
        if row:
            ships = pd.concat([ships, pd.DataFrame([{k: row.get(k) for k in SHIP_COLUMNS}])], ignore_index=True)
    return planes, ships


NEAR_NM = 30.0
TABLE_ROWS = 15_000   # the most rows a table under the map holds
QUICK = "bmap_quick"  # True while the page redraws every few seconds because the world is still loading


def _pick_table(df: pd.DataFrame, idents: list[tuple[str, str]], key: str, height: int = 420,
                column_config: dict | None = None):
    """A table whose rows select an aircraft, ship or site on the map."""
    n = st.session_state.get(TBL_N, 0)
    ev = ui._ORIG_DATAFRAME(df, hide_index=True, height=ui.fit_height(df, height), key=f"{key}__{n}",
                            on_select="rerun", selection_mode="single-row", column_config=column_config)
    rows = getattr(getattr(ev, "selection", None), "rows", None) or []
    if rows and rows[0] < len(idents):
        st.session_state[TBL_N] = n + 1   # the row lets go, so the same one can be picked again later
        select(*idents[rows[0]], "table")
        st.rerun(scope="fragment")


def live(region_name: str, layers: list[str], plane_filter: str, ship_filter: str):
    region = M.REGIONS[region_name]
    if "Aircraft" in layers and region_name == "World":
        M.world_aircraft(0.0)   # start the aircraft loading in the background while the ships are fetched
    ships, ssrc, note = (_ships(region_name, ship_filter) if "Ships" in layers else (pd.DataFrame(), "", ""))
    planes, pnote = (_planes(region_name, plane_filter) if "Aircraft" in layers else (pd.DataFrame(), ""))
    sites = M.sites() if "Sites" in layers else pd.DataFrame()
    if st.session_state.get("bmap_region_seen") != region_name:   # a new region starts with nothing selected
        st.session_state["bmap_region_seen"] = region_name
        for k in (SEL, VIEW, MAP_SIG):
            st.session_state.pop(k, None)
    _sync_map_click()
    planes, ships = follow(st.session_state.get(SEL), planes, ships)
    sel = resolve(st.session_state.get(SEL), planes, ships, M.sites())
    if sel is None:
        st.session_state.pop(SEL, None)
    _summary(planes, ships, sites)
    left, right = st.columns([2.5, 1])
    with right:   # drawn first: the aircraft panel looks up the route that the map then draws
        search_box(planes, ships)
        if sel and sel["kind"] == "plane":
            plane_panel(sel)
        elif sel and sel["kind"] == "ship":
            ship_panel(sel)
        elif sel:
            site_panel(sel, planes, ships)
        else:
            guide_panel(sites, ships)
    with left:
        st.pydeck_chart(figure(region, sites, planes, ships, selected=sel, view=_view(region, sel)),
                        key=fig_key(), on_select="rerun", selection_mode="single-object", height=600)
        st.markdown(legend_html(planes, ships, sites), unsafe_allow_html=True)
        notes = []
        if "Aircraft" in layers:
            notes.append(pnote or "Aircraft: the free feeds did not answer for this view; try again in a minute.")
        if "Ships" in layers:
            notes.append(" ".join(x for x in [f"Ships: {ssrc}." if len(ships) else "", note] if x)
                         or "Ships: nothing came back for this view.")
        if notes:
            st.caption(" ".join(notes))
        if region_name == "World" and "Aircraft" in layers and not M.opensky_login():
            if st.button("Add your OpenSky key (free) for aircraft everywhere", key="bmap_setup_top", type="primary"):
                ui.request_open("mapsetup", {})
                st.rerun()
    tabs = st.tabs(["Sites and what they move", "Aircraft", "Ships"])
    with tabs[0]:
        s = M.sites().rename(columns={"name": "Site", "kind": "Kind", "moves": "Moves with", "note": "Why it matters"})
        _pick_table(s[["Site", "Kind", "Moves with", "Why it matters"]], [("site", n) for n in s["Site"]],
                    "bmap_sites", 420, {"Why it matters": st.column_config.TextColumn(width="large")})
        st.caption("Click a site to find it on the map and see the ships around it.")
    with tabs[1]:
        if len(planes):
            pl = planes.assign(_o=planes["class"].map({c: -i for i, c in enumerate(PLANE_ORDER)})) \
                .sort_values(["_o", "callsign"]).head(TABLE_ROWS)
            p = pl.rename(columns={"callsign": "Callsign", "class": "Kind", "model": "Aircraft",
                                   "registration": "Registration", "altitude_ft": "Altitude ft",
                                   "speed_kt": "Speed kt"})
            _pick_table(p[["Callsign", "Kind", "Aircraft", "Registration", "Altitude ft", "Speed kt"]],
                        [("plane", h) for h in pl["hex"]], "bmap_planes")
            st.caption("Click an aircraft to find it on the map and see where it is going.")
        else:
            st.caption("No aircraft in this view.")
    with tabs[2]:
        if len(ships):
            sl = ships.assign(_o=ships["class"].map({c: -i for i, c in enumerate(SHIP_ORDER)})) \
                .sort_values(["_o", "name"]).head(TABLE_ROWS)
            codes = sl["flag_code"] if "flag_code" in sl else [None] * len(sl)
            sl = sl.assign(Flag=[M.flag_of(m, c) for m, c in zip(sl["mmsi"], codes)])
            sh = sl.rename(columns={"name": "Ship", "class": "Kind", "destination": "Destination", "status": "Status",
                                    "speed_kt": "Speed kt", "draught_m": "Draught m", "length_m": "Length m"})
            cols = ["Ship", "Kind", "Flag", "Status", "Speed kt", "Length m", "Destination", "Draught m"]
            if "Destination" in sh and not sh["Destination"].fillna("").astype(str).str.strip().any():
                cols = cols[:6]   # the world view: destination and draught arrive when a ship is clicked
            _pick_table(sh[[c for c in cols if c in sh]], [("ship", _whole(m) or "") for m in sl["mmsi"]], "bmap_ships")
            st.caption("Tankers first. Click a ship to find it on the map and see where it is going. Draught is "
                       "how deep the ship sits: a tanker with a deep draught is loaded, a shallow one is empty or "
                       "part-loaded.")
        else:
            st.caption(note or "No ships in this view.")
    # The first whole-world picture takes up to a minute to arrive. While it does the page redraws every few
    # seconds, and goes back to once a minute when it is complete.
    loading = M.still_loading(region_name) and bool({"Aircraft", "Ships"} & set(layers))
    window = st.session_state.get("_window_open") or "_open" in st.session_state   # a restart would close it
    if loading != bool(st.session_state.get(QUICK)) and not window:   # only on a change, so this cannot loop
        st.session_state[QUICK] = loading
        time.sleep(0.3)
        st.rerun()


def render():
    ui.apply_theme()
    page_title("World Map")
    c = st.columns([2, 1.6, 1.6, 1.4, 0.7], vertical_alignment="bottom")
    region = c[0].selectbox("Region", list(M.REGIONS), index=0, key="bmap_region")
    layers = c[1].pills("Layers", ["Aircraft", "Ships", "Sites"], default=["Aircraft", "Ships", "Sites"],
                        selection_mode="multi", key="bmap_layers") or []
    plane_filter = c[2].selectbox("Aircraft", PLANE_FILTERS, key="bmap_planes_f")
    ship_filter = c[3].selectbox("Ships", SHIP_FILTERS, key="bmap_ships_f")
    live_on = c[4].toggle("Live", value=True, key="bmap_live", help="Redraw every minute.")
    every = (6 if st.session_state.get(QUICK) else 60) if live_on else None
    st.fragment(live, run_every=every)(region, layers, plane_filter, ship_filter)
    st.caption("Positions come from receivers on land, so coverage is good near coasts and cities and thin over "
               "open ocean: a tanker in mid-ocean is heard only by satellites, and that data is sold, not given "
               "away. The same holds for aircraft over the North Atlantic, Greenland, the Canadian Arctic and "
               "Siberia: they are flying there, but no free receiver hears them. "
               "Aircraft and ships that switch off their transmitters do not appear. The world view shows "
               "tankers, cargo and passenger ships; pick a region to see every kind of ship with its destination "
               "in the table. Zoom in and the marks grow. Site positions are approximate.")
    c = st.columns([3, 1], vertical_alignment="center")
    has = bool(M.opensky_login())
    c[0].caption("Whole-world aircraft come from OpenSky Network. Your free OpenSky account is saved, which allows "
                 "about 1,000 whole-world refreshes a day." if has else
                 "Whole-world aircraft come from OpenSky Network, which answers about 100 requests a day without "
                 "an account. A free account gives ten times that. Add its key here; nothing to type in Terminal.")
    if c[1].button("Map keys and feed test" if has else "Add your OpenSky key", key="bmap_setup", width="stretch",
                   type="secondary" if has else "primary"):
        ui.request_open("mapsetup", {})
        st.rerun()
