"""MKT · Markets: the home screen. The market first, your own money as one panel of it.

Every panel carries a chip saying how fresh its numbers are (LIVE, DELAYED, CLOSED or STALE) and where they
come from. Live panels refresh every 30 seconds while the page is open.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
import streamlit as st

from invterm.app import ui
from invterm.app.common import PAGE_REGISTRY, db
from invterm.app.navigation import PAGE_CODES, SECTION_BLURB, SECTION_ORDER, in_menu
from invterm.app.pages import terminal as T
from invterm.terminal import heatmap as H
from invterm.terminal.freshness import freshness, panel
from invterm.terminal.universe import HEATMAP_HOME, HOME_INDICES, INDEX_GROUPS

def launch_strip():
    """The launchpad itself: every function, one click (or type its code in the command bar)."""
    with st.expander("LAUNCHPAD · every function, by what you want to do", expanded=False):
        cols = st.columns(len(SECTION_ORDER))
        extra = []
        for col, sec in zip(cols, SECTION_ORDER):
            col.markdown(f'<div class="ph">{sec.upper()}<span class="r">{ui.esc(SECTION_BLURB[sec])}</span></div>',
                         unsafe_allow_html=True)
            for code, (title, mod, s) in PAGE_CODES.items():
                if s != sec or mod == "launchpad" or not PAGE_REGISTRY.get(mod):
                    continue
                if in_menu(mod):
                    col.page_link(PAGE_REGISTRY[mod], label=f"{code} · {title}")
                elif mod != "onboarding":
                    extra.append((code, title, mod))
        if extra:
            cols[0].caption("Not in the side menu, still here:")
            for code, title, mod in extra:
                cols[0].page_link(PAGE_REGISTRY[mod], label=f"{code} · {title}")
        st.caption("In the command bar: a ticker (AAPL) opens a quick look, AAPL DES the full research page, "
                   "AAPL GP a chart, AAPL ERN its key dates, HMAP the heatmaps, ASK followed by a question the "
                   "advisor. HELP lists every code.")


def _syms(board: pd.DataFrame, groups: list[str]) -> list[str]:
    if not len(board):
        return []
    return list(board[board["group"].isin(groups)]["ticker"].dropna().unique())


def markets_panel(d: dict):
    board = d["board"]
    fr = panel(_syms(board, ["US", "UK & Europe", "Asia-Pacific"]) or ["^GSPC"], d["taken"])
    ui.panel_head("WORLD MARKETS <WEI> · click a row", fr)
    n = len(T.board_frame(board, INDEX_GROUPS, only=HOME_INDICES))
    T.board_grid(board, INDEX_GROUPS, "mkt_wei", height=min(740, 33 * n + 38), area=True, only=HOME_INDICES)
    for e in (d.get("errors") or [])[:1]:
        st.caption(f"Last refresh had a problem: {e}")


def heat_figure(df: pd.DataFrame, col: str = "chg_pct", height: int = 330):
    import plotly.graph_objects as go

    d = df.dropna(subset=[col])
    span = 3.0 if col == "chg_pct" else 6.0
    fig = go.Figure(go.Treemap(
        labels=d["label"], parents=[""] * len(d), values=[1] * len(d), customdata=d[["ticker", "last"]],
        text=[f"{v:+.2f}%" for v in d[col]], textinfo="label+text", textfont={"family": ui.MONO, "size": 13},
        hovertemplate="%{label} (%{customdata[0]})<br>%{text}<br>last %{customdata[1]:,.2f}<extra></extra>",
        marker={"colors": d[col], "colorscale": [[0, "#b3261e"], [0.5, "#2b2e34"], [1, "#1f9d55"]], "cmin": -span,
                "cmax": span, "line": {"color": ui.BG, "width": 2}}, tiling={"pad": 1}))
    fig.update_layout(height=height, margin={"l": 0, "r": 0, "t": 0, "b": 0}, paper_bgcolor=ui.BG,
                      font={"color": "#fff"})
    return fig


def heat_panel(key: str = "mkt", height: int = 330, names: list[str] | None = None):
    names = names or HEATMAP_HOME
    a, b = st.columns([3, 1])
    group = a.segmented_control("Map", names, default=names[0], key=f"{key}_heat_g",
                                label_visibility="collapsed") or names[0]
    span = b.segmented_control("Period", ["Day", "Week"], default="Day", key=f"{key}_heat_p",
                               label_visibility="collapsed") or "Day"
    df, errors, at = H.heat_rows([group])
    taken = datetime.fromtimestamp(at, timezone.utc)
    fr = panel(list(df["ticker"]) or ["XLK"], taken)
    ui.panel_head(f"{group.upper()} <HMAP> · {'today' if span == 'Day' else 'last 5 sessions'}", fr)
    if not len(df):
        st.caption("No heatmap data right now" + (f" ({errors[0]})" if errors else "") + ".")
        return df, group
    col = "chg_pct" if span == "Day" else "wk_pct"
    page = "heatmap" if key == "hmap" else "launchpad"
    st.session_state.setdefault("_screen_notes", {})[page] = [
        f"Heatmap on screen: {group}, {'today' if span == 'Day' else 'last 5 sessions'} ({fr.label}): "
        + "; ".join(f"{r['label']} {r[col]:+.1f}%" for r in df.dropna(subset=[col]).sort_values(col, ascending=False)
                    .to_dict("records"))]
    st.plotly_chart(heat_figure(df, col, height), width="stretch",
                    key=f"{key}_heat_{group}_{span}", config={"displayModeBar": False})
    return df, group


def movers_panel():
    from invterm.terminal import security as sec

    fr = freshness("SPY", datetime.now(timezone.utc))
    ui.panel_head("US MOVERS <MOST> · click a row", fr)
    a, b = st.columns(2)
    for col, screen, title in ((a, "day_gainers", "Top gainers"), (b, "day_losers", "Top losers")):
        df = sec.most(screen, 8)
        with col:
            if not len(df):
                st.caption(f"{title}: unavailable right now.")
                continue
            if df.attrs.get("stale_since"):
                t = df.attrs["stale_since"].astimezone().strftime("%a %d %b %H:%M")
                st.caption(f"{title}: Yahoo sent nothing just now, showing the last list loaded ({t}).")
            out = df.rename(columns={"ticker": "Ticker", "name": "Name", "price": "Last", "chg_pct": "Chg %"})[
                ["Ticker", "Chg %", "Last", "Name"]]
            ui.grid(ui.styled(out, signed=["Chg %"]), key=f"mkt_most_{screen}", kind="security", ticker_col="Ticker",
                    height=33 * len(out) + 38, column_config={"Name": st.column_config.TextColumn(width="small")})


def money_panel(d: dict):
    v = d["v"]
    held = d["held"]
    fr = panel(held, d["taken"]) if held else None
    ui.panel_head("MY MONEY <OVER>", fr, right="" if held else "no holdings yet")
    day = v.day_change_base
    before = v.total_base - (day or 0)
    c1, c2 = st.columns(2)
    ui.tile("Total value", f"£{v.total_base:,.2f}", key="mkt_total", container=c1,
            open=("portfolio", {"view": "Performance"}))
    ui.tile("Today", f"{'+' if (day or 0) >= 0 else '-'}£{abs(day or 0):,.2f}",
            f"{day / before * 100:+.2f}%" if day is not None and before else None, key="mkt_today", container=c2,
            open=("portfolio", {"view": "Today"}))
    bf = T.blotter_frame(v)
    if len(bf):
        small = bf[["Ticker", "Last", "Day %", "Value £", "Return %"]]
        ui.grid(ui.styled(small, signed=["Day %", "Return %"]), key="mkt_blot", kind="security",
                ticker_col="Ticker", height=33 * len(small) + 38)
    lines = []
    with db() as s:
        try:
            from invterm.planning.isa import isa_status

            st_ = isa_status(s)
            lines.append(f"ISA {st_.tax_year}: £{st_.remaining:,.0f} of £{st_.allowance:,.0f} allowance left")
        except Exception:  # noqa: BLE001 - a side note must never break the home screen
            pass
        try:
            from invterm.swing import book as B

            pot = B.pot_status(s, v)
            lines.append(f"Swing pot £{pot.pot_size:,.0f}: £{pot.in_positions:,.0f} in use, {pot.slots} "
                         f"slot{'' if pot.slots == 1 else 's'} free")
        except Exception:  # noqa: BLE001
            pass
    if lines:
        st.markdown('<div class="hint">' + "<br>".join(ui.esc(x) for x in lines) + "</div>", unsafe_allow_html=True)


def _ask_go():
    q = (st.session_state.get("mkt_ask") or "").strip()
    st.session_state["mkt_ask"] = ""
    if q:
        st.session_state["ask_pending"] = q
        st.session_state["ask_from"] = "launchpad"
        st.session_state["_goto"] = "ask"


def advisor_panel():
    from invterm.advisor import core as A

    on = A.available()
    with db() as s:
        b = A.budget(s) if on else None
    ui.panel_head("ADVISOR <ASK>", right=(b.line if b else "off · add a key on ASK"))
    st.text_input("Ask the advisor", key="mkt_ask", on_change=_ask_go, label_visibility="collapsed",
                  placeholder="Ask about the market or your portfolio, then Enter" if on
                  else "Type a question: the ASK page shows how to switch the advisor on")
    if st.session_state.get("_goto") == "ask":
        st.rerun()  # leave the live panel and let the app shell switch page


MORE = ["Rates", "FX", "Cmdty", "Events", "Macro"]


def more_panel(d: dict):
    """One panel, one table at a time, for the things you look at now and then (it used to be five panels)."""
    pick = st.segmented_control("More markets", MORE, default=MORE[0], key="mkt_more",
                                label_visibility="collapsed") or MORE[0]
    board = d["board"]
    if pick == "Rates":
        ui.panel_head("US RATES <GOVT> · pp", panel(_syms(board, ["US yields"]) or ["^TNX"], d["taken"]))
        T.board_grid(board, ["US yields"], "mkt_govt")
    elif pick == "FX":
        ui.panel_head("FX & CRYPTO <FX>", panel(["GBPUSD=X", "BTC-USD"], d["taken"]))
        T.board_grid(board, ["FX", "Crypto"], "mkt_fx")
    elif pick == "Cmdty":
        ui.panel_head("COMMODITIES <CMDTY>", panel(["GC=F"], d["taken"]))
        T.board_grid(board, ["Commodities"], "mkt_cmdty")
    elif pick == "Events":
        ui.panel_head("MARKET EVENTS <EVTS>", right="whole market · more on CAL")
        T.agenda_grid("mkt_evts", 250)
    else:
        ui.panel_head("MACRO <ECO>", right="official figures")
        T.macro_grid(False, "mkt_eco", 250)


def live(max_age: float):
    d = T._load(max_age, live=st.session_state.get("mkt_live", True))
    st.session_state["_term_data"] = d
    T.top_bar(d, slim=True)
    T.tape(d, holdings=False)
    left, mid, right = st.columns([1.15, 1.2, 0.9])
    with left:
        markets_panel(d)
    with mid:
        heat_panel("mkt")
        movers_panel()
    with right:
        money_panel(d)
        advisor_panel()
        more_panel(d)


def render():
    ui.apply_theme()
    st.markdown(T.CSS, unsafe_allow_html=True)
    a, b = st.columns([9, 1], vertical_alignment="center")
    with a:
        launch_strip()
    live_on = b.toggle("Live", value=True, key="mkt_live")
    st.fragment(live, run_every=30 if live_on else None)(0.5)
    st.fragment(T.world_news_panel, run_every=120 if live_on else None)()
    st.caption("Sources: Yahoo Finance (unofficial; US near real time, London and Europe about 15 minutes behind, "
               "closed markets show the last close), Finnhub (real-time US quotes in the detail window when its "
               "free key is set), FRED, Bank of England, ONS, publisher RSS feeds. Research only: nothing here "
               "places a trade.")
