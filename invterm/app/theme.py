"""The design system: one place for every colour, font and number format the app uses.

Pages, tables and charts import from here (never hard-code a colour or a format), so the whole
product reads as one terminal. `.streamlit/config.toml` carries the same values for Streamlit's
own widgets.

Scale
    spacing   4 / 8 / 12 / 16 px        radius    2-3 px (terminal: square, not rounded)
    type      mono for labels, headings and figures; sans for prose
    sizes     .72rem label · .8rem control · .86rem table · 1.35rem metric · 1.9rem headline price
Colour roles
    AMBER   identity, headings, the selected thing        UP / DOWN   gains / losses, nothing else
    INFO    neutral data series and informational notes   MUTED       secondary text, missing values
"""
from __future__ import annotations

import html

import pandas as pd

# surfaces, darkest to lightest
BG, PANEL, PANEL2, GRID = "#1C1E22", "#23262B", "#2B2E34", "#33363C"
# text
TEXT, MUTED = "#ECEAE6", "#9AA0A8"
# roles
AMBER, AMBER2 = "#FFA028", "#FFB547"
UP, DOWN, INFO = "#3DDC84", "#FF5C5C", "#4FB3FF"
# categorical series, in the order they are used (matches chartCategoricalColors in config.toml)
SERIES = [AMBER, INFO, UP, "#C792EA", DOWN, "#7FDBCA", "#F78C6C", "#B0B7C3"]
MONO = "'SF Mono', SFMono-Regular, Menlo, Consolas, 'Liberation Mono', monospace"

DASH = "—"  # how a missing value is shown, everywhere
CCY_SYMBOL = {"GBP": "£", "USD": "$", "EUR": "€", "JPY": "¥", "CHF": "CHF ", "CAD": "C$", "AUD": "A$"}


def missing(v) -> bool:
    """None, NaN, pandas NA or NaT: anything that must show as a dash rather than as a number."""
    if v is None:
        return True
    try:
        return bool(v != v) or v is pd.NA or v is pd.NaT
    except (TypeError, ValueError):  # pd.NA comparisons are ambiguous; arrays are not scalars
        return v is pd.NA


def esc(x) -> str:
    """Escape text from outside the app (headlines, company names, provider errors) before it goes into HTML."""
    return html.escape("" if x is None else str(x))


def no_images(text) -> str:
    """Markdown from outside the app (headlines, the advisor's answers) with pictures turned into plain links.
    A picture loads by itself, so its address could carry private text out without anyone clicking."""
    return ("" if text is None else str(text)).replace("![", "[")


def no_images_stream(chunks):
    """`no_images` for text that arrives in pieces: a "!" at the end of one waits to see what follows it."""
    held = ""
    for c in chunks:
        c = held + c
        held = "!" if c.endswith("!") else ""
        c = no_images(c[:-1] if held else c)
        if c:
            yield c
    if held:
        yield held


def num(v, dp: int = 2) -> str:
    if missing(v):
        return DASH
    try:
        return f"{float(v):,.{dp}f}"
    except (TypeError, ValueError):
        return esc(v)


def money(v, ccy: str = "", dp: int = 2) -> str:
    """£1,234.56 · -$12.00 · 1,234.56 SEK. The sign always comes before the symbol."""
    if missing(v):
        return DASH
    sym = CCY_SYMBOL.get(ccy or "", "")
    body = f"{abs(float(v)):,.{dp}f}"
    return f"{'-' if v < 0 else ''}{sym}{body}{'' if sym or not ccy else ' ' + ccy}"


def pct(v, dp: int = 1, signed: bool = True) -> str:
    """A value already in percent (12.3 -> +12.3%)."""
    if missing(v):
        return DASH
    return f"{v:+,.{dp}f}%" if signed else f"{v:,.{dp}f}%"


def big(v) -> str:
    """Large counts and amounts: 1.23T / 4.56B / 7.89M / 12.3K."""
    if missing(v):
        return DASH
    a = abs(v)
    for div, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if a >= div:
            return f"{v / div:,.2f}{suf}"
    return f"{v:,.0f}"


def tone(v) -> str:
    """The colour for a gain, a loss or no change."""
    if missing(v) or not isinstance(v, (int, float)):
        return MUTED
    return UP if v > 0 else (DOWN if v < 0 else MUTED)
