"""Terminal: a dense, Bloomberg-style screen for your portfolio.

Function keys and the command bar (top of every page) drive it; every row in every table can be clicked to open a
detail window. Live panels refresh every 30 seconds while the page is open.
"""
from __future__ import annotations

import platform
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from sqlalchemy import select

from invterm.app import ui
from invterm.app.common import data, db
from invterm.app.theme import no_images
from invterm.config import get_settings
from invterm.db import models as m
from invterm.providers.markets import market_status
from invterm.terminal import commands as cmd
from invterm.terminal.universe import HOME_INDICES, INDEX_GROUPS, SECTOR_GROUP

LONDON = ZoneInfo("Europe/London")
AMBER, UP, DOWN, MUTED = ui.AMBER, ui.UP, ui.DOWN, ui.MUTED

CSS = f"""
<style>
  .tbar {{display:flex; gap:16px; align-items:center; background:{AMBER}; color:#111; padding:4px 10px;
          font-weight:700; font-size:.8rem; letter-spacing:.04em; font-family:{ui.MONO}; border-radius:2px;}}
  .tbar .sp {{flex:1}}
  .chip {{padding:0 6px; font-size:.72rem; background:#111;}}
  .chip.open {{color:{UP};}} .chip.closed {{color:#999;}}
  .tape {{overflow:hidden; white-space:nowrap; background:#141518; border:1px solid #2c2f35; font-size:.84rem;
          padding:4px 0; margin:4px 0 8px 0; font-family:{ui.MONO};}}
  .tape span.inner {{display:inline-block; padding-left:100%; animation: tape 110s linear infinite;}}
  .tape:hover span.inner {{animation-play-state: paused;}}
  .tape b {{color:{AMBER}; font-weight:600; margin-left:24px;}}
  @keyframes tape {{0% {{transform:translateX(0)}} 100% {{transform:translateX(-100%)}}}}
  .ph {{background:#2E2A22; color:{AMBER}; padding:4px 8px; font-size:.76rem; letter-spacing:.08em;
        font-weight:700; font-family:{ui.MONO}; border-left:3px solid {AMBER}; margin:6px 0 2px 0;}}
  .ph .r {{float:right; color:{MUTED}; font-weight:400;}}
  .warn {{color:#FFD27A; font-size:.8rem;}}
</style>
"""

FKEYS = ["PORT", "WEI", "MON", "MOST", "GOVT", "GC", "FX", "CMDTY", "ECO", "EVTS", "TOP", "ALRT", "BRIEF", "AUTO",
         "HELP"]


def ph(title: str, right: str = ""):
    r = f'<span class="r">{ui.esc(right)}</span>' if right else ""
    st.markdown(f'<div class="ph">{ui.esc(title)}{r}</div>', unsafe_allow_html=True)


def _ago(ts) -> str:
    if ts is None:
        return "never"
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    mins = (datetime.now(timezone.utc) - ts).total_seconds() / 60
    if mins < 1:
        return "just now"
    if mins < 90:
        return f"{mins:.0f}m ago"
    if mins < 48 * 60:
        return f"{mins / 60:.0f}h ago"
    return f"{mins / 1440:.0f}d ago"


def _local(ts) -> str:
    if ts is None or ts != ts:
        return ""
    t = pd.Timestamp(ts)
    if t.tzinfo is None:
        t = t.tz_localize("UTC")
    t = t.tz_convert(LONDON)
    return t.strftime("%H:%M") if t.date() == datetime.now(LONDON).date() else t.strftime("%d %b %H:%M")


# --------------------------------------------------------------------------- data loading
def _load(max_age_min: float = 0.5, live: bool = False) -> dict:
    """Portfolio and market board. With `live` on, the page redraws every 30 seconds, so a board stored in the last
    half hour is shown at once and the new prices are fetched behind it, ready for the next redraw."""
    from invterm.portfolio.valuation import value_portfolio
    from invterm.terminal.monitor import STALE_AFTER, get_board, refresh_in_background

    with data() as (s, ds):
        ds.quote_max_age = 1.0  # as live as the free feed allows
        v = value_portfolio(s, ds)
        held = list(v.holdings["ticker"]) if len(v.holdings) else []
        st.session_state["_held"] = held
        now = datetime.now(timezone.utc)
        weekend = now.weekday() == 5 or (now.weekday() == 6 and now.hour < 21)  # futures and FX reopen Sunday night
        wanted = timedelta(minutes=10 if weekend else max_age_min)
        behind = live and not get_settings().offline
        board, taken, stale, errors = get_board(s, held, max(wanted, STALE_AFTER) if behind else wanted)
        engine = s.get_bind()
    if behind and taken is not None and datetime.now(timezone.utc) - taken > wanted:
        refresh_in_background(engine, held)
    return {"v": v, "held": held, "board": board, "taken": taken, "stale": stale, "errors": errors}


def board_frame(board: pd.DataFrame, groups: list[str], area: bool = False, only=None) -> pd.DataFrame:
    if not len(board):
        return pd.DataFrame()
    b = board[board["group"].isin(groups)].copy()
    if only is not None and b["ticker"].isin(only).any():  # a customised board with other symbols shows in full
        b = b[b["ticker"].isin(only)]
    b["Last"] = b["last"]
    b["Chg"] = b["chg"]
    b["Chg %"] = b["chg_pct"]
    b.loc[b["unit"] == "%", "Chg %"] = None  # yields: the change is in percentage points
    b = b.rename(columns={"label": "Name", "ticker": "Ticker"})
    if area:
        from invterm.terminal.universe import AREA

        b["Area"] = b["group"].map(AREA).fillna(b["group"])
        b["_order"] = b["group"].map({g: i for i, g in enumerate(groups)})
        b = b.sort_values("_order", kind="stable")
        return b[["Area", "Name", "Last", "Chg", "Chg %", "Ticker"]]
    return b[["Name", "Last", "Chg", "Chg %", "Ticker"]]


def board_grid(board, groups, key, height="auto", area=False, only=None):
    df = board_frame(board, groups, area, only)
    if not len(df):
        st.caption("No data yet.")
        return
    dp = {"Last": 2, "Chg": 2}
    if "US yields" in groups and len(groups) == 1:
        dp = {"Last": 3, "Chg": 3}
    if "FX" in groups:
        dp = {"Last": 4, "Chg": 4}
    if "Chg %" in df and df["Chg %"].isna().all():
        df = df.drop(columns="Chg %")  # yields move in points, not per cent: no empty column
    ui.grid(ui.styled(df, signed=[c for c in ("Chg", "Chg %") if c in df], dp=dp), key=key, kind="security",
            ticker_col="Ticker", height=height,
            column_config={"Ticker": None, "Area": st.column_config.TextColumn(width=70)} if area
            else {"Ticker": st.column_config.TextColumn(width="small")})


def blotter_frame(v) -> pd.DataFrame:
    df = v.holdings
    if not len(df):
        return pd.DataFrame()
    d = df.copy()
    before = d["value_base"] - d["day_change_base"]
    d["Day %"] = (d["day_change_base"] / before * 100).where(before > 0)
    out = pd.DataFrame({
        "Ticker": d["ticker"], "Account": d["account"].str.replace("Stocks & Shares ISA", "ISA")
        .str.replace("General Investment", "GIA"), "Last": d["price"], "Ccy": d["currency"], "Day %": d["Day %"],
        "Shares": d["shares"], "Avg cost": d["avg_price"], "Value £": d["value_base"], "Day £": d["day_change_base"],
        "P/L £": d["pl_base"], "Return %": d["return_pct"], "Weight %": d["allocation_pct"]})
    return out.sort_values("Value £", ascending=False)


def blotter(v, key: str, height="auto"):
    df = blotter_frame(v)
    if not len(df):
        st.info("No holdings yet. Add them on Holdings & Import (HOLD).")
        return
    ui.grid(ui.styled(df, signed=["Day %", "Day £", "P/L £", "Return %"], dp={"Shares": 4, "Weight %": 1}),
            key=key, kind="security", ticker_col="Ticker", height=height)


# --------------------------------------------------------------------------- live panels
def top_bar(d: dict, slim: bool = False):
    """The amber status strip. `slim` leaves out what the panels below already say (portfolio total, delay note)."""
    now = datetime.now(LONDON)
    chips = []
    for name, probe in (("LSE", "SHEL.L"), ("NYSE", "SPY"), ("XETRA", "SAP.DE"), ("TSE", "7203.T")):
        stt = market_status(probe)
        chips.append(f'<span class="chip {"open" if stt == "open" else "closed"}">{name} {stt.upper()}</span>')
    fresh = (f"PRICES {'STALE ' if d['stale'] else ''}{_ago(d['taken'])}" if d["taken"] else "PRICES: NO DATA")
    sample = " · SAMPLE DATA" if get_settings().offline else ""
    v = d["v"]
    tot = f"£{v.total_base:,.2f}" if v.total_base else ""
    if slim:
        st.markdown(f'<div class="tbar"><span>INVTERM</span><span>{now:%a %d %b %H:%M:%S} UK</span>{"".join(chips)}'
                    f'<span class="sp"></span><span>{fresh}{sample}</span></div>', unsafe_allow_html=True)
        return
    st.markdown(f'<div class="tbar"><span>INVTERM</span><span>{now:%a %d %b %H:%M:%S} UK</span>{"".join(chips)}'
                f'<span class="sp"></span><span>PORTFOLIO {tot}</span><span>{fresh}{sample}</span>'
                f'<span>LSE ~15M DELAYED · RESEARCH ONLY</span></div>', unsafe_allow_html=True)


def tape(d: dict, holdings: bool = True):
    """The scrolling strip. With `holdings` it opens with what you own (your own dashboard); without, it is the
    market only (the Markets home, where the My Money panel is the one place for your own prices)."""
    items = []
    for r in (blotter_frame(d["v"]).to_dict("records") if holdings else []):
        items.append(f'<b>{ui.esc(r["Ticker"])}</b> {ui.num(r["Last"])} {ui.chg_html(r["Day %"])}')
    if len(d["board"]):
        for r in d["board"].drop_duplicates("ticker").to_dict("records"):
            if r["group"] in ("Inside your ETFs", "Peers of your stocks"):
                continue  # the tape is your holdings, then the market: not a watch on one company's rivals
            val = f"{r['last']:.3f}%" if r["unit"] == "%" else ui.num(r["last"], 4 if r["unit"] == "x" else 2)
            items.append(f'<b>{ui.esc(r["label"])}</b> {val} '
                         + (ui.chg_html(r.get("chg"), 3, "") if r["unit"] == "%" else ui.chg_html(r.get("chg_pct"))))
    st.markdown(f'<div class="tape"><span class="inner">{"".join(items)}</span></div>', unsafe_allow_html=True)


def live_header(max_age: float):
    d = _load(max_age, live=st.session_state.get("term_live", True))
    st.session_state["_term_data"] = d
    top_bar(d)
    tape(d)


def heat_frame(board: pd.DataFrame, group: str) -> pd.DataFrame:
    if not len(board):
        return pd.DataFrame()
    sub = board[board["group"] == group]
    return pd.DataFrame({"Ticker": sub["ticker"], "Name": sub["label"], "Last": sub["last"], "Chg %": sub["chg_pct"]})


def heat(board, group, key, names=False, height="auto"):
    df = heat_frame(board, group)
    if not len(df):
        st.caption("No data yet.")
        return

    def bg(v):
        if v is None or v != v:
            return ""
        a = min(abs(v) / 4, 1) * 0.55 + 0.12
        return f"background-color: rgba({'61,220,132' if v > 0 else '255,92,92'},{a:.2f}); color: #fff"
    sty = df.style.format({"Last": "{:,.2f}", "Chg %": "{:+.2f}%"}, na_rep="—").map(bg, subset=["Chg %"])
    if names:  # funds standing for a sector: the name says more than the fund's ticker
        sty = df[["Name", "Chg %", "Ticker"]].sort_values("Chg %", ascending=False).style.format(
            {"Chg %": "{:+.2f}%"}, na_rep="—").map(bg, subset=["Chg %"])
        height = 33 * len(df) + 38
    ui.grid(sty, key=key, kind="security", ticker_col="Ticker", height=height,
            column_config={"Ticker": None, "Name": st.column_config.TextColumn("Sector")} if names
            else {"Name": None})


def live_panels(max_age: float):
    d = _load(max_age, live=st.session_state.get("term_live", True))
    st.session_state["_term_data"] = d
    v = d["v"]
    c1, c2 = st.columns([1.45, 1])
    with c1:
        ph("PORTFOLIO <PORT> · click a row for details", f"£{v.total_base:,.2f} · cash £{v.cash_base:,.2f}")
        blotter(v, "t_blot")
        day = v.day_change_base
        before = v.total_base - (day or 0)
        pl = v.unrealised_pl_base or 0
        m1, m2, m3, m4 = st.columns(4)
        ui.tile("Total value", f"£{v.total_base:,.2f}", key="t_total", container=m1,
                open=("portfolio", {"view": "Performance"}))
        ui.tile("Today", f"{'+' if (day or 0) >= 0 else '-'}£{abs(day or 0):,.2f}",
                f"{day / before * 100:+.2f}%" if day is not None and before else None, key="t_today", container=m2,
                open=("portfolio", {"view": "Today"}))
        ui.tile("Gain / loss", f"{'+' if pl >= 0 else '-'}£{abs(pl):,.2f}", key="t_gain", container=m3,
                open=("portfolio", {"view": "Since you bought"}))
        ui.tile("Cash", f"£{v.cash_base:,.2f}", key="t_cash", container=m4,
                open=("portfolio", {"view": "Accounts & cash"}))
        if v.issues:
            st.markdown('<div class="warn">' + "<br>".join(ui.esc(i) for i in v.issues[:4]) + "</div>",
                        unsafe_allow_html=True)
        a, b, c = st.columns([1, 1, 1.25])
        with a:
            ph("PEERS <RV>")
            heat(d["board"], "Peers of your stocks", "t_peers")
        with b:
            ph("INSIDE YOUR ETFS")
            heat(d["board"], "Inside your ETFs", "t_etf")
        with c:
            ph("US SECTORS TODAY")
            heat(d["board"], SECTOR_GROUP, "t_sect", names=True)
    with c2:
        ph("WORLD MARKETS <WEI>", f"updated {_ago(d['taken'])}")
        n = len(board_frame(d["board"], INDEX_GROUPS, only=HOME_INDICES))
        board_grid(d["board"], INDEX_GROUPS, "t_wei", height=min(740, 33 * n + 38), area=True, only=HOME_INDICES)
    c3, c4, c5 = st.columns(3)
    with c3:
        ph("US YIELDS <GOVT> · change in pp")
        board_grid(d["board"], ["US yields"], "t_govt")
    with c4:
        ph("FX & CRYPTO <FX>")
        board_grid(d["board"], ["FX", "Crypto"], "t_fx")
    with c5:
        ph("COMMODITIES <CMDTY>")
        board_grid(d["board"], ["Commodities"], "t_cmdty")


# --------------------------------------------------------------------------- feeds (DB)
def news_grid(tickers, kinds=("news", "filing", "insider"), days=7, limit=60, key="t_news", height=420, held=None):
    from invterm.research.news import news_frame

    with db() as s:
        df = news_frame(s, tickers, days, 800)
    if not len(df):
        st.caption("Nothing stored yet. The morning job, or the N / CF commands, pull news and filings.")
        return
    df = df[df["category"].isin(kinds)].head(limit)
    held = set(held or [])
    out = pd.DataFrame({"time": df["published"].map(_local),
                        "ticker": df["ticker"], "own": df["ticker"].map(lambda t: "★" if t in held else ""),
                        "type": df["category"].map({"news": "", "filing": "FILING", "insider": "INSIDER"}),
                        "title": df["title"], "publisher": df["publisher"], "url": df["url"],
                        "verification": df["verification"]})
    ui.grid(out, key=key, kind="news", height=height,
            column_config={"url": None, "verification": None, "own": st.column_config.TextColumn("", width=30),
                           "title": st.column_config.TextColumn("headline", width="large"),
                           "type": st.column_config.TextColumn("", width="small")})


NEWS_VIEWS = ["World", "For you", "US", "UK", "Europe", "Asia", "Emerging", "Rates"]


def world_news_frame(view="World", days=3, limit=120, topic=None) -> pd.DataFrame:
    """The world feed for one view, and a background refresh when what is stored has gone stale."""
    from invterm.app.common import _engine
    from invterm.config import get_settings
    from invterm.portfolio.service import active_holdings
    from invterm.research import world_news as wn
    from invterm.terminal.universe import lookthrough

    with db() as s:
        if not get_settings().offline and wn.is_stale(s):
            wn.refresh_in_background(_engine())
        named = [(h.ticker, h.name) for h in active_holdings(s)]
        kinds = ("news", "filing", "insider") if view == "For you" else ("news",)
        return wn.world_frame(s, named, lookthrough(s), days, limit, view, topic, kinds=kinds)


def world_news_grid(view="World", days=3, limit=120, key="t_news", height=430, topic=None, wide=False):
    df = world_news_frame(view, days, limit, topic)
    if not len(df):
        st.caption("No headlines for this view yet. They download in the background a few seconds after the "
                   "Terminal opens, and again every 20 minutes; pick the view again in a moment."
                   if view != "For you" else
                   "Nothing about your holdings in the last few days. The morning job pulls their news and filings.")
        return
    you = (df["mark"] + " " + df["ticker"].fillna("")).str.strip()
    kind = df["category"].map({"filing": "FILING · ", "insider": "INSIDER · "}).fillna("")
    out = pd.DataFrame({"time": df["published"].map(_local), "you": you, "region": df["region"],
                        "topic": df["topic"], "title": kind + df["title"], "publisher": df["publisher"],
                        "url": df["url"], "verification": df["verification"], "summary": df["summary"],
                        "ticker": df["ticker"], "why": df["why"]})
    cfg = {"url": None, "verification": None, "summary": None, "ticker": None, "why": None,
           "time": st.column_config.TextColumn("Time", width=58 if not wide else 90),
           "you": st.column_config.TextColumn("You", width=66, help="★ you own it · ◆ it is inside your funds"),
           "region": st.column_config.TextColumn("Region", width=64),
           "topic": st.column_config.TextColumn("Topic", width="small"),
           "title": st.column_config.TextColumn("Headline", width="large"),
           "publisher": st.column_config.TextColumn("Source", width="small")}
    if not wide:
        cfg["topic"] = cfg["publisher"] = None  # both are in the pop-up; the headline needs the room
        if view in ("US", "UK", "Europe"):
            cfg["region"] = None  # one region: the column would repeat itself
    ui.grid(out, key=key, kind="news", height=height, column_config=cfg)


def world_news_panel():
    """Home screen news: the world by default, one click to your own holdings or a region."""
    ph("WORLD NEWS <TOP>", "★ you own it · ◆ inside your funds")
    view = st.segmented_control("News view", NEWS_VIEWS, default="World", key="t_news_view",
                                label_visibility="collapsed") or "World"
    world_news_grid(view, 4 if view == "For you" else 3, 120, f"t_news_{view}", 430)


def top_view():
    """<TOP>: the full feed with region and topic filters, and where it comes from."""
    from invterm.research import world_news as wn

    a, b, c, e = st.columns([3.2, 1.2, 0.8, 0.9], vertical_alignment="bottom")
    view = a.segmented_control("View", NEWS_VIEWS, default="World", key="f_top_view") or "World"
    topic = b.selectbox("Topic", ["All topics"] + wn.TOPICS, key="f_top_topic", disabled=view == "Rates")
    days = c.selectbox("Days", [1, 3, 7, 14], index=1, key="f_top_days")
    if e.button("Refresh now", key="f_top_refresh", width="stretch"):
        with st.spinner("Downloading headlines from every source…"), db() as s:
            st.session_state["_top_msg"] = wn.refresh_world_news(s, force=True)
    if st.session_state.get("_top_msg"):
        st.caption(st.session_state.pop("_top_msg"))
    world_news_grid(view, days, 400, f"f_top_{view}", 600, None if topic == "All topics" else topic, wide=True)
    with st.expander("Where these headlines come from"):
        st.caption("Free public feeds and Yahoo's index and sector headlines, refreshed every 20 minutes while the "
                   "Terminal is open and by the scheduled jobs. Only the headline, the publisher's one-line "
                   "description and the link are kept; the article opens on the publisher's site, and some "
                   "publishers (FT, WSJ) need a subscription to read in full. Region and topic are worked out "
                   "from the wording of the headline, so a few will be filed in the wrong place.")
        with db() as s:
            st.dataframe(wn.sources_frame(s), hide_index=True, width="stretch", key="f_top_sources")


def market_agenda(days: int = 7, per_day: int = 4):
    """The week ahead for the whole market: top-importance economic releases and the biggest earnings reports."""
    from invterm.terminal import market_calendar as mc
    from invterm.terminal import world as W

    now = datetime.now(timezone.utc)
    rel = W.calendar_view(W.econ_calendar(), None, 3, now, upcoming_only=True)
    return mc.agenda(mc.earnings_calendar(6), rel, date.today(), days, per_day), rel


def agenda_grid(key="t_evts", height=360, days: int = 7, per_day: int = 4):
    """Market-wide events, the same for everyone: nothing here depends on what you own. Click a row: an earnings
    row opens the company, a release opens its history."""
    df, rel = market_agenda(days, per_day)
    if not len(df):
        st.caption("No market calendar right now: the release and earnings feeds did not answer.")
        return
    releases = {f"{r['area']}: {r['event']}": r for r in rel.to_dict("records")}
    payloads = []
    for r in df.to_dict("records"):
        if r["kind"] == "Earnings":
            payloads.append(("security", r["ticker"], "Key dates"))
        else:
            x = releases.get(r["what"])
            payloads.append(("release", {"event": x["event"], "area": x["area"], "ccy": x.get("ccy") or "",
                                         "importance": x["importance"], "forecast": x["forecast"],
                                         "previous": x["previous"], "when": x["when"].isoformat()}) if x else None)
    out = pd.DataFrame({"day": df["date"].map(lambda d: f"{d:%a %d}"), "time": df["time"], "what": df["what"],
                        "type": df["kind"], "expected": df["detail"]})
    ui.grid(out, key=key, kind="mixed", payloads=payloads, height=height,
            column_config={"day": st.column_config.TextColumn("Day", width=62),
                           "time": st.column_config.TextColumn("Time", width=52,
                                                               help="UK time for releases; pre = before the US "
                                                                    "open, post = after the US close"),
                           "what": st.column_config.TextColumn("What", width="large"),
                           "type": st.column_config.TextColumn("Type", width=70),
                           "expected": st.column_config.TextColumn("Expected", width="small")})


def alerts_grid(limit=40, key="t_alrt", height=300):
    with db() as s:
        rows = list(s.scalars(select(m.AlertEvent).where(m.AlertEvent.acknowledged.is_(False))
                              .order_by(m.AlertEvent.created_at.desc()).limit(limit)))
        df = pd.DataFrame([{"time": _local(a.created_at), "severity": a.severity, "ticker": a.ticker,
                            "message": a.message.split(" http")[0], "kind": a.kind, "id": a.id,
                            "created": a.created_at.strftime("%d %b %H:%M"), "full": a.message} for a in rows])
    if not len(df):
        st.caption("No open alerts.")
        return
    ui.grid(df, key=key, kind="alert", height=height,
            column_config={"id": None, "created": None, "kind": None, "full": None,
                           "message": st.column_config.TextColumn(width="large")})


def macro_grid(full=False, key="t_eco", height="auto"):
    from invterm.terminal.macro import SOURCE_NAMES, last_macro_refresh, macro_table

    with db() as s:
        df = macro_table(s)
        last = last_macro_refresh(s)
    if not len(df):
        st.caption("No macro data yet.")
        return last
    out = pd.DataFrame({"Region": df["region"], "Indicator": df["indicator"], "Now": df["value"],
                        "Chg": df["change"], "1y ago": df["year_ago"],
                        "As of": df["as_of"].map(lambda d: f"{d:%d %b %Y}" if d is not None and d == d else "—")})
    if full:
        out["Source"] = df["source"].map(SOURCE_NAMES)
        out["Why it matters"] = df["why"]
    ui._ORIG_DATAFRAME(ui.styled(out, signed=["Chg"]), hide_index=True, height=height, key=key)
    return last


def automation_view():
    from invterm.alerts.notify import channels
    from invterm.jobs.runner import JOBS
    from invterm.jobs.scheduler import LABEL, SCHEDULE

    with db() as s:
        last = {}
        for j in JOBS:
            r = s.scalars(select(m.JobRun).where(m.JobRun.job == j).order_by(m.JobRun.started_at.desc()).limit(1)).first()
            last[j] = (r.started_at, r.status) if r else None
    installed = None
    if platform.system() == "Darwin":
        installed = {j: (Path.home() / "Library" / "LaunchAgents" / f"{LABEL.format(job=j)}.plist").exists()
                     for j, *_ in SCHEDULE}
    rows = []
    for j, _, _, desc in SCHEDULE:
        lr = last.get(j)
        rows.append({"job": j, "scheduled": "—" if installed is None else ("on" if installed.get(j) else "OFF"),
                     "when": desc, "last run": "never" if not lr else _ago(lr[0]),
                     "result": "" if not lr else lr[1]})
    ui._ORIG_DATAFRAME(pd.DataFrame(rows), hide_index=True, key="t_auto")
    ch = channels()
    st.caption("Notifications: " + " · ".join(f"{k} {'on' if on else 'off'}" for k, on in ch.items()))
    ua = get_settings().sec_user_agent
    if "contact not set" in ua or "example.com" in ua:
        st.markdown('<div class="warn">SEC filings are off: add your contact to INVTERM_SEC_USER_AGENT in .env.</div>',
                    unsafe_allow_html=True)
    if installed is not None and not any(installed.values()):
        st.markdown('<div class="warn">Schedule not installed: run <b>invterm schedule install</b> once.</div>',
                    unsafe_allow_html=True)


# --------------------------------------------------------------------------- function views
def run_function(c: cmd.Command, d: dict):
    held, v, f = d["held"], d["v"], c.func
    if c.ticker:  # every security function opens the detail window on the right tab
        st.session_state["term_cmd"] = ""
        if f == "RES":
            from invterm.app.common import open_research

            open_research(c.ticker)
            return
        ui.request_open("security", c.ticker, ui.SECTION_FOR_CODE.get(f, "Overview"))
        return
    title = f"{f} <GO> · {cmd.FUNCTIONS[f][1]}"
    st.markdown(f'<div class="tbar"><span>{ui.esc(title)}</span><span class="sp"></span></div>', unsafe_allow_html=True)
    if f == "HELP":
        help_view()
    elif f == "PORT":
        blotter(v, "f_port")
        if len(v.holdings):
            acc = v.holdings.groupby("account")[["value_base", "pl_base", "day_change_base"]].sum().reset_index()
            acc.columns = ["Account", "Value £", "P/L £", "Day £"]
            st.caption("Click an account for its chart, what moved it and how it compares with the market.")
            ev = ui._ORIG_DATAFRAME(ui.styled(acc, signed=["P/L £", "Day £"]), hide_index=True, key="f_port_acc",
                                    on_select="rerun", selection_mode="single-row")
            picked = getattr(getattr(ev, "selection", None), "rows", None) or []
            if picked:
                ui.request_open("portfolio", {"view": "Performance", "account": acc["Account"].iloc[picked[0]]})
                st.session_state.pop("f_port_acc", None)
                st.rerun()
    elif f in ("WEI", "MON", "GOVT", "FX", "CMDTY"):
        from invterm.terminal.monitor import board_layout

        with db() as s:
            groups = {"WEI": INDEX_GROUPS, "GOVT": ["US yields"], "FX": ["FX", "Crypto"],
                      "CMDTY": ["Commodities"]}.get(f) or list(board_layout(s, held))
        n = len(board_frame(d["board"], groups))
        if f == "WEI":
            a, b = st.columns([1.7, 1])
            with a:
                ph("INDICES BY REGION")
                board_grid(d["board"], groups, "f_WEI", height=33 * n + 40, area=True)
            with b:
                ph("US SECTORS TODAY · best first")
                heat(d["board"], SECTOR_GROUP, "f_WEI_sect", names=True)
                st.caption("Each sector of the S&P 500 through its SPDR fund. Click one for its chart.")
        else:
            board_grid(d["board"], groups, f"f_{f}", height=min(900, 36 * (n + 1) + 4), area=f == "MON")
        if f == "GOVT":
            ph("OFFICIAL RATES · FRED, BANK OF ENGLAND, ONS")
            macro_grid(False, "f_govt_eco")
    elif f == "MOST":
        _most()
    elif f == "GC":
        _gc()
    elif f == "ECO":
        _eco()
    elif f == "EVTS":
        agenda_grid("f_evts", 560, 10, 12)
        st.caption("The whole market's week: top-importance economic releases and the biggest US earnings "
                   "reports. Dates for what you own are on the Calendar (CAL) under My dates.")
    elif f == "TOP":
        top_view()
    elif f == "ALRT":
        alerts_grid(200, "f_alrt", 500)
        if st.button("Mark all as read", key="ack_all"):
            from invterm.alerts.engine import acknowledge

            with db() as s:
                ids = list(s.scalars(select(m.AlertEvent.id).where(m.AlertEvent.acknowledged.is_(False))))
                acknowledge(s, ids)
            st.rerun()
    elif f == "BRIEF":
        _brief_view()
    elif f == "AUTO":
        from invterm.jobs.runner import AUTOMATION_MATRIX

        automation_view()
        ui._ORIG_DATAFRAME(pd.DataFrame(AUTOMATION_MATRIX, columns=["Task", "When"]), hide_index=True, key="f_auto_m")


def help_view():
    from invterm.app.navigation import PAGE_CODES

    st.caption("Type in the command bar at the top of any page, then press Enter. A ticker on its own opens its "
               "detail window; add a code to jump to a tab (e.g. AAPL ANR). Every table row is clickable.")
    a, b = st.columns([1.4, 1])
    with a:
        st.markdown("**Functions**")
        ui._ORIG_DATAFRAME(pd.DataFrame(cmd.help_rows()), hide_index=True, height=820, key="t_help")
    with b:
        st.markdown("**Pages**")
        from invterm.app.navigation import VIEW_CODES, in_menu

        ui._ORIG_DATAFRAME(pd.DataFrame([{"code": k, "page": p[0], "section": p[2],
                                          "in menu": "yes" if in_menu(p[1]) else "by code only"}
                                         for k, p in PAGE_CODES.items()]),
                           hide_index=True, height=600, key="t_help_pages")
        st.markdown("**Shortcuts to one view of a page**")
        ui._ORIG_DATAFRAME(pd.DataFrame([{"code": k, "opens": f"{PAGE_CODES[c][0]} ({c})", "view": v}
                                         for k, (c, v) in VIEW_CODES.items()]),
                           hide_index=True, height=300, key="t_help_views")


def _most():
    from invterm.terminal import security as sec

    pick = st.segmented_control("Screen", list(sec.MOST_SCREENS), default="Top gainers", key="most_pick",
                                label_visibility="collapsed") or "Top gainers"
    df = sec.most(sec.MOST_SCREENS[pick], 40)
    if not len(df):
        st.info("Market movers unavailable right now (Yahoo screener).")
        return
    df = df.rename(columns={"price": "Last", "chg_pct": "Chg %", "volume": "Volume", "avg_volume": "Avg volume",
                            "market_cap": "Market cap", "fwd_pe": "Fwd P/E"})
    ui.grid(ui.styled(df, signed=["Chg %"], dp={"Fwd P/E": 1}), key="f_most", kind="security", ticker_col="ticker",
            height=620)
    st.caption("US stocks, from Yahoo's screens; prices near real time. Click a row for details.")


def _gc():
    from invterm.terminal import security as sec

    with st.spinner("Loading yield curves…"):
        df = sec.yield_curves()
    if not len(df):
        st.info("Yield curve data unavailable right now (FRED / Bank of England).")
        return
    fig = go.Figure()
    for country, colr in (("US", ui.AMBER), ("UK", "#4FB3FF")):
        sub = df[df["country"] == country]
        if not len(sub):
            continue
        fig.add_trace(go.Scatter(x=sub["years"], y=sub["now"], name=f"{country} now", mode="lines+markers",
                                 line=dict(color=colr, width=2.4), text=sub["tenor"]))
        fig.add_trace(go.Scatter(x=sub["years"], y=sub["m1"], name=f"{country} 1 month ago", mode="lines",
                                 line=dict(color=colr, width=1, dash="dot")))
        fig.add_trace(go.Scatter(x=sub["years"], y=sub["y1"], name=f"{country} 1 year ago", mode="lines",
                                 line=dict(color=colr, width=1, dash="dash")))
    fig.update_layout(height=420, paper_bgcolor=ui.PANEL, plot_bgcolor=ui.PANEL, margin=dict(l=4, r=4, t=8, b=4),
                      font=dict(color=ui.TEXT, size=12), legend=dict(orientation="h"), hovermode="x unified")
    fig.update_xaxes(title="years to maturity", type="log", tickvals=[0.083, 0.25, 0.5, 1, 2, 3, 5, 7, 10, 20, 30],
                     ticktext=["1M", "3M", "6M", "1Y", "2Y", "3Y", "5Y", "7Y", "10Y", "20Y", "30Y"], gridcolor=ui.GRID)
    fig.update_yaxes(ticksuffix="%", gridcolor=ui.GRID, side="right")
    st.plotly_chart(fig, width="stretch", key="gc_chart")
    t = df.rename(columns={"country": "Country", "tenor": "Tenor", "now": "Now %", "m1": "1M ago", "y1": "1Y ago"})
    t["Chg 1M"] = t["Now %"] - t["1M ago"]
    t["Chg 1Y"] = t["Now %"] - t["1Y ago"]
    t["As of"] = t["as_of"].map(lambda x: f"{x:%d %b %Y}")
    cols = ["Country", "Tenor", "Now %", "Chg 1M", "Chg 1Y", "1M ago", "1Y ago", "As of"]
    ui._ORIG_DATAFRAME(ui.styled(t[cols], signed=["Chg 1M", "Chg 1Y"],
                                 dp={c: 3 for c in ["Now %", "Chg 1M", "Chg 1Y", "1M ago", "1Y ago"]}),
                       hide_index=True, key="gc_tbl")
    st.caption("US: Treasury constant-maturity yields (FRED). UK: Bank of England zero-coupon gilt yields. "
               "An upward-sloping curve is normal; an inverted one (short above long) has often preceded recessions.")


def _eco():
    from invterm.terminal.macro import SERIES, macro_history, refresh_macro

    c1, c2 = st.columns([1, 5])
    if c1.button("Refresh macro now", key="eco_refresh"):
        with st.spinner("Fetching FRED, Bank of England and ONS…"):
            with db() as s:
                r = refresh_macro(s)
        if r["errors"]:
            c2.warning("; ".join(r["errors"]))
    last = macro_grid(True, "f_eco")
    st.caption(f"Refreshed {_ago(last)} · official sources, free")
    keys = {sr.label: sr.key for sr in SERIES}
    pick = st.multiselect("Chart", list(keys), default=["US 10Y Treasury", "UK 10Y gilt (zero-coupon)",
                                                         "BoE Bank Rate", "Fed funds rate"], key="eco_pick")
    if pick:
        fig = go.Figure()
        with db() as s:
            for lab in pick:
                ser = macro_history(s, keys[lab], 365 * 3)
                if len(ser):
                    fig.add_trace(go.Scatter(x=ser.index, y=ser.values, name=lab, mode="lines"))
        fig.update_layout(paper_bgcolor=ui.PANEL, plot_bgcolor=ui.PANEL, height=340, margin=dict(l=4, r=4, t=10, b=4),
                          font=dict(color=ui.TEXT, size=11), legend=dict(orientation="h"), hovermode="x unified")
        fig.update_xaxes(gridcolor=ui.GRID)
        fig.update_yaxes(gridcolor=ui.GRID, ticksuffix="%", side="right")
        st.plotly_chart(fig, width="stretch", key="eco_chart")


def _brief_view():
    from invterm.terminal.brief import latest_brief, write_brief

    with db() as s:
        md, path = latest_brief(s)
    c1, c2 = st.columns([1, 4])
    if c1.button("Build brief now", key="brief_now"):
        with st.spinner("Building the brief…"):
            with data() as (s, ds):
                r = write_brief(s, ds, send_notification=False)
        md, path = r["markdown"], r["path"]
    if md:
        c2.caption(f"Saved at {path}")
        st.markdown(no_images(md))
    else:
        st.info("No brief yet. It is built every weekday at 09:00 once the schedule is installed, or press the button.")


# --------------------------------------------------------------------------- page
def _fk_changed():
    st.session_state["term_cmd"] = st.session_state.get("term_fk") or ""


def render():
    ui.apply_theme()
    st.markdown(CSS, unsafe_allow_html=True)
    if "term_cmd" not in st.session_state:
        st.session_state["term_cmd"] = ""
    cur = st.session_state.get("term_cmd", "").strip().upper()
    st.session_state["term_fk"] = cur if cur in FKEYS else None  # keep the keys in step with the command bar
    a, b = st.columns([9, 1], vertical_alignment="center")
    a.pills("Functions", FKEYS, key="term_fk", on_change=_fk_changed, label_visibility="collapsed")
    live = b.toggle("Live", value=True, key="term_live")
    st.caption("Pick a function (pick it again to go back to the home screen). Live refreshes prices every 30 seconds.")
    every = 30 if live else None
    st.fragment(live_header, run_every=every)(0.5)

    command = st.session_state.get("term_cmd", "").strip()
    if command:
        d = st.session_state.get("_term_data") or _load(5)
        c = cmd.parse(command, d["held"])
        if c.error:
            st.markdown(f'<div class="warn">{ui.esc(c.error)}</div>', unsafe_allow_html=True)
        else:
            run_function(c, d)
        st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)
    st.fragment(live_panels, run_every=every)(0.5)
    d = st.session_state.get("_term_data") or _load(5)
    held = d["held"]

    from invterm.terminal.universe import coverage

    with db() as s:
        cov = coverage(s, held)
    c1, c2 = st.columns([1.25, 1])
    with c1:
        by_value = list(blotter_frame(d["v"])["Ticker"]) if len(d["v"].holdings) else []
        choices = by_value + [t for t in cov if t not in by_value]
        if choices:
            a, b = st.columns([1, 4])
            focus = a.selectbox("Chart", choices, index=0, key="term_focus", label_visibility="collapsed")
            with b:
                rng, style = ui.chart_controls("term", "1D")
            from invterm.terminal import security as sec

            ph(f"{focus} {'GIP' if rng == '1D' else 'GP'} · {rng}", "click any ticker in a table for full details")
            df = sec.bars(focus, rng)
            if len(df):
                hs = d["v"].holdings
                pos = hs[hs["ticker"] == focus] if len(hs) else pd.DataFrame()
                avg = pos["avg_price"].iloc[0] if len(pos) else None
                avg = float(avg) if avg is not None and avg == avg else None
                st.plotly_chart(ui.price_figure(df, style, 380, avg, ui._levels(focus),
                                                sma_lines=sec.sma_lines(focus, rng)),
                                width="stretch", key=f"term_chart_{focus}_{rng}_{style}")
            else:
                st.caption("No price data for this range.")
    with c2:
        st.fragment(world_news_panel, run_every=120 if live else None)()
    c3, c4, c5 = st.columns([1, 1.35, 1.15])
    with c3:
        ph("MARKET EVENTS <EVTS>", "the whole market")
        agenda_grid("t_evts", 380)
    with c4:
        ph("MACRO <ECO>")
        macro_grid(False, "t_eco", 380)
    with c5:
        ph("ALERTS <ALRT>")
        alerts_grid(30, "t_alrt", 200)
        ph("AUTOMATION <AUTO>")
        automation_view()
    from invterm.terminal.macro import last_macro_refresh, refresh_macro

    with db() as s:
        stale_macro = (last_macro_refresh(s) or datetime(2000, 1, 1, tzinfo=timezone.utc)) < \
            datetime.now(timezone.utc) - timedelta(hours=20)
    if stale_macro and not st.session_state.get("_macro_tried"):
        st.session_state["_macro_tried"] = True
        with st.spinner("Fetching macro data (FRED, Bank of England, ONS)…"):
            with db() as s:
                refresh_macro(s)
        st.rerun()
