"""Statistical arbitrage: pairs that move together, and when their gap is unusually wide."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from invterm.app import ui
from invterm.app.common import data, db, setup_page
from invterm.research import pairs as P


def _age(iso: str | None) -> str:
    from invterm.app.common import age_text

    return age_text(pd.Timestamp(iso)) if iso else "never"


def _table(df: pd.DataFrame, key: str, height="auto"):
    out = pd.DataFrame({
        "pair": df["y"] + " / " + df["x"], "group": df["group"], "signal": df["signal"],
        "z-score": df["z"], "half-life (days)": df["half_life"], "cointegrated": df["strength"],
        "stable": df["stable"].map({True: "yes", False: "no"}), "hedge ratio": df["beta"],
        "correlation": df["corr"], "back-test %": df["bt_return_pct"], "trades": df["bt_trades"],
        "y": df["y"], "x": df["x"]})
    ui.grid(ui.styled(out, signed=["z-score", "back-test %"],
                      dp={"half-life (days)": 1, "hedge ratio": 2, "correlation": 2, "trades": 0}),
            key=key, kind="pair", height=height,
            column_config={"y": None, "x": None, "group": st.column_config.TextColumn(width="medium")})


def render():
    setup_page("Statistical arbitrage · pairs")
    st.caption("Finds pairs of securities that have moved together for two years (cointegrated) and flags when the gap "
               "between them is unusually wide, so it may close. Research only: a real pairs trade needs short selling, "
               "which Revolut ISAs don't allow. Here it is most useful for spotting which of two similar funds or "
               "stocks is temporarily cheap. Click any pair for charts and its back-test.")
    with db() as s:
        res = P.last_scan(s)
        grp = P.groups(s)
    c1, c2, c3 = st.columns([1.2, 2.4, 1.4])
    picked = c2.multiselect("Groups to scan", list(grp), default=list(grp), key="arb_groups_pick",
                            label_visibility="collapsed", placeholder="Groups to scan")
    if c1.button("Scan pairs now", type="primary", width="stretch", key="arb_scan"):
        bar = st.progress(0.0, "Starting…")
        with data() as (s, ds):
            res = P.scan(s, ds, picked or None, progress=lambda f, t: bar.progress(min(f, 1.0), t))
            P.alert_new_opportunities(s, res)
        bar.empty()
    c3.caption(f"Last scan {_age(res.get('scanned_at') if res else None)} · runs every evening automatically")

    df = P.scan_frame(res)
    if not len(df):
        st.info("No scan yet. Press **Scan pairs now** (takes a minute the first time while prices download).")
    else:
        opp = df[df["opportunity"]]
        good = df[df["level"].isin(["1%", "5%"]) & df["stable"]]
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Pairs tested", f"{len(df)}")
        m2.metric("Cointegrated and stable", f"{len(good)}")
        m3.metric("Gap wide now (|z| ≥ 2)", f"{len(opp)}")
        m4.metric("Watching (|z| 1.5–2)", f"{int(((good['abs_z'] >= 1.5) & (good['abs_z'] < 2)).sum())}")
        st.subheader("Opportunities now")
        if len(opp):
            _table(opp, "arb_opp")
        else:
            st.caption("No stable pair has a gap of 2 standard deviations or more today.")
        st.subheader("Reliable pairs")
        st.caption("Cointegrated at 5% or better on the full two years and on each half. Sorted by how wide the gap is.")
        if len(good):
            _table(good, "arb_good", height=min(36 * (len(good) + 1) + 4, 520))
        with st.expander(f"All {len(df)} tested pairs"):
            _table(df, "arb_all", height=520)
        if res.get("errors"):
            st.caption("Skipped: " + ", ".join(res["errors"][:12]) + ("…" if len(res["errors"]) > 12 else ""))
        with st.expander(f"Testing {len(df)} pairs finds some by chance"):
            st.markdown(f"At the 5% level, roughly 1 in 20 unrelated pairs passes by luck, so about "
                        f"{max(1, round(len(df) * 0.05))} of these could be flukes. That's why a pair must also pass on "
                        "each half of the window, and why the back-test only uses data the model didn't see.")

    st.subheader("Test your own pair")
    a, b, c = st.columns([1, 1, 1])
    y = a.text_input("First", "CSP1.L", key="arb_y").strip().upper()
    x = b.text_input("Second", "VUSA.L", key="arb_x").strip().upper()
    c.markdown("<div style='height:1.75rem'></div>", unsafe_allow_html=True)
    if c.button("Test pair", width="stretch", key="arb_test") and y and x and y != x:
        ui.request_open("pair", {"y": y, "x": x, "group": "Custom"})

    with st.expander("How it works"):
        st.markdown(
            "1. **Hedge ratio**: regress one log price on the other over two years. The leftover is the *spread*.\n"
            "2. **Cointegration** (Engle-Granger): an augmented Dickey-Fuller test on the spread, compared with "
            "MacKinnon's critical values. Passing means the spread has tended to return to its average.\n"
            "3. **Half-life**: how many trading days a gap usually takes to halve. 1 to 60 days is tradeable.\n"
            f"4. **z-score**: today's spread against its rolling average, in standard deviations. ±{P.ENTRY_Z:.0f} is a "
            f"signal; past ±{P.STOP_Z} the relationship may have broken.\n"
            "5. **Back-test**: the hedge ratio is fitted on the first two thirds, then the rules (enter at ±2, exit at "
            f"0, stop at ±{P.STOP_Z}, give up after 3 half-lives) run on the last third, with "
            f"{P.COST_PER_LEG * 100:.1f}% costs per leg each way.\n\n"
            "Only pairs in the same currency are tested. Groups can be edited in Settings (`arb_groups`).")


def pair_dialog_body(row: dict):
    """Detail window for one pair (opened by clicking a row)."""
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    y, x = row.get("y"), row.get("x")
    if not y or not x:
        st.warning("Pair not recognised.")
        return
    with data() as (s, ds):
        py, px = P.closes(ds, y), P.closes(ds, x)
    if len(py) < 120 or len(px) < 120:
        st.warning(f"Not enough price history for {y} and {x}.")
        return
    r = P.analyse_pair(py, px, y, x, row.get("group") or "Custom")
    d = P.pair_detail(py, px, y, x)
    st.markdown(f'<h3 style="margin:0">{ui.esc(y)} / {ui.esc(x)}</h3>'
                f'<div class="hint">{ui.esc(r.group)} · {r.nobs} trading days to {ui.esc(r.as_of)}</div>',
                unsafe_allow_html=True)
    st.markdown(f"**{ui.esc(r.signal)}** · {ui.esc(r.note)}", unsafe_allow_html=True)
    c1, c2 = st.columns([1, 2.2])
    with c1:
        st.markdown(ui.kv([
            ("z-score now", f"{r.z:+.2f}" if r.z is not None else "—"),
            ("Cointegrated", f"yes, at {r.level}" if r.level else "no"),
            ("Stable on both halves", "yes" if r.stable else "no"),
            ("ADF t-statistic", f"{r.tstat:.2f} (5% needs < {P.coint_critical(r.nobs)['5%']:.2f})"),
            ("Half-life", f"{r.half_life:.1f} days" if r.half_life else "not mean-reverting"),
            ("Hedge ratio", f"1 {ui.esc(y)} ≈ {r.beta:.2f} × {ui.esc(x)} (in % moves)"),
            ("Daily return correlation", f"{r.corr:.2f}"),
            ("z-score window", f"{r.z_window} days"),
            ("Back-test (out of sample)", f"{r.bt_return_pct:+.1f}% over {r.bt_trades} trades" if r.bt_trades else
             "no completed trades"),
            ("Win rate", f"{r.bt_win_rate:.0f}%" if r.bt_win_rate is not None else "—"),
        ]), unsafe_allow_html=True)
        b1, b2 = st.columns(2)
        if b1.button(f"Open {y}", width="stretch", key="pair_y"):
            ui.request_open("security", y)
            st.rerun()
        if b2.button(f"Open {x}", width="stretch", key="pair_x"):
            ui.request_open("security", x)
            st.rerun()
    with c2:
        fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.5, 0.5], vertical_spacing=0.06)
        pr = d["prices"]
        fig.add_trace(go.Scatter(x=pr.index, y=pr[y], name=y, line=dict(color=ui.AMBER, width=1.6)), 1, 1)
        fig.add_trace(go.Scatter(x=pr.index, y=pr[x], name=x, line=dict(color="#4FB3FF", width=1.6)), 1, 1)
        z = d["z"]
        fig.add_trace(go.Scatter(x=z.index, y=z.values, name="z-score", line=dict(color=ui.TEXT, width=1.3)), 2, 1)
        for lvl, colr in ((P.ENTRY_Z, ui.DOWN), (-P.ENTRY_Z, ui.UP), (0, ui.MUTED)):
            fig.add_hline(y=lvl, line=dict(color=colr, width=1, dash="dot"), row=2, col=1)
        bt = d["backtest"]
        if bt.get("test_from"):
            fig.add_vline(x=pd.Timestamp(bt["test_from"]), line=dict(color=ui.MUTED, width=1, dash="dash"))
        fig.update_layout(height=460, paper_bgcolor=ui.PANEL, plot_bgcolor=ui.PANEL, margin=dict(l=4, r=4, t=8, b=4),
                          font=dict(color=ui.TEXT, size=11), legend=dict(orientation="h"), hovermode="x unified")
        fig.update_xaxes(gridcolor=ui.GRID)
        fig.update_yaxes(gridcolor=ui.GRID, side="right")
        fig.update_yaxes(title_text="price, start = 100", row=1, col=1)
        fig.update_yaxes(title_text="gap (sd)", row=2, col=1)
        st.plotly_chart(fig, width="stretch", key="pair_chart")
        st.caption("Top: both prices rebased to 100. Bottom: the gap in standard deviations; dotted lines at ±2. "
                   "The dashed line marks where the back-test starts (data the model didn't see).")
    trades = pd.DataFrame(d["backtest"]["trades"])
    if len(trades):
        st.markdown("**Back-test trades**")
        ui._ORIG_DATAFRAME(ui.styled(trades, signed=["return %"]), hide_index=True, height=min(36 * (len(trades) + 1) + 4, 260))
    st.caption("Research only, not advice. Past co-movement can break down, especially around earnings, index changes "
               "or takeovers.")
