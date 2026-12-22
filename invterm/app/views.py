"""The view switch used by pages that hold several functions (Economics: releases, rate odds, forecasts...).

A typed code can ask for one view (`WIRP` opens Economics on "Rate odds"): the command bar leaves the name in
`<page>_goto_view` and the switch picks it up on the next run.
"""
from __future__ import annotations

import streamlit as st


def switch(page: str, options: list[str], label: str = "View") -> str:
    key = f"{page}_view"
    want = st.session_state.pop(f"{page}_goto_view", None)
    if want in options:
        st.session_state[key] = want
    if st.session_state.get(key) not in options:
        st.session_state[key] = st.session_state.get(f"{key}_last") if st.session_state.get(f"{key}_last") in options \
            else options[0]
    st.session_state[f"{key}_last"] = st.session_state[key]

    def keep():  # clicking the selected option again clears a segmented control: put the choice back
        if st.session_state.get(key) is None:
            st.session_state[key] = st.session_state.get(f"{key}_last", options[0])
        st.session_state[f"{key}_last"] = st.session_state[key]

    return st.segmented_control(label, options, key=key, label_visibility="collapsed", on_change=keep) or options[0]


def source_note(text: str):
    st.caption(text)


def nothing(what: str, source: str):
    """The same sentence wherever a free source has not answered."""
    st.info(f"No {what} right now: {source} did not answer. Free sources drop out now and then; try again in a "
            "few minutes.")
