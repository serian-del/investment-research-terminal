"""Settings: profile, risk limits, scoring weights, data sources, backups."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from invterm.app.common import banner, db, setup_page
from invterm.config import get_settings
from invterm.db.session import get_setting, set_setting
from invterm.defaults import DEFAULT_SETTINGS
from invterm.portfolio import service as ps


def render():
    setup_page("Settings")
    t1, t2, t3, t4, t5, t6 = st.tabs(["Risk limits", "Scoring weights", "Data sources", "Backups",
                                      "Automation, alerts & reports", "Notifications"])
    with t6:
        _notifications()
    with t5:
        _automation()
    with t1:
        _risk()
    with t2:
        _weights()
    with t3:
        _sources()
    with t4:
        _backups()


RISK_LABELS = {
    "max_risk_per_trade_pct": ("Max risk per trade (%)", "Planned loss if the stop is hit, as a share of the portfolio."),
    "max_single_stock_pct": ("Max single stock (%)", "Individual companies only; index funds are not counted."),
    "max_sector_pct": ("Max sector (%)", "Counts what your index funds hold as well as your shares."),
    "max_country_pct": ("Max single market (%)", "For example US shares, counting what your index funds hold."),
    "max_speculative_pct": ("Max speculative holdings (%)", None),
    "max_cash_deploy_per_idea_pct": ("Max cash used per idea (%)", "Share of available cash one new idea may use."),
    "min_cash_pct": ("Minimum cash (%)", "A warning shows when cash falls below this."),
    "leverage_allowed": ("Leverage allowed (0 = none)", None),
    "min_avg_daily_value_gbp": ("Min daily traded value (£)", "Screener filter: less liquid shares are left out."),
    "min_price": ("Min share price", "Screener filter, in the share's own currency."),
    "min_market_cap_gbp": ("Min market cap (£)", "Screener filter."),
}


def _risk():
    with db() as s:
        limits = dict(get_setting(s, "risk_limits"))
    st.caption("Starting guardrails, not universal rules. Aggressive appetite does not override position sizing.")
    with st.form("risk"):
        new = {}
        cols = st.columns(3)
        for i, (k, v) in enumerate(limits.items()):
            label, hint = RISK_LABELS.get(k, (k.replace("_", " ").capitalize(), None))
            whole = k in ("min_avg_daily_value_gbp", "min_market_cap_gbp")
            new[k] = cols[i % 3].number_input(label, value=float(v), min_value=0.0,
                                              format="%.0f" if whole else "%.2f", help=hint)
        if st.form_submit_button("Save risk limits"):
            if new.get("leverage_allowed", 0) > 0:
                st.warning("Leverage enabled. Sizing will still cap risk per trade.")
            with db() as s:
                set_setting(s, "risk_limits", new)
            st.success("Saved.")
    if st.button("Reset risk limits to defaults"):
        with db() as s:
            set_setting(s, "risk_limits", DEFAULT_SETTINGS["risk_limits"])
        st.rerun()


def _weights():
    for key, title in (("long_term_weights", "Long-term score"), ("swing_weights", "Swing score")):
        with db() as s:
            w = dict(get_setting(s, key))
        st.markdown(f"**{title}** (points; rescaled to 100 if they don't sum to 100)")
        with st.form(key):
            cols = st.columns(4)
            new = {k: cols[i % 4].number_input(k.replace("_", " ").capitalize(), value=float(v), min_value=0.0, step=1.0)
                   for i, (k, v) in enumerate(w.items())}
            st.caption(f"Total: {sum(new.values()):.0f}")
            if st.form_submit_button(f"Save {title.lower()} weights"):
                with db() as s:
                    set_setting(s, key, new)
                st.success("Saved. New scores use these weights; past scores keep the weights they were made with.")


def _sources():
    s = get_settings()
    red = s.redacted()
    st.table({"Setting": list(red.keys()), "Value": list(red.values())})
    banner("Keys are read from the .env file or environment variables only and are never shown here or in "
           "reports. Free sources work without keys. Paid sources are off until you choose to subscribe.")
    st.markdown("""
| Source | Use | Reliability |
|---|---|---|
| Yahoo Finance (yfinance) | Prices, fundamentals, news, calendar | Unofficial, free |
| Stooq | Fallback daily prices | Unofficial, free |
| SEC EDGAR | US financial statements, filings, Form 4 | Official |
| ECB via Frankfurter | FX rates (daily reference) | Official |
| Finnhub (optional key) | News, earnings calendar, insiders | Vendor free tier |
| FRED, Bank of England, ONS | Rates, inflation, jobs, yield curves | Official |
""")
    from invterm.providers.extra_sources import sources_status

    st.markdown("**Extra sources** (all free; the ones needing a key are optional)")
    st.dataframe(sources_status(), hide_index=True)
    st.caption("To add a key, run the command in the README section \"Extra data sources\". The allowance column "
               "counts calls the app has made, so it never goes past a free plan.")
    if st.button("Add or change the OpenSky key (World Map)", key="set_map_setup"):
        from invterm.app import ui

        ui.request_open("mapsetup", {})
        st.rerun()


def _backups():
    from invterm.db.backup import backup_database

    st.write(f"Database: `{get_settings().db_path}`")
    if st.button("Back up now"):
        st.success(f"Backup written: {backup_database()}")
    files = sorted(get_settings().backup_dir.glob("invterm-*.db"), reverse=True)
    st.caption(f"{len(files)} backup(s) kept (rotation keeps {get_settings().backup_keep}).")
    for f in files[:10]:
        st.text(f.name)
    with db() as s:
        p = ps.get_profile(s)
        st.markdown("**Profile**")
        st.json({"declared_total_value": p.declared_total_value, "currency": p.declared_total_currency,
                 "additional_capital": p.additional_capital, "objectives": p.objectives,
                 "risk_appetite": p.risk_appetite, "onboarding_completed": p.onboarding_completed})


def _automation():
    import pandas as pd

    from invterm.alerts.engine import add_price_rule
    from invterm.db import models as m
    from invterm.jobs.runner import AUTOMATION_MATRIX, job_history, run_job
    from invterm.jobs.scheduler import SCHEDULE

    st.markdown("**What runs automatically**")
    st.dataframe(pd.DataFrame(AUTOMATION_MATRIX, columns=["Task", "How it runs"]), hide_index=True, width="stretch")
    st.caption("Schedule (your computer's local time): "
               + "; ".join(f"{job} {desc}" for job, _, _, desc in SCHEDULE)
               + ". Install it once from the project folder with `invterm schedule install`. Jobs only run while "
                 "the computer is on; launchd catches up missed runs when the Mac wakes.")
    c = st.columns(3)
    for col, job in zip(c, ("daily", "weekly", "monthly")):
        if col.button(f"Run {job} now", key=f"run_{job}", width="stretch",
                      help="Recorded as a manual run. Uses the network and can take a few minutes."):
            with st.spinner(f"Running {job}…"):
                res = run_job(job, "manual")
            st.success(f"{job}: {res['status']}")
            st.code("\n".join(f"{n}: {r}" for n, r in res["steps"]))
    with db() as s:
        runs = [{"job": r.job, "trigger": r.trigger, "started": r.started_at, "finished": r.finished_at,
                 "status": r.status, "report": r.output_path, "detail": r.message} for r in job_history(s, 30)]
        rules = [{"id": r.id, "ticker": r.ticker, "kind": r.kind, "level": (r.params or {}).get("level"),
                  "note": (r.params or {}).get("note"), "active": r.active}
                 for r in s.query(m.AlertRule).order_by(m.AlertRule.id)]
    st.markdown("**Run history**")
    if runs:
        st.dataframe(pd.DataFrame(runs), hide_index=True, width="stretch")
    else:
        st.caption("No runs yet.")

    st.markdown("**Price alerts**")
    if rules:
        st.dataframe(pd.DataFrame(rules), hide_index=True, width="stretch")
    with st.form("alert_rule", clear_on_submit=True):
        a = st.columns([1, 1, 1, 3])
        tk = a[0].text_input("Ticker")
        lvl = a[1].number_input("Level", min_value=0.0, format="%.2f")
        dirn = a[2].selectbox("When price is", ["below", "above"])
        note = a[3].text_input("Note (e.g. thesis review level)")
        if st.form_submit_button("Add alert") and tk.strip() and lvl > 0:
            with db() as s:
                add_price_rule(s, tk, lvl, dirn, note or None)
            st.rerun()
    if rules:
        r = st.columns([3, 1])
        rid = r[0].selectbox("Switch an alert on/off", [x["id"] for x in rules],
                             format_func=lambda i: next(f"#{x['id']} {x['ticker']} {x['kind']} {x['level']}"
                                                        for x in rules if x["id"] == i))
        if r[1].button("Toggle"):
            with db() as s:
                rule = s.get(m.AlertRule, rid)
                rule.active = not rule.active
            st.rerun()

    st.markdown("**Reports**")
    rd = get_settings().reports_dir
    files = sorted(rd.glob("*/*.md"), key=lambda p: p.name, reverse=True) if rd.exists() else []
    if not files:
        st.caption("No reports yet. They appear here after the first scheduled or manual run.")
    else:
        pick = st.selectbox("Open report", files, format_func=lambda p: f"{p.parent.name}: {p.stem}")
        txt = pick.read_text(encoding="utf-8")
        st.download_button("Download", txt.encode(), pick.name, "text/markdown")
        with st.container(border=True):
            st.markdown(txt)


def _notifications():
    from invterm.alerts.notify import Message, channels, send
    from invterm.config import get_settings

    cfg = get_settings()
    on = channels(cfg)
    st.markdown("**Where the daily brief goes**")
    st.dataframe(pd.DataFrame([
        {"channel": "Mac notification", "status": "on" if on["macos"] else "off",
         "set up": "automatic on a Mac (turn off with INVTERM_NOTIFY_MACOS=false)"},
        {"channel": "Email", "status": "on" if on["email"] else "off",
         "set up": "INVTERM_SMTP_HOST, INVTERM_SMTP_PORT, INVTERM_SMTP_USER, INVTERM_SMTP_PASSWORD, "
                   "INVTERM_NOTIFY_EMAIL_TO in your .env (for Gmail use an app password)"},
        {"channel": "Phone (Telegram)", "status": "on" if on.get("telegram") else "off",
         "set up": "create a bot with @BotFather, put its token in INVTERM_TELEGRAM_BOT_TOKEN, run invterm telegram-setup"},
        {"channel": "Phone (ntfy app)", "status": "on" if on["ntfy"] else "off",
         "set up": "install ntfy, subscribe to a long random topic, put it in INVTERM_NTFY_TOPIC"},
    ]), hide_index=True, width="stretch")
    st.caption("Settings with passwords live only in your .env file, never in the database, reports or logs.")
    with db() as s:
        floor = get_setting(s, "notify_min_severity", "warning")
        only = get_setting(s, "notify_only_alerts", True)
        amounts = get_setting(s, "notify_push_amounts", False)
    with st.form("notify_prefs"):
        a = st.columns(3)
        floor = a[0].selectbox("Send alerts of at least", ["info", "warning", "critical"],
                               index=["info", "warning", "critical"].index(floor))
        only = a[1].checkbox("Only send when there are alerts", value=bool(only))
        amounts = a[2].checkbox("Include £ amounts in phone pushes", value=bool(amounts),
                                help="Off by default: the public ntfy server is a third party.")
        if st.form_submit_button("Save"):
            with db() as s:
                set_setting(s, "notify_min_severity", floor)
                set_setting(s, "notify_only_alerts", only)
                set_setting(s, "notify_push_amounts", amounts)
            st.success("Saved.")
    if st.button("Send a test notification"):
        with db() as s:
            res = send(Message("Investment terminal: test", "Test notification. Nothing was traded.",
                               "This is a test from your investment terminal. Nothing was traded.", priority=4), s=s)
        st.write(res)
