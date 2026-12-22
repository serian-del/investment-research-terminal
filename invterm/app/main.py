"""Streamlit entry point: `streamlit run app.py` from the repo root."""
from __future__ import annotations

import importlib

import streamlit as st

st.set_page_config(page_title="INVTERM", page_icon="📈", layout="wide", initial_sidebar_state="expanded")

from invterm.app import ui  # noqa: E402
from invterm.app.common import PAGE_REGISTRY, db  # noqa: E402
from invterm.app.navigation import PAGE_CODES, SECTION_ORDER, command_bar, in_menu  # noqa: E402
from invterm.portfolio.service import is_onboarded  # noqa: E402

from invterm.logging_setup import setup_logging  # noqa: E402

setup_logging()
ui.install_table_clicks()


def _page(module: str, title: str, code: str):
    def run():
        ui.start_run(module)
        command_bar(title, code)
        try:
            mod = importlib.import_module(f"invterm.app.pages.{module}")
        except ModuleNotFoundError:
            st.title(title)
            st.info("This page is built in a later phase.")
            return
        mod.render()

    run.__name__ = f"page_{module}"
    return run


with db() as s:
    onboarded = is_onboarded(s)

groups: dict[str, list] = {sec: [] for sec in SECTION_ORDER}
for code, (title, mod, sec) in PAGE_CODES.items():
    default = (mod == "launchpad" and onboarded) or (mod == "onboarding" and not onboarded)
    p = st.Page(_page(mod, title, code), title=f"{code} · {title}", url_path=mod, default=default,
                visibility="visible" if in_menu(mod, onboarded) else "hidden")
    groups[sec].append(p)
    PAGE_REGISTRY[mod] = p

nav = st.navigation({sec.upper(): pages for sec, pages in groups.items() if pages}, expanded=True)
goto = st.session_state.pop("_goto", None)
if goto and goto in PAGE_REGISTRY and PAGE_REGISTRY[goto] is not nav:
    st.switch_page(PAGE_REGISTRY[goto])
ui.apply_theme(from_main=True)
ui.desktop_ticker_switch()
if st.sidebar.button("ASK · Advisor about this page", key="side_ask", width="stretch",
                     help="Opens the AI advisor with what is on this page. Off until you add your own API key."):
    st.session_state["ask_from"] = st.session_state.get("_page", "")
    st.session_state["_goto"] = "ask"
    st.rerun()
st.sidebar.caption("Type a code in the command bar to jump anywhere. Click any table row for details. "
                   "Research and decision support only: this app never places trades or connects to your broker.")
nav.run()
ui.open_pending()
