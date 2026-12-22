"""Holdings & Import (HOLD): holdings table, manual entry, file import with validation preview."""
from __future__ import annotations

import io
from datetime import date

import pandas as pd
import streamlit as st

from invterm.app import ui
from invterm.app.common import banner, data, db, money, safe_upload_name, setup_page
from invterm.defaults import ALLOCATION_CATEGORIES, SUPPORTED_CURRENCIES
from invterm.portfolio import service as ps
from invterm.portfolio.importers import ocr_image, parse_file, parse_screenshot_text
from invterm.portfolio.validation import validate
from invterm.portfolio.valuation import value_portfolio

SEV_ICON = {"error": "⛔", "warning": "⚠️", "info": "ℹ️"}


def render():
    setup_page("Holdings & Import")
    with data() as (s, ds):
        v = value_portfolio(s, ds)
        latest = _latest_recs(s)
    base = v.base_currency
    st.caption("The record the app works from: what you hold, in which account and at what cost. Bring in a "
               "Revolut statement or correct a line here. Totals, today's change and the charts are on My "
               "Portfolio (OVER).")
    for i in v.issues:
        banner(i, "stale")
    if len(v.holdings):
        df = v.holdings.copy()
        df["latest_rec"] = df["ticker"].map(latest)
        df["account"] = df["account"].replace({"Stocks & Shares ISA": "ISA", "General Investment": "GIA"})
        show = df[["ticker", "name", "account", "shares", "avg_price", "price", "currency", "day_change_pct",
                   "value_base", "allocation_pct", "unrealised_pl", "return_pct", "category", "timeframe",
                   "latest_rec", "price_source"]].sort_values("value_base", ascending=False, na_position="last")
        st.dataframe(
            show, hide_index=True, width="stretch",
            column_config={
                "ticker": st.column_config.TextColumn("Ticker", pinned=True),
                "name": st.column_config.TextColumn("Holding", width="medium"), "account": "Account",
                "shares": st.column_config.NumberColumn("Shares", format="%.4f"),
                "avg_price": st.column_config.NumberColumn("Avg price", format="%.2f"),
                "price": st.column_config.NumberColumn("Price", format="%.2f"), "currency": "Ccy",
                "day_change_pct": st.column_config.NumberColumn("Today %", format="%.2f%%"),
                "value_base": st.column_config.NumberColumn(f"Value {base}", format="£%.2f" if base == "GBP" else "%.2f"),
                "allocation_pct": st.column_config.NumberColumn("Weight", format="%.1f%%"),
                "unrealised_pl": st.column_config.NumberColumn("P/L (own ccy)", format="%.2f",
                                                               help="Gain or loss in the currency the holding trades in, "
                                                                    "as your broker shows it."),
                "return_pct": st.column_config.NumberColumn("Return %", format="%.1f%%"),
                "category": "Category", "timeframe": "Timeframe", "latest_rec": "Latest rating",
                "price_source": st.column_config.TextColumn("Price source / time", width="medium"),
            })
        fx_bits = ", ".join(f"{k}→{base} {d['rate']:.4f} (rate of {d.get('date', '?')})" for k, d in v.fx_used.items()
                            if d.get("rate") and k != base)
        st.caption("Avg price, price and P/L are in each holding's own currency, as your broker shows them. "
                   f"Value and weight are in {base}" + (f" at {fx_bits}." if fx_bits else "."))
    else:
        st.info("No holdings yet. Add them below or run onboarding.")

    t1, t2, t6, t3, t4, t5 = st.tabs(["Import file", "Statement inbox", "Buy history", "Add / edit holding",
                                      "Edit categories & theses", "Cash"])
    with t6:
        _buy_history()
    with t5:
        _cash_form()
    with t2:
        _inbox()
    with t1:
        import_widget("pf")
    with t3:
        manual_entry_form("pf")
        _remove_form()
    with t4:
        _edit_table()


def _buy_history():
    """When each holding was bought: what is recorded, what is missing, and a form to add a past purchase."""
    from datetime import datetime, time
    from zoneinfo import ZoneInfo

    from invterm.portfolio import history as hist

    with db() as s:
        cov, trades = hist.coverage_frame(s), hist.trades_frame(s)
        held = [(h.ticker, h.account, h.currency) for h in ps.active_holdings(s)]
    if not held:
        st.info("Add your holdings first.")
        return
    done = len(cov) and (cov["status"] == "complete").all()
    st.caption("Tell the app when you bought and it can show what you really made: the performance chart replays "
               "each purchase, shows the money you put in, and compares it with the same money in the S&P 500 on "
               "the same days. Recording a past purchase here does not change your shares or average price.")
    if done:
        st.success("Every share has a recorded purchase. The performance chart now replays your real buying.")
    ui.table(cov.assign(**{"first purchase": [f"{d:%d %b %Y}" if d else None for d in cov["first purchase"]]}),
             dp={"shares held": 6, "shares with a purchase recorded": 6}, key="bh_cov")
    st.markdown("**Add a Revolut statement** · the quick way")
    st.caption("In Revolut: Invest, More, Documents, Stocks, Account statement, from before your first purchase to "
               "today, as CSV or Excel. Do the same for the ISA. Drop the files here. The buys and sells are added "
               "and each holding the statement covers is set to match it: the shares, and Revolut's average price "
               "(fee left out). Nothing is counted twice. A Revolut crypto statement (Crypto, the coin, ..., "
               "Statement) also works: the coins go into a Crypto account, less the fee Revolut takes out of them.")
    ups = st.file_uploader("Revolut account statements", type=["csv", "xlsx", "xls"], accept_multiple_files=True,
                           key="bh_files", label_visibility="collapsed")
    if ups and st.button(f"Bring in {'this statement' if len(ups) == 1 else 'these statements'}",
                         type="primary", key="bh_import"):
        from invterm.portfolio import crypto
        from invterm.portfolio.importers import parse_file

        results = []
        for up in ups:
            try:
                parse = parse_file(io.BytesIO(up.getvalue()), safe_upload_name(up.name))
                if parse.source_type == crypto.SOURCE:
                    with db() as s:
                        results.append(("ok", crypto.import_crypto(s, parse)))
                    continue
                if parse.source_type != hist.STATEMENT:
                    raise ValueError("this is not a Revolut account statement")
                with data() as (s, ds):
                    results.append(("ok", hist.import_statement(s, ds, parse)))
            except Exception as exc:  # noqa: BLE001 - one bad file must not stop the others
                results.append(("bad", f"{up.name}: not added ({exc})."))
        ui.clear_drill_cache()
        st.session_state["bh_results"] = results
        st.rerun()
    for kind, r in st.session_state.pop("bh_results", []):
        if kind == "ok":
            st.success(r.text + (" " + " ".join(r.notes) if r.notes else ""))
        else:
            st.error(r)
    with st.form("bh_add", clear_on_submit=True):
        st.markdown("**Or add one past purchase by hand** · one row per buy, as Revolut lists it")
        c = st.columns([1.5, 1, 1, 1, 1])
        pick = c[0].selectbox("Holding", range(len(held)), format_func=lambda i: f"{held[i][0]} · {held[i][1]}")
        on = c[1].date_input("Day you bought", value=None, max_value=date.today(), format="DD/MM/YYYY")
        shares = c[2].number_input("Shares bought", min_value=0.0, format="%.8f")
        price = c[3].number_input("Price per share", min_value=0.0, format="%.4f",
                                  help="In the currency the share trades in (dollars for a US share).")
        fee = c[4].number_input("Fee (optional)", min_value=0.0, format="%.2f")
        paid = st.number_input("Total it cost you in pounds (optional, for a US share)", min_value=0.0, format="%.2f",
                               help="If Revolut shows the pounds taken for a dollar purchase, enter it and the app "
                                    "uses the exchange rate you actually got.")
        if st.form_submit_button("Record purchase", type="primary"):
            if on is None or shares <= 0 or price <= 0:
                st.error("The day, the shares and the price are all needed.")
            else:
                ticker, acct, ccy = held[pick]
                when = datetime.combine(on, time(12), tzinfo=ZoneInfo("Europe/London"))
                with db() as s:
                    new = hist.record_past_trade(s, ticker, shares, price, ccy, acct, when, fee,
                                                 paid_base=paid if paid and ccy != "GBP" else None)
                ui.clear_drill_cache()
                (st.success if new else st.warning)(
                    f"Recorded {shares:g} {ticker} bought on {on:%d %b %Y}." if new
                    else "That purchase was already recorded, so nothing changed.")
                st.rerun()
    if len(trades):
        st.markdown("**Purchases recorded**")
        show = trades.assign(shares=trades["quantity"].abs(),
                             what=["bought" if q > 0 else "sold" for q in trades["quantity"]])
        show = show.assign(date=[f"{d:%d %b %Y}" for d in show["date"]],
                           source=show["source"].replace({hist.SOURCE: "typed in here", "manual": "recorded by you",
                                                          hist.STATEMENT: "Revolut statement",
                                                          "revolut_crypto": "Revolut crypto statement"}))
        ui.table(show[["id", "date", "what", "ticker", "account", "shares", "price", "currency", "fees", "source"]],
                 dp={"id": 0, "shares": 6, "price": 4}, key="bh_trades",
                 column_config={"id": st.column_config.Column("#", width="small")})
        mine = trades[trades["source"] == hist.SOURCE]
        if len(mine):
            c = st.columns([2, 1, 3])
            gone = c[0].selectbox("Remove one typed wrongly", list(mine["id"]), index=None, key="bh_gone",
                                  format_func=lambda i: "#{} · {:%d %b %Y} · {:g} {}".format(
                                      i, *mine[mine["id"] == i][["date", "quantity", "ticker"]].iloc[0]))
            if c[1].button("Remove", key="bh_rm", disabled=gone is None):
                with db() as s:
                    hist.remove_past_trade(s, int(gone))
                ui.clear_drill_cache()
                st.rerun()


def _latest_recs(s) -> dict:
    from sqlalchemy import select

    from invterm.db import models as m

    out = {}
    for r in s.scalars(select(m.Recommendation).order_by(m.Recommendation.created_at)):
        out[r.ticker] = r.portfolio_action or r.label
    return out


def manual_entry_form(key: str):
    with st.form(f"manual_{key}", clear_on_submit=True):
        c = st.columns(4)
        ticker = c[0].text_input("Ticker (Yahoo style, e.g. AAPL, VOD.L, SAP.DE)")
        shares = c[1].number_input("Shares", min_value=0.0, step=1.0, format="%.6f")
        avg = c[2].number_input("Average purchase price (0 = unknown)", min_value=0.0, format="%.4f")
        ccy = c[3].selectbox("Trading currency", SUPPORTED_CURRENCIES)
        with db() as s:
            accts = ps.known_accounts(s)
        acct = st.selectbox("Account", accts, key=f"acct_{key}",
                            help="Saving a ticker that is already in this account replaces its shares and average")
        name = st.text_input("Name (optional, e.g. Alphabet)", key=f"name_{key}")
        c2 = st.columns(3)
        cat = c2[0].selectbox("Category (blank = let the terminal suggest)", [""] + ALLOCATION_CATEGORIES)
        tf = c2[1].selectbox("Timeframe", ["", "Swing (days–weeks)", "Medium (months)", "Long-term (years)"])
        mv = c2[2].number_input("Current value shown in Revolut (optional)", min_value=0.0, format="%.2f")
        thesis = st.text_area("Investment thesis (optional)", height=70)
        if st.form_submit_button("Validate and save", type="primary"):
            if not ticker or shares <= 0:
                st.error("Ticker and a positive share count are required.")
                return
            import pandas as _pd

            from invterm.portfolio.importers import parse_holdings_table

            df = _pd.DataFrame([{"ticker": ticker, "shares": shares, "avg price": avg or None, "currency": ccy,
                                 "market value": mv or None}])
            with data() as (s, ds):
                pv = validate(parse_holdings_table(df, "manual"), ds, {h.ticker for h in ps.active_holdings(s)})
            if pv.blocked_rows():
                for i in pv.issues:
                    if i.severity == "error":
                        st.error(i.message)
                return
            for i in pv.issues:
                if i.severity == "warning":
                    st.warning(i.message)
            with db() as s:
                elsewhere = [h.account for h in ps.active_holdings(s)
                             if h.ticker == ticker.strip().upper() and h.account != acct]
                h = ps.add_or_update_holding(s, ticker, shares, ccy, avg or None, name=name or None,
                                             category=cat or None, timeframe=tf or None, thesis=thesis or None,
                                             declared_market_value=mv or None, account=acct)
                st.success(f"Saved {h.ticker} in {acct}.")
            if elsewhere:
                st.warning(f"{h.ticker} is also held in {', '.join(elsewhere)}. If this was meant to update that "
                           "position, remove this one below (Remove a holding) and save it in the right account.")


def import_widget(key: str):
    up = st.file_uploader("Revolut statement CSV, holdings CSV/Excel, or a screenshot",
                          type=["csv", "xlsx", "xls", "png", "jpg", "jpeg"], key=f"up_{key}")
    if up is None:
        st.caption("Revolut: Invest → ⋯ → Documents → Account statement → Excel/CSV. "
                   "Never share your Revolut password or codes with any app, including this one.")
        return
    try:
        if up.type and up.type.startswith("image"):
            text = ocr_image(io.BytesIO(up.getvalue()))
            parsed = parse_screenshot_text(text)
        else:
            parsed = parse_file(io.BytesIO(up.getvalue()), up.name)
    except Exception as exc:  # noqa: BLE001
        st.error(f"Could not read the file: {exc}")
        return
    with data() as (s, ds):
        pv = validate(parsed, ds, {h.ticker for h in ps.active_holdings(s)})
    st.markdown(f"**Preview** · {parsed.source_type} · {len(parsed.rows)} row(s) · "
                f"{pv.counts['error']} error(s), {pv.counts['warning']} warning(s). Nothing is saved yet.")
    if parsed.source_type == "revolut_statement":
        st.caption(f"{len(parsed.transactions)} transactions read. Realised P/L in file: "
                   + ", ".join(f"{money(v, k)}" for k, v in parsed.realised_pl.items()))
    prev = pd.DataFrame([{**{k: r.to_dict()[k] for k in ("row_no", "ticker", "name", "shares", "avg_price",
                                                           "currency", "market_value")},
                          "live price": pv.live_prices.get(r.ticker or "", {}).get("price"),
                          "issues": " | ".join(f"{SEV_ICON[i.severity]} {i.message}" for i in pv.issues_for(r.row_no))}
                         for r in pv.rows])
    edited = st.data_editor(prev, hide_index=True, width="stretch", key=f"ed_{key}",
                            disabled=["row_no", "live price", "issues"])
    for i in pv.issues:
        if i.row_no is None:
            st.caption(f"{SEV_ICON[i.severity]} {i.message}")
    sugg = [i for i in pv.issues if i.suggestion]
    accepted = set()
    if sugg:
        st.markdown("**Suggested corrections** (applied only if ticked)")
        for i in sugg:
            if st.checkbox(f"Row {i.row_no} {i.ticker}: set {i.suggestion}", key=f"sg_{key}_{i.row_no}_{i.code}"):
                accepted.add((i.row_no, i.code))
    edits = {}
    for _, er in edited.iterrows():
        orig = next(r for r in pv.rows if r.row_no == er["row_no"])
        diff = {}
        for f in ("ticker", "name", "shares", "avg_price", "currency", "market_value"):
            ov, nv = getattr(orig, f), er[f]
            if not (pd.isna(nv) and ov is None) and nv != ov:
                diff[f] = None if pd.isna(nv) else (str(nv).upper() if f in ("ticker", "currency") else nv)
        if diff:
            edits[int(er["row_no"])] = diff
    c = st.columns(4)
    mode = c[0].radio("Mode", ["merge", "replace"], horizontal=True, key=f"mode_{key}",
                      help="merge keeps holdings not in the file; replace closes them")
    ack = c[1].checkbox("I have reviewed the warnings", key=f"ack_{key}")
    cash = c[2].checkbox("Also import cash balances from this file", key=f"cash_{key}",
                         disabled=not parsed.cash_by_currency)
    if edits:
        st.caption(f"Your edits to {len(edits)} row(s) will be re-validated on import.")
    if c[3].button("Import", type="primary", key=f"go_{key}", disabled=bool(pv.counts["warning"]) and not ack):
        if edits:  # re-validate edited rows so edits can't bypass checks
            for rn, d in edits.items():
                r = next(r for r in parsed.rows if r.row_no == rn)
                for f, val in d.items():
                    setattr(r, f, val)
            with data() as (s, ds):
                pv = validate(parsed, ds, {h.ticker for h in ps.active_holdings(s)})
            if pv.blocked_rows() & set(edits):
                st.error("Some edited rows still have errors; fix them and try again.")
                return
        with db() as s:
            res = ps.commit_preview(s, pv, mode=mode, acknowledge_warnings=True, accepted_suggestions=accepted,
                                    filename=up.name, import_cash=cash)
        st.success(f"Imported {len(res.imported)} holding(s): {', '.join(res.imported)}")
        if res.skipped:
            st.warning("Skipped: " + "; ".join(f"{t}: {why}" for t, why in res.skipped))


def _edit_table():
    with db() as s:
        rows = [{"id": h.id, "ticker": h.ticker, "category": h.category, "timeframe": h.timeframe,
                 "thesis": h.thesis} for h in ps.active_holdings(s)]
    if not rows:
        return
    df = pd.DataFrame(rows)
    ed = st.data_editor(df, hide_index=True, width="stretch", disabled=["id", "ticker"],
                        column_config={"category": st.column_config.SelectboxColumn(options=ALLOCATION_CATEGORIES)})
    if st.button("Save changes"):
        with db() as s:
            from invterm.db import models as m

            for _, r in ed.iterrows():
                h = s.get(m.Holding, int(r["id"]))
                if h.category != r["category"]:
                    h.category, h.category_source = r["category"], "user"
                h.timeframe = r["timeframe"] or None
                h.thesis = r["thesis"] or None
        st.success("Saved.")


def _cash_form():
    with db() as s:
        from sqlalchemy import select

        from invterm.db import models as m

        for c in s.scalars(select(m.CashBalance)):
            st.write(f"{c.account} · {c.currency}: {money(c.amount, c.currency)} "
                     f"(as of {c.as_of:%Y-%m-%d}, {c.source})")
    with st.form("cash"):
        c0, c1, c2 = st.columns(3)
        acct = c0.text_input("Account", value="Main", help="e.g. General Investment, Stocks & Shares ISA")
        ccy = c1.selectbox("Currency", SUPPORTED_CURRENCIES)
        amt = c2.number_input("Amount", min_value=0.0, step=10.0, format="%.2f")
        if st.form_submit_button("Set cash balance"):
            with db() as s:
                ps.set_cash(s, ccy, amt, account=acct or "Main")
            st.success("Saved.")


def _inbox():
    from invterm.config import get_settings
    from invterm.portfolio import inbox as ib
    from invterm.portfolio.service import known_accounts

    folder = get_settings().statement_inbox
    st.caption(f"Save each Revolut statement (Invest → ⋯ → Documents → Account statement → Excel/CSV) or a holdings "
               f"export into this folder: `{folder}`. Put 'ISA' or 'GIA' in the file name and the account is "
               "picked for you. You see exactly what changed before anything is saved.")
    up = st.file_uploader("…or drop a file here to add it to the inbox", type=["csv", "xlsx", "xls"], key="inbox_up")
    if up is not None:
        folder.mkdir(parents=True, exist_ok=True)
        safe = safe_upload_name(up.name)  # the browser supplies the name: keep only a plain file name
        (folder / safe).write_bytes(up.getvalue())
        st.success(f"Added {safe}.")
    with db() as s:
        files = ib.pending(s)
        accounts = known_accounts(s)
    if not files:
        st.info("Nothing waiting. New files are also picked up by the daily job, which sends you an alert.")
        return
    for f in files:
        with st.container(border=True):
            st.markdown(f"**{f.path.name}**")
            opts = accounts + ([f.guessed_account] if f.guessed_account and f.guessed_account not in accounts else [])
            acct = st.selectbox("Account this file belongs to", opts,
                                index=opts.index(f.guessed_account) if f.guessed_account in opts else 0,
                                key=f"ib_acct_{f.digest}")
            try:
                with data() as (s, ds):
                    pv, d = ib.preview(s, ds, f, acct)
            except Exception as exc:  # noqa: BLE001
                st.error(f"Could not read this file: {exc}")
                if st.button("Dismiss", key=f"ib_dis_{f.digest}"):
                    with db() as s:
                        ib.dismiss(s, f)
                    st.rerun()
                continue
            c = st.columns(5)
            c[0].metric("New holdings", len(d.new))
            c[1].metric("Changed", len(d.changed))
            c[2].metric("Unchanged", len(d.unchanged))
            c[3].metric("Not in file", len(d.missing))
            c[4].metric("New transactions", d.new_transactions,
                        help=f"{d.known_transactions} already recorded are skipped")
            if d.new:
                st.markdown("New: " + ", ".join(f"{x['ticker']} {x['shares']:g}" for x in d.new))
            if d.changed:
                st.dataframe(pd.DataFrame(d.changed), hide_index=True, width="stretch")
            if d.missing:
                st.caption("In your records but not in this file: " + ", ".join(x["ticker"] for x in d.missing))
            for i in pv.issues:
                st.caption(f"[{i.severity}] {('row ' + str(i.row_no) + ': ') if i.row_no else ''}{i.message}")
            for n in d.notes:
                st.caption("• " + n)
            a = st.columns([2, 2, 1, 1])
            mode = a[0].radio("Holdings not in the file", ["merge", "replace"], key=f"ib_mode_{f.digest}",
                              format_func={"merge": "keep them", "replace": "mark as sold"}.get, horizontal=True)
            ack = a[1].checkbox(f"I've checked the {pv.counts['warning']} warning(s)", key=f"ib_ack_{f.digest}",
                                disabled=pv.counts["warning"] == 0)
            if a[2].button("Import", type="primary", key=f"ib_ok_{f.digest}", disabled=not d.has_changes):
                try:
                    with data() as (s, ds):
                        res = ib.approve(s, ds, f, acct, mode, ack or pv.counts["warning"] == 0)
                    st.success(f"Imported {len(res.imported)} holding(s).")
                    st.rerun()
                except Exception as exc:  # noqa: BLE001
                    st.error(str(exc))
            if a[3].button("Dismiss", key=f"ib_dis_{f.digest}"):
                with db() as s:
                    ib.dismiss(s, f)
                st.rerun()


def _remove_form():
    with db() as s:
        rows = [(h.id, f"{h.ticker} · {h.account} · {h.shares:g} shares" + ("" if h.name else " · no name"))
                for h in ps.active_holdings(s)]
    if not rows:
        return
    st.markdown("**Remove a holding**")
    st.caption("For a position entered by mistake or a duplicate. It disappears from your portfolio but stays in "
               "the history. Nothing is sold.")
    with st.form("remove_holding"):
        pick = st.selectbox("Holding", [r[0] for r in rows], format_func=dict(rows).get)
        sure = st.checkbox("Yes, remove it")
        if st.form_submit_button("Remove") and sure:
            with db() as s:
                from invterm.db import models as m

                h = s.get(m.Holding, pick)
                h.is_active = False
            st.success("Removed.")
            st.rerun()
