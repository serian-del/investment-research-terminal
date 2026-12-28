"""Bloomberg-style look and behaviour shared by every page.

* `apply_theme()` adds the dark-grey / amber styling on top of `.streamlit/config.toml`.
* Every table with a ticker, headline or alert becomes clickable (`install_table_clicks()` wraps
  `st.dataframe`): clicking a row opens a detail window (`security_dialog`, `news_dialog`, `alert_dialog`).
* `styled()` formats numbers consistently (thousands separators, £/%, green up / red down).
* `price_figure()` draws line or candlestick charts with volume, moving averages, your average cost and
  alert levels.
"""
from __future__ import annotations

import re
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as _FutureTimeout
from datetime import date, datetime, timezone

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from invterm.app.theme import (  # noqa: F401 - re-exported: pages take colours and formats from `ui`
    AMBER, AMBER2, BG, DASH, DOWN, GRID, INFO, MONO, MUTED, PANEL, PANEL2, SERIES, TEXT, UP, big, esc, missing,
    no_images, num,
)

CSS = f"""
<style>
  .block-container {{padding-top:3.4rem; padding-bottom:2rem; max-width:100%;}}
  h1, h2, h3, h4 {{font-family:{MONO} !important; letter-spacing:.02em;}}
  h1 {{font-size:1.25rem !important; color:{AMBER} !important; text-transform:uppercase;
       border-bottom:2px solid {AMBER}; padding-bottom:.25rem !important; margin-bottom:.6rem !important;}}
  h2 {{font-size:1.05rem !important; color:{AMBER2} !important; text-transform:uppercase;}}
  h3 {{font-size:.95rem !important; color:{AMBER2} !important; text-transform:uppercase;}}
  [data-testid="stMetric"] {{background:{PANEL}; border:1px solid {GRID}; border-left:3px solid {AMBER};
                             padding:.45rem .7rem; border-radius:3px;}}
  [data-testid="stMetricValue"] {{font-family:{MONO}; font-variant-numeric:tabular-nums; font-size:1.35rem;}}
  /* a tile that opens something: the whole tile is the button (an invisible one laid over it) */
  [class*="st-key-tile_"] {{position:relative;}}
  [class*="st-key-tile_"] [data-testid="stMetric"] {{transition:border-color .12s, background .12s;}}
  [class*="st-key-tile_"]:hover [data-testid="stMetric"] {{border-color:{AMBER}; background:{PANEL2};}}
  [class*="st-key-tile_"]::after {{content:"⤢"; position:absolute; top:5px; right:9px; color:{MUTED}; font-size:.8rem;
                                   pointer-events:none;}}
  [class*="st-key-tile_"]:hover::after {{color:{AMBER};}}
  [class*="st-key-tile_"] [class*="st-key-tilebtn_"] {{position:absolute; inset:0; z-index:3; margin:0; width:100%;
                                                       height:100%;}}
  [class*="st-key-tile_"] [class*="st-key-tilebtn_"] > div, [class*="st-key-tile_"] [class*="st-key-tilebtn_"] button {{
      width:100%; height:100%; min-height:0; opacity:0; cursor:pointer;}}
  [data-testid="stMetricLabel"] p {{color:{MUTED}; text-transform:uppercase; font-size:.72rem; letter-spacing:.07em;
                                   font-family:{MONO};}}
  [data-testid="stSidebarNav"] span:not([data-testid="stIconMaterial"]) {{font-family:{MONO};}}
  [data-testid="stNavSectionHeader"] {{color:{AMBER} !important; letter-spacing:.1em;}}
  [data-testid="stNavSectionHeader"] *:not([data-testid="stIconMaterial"]) {{font-family:{MONO};}}
  /* icons are drawn with an icon font: never let the terminal font replace it (it shows "expand_more" as text) */
  [data-testid="stIconMaterial"] {{font-family:"Material Symbols Rounded" !important;}}
  .stTabs [data-baseweb="tab"] {{font-family:{MONO}; text-transform:uppercase; font-size:.8rem;}}
  .stTabs [aria-selected="true"] {{color:{AMBER} !important;}}
  .stButton button, .stDownloadButton button, .stLinkButton a {{font-family:{MONO}; font-size:.8rem;}}
  [data-testid="stExpander"] summary p {{font-family:{MONO}; color:{AMBER2}; text-transform:uppercase; font-size:.82rem;}}
  .cmdbar input {{font-family:{MONO} !important; color:{AMBER} !important; font-size:1rem !important;}}
  div[data-testid="stTextInput"]:has(input[aria-label="Command"]) input {{font-family:{MONO}; color:{AMBER};
      background:#141518; border:1px solid {AMBER}; font-size:1rem; letter-spacing:.04em;}}
  div[data-testid="stTextInput"]:has(input[aria-label="Find a flight or ship"]) input {{font-family:{MONO};
      color:{AMBER}; background:#141518; border:1px solid {AMBER}; letter-spacing:.04em;}}
  .term-banner {{padding:.5rem .8rem;border-radius:3px;margin:.2rem 0 .8rem 0;font-size:.86rem;}}
  .term-sample {{background:#3a2a00;color:#FFD27A;border:1px solid #6b4f00;}}
  .term-stale {{background:#3a1818;color:#FFA3A3;border:1px solid #6b2020;}}
  .term-warn {{background:#33290f;color:#FFCF7A;border:1px solid #6b5416;}}
  .term-info {{background:#22262d;color:#C9D6E6;border:1px solid #3a414c;}}
  .pill {{display:inline-block;padding:1px 8px;border-radius:3px;font-size:.75rem;font-weight:700;font-family:{MONO};}}
  .pill-sb {{background:#0f3d24;color:#5BE39A;}} .pill-b {{background:#14341f;color:#8FE3B5;}}
  .pill-h {{background:#33373f;color:#D5DAE1;}} .pill-r {{background:#3d2a10;color:#FFC069;}}
  .pill-s {{background:#3d1414;color:#FF8A8A;}}
  .muted {{color:{MUTED};font-size:.8rem;}}
  .hint {{color:{MUTED}; font-size:.75rem; font-family:{MONO};}}
  .bigpx {{font-family:{MONO}; font-size:1.9rem; color:#fff; font-variant-numeric:tabular-nums;}}
  .up {{color:{UP} !important;}} .dn {{color:{DOWN} !important;}} .am {{color:{AMBER} !important;}}
  .mu {{color:{MUTED} !important;}}
  .pagecode {{font-family:{MONO}; color:#111; background:{AMBER}; padding:.45rem .7rem; font-weight:700;
              font-size:.85rem; letter-spacing:.05em; border-radius:2px; white-space:nowrap; overflow:hidden;
              text-overflow:ellipsis;}}
  /* notices (st.info / warning / error / success) in the terminal palette instead of Streamlit's blue and yellow */
  [data-testid="stAlertContainer"] {{background:{PANEL} !important; border:1px solid {GRID};
                                     border-left:3px solid {INFO}; border-radius:3px;}}
  [data-testid="stAlertContainer"] * {{color:{TEXT} !important;}}
  [data-testid="stAlertContainer"]:has([data-testid="stAlertContentWarning"]) {{border-left-color:{AMBER};}}
  [data-testid="stAlertContainer"]:has([data-testid="stAlertContentError"]) {{border-left-color:{DOWN};}}
  [data-testid="stAlertContainer"]:has([data-testid="stAlertContentSuccess"]) {{border-left-color:{UP};}}
  [data-testid="stCaptionContainer"] {{color:{MUTED};}}
  .ph {{background:#2E2A22; color:{AMBER}; padding:4px 8px; font-size:.76rem; letter-spacing:.08em;
        font-weight:700; font-family:{MONO}; border-left:3px solid {AMBER}; margin:6px 0 2px 0;}}
  .ph .r {{float:right; color:{MUTED}; font-weight:400;}}
  .fresh {{display:inline-block; padding:0 6px; border-radius:2px; font-family:{MONO}; font-size:.68rem;
           font-weight:700; letter-spacing:.06em; margin-left:6px; vertical-align:1px;}}
  .fresh.live {{background:#0f3d24; color:#5BE39A;}} .fresh.delayed {{background:#3d2a10; color:#FFC069;}}
  .fresh.closed {{background:#33373f; color:#D5DAE1;}} .fresh.stale {{background:#3d1414; color:#FF8A8A;}}
  .verdict {{background:{PANEL}; border:1px solid {GRID}; border-left:4px solid {AMBER}; padding:.6rem .9rem;
             border-radius:3px; margin:.3rem 0 .6rem 0;}}
  .verdict .head {{font-family:{MONO}; font-size:1.15rem; font-weight:700; color:#fff;}}
  .verdict ul {{margin:.3rem 0 0 1.1rem; padding:0;}} .verdict li {{font-size:.86rem; margin:.1rem 0;}}
  .kv {{width:100%; border-collapse:collapse; font-size:.86rem; font-variant-numeric:tabular-nums;}}
  .kv td {{padding:3px 6px; border-bottom:1px solid {GRID};}}
  .kv td:first-child {{color:{MUTED};}} .kv td:last-child {{text-align:right; color:#fff;}}
</style>
"""


def apply_theme(from_main: bool = False):
    """Add the terminal styling. The app shell (main.py) does it once per run; a page rendered on its own
    (tests, or a page opened without the shell) does it itself."""
    if from_main:
        st.session_state["_theme_by_main"] = True
    elif st.session_state.get("_theme_by_main"):
        return
    st.markdown(CSS, unsafe_allow_html=True)


def _ticker_switched():
    """The sidebar switch was flipped: start or stop the desktop ticker."""
    from pathlib import Path

    from invterm.config import get_settings
    from invterm.mac import install as mi

    want = bool(st.session_state.get("_ticker_switch"))
    try:
        if want:
            root = Path(__file__).resolve().parents[2]
            ok, note = mi.start_ticker(root, get_settings().data_dir / "logs")
        else:
            ok, note = mi.stop_ticker()
    except Exception as exc:  # noqa: BLE001 - shown under the switch
        ok, note = False, f"{type(exc).__name__}: {exc}"
    st.session_state["_ticker_note"] = None if ok else f"Could not switch the ticker {'on' if want else 'off'}: {note}"


def desktop_ticker_switch():
    """Mac only: an on/off switch in the sidebar for the sliding price strip and the menu bar prices.
    It shows what is actually running, so a ticker quit from its own menu shows as off here."""
    try:
        from invterm.mac import install as mi

        if not mi.is_mac():
            return
        missing = mi.missing_modules()
        running = mi.ticker_running() if not missing else False
    except Exception:  # noqa: BLE001 - the terminal works without the switch
        return
    with st.sidebar:
        if missing:
            st.caption('Desktop ticker: not set up. In Terminal run  pip install -e ".[mac]"  then  invterm mac install')
            return
        st.session_state["_ticker_switch"] = running
        st.toggle("Desktop ticker", key="_ticker_switch", on_change=_ticker_switched,
                  help="The sliding price strip and the prices in the menu bar. Off stays off, also after a "
                       "restart, until you switch it on here. Speed, pause and position are in the ticker's "
                       "own menu (click the prices in the menu bar).")
        note = st.session_state.pop("_ticker_note", None)
        if note:
            st.caption(f":red[{note}]")


# --------------------------------------------------------------------------- formatting
def fresh_badge(fr) -> str:
    """The LIVE / DELAYED / CLOSED / STALE chip for a `terminal.freshness.Fresh` (hover for the detail)."""
    if fr is None:
        return ""
    return f'<span class="fresh {esc(fr.css)}" title="{esc(fr.detail)}">{esc(fr.label)}</span>'


def panel_head(title: str, fresh=None, right: str = ""):
    """A panel's amber header strip: title, freshness chip, and a short note on the right."""
    note = right or ((fresh.short or fresh.detail) if fresh is not None else "")
    r = f'<span class="r">{esc(note)}</span>' if note else ""
    st.markdown(f'<div class="ph">{esc(title)}{fresh_badge(fresh)}{r}</div>', unsafe_allow_html=True)


def chg_html(v, dp=2, suffix="%") -> str:
    if v is None or v != v:
        return '<span class="mu">—</span>'
    cls = "up" if v > 0 else ("dn" if v < 0 else "mu")
    return f'<span class="{cls}">{v:+,.{dp}f}{suffix}</span>'


def kv(rows: list[tuple[str, str]]) -> str:
    return '<table class="kv">' + "".join(f"<tr><td>{esc(k)}</td><td>{v}</td></tr>" for k, v in rows) + "</table>"


SIGNED = re.compile(r"(chg|change|%|pct|return|p/l|\bpl\b|_pl|pl_|gain|day|1d|1m|ytd|1y|surprise|diff|vs)", re.I)


def styled(df: pd.DataFrame, signed: list[str] | None = None, dp: dict[str, int] | None = None):
    """Styler with consistent number formats and green/red on change-type columns."""
    dp = dp or {}
    fmt, colour = {}, []
    for c in df.columns:
        if not pd.api.types.is_numeric_dtype(df[c]) or pd.api.types.is_bool_dtype(df[c]):
            continue
        name = str(c)
        is_signed = (signed is not None and c in signed) or (signed is None and bool(SIGNED.search(name)))
        d = dp.get(c, 2)
        if is_signed:
            suffix = "%" if re.search(r"%|pct|return|ytd|1d|1m|1y|surprise", name, re.I) else ""
            fmt[c] = (lambda d_, s_: (lambda x: "—" if x is None or x != x else f"{x:+,.{d_}f}{s_}"))(d, suffix)
            colour.append(c)
        elif re.search(r"volume|shares out|market.?cap|interest", name, re.I):
            fmt[c] = lambda x: "—" if x is None or x != x else big(x)
        else:
            fmt[c] = (lambda d_: (lambda x: "—" if x is None or x != x else f"{x:,.{d_}f}"))(d)
    sty = df.style.format(fmt, na_rep="—")

    def col(v):
        if v is None or v != v or not isinstance(v, (int, float)):
            return ""
        return f"color: {UP}" if v > 0 else (f"color: {DOWN}" if v < 0 else f"color: {MUTED}")
    if colour:
        sty = sty.map(col, subset=colour)
    return sty


# --------------------------------------------------------------------------- one table standard
# A column is a change (signed, green/red) when its name says so. Weights, rates and counts are not.
CHANGE = re.compile(r"(chg|change|return|(?:^|[_\s/(])p/?l(?:$|[_\s)])|gain|(?:^|[_\s])day(?:$|[_\s%£])|today|"
                    r"\b1d\b|\b1m\b|\b3m\b|\bytd\b|\b1y\b|surprise|upside|since start|\bdiff|\bvs\b|alpha)", re.I)
_PRINTF = re.compile(r"^(?P<pre>[^%]*)%(?P<flags>[+,]*)(?:\.(?P<dp>\d+))?(?P<t>[fd])(?P<suf>.*)$")
_PRECISE = re.compile(r"(shares|quantity|qty|units|fx|rate\b|ratio|beta|weight)", re.I)
_PLAIN_INT = re.compile(r"(^id$|_id$|year|^n$|^#$)", re.I)
MAX_STYLED_CELLS = 60_000


_ACRONYM = {"pl": "P/L", "fx": "FX", "isa": "ISA", "cgt": "CGT", "rr": "R/R", "id": "ID", "atr": "ATR", "rsi": "RSI",
            "eps": "EPS", "pe": "P/E", "url": "URL", "gbp": "£", "usd": "$", "pct": "%", "ytd": "YTD", "adv": "ADV",
            "dd": "drawdown", "etf": "ETF", "uk": "UK", "us": "US", "sma": "SMA", "roe": "ROE", "roic": "ROIC",
            "fcf": "FCF", "dcf": "DCF", "ev": "EV", "ebitda": "EBITDA", "var": "VaR", "twr": "TWR"}


def pretty_label(name) -> str:
    """Column heading from a field name: `gain_gbp` -> "Gain £", `return_pct` -> "Return %", `pl_base` -> "P/L base".
    A name that is already written for people (has a capital or a space) is kept as it is."""
    text = str(name)
    if not text or text != text.lower():
        return text
    if " " in text:  # already words: only give it a capital
        return text[:1].upper() + text[1:]
    words = [_ACRONYM.get(w, w) for w in text.replace("/", "_/_").split("_") if w]
    out = " ".join(words).replace(" / ", "/")
    out = out[:1].upper() + out[1:]
    return out.replace("P/l", "P/L")


def _formatter(pre: str, dp: int, suf: str, signed: bool, scale: float = 1.0):
    def f(x):
        if missing(x):
            return DASH
        x = x * scale
        sign = "-" if x < 0 else ("+" if signed and x > 0 else "")
        return f"{sign}{pre}{abs(x):,.{dp}f}{suf}"
    return f


def _texty(col: pd.Series) -> bool:
    """A column that may hold text: object dtype (pandas 2) or the dedicated string dtype (pandas 3)."""
    return col.dtype == object or (pd.api.types.is_string_dtype(col) and not pd.api.types.is_numeric_dtype(col))


def _colour(v):
    if missing(v) or not isinstance(v, (int, float)):
        return ""
    return f"color: {UP}" if v > 0 else (f"color: {DOWN}" if v < 0 else f"color: {MUTED}")


def auto_style(df: pd.DataFrame, column_config: dict | None = None):
    """Give any plain table the house style and return (styler, column_config):

    * numbers get thousands separators and a fixed number of decimals (taken from the page's
      `NumberColumn(format=...)` when it gave one), so a column never mixes 1234.5 and 1,234.50;
    * change-type columns (day change, return, P/L, upside ...) are signed and green / red;
    * a missing text value shows as a dash instead of "None".
    Progress bars, links, checkboxes and dates are left to Streamlit."""
    cfg = dict(column_config or {})
    if df.empty or df.size > MAX_STYLED_CELLS or not df.columns.is_unique:
        return df, column_config
    out = df.copy()
    if not out.index.is_unique:  # frames glued together with concat: the styler needs distinct row labels
        out = out.reset_index(drop=True)
    fmt, colour = {}, []
    for c in out.columns:
        conf = cfg.get(c, cfg.get(str(c), "__absent__"))
        if conf is None:  # hidden column
            continue
        col = out[c]
        label = conf.get("label") if isinstance(conf, dict) else (conf if isinstance(conf, str) else None)
        tconf = (conf.get("type_config") or {}) if isinstance(conf, dict) else {}
        name = f"{c} {label or ''}"
        if pd.api.types.is_bool_dtype(col):
            continue
        if pd.api.types.is_numeric_dtype(col):
            if tconf.get("type") not in (None, "number"):
                continue  # progress bar, checkbox ...: Streamlit draws it
            change = bool(CHANGE.search(name))
            spec = tconf.get("format")
            if spec == "percent":
                fmt[c] = _formatter("", 1, "%", change, 100.0)
            elif isinstance(spec, str) and _PRINTF.match(spec):
                g = _PRINTF.match(spec).groupdict()
                dp = int(g["dp"] or 0)
                fmt[c] = _formatter(g["pre"], dp, g["suf"].replace("%%", "%"), change or "+" in g["flags"])
            elif spec is not None:
                continue  # a format this standard does not know (compact, dollar ...): leave it alone
            elif _PLAIN_INT.search(str(c)):
                continue
            else:
                whole = pd.api.types.is_integer_dtype(col) or bool((col.dropna() % 1 == 0).all())
                dp = 0 if whole and not change else (4 if _PRECISE.search(str(c)) else 2)
                suf = "%" if re.search(r"%|pct", name, re.I) else ""
                fmt[c] = _formatter("", dp, suf, change)
            if change:
                colour.append(c)
            if isinstance(conf, dict) and tconf.get("type") == "number":
                # keep the label, width and help; the display text now comes from the styler
                cfg[c] = st.column_config.Column(label=conf.get("label"), width=conf.get("width"),
                                                 help=conf.get("help"), pinned=conf.get("pinned"))
        elif _texty(col):
            vals = col.dropna()
            if len(vals) < len(col) and all(isinstance(v, str) for v in vals):
                out[c] = col.where(col.notna(), DASH)
            if conf == "__absent__" and len(vals) and all(isinstance(v, str) for v in vals) \
                    and max(len(v) for v in vals) > 60:
                cfg[c] = st.column_config.TextColumn(pretty_label(c), width="large")  # sentences need room
        if cfg.get(c, cfg.get(str(c), "__absent__")) == "__absent__" and pretty_label(c) != str(c):
            cfg[c] = pretty_label(c)
    sty = out.style.format(fmt)
    if colour:
        sty = sty.map(_colour, subset=colour)
    return sty, cfg


def table(df: pd.DataFrame, *, pct: tuple | list = (), signed: tuple | list = (), money: dict | None = None,
          dp: dict | None = None, index: bool = False, pct_scale: float = 1.0, key: str | None = None, **kw):
    """A table with explicit formats: `pct` columns get a % (times `pct_scale`), `signed` ones a sign and
    green/red, `money` maps column -> currency symbol. Everything else follows the house style."""
    dp, money = dp or {}, money or {}
    if index:  # the row labels become a real first column, wide enough to read
        label = df.index.name or "Series"
        df = df.rename_axis(label).reset_index()
        kw["column_config"] = {label: st.column_config.TextColumn(label, width="large", pinned=True),
                               **(kw.get("column_config") or {})}
        index = False
    fmt = {}
    for c in df.columns:
        if not pd.api.types.is_numeric_dtype(df[c]) or pd.api.types.is_bool_dtype(df[c]):
            continue
        is_pct = c in pct
        fmt[c] = _formatter(money.get(c, ""), dp.get(c, 1 if is_pct else 2), "%" if is_pct else "", c in signed,
                            pct_scale if is_pct else 1.0)
    df = df.copy()
    for c in df.columns:
        if _texty(df[c]) and df[c].isna().any() and all(isinstance(x, str) for x in df[c].dropna()):
            df[c] = df[c].where(df[c].notna(), DASH)
    sty = df.style.format(fmt, na_rep=DASH)
    cols = [c for c in signed if c in df.columns]
    if cols:
        sty = sty.map(_colour, subset=cols)
    if key:
        return grid(sty, key=key, hide_index=not index, **kw)
    return st.dataframe(sty, hide_index=not index, **kw)


# --------------------------------------------------------------------------- clickable tables
_ORIG_DATAFRAME = st.dataframe
TICKER_COLS = ("ticker", "symbol", "holding", "security")
_TICK_RE = re.compile(r"^[\^A-Z0-9][A-Z0-9.\-=^&]{0,14}$")


def _kind(df: pd.DataFrame) -> tuple[str | None, str | None]:
    cols = {str(c).lower(): c for c in df.columns}
    if "url" in cols and ("title" in cols or "headline" in cols):
        return "news", None
    if "message" in cols and ("severity" in cols or "kind" in cols):
        return "alert", None
    for name in TICKER_COLS:
        if name in cols:
            sample = df[cols[name]].dropna().astype(str).head(5)
            if len(sample) and all(_TICK_RE.match(x.upper()) for x in sample):
                return "security", cols[name]
    return None, None


def request_open(kind: str, payload, section: str | None = None):
    st.session_state["_open"] = (kind, payload, section)


def tile(label: str, value, delta=None, *, key: str, open: tuple | None = None, goto: str | None = None,
         container=None, **kw):
    """A summary tile you can click: `open=(kind, payload)` opens that detail window, `goto` jumps to a page
    (its key in the page registry). Looks like any other tile, with a small ⤢ in the corner."""
    from invterm.app.common import PAGE_REGISTRY

    if not open and not (goto and PAGE_REGISTRY.get(goto)):
        return (container or st).metric(label, value, delta, **kw)  # nothing to open: an ordinary tile
    box = (container or st).container(key=f"tile_{key}")
    box.metric(label, value, delta, **kw)
    if box.button(f"Open {label}", key=f"tilebtn_{key}"):
        if open:
            request_open(*open)
            st.rerun()
        else:
            st.switch_page(PAGE_REGISTRY[goto])


ROW_PX = 35


def fit_height(df, height):
    """A fixed table height is a maximum: a short table shrinks to its rows instead of showing empty grid."""
    if isinstance(height, int) and isinstance(df, pd.DataFrame):
        return max(min(height, (len(df) + 1) * ROW_PX + 3), 2 * ROW_PX + 3)
    return height


def grid(data, key: str, height="auto", column_config=None, hide_index=True, kind: str | None = None,
         ticker_col: str | None = None, payloads: list | None = None, **kw):
    """A clickable table: picking a row opens its detail window. `payloads` (one per row, in the table's own
    order) is what the window receives when the row itself does not carry everything it needs."""
    df = data.data if hasattr(data, "data") and isinstance(getattr(data, "data"), pd.DataFrame) else data
    height = fit_height(df, height)
    if kind is None:
        kind, ticker_col = _kind(df) if isinstance(df, pd.DataFrame) else (None, None)
    if isinstance(data, pd.DataFrame):
        data, column_config = auto_style(data, column_config)
    if kind is None:
        return _ORIG_DATAFRAME(data, height=height, column_config=column_config, hide_index=hide_index, key=key, **kw)
    nonce = st.session_state.setdefault("_grid_nonce", {}).get(key, 0)
    ev = _ORIG_DATAFRAME(data, height=height, column_config=column_config, hide_index=hide_index,
                         key=f"{key}__{nonce}", on_select="rerun", selection_mode="single-row", **kw)
    rows = getattr(getattr(ev, "selection", None), "rows", None) or []
    if rows:
        row = df.iloc[rows[0]]
        st.session_state["_grid_nonce"][key] = nonce + 1  # clear the selection after opening
        if payloads is not None:
            if rows[0] < len(payloads) and payloads[rows[0]] is not None:
                if kind == "mixed":  # each row names its own window: (kind, payload)
                    request_open(*payloads[rows[0]])
                else:
                    request_open(kind, payloads[rows[0]])
        elif kind == "security":
            sym = str(row[ticker_col]).strip().upper()
            if sym and sym not in ("—", "NONE", "NAN"):  # a row without a security (a deadline, a note)
                request_open("security", sym)
        else:
            request_open(kind, {str(k): (None if (isinstance(v, float) and v != v) else v) for k, v in row.items()})
        st.rerun()
    return ev


def install_table_clicks():
    """Make every existing `st.dataframe(...)` table that shows tickers, headlines or alerts clickable."""
    if getattr(st.dataframe, "_invterm_clickable", False):
        return

    def clickable(data=None, *args, **kw):
        if args or kw.get("on_select") not in (None, "ignore") or kw.get("key"):
            if not args and isinstance(data, pd.DataFrame):
                if "height" in kw:
                    kw["height"] = fit_height(data, kw["height"])
                data, kw["column_config"] = auto_style(data, kw.get("column_config"))
            return _ORIG_DATAFRAME(data, *args, **kw)
        df = data.data if hasattr(data, "data") and isinstance(getattr(data, "data"), pd.DataFrame) else data
        if "height" in kw:
            kw["height"] = fit_height(df, kw["height"])
        if not isinstance(df, pd.DataFrame) or _kind(df)[0] is None:
            if isinstance(data, pd.DataFrame):
                data, kw["column_config"] = auto_style(data, kw.get("column_config"))
            return _ORIG_DATAFRAME(data, **kw)
        n = st.session_state.get("_tbl_n", 0)
        st.session_state["_tbl_n"] = n + 1
        page = st.session_state.get("_page", "")
        kw.setdefault("hide_index", True)
        return grid(data, key=f"tbl_{page}_{n}", **kw)

    clickable._invterm_clickable = True
    st.dataframe = clickable


def start_run(page: str):
    """Called once per full script run: resets the auto-numbering of clickable tables."""
    st.session_state["_tbl_n"] = 0
    st.session_state["_page"] = page


def open_pending():
    """Open the detail window requested by the last click or command (if any)."""
    req = st.session_state.pop("_open", None)
    st.session_state["_window_open"] = bool(req)   # pages must not restart themselves while a window is up
    if not req:
        return
    kind, payload, section = req
    if kind == "security":
        security_dialog(payload, section)
    elif kind == "news":
        news_dialog(payload)
    elif kind == "alert":
        alert_dialog(payload)
    elif kind == "pair":
        pair_dialog(payload)
    elif kind == "portfolio":
        payload = payload or {}
        # a fresh click decides what the window opens on, whatever it showed last time
        st.session_state["pfd_view"] = payload.get("view") if payload.get("view") in PORTFOLIO_VIEWS else "Performance"
        st.session_state["pfd_scope"] = payload.get("account") or "Whole portfolio"
        if payload.get("range"):
            st.session_state["pfd_rng"] = payload["range"]
        portfolio_dialog(payload)
    else:
        from invterm.app import drill

        drill.open_window(kind, payload)


# --------------------------------------------------------------------------- charts
def _bar_labels(idx: pd.DatetimeIndex, intraday: bool) -> tuple[list[str], list[int], list[str]]:
    """Category labels for every bar (unique, shown in the hover header) plus the ticks to show.

    Bars are plotted side by side, one slot each, so closed hours, weekends and holidays leave no gaps
    whatever the market's hours. Ticks fall on natural boundaries: hours for one session, days for a
    few sessions, months for daily bars, years for weekly and monthly ones, thinned to about ten."""
    n = len(idx)
    span = idx[-1] - idx[0] if n > 1 else pd.Timedelta(0)
    if intraday:
        labels = [ts.strftime("%a %d %b %H:%M") for ts in idx]
        days = idx.normalize()
        if span <= pd.Timedelta(days=1):
            bound = [i for i in range(n) if i == 0 or idx[i].hour != idx[i - 1].hour]
            text = [idx[i].strftime("%H:%M") for i in bound]
        else:
            bound = [i for i in range(n) if i == 0 or days[i] != days[i - 1]]
            text = [idx[i].strftime("%a %d %b") for i in bound]
    else:
        labels = [ts.strftime("%a %d %b %Y") for ts in idx]
        if span <= pd.Timedelta(days=120):  # a quarter or less: the 1st and 15th of each month
            half = [(ts.month, ts.day >= 15) for ts in idx]
            bound = [i for i in range(n) if i == 0 or half[i] != half[i - 1]]
            text = [idx[i].strftime("%d %b") for i in bound]
        elif span <= pd.Timedelta(days=200):
            bound = [i for i in range(n) if i == 0 or idx[i].month != idx[i - 1].month]
            text = [idx[i].strftime("%b %Y") for i in bound]
        elif span <= pd.Timedelta(days=800):
            bound = [i for i in range(n) if i == 0 or idx[i].month != idx[i - 1].month]
            text = [idx[i].strftime("%b %Y" if idx[i].month == 1 or i == 0 else "%b") for i in bound]
        else:
            bound = [i for i in range(n) if i == 0 or idx[i].year != idx[i - 1].year]
            text = [idx[i].strftime("%Y") for i in bound]
    if len(bound) > 12:  # keep about ten ticks, evenly spaced over the boundaries
        step = -(-len(bound) // 10)
        bound, text = bound[::step], text[::step]
    if len(bound) > 1 and bound[1] - bound[0] < n * 0.05:
        bound, text = bound[1:], text[1:]  # the first bar's tick would sit on top of the next one
    return labels, bound, text


def price_figure(df: pd.DataFrame, style: str = "Candle", height: int = 440, avg_cost: float | None = None,
                 levels: list[tuple[float, str]] | None = None, sma: tuple[int, ...] = (), title: str = "",
                 volume: bool = True, sma_lines: dict[str, pd.Series] | None = None,
                 studies: dict | None = None) -> go.Figure:
    """Candle or line chart with volume. `sma_lines` are averages computed on longer daily history
    (see terminal.security.sma_lines) so they cover the whole window; `sma` computes them from the
    bars shown and is only right when the frame is long enough."""
    from plotly.subplots import make_subplots

    df = df.sort_index()
    has_vol = volume and "volume" in df and df["volume"].fillna(0).sum() > 0
    studies = studies or {}
    panes = [k for k in ("RSI", "MACD") if k in studies]  # each of these gets its own strip under the price
    vol_row = 2 if has_vol else None
    pane_row = {k: (2 if has_vol else 1) + i + 1 for i, k in enumerate(panes)}
    n_rows = 1 + (1 if has_vol else 0) + len(panes)
    heights = [1.0] if n_rows == 1 else [0.8, 0.2] if n_rows == 2 and has_vol else \
        [0.62 - 0.08 * (len(panes) - 1)] + ([0.13] if has_vol else []) + [0.22] * len(panes)
    fig = make_subplots(rows=n_rows, cols=1, shared_xaxes=True, row_heights=heights, vertical_spacing=0.02)
    intraday = len(df) > 1 and (df.index[1] - df.index[0]) < pd.Timedelta(days=1)
    labels, tickvals, ticktext = _bar_labels(pd.DatetimeIndex(df.index), intraday)
    x = labels
    up = df["close"].iloc[-1] >= df["close"].iloc[0]
    if style == "Candle":
        fig.add_trace(go.Candlestick(x=x, open=df["open"], high=df["high"], low=df["low"], close=df["close"],
                                     increasing_line_color=UP, decreasing_line_color=DOWN,
                                     increasing_fillcolor=UP, decreasing_fillcolor=DOWN, name="Price"), 1, 1)
    else:
        fig.add_trace(go.Scatter(x=x, y=df["close"], mode="lines", name="Price",
                                 line=dict(color=UP if up else DOWN, width=1.8), fill="tozeroy",
                                 fillcolor="rgba(61,220,132,0.08)" if up else "rgba(255,92,92,0.08)",
                                 hovertemplate="%{y:,.2f}<extra>Price</extra>"), 1, 1)
    colours = (AMBER, "#4FB3FF", "#C792EA")
    if sma_lines:
        days = pd.DatetimeIndex(df.index).normalize()
        for (name, series), colr in zip(sma_lines.items(), colours):
            if series is None or not len(series):
                continue
            y = series.reindex(days, method="ffill").to_numpy()
            fig.add_trace(go.Scatter(x=x, y=y, mode="lines", name=name, line=dict(color=colr, width=1.2),
                                     hovertemplate="%{y:,.2f}<extra>" + name + "</extra>"), 1, 1)
    else:
        for n, colr in zip(sma, colours):
            if len(df) > n:
                fig.add_trace(go.Scatter(x=x, y=df["close"].rolling(n).mean(), mode="lines", name=f"{n}-day avg",
                                         line=dict(color=colr, width=1.2)), 1, 1)
    lo, hi = float(df["low"].min() if "low" in df else df["close"].min()), float(df["high"].max() if "high" in df
                                                                                 else df["close"].max())
    lines = ([(avg_cost, f"your avg {avg_cost:,.2f}", AMBER)] if avg_cost else []) + \
            [(lvl, lab, DOWN) for lvl, lab in (levels or [])]
    near = 0.12 if intraday else 0.3  # a level far outside the day's range would squash the candles
    for lvl, lab, colr in lines:
        if lvl and lo * (1 - near) < lvl < hi * (1 + near):
            fig.add_hline(y=lvl, line=dict(color=colr, dash="dot", width=1), annotation_text=lab,
                          annotation_font_color=colr, annotation_position="top left", row=1, col=1)
            lo, hi = min(lo, lvl), max(hi, lvl)
    if has_vol:
        vc = [UP if c >= o else DOWN for o, c in zip(df["open"], df["close"])] if "open" in df else MUTED
        fig.add_trace(go.Bar(x=x, y=df["volume"], marker_color=vc, opacity=0.55, name="Volume", showlegend=False,
                             hovertemplate="%{y:,.0f}<extra>Volume</extra>"), vol_row, 1)
    bb = studies.get("Bollinger")
    if bb is not None and len(bb):
        for col, nm, fill in (("upper", "Bollinger upper", None), ("lower", "Bollinger lower", "tonexty")):
            fig.add_trace(go.Scatter(x=x, y=bb[col].to_numpy(), mode="lines", name=nm, showlegend=False,
                                     line=dict(color="#7FDBCA", width=1), fill=fill,
                                     fillcolor="rgba(127,219,202,0.07)",
                                     hovertemplate="%{y:,.2f}<extra>" + nm + "</extra>"), 1, 1)
    rs = studies.get("RSI")
    if rs is not None and len(rs):
        r_ = pane_row["RSI"]
        fig.add_trace(go.Scatter(x=x, y=rs.to_numpy(), mode="lines", name="RSI", showlegend=False,
                                 line=dict(color="#C792EA", width=1.3),
                                 hovertemplate="%{y:.0f}<extra>RSI</extra>"), r_, 1)
        for lvl, colr in ((70, DOWN), (30, UP)):
            fig.add_hline(y=lvl, line=dict(color=colr, dash="dot", width=1), row=r_, col=1)
        fig.update_yaxes(range=[0, 100], tickvals=[30, 70], title_text="RSI", title_font=dict(size=10), row=r_, col=1)
    mc = studies.get("MACD")
    if mc is not None and len(mc):
        r_ = pane_row["MACD"]
        fig.add_trace(go.Bar(x=x, y=mc["hist"].to_numpy(), name="MACD gap", showlegend=False, opacity=0.6,
                             marker_color=[UP if (v or 0) >= 0 else DOWN for v in mc["hist"].fillna(0)],
                             hovertemplate="%{y:,.2f}<extra>gap</extra>"), r_, 1)
        for col, colr in (("macd", "#4FB3FF"), ("signal", AMBER)):
            fig.add_trace(go.Scatter(x=x, y=mc[col].to_numpy(), mode="lines", name=col.upper(), showlegend=False,
                                     line=dict(color=colr, width=1.2),
                                     hovertemplate="%{y:,.2f}<extra>" + col + "</extra>"), r_, 1)
        fig.update_yaxes(title_text="MACD", title_font=dict(size=10), row=r_, col=1)
    pad = (hi - lo) * 0.06 or hi * 0.01
    fig.update_layout(paper_bgcolor=PANEL, plot_bgcolor=PANEL, height=height, margin=dict(l=6, r=6, t=30 if title else 8, b=6),
                      font=dict(color=TEXT, size=12), showlegend=bool(sma or sma_lines), hovermode="x unified",
                      title=dict(text=title, font=dict(size=13, color=AMBER2), x=0.01) if title else None,
                      legend=dict(orientation="h", y=1.02, x=1, xanchor="right", yanchor="bottom"),
                      xaxis_rangeslider_visible=False)
    fig.update_xaxes(type="category", gridcolor=GRID, showspikes=True, spikecolor=MUTED, spikethickness=1,
                     tickmode="array", tickvals=[labels[i] for i in tickvals], ticktext=ticktext, tickangle=0,
                     showgrid=False)
    fig.update_yaxes(gridcolor=GRID, side="right")
    fig.update_yaxes(range=[lo - pad, hi + pad], row=1, col=1)
    return fig


def _keep_selected(widget_key: str, fallback: str):
    """A segmented control clears itself when its selected option is clicked again; the chart would then
    show one range with none highlighted. Put the last choice back instead."""
    def _cb():
        if st.session_state.get(widget_key) is None:
            st.session_state[widget_key] = st.session_state.get(f"{widget_key}_last", fallback)
        st.session_state[f"{widget_key}_last"] = st.session_state[widget_key]
    return _cb


def chart_controls(key: str, default_range: str = "1Y", ranges=("1D", "5D", "1M", "3M", "6M", "YTD", "1Y", "5Y", "MAX")):
    c1, c2 = st.columns([4, 1.2])
    rk, sk = f"{key}_rng", f"{key}_sty"
    rng = c1.segmented_control("Range", list(ranges), default=default_range, key=rk,
                               label_visibility="collapsed", on_change=_keep_selected(rk, default_range)) or default_range
    style = c2.segmented_control("Style", ["Candle", "Line"], default="Candle", key=sk,
                                 label_visibility="collapsed", on_change=_keep_selected(sk, "Candle")) or "Candle"
    return rng, style


def study_picker(key: str) -> list[str]:
    """The studies switch under a chart (the Bloomberg G function): Bollinger bands, RSI and MACD."""
    from invterm.terminal.equity_plus import STUDIES

    return st.pills("Studies", STUDIES, selection_mode="multi", key=f"{key}_studies", label_visibility="collapsed",
                    help="Bollinger: a band two standard deviations either side of the 20-bar average. RSI: above "
                         "70 is stretched up, below 30 stretched down. MACD: momentum, and whether it is building "
                         "or fading.") or []


def quote_freshness(ticker: str, q: dict):
    """Freshness of a `security.live_quote` result (Finnhub real time when it supplied the price)."""
    from invterm.terminal.freshness import freshness

    src = q.get("source") or "Yahoo"
    return freshness(ticker, q.get("fetched_at") or datetime.now(timezone.utc), source=src,
                     delay_min=0 if src.startswith("Finnhub") else None)


# --------------------------------------------------------------------------- slow sources, off the page thread
# The detail window's tabs call Yahoo, FMP, SEC and others. One slow or hanging answer (yfinance waits up to 30 s
# per try, and retries) used to hold the whole page: the running icon spun, every other click queued behind it and
# the app looked frozen. Now each fetch runs in a small worker pool and the page waits a few seconds at most. A late
# answer lands in the source's own cache, so "Check again" (or the next visit to the tab) shows it at once, and a
# click while a fetch is still running joins that fetch instead of starting another.
FETCH_WAIT_S = 6.0
_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="invterm-fetch")
_INFLIGHT: dict = {}
_INFLIGHT_LOCK = threading.Lock()
_PENDING = object()


def background_fetch(key, fn, wait: float | None = None):
    """fn() if it answers within `wait` seconds, else `_PENDING` while it carries on in the background.
    Errors from fn are raised here, as if it had been called directly."""
    with _INFLIGHT_LOCK:
        fut = _INFLIGHT.get(key)
        if fut is None:
            fut = _INFLIGHT[key] = _POOL.submit(fn)
    try:
        val = fut.result(timeout=FETCH_WAIT_S if wait is None else wait)
    except _FutureTimeout:
        return _PENDING
    except BaseException:
        _forget(key, fut)
        raise
    _forget(key, fut)
    return val


def _forget(key, fut):
    with _INFLIGHT_LOCK:
        if _INFLIGHT.get(key) is fut:
            del _INFLIGHT[key]


def _ready(val, default):
    """`default` in place of a fetch that is still running."""
    return default if val is _PENDING else val


def _load(key, fn, what: str, wait: float | None = None, default=_PENDING):
    """Value of a slow fetch for a tab. While it is still loading: a short note with a Check again button, and
    `default` (or None) is returned so the caller can stop or draw without it."""
    val = background_fetch(key, fn, wait)
    if val is not _PENDING:
        return val
    note = st.empty()
    with note.container():
        c1, c2 = st.columns([5, 1])
        c1.info(f"{what} is slow to answer. It keeps loading in the background, so the rest of the app stays "
                "usable. Press Check again in a few seconds.", icon="⏳")
        c2.button("Check again", key=f"recheck_{'_'.join(map(str, key))}", width="stretch")
    return None if default is _PENDING else default



# --------------------------------------------------------------------------- detail windows
SECTIONS = ["Overview", "Key dates", "Chart", "News", "Sentiment", "Analysts", "Estimates", "Financials", "Holders", "Fund",
            "Dividends", "Options", "Peers", "Supply chain", "History"]
SECTION_FOR_CODE = {"DES": "Overview", "GP": "Chart", "GIP": "Chart", "N": "News", "CF": "News", "ANR": "Analysts",
                    "EE": "Estimates", "ERN": "Key dates", "FA": "Financials", "HDS": "Holders", "DVD": "Dividends",
                    "OMON": "Options", "OVDV": "Options", "RV": "Peers", "COMP": "Peers", "HP": "History",
                    "SPLC": "Supply chain",
                    "SENT": "Sentiment", "FUND": "Fund", "RNS": "News"}


def _tabs(names: list[str], default: str | None):
    try:
        default = default if default in names else None
        # keyed by the requested tab so a new request (e.g. AAPL ANR after AAPL) really opens that tab
        # on_change="rerun" makes tabs lazy: only the open tab's content is fetched (each `.open` says which)
        return st.tabs(names, default=default, key=f"sec_tabs_{default or 'Overview'}", on_change="rerun")
    except TypeError:  # older Streamlit without a default tab
        return st.tabs(names)


def _position(ticker: str):
    from invterm.app.common import db
    from invterm.portfolio.service import active_holdings

    with db() as s:
        hs = [h for h in active_holdings(s) if h.ticker == ticker]
        return [(h.account or "Main", h.shares, h.avg_price, h.currency) for h in hs]


def _levels(ticker: str) -> list[tuple[float, str]]:
    from sqlalchemy import select

    from invterm.app.common import db
    from invterm.db import models as m

    with db() as s:
        return [((r.params or {}).get("level"), f"alert {r.params.get('level'):g}")
                for r in s.scalars(select(m.AlertRule).where(m.AlertRule.ticker == ticker,
                                                             m.AlertRule.active.is_(True)))
                if (r.params or {}).get("level")]


def _session_tag(ticker: str, q: dict) -> str:
    """'PRE-MARKET · price from 10:15' outside the session, else the usual freshness badge. A pre-market or
    after-hours price is never labelled 'last close'."""
    extra = {"pre": "PRE-MARKET", "post": "AFTER HOURS", "overnight": "OVERNIGHT"}.get(q.get("session") or "")
    f = quote_freshness(ticker, q)
    if extra:
        return f'{extra} · {esc(f.detail.replace("last close · ", ""))}'
    return f"{fresh_badge(f)} {esc(f.detail)}"


@st.dialog("Security", width="large")
def security_dialog(ticker: str, section: str | None = None):
    from invterm.terminal import security as sec

    ticker = ticker.upper()
    q = background_fetch(("quote", ticker), lambda: sec.live_quote(ticker), 4)
    inf = background_fetch(("info", ticker), lambda: sec.info(ticker), 4)
    slow_head = q is _PENDING or inf is _PENDING
    q = {} if q is _PENDING else q
    inf = {} if inf is _PENDING else inf
    name = inf.get("longName") or inf.get("shortName") or ticker
    price, prev = q.get("price"), q.get("prev")
    pct = (price / prev - 1) * 100 if price and prev else None
    ch = price - prev if price and prev else None
    st.markdown(f'<div class="hint">{esc(ticker)} · {esc(inf.get("exchange") or inf.get("fullExchangeName") or "")}'
                f' · {esc(inf.get("quoteType") or "")}</div><h3 style="margin:0">{esc(name)}</h3>'
                f'<span class="bigpx">{num(price)}</span> <span class="mu">{esc(q.get("currency") or "")}</span> '
                f'&nbsp;{chg_html(ch, 2, "")} {chg_html(pct)}'
                f'<div class="hint">Day {num(q.get("day_low"))} – {num(q.get("day_high"))} · 52w {num(q.get("year_low"))}'
                f' – {num(q.get("year_high"))} · Mkt cap {big(q.get("market_cap"))} · '
                f'{_session_tag(ticker, q) if q else ""}</div>',
                unsafe_allow_html=True)
    if slow_head:
        st.caption("Yahoo is slow to send the price and company details: they fill in on the next click.")
    b1, b2, b3, b4 = st.columns(4)
    if b1.button("Full research report", key="dlg_res", width="stretch"):
        st.session_state["research_ticker"] = ticker
        from invterm.app.common import PAGE_REGISTRY

        if PAGE_REGISTRY.get("research"):
            st.switch_page(PAGE_REGISTRY["research"])
    with b2.popover("Add to watchlist", width="stretch"):
        _watch_form(ticker, price)
    with b3.popover("Set price alert", width="stretch"):
        _alert_form(ticker, price)
    b4.link_button("Yahoo page", f"https://finance.yahoo.com/quote/{ticker}", width="stretch")

    def chart():
        from invterm.terminal import equity_plus as eq

        rng, style = chart_controls("dlg", "1D" if section == "Chart" else "1Y")
        picked = study_picker("dlg")
        df = _load(("bars", ticker, rng), lambda: sec.bars(ticker, rng), "The price history")
        if df is None:
            return
        pos = _position(ticker)
        if len(df):
            st.plotly_chart(price_figure(df, style, 430 + 90 * len([p for p in picked if p != "Bollinger"]),
                                         pos[0][2] if pos else None, _levels(ticker),
                                         sma_lines=_ready(background_fetch(("sma", ticker, rng), lambda: sec.sma_lines(ticker, rng), 3), {}), studies=eq.studies(df, picked)),
                            width="stretch", key=f"dlg_chart_{rng}_{style}_{'-'.join(picked)}")
            if picked and len(df) < 30:
                st.caption("Studies need about 30 bars: pick a longer range.")
        else:
            st.info("No price history from the source for this range.")

    def history():
        h = _load(("hist", ticker), lambda: sec.history_table(ticker, "3M"), "The daily history")
        if h is None:
            return
        if len(h):
            out = h.reset_index()
            out["date"] = pd.to_datetime(out["date"]).dt.strftime("%a %d %b %Y")
            _ORIG_DATAFRAME(styled(out.rename(columns={"chg_pct": "Day %"})), hide_index=True, height=420)
        else:
            st.info("No daily history.")

    render = {"Overview": lambda: _overview(ticker, inf, q), "Key dates": lambda: key_dates_panel(ticker, full=True),
              "Chart": chart, "News": lambda: _news_tab(ticker),
              "Sentiment": lambda: _sentiment_tab(ticker, name), "Analysts": lambda: _analysts_tab(ticker, price),
              "Estimates": lambda: _estimates_tab(ticker), "Financials": lambda: _financials_tab(ticker),
              "Holders": lambda: _holders_tab(ticker), "Fund": lambda: _fund_tab(ticker, inf),
              "Dividends": lambda: _dividends_tab(ticker, price), "Options": lambda: _options_tab(ticker),
              "Peers": lambda: _peers_tab(ticker), "Supply chain": lambda: _supply_tab(ticker, name),
              "History": history}
    for label, tab in zip(SECTIONS, _tabs(SECTIONS, section)):
        if getattr(tab, "open", True) is not False:  # lazy: skip closed tabs
            with tab:
                render[label]()


def _overview(ticker, inf, q):
    from invterm.terminal import security as sec

    c1, c2 = st.columns([1, 1])
    pct = lambda k: f"{inf[k] * 100:.1f}%" if isinstance(inf.get(k), (int, float)) else "—"  # noqa: E731
    with c1:
        st.markdown("**Key stats**")
        st.markdown(kv([
            ("Sector / industry", esc(f"{inf.get('sector') or '—'} / {inf.get('industry') or '—'}")),
            ("Country", esc(inf.get("country") or "—")),
            ("P/E (trailing / forward)", f"{num(inf.get('trailingPE'), 1)} / {num(inf.get('forwardPE'), 1)}"),
            ("PEG", num(inf.get("trailingPegRatio"))), ("Price / sales", num(inf.get("priceToSalesTrailing12Months"))),
            ("EV / EBITDA", num(inf.get("enterpriseToEbitda"), 1)), ("Gross / net margin",
                                                                      f"{pct('grossMargins')} / {pct('profitMargins')}"),
            ("Revenue growth (yoy)", pct("revenueGrowth")), ("Return on equity", pct("returnOnEquity")),
            ("Dividend yield", f"{inf['dividendYield']:.2f}%" if isinstance(inf.get("dividendYield"), (int, float))
             else "—"),
            ("Beta", num(inf.get("beta"))), ("Short interest (% float)", pct("shortPercentOfFloat")),
            ("Next earnings", _earn_date(inf)),
        ]), unsafe_allow_html=True)
        key_dates_panel(ticker)
    with c2:
        pos = _position(ticker)
        st.markdown("**Your position**")
        if pos:
            price = q.get("price")
            rows = []
            for acct, sh, avg, ccy in pos:
                pl = (price - avg) * sh if price and avg else None
                rows += [("Account", esc(acct)), ("Shares", num(sh, 4)), ("Average cost", f"{num(avg)} {esc(ccy)}"),
                         ("Market value", f"{num(price * sh if price else None)} {esc(ccy)}"),
                         ("Gain / loss", f"{chg_html(pl, 2, '')} {esc(ccy)} ({chg_html((price / avg - 1) * 100 if price and avg else None)})")]
            st.markdown(kv(rows), unsafe_allow_html=True)
        else:
            st.markdown('<span class="mu">You do not hold this.</span>', unsafe_allow_html=True)
        summary = inf.get("longBusinessSummary")
        if summary:
            st.markdown("**About**")
            st.caption(no_images(summary[:900]) + ("…" if len(summary) > 900 else ""))
        fh = _load(("fundh", ticker), lambda: sec.fund_holdings(ticker), "The fund's holdings", default=pd.DataFrame())
        if len(fh):
            st.markdown("**Top holdings of this fund**")
            t = fh.reset_index().rename(columns={"Symbol": "ticker", "Name": "name", "Holding Percent": "weight %"})
            if "weight %" in t:
                t["weight %"] = t["weight %"] * 100
            grid(t, key="dlg_fund", kind="security", ticker_col="ticker")


def _in_days(d: date, today: date) -> str:
    n = (d - today).days
    return "today" if n == 0 else ("tomorrow" if n == 1 else f"in {n} days")


def key_dates_rows(info: dict, today: date, limit: int | None = None) -> list[tuple[str, str]]:
    """(date, what) pairs for the short list: the next dated events of one security, soonest first."""
    label = {"earnings": "Earnings report", "ex-dividend": "Goes ex-dividend", "dividend paid": "Dividend paid",
             "deadline": "Deadline"}
    rows = []
    for e in info["upcoming"][:limit]:
        what = label.get(e.kind) or e.title
        if e.kind == "event":
            what = e.title
        est = "" if e.confirmed else ' <span class="mu">(estimate)</span>'
        rows.append((f"{e.date:%a %d %b %Y}", f"{esc(what)}{est}"
                     f' <span class="mu">· {_in_days(e.date, today)}</span>'))
    return rows


def key_dates_panel(ticker: str, full: bool = False):
    """This security's own calendar: what is coming up for it (earnings, dividends, your own dates), and in the
    full view how its last reports landed. Shown wherever a security is opened."""
    from invterm.app.common import db
    from invterm.research import calendar as cal

    today = date.today()
    with db() as s:
        info = cal.key_dates(ticker, s, today)
    if not full:
        st.markdown("**Key dates**")
        rows = key_dates_rows(info, today, 4)
        if rows:
            st.markdown(kv(rows), unsafe_allow_html=True)
            more = len(info["upcoming"]) - len(rows)
            st.caption((f"{more} more on the Key dates tab. " if more > 0 else "")
                       + f"Type {ticker.split('.')[0]} ERN for the full list.")
        else:
            st.caption(info["note"])
        return
    up = info["upcoming"]
    if up:
        st.markdown(f"**Coming up for {esc(ticker)}**")
        out = pd.DataFrame({
            "Date": [f"{e.date:%a %d %b %Y}" for e in up], "When": [_in_days(e.date, today) for e in up],
            "Event": [{"earnings": "Earnings report", "ex-dividend": "Ex-dividend", "dividend paid": "Dividend paid",
                       "deadline": "Deadline", "event": "Your date"}.get(e.kind, e.kind) for e in up],
            "Status": ["announced" if e.confirmed else "estimate" for e in up],
            "Detail": [e.detail or e.title for e in up]})
        _ORIG_DATAFRAME(out, hide_index=True, width="stretch", height=min(360, 38 + 35 * len(out)),
                        column_config={"Detail": st.column_config.TextColumn(width="large")})
    else:
        st.info(info["note"])
    if info["past"]:
        st.markdown("**Last reports**")
        past = pd.DataFrame({"Reported on": [f"{p['date']:%d %b %Y}" for p in info["past"]],
                             "Earnings per share": [p["reported"] for p in info["past"]],
                             "Expected": [p["expected"] for p in info["past"]],
                             "Surprise %": [p["surprise_pct"] for p in info["past"]]})
        _ORIG_DATAFRAME(styled(past, signed=["Surprise %"]), hide_index=True, width="stretch")
    st.caption("Dates are from Yahoo (free) and can move: an estimate is worked out from the past pattern, not "
               "announced. Add a date of your own for this ticker on the Calendar page (CAL) and it shows here.")


def _earn_date(inf) -> str:
    days = sorted({datetime.fromtimestamp(t, tz=timezone.utc).date()
                   for t in (inf.get("earningsTimestamp"), inf.get("earningsTimestampStart"),
                             inf.get("earningsTimestampEnd")) if t})
    if not days:
        return "—"
    future = [d for d in days if d >= date.today()]
    if future:
        d = future[0]
        n = (d - date.today()).days
        return f"{d:%a %d %b %Y} (in {n} day{'s' if n != 1 else ''})" if n else f"{d:%a %d %b %Y} (today)"
    return f"not announced yet (last: {days[-1]:%d %b %Y})"


def _news_tab(ticker):
    from invterm.app.common import db
    from invterm.research.news import news_frame
    from invterm.terminal import security as sec

    n = _load(("news", ticker), lambda: sec.news(ticker), "The news feed")
    if n is None:
        return
    with db() as s:
        stored = news_frame(s, [ticker], 180, 200)
    fil = stored[stored["category"].isin(["filing", "insider"])] if len(stored) else stored
    c1, c2 = st.columns([1.4, 1])
    with c1:
        st.markdown("**Latest news** · click a headline")
        if len(n):
            n = n.sort_values("published", ascending=False)
            show = n.assign(time=pd.to_datetime(n["published"], utc=True).dt.tz_convert("Europe/London")
                            .dt.strftime("%d %b %H:%M"))[["time", "title", "publisher", "url", "summary"]]
            grid(show, key="dlg_news", kind="news", height=380,
                 column_config={"url": None, "summary": None, "title": st.column_config.TextColumn("headline", width="large")})
        else:
            st.info("No news from the source right now.")
    with c2:
        if ticker.endswith(".L"):
            _rns_panel(ticker)
            return
        st.markdown("**SEC filings and insider forms**")
        if len(fil):
            f = fil.assign(time=pd.to_datetime(fil["published"], utc=True).dt.strftime("%d %b %Y"))
            grid(f[["time", "title", "url", "category", "publisher"]], key="dlg_fil", kind="news", height=380,
                 column_config={"url": None, "publisher": None})
        else:
            st.caption("None stored. US companies only; filings are pulled by the morning job or the CF command, "
                       "and need your contact in INVTERM_SEC_USER_AGENT.")


def _analysts_tab(ticker, price):
    from invterm.terminal import security as sec

    a = _load(("anr", ticker), lambda: sec.analysts(ticker), "Yahoo's analyst data")
    if a is None:
        _fmp_panel(ticker)
        return
    if not a:
        st.info("No analyst data (Yahoo).")
        return
    tg = a.get("targets") or {}
    c1, c2 = st.columns([1, 1.3])
    with c1:
        st.markdown("**Price targets**")
        mean = tg.get("mean") or tg.get("median")
        st.markdown(kv([("Current", num(tg.get("current") or price)), ("Low", num(tg.get("low"))),
                        ("Average", num(mean)), ("Median", num(tg.get("median"))), ("High", num(tg.get("high"))),
                        ("Upside to average", chg_html((mean / price - 1) * 100 if mean and price else None))]),
                    unsafe_allow_html=True)
        recs = a.get("recs")
        if isinstance(recs, pd.DataFrame) and len(recs):
            st.markdown("**Ratings (number of analysts)**")
            r = recs.rename(columns={"period": "period", "strongBuy": "strong buy", "strongSell": "strong sell"})
            fig = go.Figure()
            for col, colr in (("strong buy", "#1FA463"), ("buy", UP), ("hold", "#B0B7C3"), ("sell", "#FF8A65"),
                              ("strong sell", DOWN)):
                if col in r:
                    fig.add_trace(go.Bar(x=r["period"], y=r[col], name=col, marker_color=colr))
            fig.update_layout(barmode="stack", height=240, paper_bgcolor=PANEL, plot_bgcolor=PANEL,
                              margin=dict(l=4, r=4, t=4, b=4), font=dict(color=TEXT, size=11),
                              legend=dict(orientation="h", y=-0.2))
            st.plotly_chart(fig, width="stretch", key="dlg_recs")
            st.caption("0m = this month, -1m = last month …")
    with c2:
        st.markdown("**Recent upgrades and downgrades**")
        ch = a.get("changes")
        if isinstance(ch, pd.DataFrame) and len(ch):
            ch = ch.rename(columns={"GradeDate": "date", "Firm": "firm", "ToGrade": "new rating",
                                    "FromGrade": "old rating", "Action": "action",
                                    "currentPriceTarget": "target", "priorPriceTarget": "old target"})
            if "date" in ch:
                ch["date"] = pd.to_datetime(ch["date"]).dt.strftime("%d %b %Y")
            cols = [c for c in ["date", "firm", "action", "new rating", "old rating", "target", "old target"] if c in ch]
            for c in ("target", "old target"):
                if c in ch:
                    ch[c] = ch[c].where(ch[c] > 0)  # Yahoo reports "no target" as 0
            _ORIG_DATAFRAME(styled(ch[cols], signed=[]), hide_index=True, height=420)
        else:
            st.caption("None reported.")
    _fmp_panel(ticker)


def _estimates_tab(ticker):
    from invterm.terminal import security as sec

    e = _load(("ee", ticker), lambda: sec.estimates(ticker), "Yahoo's estimates")
    if e is None:
        return
    if not e:
        st.info("No estimates (Yahoo).")
        return
    names = {"0q": "This quarter", "+1q": "Next quarter", "0y": "This year", "+1y": "Next year"}
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**EPS consensus**")
        if len(e["eps"]):
            t = e["eps"].rename(index=names).reset_index().rename(columns={"period": "period", "avg": "average",
                                                                           "numberOfAnalysts": "analysts",
                                                                           "yearAgoEps": "year ago",
                                                                           "growth": "growth %"})
            if "growth %" in t:
                t["growth %"] = t["growth %"] * 100
            _ORIG_DATAFRAME(styled(t, signed=["growth %"]), hide_index=True)
        st.markdown("**Revenue consensus**")
        if len(e["revenue"]):
            t = e["revenue"].rename(index=names).reset_index().rename(columns={"avg": "average", "growth": "growth %",
                                                                               "numberOfAnalysts": "analysts",
                                                                               "yearAgoRevenue": "year ago"})
            if "growth %" in t:
                t["growth %"] = t["growth %"] * 100
            for c in ("average", "low", "high", "year ago"):
                if c in t:
                    t[c] = t[c].map(big)
            _ORIG_DATAFRAME(styled(t, signed=["growth %"]), hide_index=True)
    with c2:
        st.markdown("**Past results vs estimate (EPS)**")
        h = e["history"]
        if len(h):
            h = h.reset_index().rename(columns={"index": "quarter", "epsActual": "actual", "epsEstimate": "estimate",
                                                "epsDifference": "beat by", "surprisePercent": "surprise %"})
            if "quarter" in h:
                h["quarter"] = pd.to_datetime(h["quarter"]).dt.strftime("%b %Y")
            if "surprise %" in h:
                h["surprise %"] = h["surprise %"] * 100
            _ORIG_DATAFRAME(styled(h, signed=["beat by", "surprise %"]), hide_index=True)
        st.markdown("**How the EPS estimate moved (trend)**")
        if len(e["trend"]):
            _ORIG_DATAFRAME(styled(e["trend"].rename(index=names).reset_index(), signed=[]), hide_index=True)
        dts = e["dates"]
        if len(dts):
            st.markdown("**Earnings dates**")
            d = dts.reset_index().head(8)
            d.columns = [str(c) for c in d.columns]
            d.iloc[:, 0] = pd.to_datetime(d.iloc[:, 0]).dt.strftime("%a %d %b %Y")
            _ORIG_DATAFRAME(styled(d, signed=[c for c in d.columns if "Surprise" in c]), hide_index=True)


def _financials_tab(ticker):
    from invterm.terminal import security as sec

    q = st.segmented_control("Period", ["Annual", "Quarterly"], default="Annual", key="dlg_fa_p",
                             label_visibility="collapsed") == "Quarterly"
    f = _load(("fa", ticker, q), lambda: sec.financials(ticker, q), "The financial statements")
    if f is None:
        return
    if not f or all(not len(v) for v in f.values()):
        st.info("No statements from the source (funds and some non-US listings have none).")
        return
    for k, label in (("income", "Income statement"), ("balance", "Balance sheet"), ("cashflow", "Cash flow")):
        df = f.get(k)
        if df is None or not len(df):
            continue
        rows = [r for r in sec.FA_ROWS[k] if r in df.index]
        t = df.loc[rows].copy() if rows else df.head(8)
        out = t.apply(lambda r: r.map(lambda v: num(v) if r.name.endswith("EPS") else big(v)), axis=1)
        st.markdown(f"**{label}**")
        _ORIG_DATAFRAME(out.reset_index().rename(columns={"index": ""}), hide_index=True)


def _holders_tab(ticker):
    from invterm.terminal import security as sec

    h = _load(("hds", ticker), lambda: sec.holders(ticker), "Yahoo's holder data")
    if h is None:
        return
    if not h:
        st.info("No holder data (Yahoo).")
        return
    c1, c2 = st.columns(2)
    with c1:
        if len(h["major"]):
            st.markdown("**Ownership**")
            mh = h["major"].copy()
            mh.columns = ["value"]
            st.markdown(kv([(esc(i), f"{v * 100:.2f}%" if isinstance(v, float) and v <= 1 else num(v, 0))
                            for i, v in mh["value"].items()]), unsafe_allow_html=True)
        if len(h["institutions"]):
            st.markdown("**Top institutions**")
            t = h["institutions"].rename(columns={"pctHeld": "% held", "pctChange": "change %"})
            if "% held" in t:
                t["% held"] = t["% held"] * 100
            if "change %" in t:
                t["change %"] = t["change %"] * 100
            if "Date Reported" in t:
                t["Date Reported"] = pd.to_datetime(t["Date Reported"]).dt.strftime("%d %b %Y")
            _ORIG_DATAFRAME(styled(t, signed=["change %"]), hide_index=True)
    with c2:
        st.markdown("**Insider transactions**")
        ins = h["insiders"]
        if len(ins):
            cols = [c for c in ["Start Date", "Insider", "Position", "Text", "Shares", "Value"] if c in ins]
            t = ins[cols].head(30).copy()
            if "Start Date" in t:
                t["Start Date"] = pd.to_datetime(t["Start Date"]).dt.strftime("%d %b %Y")
            _ORIG_DATAFRAME(styled(t, signed=[]), hide_index=True, height=460)
        else:
            st.caption("None reported.")


def _dividends_tab(ticker, price):
    from invterm.terminal import security as sec

    d = _load(("dvd", ticker), lambda: sec.dividends(ticker), "The dividend history")
    if d is None:
        return
    if not len(d):
        st.info("No dividends paid (or none reported). Accumulating funds reinvest instead of paying out.")
        return
    ttm = d[d.index >= pd.Timestamp.now() - pd.Timedelta(days=365)]["amount"].sum()
    c = st.columns(3)
    c[0].metric("Paid in the last 12 months", num(ttm, 4))
    c[1].metric("Yield on today's price", f"{ttm / price * 100:.2f}%" if price else "—")
    c[2].metric("Payments on record", f"{len(d)}")
    yearly = d.groupby(d.index.year)["amount"].sum()
    fig = go.Figure(go.Bar(x=yearly.index.astype(str), y=yearly.values, marker_color=AMBER))
    fig.update_layout(height=220, paper_bgcolor=PANEL, plot_bgcolor=PANEL, margin=dict(l=4, r=4, t=4, b=4),
                      font=dict(color=TEXT, size=11))
    st.plotly_chart(fig, width="stretch", key="dlg_dvd")
    t = d.head(20).reset_index()
    t.columns = ["ex-date", "amount"]
    t["ex-date"] = t["ex-date"].dt.strftime("%d %b %Y")
    _ORIG_DATAFRAME(styled(t, signed=[], dp={"amount": 4}), hide_index=True)


def _options_tab(ticker):
    from invterm.terminal import security as sec

    first = _load(("opt", ticker), lambda: sec.options(ticker), "The option chain")
    if first is None:
        return
    exps = first.get("expiries") if first else []
    if not exps:
        st.info("No listed options (US-listed stocks and ETFs only).")
        return
    views = ["Option chain", "Volatility surface"]
    if st.session_state.get("dlg_opt_view") not in views:
        st.session_state["dlg_opt_view"] = views[0]
    if (st.segmented_control("Options view", views, key="dlg_opt_view", label_visibility="collapsed")
            or views[0]) == "Volatility surface":
        _vol_surface(ticker)
        return
    exp = st.selectbox("Expiry", exps, key="dlg_omon_exp")
    o = _load(("opt", ticker, exp), lambda: sec.options(ticker, exp), "The option chain")
    if o is None:
        return
    st.caption("Prices delayed ~15 minutes. Implied volatility is the market's expected yearly move. "
               "Research only: this app never trades.")
    for side in ("calls", "puts"):
        t = o.get(side)
        if t is None or not len(t):
            continue
        t = t.rename(columns={"lastPrice": "last", "percentChange": "change %", "openInterest": "open interest",
                              "impliedVolatility": "implied vol %", "inTheMoney": "in the money"}).copy()
        if "implied vol %" in t:
            t["implied vol %"] = t["implied vol %"] * 100
        st.markdown(f"**{side.title()}**")
        _ORIG_DATAFRAME(styled(t, signed=["change", "change %"]), hide_index=True, height=260)


def _vol_surface(ticker):
    """OVDV: implied volatility by strike and expiry, the skew, and the move the market expects."""
    from invterm.terminal import equity_plus as eq

    with st.spinner("Reading the option chains…"):
        df = _load(("ovdv", ticker), lambda: eq.vol_surface(ticker), "The option chains", wait=20)
    if df is None:
        return
    if not len(df):
        st.info("No option prices from the source right now.")
        return
    levels = [c for c in df.columns if c.endswith("%")]
    near = df.iloc[min(1, len(df) - 1)]
    if near.get("100%") and near.get("expected_move_pct"):
        st.markdown(f'<div class="verdict"><div class="head">Options price a move of about '
                    f'±{near["expected_move_pct"]:.0f}% by {pd.Timestamp(near["expiry"]):%d %b %Y}</div><ul>'
                    f'<li>Implied volatility at today\'s price: {near["100%"]:.0f}% a year. That is a one-in-three '
                    'chance of a bigger move, in either direction.</li>'
                    + (f'<li>Downside protection costs {near["skew"]:+.0f} points more than upside (the skew). '
                       'A large positive skew means traders are paying up for insurance against a fall.</li>'
                       if near.get("skew") is not None and near["skew"] == near["skew"] else "")
                    + '</ul></div>', unsafe_allow_html=True)
    c1, c2 = st.columns(2)
    fig = go.Figure(go.Scatter(x=df["days"], y=df["100%"], mode="lines+markers", line=dict(color=AMBER, width=2.2),
                               text=df["expiry"], hovertemplate="%{text}<br>%{y:.1f}%<extra></extra>"))
    fig.update_layout(height=280, paper_bgcolor=PANEL, plot_bgcolor=PANEL, margin=dict(l=4, r=4, t=30, b=4),
                      font=dict(color=TEXT, size=11), title=dict(text="By days to expiry (at today's price)",
                                                                   font=dict(size=12, color=AMBER2), x=0.01))
    fig.update_xaxes(gridcolor=GRID)
    fig.update_yaxes(ticksuffix="%", gridcolor=GRID, side="right")
    c1.plotly_chart(fig, width="stretch", key="dlg_vol_term")
    fig2 = go.Figure()
    palette = [AMBER, "#4FB3FF", UP, "#C792EA", DOWN, "#7FDBCA", "#F78C6C"]
    for i, r in enumerate(df.to_dict("records")):
        fig2.add_trace(go.Scatter(x=[int(c[:-1]) for c in levels], y=[r[c] for c in levels], mode="lines+markers",
                                  name=f"{pd.Timestamp(r['expiry']):%d %b %y}", connectgaps=True,
                                  line=dict(width=1.5, color=palette[i % len(palette)])))
    fig2.update_layout(height=280, paper_bgcolor=PANEL, plot_bgcolor=PANEL, margin=dict(l=4, r=4, t=30, b=4),
                       font=dict(color=TEXT, size=11), legend=dict(orientation="h", font=dict(size=10)),
                       title=dict(text="By strike, as a % of today's price (the smile)",
                                  font=dict(size=12, color=AMBER2), x=0.01))
    fig2.update_xaxes(ticksuffix="%", gridcolor=GRID)
    fig2.update_yaxes(ticksuffix="%", gridcolor=GRID, side="right")
    c2.plotly_chart(fig2, width="stretch", key="dlg_vol_smile")
    out = df.rename(columns={"expiry": "Expiry", "days": "Days", "expected_move_pct": "Expected move ±%",
                             "skew": "Skew, points"})
    _ORIG_DATAFRAME(styled(out, signed=["Skew, points"], dp={c: 1 for c in out.columns} | {"Days": 0}),
                    hide_index=True, key="dlg_vol_tbl")
    st.caption("Implied volatility is the yearly swing that option prices assume. Columns are strikes as a percent "
               "of today's share price; out-of-the-money options are used on each side. Prices are about 15 "
               "minutes behind and thin on some strikes, so single cells can be noisy, most of all outside "
               "market hours. Source: Yahoo, unofficial.")


def _supply_tab(ticker, name):
    """SPLC: who names this company in their own annual report."""
    from invterm.terminal import docsearch as ds

    target = ds.short_name(name)
    with st.spinner("Searching annual reports…"):
        got = _load(("splc", ticker), lambda: _try(lambda: ds.who_mentions(name, ticker)), "The SEC search", wait=20)
    if got is None:
        return
    df, err = got
    if df is None or not len(df):
        st.info(f"No US annual report of the last 15 months names “{target}”"
                + (f" ({err})" if err else "") + ". This search covers companies that file with the SEC, so it "
                "works best for large companies that US firms buy from, sell to or compete with.")
        return
    st.caption(f"Companies whose latest annual report (10-K or 20-F) names “{target}”: its customers, suppliers, "
               "partners and rivals. The report itself says which, so open it and search for the name. More "
               "documents usually means a closer tie.")
    out = df.rename(columns={"company": "Company", "ticker": "Ticker", "documents": "Documents naming it",
                             "latest": "Latest filing", "url": "Open"})
    words = {"words": target, "exact": True}
    grid(out, key="dlg_splc", height=380, kind="filing",
         payloads=[{"company": r["company"], "ticker": r["ticker"], "form": "Annual report", "document": "",
                    "filed": str(r.get("latest") or ""), "url": r.get("url") or "", **words}
                   for r in df.to_dict("records")],
         column_config={"Open": st.column_config.LinkColumn("Open", display_text="open the filing"),
                        "Company": st.column_config.TextColumn(width="large")})
    st.caption(f"Click a row to read the passages that name {target}, and to open that company's own window.")
    st.caption("This is a search of public filings, not a curated supply-chain database: it misses private and "
               "non-US companies, and it cannot tell a supplier from a rival. Source: SEC EDGAR full-text search.")


def _peers_tab(ticker):
    from invterm.app.common import db
    from invterm.terminal import security as sec
    from invterm.terminal import equity_plus as eq

    with db() as s:
        peers, peer_source = eq.peers(ticker, s)
    bench = ["^GSPC", "^NDX"] if not ticker.endswith(".L") else ["^FTSE", "^GSPC"]
    rng = st.segmented_control("Range", ["1M", "3M", "6M", "YTD", "1Y", "5Y"], default="1Y", key="dlg_comp_rng",
                               label_visibility="collapsed") or "1Y"
    names = [ticker] + [p for p in peers if p != ticker][:7] + bench
    comp = _load(("comp", ticker, rng), lambda: sec.compare(names, rng), "The peer prices")
    if comp is None:
        return
    if len(comp):
        fig = go.Figure()
        palette = [AMBER, "#4FB3FF", UP, "#C792EA", DOWN, "#7FDBCA", "#F78C6C", "#B0B7C3", "#E6E6E6", "#8899AA"]
        for i, c in enumerate(comp.columns):
            fig.add_trace(go.Scatter(x=comp.index, y=comp[c], name=c, mode="lines",
                                     line=dict(width=2.6 if c == ticker else 1.3, color=palette[i % len(palette)])))
        fig.update_layout(height=340, paper_bgcolor=PANEL, plot_bgcolor=PANEL, margin=dict(l=4, r=4, t=8, b=4),
                          font=dict(color=TEXT, size=11), hovermode="x unified", legend=dict(orientation="h"))
        fig.update_yaxes(ticksuffix="%", gridcolor=GRID, side="right")
        fig.update_xaxes(gridcolor=GRID)
        st.plotly_chart(fig, width="stretch", key="dlg_comp")
        last = comp.ffill().iloc[-1].sort_values(ascending=False)
        t = pd.DataFrame({"ticker": last.index, f"return {rng} %": last.values})
        grid(t, key="dlg_peers", kind="security", ticker_col="ticker")
    st.caption(f"Peers are {peer_source}. Compared with the main indices as well." if peers else
               "No peers found for this security (a fund, or a company Yahoo does not classify); compared with "
               "the main indices.")


def _watch_form(ticker, price):
    from sqlalchemy import select

    from invterm.app.common import db
    from invterm.db import models as m
    from invterm.research.watchlists import add_item

    with db() as s:
        names = list(s.scalars(select(m.Watchlist.name).order_by(m.Watchlist.name)))
    wl = st.selectbox("Watchlist", names, key="dlg_wl")
    note = st.text_input("Why you're watching it", key="dlg_wl_note")
    if st.button("Add", key="dlg_wl_add"):
        with db() as s:
            w = s.scalars(select(m.Watchlist).where(m.Watchlist.name == wl)).first()
            try:
                add_item(s, w, ticker, price=price, thesis=note or None)
                st.success(f"Added {ticker} to {wl}.")
            except Exception as exc:  # noqa: BLE001 - e.g. already on the list
                st.warning(f"Not added: {exc}")


def _alert_form(ticker, price):
    from invterm.alerts.engine import add_price_rule
    from invterm.app.common import db

    d = st.radio("When the price goes", ["below", "above"], horizontal=True, key="dlg_al_dir")
    lvl = st.number_input("Level", value=float(round(price or 0, 2)), key="dlg_al_lvl", format="%.2f")
    note = st.text_input("Note (optional)", key="dlg_al_note")
    if st.button("Save alert", key="dlg_al_save"):
        with db() as s:
            add_price_rule(s, ticker, lvl, d, note or None)
        st.success(f"Alert set: {ticker} {d} {lvl:,.2f}. It is checked every 30 minutes on weekdays.")


@st.dialog("Headline", width="large")
def news_dialog(row: dict):
    title = row.get("title") or row.get("headline") or ""
    st.markdown(f"### {esc(title)}")
    meta = " · ".join(str(x) for x in (row.get("ticker"), row.get("publisher") or row.get("source"),
                                       row.get("time") or row.get("published"), row.get("region"),
                                       row.get("topic"), row.get("category"), row.get("verification")) if x)
    st.markdown(f'<div class="hint">{esc(meta)}</div>', unsafe_allow_html=True)
    if row.get("why"):
        st.markdown(f'<div class="am" style="margin:4px 0">{esc(row["why"])}</div>', unsafe_allow_html=True)
    if row.get("summary"):
        st.markdown(no_images(row["summary"]))
    c1, c2 = st.columns(2)
    if row.get("url"):
        c1.link_button("Open the full article / filing", row["url"], width="stretch")
    t = row.get("ticker")
    if t and _TICK_RE.match(str(t).upper()) and c2.button(f"Open {t}", width="stretch", key="news_open_t"):
        request_open("security", str(t).upper(), "News")
        st.rerun()
    st.caption("Headlines come from the publishers' own public feeds and Yahoo (reported), central banks and SEC "
               "EDGAR (verified). Nothing here is summarised beyond what the source says.")


@st.dialog("Alert", width="medium")
def alert_dialog(row: dict):
    from sqlalchemy import select

    from invterm.app.common import db
    from invterm.db import models as m

    sev = (row.get("severity") or "info").upper()
    st.markdown(f'<span class="{"dn" if sev == "CRITICAL" else "am"}">{esc(sev)}</span> · '
                f'<span class="hint">{esc(row.get("kind") or "")} · {esc(row.get("created") or row.get("time") or "")}'
                f'</span>', unsafe_allow_html=True)
    msg = str(row.get("message") or "")
    url = re.search(r"https?://\S+", msg)
    text = re.sub(r"https?://\S+", "", msg).strip()
    st.markdown(f"#### {esc(text)}")
    why = {"big_move": "A holding moved 3%+ today (5%+ is a warning).",
           "index_move": "A major index moved 1.5%+ today.", "vix_high": "The VIX fear gauge is 25 or higher.",
           "fx_move": "GBP/USD moved 1%+: this changes the pound value of US holdings.",
           "yield_move": "The US 10-year yield moved 0.15 percentage points or more.",
           "new_filing": "A held company filed with the SEC.", "earnings_today": "A holding reports today or tomorrow.",
           "price_below": "Your price alert level was crossed.", "price_above": "Your price alert level was crossed.",
           "development": "Important news about a holding.", "earnings_soon": "Earnings within 5 days.",
           "unusual_volume": "Trading volume was 2x+ its 20-day average.",
           "score_change": "The stock's score moved 10+ points.", "fundamentals": "The latest analysis flags weaker numbers.",
           "entry_range": "A watchlist stock is inside its planned entry range.",
           "target_reached": "A target you set was reached.", "stop_near": "An open trade is near its stop.",
           "stop_hit": "An open trade is through its stop."}.get(row.get("kind") or "", "")
    if why:
        st.caption(f"Why this fired: {why} Alerts are messages; nothing is traded.")
    c1, c2, c3 = st.columns(3)
    if url:
        c1.link_button("Open source", url.group(0), width="stretch")
    t = row.get("ticker")
    if t and _TICK_RE.match(str(t).upper()) and c2.button(f"Open {t}", width="stretch", key="al_open_t"):
        request_open("security", str(t).upper())
        st.rerun()
    if row.get("id") and c3.button("Mark as read", width="stretch", key="al_ack"):
        with db() as s:
            a = s.scalars(select(m.AlertEvent).where(m.AlertEvent.id == int(row["id"]))).first()
            if a:
                a.acknowledged = True
        st.rerun()


# --------------------------------------------------------------------------- extra sources
def _try(fn):
    """(value, error message) from an optional source."""
    from invterm.providers.base import ProviderError

    try:
        return fn(), None
    except ProviderError as exc:
        return None, str(exc)
    except Exception as exc:  # noqa: BLE001 - an optional source must never break the window
        return None, f"{type(exc).__name__}: {exc}"


def _rns_panel(ticker):
    from invterm.providers import extra_sources as ex

    st.markdown("**London Stock Exchange announcements (RNS)**")
    arts, err = _load(("rns", ticker), lambda: _try(lambda: ex.rns(ticker)), "The RNS feed",
                      default=(None, "still loading"))
    if err:
        st.caption(f"RNS unavailable right now ({err}).")
        return
    if not arts:
        st.caption("No announcements filed under this ticker. Some ETFs file under their issuer's name.")
        return
    df = pd.DataFrame([{"time": a.published_at.astimezone(timezone.utc).strftime("%d %b %Y %H:%M")
                        if a.published_at else "", "title": a.title, "url": a.url, "publisher": a.publisher,
                        "routine": "routine" if a.summary == "routine" else ""} for a in arts])
    hide = st.toggle("Hide routine notices (daily NAV, voting rights)", value=True, key="rns_hide")
    if hide:
        df = df[df["routine"] == ""]
    grid(df, key="dlg_rns", kind="news", height=340,
         column_config={"url": None, "routine": None, "title": st.column_config.TextColumn("announcement", width="large")})
    st.caption("Source: Investegate, which republishes the official RNS feed.")


def _fmp_panel(ticker):
    from invterm.providers import extra_sources as ex

    st.markdown("**Second opinion · Financial Modeling Prep**")
    if not ex._key("fmp_api_key"):
        st.caption("Add a free FMP key (INVTERM_FMP_API_KEY) to see their ratios and analyst consensus here.")
        return
    if not ex.is_us(ticker):
        st.caption("FMP's free plan covers US listings only.")
        return
    got = _load(("fmp", ticker), lambda: _try(lambda: ex.fmp_snapshot(ticker)), "Financial Modeling Prep")
    if got is None:
        return
    snap, err = got
    if err:
        st.caption(f"Unavailable: {err}")
        return
    t = ex.fmp_table(snap)
    errs = [v["_error"] for v in snap.values() if isinstance(v, dict) and v.get("_error")]
    if len(t):
        st.markdown(kv(list(zip(t["measure"], t["value"]))), unsafe_allow_html=True)
    if errs:
        st.caption("Some items aren't in FMP's free plan for this company.")
    st.caption("End-of-day data, refreshed twice a day.")


def _sentiment_tab(ticker, name):
    from invterm.providers import extra_sources as ex

    st.caption("Mood, not facts: use this as context only. Nothing here feeds the buy/sell scores.")
    c1, c2 = st.columns([1.3, 1])
    with c1:
        st.markdown("**News sentiment · Marketaux**")
        if not ex._key("marketaux_api_key"):
            st.caption("Add a free Marketaux key (INVTERM_MARKETAUX_API_KEY) for per-article sentiment scores.")
        else:
            mx, err = _load(("mx", ticker), lambda: _try(lambda: ex.marketaux(ticker)), "Marketaux",
                            default=(None, "still loading"))
            if err:
                st.caption(f"Unavailable: {err}")
            elif mx is not None and len(mx):
                avg = mx["sentiment"].mean()
                st.markdown(f"Average score {chg_html(avg, 2, '')} across {len(mx)} recent articles "
                            "(-1 negative … +1 positive)", unsafe_allow_html=True)
                m2 = mx.assign(time=mx["time"].dt.tz_convert("Europe/London").dt.strftime("%d %b %H:%M"))
                grid(styled(m2[["time", "title", "sentiment", "publisher", "url"]], signed=["sentiment"],
                            dp={"sentiment": 2}), key="dlg_mx", kind="news", height=200,
                     column_config={"url": None})
            else:
                st.caption("No recent articles.")
        st.markdown("**News tone · GDELT (worldwide news, last 30 days)**")
        g, err = _load(("gdelt", ticker), lambda: _try(lambda: ex.gdelt(name or ticker)), "GDELT",
                       default=(None, "still loading"))
        if err:
            st.caption(f"GDELT unavailable right now ({err}).")
        elif g and len(g["tone"]):
            tone, vol = g["tone"], g["volume"]
            fig = go.Figure()
            if len(vol):
                fig.add_trace(go.Bar(x=vol.index, y=vol.values, name="articles", marker_color=GRID, yaxis="y2"))
            fig.add_trace(go.Scatter(x=tone.index, y=tone.values, name="tone", line=dict(color=AMBER, width=2)))
            fig.add_hline(y=0, line=dict(color=MUTED, width=1, dash="dot"))
            fig.update_layout(height=260, paper_bgcolor=PANEL, plot_bgcolor=PANEL, margin=dict(l=4, r=4, t=8, b=4),
                              font=dict(color=TEXT, size=11), legend=dict(orientation="h"), hovermode="x unified",
                              yaxis=dict(title="tone", gridcolor=GRID),
                              yaxis2=dict(overlaying="y", side="right", showgrid=False, title="articles"))
            st.plotly_chart(fig, width="stretch", key="dlg_gdelt")
            last7, prev = tone.tail(7).mean(), tone.iloc[:-7].mean() if len(tone) > 7 else None
            st.markdown(kv([("Tone, last 7 days", f"{last7:+.2f}"),
                            ("Tone, 30-day average", f"{tone.mean():+.2f}"),
                            ("Change vs earlier in the month", f"{last7 - prev:+.2f}" if prev == prev and prev is not None
                             else "—"),
                            ("Articles found, last 3 days", f"{len(g['articles'])}{'+' if len(g['articles']) >= 25 else ''}")]),
                        unsafe_allow_html=True)
            st.caption(f"Search: {g['query']}. Tone runs from about -10 (very negative) to +10; most business news "
                       "sits between -3 and +1, so watch the change, not the level.")
            if len(g["articles"]):
                a = g["articles"].assign(time=g["articles"]["time"].dt.tz_convert("Europe/London")
                                         .dt.strftime("%d %b %H:%M"))
                grid(a[["time", "title", "publisher", "url"]], key="dlg_gdelt_art", kind="news", height=240,
                     column_config={"url": None, "title": st.column_config.TextColumn("headline", width="large")})
        else:
            st.caption("No coverage found.")
    with c2:
        st.markdown("**Retail traders · StockTwits**")
        if not ex.is_us(ticker):
            st.caption("Used for US tickers only.")
        else:
            tw, err = _try(lambda: ex.stocktwits(ticker))
            if err:
                st.caption(f"StockTwits unavailable right now ({err}).")
            elif tw:
                share = tw["bull_share"]
                st.markdown(kv([("Bullish share of tagged posts", f"{share:.0f}%" if share is not None else "—"),
                                ("Tagged bullish / bearish", f"{tw['bullish']} / {tw['bearish']} of {len(tw['posts'])}"),
                                ("Posts span", f"{tw['span_hours']:.1f} hours" if tw["span_hours"] else "—"),
                                ("Watchers", f"{tw['watchers']:,}" if tw["watchers"] else "—")]),
                            unsafe_allow_html=True)
                if len(tw["posts"]):
                    p = tw["posts"].assign(time=tw["posts"]["time"].dt.tz_convert("Europe/London")
                                           .dt.strftime("%d %b %H:%M"))
                    _ORIG_DATAFRAME(p[["time", "sentiment", "post"]], hide_index=True, height=260,
                                    column_config={"post": st.column_config.TextColumn(width="large")})
        st.markdown("**Reddit stock forums · ApeWisdom**")
        rd, err = _try(lambda: ex.reddit_mentions(ticker))
        if err:
            st.caption(f"Unavailable right now ({err}).")
        elif rd:
            m24 = rd.get("mentions_24h_ago")
            st.markdown(kv([("Mentions, last 24 hours", f"{rd.get('mentions', 0):,.0f}"),
                            ("Mentions, the 24 hours before", f"{m24:,.0f}" if m24 is not None else "—"),
                            ("Rank among tickers", f"{rd.get('rank'):.0f} of {rd['tracked']}"),
                            ("Rank 24 hours ago", f"{rd.get('rank_24h_ago'):.0f}" if rd.get("rank_24h_ago") else "—"),
                            ("Upvotes", f"{rd.get('upvotes', 0):,.0f}")]), unsafe_allow_html=True)
            st.caption("A sudden jump in mentions often comes before big swings in either direction.")
        else:
            st.caption("Not mentioned on Reddit's stock forums in the last 24 hours.")


def _fund_tab(ticker, inf):
    from invterm.providers import extra_sources as ex
    from invterm.terminal import security as sec

    is_fund = (inf.get("quoteType") or "").upper() in ("ETF", "MUTUALFUND") or ticker.upper() in ex.KNOWN_ISIN
    if not is_fund:
        st.info("This is a company, not a fund. Use this tab for ETFs such as CSP1, VUSA or VWRP.")
        return
    fs, err = _load(("fs", ticker), lambda: _try(lambda: ex.factsheet(ticker)), "The factsheet",
                    default=(None, "still loading"))
    if err:
        st.caption(f"Factsheet unavailable right now ({err}). Showing Yahoo's look-through instead.")
        th = _load(("fundh", ticker), lambda: sec.fund_holdings(ticker), "The fund's holdings",
                   default=pd.DataFrame())
        if len(th):
            _ORIG_DATAFRAME(th, height=380)
        return
    b = fs["basics"]
    c1, c2 = st.columns([1, 1.2])
    with c1:
        st.markdown(f"**{esc(fs.get('name') or ticker)}**")
        keep = ["Index", "Investment focus", "Fund size", "Total expense ratio", "Replication", "Legal structure",
                "Strategy risk", "Fund currency", "Currency risk", "Volatility 1 year (in GBP)", "Inception/ Listing Date",
                "Distribution policy", "Distribution frequency", "Fund domicile", "Fund Provider"]
        rows = [(k, b[k]) for k in keep if k in b] or list(b.items())[:15]
        rows += [("ISIN", fs["isin"]), ("Holdings", fs.get("holdings_count") or "—"),
                 ("Top 10 weight", fs.get("top10_weight") or "—")]
        st.markdown(kv(rows), unsafe_allow_html=True)
        l1, l2 = st.columns(2)
        l1.link_button("justETF profile", fs["url"], width="stretch")
        if fs.get("issuer_url"):
            l2.link_button("Issuer documents", fs["issuer_url"], width="stretch")
    with c2:
        st.markdown(f"**Top 10 holdings** · as of {esc(fs.get('as_of') or '—')}")
        h = fs["holdings"]
        if len(h):
            _ORIG_DATAFRAME(h, hide_index=True, height=250,
                            column_config={"weight %": st.column_config.ProgressColumn(
                                format="%.2f%%", min_value=0, max_value=float(max(h["weight %"].max() or 1, 1)))})
        a, b2 = st.columns(2)
        with a:
            st.markdown("**Sectors**")
            if len(fs["sectors"]):
                _ORIG_DATAFRAME(fs["sectors"], hide_index=True, height=230)
        with b2:
            st.markdown("**Countries**")
            if len(fs["countries"]):
                _ORIG_DATAFRAME(fs["countries"], hide_index=True, height=230)
    st.caption("Factsheet facts from justETF, an independent ETF database. Vanguard's and Invesco's own sites block "
               "automated reads, so their official documents are linked instead. Refreshed daily.")


@st.dialog("Pair", width="large")
def pair_dialog(row: dict):
    from invterm.app.pages.arb import pair_dialog_body

    pair_dialog_body(row)


# --------------------------------------------------------------------------- portfolio detail window
PORTFOLIO_VIEWS = ["Performance", "Today", "Since you bought", "Accounts & cash"]


def _gbp(x, sign: bool = False) -> str:
    if x is None or x != x:
        return "—"
    return f"{'+' if sign and x >= 0 else '-' if x < 0 else ''}£{abs(x):,.2f}"


def performance_figure(d, as_pct: bool = False, height: int = 380):
    """The period line (amber), the same money in each benchmark (dotted) and, where the purchases are
    recorded, the money put in (grey steps) with a marker on each purchase."""
    from invterm.app import charts

    def shape(sr):
        return (sr / float(d.total.iloc[0]) - 1) * 100 if as_pct else sr

    fig = go.Figure()
    hov = "%{y:+.2f}%" if as_pct else "£%{y:,.2f}"
    if d.actual and not as_pct and len(d.put_in):
        fig.add_trace(go.Scatter(x=d.put_in.index, y=d.put_in, name="Money you put in", mode="lines",
                                 line=dict(color="#C9CDD3", width=1.3, shape="hv"),
                                 hovertemplate="Put in so far: £%{y:,.2f}<extra></extra>"))
    for (name, sr), colour in zip(d.bench.items(), (INFO, "#B48EF7", MUTED)):
        y = d.bench_pct[name] if d.actual and as_pct else shape(sr)
        fig.add_trace(go.Scatter(x=sr.index, y=y, name=f"Same money in the {name}" if d.actual else name, mode="lines",
                                 line=dict(color=colour, width=1.4, dash="dot"),
                                 hovertemplate=f"{name}: {hov}<extra></extra>"))
    label = "Your holdings" if d.scope == "Whole portfolio" else "This account"
    mine = d.pct if d.actual and as_pct else shape(d.total)
    fig.add_trace(go.Scatter(x=d.total.index, y=mine, name=label, mode="lines",
                             line=dict(color=AMBER, width=2.4), hovertemplate=f"{label}: {hov}<extra></extra>"))
    if d.actual and len(d.trades):
        tr = d.trades.assign(day=[pd.Timestamp(x) for x in d.trades["date"]])
        for typ, verb, name, symbol, colour in (("BUY", "Bought", "A purchase", "triangle-up", UP),
                                                ("SELL", "Sold", "A sale", "triangle-down", DOWN)):
            by = tr[tr["type"] == typ].groupby("day")
            days = [x for x in by.groups if x in mine.index]
            words = ["<br>".join(f"{verb} {r['shares']:,.4g} {r['ticker']} for £{abs(r['in base']):,.2f}"
                                 + (" (estimated)" if r.get("estimated") else "")
                                 for _, r in by.get_group(x).iterrows()) for x in days]
            if days:
                fig.add_trace(go.Scatter(x=days, y=[float(mine.loc[x]) for x in days], name=name, mode="markers",
                                         marker=dict(symbol=symbol, size=11, color=colour, line=dict(color=BG, width=1)),
                                         text=words, hovertemplate="%{text}<extra></extra>"))
    if len(d.recorded):
        fig.add_trace(go.Scatter(x=d.recorded.index, y=shape(d.recorded), name="Recorded by the app", mode="markers",
                                 marker=dict(color="#FFFFFF", size=6, line=dict(color=BG, width=1)),
                                 hovertemplate=f"Recorded: {hov}<extra></extra>"))
    charts._layout(fig, height)
    fig.update_yaxes(tickprefix="" if as_pct else "£", ticksuffix="%" if as_pct else "", tickformat=",.1f" if as_pct else ",.0f")
    if as_pct:
        fig.add_hline(y=0, line=dict(color=GRID, width=1))
    return fig


def bars_figure(labels: list[str], values: list[float], height: int | None = None, money: bool = True):
    """Green and red horizontal bars, biggest gain at the top, with the figure written on each."""
    from invterm.app import charts

    pairs = sorted(((lab, v) for lab, v in zip(labels, values) if v is not None and v == v), key=lambda x: x[1])
    text = [(_gbp(v, True) if money else f"{v:+.2f}") for _, v in pairs]
    fig = go.Figure(go.Bar(x=[v for _, v in pairs], y=[k for k, _ in pairs], orientation="h",
                           marker_color=[UP if v >= 0 else DOWN for _, v in pairs], text=text,
                           textposition="outside", textfont=dict(size=11, color=TEXT), cliponaxis=False,
                           hovertemplate="%{y}: %{text}<extra></extra>"))
    charts._layout(fig, height or max(150, 44 * len(pairs) + 50), legend=False)
    span = max([abs(v) for _, v in pairs] + [1e-9])
    fig.update_layout(hovermode="closest", bargap=0.4)
    fig.update_xaxes(range=[-span * 1.45, span * 1.45], tickprefix="£" if money else "", zeroline=True,
                     zerolinecolor=MUTED)
    return fig


def _drill(rng: str, scope: str):
    """The period view, kept for two minutes so switching views does not fetch prices again."""
    import time

    from invterm.app.common import data
    from invterm.portfolio import drilldown as dd
    from invterm.portfolio.valuation import value_portfolio

    cache = st.session_state.setdefault("_drill_cache", {})
    hit = cache.get((rng, scope))
    if hit and time.time() - hit[0] < 120:
        return hit[1]
    with data() as (s, ds):
        d = dd.build_drill(s, ds, value_portfolio(s, ds), rng, scope)
    cache[(rng, scope)] = (time.time(), d)
    return d


def clear_drill_cache() -> None:
    """Forget the stored period views (call after anything that changes them, such as a recorded purchase)."""
    st.session_state.pop("_drill_cache", None)


@st.dialog("Portfolio", width="large")
def portfolio_dialog(payload: dict):
    """Everything behind the portfolio tiles: performance over a chosen period against the market, what moved
    it, the gain or loss since purchase, and each account."""
    from invterm.app.common import data
    from invterm.portfolio import drilldown as dd
    from invterm.portfolio.valuation import value_portfolio

    with data() as (s, ds):
        v = value_portfolio(s, ds)
        accounts = dd.accounts_frame(s, v)
        cash = dd.cash_frame(s, v)
    if not len(v.holdings):
        st.info("No holdings recorded yet, so there is nothing to chart. Add them under Holdings & Import.")
        return
    names = dd.accounts_of(v)
    scopes = [dd.WHOLE] + (names if len(names) > 1 else [])
    want = payload.get("account")
    c1, c2 = st.columns([1.15, 1])
    scope = dd.WHOLE
    if len(scopes) > 1:
        if st.session_state.get("pfd_scope") not in scopes:
            st.session_state["pfd_scope"] = want if want in scopes else dd.WHOLE
        scope = c1.segmented_control("Show", scopes, key="pfd_scope", format_func=dd.short,
                                     label_visibility="collapsed") or dd.WHOLE
    st.session_state.setdefault("pfd_view", payload.get("view") if payload.get("view") in PORTFOLIO_VIEWS
                                else "Performance")
    view = c2.segmented_control("View", PORTFOLIO_VIEWS, key="pfd_view", label_visibility="collapsed") or "Performance"
    h = dd.scoped(v, scope)
    if scope == dd.WHOLE:
        total, day, pl, cash_amt = v.total_base, v.day_change_base, v.unrealised_pl_base, v.cash_base
    else:
        row = accounts[accounts["account"] == scope].iloc[0]
        total, day, pl, cash_amt = row["total £"], row["today £"], row["gain/loss £"], row["cash £"]
    before = total - (day if day is not None and day == day else 0) - cash_amt
    cost = h["cost_base"].sum(min_count=1) if len(h) else None
    k = st.columns(4)
    k[0].metric("Value now", _gbp(total))
    k[1].metric("Today", _gbp(day, True), f"{day / before * 100:+.2f}%" if day is not None and day == day and before > 0
                else None)
    k[2].metric("Gain / loss since you bought", _gbp(pl, True),
                f"{pl / cost * 100:+.2f}%" if pl is not None and pl == pl and cost else None)
    k[3].metric("Cash", _gbp(cash_amt), f"{cash_amt / total * 100:.1f}% of this" if total else None,
                delta_color="off", delta_arrow="off")

    if view == "Performance":
        a, b = st.columns([3, 1])
        if st.session_state.get("pfd_rng") not in dd.RANGES:
            st.session_state["pfd_rng"] = "1M"
        rng = a.segmented_control("Period", dd.RANGES, key="pfd_rng", label_visibility="collapsed") or "1M"
        unit = b.segmented_control("Scale", ["£", "%"], default="£", key="pfd_unit", label_visibility="collapsed") or "£"
        with st.spinner("Loading prices…"):
            d = _drill(rng, scope)
        if not d.ok:
            st.info("There is not enough price history to draw this period yet." + (" " + " ".join(d.notes) if d.notes
                                                                                    else ""))
            return
        st.markdown(f'<div class="am" style="margin:.2rem 0 .1rem">{esc(dd.headline(d))}</div>', unsafe_allow_html=True)
        st.plotly_chart(performance_figure(d, unit == "%"), width="stretch", key=f"pfd_chart_{scope}_{rng}_{unit}",
                        config={"displayModeBar": False})
        if d.estimated:
            st.caption("Some trades were never recorded, so these are estimated from the daily snapshots: "
                       + "; ".join(d.estimated) + ". Add your Revolut statement under Holdings & Import, Buy history, "
                       "to make the figures exact.")
        stx = d.stats
        m = st.columns(4)
        if d.actual:
            m[0].metric("Gain or loss since you started" if stx.get("fresh") else f"Gain or loss over {rng}",
                        _gbp(stx["change £"], True), f"{stx['return %']:+.2f}% on £{stx['money £']:,.0f}")
            for col, (name, x) in zip(m[1:3], (stx.get("benchmarks") or {}).items()):
                col.metric(f"Against the {name}", _gbp(x["gap £"], True),
                           f"{x['gap (pp)']:+.1f} pts · same money there: {_gbp(x['worth £'])}",
                           delta_color="normal" if abs(x["gap £"]) >= 0.005 else "off")
        else:
            m[0].metric(f"Change over {rng}", _gbp(stx["change £"], True), f"{stx['return %']:+.2f}%")
            for col, (name, x) in zip(m[1:3], (stx.get("benchmarks") or {}).items()):
                col.metric(f"Against {name}", f"{x['gap (pp)']:+.1f} pts", f"{_gbp(x['gap £'], True)} · it made "
                           f"{x['return %']:+.1f}%", delta_color="normal" if abs(x["gap (pp)"]) >= 0.05 else "off")
        if stx.get("biggest fall %") is not None:
            m[3].metric("Biggest fall from a high", f"{stx['biggest fall %']:.1f}%",
                        f"low on {stx['biggest fall on']:%d %b}", delta_color="off", delta_arrow="off")
        st.markdown(f"**What moved it over {rng}** · click a row for that holding")
        left, right = st.columns([1, 1.25])
        with left:
            st.plotly_chart(bars_figure(list(d.contrib["ticker"]), list(d.contrib["change £"])), width="stretch",
                            key=f"pfd_contrib_{scope}_{rng}")
        with right:
            shown = d.contrib.drop(columns=["start £"]) if d.actual and stx.get("fresh") else d.contrib
            grid(styled(shown, signed=["change £", "return %", "added (pp)"],
                        dp={"return %": 1, "added (pp)": 2}), key=f"pfd_contrib_t_{scope}_{rng}", kind="security",
                 ticker_col="ticker", column_config={"name": st.column_config.TextColumn("Holding", width="medium")})
        extra = []
        if stx.get("best day"):
            extra.append(f"Best day {stx['best day'][0]:%d %b} ({stx['best day'][1]:+.1f}%), worst "
                         f"{stx['worst day'][0]:%d %b} ({stx['worst day'][1]:+.1f}%), up on {stx['up days']} of "
                         f"{stx['days']} days.")
        if stx.get("volatility %") is not None:
            extra.append(f"Swings: about {stx['volatility %']:.0f}% a year.")
        if d.actual:
            bits = ", ".join(f"the {n} {x['time-weighted %']:+.1f}%" for n, x in (stx.get("benchmarks") or {}).items())
            st.caption(" ".join(extra + [
                "The line is what you really held each day, built from your recorded purchases at each day's closing "
                "price and exchange rate, and it ends at the live value. The grey steps are the money you had put in "
                "by then (less anything taken out), a green triangle is a purchase and a red one a sale. Dotted "
                "lines are the same money, put in and taken out on the same days, in a London-listed tracker of "
                "each index. Per cent is the gain or loss on the most you have had in. "
                f"Measured the standard way that ignores when money was added, you made "
                f"{stx['time-weighted %']:+.1f}%" + (f" against {bits}." if bits else ".") +
                " A dividend paid as cash counts as money back to you. Cash sitting in the account is left out. "
                "The figure differs from \"Gain / loss since you bought\" above, which is the price move alone at "
                "today's exchange rate, as Revolut shows it. Here each purchase counts the pounds you actually paid, "
                "fees included, along with anything you have since sold."]
                + d.notes[:4]))
        else:
            need = ("To see what you really made, the app needs each past purchase. " + "; ".join(d.missing[:6]) +
                    ". Add your Revolut statement under Holdings & Import, Buy history.") if d.missing else ""
            st.caption(" ".join(extra + [
                "The line follows the shares you hold today back through the period, as if you had held them all "
                "along (dividends included, each day's own exchange rate, cash unchanged), and ends at the live "
                "value. It does not replay your buying and selling. Dotted lines are the same money in a "
                "London-listed tracker of each index."
                + (" White dots are the values the app actually recorded." if len(d.recorded) else ""), need]
                + d.notes[:4]))
    elif view == "Today":
        mv = dd.today_moves(v, scope)
        if mv["today £"].notna().any():
            worst = mv.iloc[0]
            st.markdown(f'<div class="am" style="margin:.2rem 0">{esc(worst["ticker"])} is the biggest mover: '
                        f'{_gbp(worst["today £"], True)} ({worst["day %"]:+.2f}%).</div>', unsafe_allow_html=True)
            left, right = st.columns([1, 1.25])
            with left:
                st.plotly_chart(bars_figure(list(mv["ticker"]), list(mv["today £"])), width="stretch",
                                key=f"pfd_today_{scope}")
            with right:
                grid(styled(mv, signed=["today £", "day %", "of the move (pp)"], dp={"day %": 2, "of the move (pp)": 2}),
                     key=f"pfd_today_t_{scope}", kind="security", ticker_col="ticker",
                     column_config={"name": st.column_config.TextColumn("Holding", width="medium")})
            st.caption("The move since each market's previous close, in pounds at today's exchange rate. A US share "
                       "includes pre-market and after-hours trading, as Revolut shows it.")
        else:
            st.info("No price moves yet today.")
    elif view == "Since you bought":
        sb = dd.since_bought(v, scope)
        left, right = st.columns([1, 1.25])
        with left:
            st.plotly_chart(bars_figure(list(sb["ticker"]), list(sb["gain/loss £"])), width="stretch",
                            key=f"pfd_gain_{scope}")
        with right:
            grid(styled(sb, signed=["gain/loss £", "return %"], dp={"return %": 1, "share of gain/loss %": 0}),
                 key=f"pfd_gain_t_{scope}", kind="security", ticker_col="ticker",
                 column_config={"name": st.column_config.TextColumn("Holding", width="medium"),
                                "share of gain/loss %": None})
        st.caption("What you paid (your average price, as Revolut shows it) against what each holding is worth now. "
                   "Foreign holdings use today's exchange rate on both sides, so this is the price move only.")
    else:
        st.markdown("**Accounts** · pick one above to see its own performance")
        _ORIG_DATAFRAME(styled(accounts.assign(account=accounts["account"]),
                               signed=["today £", "today %", "gain/loss £", "return %"],
                               dp={"of portfolio %": 1, "today %": 2, "return %": 1}), hide_index=True,
                        key="pfd_accounts", width="stretch")
        if len(cash):
            st.markdown("**Cash**")
            _ORIG_DATAFRAME(styled(cash), hide_index=True, key="pfd_cash", width="stretch")
        else:
            st.caption("No cash recorded.")
        st.caption("Cash is what you entered or imported; the app does not connect to Revolut.")
