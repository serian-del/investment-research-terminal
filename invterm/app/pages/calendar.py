"""Calendar (CAL): the whole market's dates first (economic releases, the biggest earnings reports), then the
dates of what you own with the cash each dividend is worth, then new listings. One security's own dates are on
its Key dates tab."""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import streamlit as st

from invterm.app import ui
from invterm.app.common import data, db, esc, money, setup_page
from invterm.app.theme import AMBER, GRID, INFO, MUTED, PANEL, PANEL2, UP

KIND_COLOUR = {"earnings": AMBER, "ex-dividend": INFO, "dividend paid": UP, "deadline": "#C792EA", "event": "#B0B7C3"}
KIND_LABEL = {"earnings": "Earnings", "ex-dividend": "Ex-dividend", "dividend paid": "Dividend paid",
              "deadline": "Deadline", "event": "Your event"}

GRID_CSS = f"""
<style>
  .cal {{width:100%; border-collapse:collapse; table-layout:fixed; font-size:.78rem; margin-bottom:.6rem;}}
  .cal th {{color:{MUTED}; font-weight:600; padding:2px 4px; text-align:left; border-bottom:1px solid {GRID};}}
  .cal td {{height:58px; vertical-align:top; padding:2px 4px; border:1px solid {GRID}; background:{PANEL};}}
  .cal td.out {{background:transparent; border-color:transparent;}}
  .cal td.today {{outline:1px solid {AMBER}; outline-offset:-1px; background:{PANEL2};}}
  .cal .d {{color:{MUTED}; font-size:.72rem;}}
  .cal td.today .d {{color:{AMBER}; font-weight:700;}}
  .cal .ev {{display:block; margin-top:2px; padding:0 2px; border-radius:2px; color:#111; font-weight:700;
             font-size:.68rem; letter-spacing:-.01em;
             white-space:nowrap; overflow:hidden; text-overflow:ellipsis; line-height:1.35;}}
  .cal .ev.est {{background:transparent !important; border:1px dashed; font-weight:600;}}
  .cal .ev.watch {{opacity:.6;}}
  .cal-legend span {{display:inline-block; margin-right:14px; font-size:.78rem; color:{MUTED};}}
  .cal-legend i {{display:inline-block; width:10px; height:10px; border-radius:2px; margin-right:5px;}}
</style>
"""


def _chip(e) -> str:
    colour = KIND_COLOUR.get(e.kind, MUTED)
    label = e.ticker.split(".")[0] if e.ticker else e.title.split()[0]  # the colour says what kind it is
    style = f"color:{colour};border-color:{colour}" if not e.confirmed else f"background:{colour}"
    cls = "ev" + ("" if e.confirmed else " est") + ("" if e.held else " watch")
    return f'<span class="{cls}" style="{style}" title="{esc(e.title)}. {esc(e.detail)}">{esc(label)}</span>'


def month_html(events, year: int, month: int, today: date) -> str:
    from invterm.research.calendar import month_grid

    head = "".join(f"<th>{d}</th>" for d in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"))
    body = ""
    for week in month_grid(events, year, month):
        body += "<tr>"
        for day, evs in week:
            if day is None:
                body += '<td class="out"></td>'
                continue
            body += (f'<td class="{"today" if day == today else ""}"><span class="d">{day.day}</span>'
                     + "".join(_chip(e) for e in evs[:3])
                     + (f'<span class="d"> +{len(evs) - 3} more</span>' if len(evs) > 3 else "") + "</td>")
        body += "</tr>"
    return f'<table class="cal"><tr>{head}</tr>{body}</table>'


def _next(events, kinds, today, held_only=True):
    return next((e for e in events if e.kind in kinds and e.date >= today and (e.held or not held_only)), None)


def _when(d: date, today: date) -> str:
    n = (d - today).days
    return "today" if n == 0 else ("tomorrow" if n == 1 else (f"in {n} days" if n > 0 else f"{-n} days ago"))


def ipo_view():
    """IPO: companies about to list in the US, those just priced, and new filings."""
    import pandas as pd

    from invterm.terminal import equity_plus as eq

    with st.spinner("Loading the IPO calendar…"):
        df = eq.ipo_calendar()
    if not len(df):
        st.info("No IPO calendar right now: Nasdaq's public calendar did not answer. Try again in a few minutes.")
        return
    counts = df["stage"].value_counts()
    k = st.columns(4)
    for col, stage, note in zip(k, ["Expected", "Priced", "Filed", "Withdrawn"],
                                ["date set, not yet trading", "now trading", "papers lodged, no date yet",
                                 "listing called off"]):
        col.metric(stage, int(counts.get(stage, 0)), note, delta_color="off", delta_arrow="off")
    stages = [s_ for s_ in ["Expected", "Priced", "Filed", "Withdrawn"] if s_ in counts]
    pick = st.segmented_control("Stage", stages, default=stages[0], key="ipo_stage", label_visibility="collapsed") \
        or stages[0]
    d = df[df["stage"] == pick]
    out = pd.DataFrame({"Date": d["date"].map(lambda x: f"{x:%a %d %b}" if x else "—"), "Ticker": d["ticker"],
                        "Company": d["company"], "Exchange": d["exchange"], "Price $": d["price"],
                        "Shares": d["shares"].map(ui.big), "Raising $": d["raising_usd"].map(ui.big)})
    ui.panel_head(f"US IPO CALENDAR <IPO> · {pick.upper()} · this month and next", right="click a row for the deal")
    ui.grid(out, key=f"ipo_tbl_{pick}", kind="ipo", height=520,
            payloads=[{"deal_id": r.get("deal_id") or "", "company": r["company"], "ticker": r["ticker"],
                       "stage": r["stage"], "date": f"{r['date']:%d %b %Y}" if r["date"] else "",
                       "price": r["price"], "shares": ui.big(r["shares"]), "raising": ui.big(r["raising_usd"])}
                      for r in d.to_dict("records")])
    st.caption("New listings often swing wildly in their first weeks, and many shell companies (names ending "
               "Acquisition Corp) raise money before they have a business. US listings only: there is no free "
               "feed for London IPOs. Source: Nasdaq's public IPO calendar.")


def market_view():
    """The market's calendar, the same whoever is looking: top economic releases and every sizeable US earnings
    report. What you own is only marked (★), never used to choose what is shown."""
    from datetime import datetime, timezone

    from invterm.terminal import market_calendar as mc
    from invterm.terminal import world as W

    today = date.today()
    c = st.columns([2.4, 1.4, 2])
    size = c[0].segmented_control("Company size", list(mc.SIZES), default="Large (over $10bn)", key="cal_mkt_size") \
        or "Large (over $10bn)"
    days = c[1].segmented_control("Trading days ahead", [5, 10, 15], default=10, key="cal_mkt_days") or 10
    with st.spinner("Loading the market calendar…"):
        earn = mc.earnings_calendar(int(days), today)
        rel = W.calendar_view(W.econ_calendar(), None, 3, datetime.now(timezone.utc))
    shown = mc.biggest(earn, mc.SIZES[size])
    held = set(st.session_state.get("_held") or [])
    k = st.columns(4)
    todays = shown[shown["date"] == today] if len(shown) else shown
    k[0].metric("Reporting today", len(todays), f"{len(earn[earn['date'] == today]) if len(earn) else 0} of any size",
                delta_color="off", delta_arrow="off")
    k[1].metric(f"Next {int(days)} trading days", len(shown), f"{len(earn)} of any size", delta_color="off",
                delta_arrow="off")
    top = shown.sort_values("market_cap", ascending=False).head(1).to_dict("records") if len(shown) else []
    ui.tile("Biggest report coming", f"{top[0]['ticker']} · {top[0]['date']:%a %d %b}" if top else "—",
            f"{top[0]['company']}, {top[0]['session']}" if top else None, delta_color="off", delta_arrow="off",
            key="cal_mkt_big", container=k[2], open=("security", top[0]["ticker"], "Key dates") if top else None)
    nxt = rel[rel["due"] == "to come"].head(1).to_dict("records") if len(rel) else []
    ui.tile("Next big release", f"{nxt[0]['area']} · {nxt[0]['day']} {nxt[0]['time']}" if nxt else "—",
            nxt[0]["event"] if nxt else "none left this week", delta_color="off", delta_arrow="off",
            key="cal_mkt_rel", container=k[3], goto="eco")

    ui.panel_head(f"EARNINGS REPORTS · US-listed companies · {size.lower()}", right="click a row for the company")
    if not len(shown):
        st.info("No earnings reports for this selection" + ("." if len(earn) else
                ": neither Yahoo's nor Nasdaq's earnings calendar answered. Try again in a few minutes."))
    else:
        out = pd.DataFrame({
            "Date": shown["date"].map(lambda d: f"{d:%a %d %b}"), "Time": shown["session"],
            "Ticker": shown["ticker"], "Company": shown["company"], "Size $": shown["market_cap"].map(ui.big),
            "EPS forecast": shown["eps_forecast"], "A year ago": shown["eps_last_year"],
            "Quarter": shown["quarter"], "Analysts": shown["analysts"],
            "Yours": shown["ticker"].map(lambda t: "★" if t in held else "")})
        ui.grid(out, key=f"cal_mkt_earn_{size}_{days}", kind="security", ticker_col="Ticker", height=520,
                column_config={"Company": st.column_config.TextColumn(width="medium"),
                               "EPS forecast": st.column_config.NumberColumn(format="%.2f"),
                               "A year ago": st.column_config.NumberColumn(format="%.2f"),
                               "Yours": st.column_config.TextColumn(width=50, help="★ you own it")})
    ui.panel_head("ECONOMIC RELEASES THIS WEEK · top importance · UK time", right="every release on ECO")
    if not len(rel):
        st.caption("No release calendar right now: the Forex Factory feed did not answer.")
    else:
        out = rel.drop(columns=["when", "ccy", "importance"]).rename(columns={
            "day": "Day", "time": "Time", "area": "Economy", "event": "Release", "forecast": "Forecast",
            "previous": "Last time", "due": "Status"})
        ui.grid(out, key="cal_mkt_rel_tbl", kind="release", height=330,
                payloads=[{"event": r["event"], "area": r["area"], "ccy": r.get("ccy") or "",
                           "importance": r["importance"], "forecast": r["forecast"], "previous": r["previous"],
                           "when": r["when"].isoformat()} for r in rel.to_dict("records")],
                column_config={"Release": st.column_config.TextColumn(width="large")})
    st.caption("Nothing on this view is chosen by what you own: it is every company above the size picked, biggest "
               "first within each day. Earnings cover companies listed in the US (including foreign companies "
               "with a US listing); there is no free market-wide feed for London or Europe, so open a company "
               "there for its own Key dates. Dates and forecasts can change. Sources: Yahoo and Nasdaq earnings "
               "calendars, Forex Factory.")


def render():
    from invterm.portfolio.valuation import value_portfolio
    from invterm.research import calendar as cal

    setup_page("Calendar")
    from invterm.app.views import switch

    view = switch("calendar", ["Market", "My dates", "IPOs"])
    if view == "Market":
        market_view()
        return
    if view == "IPOs":
        ipo_view()
        return
    st.caption("Earnings reports and dividends for what you own, and the cash each dividend should bring. "
               "Dates are from Yahoo (free); dashed entries are estimates from the past pattern, not announcements.")
    c = st.columns([1.2, 1.2, 3])
    watch = c[0].toggle("Include watchlists", key="cal_watch", help="Also show dates for names you are watching.")
    months = c[1].segmented_control("Months shown", [2, 3, 6], default=3, key="cal_months") or 3
    today = date.today()
    with st.spinner("Loading dates…"), data() as (s, ds):
        v = value_portfolio(s, ds)
        events, income, notes = cal.build_calendar(s, ds, v, include_watchlists=bool(watch), today=today)
    base = v.base_currency

    # --- headline numbers
    k = st.columns(4)
    e = _next(events, ("earnings",), today)
    ui.tile("Next earnings", f"{e.ticker} · {e.date:%d %b}" if e else "—",
            (_when(e.date, today) + ("" if e.confirmed else " (date not confirmed)")) if e else None,
            delta_color="off", delta_arrow="off", key="cal_earn", container=k[0],
            open=("security", e.ticker, "Key dates") if e else None)
    paid = next((x for x in events if x.kind == "dividend paid" and x.date >= today and x.held and x.cash_base), None)
    ui.tile("Next dividend cash", f"{money(paid.cash_base, base)} · {paid.date:%d %b}" if paid else "—",
            f"{paid.ticker}, {_when(paid.date, today)}, before tax" if paid else "none announced",
            delta_color="off", delta_arrow="off", key="cal_div", container=k[1],
            open=("security", paid.ticker, "Dividends") if paid else None)
    year_cash = float(income["after US tax"].sum()) if len(income) and income["after US tax"].notna().any() else 0.0
    k[2].metric("Dividend cash per year", money(year_cash, base), "after US tax, at today's rate and holdings",
                delta_color="off", delta_arrow="off")
    isa = next((x for x in events if x.title == "ISA tax year ends"), None)
    ui.tile("ISA year ends", f"{isa.date:%d %b %Y}" if isa else "—", _when(isa.date, today) if isa else None,
            delta_color="off", delta_arrow="off", key="cal_isa", container=k[3], goto="tax")

    # --- month grids
    st.markdown(GRID_CSS, unsafe_allow_html=True)
    legend = "".join(f'<span><i style="background:{col}"></i>{esc(KIND_LABEL[kind])}</span>'
                     for kind, col in KIND_COLOUR.items())
    st.markdown(f'<div class="cal-legend">{legend}<span><i style="border:1px dashed {MUTED}"></i>Estimate</span></div>',
                unsafe_allow_html=True)
    first = today.replace(day=1)
    starts = []
    for _ in range(int(months)):
        starts.append(first)
        first = (first + timedelta(days=32)).replace(day=1)
    cols = st.columns(min(len(starts), 3))
    for i, start in enumerate(starts):
        with cols[i % len(cols)]:
            st.markdown(f"**{start:%B %Y}**")
            st.markdown(month_html(events, start.year, start.month, today), unsafe_allow_html=True)

    # --- list
    st.subheader("Coming up")
    df = cal.events_frame([x for x in events if x.date >= today - timedelta(days=7)], today)
    if not len(df):
        st.caption("Nothing on the calendar yet.")
    else:
        out = pd.DataFrame({
            "date": df["date"].map(lambda d: f"{d:%a %d %b %Y}"), "in days": df["in_days"],
            "ticker": df["ticker"].fillna("—"), "event": df["kind"].map(KIND_LABEL),
            "your cash": df["cash_base"].map(lambda x: money(x, base) if x == x and x is not None else ""),
            "status": df["confirmed"].map(lambda ok: "announced" if ok else "estimate"),
            "yours": df["held"].map(lambda h: "★" if h else "watching"),
            "detail": df["detail"]})
        ui.grid(out, key="cal_list", kind="security", ticker_col="ticker", height=min(420, 38 + 35 * len(out)),
                column_config={"detail": st.column_config.TextColumn("Detail", width="large")})

    # --- income
    st.subheader("Dividend income from what you own")
    if len(income):
        inc = income.rename(columns={"per share (year)": "per share a year", "cash per year": f"cash a year ({base})",
                                     "after US tax": f"after US tax ({base})"})
        inc["next ex-dividend"] = inc["next ex-dividend"].map(lambda d: f"{d:%d %b %Y}" if d else "—")
        for col, dp in (("per share a year", 2), (f"cash a year ({base})", 2), (f"after US tax ({base})", 2),
                        ("yield %", 2)):
            inc[col] = inc[col].map(lambda x, dp=dp: f"{x:,.{dp}f}" if x is not None and x == x else "—")
        ui.grid(inc, key="cal_income", kind="security", ticker_col="ticker",
                column_config={"name": st.column_config.TextColumn("Name", width="medium"),
                               "your shares": st.column_config.NumberColumn("Your shares", format="%.4f")})
        st.caption("Accumulating funds keep their dividends and reinvest them, so no cash arrives and the fund's "
                   "price carries the income instead.")
    for n in notes:
        st.caption(n)

    # --- your own events
    with st.expander("Add your own date (a product launch, a results call, a reminder)"):
        with st.form("cal_add", clear_on_submit=True):
            a = st.columns([1, 1, 3])
            when = a[0].date_input("Date", value=today + timedelta(days=7))
            tick = a[1].text_input("Ticker (optional)")
            what = a[2].text_input("What happens")
            if st.form_submit_button("Add") and what.strip():
                from invterm.research.news import add_manual_catalyst

                with db() as s:
                    add_manual_catalyst(s, tick.strip() or None, "event", when, what.strip())
                st.rerun()
