"""Scheduled and manual jobs. Every run is recorded (job_runs) with its trigger, so
it is always clear what ran automatically and what was started by hand.

    daily    refresh prices, news and calendars for holdings + watchlists; scan part
             of the universe; review holdings; alerts; snapshot; benchmarks; report;
             database backup
    weekly   full universe scan; refresh watchlists; weekly report
    monthly  monthly strategy review report
    morning  weekdays before the UK open: market board, macro, news/filings/earnings for
             everything you follow, alerts, morning brief pushed to you
    intraday every 30 minutes on weekdays (07:00-21:45 UK): market board, filings and news
             for holdings, big-move / index / VIX / FX / yield / filing / earnings alerts pushed

Nothing here can place an order.
"""
from __future__ import annotations

import logging
import traceback
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from invterm.config import get_settings
from invterm.db import models as m
from invterm.db.session import get_engine, init_db, session_scope

JOBS = ("daily", "weekly", "monthly", "morning", "intraday")

# What runs on its own once the scheduler is installed, and what needs a person.
AUTOMATION_MATRIX = [
    ("Morning brief: overnight markets, your holdings, events, filings, headlines, macro", "weekdays 09:00, automatic"),
    ("Intraday watch: big moves, index/VIX/FX/yield swings, new filings, earnings day", "every 30 min on weekdays, automatic"),
    ("Hourly market update to your phone: your portfolio today, the main indices, GBP/USD (percentages only)",
     "weekdays on the hour 10:00-20:00 UK; turn off with the hourly_update setting"),
    ("Market board (indices, futures, yields, FX, commodities, crypto, peers, ETF drivers)",
     "every 30 min on weekdays + whenever the Markets page is open"),
    ("Macro board (FRED, Bank of England, ONS)", "every morning, automatic"),
    ("World news (FT, WSJ, BBC, Nikkei, SCMP, Economic Times, central banks and more), by region and topic",
     "every 30 min on weekdays + every 20 min while the Markets page is open"),
    ("Price, news, filings and earnings-calendar refresh (holdings + watchlists)", "daily, automatic"),
    ("Universe scan and ranking", "daily (rotating part) and weekly (full), automatic"),
    ("Holding review (ADD/HOLD/TRIM/EXIT/REVIEW)", "daily, automatic"),
    ("Pairs / statistical arbitrage scan (cointegration, z-scores)", "daily, automatic"),
    ("Swing book: daily setups with entry, stop, target and size; stop/target/price alerts for open swing trades",
     "setups daily; stops and targets every 30 min on weekdays, automatic"),
    ("Alerts (entry ranges, stops, targets, score changes, earnings, news, volume, fundamentals, price levels)",
     "daily, automatic"),
    ("Portfolio snapshot and benchmark update", "daily, automatic"),
    ("Daily / weekly / monthly reports", "automatic on schedule; also 'Run now'"),
    ("Insider buying and selling, analyst rating and target changes (single shares you hold)",
     "every morning and evening, and every two hours in the trading day; pushed to you"),
    ("Dividend reminders: ex-dividend date within three days, and the day a dividend is paid", "automatic; pushed to you"),
    ("Earnings and dividend calendar (CAL page)", "live when you open it"),
    ("Monthly report card against the S&P 500 and the FTSE All-World", "1st of each month, automatic; pushed to you"),
    ("Database backup", "daily, automatic"),
    ("Thesis checks for single-stock holdings", "daily, automatic (alerts when a thesis weakens)"),
    ("Statement inbox: new Revolut files noticed and previewed", "daily, automatic; importing needs your approval"),
    ("ISA allowance reminder (1 March to 5 April)", "daily, automatic"),
    ("Evening wrap: what moved your portfolio and why, new swing setups and new alerts, as one phone message "
     "(percentages only)",
     "weekdays at 21:30 UK; if the Mac was asleep it goes into the next morning brief instead"),
    ("Morning brief to your phone", "weekdays 09:00 UK; not pushed if the Mac only wakes after 12:00"),
    ("Weekly research pick: one non-US fund or share idea, with the case against (research only)",
     "weekly on Saturday, automatic; also 'Work it out now' on the Weekly Pick page"),
    ("ISA top-up reminder on your pay day (only once you set a monthly plan)", "daily, automatic"),
    ("Daily brief to Mac notifications, email or phone", "daily, automatic once configured"),
    ("Importing new holdings or transactions", "manual: you upload and confirm the preview"),
    ("Recording actual trades", "manual: you record what you did at your broker"),
    ("Placing or changing orders", "never: the app has no broker connection"),
]


def _report_path(kind: str) -> Path:
    d = get_settings().reports_dir / kind
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{datetime.now(timezone.utc):%Y-%m-%d}_{kind}.md"


def _scan_slice(s, size: int) -> list[str]:
    """Each daily run covers the stocks not scanned for longest (holdings and watchlist first),
    so the whole universe is cycled through rather than walked alphabetically."""
    from invterm.research.screener import scan_order

    return scan_order(s)[:size]


def run_job(job: str, trigger: str = "manual", engine=None, ds_factory=None, scan_size: int | None = None) -> dict:
    """Run one job end to end. Each step is isolated: a failed step is reported and
    the rest still run. Returns a summary dict (also stored on the job_runs row)."""
    if job not in JOBS:
        raise ValueError(f"unknown job {job}; choose from {JOBS}")
    if trigger not in ("scheduled", "manual"):
        raise ValueError("trigger must be scheduled or manual")
    engine = engine or init_db(get_engine())
    from invterm.providers.service import build_data_service

    ds_factory = ds_factory or build_data_service
    with session_scope(engine) as s:
        run = m.JobRun(job=job, trigger=trigger, status="running")
        s.add(run)
        s.flush()
        run_id = run.id
    steps: list[tuple[str, str]] = []
    report_path = None

    def step(name, fn):
        try:
            with session_scope(engine) as s:
                ds = ds_factory(s)
                res = fn(s, ds)
            steps.append((name, f"ok{': ' + str(res) if res not in (None, '') else ''}"))
            return res
        except Exception as exc:  # noqa: BLE001 - keep going, report it
            steps.append((name, f"FAILED: {type(exc).__name__}: {exc}"))
            traceback.print_exc()
            logging.getLogger(__name__).exception("job %s step %r failed", job, name)
            return None

    from invterm.alerts.engine import run_alerts
    from invterm.portfolio import performance as perf
    from invterm.portfolio.review import run_portfolio_review
    from invterm.portfolio.service import active_holdings
    from invterm.reports import builder
    from invterm.research.news import refresh_news
    from invterm.research.screener import load_screen, run_screen
    from invterm.research.watchlists import refresh_auto_watchlists

    def tracked(s):
        return sorted({h.ticker for h in active_holdings(s)} | {i.ticker for i in s.scalars(select(m.WatchlistItem))})

    review_holder = {}

    def _board(s, ds):
        from invterm.terminal.monitor import refresh_monitor

        snap = refresh_monitor(s, [h.ticker for h in active_holdings(s)])
        return f"{len(snap.rows)} prices" + (f", {len(snap.errors)} missing" if snap.errors else "")

    def _macro(s, ds):
        from invterm.terminal.macro import refresh_macro

        r = refresh_macro(s)
        return f"{r['observations']} observations" + (f"; errors: {'; '.join(r['errors'])}" if r["errors"] else "")

    def _world(s, ds):
        from invterm.research.world_news import refresh_world_news

        return refresh_world_news(s)

    def _watchers(s, ds):
        from invterm.alerts.watchers import run_watchers

        return run_watchers(s, ds)

    def _watchers_due(s, ds):
        from invterm.alerts.watchers import run_watchers

        return run_watchers(s, ds, only_if_due=True)

    if job == "intraday":
        from invterm.terminal import intraday

        if trigger == "scheduled" and not intraday.in_window():
            steps.append(("window", "skipped: outside 07:00-21:45 UK on a weekday"))
        else:
            step("market board", _board)

            def _filings(s, ds):
                held = [h.ticker for h in active_holdings(s)]
                r = refresh_news(s, ds, held)
                return f"{r['articles']} new items, {r['events']} events"

            step("holdings news & filings", _filings)
            step("world news", _world)

            def _watch(s, ds):
                from invterm.portfolio.valuation import value_portfolio
                from invterm.terminal.monitor import get_board

                v = value_portfolio(s, ds)
                board, *_ = get_board(s, list(v.holdings["ticker"]) if len(v.holdings) else [])
                new = intraday.store(s, intraday.evaluate(s, board, intraday.holdings_moves(v)))
                if trigger == "scheduled" and intraday.hourly_due(s):
                    pushed = intraday.send_hourly(s, v, board, new)  # alerts ride along in the hourly message
                else:
                    pushed = intraday.push_new(s, new) if new else "nothing new"
                return f"{len(new)} new alert(s); push: {pushed}"

            step("intraday alerts", _watch)

            def _swing(s, ds):
                from invterm.swing import book as B

                new = intraday.store(s, B.check_open(s, ds))
                pushed = intraday.push_new(s, new) if new else "nothing new"
                return f"{len(new)} new alert(s); push: {pushed}"

            step("swing stops, targets & price alerts", _swing)
            step("insider, analyst and dividend watch", _watchers_due)
    elif job == "morning":
        step("market board", _board)
        step("macro", _macro)

        def _news(s, ds):
            from invterm.terminal.universe import coverage

            r = refresh_news(s, ds, coverage(s, [h.ticker for h in active_holdings(s)]))
            return f"{r['articles']} new items, {r['events']} events"

        step("news, filings & earnings (holdings, peers, ETF drivers)", _news)
        step("world news", _world)
        step("alerts", lambda s, ds: f"{len(run_alerts(s, ds))} new")
        step("insider, analyst and dividend watch", _watchers)

        def _brief(s, ds):
            nonlocal report_path
            from invterm.jobs.timing import morning_on_time
            from invterm.terminal.brief import write_brief

            # a brief that only runs because the Mac woke at 15:00 is written, not pushed
            r = write_brief(s, ds, send_notification=trigger == "manual" or morning_on_time())
            report_path = r["path"]
            return f"{r['summary']} | sent: {', '.join(f'{k} {v}' for k, v in r['sent'].items()) or 'no channels'}"

        step("morning brief", _brief)
    elif job == "daily":
        step("market board", _board)
        step("macro", _macro)
        step("news & calendars", lambda s, ds: {k: v for k, v in refresh_news(s, ds, tracked(s)).items()
                                                if k != "errors"})
        size = scan_size if scan_size is not None else 40
        step("world news", _world)
        step("scan (rotating slice)", lambda s, ds: _scan_summary(run_screen(s, ds, tickers=_scan_slice(s, size))))

        def _review(s, ds):
            rv = run_portfolio_review(s, ds)
            review_holder["rv"] = rv
            return f"{len(rv.reviews)} holdings reviewed"

        step("holding review + snapshot", _review)

        def _pairs(s, ds):
            from invterm.research import pairs as P

            r = P.scan(s, ds)
            n = P.alert_new_opportunities(s, r)
            return f"{r['tested']} pairs, {sum(p['opportunity'] for p in r['pairs'])} wide now, {n} new alerts"

        step("pairs / stat arb scan", _pairs)
        step("benchmarks", lambda s, ds: f"{len(perf.update_benchmarks(s, ds))} updated")
        step("alerts", lambda s, ds: f"{len(run_alerts(s, ds))} new")
        step("insider, analyst and dividend watch", _watchers)

        def _swing_setups(s, ds):
            from invterm.portfolio.valuation import value_portfolio
            from invterm.swing import book as B

            bk = B.get_book(s)
            pot = B.pot_status(s, value_portfolio(s, ds), bk)
            df = B.scan_setups(s, ds, bk, pot)
            sent = "not sent"
            if bk["push_setups"] and trigger == "scheduled":
                msg = B.setups_message(df, pot, B.latest_backtest(s))
                if msg is not None:
                    review_holder["setups"] = msg  # goes out inside the evening wrap, not as its own message
                    sent = "added to the evening wrap"
            return f"{len(df)} setup(s), {pot.slots} slot(s) free; push: {sent}"

        step("swing setups", _swing_setups)

        def _thesis(s, ds):
            from invterm.research.thesis import run_thesis_checks

            rs = run_thesis_checks(s, ds)
            return ", ".join(f"{r.ticker} {r.status}" for r in rs) or "no single stocks"

        step("thesis checks", _thesis)

        def _inbox(s, ds):
            from invterm.portfolio.inbox import inbox_alerts

            return f"{inbox_alerts(s)} new statement(s)"

        step("statement inbox", _inbox)

        def _isa(s, ds):
            from invterm.planning.isa import deadline_alert, topup_alert

            due = [n for n, hit in (("deadline reminder", deadline_alert(s)), ("top-up reminder", topup_alert(s))) if hit]
            return ", ".join(due) + " raised" if due else "nothing due"

        step("ISA deadline", _isa)

        def _report(s, ds):
            nonlocal report_path
            p = _report_path("daily")
            p.write_text(builder.daily_report(s, ds, review_holder.get("rv")), encoding="utf-8")
            report_path = str(p)
            return p.name

        step("daily report", _report)

        def _backup(s, ds):
            from invterm.db.backup import backup_database

            return Path(backup_database()).name

        step("backup", _backup)

        def _notify(s, ds):
            from invterm.alerts.notify import Message, build_daily_message, send
            from invterm.db.session import get_setting, set_setting
            from invterm.jobs.timing import evening_on_time, session_date
            from invterm.terminal.daily_summary import write_summary

            rv = review_holder.get("rv")
            msg = build_daily_message(s, rv.valuation if rv else None, report_path)
            setups = review_holder.get("setups")
            extra_short = "\n".join(x.short for x in (setups, msg) if x is not None)
            extra_detail = "\n\n".join(x.detail for x in (setups, msg) if x is not None)
            # launchd runs a missed 21:30 job when the Mac wakes; an evening wrap at 06:30 is noise, so it is
            # held and the morning brief carries it instead
            on_time = trigger == "manual" or evening_on_time()
            summary = None
            if get_setting(s, "daily_summary", True):
                summary = write_summary(s, ds, rv.valuation if rv else None, send_notification=on_time,
                                        extra_short=extra_short, extra_detail=extra_detail)
            if summary is not None:
                out = summary
                title, short, detail = summary["title"], (summary["short"] + "\n" + extra_short).strip(), summary["detail"]
            elif extra_short:
                out = None
                title, short, detail = "Evening wrap", extra_short, extra_detail
            else:
                return "nothing new to send"
            if not on_time:
                set_setting(s, "held_evening_wrap", {"session": session_date().isoformat(), "title": title,
                                                     "short": short})
                return "late run: held for the morning brief"
            if out is not None:
                return "evening wrap: " + (", ".join(f"{k} {v}" for k, v in out["sent"].items()) or "no channels")
            res = send(Message(title, short, detail), s=s)
            return ", ".join(f"{k} {v}" for k, v in res.items())

        step("notify", _notify)
    elif job == "weekly":
        step("full scan", lambda s, ds: _scan_summary(run_screen(s, ds)))
        step("watchlists", lambda s, ds: refresh_auto_watchlists(s, load_screen(s)[0]) or "no additions")

        def _report(s, ds):
            nonlocal report_path
            p = _report_path("weekly")
            p.write_text(builder.weekly_report(s, ds), encoding="utf-8")
            report_path = str(p)
            return p.name

        step("weekly report", _report)

        def _pick(s, ds):
            from invterm.research.weekly_pick import write_pick

            r = write_pick(s, ds)
            return f"{r['summary']} | sent: {', '.join(f'{k} {v}' for k, v in r['sent'].items()) or 'no channels'}"

        step("weekly research pick", _pick)
    elif job == "monthly":
        def _report(s, ds):
            nonlocal report_path
            rv = run_portfolio_review(s, ds)
            p = _report_path("monthly")
            p.write_text(builder.monthly_report(s, ds, rv), encoding="utf-8")
            report_path = str(p)
            return p.name

        step("monthly review report", _report)

        def _card(s, ds):
            from invterm.alerts.notify import Message, send
            from invterm.portfolio import report_card as rc
            from invterm.portfolio.valuation import value_portfolio

            v = value_portfolio(s, ds)
            if not v.total_base:
                return "no holdings"
            card = rc.build_report_card(s, ds, v)
            line = rc.summary_line(card.last_complete() or card.latest)
            res = send(Message("Terminal: monthly report card", line,
                               line + "\n\n" + rc.markdown(card) + "\n\nResearch only. Nothing was traded."), s=s)
            return line + " | " + (", ".join(f"{k} {r}" for k, r in res.items()) or "no channel set up")

        step("report card vs S&P 500 and FTSE All-World", _card)

    failed = [n for n, r in steps if r.startswith("FAILED")]
    with session_scope(engine) as s:
        run = s.get(m.JobRun, run_id)
        run.finished_at = datetime.now(timezone.utc)
        run.status = "failed" if len(failed) == len(steps) else ("partial" if failed else "ok")
        run.message = "\n".join(f"{n}: {r}" for n, r in steps)
        run.output_path = report_path
        status = run.status
    return {"id": run_id, "job": job, "trigger": trigger, "status": status, "steps": steps, "report": report_path}


def _scan_summary(res) -> str:
    return f"{res.analysed} analysed, {len(res.rows)} kept, {len(res.excluded)} excluded, {len(res.errors)} errors"


def job_history(s, limit: int = 50) -> list[m.JobRun]:
    return list(s.scalars(select(m.JobRun).order_by(m.JobRun.started_at.desc()).limit(limit)))
