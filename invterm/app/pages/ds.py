"""DS · Filing Search: search the words inside company filings (US: SEC EDGAR; UK: stock exchange
announcements)."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from invterm.app import ui
from invterm.app.common import page_title
from invterm.app.views import nothing, switch
from invterm.terminal import docsearch as D

VIEWS = ["US filings (SEC)", "UK announcements (RNS)"]
SPANS = {"3 months": 92, "1 year": 365, "3 years": 1095, "10 years": 3650}
IDEAS = ["going concern", "material weakness", "export controls", "share repurchase program",
         "supply agreement", "tariffs", "guidance raised"]


def _links(df: pd.DataFrame, key: str, kind: str, payloads: list[dict]):
    ui.grid(df, key=key, height=560, kind=kind, payloads=payloads,
            column_config={"Open": st.column_config.LinkColumn("Open", display_text="open"),
                           "Document": st.column_config.TextColumn(width="large")})


def sec_search():
    if st.session_state.get("ds_goto_q"):  # typed as `DS export controls` in the command bar
        st.session_state["ds_q"] = st.session_state.pop("ds_goto_q")
    with st.form("ds_form", border=False):
        c = st.columns([3, 1.6, 2, 1.2, 1])
        text = c[0].text_input("Words to find inside filings", key="ds_q", placeholder="e.g. export controls")
        company = c[1].text_input("Company or ticker (optional)", key="ds_co")
        forms = c[2].selectbox("Kind of filing", list(D.FORM_GROUPS), key="ds_forms")
        span = c[3].selectbox("Back", list(SPANS), index=1, key="ds_span")
        c[4].markdown("&nbsp;")
        exact = c[4].checkbox("Exact phrase", value=True, key="ds_exact")
        go = st.form_submit_button("Search filings", type="primary")
    if not (text.strip() or company.strip()):
        st.caption("Type a word or phrase and press Search. Ideas: " + " · ".join(f"“{x}”" for x in IDEAS) + ".")
        return
    with st.spinner("Searching SEC EDGAR…"):
        df = D.search_sec(text.strip(), D.FORM_GROUPS[forms], SPANS[span], bool(exact), company.strip())
    total = df.attrs.get("total") if len(df) else 0
    ui.panel_head(f"SEC FILINGS <DS> · {len(df)} shown" + (f" of {total:,}{'+' if total == 10000 else ''}" if total else ""),
                  right="click a row to read the matching passages")
    if not len(df):
        if go or text:
            st.info("Nothing found. Try fewer words, untick Exact phrase, or look further back. (If this keeps "
                    "happening the SEC may be refusing the request: it asks every user for a contact address, set "
                    "as INVTERM_SEC_USER_AGENT in your .env file.)")
        return
    df = df.sort_values("filed", ascending=False)
    out = df.rename(columns={
        "filed": "Filed", "company": "Company", "ticker": "Ticker", "form": "Form", "document": "Document",
        "period": "Period", "url": "Open"})[["Filed", "Company", "Ticker", "Form", "Document", "Open"]]
    _links(out, "ds_sec", "filing",
           [{"company": r["company"], "ticker": r["ticker"], "form": r["form"], "document": r["document"],
             "filed": str(r["filed"] or ""), "url": r["url"], "words": text.strip(), "exact": bool(exact)}
            for r in df.to_dict("records")])
    st.caption("The SEC's own full-text search: every filing since 2001, free and official. Click a row to read "
               "the passages where your words appear; the link in the last column opens the whole document. "
               "Tickers appear only for US-listed companies.")


def rns_search():
    c = st.columns([1.5, 3, 1])
    tkr = c[0].text_input("London ticker", key="ds_rns_t", placeholder="e.g. SHEL or BARC.L")
    words = c[1].text_input("Only headlines containing (optional)", key="ds_rns_w", placeholder="e.g. dividend")
    if not tkr.strip():
        st.caption("Type a London ticker to list its stock exchange announcements: results, dividends, director "
                   "dealings, holdings changes.")
        return
    with st.spinner("Loading announcements…"):
        df = D.search_rns(tkr, words)
    ui.panel_head(f"STOCK EXCHANGE ANNOUNCEMENTS · {tkr.strip().upper()} · {len(df)} found")
    if not len(df):
        nothing("announcements for that ticker", "Investegate")
        return
    out = df.assign(Filed=pd.to_datetime(df["filed"], utc=True).dt.tz_convert("Europe/London")
                    .dt.strftime("%d %b %Y %H:%M")).rename(columns={"document": "Document", "url": "Open"})
    _links(out[["Filed", "Document", "Open"]], "ds_rns", "news",
           [{"title": r["Document"], "ticker": r["ticker"], "source": "RNS via Investegate", "time": r["Filed"],
             "url": r["Open"], "verification": "stock exchange announcement"} for r in out.to_dict("records")])
    st.caption("UK announcements are searched by headline, one company at a time; there is no free search of the "
               "words inside UK filings. Funds often file under the fund manager's name and may show nothing. "
               "Source: Investegate.")


def render():
    ui.apply_theme()
    page_title("Filing Search")
    view = switch("ds", VIEWS)
    {"US filings (SEC)": sec_search, "UK announcements (RNS)": rns_search}[view]()
