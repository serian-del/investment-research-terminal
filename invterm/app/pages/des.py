"""DES · Security Research: one page per stock or fund. Price, the terminal's verdict, chart, key facts,
analysts and news, with the full detail window (every tab) and the AI advisor one click away."""
from __future__ import annotations

import time

import pandas as pd
import streamlit as st

from invterm.app import ui
from invterm.app.common import PAGE_REGISTRY, data, db, pill
from invterm.app.pages import terminal as T
from invterm.providers.markets import is_plausible_ticker
from invterm.research.verdict import verdict

VERDICT_TTL = 15 * 60


def _analysis(ticker: str, force: bool = False, quote_type: str | None = None) -> dict | None:
    """The scores behind the verdict, kept for 15 minutes per ticker (an analysis downloads a lot)."""
    cache = st.session_state.setdefault("_des_cache", {})
    hit = cache.get(ticker)
    if hit and not force and time.time() - hit["at"] < VERDICT_TTL:
        return hit
    from invterm.portfolio.service import active_holdings
    from invterm.providers.markets import is_fund
    from invterm.research.analyzer import analyze
    from invterm.research.screener import analysis_row
    from invterm.swing import book as B

    try:
        with data() as (s, ds), st.spinner(f"Scoring {ticker}…"):
            sa = analyze(s, ds, ticker, persist=False, held_tickers={h.ticker for h in active_holdings(s)})
            row = analysis_row(sa, ds)
            exp = B.expectation_line(B.latest_backtest(s))
            fund = (quote_type or "").upper() in ("ETF", "MUTUALFUND") or is_fund(sa.name, quote_type)
            out = {"at": time.time(), "row": row, "expectation": exp, "fund": fund, "errors": list(sa.errors[:3]),
                   "evidence": list(sa.lt_score.evidence[:4]) if sa.lt_score else [],
                   "weaknesses": list(sa.lt_score.weaknesses[:4]) if sa.lt_score else [],
                   "notes": list(sa.data_notes[:3]), "analysed_at": sa.analysed_at}
    except Exception as exc:  # noqa: BLE001 - the page still shows price, chart and news without a verdict
        out = {"at": time.time(), "row": None, "errors": [f"{type(exc).__name__}: {exc}"]}
    cache[ticker] = out
    return out


def verdict_panel(ticker: str, quote_type: str | None = None):
    a, b = st.columns([6, 1], vertical_alignment="center")
    force = b.button("Re-score", key="des_rescore", width="stretch", help="Fetch fresh data and score again.")
    an = _analysis(ticker, force, quote_type)
    with a:
        ui.panel_head("THE TERMINAL'S VERDICT · rules and models, not a person",
                      right=f"scored {max(0, int((time.time() - an['at']) / 60))} min ago")
    if not an or not an.get("row"):
        st.info("No verdict: the scores could not be computed for this security"
                + (f" ({'; '.join(an['errors'])})" if an and an.get("errors") else "") + ".")
        return None
    v = verdict(an["row"], an.get("expectation"), an.get("fund", False))
    lis = "".join(f"<li>{ui.esc(x)}</li>" for x in v["lines"])
    cav = "".join(f'<li class="mu">{ui.esc(x)}</li>' for x in v["caveats"])
    label = an["row"].get("lt_label") if v["stance"] not in ("FUND", "NO VIEW") else None
    st.markdown(f'<div class="verdict"><div class="head">{pill(label) if label else ""} {ui.esc(v["headline"])}</div>'
                f'<ul>{lis}{cav}</ul></div>', unsafe_allow_html=True)
    st.session_state.setdefault("_screen_notes", {})["des"] = (
        [f"The terminal's own verdict on {ticker}: {v['headline']}"] + [f"- {x}" for x in v["lines"] + v["caveats"]]
        + ([] if an.get("fund") else [f"- For: {x}" for x in an.get("evidence", [])]
           + [f"- Against: {x}" for x in an.get("weaknesses", [])]))
    if an.get("fund"):
        an = {**an, "evidence": [], "weaknesses": []}
    if an.get("evidence") or an.get("weaknesses"):
        c1, c2 = st.columns(2)
        with c1:
            ui.panel_head("FOR")
            st.markdown("\n".join(f"- {x}" for x in an["evidence"]) or "Nothing stands out.")
        with c2:
            ui.panel_head("AGAINST")
            st.markdown("\n".join(f"- {x}" for x in an["weaknesses"]) or "Nothing stands out.")
    return v


def _dates(ticker: str):
    """This security's own calendar, on its own page: next earnings, dividend dates and your own dates for it."""
    from datetime import date

    from invterm.research import calendar as cal

    today = date.today()
    with db() as s:
        info = cal.key_dates(ticker, s, today)
    rows = ui.key_dates_rows(info, today, 5)
    if rows:
        st.markdown(ui.kv(rows), unsafe_allow_html=True)
    else:
        st.caption(info["note"])
    if info["past"]:
        p = info["past"][0]
        beat = p["surprise_pct"]
        st.caption(f"Last report {p['date']:%d %b %Y}: {p['reported']:.2f} a share"
                   + (f" against {p['expected']:.2f} expected" if p["expected"] is not None else "")
                   + (f" ({beat:+.1f}%)." if beat is not None else "."))
    if st.button("All key dates and past reports", key="des_dates", width="stretch"):
        ui.request_open("security", ticker, "Key dates")
        st.rerun()


def _facts(inf: dict, q: dict) -> list[tuple[str, str]]:
    g = inf.get
    pc = lambda v: "—" if v is None else f"{v * 100:+.1f}%"  # noqa: E731
    return [("Sector", g("sector") or g("category") or g("quoteType") or "—"), ("Industry", g("industry") or "—"),
            ("Market cap", ui.big(q.get("market_cap") or g("marketCap"))),
            ("P/E (trailing / forward)", f"{ui.num(g('trailingPE'), 1)} / {ui.num(g('forwardPE'), 1)}"),
            ("Price / sales", ui.num(g("priceToSalesTrailing12Months"), 1)),
            ("Revenue growth", pc(g("revenueGrowth"))), ("Profit margin", pc(g("profitMargins"))),
            ("Dividend yield", "—" if g("dividendYield") is None else f"{g('dividendYield'):.2f}%"),
            ("Beta", ui.num(g("beta"))),
            ("52-week range", f"{ui.num(q.get('year_low'))} – {ui.num(q.get('year_high'))}"),
            ("Analyst target (mean)", ui.num(g("targetMeanPrice"))),
            ("Analyst rating", (g("recommendationKey") or "—").replace("_", " ").title()
             + (f" · {g('numberOfAnalystOpinions')} analysts" if g("numberOfAnalystOpinions") else ""))]


def render():
    ui.apply_theme()
    st.markdown(T.CSS, unsafe_allow_html=True)
    from invterm.app.navigation import known_tickers
    from invterm.terminal import commands as cmd
    from invterm.terminal import security as sec

    # the page opens on the last security you looked at, never on a holding: research starts from a blank slate
    default = st.session_state.get("des_ticker") or ""
    a, b = st.columns([2, 5], vertical_alignment="bottom")
    raw = a.text_input("Ticker (Yahoo symbol: AAPL, SHEL.L, ASML.AS, VWRP.L)", value=default, key="des_input")
    ticker = cmd.resolve_ticker(raw, known_tickers()) if raw.strip() else ""
    if not ticker:
        st.info("Type any ticker above, or type e.g. `AAPL DES` in the command bar. London shares end in .L "
                "(SHEL.L), Amsterdam in .AS (ASML.AS), Frankfurt in .DE (SAP.DE).")
        return
    if not is_plausible_ticker(ticker):
        st.warning(f"“{raw}” does not look like a ticker.")
        return
    st.session_state["des_ticker"] = ticker
    q = sec.live_quote(ticker)
    inf = sec.info(ticker)
    if not q.get("price"):
        st.warning(f"No price found for {ticker}. Check the symbol (London shares end in .L, e.g. SHEL.L).")
        return
    name = inf.get("longName") or inf.get("shortName") or ticker
    price, prev = q.get("price"), q.get("prev")
    pct = (price / prev - 1) * 100 if price and prev else None
    fr = ui.quote_freshness(ticker, q)
    b.markdown(f'<div class="hint">{ui.esc(ticker)} · {ui.esc(inf.get("fullExchangeName") or inf.get("exchange") or "")}'
               f' · {ui.esc(inf.get("quoteType") or "")}</div><h3 style="margin:0">{ui.esc(name)}</h3>'
               f'<span class="bigpx">{ui.num(price)}</span> <span class="mu">{ui.esc(q.get("currency") or "")}</span> '
               f'&nbsp;{ui.chg_html(price - prev if price and prev else None, 2, "")} {ui.chg_html(pct)} '
               f'<span class="hint">{ {"pre": " · PRE-MARKET", "post": " · AFTER HOURS", "overnight": " · OVERNIGHT"}.get(q.get("session"), "")}</span>'
               f'{ui.fresh_badge(fr)}'
               f'<span class="hint"> {ui.esc(fr.detail)}</span>', unsafe_allow_html=True)
    b1, b2, b5, b3, b4 = st.columns(5)
    if b1.button("All tabs: financials, holders, options, supply chain…", key="des_full", width="stretch"):
        ui.request_open("security", ticker, "Overview")
        st.rerun()
    if b2.button(f"Ask the advisor about {ticker}", key="des_ask", width="stretch"):
        st.session_state["ask_from"] = "des"
        st.session_state["ask_pending"] = (f"What is your view on {ticker} for me right now: buy, hold or avoid, "
                                           "and why?")
        st.switch_page(PAGE_REGISTRY["ask"])
    if b5.button("Adjust the valuation", key="des_dcf", width="stretch",
                 help="See the cash-flow valuation step by step and change its assumptions."):
        st.switch_page(PAGE_REGISTRY["dcf"])
    if b3.button("Full research report", key="des_res", width="stretch"):
        st.session_state["research_ticker"] = ticker
        st.switch_page(PAGE_REGISTRY["research"])
    b4.link_button("Yahoo page", f"https://finance.yahoo.com/quote/{ticker}", width="stretch")

    verdict_panel(ticker, inf.get("quoteType"))

    left, right = st.columns([1.7, 1])
    with left:
        from invterm.terminal import equity_plus as eq

        rng, style = ui.chart_controls("des", "1Y")
        picked = ui.study_picker("des")
        ui.panel_head(f"{ticker} {'GIP' if rng == '1D' else 'GP'} · {rng}", fr)
        df = sec.bars(ticker, rng)
        if len(df):
            pos = ui._position(ticker)
            st.plotly_chart(ui.price_figure(df, style, 420 + 90 * len([p for p in picked if p != "Bollinger"]),
                                            pos[0][2] if pos else None, ui._levels(ticker),
                                            sma_lines=sec.sma_lines(ticker, rng), studies=eq.studies(df, picked)),
                            width="stretch", key=f"des_chart_{ticker}_{rng}_{style}_{'-'.join(picked)}")
        else:
            st.caption("No price history for this range.")
    with right:
        ui.panel_head(f"KEY DATES FOR {ticker}", right="full list: Key dates tab")
        _dates(ticker)
        ui.panel_head("KEY FACTS", right="Yahoo, unofficial")
        facts = [(k, v) for k, v in _facts(inf, q) if v.replace("—", "").replace("/", "").strip()]
        st.markdown(ui.kv(facts), unsafe_allow_html=True)
        pos = ui._position(ticker)
        if pos:
            ui.panel_head("YOUR POSITION")
            st.markdown(ui.kv([(acct, f"{ui.num(sh, 4)} sh · avg {ui.num(avg)} {ccy}") for acct, sh, avg, ccy in pos]),
                        unsafe_allow_html=True)
    ui.panel_head(f"NEWS, FILINGS AND INSIDER DEALS FOR {ticker} · click a headline")
    from invterm.research.news import news_frame

    n = sec.news(ticker)
    with db() as s:
        stored = news_frame(s, [ticker], 180, 200)
    fil = stored[stored["category"].isin(["filing", "insider"])] if len(stored) else stored
    c1, c2 = st.columns([1.5, 1])
    with c1:
        if len(n):
            n = n.sort_values("published", ascending=False)
            show = n.assign(time=pd.to_datetime(n["published"], utc=True).dt.tz_convert("Europe/London")
                            .dt.strftime("%d %b %H:%M"))[["time", "title", "publisher", "url", "summary"]]
            ui.grid(show, key="des_news", kind="news", height=300,
                    column_config={"url": None, "summary": None,
                                   "title": st.column_config.TextColumn("headline", width="large")})
        else:
            st.caption("No news from the source right now.")
    with c2:
        if len(fil):
            f = fil.assign(time=fil["published"].map(T._local))
            ui.grid(f[["time", "title", "url", "category", "publisher"]], key="des_fil", kind="news", height=300,
                    column_config={"url": None, "title": st.column_config.TextColumn("filing / insider deal",
                                                                                     width="large")})
        else:
            st.caption("No filings or insider deals stored for this one (US companies: SEC; UK: RNS).")
    st.caption("The verdict is the terminal's own scoring of public data (free sources, some unofficial). It is "
               "research support, not regulated advice, and nothing here places a trade.")
