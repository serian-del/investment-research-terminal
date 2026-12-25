"""NRG · Energy: oil and gas prices month by month into the future, and the weather that drives demand."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from invterm.app import charts, ui
from invterm.app.common import page_title
from invterm.app.views import nothing, switch
from invterm.terminal import energy as N

VIEWS = ["Futures curves", "Weather and demand"]


def _spot_board():
    from invterm.terminal import security as sec

    with ThreadPoolExecutor(max_workers=len(N.SPOT)) as pool:  # side by side: one wait, not one per market
        quotes = list(pool.map(sec.live_quote, N.SPOT.values()))
    rows = []
    for (name, sym), q in zip(N.SPOT.items(), quotes):
        px, prev = q.get("price"), q.get("prev")
        rows.append({"Market": name, "Ticker": sym, "Last": px,
                     "Day %": (px / prev - 1) * 100 if px and prev else None,
                     "Unit": N.CURVES.get(name, ("", "", "€/MWh", ""))[2]})
    df = pd.DataFrame(rows)
    ui.panel_head("ENERGY PRICES · nearest contract · click a row")
    ui.grid(ui.styled(df, signed=["Day %"]), key="nrg_spot", kind="security", ticker_col="Ticker")


def curves():
    left, right = st.columns([1, 1.6])
    with left:
        _spot_board()
    with right:
        name = st.segmented_control("Market", list(N.CURVES), default="WTI crude", key="nrg_curve",
                                    label_visibility="collapsed") or "WTI crude"
        with st.spinner("Loading the futures curve…"):
            df = N.futures_curve(name)
        unit = N.CURVES[name][2]
        ui.panel_head(f"{name.upper()} FUTURES CURVE · {unit}",
                      right=f"as of {df.attrs['as_of']:%d %b}" if len(df) and df.attrs.get("as_of") else "")
        if len(df) < 3:
            nothing("futures curve", "Yahoo Finance")
            return
        shape, meaning = N.curve_shape(df)
        st.markdown(f'<div class="verdict"><div class="head">{ui.esc(shape)}</div><ul><li>{ui.esc(meaning)}</li></ul>'
                    '</div>', unsafe_allow_html=True)
        fig = go.Figure(go.Scatter(x=df["label"], y=df["price"], mode="lines+markers",
                                   line=dict(color=ui.AMBER, width=2.4), hovertemplate="%{y:,.2f}<extra>%{x}</extra>"))
        charts._layout(fig, 300, legend=False)
        fig.update_yaxes(side="right")
        root, exch = N.CURVES[name][0], N.CURVES[name][1]
        tickers = [f"{root}{code}.{exch}" for code in df["contract"]]
        n = st.session_state.setdefault("_grid_nonce", {}).get("nrg_fig", 0)
        ev = st.plotly_chart(fig, width="stretch", key=f"nrg_fig_{name}__{n}", on_select="rerun",
                             selection_mode="points")
        idx = list(getattr(getattr(ev, "selection", None), "point_indices", None) or [])
        if idx and idx[0] < len(tickers):   # a month on the curve opens that contract's own price history
            st.session_state["_grid_nonce"]["nrg_fig"] = n + 1
            ui.request_open("security", tickers[idx[0]])
            st.rerun()
        out = df.rename(columns={"label": "Delivery", "price": "Price", "vs_front_pct": "vs nearest %"})
        out = out.assign(Contract=tickers)[["Delivery", "Contract", "Price", "vs nearest %"]]
        out.attrs = {}
        st.caption("Click a month on the curve, or a row below, for that contract's own price history.")
        with st.expander("Every contract month"):
            ui.grid(ui.styled(out, signed=["vs nearest %"]), key=f"nrg_tbl_{name}", kind="security",
                    ticker_col="Contract")
    st.caption("A futures curve is the price agreed today for delivery in each later month. Source: NYMEX contracts "
               "through Yahoo Finance, about 10 minutes behind, unofficial. Oil and gas feed into inflation, which "
               "feeds into interest rates.")


def weather():
    with st.spinner("Loading weather forecasts…"):
        df = N.weather()
    ui.panel_head("TEMPERATURE OUTLOOK FOR THE BIG ENERGY BUYERS", right="next 14 days · click a city")
    if not len(df):
        nothing("weather forecast", "Open-Meteo")
        return
    out = df.rename(columns={"city": "City", "matters_for": "Matters for", "next_7d_c": "Next 7 days °C",
                             "following_7d_c": "Following 7 days °C", "hdd_next_7d": "Heating need, next 7d",
                             "hdd_following_7d": "Heating need, following 7d", "trend": "Turning"})
    cols = [c for c in ["City", "Matters for", "Next 7 days °C", "Following 7 days °C", "Turning",
                        "Heating need, next 7d", "Heating need, following 7d"] if c in out]
    ui.grid(ui.styled(out[cols], signed=[], dp={c: 1 for c in cols}), key="nrg_wx", kind="weather",
            payloads=[{"city": r["city"], "matters_for": r.get("matters_for") or ""} for r in df.to_dict("records")])
    colder = [r["city"] for r in df.to_dict("records") if r.get("trend") == "colder"]
    st.caption(("Turning colder: " + ", ".join(colder) + ". " if colder else "")
               + "Heating need is in heating degree days: how far each day's average temperature is below 18°C, "
                 "added up. A cold spell in these cities lifts gas and heating-oil demand. Source: Open-Meteo.")


def render():
    ui.apply_theme()
    page_title("Energy")
    view = switch("nrg", VIEWS)
    {"Futures curves": curves, "Weather and demand": weather}[view]()
