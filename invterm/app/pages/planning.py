"""Planning: where this month's money goes, ISA allowance, fund costs and overlap, goals."""
from __future__ import annotations

from datetime import date

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from invterm.app import charts
from invterm.app.common import banner, data, db, money, setup_page


def render():
    setup_page("Planning")
    st.caption("Decision support only: these are suggestions to think about. Nothing is bought or sold here.")
    t1, t4, t2, t3 = st.tabs(["Monthly contribution & ISA", "What if I add £X", "Fund check (fees & overlap)",
                              "Goal projection"])
    with t1:
        _contributions()
    with t4:
        _what_if()
    with t2:
        _funds()
    with t3:
        _goals()


# --------------------------------------------------------------------------- what if
WAYS = ["The planner's suggested split", "One holding", "A ticker I don't own yet", "My own split"]


def _what_if():
    from invterm.app import ui
    from invterm.app.theme import AMBER, MUTED
    from invterm.planning import contributions as cp
    from invterm.planning import isa
    from invterm.planning import whatif as wi
    from invterm.portfolio.analysis import portfolio_limits
    from invterm.portfolio.service import known_accounts
    from invterm.portfolio.valuation import value_portfolio

    st.caption("Try an amount before you move any money: see what it does to each holding's share, the US weighting "
               "and your single-share limit. Nothing is bought or recorded.")
    with data() as (s, ds):
        v = value_portfolio(s, ds)
        accounts = known_accounts(s)
        limit = float(portfolio_limits(s).get("max_single_stock_pct", 15))
        st_isa = isa.isa_status(s)
    if not v.total_base:
        st.info("Add holdings first.")
        return
    held = list(v.holdings.groupby("ticker")["value_base"].sum().sort_values(ascending=False).index)
    a = st.columns([1, 1.4, 1.6])
    amount = a[0].number_input("Amount you would add (£)", min_value=0.0, step=50.0, value=0.0, key="wi_amount",
                               help="Nothing is assumed: enter the amount.")
    way = a[1].selectbox("Where it goes", WAYS, key="wi_way")
    isa_first = next((x for x in accounts if "ISA" in x.upper()), accounts[0])
    account = a[2].selectbox("Into which account", accounts, index=accounts.index(isa_first), key="wi_account")
    alloc: dict[str, float] = {}
    problem = None
    if way == WAYS[1]:
        pick = st.selectbox("Holding", held, key="wi_one")
        alloc = {pick: amount}
    elif way == WAYS[2]:
        new = st.text_input("Ticker", key="wi_new", placeholder="MSFT, or VWRP.L for a London listing").strip().upper()
        alloc = {new: amount} if new else {}
    elif way == WAYS[3]:
        st.caption("Pounds into each line. Add a row for a ticker you do not own yet. Anything left over counts as cash.")
        ed = st.data_editor(pd.DataFrame({"ticker": held, "add £": [0.0] * len(held)}), num_rows="dynamic",
                            hide_index=True, key="wi_split", width="stretch")
        alloc = {str(r["ticker"]).strip().upper(): float(r["add £"]) for _, r in ed.iterrows()
                 if isinstance(r["ticker"], str) and r["ticker"].strip() and r["add £"] == r["add £"] and r["add £"] > 0}
        placed = sum(alloc.values())
        st.caption(f"Allocated £{placed:,.2f} of £{amount:,.2f}.")
    if amount <= 0:
        st.caption("Enter an amount to see the effect.")
        return
    with data() as (s, ds):
        if way == WAYS[0]:
            try:
                plan = cp.plan_contribution(s, v, amount, account)
                alloc = {r["ticker"]: float(r["buy_gbp"]) for _, r in plan.lines.iterrows() if r["buy_gbp"] > 0}
                for n in plan.warnings:
                    banner(n, "stale")
            except ValueError as exc:
                problem = str(exc)
        if problem is None and not alloc and way != WAYS[3]:
            problem = "Choose where the money goes."
        w = None
        if problem is None:
            try:
                with st.spinner("Working it out…"):
                    w = wi.what_if(v, alloc, amount, ds, stock_limit=limit)
            except ValueError as exc:
                problem = str(exc)
    if problem:
        st.warning(problem)
        return
    for msg in w.warnings:
        banner(msg, "stale")
    k = st.columns(4)
    k[0].metric("Portfolio", money(w.total_after, w.base), f"+{money(w.amount, w.base)}", delta_color="off",
                delta_arrow="off")
    k[1].metric("US weighting", f"{w.us_after:.1f}%", f"{w.us_after - w.us_before:+.1f} pp (now {w.us_before:.1f}%)",
                delta_color="off", delta_arrow="off")
    if w.top_after:
        was = w.top_before[1] if w.top_before and w.top_before[0] == w.top_after[0] else 0.0
        k[2].metric(f"Largest single share · {w.top_after[0]}", f"{w.top_after[1]:.1f}%",
                    f"{w.top_after[1] - was:+.1f} pp · your limit {limit:.0f}%", delta_color="off", delta_arrow="off")
    else:
        k[2].metric("Largest single share", "none", "funds only", delta_color="off", delta_arrow="off")
    cash_pct = w.cash_after / w.total_after * 100
    k[3].metric("Cash", f"{cash_pct:.1f}%", money(w.cash_after, w.base), delta_color="off", delta_arrow="off")
    for line in wi.summary(w)[1:]:
        st.markdown("- " + line)

    c = st.columns([2, 1])
    with c[0]:
        st.markdown("**Each holding's share, before and after**")
        h = w.holdings.rename(columns={"ticker": "Ticker", "name": "Name", "before": "Now £", "added": "Added £",
                                       "after": "After £", "before %": "Now %", "after %": "After %",
                                       "change (pp)": "Change (pp)"})
        ui.table(h, pct=["Now %", "After %"], signed=["Change (pp)"], dp={"Change (pp)": 1},
                 column_config={"Name": st.column_config.TextColumn(width="small")})
    with c[1]:
        fig = go.Figure()
        hh = w.holdings[w.holdings["after %"] > 0.05].iloc[::-1]
        fig.add_bar(y=hh["ticker"], x=hh["before %"], name="Now", orientation="h", marker_color=MUTED)
        fig.add_bar(y=hh["ticker"], x=hh["after %"], name="After", orientation="h", marker_color=AMBER)
        if any(x in hh["ticker"].tolist() for x in [t for t, _ in [w.top_after] if t] if w.top_after):
            fig.add_vline(x=limit, line_dash="dot", line_color="#FF5C5C", annotation_text=f"single-share limit {limit:.0f}%",
                          annotation_font_size=10)
        charts._layout(fig, height=300)
        fig.update_layout(barmode="group", xaxis_ticksuffix="%", margin=dict(t=30))
        st.plotly_chart(fig, width="stretch", key="wi_bars")
    c = st.columns(2)
    with c[0]:
        st.markdown("**Regions (looking inside the funds)**")
        ui.table(w.regions.rename(columns={"region": "Region", "before %": "Now %", "after %": "After %",
                                           "change (pp)": "Change (pp)"}),
                 pct=["Now %", "After %"], signed=["Change (pp)"], dp={"Change (pp)": 1})
    with c[1]:
        st.markdown("**Sectors (looking inside the funds)**")
        ui.table(w.sectors.head(8).rename(columns={"sector": "Sector", "before %": "Now %", "after %": "After %",
                                                   "change (pp)": "Change (pp)"}),
                 pct=["Now %", "After %"], signed=["Change (pp)"], dp={"Change (pp)": 1})
    if "ISA" in account.upper():
        left = st_isa.remaining - amount
        st.caption(f"ISA allowance left this tax year after paying in £{amount:,.2f}: "
                   + (money(left, "GBP") if left >= 0 else f"none. This is £{-left:,.2f} more than you have left."))
    for n in w.notes:
        st.caption("• " + n)
    st.caption("Fund look-through uses approximate index weights (S&P 500 100% US, FTSE All-World about 62% US). "
               "Cash counts toward the total, so adding money without investing it lowers every share.")


# --------------------------------------------------------------------------- ISA allowance
def isa_figure(st_isa, plan, height: int = 300):
    """Paid in so far (amber), the planned payments on top (blue) and the allowance as a line."""
    from invterm.app.theme import AMBER, INFO, MUTED

    done, run = [], 0.0
    for e in st_isa.entries:
        run = max(run + e["amount"], 0.0)
        done.append((e["date"], run))
    fig = go.Figure()
    if done:
        xs = [st_isa.start] + [d for d, _ in done] + [date.today()]
        ys = [0.0] + [v for _, v in done] + [done[-1][1]]
        fig.add_trace(go.Scatter(x=xs, y=ys, name="Paid in so far", mode="lines", line=dict(color=AMBER, width=2.4,
                                 shape="hv"), hovertemplate="%{x|%d %b %Y}: £%{y:,.2f}<extra></extra>"))
    if plan.schedule:
        xs = [date.today()] + [r["date"] for r in plan.schedule] + [st_isa.end]
        ys = [st_isa.subscribed] + [r["paid in so far £"] for r in plan.schedule] + [plan.projected]
        fig.add_trace(go.Scatter(x=xs, y=ys, name="Your plan", mode="lines+markers", line=dict(color=INFO, width=2,
                                 shape="hv", dash="dot"), hovertemplate="%{x|%d %b %Y}: £%{y:,.2f}<extra></extra>"))
    top = max(plan.projected, st_isa.subscribed)
    whole = top > st_isa.allowance * 0.45   # only draw the limit when the plan gets near it, or the lines go flat
    if whole:
        fig.add_hline(y=st_isa.allowance, line=dict(color=MUTED, width=1, dash="dash"),
                      annotation_text=f"Allowance £{st_isa.allowance:,.0f}", annotation_font_color=MUTED)
    fig.add_vline(x=st_isa.end, line=dict(color=MUTED, width=1, dash="dash"))
    charts._layout(fig, height)
    fig.update_yaxes(tickprefix="£", tickformat=",.0f", range=[0, (st_isa.allowance if whole else max(top, 1)) * 1.12])
    fig.update_xaxes(range=[st_isa.start, st_isa.end + pd.Timedelta(days=4)])
    return fig


def _isa_tracker(st_isa):
    from invterm.db.session import set_setting
    from invterm.planning import isa

    with db() as s:
        monthly, day = isa.plan_settings(s)
    plan = isa.build_plan(st_isa, monthly, day=day)
    st.subheader(f"ISA allowance {st_isa.tax_year}")
    c = st.columns(4)
    c[0].metric("Allowance", money(st_isa.allowance, "GBP", 0))
    c[1].metric("Used this tax year", money(st_isa.subscribed, "GBP"),
                f"{money(st_isa.paid_in, 'GBP')} in, {money(st_isa.taken_out, 'GBP')} out" if st_isa.taken_out else None,
                delta_color="off", delta_arrow="off")
    c[2].metric("Left to use", money(st_isa.remaining, "GBP"))
    c[3].metric(f"Days to {st_isa.end:%-d %B}", f"{st_isa.days_left}",
                f"{len(plan.dates)} monthly payment{'s' if len(plan.dates) != 1 else ''} left", delta_color="off",
                delta_arrow="off")
    st.progress(min(st_isa.used_pct / 100, 1.0), text=f"{st_isa.used_pct:.1f}% used")
    note = f"Worked out from {st_isa.source}."
    if st_isa.taken_out:
        note += (" Revolut's ISA is flexible: money you take out gives that much allowance back, as long as it is "
                 "within the same tax year, so it is taken off what you have used.")
    if st_isa.covered:
        note += (f" The {money(sum(e['amount'] for e in st_isa.covered), 'GBP')} you typed in earlier is covered by "
                 "the statement, so it is not counted twice.")
    st.caption(note)

    st.markdown(f"**Monthly plan to {st_isa.end:%-d %B %Y}**")
    refs = []
    if plan.to_fill:
        refs.append(f"Using the whole allowance would take {money(plan.to_fill, 'GBP')} a month for the "
                    f"{len(plan.dates)} payments left.")
    if plan.pace:
        at_pace = isa.build_plan(st_isa, plan.pace, day=day)
        refs.append(f"You have averaged about {money(plan.pace, 'GBP', 0)} a month so far; carrying on like that "
                    f"reaches {money(at_pace.projected, 'GBP', 0)} by the deadline.")
    if refs:
        st.caption(" ".join(refs) + " Unused allowance cannot be carried into next year, but there is no need to "
                   "fill it: this is arithmetic, not advice on how much to invest.")
    with st.form("isa_plan"):
        a = st.columns([1.2, 1, 1, 1.6])
        amt = a[0].number_input("What you plan to pay in each month (£)", min_value=0.0, step=50.0,
                                value=float(monthly or 0.0), help="Your own figure. Nothing is assumed, paid or bought.")
        pay_day = a[1].number_input("On which day of the month", min_value=1, max_value=28, value=int(day), step=1)
        a[2].markdown("<div style='height:1.75rem'></div>", unsafe_allow_html=True)
        if a[2].form_submit_button("Save plan", type="primary"):
            with db() as s:
                set_setting(s, "isa_monthly_plan", float(amt) or None)
                set_setting(s, "isa_pay_day", int(pay_day))
            st.rerun()
    if plan.schedule:
        left, right = st.columns([1.3, 1])
        with left:
            st.plotly_chart(isa_figure(st_isa, plan), width="stretch", key="isa_chart",
                            config={"displayModeBar": False})
        with right:
            st.dataframe(pd.DataFrame(plan.schedule), hide_index=True, width="stretch", column_config={
                "date": st.column_config.DateColumn("Pay day", format="D MMM YYYY"),
                "pay in £": st.column_config.NumberColumn(format="£%.2f"),
                "paid in so far £": st.column_config.NumberColumn("Used after £", format="£%.2f"),
                "allowance left £": st.column_config.NumberColumn(format="£%.2f")})
        end = (f"On this plan you will have used {money(plan.projected, 'GBP')} by {st_isa.end:%-d %B}"
               + (", the whole allowance." if plan.fills else f", leaving {money(plan.unused, 'GBP')} unused."))
        st.caption(end + " You get one reminder on your pay day each month, unless you have already paid in that "
                   "month. Add a new Revolut statement under Holdings & Import, Buy history, to keep the figures current.")
    else:
        st.caption("Enter a monthly figure to see the schedule and get a reminder on your pay day.")
    with st.expander("What you have paid in and taken out" + (f" ({len(st_isa.entries)} this year)"
                                                             if st_isa.entries else "")):
        if st_isa.entries:
            show = pd.DataFrame(st_isa.entries).drop(columns=["id"])
            st.dataframe(show, hide_index=True, width="stretch", column_config={
                "date": st.column_config.DateColumn(format="D MMM YYYY"),
                "amount": st.column_config.NumberColumn("amount £", format="%.2f")})
        st.caption("Record a payment here only if it is not on a statement you have added. Only new money paid in "
                   "counts toward the allowance (not growth, not switches inside the ISA).")
        with st.form("isa_sub", clear_on_submit=True):
            a = st.columns([1, 1, 2])
            amt = a[0].number_input("Amount (£)", min_value=0.0, step=50.0)
            when = a[1].date_input("Date", value=date.today())
            note = a[2].text_input("Note")
            if st.form_submit_button("Add") and amt > 0:
                with db() as s:
                    isa.record_subscription(s, amt, when, note=note or None)
                st.rerun()


# --------------------------------------------------------------------------- contributions
def _contributions():
    from invterm.planning import contributions as cp
    from invterm.planning import isa
    from invterm.portfolio.service import known_accounts
    from invterm.portfolio.valuation import value_portfolio

    with data() as (s, ds):
        v = value_portfolio(s, ds)
        st_isa = isa.isa_status(s)
        targets, user_set = cp.get_targets(s, v)
        accounts = known_accounts(s)
    _isa_tracker(st_isa)

    st.subheader("Split this month's money")
    if not targets:
        banner("Add holdings first, or set target weights below.", "info")
    with st.form("plan"):
        a = st.columns([1, 2])
        amount = a[0].number_input("Amount you are adding (£)", min_value=0.0, step=50.0, value=0.0,
                                   help="Nothing is assumed: enter the amount.")
        isa_first = next((x for x in accounts if "ISA" in x.upper()), accounts[0])
        account = a[1].selectbox("Into which account", accounts, index=accounts.index(isa_first))
        go_ = st.form_submit_button("Suggest a split", type="primary")
    if go_ and amount > 0 and targets:
        with data() as (s, ds):
            try:
                plan = cp.plan_contribution(s, v, amount, account, targets)
            except ValueError as exc:
                st.error(str(exc))
                plan = None
        if plan is not None:
            for w in plan.warnings:
                banner(w, "stale")
            show = plan.lines.rename(columns={"target_pct": "target %", "current_gbp": "now £", "buy_gbp": "buy £",
                                              "after_gbp": "after £", "after_pct": "after % of holdings",
                                              "after_pct_whole": "after % incl. cash"}).drop(columns=["fund"])
            st.dataframe(show, hide_index=True, width="stretch")
            if plan.isa_remaining_after is not None:
                st.caption(f"ISA allowance left after this: {money(max(plan.isa_remaining_after, 0), 'GBP')}.")
            for n in plan.notes:
                st.caption("• " + n)
            st.caption("Method: new money goes to whatever is furthest below its target, so you rebalance without "
                       "selling. Record the purchases by importing your next statement.")

    st.markdown("**Target weights**" + ("" if user_set else " (suggested from today's mix, not saved yet)"))
    if not user_set and targets:
        st.caption("Suggested from your current weights, with the duplicate S&P 500 fund folded into the cheaper one. "
                   "Edit and save to make them yours.")
    tdf = pd.DataFrame([{"ticker": k, "target %": round(v_, 1)} for k, v_ in targets.items()])
    if tdf.empty:
        tdf = pd.DataFrame({"ticker": pd.Series(dtype=str), "target %": pd.Series(dtype=float)})
    ed = st.data_editor(tdf, num_rows="dynamic", hide_index=True, key="targets_ed", width="stretch")
    tot = float(ed["target %"].fillna(0).sum()) if len(ed) else 0.0
    st.caption(f"Total {tot:.1f}% (must be 100%).")
    if st.button("Save targets"):
        try:
            with db() as s:
                cp.save_targets(s, {str(r["ticker"]).upper(): r["target %"] for _, r in ed.iterrows() if r["ticker"]})
            st.success("Saved.")
        except ValueError as exc:
            st.error(str(exc))


# --------------------------------------------------------------------------- funds
def _funds():
    from invterm.db.session import get_setting, set_setting
    from invterm.planning.funds import fund_check
    from invterm.portfolio.valuation import value_portfolio

    with data() as (s, ds):
        v = value_portfolio(s, ds)
        fc = fund_check(s, v)
    if fc.funds.empty:
        st.info("No funds held.")
        return
    c = st.columns(3)
    c[0].metric("Funds held", f"{len(fc.funds)}")
    c[1].metric("Yearly fund fees", money(fc.annual_fees, "GBP") if fc.annual_fees is not None else "—",
                help="Value × ongoing charge (OCF). Charged inside the fund price, not as a separate bill.")
    c[2].metric("Duplicate index exposure", f"{len(fc.duplicates)}")
    st.dataframe(fc.funds.rename(columns={"ocf_pct": "OCF %", "ocf_source": "fee source", "value_gbp": "value £",
                                          "annual_fee_gbp": "fee £/yr", "us_pct": "US %"}),
                 hide_index=True, width="stretch")
    for d in fc.duplicates:
        banner(f"{' and '.join(d['tickers'])} both track the {d['index']} ({money(d['combined_gbp'], 'GBP')} together). "
               f"{d['cheapest']} is the cheapest at {d['cheapest_ocf']}% a year. Holding both adds no diversification. "
               f"Simplest step: send new money only to {d['cheapest']}. Consolidating now would move "
               f"{money(d['value_to_move_gbp'], 'GBP')}, save about {money(d['annual_saving_gbp'], 'GBP')} a year, and cost "
               f"about {money(d['switch_cost_gbp'], 'GBP')} once in spreads (no tax inside an ISA).", "stale")
    for o in fc.overlaps:
        st.caption(f"• {o['a']} ({o['index_a']}) and {o['b']} ({o['index_b']}) overlap by about {o['overlap_pct']:.0f}% "
                   "by region (approximate look-through).")
    if fc.options:
        st.markdown("**Simpler cores to compare**")
        st.dataframe(pd.DataFrame(fc.options).rename(columns={"annual_fee_gbp": "fees £/yr", "us_pct": "US %",
                                                              "switch_cost_gbp": "one-off cost £"}),
                     hide_index=True, width="stretch")
        st.caption("Fees are only one part: tracking difference (how closely a fund follows its index) isn't "
                   "available from free data, so check each fund's factsheet before switching.")
    for n in fc.notes:
        st.caption("• " + n)
    with st.expander("Your fund details (override fees or the tracked index)"):
        with db() as s:
            over = get_setting(s, "fund_overrides", {}) or {}
        with st.form("fund_over"):
            a = st.columns(3)
            tk = a[0].selectbox("Fund", list(fc.funds["ticker"]))
            ocf = a[1].number_input("OCF % a year", min_value=0.0, max_value=3.0, step=0.01, format="%.2f")
            idx = a[2].text_input("Index tracked (optional)")
            if st.form_submit_button("Save"):
                with db() as s:
                    over[tk] = {"ocf_pct": ocf, **({"index": idx} if idx else {})}
                    set_setting(s, "fund_overrides", over)
                st.rerun()


# --------------------------------------------------------------------------- goals
def _goals():
    from invterm.db.session import get_setting, set_setting
    from invterm.planning import goals as g
    from invterm.portfolio.valuation import value_portfolio

    with data() as (s, ds):
        v = value_portfolio(s, ds)
        saved = get_setting(s, "goal", {}) or {}
    st.caption("A range of possible outcomes from random market paths. The middle line is not a forecast.")
    with st.form("goal"):
        a = st.columns(4)
        target = a[0].number_input("Target (£, today's money)", min_value=0.0, step=1000.0,
                                   value=float(saved.get("target", 0.0)))
        when = a[1].date_input("By", value=date.fromisoformat(saved["date"]) if saved.get("date")
                               else date(date.today().year + 10, date.today().month, 1))
        monthly = a[2].number_input("Monthly contribution (£)", min_value=0.0, step=25.0,
                                    value=float(saved.get("monthly", 0.0)))
        start = a[3].number_input("Starting value (£)", min_value=0.0, step=100.0, value=float(round(v.total_base, 2)),
                                  help="Today's portfolio including cash. Change it to model a different start.")
        b = st.columns(3)
        method = b[0].radio("Returns", ["assumptions", "history"], horizontal=True,
                            format_func={"assumptions": "My assumptions", "history": "Past index returns"}.get)
        ret = b[1].number_input("Return after inflation, % a year", value=float(saved.get("ret", g.DEFAULT_REAL_RETURN)),
                                step=0.5, help="An assumption you control, not a forecast.")
        vol = b[2].number_input("Volatility, % a year", value=float(saved.get("vol", g.DEFAULT_VOLATILITY)), step=1.0)
        proxy = st.text_input("Index fund for 'past returns'", value=saved.get("proxy", "VT"),
                              help="VT = Vanguard Total World (US-listed, history from 2008).")
        go_ = st.form_submit_button("Project", type="primary")
    if not go_:
        return
    if when <= date.today():
        st.error("Pick a date in the future.")
        return
    with db() as s:
        set_setting(s, "goal", {"target": target, "date": when.isoformat(), "monthly": monthly, "ret": ret,
                                "vol": vol, "proxy": proxy})
    mr, src = None, None
    if method == "history":
        with data() as (s, ds):
            mr, src = g.proxy_monthly_returns(ds, proxy.strip().upper())
    pj = g.project(start, monthly, target or None, when, method=method, annual_return=ret, annual_vol=vol,
                   monthly_returns=mr)
    for n in pj.notes:
        banner(n, "stale")
    c = st.columns(4)
    c[0].metric("Chance of reaching target", f"{pj.prob_reach * 100:.0f}%" if pj.prob_reach is not None else "—")
    c[1].metric("Middle outcome", money(pj.final["p50"], "GBP", 0))
    c[2].metric("Bad case (1 in 10)", money(pj.final["p10"], "GBP", 0))
    c[3].metric("You pay in", money(pj.final["contributed"], "GBP", 0))
    fig = go.Figure()
    p = pj.percentiles
    fig.add_trace(go.Scatter(x=p.index, y=p["p90"], line=dict(width=0), showlegend=False, hoverinfo="skip"))
    fig.add_trace(go.Scatter(x=p.index, y=p["p10"], fill="tonexty", fillcolor="rgba(76,154,255,0.15)",
                             line=dict(width=0), name="1 in 10 to 9 in 10"))
    fig.add_trace(go.Scatter(x=p.index, y=p["p75"], line=dict(width=0), showlegend=False, hoverinfo="skip"))
    fig.add_trace(go.Scatter(x=p.index, y=p["p25"], fill="tonexty", fillcolor="rgba(76,154,255,0.3)",
                             line=dict(width=0), name="middle half"))
    fig.add_trace(go.Scatter(x=p.index, y=p["p50"], line=dict(color=charts.ACCENT, width=2), name="middle"))
    fig.add_trace(go.Scatter(x=p.index, y=p["contributed"], line=dict(color=charts.MUTED, dash="dot"), name="paid in"))
    if target:
        fig.add_hline(y=target, line=dict(color=charts.UP, dash="dash"), annotation_text="target")
    st.plotly_chart(charts._layout(fig, 380, "Projected value (today's money)"), width="stretch")
    if target:
        with st.spinner("Working out the monthly amount needed…"):
            kw = dict(method=method, annual_return=ret, annual_vol=vol, monthly_returns=mr, paths=2000)
            need50 = g.required_monthly(start, target, when, 0.5, **kw)
            need75 = g.required_monthly(start, target, when, 0.75, **kw)
        st.caption(f"To reach {money(target, 'GBP', 0)} by {when:%b %Y}: about {money(need50, 'GBP', 0)}/month for an "
                   f"even chance, {money(need75, 'GBP', 0)}/month for a 3 in 4 chance."
                   if need50 is not None else "The target looks out of reach at any monthly amount up to the target itself.")
    st.caption("Assumptions: " + ", ".join(f"{k.replace('_', ' ')} {v_}" for k, v_ in pj.assumptions.items())
               + (f". Source: {src}" if src else "") + ". Tax, fees and changes in your mix are not modelled.")
