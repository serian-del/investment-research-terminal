"""ECO · Economics: what is being released this week, what markets expect central banks to do, the IMF's
forecasts, and government bond yields around the world."""
from __future__ import annotations

from datetime import datetime, timezone

import plotly.graph_objects as go
import streamlit as st

from invterm.app import charts, ui
from invterm.app.common import db, page_title
from invterm.app.views import nothing, switch
from invterm.terminal import world as W

VIEWS = ["Releases", "Rate odds", "Forecasts", "Bond yields", "Macro board"]
IMPORTANCE = {"High only": 3, "Medium and high": 2, "Everything": 1}


def _release_payload(r: dict) -> dict:
    return {"event": r["event"], "area": r["area"], "ccy": r.get("ccy") or "", "importance": r["importance"],
            "forecast": r["forecast"], "previous": r["previous"], "when": r["when"].isoformat()}


def releases():
    df = W.econ_calendar()
    if not len(df):
        nothing("release calendar", "the Forex Factory calendar feed")
        return
    c = st.columns([2.2, 1.6, 1])
    areas = sorted(df["area"].unique(), key=lambda a: (a not in ("US", "UK", "Euro area"), a))
    pick = c[0].multiselect("Economies", areas, default=[a for a in ("US", "UK", "Euro area") if a in areas],
                            key="eco_areas", placeholder="All economies")
    imp = c[1].segmented_control("Importance", list(IMPORTANCE), default="Medium and high", key="eco_imp") \
        or "Medium and high"
    upcoming = c[2].toggle("To come only", key="eco_upcoming")
    now = datetime.now(timezone.utc)
    nxt = W.calendar_view(df, pick or None, 3, now, upcoming_only=True).head(4)
    if len(nxt):
        ui.panel_head("NEXT BIG RELEASES · UK time", right="click one for its history")
        for i, (col, r) in enumerate(zip(st.columns(len(nxt)), nxt.to_dict("records"))):
            ui.tile(f"{r['area']} · {r['day']} {r['time']}", r["event"],
                    (f"forecast {r['forecast']}" if r["forecast"] else "no forecast")
                    + (f" · last {r['previous']}" if r["previous"] else ""), key=f"eco_next_{i}", container=col,
                    open=("release", _release_payload(r)), delta_color="off", delta_arrow="off")
    view = W.calendar_view(df, pick or None, IMPORTANCE[imp], now, upcoming_only=bool(upcoming))
    ui.panel_head(f"THIS WEEK'S RELEASES <ECO> · {len(view)} shown", right="UK time · click a row")
    if not len(view):
        st.caption("Nothing matches these filters this week.")
    else:
        out = view.drop(columns=["when", "ccy"]).rename(columns={
            "day": "Day", "time": "Time", "area": "Economy", "event": "Release", "importance": "Importance",
            "forecast": "Forecast", "previous": "Last time", "due": "Status"})
        ui.grid(out, key="eco_cal", height=560, kind="release",
                payloads=[_release_payload(r) for r in view.to_dict("records")],
                column_config={"Release": st.column_config.TextColumn(width="large")})
    st.caption("Forecast is the consensus before the release; a result far from it is what moves prices. Click a "
               "release for what it is and how it has printed over the last few years. The free feed covers the "
               "current week and does not carry the result itself. Source: Forex Factory.")


def rate_odds():
    with st.spinner("Reading fed funds futures…"):
        df = W.fed_path()
    ui.panel_head("FEDERAL RESERVE · what futures have priced <WIRP>",
                  right=f"as of {df.attrs['as_of']:%d %b}" if len(df) and df.attrs.get("as_of") else "")
    if not len(df):
        nothing("fed funds futures prices", "Yahoo Finance")
    else:
        st.markdown(f'<div class="verdict"><div class="head">{ui.esc(W.path_summary(df))}</div></div>',
                    unsafe_allow_html=True)
        cur = df.attrs.get("current")
        fig = go.Figure(go.Scatter(x=df["label"], y=df["implied"], mode="lines+markers", line=dict(color=ui.AMBER,
                                   width=2.4, shape="hv"), name="Priced rate",
                                   hovertemplate="%{y:.2f}%<extra>%{x}</extra>"))
        if cur:
            fig.add_hline(y=cur, line=dict(color=ui.MUTED, dash="dot", width=1), annotation_text=f"now {cur:.2f}%",
                          annotation_font_color=ui.MUTED, annotation_position="top left")
        charts._layout(fig, 320, legend=False)
        fig.update_yaxes(ticksuffix="%", side="right")
        st.plotly_chart(fig, width="stretch", key="wirp_chart")
        out = df.rename(columns={"label": "Month", "implied": "Rate priced %", "change_bp": "Change (bp)",
                                 "moves": "Quarter-point moves"})[["Month", "Rate priced %", "Change (bp)",
                                                                   "Quarter-point moves"]]
        out.attrs = {}
        out["Change (bp)"] = out["Change (bp)"].map(lambda v: f"{v:+.0f}")  # a rise is not "good": no green or red
        out["Quarter-point moves"] = out["Quarter-point moves"].map(lambda v: f"{v:+.1f}")
        ui.grid(ui.styled(out, signed=[], dp={"Rate priced %": 3}), key="wirp_tbl", kind="ratemonth",
                payloads=[{"label": r["label"], "contract": r["contract"], "implied": float(r["implied"]),
                           "current": cur} for r in df.to_dict("records")])
        st.caption("Click a month to see how the rate priced for it has moved over the last year.")
        st.caption("Each row is the average overnight rate that the CME fed funds future for that month implies "
                   "(100 minus its price). Negative moves are cuts. Lower rates usually help shares, fast-growing "
                   "companies most, and weaken the dollar. Source: CME futures through Yahoo, delayed, unofficial.")
    ui.panel_head("BANK OF ENGLAND · rough read", right="no free futures feed for UK rates")
    from invterm.terminal.macro import macro_table

    with db() as s:
        g = W.uk_rate_gauge(macro_table(s))
    if not g:
        st.caption("No Bank Rate stored yet. Open the Macro board view and press Refresh.")
        return
    k = st.columns(3)
    k[0].metric("Bank Rate", f"{g['bank_rate']:.2f}%")
    k[1].metric("SONIA (overnight)", "—" if g.get("sonia") is None else f"{g['sonia']:.2f}%")
    k[2].metric("10-year gilt", "—" if g.get("gilt_10y") is None else f"{g['gilt_10y']:.2f}%",
                None if g.get("gap") is None else f"{g['gap']:+.2f} pts against Bank Rate", delta_color="off")
    if g.get("read"):
        st.caption(g["read"] + " This is direction only: unlike the Fed table above it is not a count of cuts.")


def forecasts():
    labels = list(W.WEO_SUBJECTS.values())
    pick = st.segmented_control("Measure", labels, default=labels[0], key="ecfc_subject",
                                label_visibility="collapsed") or labels[0]
    subject = next(k for k, v in W.WEO_SUBJECTS.items() if v == pick)
    with st.spinner("Loading IMF forecasts…"):
        df = W.forecasts(subject)
    ui.panel_head(f"IMF FORECASTS <ECFC> · {pick}", right=df.attrs.get("source", "") if len(df) else "")
    if not len(df):
        nothing("forecasts", "the IMF")
        return
    if "DBnomics" in df.attrs.get("source", ""):
        from invterm.app.common import banner

        banner("The IMF's own site did not answer, so these come from a public copy that stops at the "
               f"{df.attrs['source'].split('edition ')[-1].rstrip(')')} edition. Treat them as out of date.", "stale")
    years = [c for c in df.columns if c.isdigit()]
    this, nxt = str(datetime.now().year), str(datetime.now().year + 1)
    out = df[["area"] + years].rename(columns={"area": "Economy"})
    if this in out and nxt in out:
        out["Change next year"] = out[nxt] - out[this]
    left, right = st.columns([1.15, 1])
    with left:
        ui.grid(ui.styled(out, signed=["Change next year"], dp={c: 1 for c in out.columns}), key="ecfc_tbl",
                height=520, kind="forecast",
                payloads=[{"code": r["code"], "area": r["area"]} for r in df.to_dict("records")])
    with right:
        col = nxt if nxt in df else years[-1]
        fig = charts.hbar(dict(zip(df["area"], df[col])), f"{pick.replace(' %', '')}, {col} forecast", 420)
        st.plotly_chart(fig, width="stretch", key="ecfc_chart")
    st.caption("Click an economy for its growth, inflation and unemployment together. The IMF publishes these "
               "twice a year (April and October) with smaller updates in January and July. They are forecasts and "
               "are often revised.")


def bond_yields():
    from invterm.app.pages import terminal as T

    with st.spinner("Loading government bond yields…"):
        df = W.sovereign_yields()
    ui.panel_head("10-YEAR GOVERNMENT BOND YIELDS <WB>", right="monthly averages · click a row")
    if not len(df):
        nothing("government bond yields", "FRED")
    else:
        out = df.rename(columns={"country": "Country", "yield": "Yield %", "chg_1m": "On the month",
                                 "chg_1y": "On the year", "vs_germany": "Gap to Germany", "vs_us": "Gap to US",
                                 "month": "Month"})[
            ["Country", "Yield %", "On the month", "On the year", "Gap to Germany", "Gap to US", "Month"]]
        left, right = st.columns([1.2, 1])
        with left:
            ui.grid(ui.styled(out, signed=["On the month", "On the year", "Gap to Germany", "Gap to US"]),
                    key="wb_tbl", kind="sovereign", payloads=[{"country": c} for c in df["country"]])
        with right:
            fig = charts.hbar(dict(zip(df["country"], df["yield"])), "", 330)
            st.plotly_chart(fig, width="stretch", key="wb_chart")
        st.caption("Click a country for ten years of its yield against the others. "
                   "What each government pays to borrow for ten years. A wide gap to Germany (Italy, France) is a "
                   "sign of stress in the euro area; a rising UK yield pushes mortgage and gilt rates up. Monthly "
                   "averages from the OECD through FRED, so the latest month is a few weeks old.")
    ui.panel_head("YIELD CURVES <GC> · daily")
    T._gc()


def macro_board():
    from invterm.app.pages import terminal as T

    ui.panel_head("MACRO BOARD · rates, inflation and jobs", right="official figures")
    T._eco()


def render():
    ui.apply_theme()
    page_title("Economics")
    view = switch("eco", VIEWS)
    {"Releases": releases, "Rate odds": rate_odds, "Forecasts": forecasts, "Bond yields": bond_yields,
     "Macro board": macro_board}[view]()
