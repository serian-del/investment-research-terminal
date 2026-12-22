"""Watchlists: the original call, the latest call, and what changed."""
from __future__ import annotations

import streamlit as st
from sqlalchemy import select

from invterm.app.common import banner, data, db, research_picker, setup_page
from invterm.db import models as m
from invterm.research import watchlists as wlmod

COLS = {
    "ticker": "Ticker", "price": st.column_config.NumberColumn("Price", format="%.2f"), "price_basis": "Price basis",
    "date_added": "Added", "price_when_added": st.column_config.NumberColumn("Price added", format="%.2f"),
    "since_added_%": st.column_config.NumberColumn("Since added", format="%.1f%%"),
    "original_label": "Original rec.", "original_score": st.column_config.NumberColumn("Orig. score", format="%.0f"),
    "entry_low": st.column_config.NumberColumn("Entry lo", format="%.2f"),
    "entry_high": st.column_config.NumberColumn("Entry hi", format="%.2f"),
    "target": st.column_config.NumberColumn("Target", format="%.2f"),
    "stop": st.column_config.NumberColumn("Stop", format="%.2f"),
    "latest_score": st.column_config.NumberColumn("Latest score", format="%.0f"), "latest_label": "Latest rec.",
    "near_entry": st.column_config.CheckboxColumn("Near entry"), "thesis_change": "Thesis change", "thesis": "Thesis",
}


def render():
    setup_page("Watchlists")
    with db() as s:
        lists = [(w.id, w.name, w.kind) for w in s.scalars(select(m.Watchlist).order_by(m.Watchlist.id))]
    c = st.columns([2, 1, 1])
    live = c[1].toggle("Fetch live prices", value=False, help="Otherwise the price from the last analysis is shown, "
                                                               "and labelled as such.")
    if c[2].button("Add new picks from latest scan", help="Adds names that now qualify; never removes anything."):
        from invterm.research.screener import load_screen

        with db() as s:
            df, _ = load_screen(s)
            added = wlmod.refresh_auto_watchlists(s, df)
        st.success("Added: " + (", ".join(f"{k} {v}" for k, v in added.items()) or "nothing new"))
    tabs = st.tabs([n for _, n, _ in lists] + ["+ New list"])
    for tab, (wid, name, kind) in zip(tabs, lists):
        with tab:
            with data() as (s, ds):
                wl = s.get(m.Watchlist, wid)
                prices = None
                if live and wl.items:
                    prices = {}
                    for it in wl.items:
                        q = ds.get_quote(it.ticker)
                        prices[it.ticker] = (q.price, q.stale)
                df = wlmod.watchlist_table(s, wl, prices)
            if df.empty:
                st.caption("Empty. Add tickers below, or add new picks from the latest scan.")
            else:
                if not live:
                    st.caption("Prices are from each stock's last analysis, not live.")
                st.dataframe(df[[c for c in COLS if c in df]], hide_index=True, width="stretch",
                             column_config=COLS)
                if df["near_entry"].any():
                    banner("Near entry: " + ", ".join(df.loc[df["near_entry"], "ticker"]), "info")
                research_picker(df, f"wl{wid}")
            with st.form(f"add_{wid}", clear_on_submit=True):
                a = st.columns([1, 3, 1])
                t = a[0].text_input("Ticker")
                th = a[1].text_input("Thesis / why it's here (optional)")
                if a[2].form_submit_button("Add") and t.strip():
                    with db() as s:
                        wlmod.add_item(s, s.get(m.Watchlist, wid), t, thesis=th or None)
                    st.rerun()
            if not df.empty:
                r = st.columns([3, 1])
                rid = r[0].selectbox("Remove", list(df["id"]), key=f"rm{wid}",
                                     format_func=lambda i, d=df: d.loc[d["id"] == i, "ticker"].iloc[0])
                if r[1].button("Remove", key=f"rmb{wid}"):
                    with db() as s:
                        wlmod.remove_item(s, rid)
                    st.rerun()
    with tabs[-1]:
        with st.form("newlist"):
            n = st.text_input("Name")
            k = st.selectbox("Based on", ["custom", "long_term", "swing"])
            if st.form_submit_button("Create") and n.strip():
                with db() as s:
                    if s.scalars(select(m.Watchlist).where(m.Watchlist.name == n.strip())).first():
                        st.error("A list with that name exists.")
                    else:
                        s.add(m.Watchlist(name=n.strip(), kind=k))
                st.rerun()
