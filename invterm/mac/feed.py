"""What the ticker shows: one snapshot of the portfolio and a few markets, and how it is worded.

Nothing here touches macOS, so it is tested like the rest of the app. The snapshot uses the same
valuation and the same free price sources as the Portfolio page, so the ticker and the app agree.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from invterm.app.theme import AMBER, BG, CCY_SYMBOL, DOWN, MONO, MUTED, PANEL, TEXT, UP

log = logging.getLogger("invterm.mac")

DEFAULT_MARKETS = [["S&P 500", "^GSPC"], ["NASDAQ 100", "^NDX"], ["FTSE 100", "^FTSE"], ["GBP/USD", "GBPUSD=X"],
                   ["GOLD", "GC=F"], ["BRENT", "BZ=F"], ["BITCOIN", "BTC-USD"]]
MAX_WATCH = 12
SPEEDS = {"slow": 30, "normal": 55, "fast": 90, "very fast": 140}  # pixels a second the tape slides
DEFAULT_SPEED = "normal"
SCROLL_PX_PER_S = SPEEDS[DEFAULT_SPEED]
QUOTE_MAX_AGE_MIN = 1.0   # the ticker asks for a new price every minute while a market is open
STRIP_HEIGHT = 26


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def snapshot(offline: bool | None = None) -> dict:
    """Portfolio value, each holding and a few markets, priced now. One short database session."""
    from sqlalchemy import select

    from invterm.db import models as m
    from invterm.db.session import get_engine, get_setting, init_db, session_scope
    from invterm.portfolio.valuation import value_portfolio
    from invterm.providers.service import build_data_service

    with session_scope(init_db(get_engine())) as s:
        ds = build_data_service(s, offline=offline)
        ds.quote_max_age = QUOTE_MAX_AGE_MIN
        v = value_portfolio(s, ds)
        holdings = []
        if len(v.holdings):
            session_of = {}
            try:  # just priced, so these come from the store: which session the price is from
                for t, q in ds.get_quotes(list(v.holdings["ticker"])).items():
                    session_of[t] = q.provenance.market_status if q.provenance else None
            except Exception:  # noqa: BLE001
                pass
            for r in v.holdings.sort_values("value_base", ascending=False, na_position="last").to_dict("records"):
                holdings.append({
                    "symbol": r["ticker"], "name": r.get("name"), "price": _num(r.get("price")),
                    "ccy": r.get("currency"), "day_pct": _num(r.get("day_change_pct")),
                    "value": _num(r.get("value_base")), "day_change": _num(r.get("day_change_base")),
                    "return_pct": _num(r.get("return_pct")), "stale": bool(r.get("stale")),
                    "note": {"post": "after hours", "pre": "pre-market", "overnight": "overnight"}.get(session_of.get(r["ticker"].upper()))})
        held = {h["symbol"] for h in holdings}
        markets_cfg = get_setting(s, "ticker_markets", DEFAULT_MARKETS) or []
        watch = [t for t in dict.fromkeys(s.scalars(select(m.WatchlistItem.ticker).order_by(m.WatchlistItem.added_at)))
                 if t and t.upper() not in held][:MAX_WATCH]
        symbols = [sym for _, sym in markets_cfg] + watch
        quotes = {}
        if symbols:
            try:
                quotes = ds.get_quotes(symbols)
            except Exception as exc:  # noqa: BLE001 - the ticker still shows the portfolio
                log.warning("ticker market quotes failed: %s", exc)

        def line(label: str, sym: str) -> dict | None:
            q = quotes.get(sym.upper())
            if q is None or q.price is None:
                return None
            pct = (q.price / q.previous_close - 1.0) * 100.0 if q.previous_close else None
            return {"label": label, "symbol": sym, "price": float(q.price), "ccy": q.currency, "day_pct": pct,
                    "stale": bool(q.stale), "dp": 4 if sym.upper().endswith("=X") else 2}

        markets = [x for x in (line(lab, sym) for lab, sym in markets_cfg) if x]
        watching = [x for x in (line(t, t) for t in watch) if x]
        return {
            "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds"), "base": v.base_currency,
            "total": _num(v.total_base), "day_change": _num(v.day_change_base), "day_pct": _num(v.day_change_pct),
            "cash": _num(v.cash_base), "unrealised": _num(v.unrealised_pl_base),
            "unrealised_pct": _num(v.unrealised_pct), "holdings": holdings, "markets": markets,
            "watching": watching, "issues": list(v.issues)[:5], "sample": bool(v.uses_sample_data),
            "headline": get_setting(s, "ticker_headline", None),
        }


# --------------------------------------------------------------------------- wording
def _sym(ccy: str | None) -> str:
    return CCY_SYMBOL.get(ccy or "", "")


def price_text(price: float | None, ccy: str | None = None, symbol: bool = True, dp: int = 2) -> str:
    if price is None:
        return "—"
    return f"{_sym(ccy) if symbol else ''}{price:,.{dp}f}"


def change_text(pct: float | None) -> tuple[str, str]:
    """('▲0.8%', 'up') / ('▼1.2%', 'down') / ('0.0%', 'flat')."""
    if pct is None:
        return "", "flat"
    if abs(pct) < 0.005:
        return "0.0%", "flat"
    return f"{'▲' if pct > 0 else '▼'}{abs(pct):.1f}%", "up" if pct > 0 else "down"


def money_text(v: float | None, ccy: str = "GBP", dp: int = 0) -> str:
    if v is None:
        return "—"
    return f"{'-' if v < 0 else ''}{_sym(ccy)}{abs(v):,.{dp}f}"


def headline_holding(snap: dict) -> dict | None:
    """The holding named in the menu bar: the one set as `ticker_headline`, else the largest."""
    hs = snap.get("holdings") or []
    want = (snap.get("headline") or "").upper()
    return next((h for h in hs if h["symbol"].upper() == want), hs[0] if hs else None)


def menubar_segments(snap: dict | None, short: bool = False) -> list[tuple[str, str]]:
    """Menu bar text as (text, role) pieces; role is text, up, down or muted."""
    if not snap:
        return [("INVTERM …", "muted")]
    if snap.get("total") is None and not snap.get("holdings"):
        return [("INVTERM", "text")]
    out: list[tuple[str, str]] = []
    h = headline_holding(snap)
    if h and not short:
        chg, role = change_text(h.get("day_pct"))
        out += [(f"{h['symbol'].split('.')[0]} {price_text(h.get('price'), h.get('ccy'), symbol=False)} ", "text"),
                (chg, role), ("  ", "text")]
    chg, role = change_text(snap.get("day_pct"))
    out += [(money_text(snap.get("total"), snap.get("base") or "GBP") + " ", "text"), (chg, role)]
    return out


def menu_rows(snap: dict | None) -> list[dict]:
    """Rows of the dropdown: {'kind': header|holding|market|note|sep, 'segments': [...], 'symbol': ...}."""
    if not snap:
        return [{"kind": "note", "segments": [("Loading prices…", "muted")]}]
    base = snap.get("base") or "GBP"
    rows: list[dict] = []
    chg, role = change_text(snap.get("day_pct"))
    day = snap.get("day_change")
    rows.append({"kind": "header", "segments": [
        (f"{'Portfolio':<11}{money_text(snap.get('total'), base, 2):>12}  ", "text"),
        (f"{chg:>7}", role), (f"  {money_text(day, base, 2)} today" if day is not None else "", role)]})
    if snap.get("unrealised") is not None:
        up = "up" if snap["unrealised"] >= 0 else "down"
        pct = snap.get("unrealised_pct")
        rows.append({"kind": "note", "segments": [
            (f"{'Unrealised':<11}{money_text(snap['unrealised'], base, 2):>12}", up),
            (f"  {pct:+.1f}%" if pct is not None else "", up)]})
    rows.append({"kind": "sep"})
    for h in snap.get("holdings") or []:
        chg, role = change_text(h.get("day_pct"))
        tail = f"  {h['note']}" if h.get("note") else ("  stale" if h.get("stale") else "")
        rows.append({"kind": "holding", "symbol": h["symbol"], "segments": [
            (f"{h['symbol']:<9}{price_text(h.get('price'), h.get('ccy')):>10}  ", "text"), (f"{chg:>7}", role),
            (f"  {money_text(h.get('value'), base):>8}", "muted"), (tail, "muted")]})
    if snap.get("cash"):
        rows.append({"kind": "note", "segments": [(f"{'Cash':<9}{money_text(snap['cash'], base, 2):>10}", "muted")]})
    for group in ("markets", "watching"):
        if snap.get(group):
            rows.append({"kind": "sep"})
        for q in snap.get(group) or []:
            chg, role = change_text(q.get("day_pct"))
            rows.append({"kind": "market", "symbol": q["symbol"], "segments": [
                (f"{q['label'][:11]:<12}{price_text(q.get('price'), None, False, q.get('dp', 2)):>11}  ", "text"),
                (f"{chg:>7}", role)]})
    rows.append({"kind": "sep"})
    try:
        t = datetime.fromisoformat(snap["as_of"]).astimezone().strftime("%H:%M")
    except (KeyError, ValueError):
        t = "?"
    rows.append({"kind": "note", "segments": [
        (f"Updated {t} · free Yahoo prices{' · SAMPLE DATA' if snap.get('sample') else ''}", "muted")]})
    for issue in snap.get("issues") or []:
        rows.append({"kind": "note", "segments": [(f"! {issue[:70]}", "muted")]})
    return rows


def strip_items(snap: dict | None) -> list[dict]:
    """What slides across the strip, in order: your holdings, the portfolio total, markets, watchlist."""
    if not snap:
        return []
    base = snap.get("base") or "GBP"
    items = []
    for h in snap.get("holdings") or []:
        chg, d = change_text(h.get("day_pct"))
        items.append({"id": "h:" + h["symbol"], "k": h["symbol"].split(".")[0], "own": True,
                      "p": price_text(h.get("price"), h.get("ccy")), "c": chg, "d": d,
                      "tag": {"after hours": "AH", "pre-market": "PRE"}.get(h.get("note") or "", ""),
                      "stale": bool(h.get("stale"))})
    if snap.get("total") is not None:
        chg, d = change_text(snap.get("day_pct"))
        day = snap.get("day_change")
        items.append({"id": "total", "k": "PORTFOLIO", "own": True, "total": True,
                      "p": money_text(snap["total"], base, 2), "c": chg, "d": d,
                      "tag": f"{money_text(day, base, 2)} today" if day is not None else ""})
    for group in ("markets", "watching"):
        for q in snap.get(group) or []:
            chg, d = change_text(q.get("day_pct"))
            items.append({"id": "m:" + q["symbol"], "k": q["label"].upper(), "own": False,
                          "p": price_text(q.get("price"), None, False, q.get("dp", 2)), "c": chg, "d": d, "tag": "",
                          "stale": bool(q.get("stale"))})
    return items


def strip_js(snap: dict | None) -> str:
    """The call that hands a new snapshot to the strip page."""
    return f"window.setItems({json.dumps(strip_items(snap))});"


def speed_px(name) -> int:
    """Pixels a second for a speed name; anything unknown is the normal speed."""
    return SPEEDS.get(str(name or "").lower(), SPEEDS[DEFAULT_SPEED])


def speed_js(name) -> str:
    return f"window.setSpeed({speed_px(name)});"


def paused_js(paused: bool) -> str:
    return f"window.setPaused({'true' if paused else 'false'});"


def strip_html(initial: dict | None = None, speed: str | None = None, paused: bool = False) -> str:
    """The ticker tape page. Prices slide right to left at a steady speed; values update in place and flash
    green or red when they change. A click pauses the tape and shows a PAUSED label; another click carries
    on. Speed and pause can also be set from outside (setSpeed, setPaused). No network, no external files."""
    return (_STRIP_HTML.replace("__BG__", BG).replace("__PANEL__", PANEL).replace("__TEXT__", TEXT)
            .replace("__MUTED__", MUTED).replace("__AMBER__", AMBER).replace("__UP__", UP).replace("__DOWN__", DOWN)
            .replace("__MONO__", MONO).replace("__SPEED__", str(speed_px(speed)))
            .replace("__PAUSED__", "true" if paused else "false")
            .replace("__HEIGHT__", str(STRIP_HEIGHT)).replace("__INITIAL__", json.dumps(strip_items(initial))))


_STRIP_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>Ticker</title>
<style>
  html, body { margin: 0; height: 100%; overflow: hidden; background: __BG__; cursor: default;
               -webkit-user-select: none; user-select: none; }
  body { font: 600 12.5px/__HEIGHT__px __MONO__; color: __TEXT__; font-variant-numeric: tabular-nums; }
  #tape { display: flex; width: max-content; height: __HEIGHT__px; will-change: transform;
          animation: slide var(--secs, 60s) linear infinite; }
  body.paused #tape { animation-play-state: paused; }
  #paused { display: none; position: fixed; left: 0; top: 0; height: __HEIGHT__px; padding: 0 12px 0 10px;
            background: __AMBER__; color: #111; font-weight: 700; letter-spacing: .06em; z-index: 2;
            box-shadow: 6px 0 10px __BG__; }
  body.paused #paused { display: block; }
  @keyframes slide { from { transform: translateX(0); } to { transform: translateX(calc(-1 * var(--shift, 50%))); } }
  .set { display: flex; flex: none; }
  .it { display: flex; align-items: baseline; gap: 7px; padding: 0 16px; white-space: nowrap;
        border-right: 1px solid rgba(255,255,255,.08); }
  .k { color: __MUTED__; letter-spacing: .04em; }
  .own .k { color: __AMBER__; }
  .total { background: __PANEL__; }
  .p { min-width: 4ch; text-align: right; border-radius: 2px; padding: 0 2px; transition: background-color 1.2s; }
  .c.up { color: __UP__; } .c.down { color: __DOWN__; } .c.flat { color: __MUTED__; }
  .tag { color: __MUTED__; font-weight: 500; font-size: 10.5px; }
  .stale .p, .stale .c { opacity: .55; }
  .flash-up { background-color: rgba(61,220,132,.35); transition: none; }
  .flash-down { background-color: rgba(255,92,92,.35); transition: none; }
  #empty { padding: 0 14px; color: __MUTED__; font-weight: 500; }
  @media (prefers-reduced-motion: reduce) { #tape { animation: none; } }
</style></head>
<body><div id="paused">PAUSED · CLICK TO RESUME</div><div id="tape"><div id="empty">Loading prices…</div></div>
<script>
(function () {
  var SPEED = __SPEED__, tape = document.getElementById('tape'), ids = '', last = {};
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
    return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]; }); }
  function itemHtml(it) {
    return '<div class="it' + (it.own ? ' own' : '') + (it.total ? ' total' : '') + (it.stale ? ' stale' : '') +
      '" data-id="' + esc(it.id) + '"><span class="k">' + esc(it.k) + '</span><span class="p">' + esc(it.p) +
      '</span><span class="c ' + esc(it.d) + '">' + esc(it.c) + '</span><span class="tag">' + esc(it.tag) +
      '</span></div>';
  }
  function layout() {
    var first = tape.querySelector('.set');
    if (!first) { return; }
    var w = first.getBoundingClientRect().width;
    if (!w) { return; }
    tape.style.setProperty('--shift', w + 'px');
    tape.style.setProperty('--secs', Math.max(8, w / SPEED) + 's');
  }
  function build(items) {
    var one = items.map(itemHtml).join('');
    tape.innerHTML = '<div class="set">' + one + '</div>';
    var w = tape.firstChild.getBoundingClientRect().width || 1;
    var copies = Math.ceil(window.innerWidth / w) + 1, html = '';
    for (var i = 0; i < copies; i++) { html += '<div class="set">' + one + '</div>'; }
    tape.innerHTML = html;
    layout();
  }
  function patch(items) {
    items.forEach(function (it) {
      var was = last[it.id], flash = was && was.p !== it.p ? (it.d === 'down' ? 'flash-down' : 'flash-up') : '';
      tape.querySelectorAll('[data-id="' + it.id.replace(/"/g, '') + '"]').forEach(function (el) {
        var p = el.querySelector('.p'), c = el.querySelector('.c');
        p.textContent = it.p; c.textContent = it.c; c.className = 'c ' + it.d;
        el.querySelector('.tag').textContent = it.tag;
        el.classList.toggle('stale', !!it.stale);
        if (flash) { p.classList.add(flash); setTimeout(function () { p.classList.remove(flash); }, 80); }
      });
    });
    layout();
  }
  window.setItems = function (items) {
    if (!items || !items.length) { return; }
    var now = items.map(function (it) { return it.id; }).join('|');
    if (now === ids) { patch(items); } else { ids = now; build(items); }
    last = {}; items.forEach(function (it) { last[it.id] = it; });
  };
  function tell(paused) {  // let the menu bar item know, so its tick mark matches
    try { window.webkit.messageHandlers.ticker.postMessage(paused ? 'paused' : 'running'); } catch (e) {}
  }
  window.setPaused = function (on) { document.body.classList.toggle('paused', !!on); };
  window.setSpeed = function (px) { px = Number(px); if (px > 0) { SPEED = px; layout(); } };
  document.addEventListener('click', function () {
    var on = !document.body.classList.contains('paused');
    window.setPaused(on); tell(on);
  });
  window.setPaused(__PAUSED__);
  window.addEventListener('resize', function () { var keep = Object.keys(last).map(function (k) { return last[k]; });
    if (keep.length) { ids = ''; window.setItems(keep); } });
  window.setItems(__INITIAL__);
})();
</script></body></html>
"""
