"""Page codes, menu groups and the global command bar (shown at the top of every page)."""
from __future__ import annotations

import streamlit as st

# code -> (title, module, menu section). The order here is the order of the menu: each group runs from the
# widest view to the narrowest, so the page you open first is at the top.
PAGE_CODES: dict[str, tuple[str, str, str]] = {
    # FIND: what is happening and where to look
    "MKT": ("Markets", "launchpad", "Find"),
    "HMAP": ("Heatmaps", "heatmap", "Find"),
    "NEWS": ("News", "news", "Find"),
    "CAL": ("Calendar", "calendar", "Find"),
    "BEAT": ("Earnings Beat Screen", "earnings_beat", "Find"),
    "SCRN": ("Screener", "screener", "Find"),
    "IDEA": ("Opportunities", "opportunities", "Find"),
    "PICK": ("Weekly Pick", "weekly_pick", "Find"),
    "TERM": ("Function Terminal", "terminal", "Find"),
    # WORLD: the economy, money, energy and the map behind the markets
    "ECO": ("Economics", "eco", "World"),
    "FXC": ("Currencies & Crypto", "fxc", "World"),
    "NRG": ("Energy", "nrg", "World"),
    "BMAP": ("World Map", "bmap", "World"),
    # DECIDE: one security at a time
    "DES": ("Security Research", "des", "Decide"),
    "ASK": ("AI Advisor", "ask", "Decide"),
    "DCF": ("Adjustable Valuation", "dcf", "Decide"),
    "RES": ("Research Reports", "research", "Decide"),
    "DS": ("Filing Search", "ds", "Decide"),
    "LT": ("Long-Term Ideas", "long_term", "Decide"),
    "WL": ("Watchlists", "watchlists", "Decide"),
    "THES": ("Thesis Tracker", "thesis", "Decide"),
    "CALC": ("Calculators", "calc", "Decide"),
    # TRADE: the swing desk and the record of what was done (orders are placed in Revolut, never here)
    "SWNG": ("Swing Desk", "swing", "Trade"),
    "TRAD": ("Trade Journal", "trades", "Trade"),
    "ARB": ("Pairs / Stat Arb", "arb", "Trade"),
    # GROW: your own money
    "OVER": ("My Portfolio", "overview", "Grow"),
    "PERF": ("Performance", "performance", "Grow"),
    "RISK": ("Portfolio Risk", "risk", "Grow"),
    "PLAN": ("ISA & Planning", "planning", "Grow"),
    "TAX": ("Tax", "tax", "Grow"),
    # SYSTEM: keeping the records straight
    "HOLD": ("Holdings & Import", "portfolio", "System"),
    "SET": ("Settings", "settings", "System"),
    "ONB": ("Onboarding", "onboarding", "System"),
}
SECTION_ORDER = ["Find", "World", "Decide", "Trade", "Grow", "System"]
SECTION_BLURB = {"Find": "what is moving and where to look", "World": "economies, money, energy, the map",
                 "Decide": "one security at a time",
                 "Trade": "the swing desk and your journal", "Grow": "your portfolio, ISA and tax",
                 "System": "your records and settings"}
# Pages kept out of the menu. Each still opens from its code in the command bar, from HELP, and from the
# launchpad list on the Markets page.
#   TERM  the old all-in-one home screen: Markets shows the same panels, and its typed functions work everywhere
HIDDEN_PAGES = {"terminal"}


def in_menu(module: str, onboarded: bool = True) -> bool:
    """Whether a page gets a line in the sidebar menu. Onboarding leaves the menu once it has been done."""
    if module == "onboarding":
        return not onboarded
    return module not in HIDDEN_PAGES


# Old codes people may still type
PAGE_ALIASES = {"HOME": "MKT", "LAUNCH": "MKT", "MARKET": "MKT", "HEAT": "HMAP", "HEATMAP": "HMAP",
                "ISA": "PLAN", "ADVISOR": "ASK", "AI": "ASK", "SWING": "SWNG", "JOURNAL": "TRAD", "SCREEN": "SCRN", "BEATS": "BEAT", "EARNSCRN": "BEAT",
                "PORTFOLIO": "OVER", "IMPORT": "HOLD", "SETTINGS": "SET", "MAP": "BMAP", "ENERGY": "NRG",
                "ECON": "ECO", "FILINGS": "DS", "SEARCH": "DS", "CALCULATOR": "CALC", "VAL": "DCF", "VALUATION": "DCF", "PRISK": "RISK"}
# Codes that open one view of a page: the Bloomberg name for a function that lives on a shared page here.
VIEW_CODES: dict[str, tuple[str, str]] = {
    "WIRP": ("ECO", "Rate odds"), "ECFC": ("ECO", "Forecasts"), "WB": ("ECO", "Bond yields"),
    "RELEASES": ("ECO", "Releases"), "CRYP": ("FXC", "Crypto"), "CRYPTO": ("FXC", "Crypto"),
    "FRD": ("FXC", "Pound forwards"), "WETR": ("NRG", "Weather and demand"), "WEATHER": ("NRG", "Weather and demand"),
    "YAS": ("CALC", "Bond yield"), "OVME": ("CALC", "Option value"), "VAR": ("RISK", "Value at risk"),
    "STRESS": ("RISK", "Crash replays"), "WHATIF": ("RISK", "What-if shocks"), "IPO": ("CAL", "IPOs"),
    "EQS": ("SCRN", "Live market screen"),
}
CODE_FOR_MODULE = {mod: code for code, (_, mod, _) in PAGE_CODES.items()}


def route(text: str, known: list[str] | None = None) -> dict:
    """Decide what a command-bar entry does. Returns one of:
    {"page": module} · {"security": ticker, "section": tab} · {"research": ticker} · {"term": cmd} · {"error": msg}
    A page answer can carry "view" (one view of a shared page), "ticker" or "query".
    """
    from invterm.app.ui import SECTION_FOR_CODE
    from invterm.terminal import commands as cmd

    raw = (text or "").replace("<GO>", " ").replace("<go>", " ").strip()
    if not raw:
        return {}
    words = raw.upper().split()
    first = PAGE_ALIASES.get(words[0], words[0])
    if first == "ASK" and len(words) > 1:  # ASK why are markets down today -> straight to the advisor
        return {"ask": raw.split(None, 1)[1].strip()}
    if len(words) == 1 and first in PAGE_CODES:
        return {"page": PAGE_CODES[first][1]}
    if len(words) == 1 and first in VIEW_CODES:  # WIRP -> Economics, on its rate-odds view
        code, view = VIEW_CODES[first]
        return {"page": PAGE_CODES[code][1], "view": view}
    if first == "DS" and len(words) > 1:  # DS export controls -> search filings for those words
        return {"page": "ds", "query": raw.split(None, 1)[1].strip()}
    if len(words) == 2 and "OVME" in words:  # AAPL OVME -> the option calculator with AAPL's price filled in
        other = words[0] if words[1] == "OVME" else words[1]
        return {"page": "calc", "view": "Option value", "ticker": cmd.resolve_ticker(other, known)}
    if len(words) == 2 and "DES" in words:  # AAPL DES -> the full research page for it
        other = words[0] if words[1] == "DES" else words[1]
        from invterm.providers.markets import is_plausible_ticker

        if other not in PAGE_CODES and other not in cmd.FUNCTIONS and is_plausible_ticker(other):
            return {"page": "des", "ticker": cmd.resolve_ticker(other, known)}
    if len(words) == 2 and "DCF" in words:  # AAPL DCF -> its valuation, with every assumption adjustable
        other = words[0] if words[1] == "DCF" else words[1]
        return {"page": "dcf", "ticker": cmd.resolve_ticker(other, known)}
    c = cmd.parse(raw, known)
    if c.error:
        return {"error": c.error}
    if not c.ticker and c.func in PAGE_CODES:  # an old function name whose home is now a page (MACRO -> ECO)
        out = {"page": PAGE_CODES[c.func][1]}
        if c.func == "ECO" and words[0] != "ECO":
            out["view"] = "Macro board"
        return out
    if c.ticker:
        if c.func == "RES":
            return {"research": c.ticker}
        out = {"security": c.ticker, "section": SECTION_FOR_CODE.get(c.func, "Overview")}
        if c.func == "OVDV":
            out["view"] = "Volatility surface"
        return out
    return {"term": c.func}


def known_tickers() -> list[str]:
    """Tickers a short code can resolve to (`csp1` -> `CSP1.L`): your holdings, watchlists and common UK ETFs."""
    from sqlalchemy import select

    from invterm.app.common import db
    from invterm.db import models as m
    from invterm.providers.extra_sources import KNOWN_ISIN

    out = list(st.session_state.get("_held") or [])
    try:
        with db() as s:
            out += list(s.scalars(select(m.Holding.ticker).distinct()))
            wl = getattr(m, "WatchlistItem", None)
            if wl is not None:
                out += list(s.scalars(select(wl.ticker).distinct()))
    except Exception:  # noqa: BLE001 - resolution is a convenience; never block a command
        pass
    return list(dict.fromkeys(out + list(KNOWN_ISIN)))


def _on_command():
    from invterm.app import ui

    text = st.session_state.get("cmdbar", "")
    st.session_state["cmdbar"] = ""
    r = route(text, known_tickers())
    if "ask" in r:
        st.session_state["ask_pending"] = r["ask"]
        st.session_state["ask_from"] = st.session_state.get("_page", "")
        st.session_state["_goto"] = "ask"
    elif "page" in r:
        if r.get("ticker"):
            st.session_state["des_ticker"] = r["ticker"]
        if r.get("view"):
            st.session_state[f"{r['page']}_goto_view"] = r["view"]
        if r.get("query"):
            st.session_state["ds_goto_q"] = r["query"]
        st.session_state["_goto"] = r["page"]
    elif "security" in r:
        if r.get("view"):
            st.session_state["dlg_opt_view"] = r["view"]
        ui.request_open("security", r["security"], r["section"])
    elif "research" in r:
        st.session_state["research_ticker"] = r["research"]
        st.session_state["_goto"] = "research"
    elif "term" in r:
        st.session_state["term_cmd"] = r["term"]
        st.session_state["_goto"] = "terminal"
    elif "error" in r:
        st.session_state["_cmd_error"] = r["error"]


def command_bar(page_title: str, code: str):
    a, b = st.columns([5, 2])
    a.text_input("Command", key="cmdbar", on_change=_on_command, label_visibility="collapsed",
                 placeholder="AAPL · SHEL.L DES · TSLA ERN · HMAP · ASK what moved today?  then Enter")
    b.markdown(f'<div class="pagecode">{code} &lt;GO&gt; · {page_title}</div>', unsafe_allow_html=True)
    err = st.session_state.pop("_cmd_error", None)
    if err:
        st.warning(err)
