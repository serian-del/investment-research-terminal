"""The detail windows behind the World, Risk, Filing Search and IPO tables: click a row, get the bigger view.

Each window is opened the same way as the security window: a click stores `("kind", payload)` through
`ui.request_open`, and `ui.open_pending` hands it to `open_window` here on the next run. Payloads are small
dicts of plain values; anything heavy (price history, the risk run) is looked up again inside the window.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from invterm.app import charts, ui
from invterm.app.theme import AMBER, DOWN, INFO, MUTED, UP


def _kv(rows: list[tuple[str, object]]):
    rows = [(k, ui.esc(str(v))) for k, v in rows if v not in (None, "", "—")]
    if rows:
        st.markdown(ui.kv(rows), unsafe_allow_html=True)


def _verdict(head: str, lines: list[str]):
    items = "".join(f"<li>{ui.esc(x)}</li>" for x in lines if x)
    st.markdown(f'<div class="verdict"><div class="head">{ui.esc(head)}</div><ul>{items}</ul></div>',
                unsafe_allow_html=True)


def _line(series: pd.Series, name: str, height: int = 320, suffix: str = "%", colour: str = AMBER) -> go.Figure:
    fig = go.Figure(go.Scatter(x=series.index, y=series.values, name=name, mode="lines",
                               line=dict(color=colour, width=2.2),
                               hovertemplate="%{y:,.2f}" + suffix + "<extra></extra>"))
    charts._layout(fig, height, legend=False)
    fig.update_yaxes(side="right", ticksuffix=suffix)
    return fig


def _chart(fig: go.Figure, key: str):
    st.plotly_chart(fig, width="stretch", key=key, config={"displayModeBar": False})


def _when(iso: str):
    try:
        return pd.Timestamp(iso)
    except (ValueError, TypeError):
        return None


def countdown(when, now=None) -> str:
    """'in 3 h 20 min', 'in 2 days', 'out 4 h ago': how far away a release is."""
    if when is None:
        return ""
    now = pd.Timestamp(now or datetime.now(timezone.utc))
    when = pd.Timestamp(when)
    if when.tzinfo is None:
        when = when.tz_localize("UTC")
    mins = int((when - now).total_seconds() // 60)
    ahead, mins = mins >= 0, abs(mins)
    if mins >= 2 * 1440:
        span = f"{mins // 1440} days"
    elif mins >= 90:
        span = f"{mins // 60} h {mins % 60} min" if mins % 60 and mins < 600 else f"{mins // 60} h"
    else:
        span = f"{mins} min"
    return f"in {span}" if ahead else f"out {span} ago"


# --------------------------------------------------------------------------- Economics
@st.dialog("Economic release", width="large")
def release_dialog(p: dict):
    from invterm.terminal import world as W

    when = _when(p.get("when"))
    st.markdown(f"### {ui.esc(p.get('event') or '')}")
    k = st.columns(4)
    k[0].metric("When (UK time)", f"{when:%a %d %b %H:%M}" if when is not None else "—", countdown(when),
                delta_color="off", delta_arrow="off")
    k[1].metric("Forecast", p.get("forecast") or "—")
    k[2].metric("Last time", p.get("previous") or "—")
    k[3].metric("Importance", p.get("importance") or "—", p.get("area") or None, delta_color="off",
                delta_arrow="off")
    note = W.explain_release(p.get("event") or "")
    if note:
        _verdict(note[0], [note[1]])
    with st.spinner("Loading the official history…"):
        label, hist = W.release_history(p.get("ccy") or "", p.get("event") or "")
    if len(hist):
        ui.panel_head(label.upper(), right=f"latest {hist.index[-1]:%b %Y}")
        bars = len(hist) <= 90 and any(w in label for w in ("jobs added", "on the month", "Weekly change", "growth"))
        if bars:
            fig = go.Figure(go.Bar(x=hist.index, y=hist.values, marker_color=[UP if v >= 0 else DOWN for v in hist],
                                   hovertemplate="%{y:,.2f}<extra></extra>"))
            charts._layout(fig, 300, legend=False)
            fig.update_yaxes(side="right")
        else:
            fig = _line(hist, label, 300, suffix="")
        _chart(fig, "rel_hist")
        last = hist.iloc[-1]
        yr = hist[hist.index <= hist.index[-1] - pd.Timedelta(days=350)]
        k = st.columns(4)
        k[0].metric("Latest official figure", f"{last:,.2f}")
        k[1].metric("A year earlier", f"{yr.iloc[-1]:,.2f}" if len(yr) else "—")
        k[2].metric("High in this window", f"{hist.max():,.2f}")
        k[3].metric("Low in this window", f"{hist.min():,.2f}")
        st.caption("History is the official series from FRED, the Bank of England or the ONS. It can be measured "
                   "a little differently from the headline in the calendar (for example a yearly rate where the "
                   "calendar quotes the monthly one), so compare the direction, not the last decimal.")
    else:
        st.caption("No free official history is wired up for this release. The forecast and last figure above "
                   "come from the calendar feed.")
    st.caption("Forecast is the consensus before the release; the further the result lands from it, the bigger "
               "the move. Source: Forex Factory calendar.")


@st.dialog("Rate priced for one month", width="large")
def rate_dialog(p: dict):
    from invterm.terminal import world as W

    st.markdown(f"### Fed rate priced for {ui.esc(p.get('label') or '')}")
    with st.spinner("Loading the futures contract's history…"):
        hist = W.contract_history(p.get("contract") or "")
    now = p.get("implied")
    k = st.columns(4)
    k[0].metric("Priced now", f"{now:.2f}%" if now is not None else "—")

    def ago(days):
        h = hist[hist.index <= hist.index[-1] - pd.Timedelta(days=days)] if len(hist) else hist
        return float(h.iloc[-1]) if len(h) else None

    for col, (name, days) in zip(k[1:], [("A month ago", 30), ("Three months ago", 91), ("Six months ago", 182)]):
        v = ago(days)
        col.metric(name, "—" if v is None else f"{v:.2f}%",
                   None if v is None or now is None else f"{(now - v) * 100:+.0f} bp since", delta_color="off")
    if not len(hist):
        st.info("Yahoo has no history for this contract right now. Try again in a few minutes.")
        return
    fig = _line(hist, "Priced rate")
    cur = p.get("current")
    if cur:
        fig.add_hline(y=cur, line=dict(color=MUTED, dash="dot", width=1), annotation_text=f"Fed rate today {cur:.2f}%",
                      annotation_font_color=MUTED, annotation_position="top left")
    _chart(fig, "rate_hist")
    first, moved = float(hist.iloc[0]), float(hist.iloc[-1]) - float(hist.iloc[0])
    _verdict(f"Markets have moved this month's rate {'down' if moved < 0 else 'up'} by {abs(moved) * 100:.0f} bp "
             f"since {hist.index[0]:%d %b %Y}" if abs(moved) >= 0.03 else
             f"Markets have barely changed their mind about this month since {hist.index[0]:%d %b %Y}",
             [f"It was priced at {first:.2f}% then and is {float(hist.iloc[-1]):.2f}% now.",
              "A falling line means more or earlier cuts are being priced; that usually helps shares, "
              "fast-growing companies most, and weakens the dollar." if moved < 0 else
              "A rising line means cuts are being priced out, or rises priced in; that usually weighs on "
              "shares, fast-growing companies most, and supports the dollar."])
    st.caption("100 minus the daily close of the CME 30-day fed funds future for this month. Source: Yahoo "
               "Finance, delayed, unofficial.")


@st.dialog("Economy outlook", width="large")
def forecast_dialog(p: dict):
    from invterm.terminal import world as W

    code, area = p.get("code") or "", p.get("area") or ""
    st.markdown(f"### {ui.esc(area)} · IMF forecasts")
    with st.spinner("Loading IMF forecasts…"):
        out = W.country_outlook(code)
    if not len(out):
        st.info("The IMF did not answer. Try again in a few minutes.")
        return
    years = [c for c in out.columns if c.isdigit()]
    this = str(datetime.now().year)
    k = st.columns(len(out))
    for col, r in zip(k, out.to_dict("records")):
        v, nxt = r.get(this), r.get(str(int(this) + 1))
        col.metric(f"{r['measure'].replace(' %', '')} {this}", "—" if v is None or v != v else f"{v:.1f}%",
                   None if nxt is None or nxt != nxt or v is None or v != v else f"{nxt - v:+.1f} pts next year",
                   delta_color="off")
    fig = go.Figure()
    for r, colour in zip(out.to_dict("records"), [AMBER, INFO, UP]):
        fig.add_trace(go.Scatter(x=years, y=[r.get(y) for y in years], name=r["measure"], mode="lines+markers",
                                 line=dict(color=colour, width=2.2), hovertemplate="%{y:.1f}%"))
    charts._layout(fig, 300)
    fig.update_yaxes(side="right", ticksuffix="%")
    fig.update_xaxes(type="category")
    _chart(fig, "ecfc_dlg_fig")
    tbl = out.rename(columns={"measure": "Measure"})
    ui._ORIG_DATAFRAME(ui.styled(tbl, signed=[], dp={y: 1 for y in years}), hide_index=True, key="ecfc_dlg_tbl")
    world = W.forecasts("NGDP_RPCH")
    if len(world) and "WEOWORLD" in set(world["code"]) and code != "WEOWORLD" and this in world:
        w = float(world[world["code"] == "WEOWORLD"].iloc[0][this])
        mine = out[out["measure"].str.startswith("GDP")]
        if len(mine) and mine.iloc[0].get(this) == mine.iloc[0].get(this):
            gap = float(mine.iloc[0][this]) - w
            st.caption(f"Growth in {this} is forecast {abs(gap):.1f} points {'above' if gap >= 0 else 'below'} "
                       f"the world's {w:.1f}%.")
    st.caption(f"Years from {this} on are forecasts and are often revised. Source: "
               f"{W.forecasts('NGDP_RPCH').attrs.get('source', 'IMF World Economic Outlook')}.")


@st.dialog("Government bond yield", width="large")
def yield_dialog(p: dict):
    from invterm.terminal import world as W

    country = p.get("country") or ""
    st.markdown(f"### {ui.esc(country)} · 10-year government bond yield")
    with st.spinner("Loading ten years of yields…"):
        hist = W.sovereign_history()
    if not len(hist) or country not in hist:
        st.info("FRED did not answer. Try again in a few minutes.")
        return
    others = [c for c in hist.columns if c != country]
    default = [c for c in ("Germany", "United States") if c in others][:2]
    pick = st.multiselect("Compare with", others, default=default, key="wb_dlg_cmp")
    s = hist[country].dropna()
    fig = go.Figure(go.Scatter(x=s.index, y=s.values, name=country, line=dict(color=AMBER, width=2.6),
                               hovertemplate="%{y:.2f}%"))
    for c, colour in zip(pick, [INFO, UP, "#C792EA", MUTED, DOWN, "#7FDBCA", "#F78C6C", "#B0B7C3"]):
        fig.add_trace(go.Scatter(x=hist[c].dropna().index, y=hist[c].dropna().values, name=c,
                                 line=dict(color=colour, width=1.4), hovertemplate="%{y:.2f}%"))
    charts._layout(fig, 340)
    fig.update_yaxes(side="right", ticksuffix="%")
    _chart(fig, "wb_dlg_fig")
    k = st.columns(4)
    yr = s[s.index <= s.index[-1] - pd.Timedelta(days=350)]
    k[0].metric(f"Now ({s.index[-1]:%b %Y})", f"{s.iloc[-1]:.2f}%",
                None if not len(yr) else f"{s.iloc[-1] - yr.iloc[-1]:+.2f} pts on the year", delta_color="off")
    k[1].metric("Ten-year high", f"{s.max():.2f}%", f"{s.idxmax():%b %Y}", delta_color="off", delta_arrow="off")
    k[2].metric("Ten-year low", f"{s.min():.2f}%", f"{s.idxmin():%b %Y}", delta_color="off", delta_arrow="off")
    if "Germany" in hist and country != "Germany":
        gap = (hist[country] - hist["Germany"]).dropna()
        k[3].metric("Gap to Germany", f"{gap.iloc[-1]:+.2f} pts",
                    f"ten-year average {gap.mean():+.2f}", delta_color="off", delta_arrow="off")
    st.caption("What this government pays to borrow for ten years. A yield far above its own history means "
               "markets want more reward for holding the debt: higher inflation, more borrowing, or both. Monthly "
               "averages from the OECD through FRED; the latest month is a few weeks old.")


# --------------------------------------------------------------------------- Energy
@st.dialog("City temperature outlook", width="large")
def weather_dialog(p: dict):
    from invterm.terminal import energy as N

    city = p.get("city") or ""
    st.markdown(f"### {ui.esc(city)} · next 14 days")
    if p.get("matters_for"):
        st.markdown(f'<div class="hint">Matters for {ui.esc(p["matters_for"])}</div>', unsafe_allow_html=True)
    df = N.weather_city(city)
    if not len(df):
        st.info("Open-Meteo did not answer. Try again in a few minutes.")
        return
    fig = go.Figure(go.Scatter(x=df["date"], y=df["temp_c"], name="Mean temperature", mode="lines+markers",
                               line=dict(color=AMBER, width=2.4), customdata=df["hdd"],
                               hovertemplate="%{y:.1f}°C · heating need %{customdata:.1f}<extra></extra>"))
    charts._layout(fig, 320, legend=False)
    fig.update_yaxes(ticksuffix="°C", side="right")
    fig.add_hline(y=N.HDD_BASE_C, line=dict(color=MUTED, dash="dot", width=1),
                  annotation_text="18°C: no heating needed above this line", annotation_font_color=MUTED,
                  annotation_position="bottom left")
    _chart(fig, "wx_dlg_fig")
    w1, w2 = df.head(7), df.iloc[7:14]
    k = st.columns(4)
    k[0].metric("Next 7 days", f"{w1['temp_c'].mean():.1f}°C")
    k[1].metric("Following 7 days", f"{w2['temp_c'].mean():.1f}°C" if len(w2) else "—",
                f"{w2['temp_c'].mean() - w1['temp_c'].mean():+.1f}°C" if len(w2) else None, delta_color="off")
    k[2].metric("Coldest day", f"{df['temp_c'].min():.1f}°C", f"{df.loc[df['temp_c'].idxmin(), 'date']:%a %d %b}",
                delta_color="off", delta_arrow="off")
    k[3].metric("Heating need, 14 days", f"{df['hdd'].sum():.0f}", "degree days", delta_color="off",
                delta_arrow="off")
    st.caption("Heating degree days add up how far each day's average temperature is below 18°C. More of them "
               "means more gas and heating oil burned. Source: Open-Meteo forecast.")


# --------------------------------------------------------------------------- Portfolio Risk
@st.dialog("The worst days", width="large")
def risk_days_dialog(p: dict):
    from invterm.app.common import money
    from invterm.risk import var as V

    d = st.session_state.get("_risk_cache")
    if not d:
        st.info("Open Portfolio Risk first so prices are loaded.")
        return
    rep, base = d["report"], d["base"]
    worst = V.worst_days(d["rets"], d["pos"], 15)
    st.markdown("### The worst days for what you hold today")
    if not len(worst):
        st.info("Not enough price history yet.")
        return
    k = st.columns(4)
    k[0].metric("Bad day (1 in 20)", money(rep.var[(95, 1)], base, 0))
    k[1].metric("Very bad day (1 in 100)", money(rep.var[(99, 1)], base, 0))
    k[2].metric("Worst day in the sample", money(float(worst["pounds"].iloc[0]), base, 0),
                f"{worst['date'].iloc[0]:%d %b %Y}", delta_color="off", delta_arrow="off")
    k[3].metric("Days measured", f"{rep.days:,}")
    tickers = [c for c in worst.columns if c not in ("date", "pounds", "pct")]
    fig = go.Figure()
    labels = [f"{x:%d %b %y}" for x in worst["date"]]
    for t, colour in zip(tickers, [AMBER, INFO, "#C792EA", "#7FDBCA", "#F78C6C", MUTED, UP, DOWN] * 3):
        fig.add_trace(go.Bar(x=labels, y=worst[t], name=t, marker_color=colour,
                             hovertemplate=t + ": £%{y:,.0f}<extra></extra>"))
    charts._layout(fig, 320)
    fig.update_layout(barmode="relative", hovermode="x unified")
    fig.update_yaxes(tickprefix="£", side="right")
    fig.update_xaxes(type="category")
    _chart(fig, "risk_days_fig")
    out = pd.DataFrame({"Date": [f"{x:%a %d %b %Y}" for x in worst["date"]], "Loss £": worst["pounds"],
                        "Loss %": worst["pct"], **{t: worst[t] for t in tickers}})
    ui._ORIG_DATAFRAME(ui.styled(out, signed=["Loss £", "Loss %"] + tickers,
                                 dp={"Loss £": 0, "Loss %": 1, **{t: 0 for t in tickers}}),
                       hide_index=True, key="risk_days_tbl", height=ui.fit_height(out, 420))
    top = worst[tickers].sum().idxmin()
    st.caption(f"Each bar is one past day replayed on today's holdings, in pounds, split by holding. {top} did "
               "the most damage across these days. These are real past days, so they include the currency move "
               "on the day.")


@st.dialog("Crash replay", width="large")
def crash_dialog(p: dict):
    from invterm.app.common import money
    from invterm.risk import var as V

    d = st.session_state.get("_risk_cache")
    ev = next((e for e in V.EVENTS if e.name == p.get("event")), None)
    if not d or ev is None:
        st.info("Open Portfolio Risk first so prices are loaded.")
        return
    base = d["base"]
    summary, detail = V.stress_table(d["pos"], d["prices"], d["fx"], [ev])
    st.markdown(f"### {ui.esc(ev.name)} · on what you hold today")
    st.markdown(f'<div class="hint">{ev.start:%d %b %Y} to {ev.end:%d %b %Y} · {ui.esc(ev.what)}</div>',
                unsafe_allow_html=True)
    row = summary.iloc[0]
    path = V.event_path(d["pos"], d["prices"], d["fx"], ev)
    k = st.columns(4)
    k[0].metric("Start to low point", f"{row['pct']:+.1f}%" if row["pct"] == row["pct"] else "—")
    k[1].metric("In pounds", money(row["pounds"], base, 0))
    fx = row["pound_vs_dollar_pct"]
    k[2].metric("Pound against the dollar", "—" if fx is None or fx != fx else f"{fx:+.1f}%")
    back = None
    if len(path):
        after = path[path.index > pd.Timestamp(ev.end)]
        healed = after[after >= 0]
        back = healed.index[0] if len(healed) else None
        k[3].metric("Back to where it started", f"{back:%b %Y}" if back is not None else "not within a year",
                    f"{(back - pd.Timestamp(ev.end)).days} days after the low" if back is not None else None,
                    delta_color="off", delta_arrow="off")
        fig = _line(path, "Your holdings", 330)
        fig.add_hline(y=0, line=dict(color=MUTED, width=1))
        fig.add_vrect(x0=pd.Timestamp(ev.start), x1=pd.Timestamp(ev.end), fillcolor=DOWN, opacity=0.10, line_width=0,
                      annotation_text="the fall", annotation_position="top left", annotation_font_color=MUTED)
        _chart(fig, "crash_fig")
    ui.panel_head("HOLDING BY HOLDING", right="click a row for its window")
    dd = detail.rename(columns={"ticker": "Ticker", "measured_with": "Measured with", "move_pct": "Move %",
                                "pounds": "In pounds"})
    ui.grid(ui.styled(dd[["Ticker", "Measured with", "Move %", "In pounds"]], signed=["Move %", "In pounds"],
                      dp={"In pounds": 0, "Move %": 1}), key="crash_detail", kind="security", ticker_col="Ticker")
    notes = []
    if row["stand_ins"]:
        notes.append(f"{row['stand_ins']} did not exist then and is measured with the index it tracks.")
    if row["skipped"]:
        notes.append(f"Left out for lack of history: {row['skipped']}.")
    st.caption(" ".join(notes + ["The line follows today's holdings day by day through the fall and the year "
                                 "after it, in pounds, currency included. The next crash will not look like "
                                 "this one."]))


# --------------------------------------------------------------------------- Filing Search and IPOs
@st.dialog("Filing", width="large")
def filing_dialog(p: dict):
    from invterm.terminal import docsearch as D

    st.markdown(f"### {ui.esc(p.get('company') or '')}")
    st.markdown(f'<div class="hint">{ui.esc(" · ".join(str(x) for x in (p.get("form"), p.get("document"), p.get("filed")) if x))}'
                '</div>', unsafe_allow_html=True)
    words, exact, url = p.get("words") or "", bool(p.get("exact", True)), p.get("url") or ""
    c = st.columns(3)
    if url:
        c[0].link_button("Open the filing on sec.gov", url, width="stretch")
    tkr = str(p.get("ticker") or "").strip().upper()
    if tkr and ui._TICK_RE.match(tkr) and c[1].button(f"Open {tkr}", key="filing_open_t", width="stretch"):
        ui.request_open("security", tkr)
        st.rerun()
    if not words:
        st.caption("No words were searched, so there are no passages to show.")
        return
    with st.spinner("Reading the document…"):
        text = D.filing_text(url)
    if not text:
        st.info("This document could not be read here (it may be a PDF, very large, or the SEC refused the "
                "request). Open it on sec.gov and use your browser's find.")
        return
    hits = D.passages(text, words, exact)
    total = D.count_matches(text, words, exact)
    ui.panel_head(f"WHERE “{words.upper()}” APPEARS", right=f"{total} mention{'' if total == 1 else 's'} in "
                  f"{len(text.split()):,} words")
    if not hits:
        st.caption("The search matched this filing, but the words are not in this document. They may be in "
                   "another exhibit of the same filing.")
        return
    for h in hits:
        st.markdown(f'<div class="verdict" style="margin-bottom:8px"><ul style="list-style:none;padding-left:4px">'
                    f'<li>{ui.esc(h["before"])}<span class="am"><b>{ui.esc(h["match"])}</b></span>{ui.esc(h["after"])}'
                    '</li></ul></div>', unsafe_allow_html=True)
    if total > len(hits):
        st.caption(f"Showing the first {len(hits)} of {total} mentions. Open the filing for the rest.")
    st.caption("Text is taken straight from the filing on SEC EDGAR; nothing is summarised.")


@st.dialog("IPO", width="large")
def ipo_dialog(p: dict):
    from invterm.terminal import equity_plus as eq

    st.markdown(f"### {ui.esc(p.get('company') or '')}")
    st.markdown(f'<div class="hint">{ui.esc(" · ".join(str(x) for x in (p.get("ticker"), p.get("stage"), p.get("date")) if x))}'
                '</div>', unsafe_allow_html=True)
    with st.spinner("Loading the listing details…"):
        ov = eq.ipo_overview(p.get("deal_id") or "")
    k = st.columns(4)
    k[0].metric("Stage", p.get("stage") or "—")
    k[1].metric("Price $", p.get("price") or "—")
    k[2].metric("Shares", p.get("shares") or "—")
    k[3].metric("Raising $", p.get("raising") or "—")
    c = st.columns(3)
    tkr = str(p.get("ticker") or "").strip().upper()
    if p.get("stage") == "Priced" and tkr and c[0].button(f"Open {tkr} chart", key="ipo_open_t", width="stretch"):
        ui.request_open("security", tkr)
        st.rerun()
    if ov.get("cik"):
        c[1].link_button("Its SEC filings", "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK="
                         f"{ov['cik']}&type=S-1&dateb=&owner=include&count=40", width="stretch")
    if not ov:
        st.caption("Nasdaq has no detail page for this listing right now.")
        return
    left, right = st.columns([1, 1.25])
    with left:
        ui.panel_head("THE DEAL")
        _kv(ov["facts"])
    with right:
        ui.panel_head("WHAT THE COMPANY SAYS IT DOES")
        about = ov.get("about") or ""
        st.write(about[:1800] + (" …" if len(about) > 1800 else "") if about else "No description published yet.")
    if "blank check" in (ov.get("about") or "").lower():
        st.caption("This is a blank-cheque company (a SPAC): it raises money first and looks for a business to "
                   "buy afterwards, so there is nothing to value yet.")
    st.caption("Lock-up is the period in which insiders may not sell; shares often dip when it ends. The quiet "
               "period is when the banks that sold the deal may not publish research. Source: Nasdaq's public "
               "IPO pages; the description is the company's own, from its prospectus.")


@st.dialog("World Map feeds", width="large")
def map_setup_dialog(p: dict):
    """Paste the OpenSky account and the ship feed's contact address into the app. They are written to .env
    on this computer, never shown again, and each feed is then asked once so the result is on screen."""
    from invterm import config
    from invterm.terminal import worldmap as M

    has = bool(M.opensky_login())
    _verdict("OpenSky Network: aircraft for the whole world",
             ["Free. Without an account it answers about 100 whole-world requests a day; with one, ten times that.",
              "1. Create a free account on opensky-network.org and sign in.",
              "2. Open your account page there and create an API client. It shows a client id and a client secret.",
              "3. Paste both below and press Save."])
    st.link_button("Open my OpenSky account page", M.OPENSKY_ACCOUNT_PAGE)
    st.caption("An OpenSky account is saved on this computer. Paste new details to replace it."
               if has else "No OpenSky account is saved yet.")
    with st.form("map_setup_form", border=False):
        c = st.columns(2)
        cid = c[0].text_input("Client id", key="map_setup_cid", autocomplete="off")
        secret = c[1].text_input("Client secret", type="password", key="map_setup_secret", autocomplete="off")
        contact = st.text_input(
            "Your email, for the ship feed (optional)", key="map_setup_contact", autocomplete="off",
            help="The free ship feed, Open Waters AIS, needs no key. From 2027 it asks every app for a contact "
                 "address so it can warn you before blocking anything. It is sent only to them.")
        go_ = st.form_submit_button("Save and test the feeds", type="primary")
    if go_:
        values, problems = M.setup_values(cid, secret, contact)
        for line in problems:
            st.warning(line)
        if values:
            config.save_env(values)
            M.forget_opensky()
            st.success("Saved on this computer: " + ", ".join(
                {"INVTERM_OPENSKY_CLIENT_ID": "client id", "INVTERM_OPENSKY_CLIENT_SECRET": "client secret",
                 "INVTERM_MAP_CONTACT": "contact address"}[k] for k in values) + ". No restart needed.")
        elif not problems:
            st.caption("Nothing was typed, so nothing changed. The feeds are tested as they are.")
        with st.spinner("Asking each feed once (up to half a minute)..."):
            lines = M.check_feeds()
        _verdict("What each feed answered", lines)
        st.caption("Close this window to go back to the map. It picks up the new settings at its next refresh.")
    else:
        st.caption("What you paste is kept only in the .env file on this computer and is never shown again. "
                   "Leave a box empty to keep what is saved.")


WINDOWS = {"mapsetup": map_setup_dialog, "release": release_dialog, "ratemonth": rate_dialog, "forecast": forecast_dialog,
           "sovereign": yield_dialog, "weather": weather_dialog, "riskdays": risk_days_dialog,
           "crash": crash_dialog, "filing": filing_dialog, "ipo": ipo_dialog}


def open_window(kind: str, payload) -> bool:
    """Open the window for `kind` if this module has one. Returns whether it did."""
    fn = WINDOWS.get(kind)
    if fn is None:
        return False
    fn(payload or {})
    return True
