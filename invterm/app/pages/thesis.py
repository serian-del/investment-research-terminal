"""Thesis tracker: is the reason you own each stock still true?"""
from __future__ import annotations

from datetime import date

import pandas as pd
import streamlit as st

from invterm.app import ui
from invterm.app.common import banner, data, db, money, setup_page

ICON = {"intact": "🟢", "watch": "🟡", "weakening": "🟠", "broken": "🔴", "no data": "⚪"}


def render():
    from invterm.portfolio.service import active_holdings
    from invterm.providers.markets import is_fund
    from invterm.research import thesis as th

    setup_page("Thesis Tracker")
    st.caption("Each holding is checked against the facts that made you buy it. A thesis can weaken while the price "
               "is still fine, and the price can fall while the thesis holds. Checks are kept, never overwritten.")
    with db() as s:
        stocks = [h.ticker for h in active_holdings(s) if not is_fund(h.name)]
        theses = {h.ticker: h.thesis for h in active_holdings(s)}
    extra = st.query_params.get("ticker")
    options = stocks + ([extra] if extra and extra not in stocks else [])
    if not options:
        st.info("No single-stock holdings. Funds are covered on ISA & Planning (PLAN).")
        return
    t = st.selectbox("Holding", options, index=0)
    with db() as s:
        cfg = th.thesis_config(s, t)
        hist = th.thesis_history(s, t, 30)
        last = hist[0] if hist else None
        hist_rows = [{"checked": r.created_at, "status": r.status, "price": r.price,
                      **{p["label"][:28]: p["value"] for p in r.pillars}} for r in hist]
        last_d = None if last is None else {"status": last.status, "price": last.price, "currency": last.currency,
                                             "review_level": last.review_level, "pillars": last.pillars,
                                             "valuation": last.valuation or {}, "notes": last.notes or [],
                                             "at": last.created_at}
    if cfg.get("statement") or theses.get(t):
        st.markdown(f"> {cfg.get('statement') or theses.get(t)}")
    if st.button("Check now", type="primary"):
        with data() as (s, ds), st.spinner("Checking against the latest reported figures…"):
            r = th.check_thesis(s, ds, t)
        st.rerun()
    if last_d is None:
        st.info("Not checked yet. Press 'Check now' (the daily job also checks every single-stock holding).")
    else:
        c = st.columns(4)
        c[0].metric("Thesis", f"{ICON.get(last_d['status'], '')} {last_d['status']}")
        ui.tile("Price at check", money(last_d["price"], last_d["currency"] or ""), key="th_price", container=c[1],
                open=("security", t, "Chart"))
        lvl = last_d["review_level"]
        c[2].metric("Review level", money(lvl, last_d["currency"] or "") if lvl else "—")
        ui.tile("Distance to review level",
                f"{(last_d['price'] / lvl - 1) * 100:+.1f}%" if (lvl and last_d["price"]) else "—", key="th_dist",
                container=c[3], open=("security", t, "Chart"))
        st.caption(f"Checked {last_d['at']:%Y-%m-%d %H:%M} UTC.")
        for n in last_d["notes"]:
            banner(n, "stale")
        rows = []
        for p in last_d["pillars"]:
            unit = p.get("unit")
            val = p["value"]
            shown = ("—" if val is None else money(val, "", 0) if unit == "money" else f"{val:,.1f}"
                     + ("%" if unit == "%" else "x" if unit == "x" else ""))
            rows.append({"": {"pass": "✅", "fail": "❌"}.get(p["result"], "⚪"), "pillar": p["label"],
                         "needs": f"{p['op']} {p['threshold']:g}" + ("%" if unit == "%" else ""),
                         "latest": shown, "period": p.get("as_of") or "—", "source": p.get("source"),
                         "why it matters": p.get("why") or ""})
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        v = last_d["valuation"]
        if v:
            bits = []
            if v.get("trailing_pe"):
                bits.append(f"trailing P/E {v['trailing_pe']:.1f}")
            if v.get("forward_pe"):
                bits.append(f"forward P/E {v['forward_pe']:.1f}")
            if v.get("pe_vs_history"):
                bits.append(v["pe_vs_history"])
            if bits:
                st.markdown("**Valuation vs its own history:** " + "; ".join(bits))
            if v.get("pe_history"):
                st.dataframe(pd.DataFrame(v["pe_history"]), hide_index=True)
    if len(hist_rows) > 1:
        st.markdown("**Check history**")
        st.dataframe(pd.DataFrame(hist_rows), hide_index=True, width="stretch")

    st.divider()
    manual = [p for p in cfg["pillars"] if p["key"].startswith("manual:")]
    if manual:
        st.markdown("**Figures you enter after each earnings release**")
        st.caption("Some facts (like Alphabet's cloud revenue) aren't in free data feeds. Enter them from the "
                   "company's earnings release.")
        with st.form("manual_vals"):
            vals = {}
            for p in manual:
                a = st.columns([3, 1, 1])
                vals[p["key"]] = (a[0].number_input(p.get("label") or p["key"], value=float(p["value"] or 0.0),
                                                    step=0.5, key=f"mv_{p['key']}"),
                                  a[1].date_input("Quarter reported", value=date.fromisoformat(p["as_of"])
                                                  if p.get("as_of") else date.today(), key=f"md_{p['key']}"))
            if st.form_submit_button("Save figures"):
                with db() as s:
                    for k, (val, d) in vals.items():
                        th.set_manual_value(s, t, k, val, d)
                st.success("Saved. Press 'Check now' to re-check.")
    with st.expander("Edit this thesis"):
        st.caption("Pillars are the facts that must stay true. Metrics available automatically: "
                   + ", ".join(th.METRICS) + ". Use a key starting with 'manual:' for a figure you enter yourself.")
        df = pd.DataFrame([{"key": p["key"], "label": p.get("label", ""), "op": p["op"], "threshold": p["threshold"],
                            "why": p.get("why", "")} for p in cfg["pillars"]])
        ed = st.data_editor(df, num_rows="dynamic", hide_index=True, key=f"thesis_ed_{t}", width="stretch",
                            column_config={"op": st.column_config.SelectboxColumn("op", options=list(th.OPS))})
        a = st.columns([1, 3])
        lvl = a[0].number_input("Review level (price)", value=float(cfg.get("review_level") or 0.0), step=1.0)
        stmt = a[1].text_input("Thesis in one sentence", value=cfg.get("statement") or theses.get(t) or "")
        if st.button("Save thesis"):
            old = {p["key"]: p for p in cfg["pillars"]}
            pillars = []
            for _, r in ed.iterrows():
                if not r["key"]:
                    continue
                p = {**old.get(r["key"], {}), "key": r["key"], "op": r["op"], "threshold": float(r["threshold"]),
                     "why": r["why"] or None}
                if r.get("label"):
                    p["label"] = r["label"]
                pillars.append(p)
            try:
                with db() as s:
                    th.save_thesis_config(s, t, {"pillars": pillars, "review_level": lvl or None,
                                                 "statement": stmt or None})
                st.success("Saved.")
            except ValueError as exc:
                st.error(str(exc))
