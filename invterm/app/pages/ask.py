"""ASK · AI Advisor: a chat that can see your portfolio, the markets and the page you came from.

Optional. It is off until you add your own Anthropic API key, shows what every answer cost, and stops at the
monthly cap you set. Research and advice only: it cannot place a trade.
"""
from __future__ import annotations

import streamlit as st

from invterm.advisor import core as A
from invterm.app import ui
from invterm.app.common import data, db, page_title
from invterm.app.navigation import CODE_FOR_MODULE, PAGE_CODES
from invterm.app.theme import no_images, no_images_stream

SUGGESTED = ["How is my portfolio positioned for the market right now?",
             "What is the single biggest risk in my portfolio, and what would you do about it?",
             "Where should my next ISA top-up go, and why?",
             "What moved markets today, and does any of it matter for what I own?"]
MAX_TURNS = 20
SETUP = "cd ~/investment-terminal && source .venv/bin/activate && invterm advisor-key"


def _focus(page: str) -> str | None:
    key = {"des": "des_ticker", "research": "research_ticker", "terminal": "term_focus"}.get(page)
    return st.session_state.get(key) if key else None


def _page_name(mod: str) -> str:
    code = CODE_FOR_MODULE.get(mod)
    return f"{code} · {PAGE_CODES[code][0]}" if code else (mod or "")


def _reset():
    for k in ("ask_msgs", "ask_view", "ask_context"):
        st.session_state.pop(k, None)


def setup_help():
    st.info("The advisor is switched off because no Anthropic API key has been added yet. Everything else in the "
            "terminal works without it.")
    st.markdown(
        "**To switch it on (about 3 minutes):**\n"
        "1. Go to [console.anthropic.com](https://console.anthropic.com), sign in, and add a small amount of "
        "credit under **Billing** (for example $5; it is pay-as-you-go and separate from a Claude subscription).\n"
        "2. Under **API keys**, create a key and copy it.\n"
        "3. In Terminal on your Mac, paste this line, press Enter, then paste the key when it asks "
        "(the key stays hidden and is saved only in the `.env` file on your Mac):")
    st.code(SETUP, language="bash")
    st.markdown("4. Restart the app. This page then becomes the chat.")
    st.caption(f"Model: {A.MODEL_NAME}. Typical cost is a few pence a question; the default cap is "
               f"£{A.DEFAULTS['monthly_cap_gbp']:.0f} a month and the page shows a running total.")


def side_panel(b: A.Budget, cfg: dict):
    ui.panel_head("COST THIS MONTH", right=b.rate_note)
    st.progress(min(1.0, b.spent_gbp / b.cap_gbp) if b.cap_gbp else 1.0)
    st.markdown(f'<div class="hint">{ui.esc(b.line)}</div>', unsafe_allow_html=True)
    cap = st.number_input("Monthly cap (£)", min_value=0.0, max_value=200.0, value=float(cfg["monthly_cap_gbp"]),
                          step=1.0, key="ask_cap", help="The advisor stops answering when this is reached.")
    labels = list(A.EFFORTS.values())
    eff = st.selectbox("Depth of thinking", labels, index=list(A.EFFORTS).index(cfg["effort"]), key="ask_effort",
                       help="Deeper answers think for longer and cost more.")
    eff_key = list(A.EFFORTS)[labels.index(eff)]
    if abs(cap - cfg["monthly_cap_gbp"]) > 1e-9 or eff_key != cfg["effort"]:
        with db() as s:
            A.save_config(s, monthly_cap_gbp=cap, effort=eff_key)
        st.rerun()
    if st.button("New conversation", key="ask_new", width="stretch",
                 help="Starts fresh with an up-to-date snapshot of the terminal."):
        _reset()
        st.rerun()
    ui.panel_head("WHAT THE ADVISOR CAN SEE")
    st.markdown('<div class="hint">Your holdings, cash and ISA allowance · your swing pot and rules · the market '
                'board · open alerts · recent headlines · the security or page you came from. It cannot see your '
                'Revolut login and cannot place trades.</div>', unsafe_allow_html=True)
    ctx = st.session_state.get("ask_context")
    if ctx:
        with st.expander("The exact snapshot sent"):
            st.code(ctx, language="text")
    st.caption(f"{A.MODEL_NAME}, with your own API key. Personal research support, not regulated financial advice.")


def _answer(question: str) -> bool:
    """Send one question and stream the reply into the chat. True when an answer was recorded."""
    msgs: list = st.session_state.setdefault("ask_msgs", [])
    view: list = st.session_state.setdefault("ask_view", [])
    with st.chat_message("user"):
        st.markdown(question)
    box: dict = {}
    with st.chat_message("assistant"):
        try:
            with data() as (s, ds):
                b = A.budget(s, ds)
                if b.blocked:
                    raise A.AdvisorError(f"This month's cap is used up ({b.line}). Raise the cap on the right to "
                                         "keep going.")
                effort = A.config(s)["effort"]
                if not msgs:
                    page = st.session_state.get("ask_from") or ""
                    notes = (st.session_state.get("_screen_notes") or {}).get(page)
                    with st.spinner("Reading the terminal…"):
                        ctx = A.build_context(s, ds, _page_name(page), _focus(page), notes)
                    st.session_state["ask_context"] = ctx
                    content = A.first_message(ctx, question)
                else:
                    content = question
            send = msgs + [{"role": "user", "content": content}]
            reply = A.stream_answer(send, effort, None, box)
            try:
                st.write_stream(no_images_stream(reply))
            finally:
                reply.close()
                if box.get("partial") and "answer" not in box:  # stopped half-way: still billed, so still counted
                    with db() as s:
                        A.record_usage(s, box["partial"])
        except A.AdvisorError as exc:
            st.warning(str(exc))
            return False
        except ImportError:
            st.warning("The `anthropic` package is not installed. In Terminal: "
                       "`cd ~/investment-terminal && source .venv/bin/activate && pip install -e .`")
            return False
        ans: A.Answer | None = box.get("answer")
        if ans is None:
            st.warning("No answer came back. Please ask again.")
            return False
        with data() as (s, ds):
            A.record_usage(s, ans.usage)
            rate, _ = A.usd_to_gbp(ds)
        cost = f"this answer cost about {ans.usd * rate * 100:.1f}p"
        st.caption(cost)
    msgs.append({"role": "user", "content": content})
    msgs.append(ans.as_message())
    view.append(("user", question, ""))
    view.append(("assistant", ans.text, cost))
    return True


def render():
    ui.apply_theme()
    page_title("AI Advisor")
    if not A.available():
        setup_help()
        return
    with data() as (s, ds):
        cfg = A.config(s)
        b = A.budget(s, ds)
    main, side = st.columns([2.6, 1])
    with side:
        side_panel(b, cfg)
    with main:
        view: list = st.session_state.setdefault("ask_view", [])
        came = st.session_state.get("ask_from") or ""
        if not view:
            focus = _focus(came)
            st.markdown('<div class="hint">Ask anything about the market, a stock or fund, or your own portfolio. '
                        + (f"I can see the page you came from ({ui.esc(_page_name(came))}"
                           + (f", looking at {ui.esc(focus)}" if focus else "") + "). " if came and came != "ask" else "")
                        + "You place any trades yourself in Revolut.</div>", unsafe_allow_html=True)
        for role, text, note in view:
            with st.chat_message(role):
                st.markdown(no_images(text))
                if note:
                    st.caption(note)
        pending = st.session_state.pop("ask_pending", None)
        if not view and not pending:
            cols = st.columns(2)
            for i, q in enumerate(SUGGESTED):
                if cols[i % 2].button(q, key=f"ask_sug_{i}", width="stretch"):
                    pending = q
        live = st.container()  # the exchange in progress appears here, above the input box
        typed = st.chat_input("Ask the advisor…", key="ask_input",
                              disabled=b.blocked or len(view) >= 2 * MAX_TURNS)
        question = (typed or pending or "").strip()
        if b.blocked:
            st.warning(f"This month's cap is used up ({b.line}). Raise the cap on the right to keep going.")
        elif len(view) >= 2 * MAX_TURNS:
            st.info("This conversation is getting long. Press New conversation to carry on with a fresh snapshot.")
        elif question:
            with live:
                done = _answer(question)
            if done:
                st.rerun()  # redraw so the cost meter on the right includes this answer
