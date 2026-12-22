"""Command line entry point (also what the scheduler calls).

    invterm init                 create database and default settings
    invterm import FILE          preview an import (writes nothing)
    invterm import FILE --commit --ack   import after reviewing warnings
    invterm cash AMOUNT --account NAME   record a cash balance (default GBP)
    invterm remove T --account NAME   remove a holding entered by mistake (kept in history)
    invterm holdings             list recorded holdings and cash per account
    invterm quote TICKER         price with source and freshness
    invterm review               review current holdings (actions, risk, cash)
    invterm size T ENTRY STOP    position size within your risk limits
    invterm run daily|weekly|monthly|morning|intraday   run a job now (recorded as manual)
    invterm brief                build and show this morning's brief (--no-send to skip notifications)
    invterm monitor              market board: indices, futures, yields, FX, commodities, crypto, peers
    invterm macro                macro board: rates, inflation, jobs (FRED, Bank of England, ONS)
    invterm go "AAPL CF"         run a terminal command (HELP lists them)
    invterm alerts               evaluate alerts and list open ones
    invterm alert-add T LEVEL    price alert (e.g. a thesis-review level)
    invterm schedule install     run jobs automatically (launchd on macOS, cron elsewhere)
    invterm mac install          Mac: price ticker that is always visible, and the terminal as an app
    invterm watch                check insider trades, analyst changes and dividend dates now
    invterm backtest T1,T2 --start 2022-01-01 [--walk-forward]   simulated test of the swing rules
    invterm buy T SHARES PRICE --account A [--fee F --at "YYYY-MM-DD HH:MM"]   record a purchase you made
    invterm plan AMOUNT --account NAME   split new money toward your target weights
    invterm isa-add AMOUNT       record money paid into your ISA (allowance tracking)
    invterm thesis TICKER        check a holding against its thesis
    invterm inbox                list statements waiting in the inbox (--commit to import one)
    invterm notify-test          send a test notification on each configured channel
    invterm set-holding T N P    correct a holding to match your broker (shares N, average price P)
    invterm telegram-setup       link your Telegram bot to your phone (after adding the bot token)
    invterm map-setup            World Map: store your OpenSky account and test the aircraft and ship feeds
    invterm swing                swing pot, open swing trades, profit due to the ISA (see `invterm swing --help`)
    invterm backup               back up the database
    invterm config               show configuration (secrets redacted)
"""
from __future__ import annotations

import json
from pathlib import Path

import typer

from invterm.config import get_settings

app = typer.Typer(add_completion=False, help="Personal investment research terminal (research only).")


CLI_BUSY_TIMEOUT_S = 8  # a command should say the app is busy, not sit for a minute


@app.callback()
def _startup():
    """Runs before every command: errors and provider failures go to var/logs/invterm.log (keys masked)."""
    from invterm.db.session import set_busy_timeout
    from invterm.logging_setup import setup_logging

    set_busy_timeout(CLI_BUSY_TIMEOUT_S)
    try:
        get_settings().ensure_dirs()
        setup_logging()
    except OSError:
        pass  # a read-only data folder must not stop a read-only command


def _session_and_ds(offline: bool | None = None):
    from invterm.db.session import get_engine, init_db, session_scope
    from invterm.providers.service import build_data_service

    eng = init_db(get_engine())
    ctx = session_scope(eng)
    s = ctx.__enter__()
    return ctx, s, build_data_service(s, offline=offline)


@app.command()
def init():
    """Create the database, default settings and default watchlists."""
    from invterm.db.session import get_engine, init_db

    s = get_settings()
    s.ensure_dirs()
    init_db(get_engine())
    typer.echo(f"Database ready at {s.db_path}")


@app.command("config")
def show_config():
    typer.echo(json.dumps(get_settings().redacted(), indent=2))


@app.command("import")
def import_file(path: Path, commit: bool = typer.Option(False, help="Write the import after previewing"),
                ack: bool = typer.Option(False, help="Acknowledge warnings"),
                mode: str = typer.Option("merge", help="merge | replace"),
                offline: bool = typer.Option(None, help="Use sample data for price checks")):
    """Preview (and optionally commit) a holdings CSV/Excel or Revolut statement."""
    from invterm.portfolio.importers import parse_file
    from invterm.portfolio.service import active_holdings, commit_preview
    from invterm.portfolio.validation import validate

    ctx, s, ds = _session_and_ds(offline)
    try:
        parsed = parse_file(path)
        pv = validate(parsed, ds, {h.ticker for h in active_holdings(s)})
        typer.echo(f"Source type: {parsed.source_type}; rows: {len(parsed.rows)}; issues: {pv.counts}")
        for r in parsed.rows:
            typer.echo(f"  row {r.row_no}: [{r.account or 'Main'}] {r.ticker} shares={r.shares} avg={r.avg_price} {r.currency}")
            for i in pv.issues_for(r.row_no):
                typer.echo(f"      [{i.severity}] {i.message}")
        for i in pv.issues:
            if i.row_no is None:
                typer.echo(f"  [{i.severity}] {i.message}")
        if commit:
            res = commit_preview(s, pv, mode=mode, acknowledge_warnings=ack, filename=path.name)
            typer.echo(f"Imported {len(res.imported)}: {', '.join(res.imported)}; skipped {res.skipped}")
        else:
            typer.echo("Preview only. Nothing was written. Re-run with --commit --ack to import.")
        ctx.__exit__(None, None, None)
    except Exception as exc:
        ctx.__exit__(type(exc), exc, exc.__traceback__)
        raise


@app.command()
def cash(amount: float, account: str = typer.Option("Main", help="Account name, as in your import file"),
         currency: str = typer.Option("GBP")):
    """Record the cash balance for one account and currency (replaces the previous figure)."""
    from invterm.portfolio.service import remove_cash, set_cash

    if amount < 0:
        raise typer.BadParameter("cash cannot be negative (no leverage)")
    ctx, s, _ = _session_and_ds(True)
    if amount == 0:
        gone = remove_cash(s, currency, account)
        msg = f"cash: removed {account} {currency.upper()}" if gone else f"cash: nothing recorded for {account} {currency.upper()}"
    else:
        set_cash(s, currency, amount, account=account)
        msg = f"cash: {account} {currency.upper()} {amount:,.2f}"
    ctx.__exit__(None, None, None)
    typer.echo(msg)


@app.command()
def remove(ticker: str, account: str = typer.Option(..., help="Account exactly as `invterm holdings` shows it")):
    """Remove a holding from the portfolio (e.g. a duplicate entered by mistake). Trades nothing."""
    from invterm.portfolio.service import close_holding

    ctx, s, _ = _session_and_ds(True)
    n = close_holding(s, ticker, account)
    ctx.__exit__(None, None, None)
    typer.echo(f"removed {ticker.upper()} from {account}" if n else
               f"no active {ticker.upper()} in '{account}': check the exact account with `invterm holdings`")
    if not n:
        raise typer.Exit(1)


@app.command("set-holding")
def set_holding(ticker: str, shares: float, avg_price: float,
                account: str = typer.Option(..., help="Account exactly as `invterm holdings` shows it"),
                currency: str = typer.Option(None, help="Trading currency; default keeps the current one")):
    """Correct a holding to match your broker exactly (shares and average price). Trades nothing."""
    from sqlalchemy import select

    from invterm.db import models as m
    from invterm.portfolio.service import add_or_update_holding

    ctx, s, _ = _session_and_ds(True)
    cur = s.scalars(select(m.Holding).where(m.Holding.ticker == ticker.upper(), m.Holding.account == account,
                                            m.Holding.is_active.is_(True))).first()
    ccy = currency or (cur.currency if cur else None)
    if not ccy:
        ctx.__exit__(None, None, None)
        raise typer.BadParameter("new holding: give --currency (e.g. USD or GBP)")
    before = f"{cur.shares:.8f} @ {cur.avg_price}" if cur else "not held"
    h = add_or_update_holding(s, ticker, shares, ccy, avg_price, account=account)
    msg = f"{h.ticker} [{account}]: {before} -> {h.shares:.8f} @ {h.avg_price:,.4f} {h.currency}"
    ctx.__exit__(None, None, None)
    typer.echo(msg)


@app.command()
def holdings():
    """List what is recorded: holdings and cash per account (no prices fetched)."""
    from invterm.portfolio.service import active_holdings, cash_balances

    ctx, s, _ = _session_and_ds(True)
    for h in active_holdings(s):
        typer.echo(f"  [{h.account}] {h.ticker:<8} {h.shares:>14.6f} @ {h.avg_price:,.2f} {h.currency}")
    for c in cash_balances(s):
        typer.echo(f"  [{c.account}] cash {c.currency} {c.amount:,.2f}")
    ctx.__exit__(None, None, None)


@app.command()
def quote(ticker: str, offline: bool = typer.Option(None)):
    ctx, s, ds = _session_and_ds(offline)
    q = ds.get_quote(ticker)
    ctx.__exit__(None, None, None)
    if q.ok:
        typer.echo(f"{q.ticker}: {q.price:,.4f} {q.currency}  [{q.label}]")
    else:
        typer.echo(q.message)
        raise typer.Exit(1)


@app.command()
def analyze(ticker: str, offline: bool = typer.Option(None)):
    """Analyse one stock: scores, valuation, technicals and levels (stored in history)."""
    from invterm.portfolio.service import active_holdings
    from invterm.research.analyzer import analyze as run

    ctx, s, ds = _session_and_ds(offline)
    a = run(s, ds, ticker, held_tickers={h.ticker for h in active_holdings(s)})
    ctx.__exit__(None, None, None)
    typer.echo(f"{a.ticker} {a.name or ''}: {a.price} {a.currency} [{a.price_label}]")
    if a.valuation:
        if "implausible" in a.valuation.label:
            typer.echo(f"  valuation: {a.valuation.label}; model output rejected, not used for levels")
        else:
            typer.echo(f"  valuation: {a.valuation.label}; fair value {a.valuation.fair_value:.2f} "
                       f"(bear {a.valuation.bear or 0:.2f}, bull {a.valuation.bull or 0:.2f})")
    for sc, lv in ((a.lt_score, a.lt_levels), (a.swing_score, a.swing_levels)):
        if sc:
            typer.echo(f"  {sc.strategy}: {sc.total}/100 {sc.label} (confidence {sc.confidence})")
            typer.echo(f"    + {'; '.join(sc.evidence[:4])}")
            typer.echo(f"    - {'; '.join(sc.weaknesses[:4])}")
            if lv:
                if lv.get("entry_low"):
                    typer.echo(f"    entry {lv.get('entry_low')}-{lv.get('entry_high')} target {lv.get('target')} "
                               f"stop {lv.get('stop')} R/R {lv.get('risk_reward')}"
                               + (f" [{lv['entry_status']}]" if lv.get("entry_status") else ""))
                if lv.get("note"):
                    typer.echo(f"    {lv['note']}")
            elif sc.strategy == "swing" and sc.label in ("SELL", "REDUCE"):
                typer.echo(f"    no entry plan shown: this idea is rated {sc.label}")
    for n in a.data_notes:
        typer.echo(f"  note: {n}")


@app.command()
def screen(limit: int = typer.Option(None, help="Analyse only the first N universe tickers"),
           offline: bool = typer.Option(None)):
    """Scan the stored universe (seed list loaded on first run)."""
    from invterm.research.screener import run_screen

    ctx, s, ds = _session_and_ds(offline)
    res = run_screen(s, ds, limit=limit, progress=lambda i, n, t: typer.echo(f"[{i + 1}/{n}] {t}", err=True))
    ctx.__exit__(None, None, None)
    typer.echo(f"Analysed {res.analysed}; kept {len(res.rows)}; excluded {len(res.excluded)}; errors {len(res.errors)}")
    if len(res.rows):
        top = res.rows.sort_values("lt_score", ascending=False).head(15)
        typer.echo(top[["ticker", "lt_score", "lt_label", "swing_score", "swing_label", "valuation_label"]]
                   .to_string(index=False))


@app.command()
def review(offline: bool = typer.Option(None)):
    """Review every holding: action, risk limits, suggested cash. Research only; nothing is traded."""
    from invterm.portfolio.review import run_portfolio_review

    ctx, s, ds = _session_and_ds(offline)
    rv = run_portfolio_review(s, ds)
    ctx.__exit__(None, None, None)
    v = rv.valuation
    if v.holdings.empty:
        typer.echo("No holdings recorded yet. Add them in the app or with `invterm import`.")
        return
    typer.echo(f"Total {v.total_base:,.2f} {v.base_currency}; cash {rv.cash.current_cash_pct}% "
               f"(suggested {rv.cash.target_cash_pct}%)")
    for r in rv.reviews:
        scored = f" score {r.score} {r.label}" + (f" ({r.confidence})" if r.confidence else "") if r.score is not None else \
            " (index fund: not scored)" if r.strategy == "index_fund" else " (not scored)"
        typer.echo(f"  {r.ticker:8} {r.action:6} {r.strategy:9}{scored}")
        for f in r.flags:
            typer.echo(f"           ! {f}")
    for c in rv.risk.concentration:
        typer.echo(f"  limit: {c['message']}")
    for n in rv.risk.notes + rv.notes + v.issues:
        typer.echo(f"  note: {n}")


@app.command()
def size(ticker: str, entry: float, stop: float, target: float = typer.Option(None),
         risk_pct: float = typer.Option(None, help="Defaults to your configured limit"),
         offline: bool = typer.Option(None)):
    """Position size for a trade idea, within risk-per-trade, single-stock, sector and cash limits."""
    from invterm.portfolio.analysis import portfolio_limits
    from invterm.portfolio.valuation import value_portfolio
    from invterm.risk.sizing import SizingInput, size_position

    ctx, s, ds = _session_and_ds(offline)
    v = value_portfolio(s, ds)
    lim = portfolio_limits(s)
    q = ds.get_quote(ticker)
    ccy = q.currency or v.base_currency
    fx = ds.fx_rate(ccy, v.base_currency).rate if ccy != v.base_currency else 1.0
    h = v.holdings
    existing = float(h.loc[h["ticker"] == ticker.upper(), "value_base"].sum()) if len(h) else 0.0
    ctx.__exit__(None, None, None)
    r = size_position(SizingInput(portfolio_value=v.total_base, available_cash=v.cash_base, entry=entry, stop=stop,
                                  fx_to_base=fx, target=target, risk_pct=risk_pct,
                                  existing_position_value=existing), lim)
    if not r.ok:
        typer.echo("Cannot size: " + "; ".join(r.warnings))
        raise typer.Exit(1)
    typer.echo(f"{ticker}: {r.shares} shares, {r.capital_required:,.2f} {v.base_currency}, max loss "
               f"{r.max_loss:,.2f} ({r.risk_pct_of_portfolio:.2f}%), limited by {r.binding_constraint}")
    for w in r.warnings:
        typer.echo(f"  warning: {w}")


@app.command("run")
def run_cmd(job: str, scheduled: bool = typer.Option(False, "--scheduled", help="Set by the scheduler"),
            scan_size: int = typer.Option(None, help="Daily scan slice size (default 40)")):
    """Run a job now: daily, weekly, monthly, morning or intraday."""
    from invterm.jobs.runner import run_job

    res = run_job(job, "scheduled" if scheduled else "manual", scan_size=scan_size)
    typer.echo(f"{job} ({res['trigger']}): {res['status']}")
    for n, r in res["steps"]:
        typer.echo(f"  {n}: {r}")
    if res["report"]:
        typer.echo(f"report: {res['report']}")


def _print_board(df, groups=None):
    if df is None or not len(df):
        typer.echo("no market data (check your connection)")
        return
    for g, sub in df.groupby("group", sort=False):
        if groups and g not in groups:
            continue
        typer.echo(f"\n{g.upper()}")
        for r in sub.itertuples():
            if r.unit == "%":
                lvl, chg = f"{r.last:.3f}%", ("" if r.chg is None or r.chg != r.chg else f"{r.chg:+.3f}pp")
            else:
                lvl = f"{r.last:,.4f}" if r.unit == "x" else f"{r.last:,.2f}"
                chg = "" if r.chg_pct is None or r.chg_pct != r.chg_pct else f"{r.chg_pct:+.2f}%"
            typer.echo(f"  {r.label:<22}{lvl:>14}  {chg:>9}")


@app.command()
def monitor(offline: bool = typer.Option(None)):
    """Market board (refreshes if older than 5 minutes). Yahoo prices are unofficial and ~15 min delayed."""
    from datetime import timedelta

    from invterm.portfolio.service import active_holdings
    from invterm.terminal.monitor import get_board

    ctx, s, _ = _session_and_ds(offline)
    df, taken, stale, errors = get_board(s, [h.ticker for h in active_holdings(s)], timedelta(minutes=5))
    ctx.__exit__(None, None, None)
    typer.echo(f"Market board {'(STALE) ' if stale else ''}as of {taken:%Y-%m-%d %H:%M UTC}" if taken else "")
    _print_board(df)
    if errors:
        typer.echo(f"\nmissing: {'; '.join(errors[:8])}")


@app.command()
def macro(refresh: bool = typer.Option(True, help="Fetch the latest readings first")):
    """Macro board from FRED, Bank of England and ONS (official, free)."""
    from invterm.terminal.macro import SOURCE_NAMES, macro_table, refresh_macro

    ctx, s, _ = _session_and_ds(True)
    errs = refresh_macro(s)["errors"] if refresh else []
    df = macro_table(s)
    ctx.__exit__(None, None, None)
    for region, sub in df.groupby("region", sort=False):
        typer.echo(f"\n{region.upper()}")
        for r in sub.itertuples():
            if r.value is None or r.value != r.value:
                typer.echo(f"  {r.indicator:<28}  no data yet")
                continue
            unit = "" if r.unit == "pp" else "%"
            chg = "" if r.change is None or r.change != r.change else f"{r.change:+.2f}"
            typer.echo(f"  {r.indicator:<28}{r.value:>8.2f}{unit:<2}{chg:>7}   {r.as_of:%d %b %Y}  "
                       f"{SOURCE_NAMES.get(r.source, r.source)}")
    for e in errs:
        typer.echo(f"  could not refresh: {e}")


@app.command()
def brief(send: bool = typer.Option(True, "--send/--no-send", help="Also push to your notification channels"),
          offline: bool = typer.Option(None)):
    """Build this morning's brief now and print it."""
    from invterm.terminal.brief import write_brief

    ctx, s, ds = _session_and_ds(offline)
    r = write_brief(s, ds, send_notification=send)
    ctx.__exit__(None, None, None)
    typer.echo(r["markdown"])
    typer.echo(f"\nsaved: {r['path']}")
    if r["sent"]:
        typer.echo("sent: " + ", ".join(f"{k} {v}" for k, v in r["sent"].items()))


@app.command("go")
def go(command: str = typer.Argument(..., help='e.g. "AAPL DES", "AAPL CF", "WEI", "ECO", "HELP"'),
       offline: bool = typer.Option(None)):
    """Run a terminal command from the shell (same codes as the command bar)."""
    from invterm.portfolio.service import active_holdings
    from invterm.terminal import commands as cmd

    ctx, s, ds = _session_and_ds(offline)
    try:
        held = [h.ticker for h in active_holdings(s)]
        c = cmd.parse(command, held)
        if c.error:
            typer.echo(c.error)
        elif c.func == "HELP":
            for r in cmd.help_rows():
                typer.echo(f"  {r['command']:<16} {r['what it shows']}")
        elif c.func in ("WEI", "MON", "GOVT", "FX", "CMDTY"):
            from invterm.terminal.monitor import get_board

            df, *_ = get_board(s, held)
            from invterm.terminal.universe import INDEX_GROUPS, SECTOR_GROUP

            groups = {"WEI": INDEX_GROUPS + [SECTOR_GROUP], "GOVT": ["US yields"], "FX": ["FX"],
                      "CMDTY": ["Commodities"]}.get(c.func)
            _print_board(df, groups)
        elif c.func == "TOP":
            from invterm.research import world_news as wn
            from invterm.terminal.universe import lookthrough

            typer.echo("  " + wn.refresh_world_news(s))
            named = [(h.ticker, h.name) for h in active_holdings(s)]
            for r in wn.world_frame(s, named, lookthrough(s), 2, 30).itertuples():
                when = "" if r.published is None or r.published != r.published else f"{r.published:%d %b %H:%M}"
                tag = f"{r.mark} {r.ticker or ''}".strip()
                typer.echo(f"  {when:<13}{r.region:<9}{tag:<8}{r.title[:100]}\n{'':30}{r.publisher} · {r.url}")
        elif c.func in ("N", "CF"):
            from invterm.research.news import news_frame, refresh_news

            if c.ticker:
                refresh_news(s, ds, [c.ticker])
            df = news_frame(s, [c.ticker] if c.ticker else None, 14, 40)
            if c.func == "CF" and len(df):
                df = df[df["category"].isin(["filing", "insider"])]
            elif len(df):
                df = df[df["category"] == "news"]
            for r in df.head(25).itertuples():
                when = "" if r.published is None or r.published != r.published else f"{r.published:%d %b %H:%M}"
                typer.echo(f"  {when:<13}{r.ticker or '':<8}{r.title[:90]}\n{'':21}{r.url}")
        elif c.func == "ERN":
            from invterm.research.news import catalysts_frame, refresh_news

            refresh_news(s, ds, [c.ticker])
            for r in catalysts_frame(s, [c.ticker], 365).itertuples():
                typer.echo(f"  {r.date:%a %d %b %Y}  {r.kind:<10} {r.description}")
        elif c.func == "DES":
            q = ds.get_quote(c.ticker)
            typer.echo(f"{c.ticker}: {q.price} {q.currency} ({q.label})")
            f, _ = ds.get_fundamentals(c.ticker)
            if f:
                p = f.profile
                typer.echo(f"{p.get('name')} | {p.get('sector')} / {p.get('industry')} | {p.get('country')}")
                if p.get("summary"):
                    typer.echo(p["summary"][:600])
        else:
            typer.echo(f"{c.func}: open the Terminal page in the app for this view (streamlit run app.py).")
    finally:
        ctx.__exit__(None, None, None)


@app.command()
def alerts(offline: bool = typer.Option(None)):
    """Evaluate alert rules now and list unacknowledged alerts."""
    from invterm.alerts.engine import open_alerts, run_alerts

    ctx, s, ds = _session_and_ds(offline)
    new = run_alerts(s, ds)
    rows = [(a.created_at, a.severity, a.message) for a in open_alerts(s)]
    ctx.__exit__(None, None, None)
    typer.echo(f"{len(new)} new; {len(rows)} open")
    for ts_, sev, msg in rows:
        typer.echo(f"  [{sev}] {ts_:%Y-%m-%d} {msg}")


@app.command("alert-add")
def alert_add(ticker: str, level: float, direction: str = typer.Option("below", help="below | above"),
              note: str = typer.Option(None)):
    """Add a price-level alert."""
    from invterm.alerts.engine import add_price_rule

    ctx, s, _ = _session_and_ds(True)
    r = add_price_rule(s, ticker, level, direction, note)
    rid = r.id
    ctx.__exit__(None, None, None)
    typer.echo(f"alert #{rid}: {ticker.upper()} {direction} {level}")


@app.command()
def schedule(action: str = typer.Argument("show", help="show | install | uninstall"),
             dry_run: bool = typer.Option(False)):
    """Install the automatic schedule: morning brief 09:00 and intraday watch every 30 min on weekdays, evening wrap 21:30, weekly Sat 09:00, monthly 1st 08:00."""
    from invterm.jobs import scheduler as sch

    if action == "show":
        for job, _, cron, desc in sch.SCHEDULE:
            typer.echo(f"{job:8} {desc}  (cron: {cron})")
        return
    if action == "install":
        for line in sch.install(Path.cwd(), get_settings().data_dir / "logs", dry_run=dry_run):
            typer.echo(line)
    elif action == "uninstall":
        for line in sch.uninstall():
            typer.echo(line)
    else:
        raise typer.BadParameter("show | install | uninstall")


@app.command()
def mac(action: str = typer.Argument("status", help="install | uninstall | status | on | off | ticker | app"),
        dry_run: bool = typer.Option(False)):
    """Mac desktop: the always-visible price ticker (menu bar + sliding strip) and the terminal as an app."""
    from invterm.mac import install as mi

    logdir = get_settings().data_dir / "logs"
    if action == "install":
        lines = mi.install(Path.cwd(), logdir, dry_run=dry_run)
    elif action == "uninstall":
        lines = mi.uninstall()
    elif action == "status":
        lines = mi.status(logdir)
    elif action == "on":
        ok, note = mi.start_ticker(Path.cwd(), logdir)
        lines = ["Ticker is on." if ok else f"Could not switch the ticker on: {note}"]
    elif action == "off":
        ok, note = mi.stop_ticker()
        lines = ["Ticker is off. Switch it back on with: invterm mac on" if ok else
                 f"Could not switch the ticker off: {note}"]
    elif action in ("ticker", "app"):
        missing = mi.missing_modules()
        if missing or (action == "ticker" and not mi.is_mac()):
            typer.echo("The ticker needs macOS." if not mi.is_mac() and action == "ticker" else
                       f'Missing: {", ".join(missing)}. Run:  pip install -e ".[mac]"')
            raise typer.Exit(1)
        if action == "ticker":
            from invterm.mac import ticker

            ticker.main()
        else:
            from invterm.mac import app as window

            window.main()
        return
    else:
        raise typer.BadParameter("install | uninstall | status | on | off | ticker | app")
    for line in lines:
        typer.echo(line)


@app.command()
def backtest(tickers: str, start: str = typer.Option(..., help="YYYY-MM-DD"), end: str = typer.Option(None),
             capital: float = typer.Option(10_000.0, help="Simulation capital (hypothetical)"),
             walk_forward: bool = typer.Option(False, "--walk-forward"), offline: bool = typer.Option(None)):
    """Backtest the swing rules (next-open fills, costs, risk limits). Stored; never mixed with real trades."""
    from datetime import date as _d

    from invterm.backtest.service import run_and_store

    ctx, s, ds = _session_and_ds(offline)
    row, res, _ = run_and_store(s, ds, [t.strip().upper() for t in tickers.split(",") if t.strip()],
                                _d.fromisoformat(start), _d.fromisoformat(end) if end else _d.today(), capital,
                                "walk_forward" if walk_forward else "single")
    rid, stats, notes = row.id, row.stats, row.notes
    ctx.__exit__(None, None, None)
    typer.echo(f"backtest #{rid}: " + ", ".join(f"{k}={v}" for k, v in stats.items()))
    for n in notes or []:
        typer.echo(f"  note: {n}")


@app.command()
def buy(ticker: str, shares: float, price: float, account: str = typer.Option(..., help="e.g. General Investment"),
        fee: float = typer.Option(0.0, help="Broker fee in the trade currency"),
        currency: str = typer.Option(None, help="Trade currency (default: the holding's currency, else USD)"),
        at: str = typer.Option(None, help="Trade time, YYYY-MM-DD HH:MM (UK time); default now"),
        trade_id: str = typer.Option(None, help="Broker trade ID, kept for reference")):
    """Record a purchase you made at your broker. Updates shares and average cost; nothing is traded."""
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo

    from sqlalchemy import select as _select

    from invterm.db import models as m
    from invterm.portfolio.service import record_buy

    from invterm.portfolio.accounts import resolve_account
    from invterm.portfolio.history import find_holding

    ctx, s, _ = _session_and_ds(True)
    account = resolve_account(s, account)   # "GIA" means the General Investment account already held
    h = find_holding(s, ticker, account)
    elsewhere = [x.account for x in s.scalars(_select(m.Holding).where(m.Holding.is_active.is_(True)))
                 if x.ticker.split(".")[0] == ticker.upper().split(".")[0] and x.account != account]
    ccy = currency or (h.currency if h else "USD")
    when = _dt.strptime(at, "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo("Europe/London")) if at else None
    r = record_buy(s, h.ticker if h else ticker, shares, price, ccy, account, when, fee, trade_id)
    name = r.holding.ticker if r.holding is not None else ticker.upper()
    ctx.__exit__(None, None, None)
    if not r.transaction_recorded:
        typer.echo(f"Already recorded: {name} {shares:g} on that day. Nothing changed.")
        return
    avg = f"{r.avg_after:,.4f}" if r.avg_after is not None else "unknown"
    typer.echo(f"{name} [{account}]: {r.shares_before:g} -> {r.shares_after:g} shares, "
               f"average price {r.avg_before or 0:,.2f} -> {avg} {ccy} (fee left out, as Revolut shows it)")
    if not r.shares_before and elsewhere:
        typer.echo(f"Note: this started a NEW holding in '{account}'. {name} is also held in "
                   f"{', '.join(sorted(set(elsewhere)))}. If that was meant, ignore this; if not, run "
                   f"`invterm remove {name} --account \"{account}\"` and buy again with the right --account.")


@app.command("fix-holdings")
def fix_holdings(dry_run: bool = typer.Option(False, "--dry-run", help="Show what would change, change nothing")):
    """Make holdings match Revolut: merge a holding split across two spellings of one account (e.g. "GIA" and
    "General Investment") at the share-weighted average price, and take crypto fees out of the coins the way
    Revolut does. Backs up the database first. Safe to run more than once."""
    from pathlib import Path

    from invterm.db.backup import backup_database
    from invterm.portfolio.accounts import merge_split_holdings
    from invterm.portfolio.crypto import net_old_buys_of_fees

    ctx, s, _ = _session_and_ds(True)
    merges, renamed = merge_split_holdings(s, dry_run=True)
    coins = net_old_buys_of_fees(s, dry_run=True)
    if not merges and not renamed and not coins:
        ctx.__exit__(None, None, None)
        typer.echo("Nothing to fix: every holding is under one account name and crypto fees are already out.")
        return
    if not dry_run:
        try:
            db_file = s.get_bind().url.database
            if db_file and db_file != ":memory:":
                saved = backup_database(Path(db_file), Path(db_file).parent / "backups" / "pre-migration", keep=5)
                typer.echo(f"Backup saved first: {saved}")
        except Exception as exc:  # noqa: BLE001 - never change data without a backup
            ctx.__exit__(None, None, None)
            typer.echo(f"Could not back up the database first ({exc}). Nothing was changed.")
            raise typer.Exit(1)
        merge_split_holdings(s)
        coins = net_old_buys_of_fees(s)
    ctx.__exit__(None, None, None)
    verb = "Would merge" if dry_run else "Merged"
    for old, new in renamed:
        typer.echo(f"Account '{old}' is '{new}'.")
    for mg in merges:
        avg = f"{mg.avg_price:,.4f}" if mg.avg_price is not None else "unknown"
        typer.echo(f"{verb} {mg.ticker}: now {mg.shares:.8f} shares in {mg.into} at average price {avg}")
    for tk, q, avg in coins:
        a = f"{avg:,.2f}" if avg is not None else "unknown"
        typer.echo(f"{'Would set' if dry_run else 'Set'} {tk}: {q:.8f} coins after Revolut's fees, "
                   f"average price {a}")


@app.command("history-add")
def history_add(ticker: str, shares: float, price: float,
                on: str = typer.Option(..., help="The day you bought, YYYY-MM-DD"),
                account: str = typer.Option(None, help="Only needed if two accounts hold this ticker"),
                fee: float = typer.Option(0.0, help="Fee in the trade currency"),
                paid: float = typer.Option(None, help="What it cost you in pounds in total, if Revolut shows it"),
                currency: str = typer.Option(None, help="Trade currency (default: the holding's)"),
                sold: bool = typer.Option(False, "--sold", help="This was a sale, not a purchase"),
                trade_id: str = typer.Option(None, help="Broker trade ID, kept for reference")):
    """Record a purchase you made in the past. Your shares and average price are NOT changed: this only tells
    the app when you bought, so the performance chart can show what you really made."""
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo

    from invterm.portfolio import history as hist

    ctx, s, _ = _session_and_ds(True)
    h = hist.find_holding(s, ticker, account)
    if h is None:
        ctx.__exit__(None, None, None)
        typer.echo(f"No single holding matches {ticker.upper()}" + (f" in {account}" if account else "") +
                   ". Check the ticker, or add --account if two accounts hold it.")
        raise typer.Exit(1)
    try:
        when = _dt.strptime(on, "%Y-%m-%d").replace(hour=12, tzinfo=ZoneInfo("Europe/London"))
    except ValueError:
        ctx.__exit__(None, None, None)
        typer.echo("The date must look like 2026-08-12 (year-month-day).")
        raise typer.Exit(1)
    name, acct = h.ticker, h.account
    new = hist.record_past_trade(s, name, shares, price, currency or h.currency, acct, when, fee, trade_id,
                                 sell=sold, paid_base=paid)
    s.flush()
    cov = next((c for c in hist.coverage(s, acct) if c.ticker == name), None)
    ctx.__exit__(None, None, None)
    typer.echo(f"{'Recorded' if new else 'Already recorded, nothing changed'}: "
               f"{'sold' if sold else 'bought'} {shares:g} {name} at {price:g} on {when:%d %b %Y} [{acct}].")
    if cov:
        typer.echo("  " + cov.text)


@app.command("history-import")
def history_import(files: list[str] = typer.Argument(..., help="Revolut account statement(s), CSV or Excel"),
                   account: str = typer.Option(None, help="Only needed if the app cannot tell which account"),
                   history_only: bool = typer.Option(False, "--history-only",
                                                     help="Add the history but leave shares and averages alone"),
                   offline: bool = typer.Option(None)):
    """Bring in a Revolut account statement: its buys and sells go into your history, and each holding it
    covers is set to match it (shares, and Revolut's average price without fees). A purchase you already
    typed in is matched, never counted twice. A Revolut crypto statement works too: its coins go into the
    Crypto account, with Revolut's fee taken out of the coins as Revolut does. Use --history-only to leave
    your holdings alone."""
    from invterm.portfolio import crypto
    from invterm.portfolio import history as hist
    from invterm.portfolio.importers import parse_file

    ctx, s, ds = _session_and_ds(offline)
    bad = False
    for f in files:
        try:
            parse = parse_file(f, f)
            if parse.source_type == crypto.SOURCE:
                r = crypto.import_crypto(s, parse)
            elif parse.source_type != hist.STATEMENT:
                raise ValueError("this is not a Revolut account statement (it needs Date, Ticker, Type, Quantity, "
                                 "Price per share and Total Amount columns, or a crypto statement with Symbol, "
                                 "Type, Quantity, Price, Value, Fees and Date)")
            else:
                r = hist.import_statement(s, ds, parse, account, update_holdings=not history_only)
            s.commit()
        except Exception as exc:  # noqa: BLE001 - say which file and carry on with the next
            s.rollback()
            bad = True
            typer.echo(f"{f}: not imported: {exc}")
            continue
        typer.echo(r.text)
        for n in r.notes:
            typer.echo(f"  - {n}")
    cov = hist.coverage(s)
    ctx.__exit__(None, None, None)
    typer.echo("")
    for c in cov:
        typer.echo(("  ✓ " if c.complete else "  … ") + c.text)
    if cov and all(c.complete for c in cov):
        typer.echo("\nEvery share is accounted for: the performance chart now replays your real purchases.")
    if bad:
        raise typer.Exit(1)


@app.command("history")
def history_show():
    """Show which holdings have their purchases recorded, and every purchase the app knows about."""
    from invterm.portfolio import history as hist

    ctx, s, _ = _session_and_ds(True)
    cov, trades = hist.coverage(s), hist.trades_frame(s)
    ctx.__exit__(None, None, None)
    for c in cov:
        typer.echo(("  ✓ " if c.complete else "  … ") + c.text)
    if not len(trades):
        typer.echo("No purchases recorded yet.")
        return
    typer.echo("")
    for r in trades.itertuples():
        typer.echo(f"  #{r.id:<4} {r.date:%d %b %Y}  {'bought' if r.quantity > 0 else 'sold  '} {abs(r.quantity):>12.6f} "
                   f"{r.ticker:<8} at {r.price:>10.4f} {r.currency or ''}  [{r.account or 'no account'}]")
    if all(c.complete for c in cov):
        typer.echo("\nEvery share is accounted for: the performance chart now replays your real purchases.")


@app.command("history-remove")
def history_remove(number: int):
    """Take back a purchase recorded with history-add (use the # shown by `invterm history`)."""
    from invterm.portfolio import history as hist

    ctx, s, _ = _session_and_ds(True)
    ok = hist.remove_past_trade(s, number)
    ctx.__exit__(None, None, None)
    typer.echo(f"Removed #{number}." if ok else f"#{number} is not a purchase recorded with history-add, so it "
               "was left alone.")


@app.command()
def plan(amount: float, account: str = typer.Option(..., help="Account the money goes into"),
         offline: bool = typer.Option(None)):
    """Suggest how to split new money (no selling). Research only; nothing is bought."""
    from invterm.planning.contributions import plan_contribution
    from invterm.portfolio.valuation import value_portfolio

    ctx, s, ds = _session_and_ds(offline)
    p = plan_contribution(s, value_portfolio(s, ds), amount, account)
    ctx.__exit__(None, None, None)
    for _, r in p.lines.iterrows():
        typer.echo(f"  {r['ticker']:<8} buy £{r['buy_gbp']:>9,.2f}  -> {r['after_pct']:5.1f}% of holdings (target {r['target_pct']:.1f}%)")
    for w in p.warnings:
        typer.echo(f"  ! {w}")
    for n in p.notes:
        typer.echo(f"  - {n}")


@app.command()
def summary(send: bool = typer.Option(False, "--send", help="Also send it to your phone (percentages only)"),
            offline: bool = typer.Option(None)):
    """Today in one minute: what moved your portfolio and why."""
    from invterm.terminal.daily_summary import write_summary

    ctx, s, ds = _session_and_ds(offline)
    r = write_summary(s, ds, send_notification=send)
    ctx.__exit__(None, None, None)
    if r is None:
        typer.echo("Nothing to sum up: no holdings or no prices yet.")
        return
    typer.echo(r["title"])
    typer.echo(r["detail"])
    if send:
        typer.echo("\nSent as: " + r["short"])
        typer.echo("Channels: " + (", ".join(f"{k} {v}" for k, v in r["sent"].items()) or "none configured"))


@app.command()
def pick(send: bool = typer.Option(False, "--send", help="Also send the short alert to your phone"),
         offline: bool = typer.Option(None)):
    """Work out this week's research pick and print the note. Research only; nothing is bought."""
    from invterm.research.weekly_pick import write_pick

    ctx, s, ds = _session_and_ds(offline)
    r = write_pick(s, ds, send_notification=send)
    ctx.__exit__(None, None, None)
    typer.echo(r["markdown"])
    typer.echo(f"\nSaved to {r['path']}")


@app.command("beats")
def beats(days: int = typer.Option(10, help="Trading days ahead to look"),
          min_cap: float = typer.Option(2.0, "--min-cap", help="Smallest company, in billions of dollars"),
          top: int = typer.Option(15, help="How many to list")):
    """US companies reporting soon, ranked by how likely they are to beat the analysts' estimate. Research only."""
    from invterm.research import earnings_beat as eb
    from invterm.terminal import market_calendar as mc

    sc = eb.run(mc.earnings_calendar(days), min_cap * 1e9)
    for line in eb.summary_lines(sc, top):
        typer.echo(line)
    if sc.note:
        typer.echo(sc.note)


@app.command("isa")
def isa_show():
    """Your ISA allowance: used, left, and the month-by-month plan to 5 April."""
    from invterm.planning import isa as _isa

    ctx, s, _ = _session_and_ds(True)
    st = _isa.isa_status(s)
    monthly, day = _isa.plan_settings(s)
    ctx.__exit__(None, None, None)
    p = _isa.build_plan(st, monthly, day=day)
    typer.echo(f"ISA {st.tax_year} (from {st.source})")
    typer.echo(f"  paid in £{st.paid_in:,.2f}" + (f", taken out £{st.taken_out:,.2f}" if st.taken_out else "")
               + f": £{st.subscribed:,.2f} of £{st.allowance:,.0f} used, £{st.remaining:,.2f} left, "
                 f"{st.days_left} days to {st.end:%d %B %Y}")
    if p.to_fill:
        typer.echo(f"  to use it all: £{p.to_fill:,.2f} a month for {len(p.dates)} months")
    if p.pace:
        typer.echo(f"  your pace so far: about £{p.pace:,.0f} a month")
    if not p.schedule:
        typer.echo("  no monthly plan set. Set one with: invterm isa-plan 300")
        return
    typer.echo(f"  your plan: £{p.monthly:,.2f} a month")
    for r in p.schedule:
        typer.echo(f"    {r['date']:%d %b %Y}  pay in £{r['pay in £']:>9,.2f}   left £{r['allowance left £']:>10,.2f}")
    typer.echo(f"  by {st.end:%d %B}: £{p.projected:,.2f} paid in" + (", the whole allowance used" if p.fills else
               f", £{p.unused:,.2f} unused (it cannot be carried over)"))


@app.command("isa-plan")
def isa_plan(monthly: float, day: int = typer.Option(None, help="Day of the month you pay in (1 to 28)")):
    """Set what you plan to pay into your ISA each month (0 clears it). Nothing is paid or bought."""
    from invterm.db.session import set_setting

    if monthly < 0 or (day is not None and not 1 <= day <= 28):
        typer.echo("The amount cannot be negative and the day must be 1 to 28.")
        raise typer.Exit(1)
    ctx, s, _ = _session_and_ds(True)
    set_setting(s, "isa_monthly_plan", float(monthly) or None)
    if day is not None:
        set_setting(s, "isa_pay_day", int(day))
    ctx.__exit__(None, None, None)
    typer.echo(f"Monthly ISA plan set to £{monthly:,.2f}." if monthly else "Monthly ISA plan cleared.")
    isa_show()


@app.command("isa-add")
def isa_add(amount: float, on: str = typer.Option(None, help="YYYY-MM-DD, default today"),
            note: str = typer.Option(None)):
    """Record a payment into your ISA (counts toward this tax year's allowance)."""
    from datetime import date as _d

    from invterm.planning.isa import isa_status, record_subscription

    ctx, s, _ = _session_and_ds(True)
    record_subscription(s, amount, _d.fromisoformat(on) if on else None, note=note)
    st = isa_status(s)
    ctx.__exit__(None, None, None)
    typer.echo(f"ISA {st.tax_year}: paid in £{st.subscribed:,.2f}, £{st.remaining:,.2f} left")


@app.command()
def thesis(ticker: str, offline: bool = typer.Option(None)):
    """Check a holding against its thesis now (the result is stored)."""
    from invterm.research.thesis import check_thesis

    ctx, s, ds = _session_and_ds(offline)
    r = check_thesis(s, ds, ticker)
    ctx.__exit__(None, None, None)
    typer.echo(f"{r.ticker}: thesis {r.status}" + (f" | {r.distance_pct:+.1f}% from review level {r.review_level:g}"
                                                   if r.distance_pct is not None else ""))
    for p in r.pillars:
        typer.echo(f"  [{p['result']:>7}] {p['label']}: {p['value']} (needs {p['op']} {p['threshold']:g})")
    for n in r.notes:
        typer.echo(f"  note: {n}")


@app.command()
def inbox(commit: str = typer.Option(None, help="File name to import after reviewing the preview"),
          account: str = typer.Option(None), mode: str = typer.Option("merge"), ack: bool = typer.Option(False),
          offline: bool = typer.Option(None)):
    """Show statements waiting in the inbox and what each would change."""
    from invterm.portfolio import inbox as ib

    ctx, s, ds = _session_and_ds(offline)
    files = ib.pending(s)
    if not files:
        typer.echo("Inbox empty.")
    for f in files:
        acct = account or f.guessed_account or "Main"
        _, d = ib.preview(s, ds, f, acct)
        typer.echo(f"{f.path.name} [{acct}]: {len(d.new)} new, {len(d.changed)} changed, {len(d.unchanged)} unchanged, "
                   f"{len(d.missing)} not in file, {d.new_transactions} new transactions")
        if commit and commit == f.path.name:
            res = ib.approve(s, ds, f, acct, mode, ack)
            typer.echo(f"  imported {len(res.imported)} holding(s)")
    ctx.__exit__(None, None, None)


@app.command("notify-test")
def notify_test():
    """Send a test message on every configured channel."""
    from invterm.alerts.notify import Message, send

    ctx, s, _ = _session_and_ds(True)
    res = send(Message("Investment terminal: test", "Test notification. Nothing was traded.",
                       "This is a test from your investment terminal. Nothing was traded.", priority=4), s=s)
    ctx.__exit__(None, None, None)
    for k, v in res.items():
        typer.echo(f"  {k}: {v}")


@app.command("telegram-setup")
def telegram_setup():
    """Find your chat with your Telegram bot, save its id to .env and send a test message."""
    from invterm.alerts.notify import Message, send_telegram, telegram_find_chat
    from invterm.config import reset_settings_cache

    st = get_settings()
    if not st.telegram_bot_token:
        typer.echo("No bot token yet: add INVTERM_TELEGRAM_BOT_TOKEN to .env first (see README, Notifications).")
        raise typer.Exit(1)
    try:
        found = telegram_find_chat(st.telegram_bot_token.get_secret_value())
    except RuntimeError as exc:
        typer.echo(str(exc))
        raise typer.Exit(1) from None
    if not found:
        typer.echo("No message found. Open your bot in Telegram, tap Start (or send it 'hi'), then run this again.")
        raise typer.Exit(1)
    chat_id, first = found
    env = Path(".env")
    lines = [ln for ln in (env.read_text().splitlines() if env.exists() else [])
             if not ln.startswith("INVTERM_TELEGRAM_CHAT_ID=")]
    env.write_text("\n".join(lines + [f"INVTERM_TELEGRAM_CHAT_ID={chat_id}"]) + "\n")
    reset_settings_cache()
    st = get_settings()
    send_telegram(Message("Investment terminal", "Telegram is connected. Alerts and the morning brief will arrive "
                          "here. Nothing was traded.", "", priority=4), False, st)
    typer.echo(f"Linked to {first or 'your'} Telegram chat and sent a test message. Restart the app to use it.")


# ----------------------------------------------------------------------------- world map feeds
@app.command("map-setup")
def map_setup(check: bool = typer.Option(False, "--check", help="Only test the map's feeds; change nothing.")):
    """Set up the World Map's free feeds: your OpenSky account (more whole-world aircraft) and the contact
    address the ship feed asks for. Then test each feed and say how many aircraft and ships it returned."""
    from invterm import config
    from invterm.terminal import worldmap as M

    if not check:
        typer.echo("World Map setup. Press Enter at any question to leave that setting as it is.\n")
        typer.echo(f"1) OpenSky Network (aircraft, whole world). Create a free account, then an API client on\n"
                   f"   {M.OPENSKY_ACCOUNT_PAGE}\n   It shows a client id and a client secret.")
        cid = typer.prompt("   Client id", default="", show_default=False).strip()
        secret = typer.prompt("   Client secret (it stays hidden)", default="", show_default=False,
                              hide_input=True).strip() if cid else ""
        typer.echo("\n2) The ship feed (Open Waters AIS) is free and needs no key, but from 2027 it asks every app\n"
                   "   for a contact address, so it can warn you before blocking anything. It is sent only to them.")
        contact = typer.prompt("   Your email or a web address", default="", show_default=False).strip()
        values, problems = M.setup_values(cid, secret, contact)
        for line in problems:
            typer.echo(line)
        if values:
            config.save_env(values)
            M.forget_opensky()
            typer.echo("\nSaved to .env: " + ", ".join(k.removeprefix("INVTERM_").lower() for k in values) + ".")
        else:
            typer.echo("\nNothing changed.")
    typer.echo("\nTesting the feeds (about 20 seconds)...")
    for line in M.check_feeds():
        typer.echo("  " + line)
    typer.echo("\nRestart the app to use the new settings. Run `invterm map-setup --check` to test again.")


# ----------------------------------------------------------------------------- AI advisor
@app.command("advisor-key")
def advisor_key():
    """Save your own Anthropic API key to .env (typed hidden), which switches the in-terminal advisor on."""
    from invterm.config import reset_settings_cache

    key = typer.prompt("Paste your Anthropic API key (it stays hidden), then press Enter", hide_input=True).strip()
    if not key.startswith("sk-ant-") or len(key) < 30:
        typer.echo("That does not look like an Anthropic key (they start with sk-ant-). Nothing was saved.")
        raise typer.Exit(1)
    root = Path(__file__).resolve().parents[1]
    env = (root / ".env") if (root / "pyproject.toml").exists() else Path(".env")
    lines = [ln for ln in (env.read_text().splitlines() if env.exists() else [])
             if not ln.startswith("INVTERM_ANTHROPIC_API_KEY=")]
    env.write_text("\n".join(lines + [f"INVTERM_ANTHROPIC_API_KEY={key}"]) + "\n")
    try:
        env.chmod(0o600)
    except OSError:
        pass
    reset_settings_cache()
    typer.echo("Saved. Restart the app, then open ASK (or type ASK and a question in the command bar). "
               "Test it now with:  invterm ask \"How is my portfolio positioned?\"")


@app.command("ask")
def ask_cmd(question: str = typer.Argument(None, help="Your question, in quotes."),
            cap: float = typer.Option(None, "--cap", help="Set the monthly spending cap in pounds."),
            status: bool = typer.Option(False, "--status", help="Show this month's advisor cost and stop.")):
    """Ask the AI advisor from the command line (uses your own Anthropic key; shows what the answer cost)."""
    from invterm.advisor import core as A

    ctx, s, ds = _session_and_ds()
    try:
        if cap is not None:
            A.save_config(s, monthly_cap_gbp=cap)
            s.commit()
        b = A.budget(s, ds)
        if status or not question:
            typer.echo(("Advisor is ON. " if A.available() else "Advisor is OFF (no key: run `invterm advisor-key`). ")
                       + b.line + f" ({A.MODEL_NAME}).")
            return
        if not A.available():
            typer.echo("The advisor is off: no Anthropic API key yet. Run `invterm advisor-key` first.")
            raise typer.Exit(1)
        try:
            ans = A.ask(s, ds, question, on_text=lambda t: typer.echo(t, nl=False))
        except A.AdvisorError as exc:
            typer.echo(str(exc))
            raise typer.Exit(1) from None
        s.commit()
        rate, _ = A.usd_to_gbp(ds)
        typer.echo(f"\n\n(about {ans.usd * rate * 100:.1f}p · {A.budget(s, ds).line})")
    finally:
        ctx.__exit__(None, None, None)


# ----------------------------------------------------------------------------- swing book
swing_app = typer.Typer(help="Swing book: pot, daily setups, held plan, journal, profit sweep. Research only; "
                             "nothing here places an order.", invoke_without_command=True)
app.add_typer(swing_app, name="swing")


def _pot(s, ds):
    from invterm.portfolio.valuation import value_portfolio
    from invterm.swing import book as B

    v = value_portfolio(s, ds)
    bk = B.get_book(s)
    return B, bk, v, B.pot_status(s, v, bk)


@swing_app.callback()
def swing_status(ctx_: typer.Context, offline: bool = typer.Option(None)):
    """Show the swing pot, open swing trades and profit due to the ISA."""
    if ctx_.invoked_subcommand is not None:
        return
    ctx, s, ds = _session_and_ds(offline)
    try:
        B, bk, v, pot = _pot(s, ds)
        typer.echo(f"Swing pot: {bk['pot_pct']:g}% of £{pot.total_portfolio:,.2f} = £{pot.pot_size:,.2f}")
        typer.echo(f"  in positions £{pot.in_positions:,.2f} | cash £{pot.cash:,.2f} | free to trade £{pot.free:,.2f}")
        typer.echo(f"  risk per trade {bk['risk_per_trade_pct']:g}% = £{pot.risk_per_trade:,.2f} | "
                   f"open {pot.open_count} of {bk['max_open']} ({pot.slots} free)")
        for t in B.open_swing_trades(s):
            typer.echo(f"  #{t.id} {t.ticker}: {t.shares:g} sh, entry {t.entry_price:,.2f}, stop "
                       f"{t.stop if t.stop is None else format(t.stop, ',.2f')}, target "
                       f"{t.target if t.target is None else format(t.target, ',.2f')}")
        for n in pot.notes:
            typer.echo(f"  note: {n}")
        sw = B.sweep_status(s, bk)
        typer.echo(f"Realised swing profit £{sw['realised_gbp']:,.2f}; {sw['sweep_pct']:g}% for the ISA = "
                   f"£{sw['earmarked_gbp']:,.2f}; moved £{sw['swept_gbp']:,.2f}; due £{sw['due_gbp']:,.2f}")
        typer.echo(B.expectation_line(B.latest_backtest(s)))
    finally:
        ctx.__exit__(None, None, None)


@swing_app.command("setups")
def swing_setups(send: bool = typer.Option(False, "--send", help="Also push the list to your phone"),
                 limit: int = typer.Option(None, help="Check only the first N tickers"),
                 offline: bool = typer.Option(None)):
    """Scan for today's swing setups: entry, stop, target and pound size for each."""
    ctx, s, ds = _session_and_ds(offline)
    try:
        B, bk, v, pot = _pot(s, ds)
        tick = B.swing_universe(s, bk)[:limit] if limit else None
        df = B.scan_setups(s, ds, bk, pot, tickers=tick)
        if not len(df):
            typer.echo("No setups today. No trade is a valid outcome.")
        for r in df.to_dict("records"):
            typer.echo(f"{r['ticker']:<9} {r['setup']:<9} entry {r['entry']:>10,.2f} stop {r['stop']:>10,.2f} "
                       f"target {r['target']:>10,.2f} {r['currency']}  plan £{r.get('size_plan_cost_gbp', 0):,.0f} "
                       f"(risk £{r.get('size_plan_risk_gbp', 0):,.0f}), cash allows £{r.get('size_cost_gbp', 0):,.0f}"
                       + (f"  earnings {r['earnings']}" if r.get("earnings") else "")
                       + ("  [already held]" if r["already_in_book"] else ""))
        typer.echo(B.expectation_line(B.latest_backtest(s)))
        if send:
            from invterm.alerts.notify import send as _send

            msg = B.setups_message(df, pot, B.latest_backtest(s))
            typer.echo("sent: " + (", ".join(f"{k} {v_}" for k, v_ in _send(msg, s=s).items()) if msg else "nothing to send"))
    finally:
        ctx.__exit__(None, None, None)


@swing_app.command("plan")
def swing_plan(ticker: str, offline: bool = typer.Option(None)):
    """Stop and take-profit plan for a holding in the swing book (e.g. GOOGL)."""
    ctx, s, ds = _session_and_ds(offline)
    try:
        B, bk, v, pot = _pot(s, ds)
        p = B.held_plan(s, ds, ticker, bk, v)
        if p is None:
            typer.echo(f"No price history for {ticker.upper()}.")
            raise typer.Exit(1)
        typer.echo(f"{p['ticker']} {p['price']:,.2f} {p['currency']} | {p['shares']:g} shares, about £{p['value_gbp']:,.0f}")
        for line in p["steps"]:
            typer.echo(f"  - {line}")
        if not p["adopted"]:
            typer.echo(f"  To track it and get alerts: invterm swing adopt {p['ticker']}")
    finally:
        ctx.__exit__(None, None, None)


@swing_app.command("adopt")
def swing_adopt(ticker: str, offline: bool = typer.Option(None)):
    """Move a holding into the swing book with a stop and target, so alerts watch it."""
    from invterm.trades.service import TradeError

    ctx, s, ds = _session_and_ds(offline)
    try:
        from invterm.swing import book as B

        t = B.adopt_holding(s, ds, ticker)
        typer.echo(f"swing trade #{t.id}: {t.ticker} {t.shares:g} sh at {t.entry_price:,.2f}, stop {t.stop:,.2f}, "
                   f"target {t.target:,.2f}. Alerts are checked every 30 minutes on weekdays.")
    except TradeError as exc:
        typer.echo(f"Not done: {exc}")
        raise typer.Exit(1) from None
    finally:
        ctx.__exit__(None, None, None)


@swing_app.command("open")
def swing_open(ticker: str, shares: float, price: float, stop: float, target: float = typer.Option(None),
               fee: float = typer.Option(0.0), offline: bool = typer.Option(None)):
    """Record a swing trade you placed at Revolut (also record the purchase with `invterm buy`)."""
    from datetime import date as _d

    from invterm.swing import book as B
    from invterm.trades.service import TradeError, open_trade

    ctx, s, ds = _session_and_ds(offline)
    try:
        q = ds.get_quote(ticker.upper())
        ccy = q.currency or "USD"
        r = price - stop
        tgt = target if target else price + B.get_book(s)["rules"]["target_r"] * r
        t = open_trade(s, "actual", ticker, "swing", _d.today(), price, shares, ccy, stop=stop, target=tgt, fees=fee,
                       entry_fx_to_base=B._fx(ds, ccy))
        typer.echo(f"swing trade #{t.id}: {t.ticker} {shares:g} sh at {price:,.2f}, stop {stop:,.2f}, target {tgt:,.2f}")
    except TradeError as exc:
        typer.echo(f"Not done: {exc}")
        raise typer.Exit(1) from None
    finally:
        ctx.__exit__(None, None, None)


@swing_app.command("stop")
def swing_stop(trade_id: int, new_stop: float, reason: str = typer.Option("trailing rule")):
    """Raise the stop on an open swing trade (lowering it needs a written --reason)."""
    from invterm.db import models as m
    from invterm.trades.service import TradeError, move_stop

    ctx, s, _ = _session_and_ds(True)
    try:
        t = s.get(m.ActualTrade, trade_id)
        if t is None:
            typer.echo(f"No trade #{trade_id}.")
            raise typer.Exit(1)
        move_stop(s, t, new_stop, reason)
        typer.echo(f"#{t.id} {t.ticker} stop is now {new_stop:,.2f}")
    except TradeError as exc:
        typer.echo(f"Not done: {exc}")
        raise typer.Exit(1) from None
    finally:
        ctx.__exit__(None, None, None)


@swing_app.command("close")
def swing_close(trade_id: int, price: float, reason: str = typer.Option("manual"), fee: float = typer.Option(0.0),
                offline: bool = typer.Option(None)):
    """Record that you sold a swing trade at Revolut. Updates the journal and the ISA sweep."""
    from datetime import date as _d

    from invterm.db import models as m
    from invterm.swing import book as B
    from invterm.trades.service import TradeError, close_trade

    ctx, s, ds = _session_and_ds(offline)
    try:
        t = s.get(m.ActualTrade, trade_id)
        if t is None:
            typer.echo(f"No trade #{trade_id}.")
            raise typer.Exit(1)
        close_trade(s, t, _d.today(), price, reason, exit_fx_to_base=B._fx(ds, t.currency), extra_fees=fee)
        pl = (price - t.entry_price) * t.shares - (t.fees or 0)
        typer.echo(f"#{t.id} {t.ticker} closed at {price:,.2f}: {pl:+,.2f} {t.currency}")
        sw = B.sweep_status(s)
        typer.echo(f"Realised swing profit £{sw['realised_gbp']:,.2f}; due to the ISA £{sw['due_gbp']:,.2f}")
        typer.echo("Also remove or reduce the holding so the portfolio matches Revolut (import the new statement).")
    except TradeError as exc:
        typer.echo(f"Not done: {exc}")
        raise typer.Exit(1) from None
    finally:
        ctx.__exit__(None, None, None)


@swing_app.command("sweep")
def swing_sweep(amount: float, note: str = typer.Option("")):
    """Record swing profit you moved into the ISA core."""
    from invterm.swing import book as B

    ctx, s, _ = _session_and_ds(True)
    try:
        B.record_sweep(s, amount, note)
        sw = B.sweep_status(s)
        typer.echo(f"Recorded £{amount:,.2f}. Moved so far £{sw['swept_gbp']:,.2f}; still due £{sw['due_gbp']:,.2f}")
    finally:
        ctx.__exit__(None, None, None)


@swing_app.command("set")
def swing_set(key: str, value: str):
    """Change a swing setting, e.g. `invterm swing set pot_pct 50` or `invterm swing set swing_tickers GOOGL`."""
    from invterm.swing import book as B

    ctx, s, _ = _session_and_ds(True)
    try:
        if "." in key:
            grp, sub = key.split(".", 1)
            bk = B.update_book(s, **{grp: {sub: value}})
            typer.echo(f"{key} = {bk[grp][sub]}")
        else:
            bk = B.update_book(s, **{key: value})
            typer.echo(f"{key} = {bk[key]}")
    except ValueError as exc:
        typer.echo(f"Not changed: {exc}")
        raise typer.Exit(1) from None
    finally:
        ctx.__exit__(None, None, None)


@swing_app.command("settings")
def swing_settings():
    """List the swing settings."""
    from invterm.swing import book as B

    ctx, s, _ = _session_and_ds(True)
    try:
        for k, v in B.get_book(s).items():
            typer.echo(f"{k}: {v}")
    finally:
        ctx.__exit__(None, None, None)


@swing_app.command("backtest")
def swing_backtest(years: float = typer.Option(3.0), limit: int = typer.Option(None, help="First N tickers only"),
                   offline: bool = typer.Option(None)):
    """Test the live swing rules on the past with costs. Takes a few minutes the first time."""
    from invterm.swing import book as B

    ctx, s, ds = _session_and_ds(offline)
    try:
        bk = B.get_book(s)
        tick = B.swing_universe(s, bk)[:limit] if limit else None
        r = B.run_book_backtest(s, ds, years, bk, tick)
        typer.echo(B.expectation_line(r))
        for h, st in r["halves"].items():
            typer.echo(f"  {h}: {st.get('trades', 0)} trades, {st.get('win_rate_pct', 0)}% winners, "
                       f"{st.get('total_return_pct', 0):+}% total")
        bc = r["before_costs"]
        typer.echo(f"  before costs: {bc.get('total_return_pct', 0):+}% total vs {r['stats'].get('total_return_pct', 0):+}% after")
        for n in r["notes"]:
            typer.echo(f"  note: {n}")
    finally:
        ctx.__exit__(None, None, None)


@app.command()
def watch():
    """Check insider trades, analyst changes and dividend dates for your single shares now, and push what is new."""
    from invterm.alerts.watchers import run_watchers, single_stocks

    from sqlalchemy import select as _select

    from invterm.db import models as m

    ctx, s, ds = _session_and_ds()
    try:
        names = single_stocks(s)
        typer.echo(f"Watching: {', '.join(names) or 'no single shares held'}")
        typer.echo(run_watchers(s, ds))
        for a in s.scalars(_select(m.AlertEvent).where(m.AlertEvent.kind.in_(("insider", "analyst", "ex_dividend",
                                                                             "dividend_paid")))
                           .order_by(m.AlertEvent.created_at.desc()).limit(6)):
            typer.echo(f"  [{a.created_at:%d %b %H:%M}] {a.message}")
    except BaseException as exc:
        ctx.__exit__(type(exc), exc, exc.__traceback__)
        raise
    ctx.__exit__(None, None, None)


@app.command()
def backup():
    from invterm.db.backup import backup_database

    typer.echo(f"Backup written: {backup_database()}")


LOCKED_MESSAGE = ("The database is busy, probably because the app is open in another window. "
                  "Stop the app (Ctrl+C in its window) or wait a moment, then run the command again. "
                  "Nothing was changed.")


def main() -> None:
    """Entry point: a locked database is explained in one line instead of a stack trace."""
    from sqlalchemy.exc import OperationalError

    try:
        app()
    except OperationalError as exc:
        if "locked" not in str(exc).lower():
            raise
        typer.echo(LOCKED_MESSAGE, err=True)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
