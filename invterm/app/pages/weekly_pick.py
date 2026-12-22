"""Weekly Pick: one researched fund or share idea each Saturday that would spread the portfolio beyond the US."""
from __future__ import annotations

from datetime import date

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from invterm.app import charts, ui
from invterm.app.common import banner, data, db, esc, setup_page
from invterm.app.theme import AMBER, INFO, MUTED
from invterm.research import weekly_pick as wp


def _run():
    with st.spinner("Scoring the candidates on live prices…"):
        with data() as (s, ds):
            wp.write_pick(s, ds, send_notification=False)
    st.rerun()


def figure(p: dict, height: int = 330):
    """The last year, each line starting at 100: the pick, the S&P 500 and today's holdings."""
    fig = go.Figure()
    c = p["pick"]
    series = [("S&P 500", p["lines"].get("S&P 500"), INFO, 1.4, "dot"),
              ("Your holdings", p["lines"].get("Your holdings"), MUTED, 1.4, "dot"),
              (c["ticker"].split(".")[0], c.get("line"), AMBER, 2.4, "solid")]
    for name, pts, colour, width, dash in series:
        if not pts:
            continue
        x, y = [d for d, _ in pts], [v for _, v in pts]
        fig.add_trace(go.Scatter(x=x, y=[v / y[0] * 100 for v in y], name=name, mode="lines",
                                 line=dict(color=colour, width=width, dash=dash),
                                 hovertemplate=f"{name}: %{{y:.1f}}<extra></extra>"))
    charts._layout(fig, height)
    fig.add_hline(y=100, line=dict(color=MUTED, width=1))
    return fig


def _bullets(items: list[str]) -> str:
    return "\n".join(f"- {x}" for x in items)


def render():
    setup_page("Weekly Research Pick")
    st.caption("One idea each Saturday that would spread your portfolio beyond the US, with the numbers behind it and "
               "the case against it. Research only: nothing is bought, and this is not advice.")
    with db() as s:
        p = wp.latest(s)
    if not p:
        st.info("No pick has been worked out yet. One is written every Saturday morning, or you can do it now.")
        if st.button("Work out this week's pick now", type="primary", key="pick_first"):
            _run()
        return
    when = date.fromisoformat(p["date"])
    if not p.get("ok"):
        banner("No candidate could be priced on " + f"{when:%-d %B}. " + " ".join(p.get("notes", [])), "stale")
        if st.button("Try again now", key="pick_retry"):
            _run()
        return
    c, f, e, fs = p["pick"], p["pick"]["facts"], p["effect"], p.get("factsheet") or {}
    code = c["ticker"].split(".")[0]
    st.markdown(f'<div class="am" style="margin:.1rem 0 .5rem;font-size:1.05rem">{esc(c["name"])} ({esc(code)}) · '
                f'{esc(c["area"])} · picked {when:%A %-d %B %Y}</div>', unsafe_allow_html=True)
    k = st.columns(4)
    ui.tile("This week's idea", code, c["area"], key="pick_open", container=k[0], open=("security", c["ticker"]),
            delta_color="off", delta_arrow="off")
    rank = p.get("rank", 1)
    k[1].metric("Score", f"{c['score']:.0f} / 100", f"best of {len(p['table'])} candidates" if rank == 1 else
                f"ranked {rank} of {len(p['table'])}: see the notes below", delta_color="off", delta_arrow="off")
    six, bsix = f["returns"]["6 months"], f["bench"]["6 months"]
    k[2].metric("Six months, in pounds", wp._pp(six), f"{six - bsix:+.1f} pts vs S&P 500"
                if six is not None and bsix is not None else None)
    k[3].metric("Yearly cost", fs.get("ter") or (f"{c['ocf_pct']:.2f}%" if c.get("ocf_pct") is not None else "n/a"),
                fs.get("size"), delta_color="off", delta_arrow="off")

    left, right = st.columns(2)
    with left:
        st.markdown("**Why this one, this week**")
        st.markdown(_bullets(p["why"]))
    with right:
        st.markdown("**The case against**")
        st.markdown(_bullets(p["against"]))

    st.markdown("**What it would do to your US weighting**")
    a = st.columns([1, 1, 1, 1.2])
    amount = a[0].number_input("If you added (£)", min_value=0.0, step=50.0, value=float(round(e["amount"], 0)),
                               key="pick_amount", help=f"Starts at {e['basis']}. Nothing is assumed, bought or recorded.")
    after = wp.us_after(e["us_now"], e["total"], amount, c["us_pct"])
    a[1].metric("US weighting now", f"{e['us_now']:.1f}%", "looking inside your funds", delta_color="off",
                delta_arrow="off")
    a[2].metric("After", f"{after:.1f}%", f"{after - e['us_now']:+.1f} pts" if amount else None, delta_color="inverse")
    if e.get("top"):
        top_after = e["top"][1] * e["total"] / (e["total"] + amount) if e["total"] + amount else e["top"][1]
        a[3].metric(f"Largest single share ({e['top'][0]})", f"{top_after:.1f}%",
                    f"now {e['top'][1]:.1f}%, your limit {e['limit']:.0f}%", delta_color="off", delta_arrow="off")
    reach = [f"{t}% would take about £{x:,.0f}" for t, x in e["to_reach"].items() if x]
    if reach:
        st.caption("Getting the US share down to " + "; ".join(reach) + " of new money into this. "
                   f"ISA allowance left this tax year: £{e['isa_left']:,.0f}.")

    left, right = st.columns([1.35, 1])
    with left:
        st.markdown("**The last year, in pounds** · each line starts at 100")
        st.plotly_chart(figure(p), width="stretch", key="pick_chart", config={"displayModeBar": False})
    with right:
        st.markdown("**Returns, dividends included**")
        rows = [{"period": name, code: f["returns"][name], "S&P 500": f["bench"][name],
                 "difference (pts)": None if f["returns"][name] is None or f["bench"][name] is None
                 else f["returns"][name] - f["bench"][name]} for name, _ in wp.PERIODS]
        st.dataframe(ui.styled(pd.DataFrame(rows), signed=[code, "S&P 500", "difference (pts)"],
                               dp={code: 1, "S&P 500": 1, "difference (pts)": 1}), hide_index=True, width="stretch")
        bits = []
        if f["vol"] is not None:
            bits.append(f"Swings of about {f['vol']:.0f}% a year")
        if f["max_fall"] is not None:
            bits.append(f"worst fall from a high in the last year {abs(f['max_fall']):.0f}%")
        if f["corr"] is not None:
            bits.append(f"correlation with your holdings {f['corr']:.2f}")
        st.caption("; ".join(bits) + f". Prices to {date.fromisoformat(f['as_of']):%-d %B %Y}.")

    if c["kind"] == "fund" and fs:
        st.markdown("**The fund**")
        facts = [("Tracks", fs.get("index")), ("Holdings", fs.get("count")), ("Top ten holdings", fs.get("top10")),
                 ("Income", fs.get("policy")), ("How it tracks", fs.get("replication")),
                 ("Biggest countries", ", ".join(f"{n} {w:.0f}%" for n, w in fs.get("countries") or [])),
                 ("Biggest sectors", ", ".join(f"{n} {w:.0f}%" for n, w in fs.get("sectors") or [])),
                 ("ISIN", c.get("isin"))]
        st.markdown(ui.kv([(a_, esc(str(b_))) for a_, b_ in facts if b_]), unsafe_allow_html=True)
        if fs.get("url"):
            st.caption(f"Source: [justETF factsheet]({fs['url']})" + (f", figures as of {fs['as_of']}" if fs.get("as_of")
                                                                    else "") + ". Check the issuer's own page before acting.")

    st.markdown("**How it was chosen** · click a row to look at that candidate")
    table = pd.DataFrame([{"ticker": r["ticker"], "name": r["name"], "area": r["area"], "score": r["score"],
                           **{wp.PART_LABEL[kk]: r["parts"][kk] for kk in wp.WEIGHTS},
                           "6 months %": r["6m"], "1 year %": r["1y"]} for r in p["table"]])
    ui.grid(ui.styled(table, signed=["6 months %", "1 year %"],
                      dp={"score": 0, "6 months %": 1, "1 year %": 1, **{wp.PART_LABEL[kk]: 0 for kk in wp.WEIGHTS}}),
            key="pick_table", kind="security", ticker_col="ticker",
            column_config={"name": st.column_config.TextColumn("Candidate", width="medium")})
    st.caption("Points: " + "; ".join(f"{wp.PART_LABEL[kk]} up to {w}" for kk, w in wp.WEIGHTS.items())
               + f". The top score wins unless it was picked in the last {wp.NO_REPEAT} weeks or you sold it in the "
                 f"last {wp.SOLD_WAIT} days. The candidates are broad, low-cost London-listed funds with no US shares; "
                 "single shares from the screen join only while none of your shares is above your own limit.")
    for n in p.get("notes", []):
        st.caption("Note: " + n)

    if p.get("earlier"):
        st.markdown("**Earlier picks and how they have done since**")
        st.dataframe(ui.styled(pd.DataFrame(p["earlier"]).rename(columns={"date": "picked"}),
                               signed=["since %", "S&P 500 %"], dp={"since %": 1, "S&P 500 %": 1}),
                     hide_index=True, width="stretch")
    b = st.columns([1, 4])
    if b[0].button("Work it out again now", key="pick_again"):
        _run()
    if p.get("path"):
        b[1].caption(f"The full note is saved at {p['path']}. A new pick is written every Saturday morning and a "
                     "short alert goes to your phone.")
