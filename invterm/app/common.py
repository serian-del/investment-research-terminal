"""Shared Streamlit helpers: DB/session access, styling, formatting, data banners."""
from __future__ import annotations

from contextlib import contextmanager

import streamlit as st

from invterm.config import get_settings
from invterm.db.session import get_engine, init_db, session_scope
from invterm.providers.service import build_data_service

@st.cache_resource
def _engine_for(path: str):
    return init_db(get_engine())


def _engine():
    s = get_settings()
    s.ensure_dirs()
    return _engine_for(str(s.db_path))


@contextmanager
def db():
    with session_scope(_engine()) as s:
        yield s


@contextmanager
def data():
    """Session + DataService for one page render."""
    with session_scope(_engine()) as s:
        yield s, build_data_service(s)


def page_title(title: str):
    """The page's name. Inside the app the amber chip beside the command bar already names the page (code and
    title), so a second, larger heading under it is left out; a page run on its own still gets one."""
    if not st.session_state.get("_page"):
        st.title(title)


def setup_page(title: str):
    from invterm.app import ui

    ui.apply_theme()
    page_title(title)
    if get_settings().offline:
        banner("SAMPLE DATA MODE: prices and fundamentals are synthetic and must not be used for decisions.",
               "sample")


def banner(text: str, kind: str = "info"):
    """A notice strip. The text is escaped: it often carries provider error messages or imported names."""
    st.markdown(f'<div class="term-banner term-{kind}">{esc(text)}</div>', unsafe_allow_html=True)


from invterm.app.theme import esc, money, pct  # noqa: E402,F401 - one set of formats for every page


LABEL_PILL = {"STRONG BUY": "sb", "BUY": "b", "HOLD": "h", "REDUCE": "r", "SELL": "s"}


def pill(label: str | None) -> str:
    if not label:
        return "—"
    return f'<span class="pill pill-{LABEL_PILL.get(label, "h")}">{esc(label)}</span>'


def safe_upload_name(name: str | None) -> str:
    """A file name that is safe to write inside one folder: no directories, no leading dots, a
    short set of characters. An upload can never land outside the folder it was meant for."""
    import re
    from pathlib import PurePosixPath, PureWindowsPath

    base = PurePosixPath(PureWindowsPath(name or "").name).name
    base = re.sub(r"[^A-Za-z0-9._ ()\-]", "_", base).lstrip(". ").strip()
    return base[:120] or "upload"



# Filled by main.py so pages can jump to each other; empty when a page runs on its own (tests).
PAGE_REGISTRY: dict = {}


def open_research(ticker: str, strategy: str | None = None):
    """Jump to the research page for `ticker`."""
    st.session_state["research_ticker"] = ticker
    if strategy:
        st.session_state["research_strategy"] = strategy
    page = PAGE_REGISTRY.get("research")
    if page is not None:
        st.switch_page(page)
    else:
        st.info(f"Open Research Reports and enter {ticker}.")


def research_picker(df, key: str, label: str = "Open research for"):
    """Ticker selector + button under a table."""
    if df is None or len(df) == 0:
        return
    c1, c2 = st.columns([3, 1])
    t = c1.selectbox(label, list(df["ticker"]), key=f"{key}_pick", label_visibility="collapsed")
    if c2.button("Open research page", key=f"{key}_go", width="stretch"):
        open_research(t)


def age_text(ts) -> str:
    import pandas as pd

    if ts is None or ts != ts:
        return "never"
    t = pd.Timestamp(ts)
    if t.tzinfo is None:
        t = t.tz_localize("UTC")
    mins = (pd.Timestamp.now(tz="UTC") - t).total_seconds() / 60
    if mins < 90:
        return f"{mins:.0f} min ago"
    if mins < 48 * 60:
        return f"{mins / 60:.0f} h ago"
    return f"{mins / 1440:.0f} days ago"
