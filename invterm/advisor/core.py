"""The advisor: what it is told, what it costs, and the call to Claude.

Design notes
- The model is Claude Opus 5.5 (`claude-opus-5-5`), chosen by the owner of this app. Thinking is adaptive (it
  cannot be turned off on this model); `effort` controls depth and spend.
- The snapshot of the terminal goes into the FIRST message of a conversation and is not rebuilt on later
  turns, so follow-up questions re-read it from the prompt cache at a tenth of the price.
- Every answer's token usage is priced and added to this month's total; when the total reaches the monthly
  cap the advisor stops answering until the cap is raised or the month ends. No answer is ever cut short to
  save money: the cap is checked before a question is sent.
- Secrets: the key is read from the environment / .env only and never logged or shown.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.config import get_settings
from invterm.db import models as m
from invterm.db.session import get_setting, set_setting

MODEL = "claude-opus-5-5"
MODEL_NAME = "Claude Opus 5.5"
# US dollars per million tokens (Anthropic's published first-party prices for this model)
PRICE = {"input": 4.00, "output": 20.00, "cache_read": 0.20, "cache_write": 5.00}
FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_TOKENS = 6000
USD_GBP_FALLBACK = 0.79  # only used when no live rate can be had; the page says which was used

DEFAULTS = {"monthly_cap_gbp": 5.0, "effort": "medium"}
EFFORTS = {"low": "Quick (cheapest)", "medium": "Balanced", "high": "Deep (costs more)"}

SYSTEM = """You are the investment advisor built into a private, single-user research terminal. Your user is \
a UK retail investor who is not a finance professional. They hold a Stocks & Shares ISA and a General \
Investment Account at Revolut, think in pounds, and place every trade themselves in the Revolut app.

How to advise
- Give a direct recommendation first (for example: buy, hold, trim, sell, wait, or "not enough to go on"), \
then the two or three reasons that matter most, then what would change your mind. Be decisive where the \
evidence supports it and say plainly when it does not.
- Size advice to this user: use the pound amounts, percentages, account types and limits in the snapshot. \
Remember UK specifics where relevant: the ISA is tax-free and has a yearly allowance, the general account \
is subject to capital gains tax, and US shares carry currency risk and a foreign-exchange fee.
- Use only the figures in the terminal snapshot and the conversation for prices, holdings and news. Each \
figure carries its source and freshness; if something is marked stale, delayed or closed, say so when it \
matters. If a number you need is not there, say it is missing rather than guessing it, and tell the user \
which terminal code would show it (for example `AAPL DES` or `HMAP`).
- General knowledge about companies, sectors and how markets work is welcome, but flag it as background \
that may be out of date, because your training has a cut-off and markets move.
- Never invent a price, a date, an earnings figure or a news item.
- The terminal's swing-trading rules were back-tested and did not show a reliable edge after costs. If you \
discuss a swing setup, say that plainly and keep position sizes within the swing pot's risk per trade.
- You cannot place trades, move money or see the Revolut account. Say what to do; the user does it.

Style
- Plain English, short sentences, no jargon without a five-word explanation. Usually under 200 words unless \
the user asks for depth. Use a short list when comparing options. Money in pounds unless the user asks \
otherwise.
- This is personal research support, not regulated financial advice. Say so once in a conversation, in one \
short line, the first time you recommend an action; do not repeat it in every answer."""


# --------------------------------------------------------------------------- key, settings, cost
def api_key() -> str | None:
    """The user's own Anthropic key: INVTERM_ANTHROPIC_API_KEY in .env (ANTHROPIC_API_KEY also accepted)."""
    st = get_settings()
    key = st.anthropic_api_key.get_secret_value() if st.anthropic_api_key else None
    return (key or os.environ.get("ANTHROPIC_API_KEY") or "").strip() or None


def available() -> bool:
    return bool(api_key())


def config(s: Session) -> dict:
    cfg = dict(DEFAULTS)
    cfg.update({k: v for k, v in (get_setting(s, "advisor", None) or {}).items() if k in DEFAULTS})
    if cfg["effort"] not in EFFORTS:
        cfg["effort"] = DEFAULTS["effort"]
    try:
        cfg["monthly_cap_gbp"] = max(0.0, float(cfg["monthly_cap_gbp"]))
    except (TypeError, ValueError):
        cfg["monthly_cap_gbp"] = DEFAULTS["monthly_cap_gbp"]
    return cfg


def save_config(s: Session, **changes) -> dict:
    cfg = config(s)
    cfg.update({k: v for k, v in changes.items() if k in DEFAULTS})
    set_setting(s, "advisor", cfg)
    return config(s)


def cost_usd(usage: dict) -> float:
    """Price one answer from its token counts (input excludes cached tokens, as the API reports them)."""
    return (usage.get("input", 0) * PRICE["input"] + usage.get("output", 0) * PRICE["output"]
            + usage.get("cache_read", 0) * PRICE["cache_read"]
            + usage.get("cache_write", 0) * PRICE["cache_write"]) / 1_000_000


def usage_from(message) -> dict:
    u = getattr(message, "usage", None)
    g = lambda k: int(getattr(u, k, 0) or 0)  # noqa: E731
    return {"input": g("input_tokens"), "output": g("output_tokens"), "cache_read": g("cache_read_input_tokens"),
            "cache_write": g("cache_creation_input_tokens")}


def usage_so_far(stream, text: str) -> dict:
    """Tokens of an answer that was cut off. The input count is known from the start; the output is estimated from
    the text at about three characters a token (the exact figure only comes with the end of the answer)."""
    try:
        usage = usage_from(stream.current_message_snapshot)
    except Exception:  # noqa: BLE001 - nothing had arrived yet
        return {}
    usage["output"] = max(usage["output"], len(text) // 3)
    return usage


def month_key(d: date | None = None) -> str:
    return (d or date.today()).strftime("%Y-%m")


def month_usage(s: Session, d: date | None = None) -> dict:
    row = (get_setting(s, "advisor_usage", None) or {}).get(month_key(d)) or {}
    return {"questions": int(row.get("questions", 0)), "usd": float(row.get("usd", 0.0)),
            "input": int(row.get("input", 0)), "output": int(row.get("output", 0)),
            "cache_read": int(row.get("cache_read", 0)), "cache_write": int(row.get("cache_write", 0))}


def record_usage(s: Session, usage: dict, d: date | None = None) -> dict:
    """Add one answer to this month's running total (kept for 12 months)."""
    allu = dict(get_setting(s, "advisor_usage", None) or {})
    cur = month_usage(s, d)
    cur["questions"] += 1
    for k in ("input", "output", "cache_read", "cache_write"):
        cur[k] += int(usage.get(k, 0))
    cur["usd"] = round(cur["usd"] + cost_usd(usage), 6)
    allu[month_key(d)] = cur
    for old in sorted(allu)[:-12]:
        allu.pop(old)
    set_setting(s, "advisor_usage", allu)
    return cur


def usd_to_gbp(ds=None) -> tuple[float, str]:
    """(rate, where it came from)."""
    if ds is not None:
        try:
            r = ds.convert(1.0, "USD", "GBP")
            if r and 0.3 < r < 1.5:
                return float(r), "live rate"
        except Exception:  # noqa: BLE001 - the cost meter must never break the page
            pass
    return USD_GBP_FALLBACK, "estimate"


@dataclass
class Budget:
    spent_gbp: float
    cap_gbp: float
    questions: int
    avg_gbp: float | None
    rate_note: str

    @property
    def left_gbp(self) -> float:
        return max(0.0, self.cap_gbp - self.spent_gbp)

    @property
    def blocked(self) -> bool:
        return self.spent_gbp >= self.cap_gbp

    @property
    def line(self) -> str:
        avg = f" · about {self.avg_gbp * 100:.1f}p a question" if self.avg_gbp else ""
        return (f"£{self.spent_gbp:.2f} of £{self.cap_gbp:.2f} used this month · {self.questions} "
                f"question{'' if self.questions == 1 else 's'}{avg}")


def budget(s: Session, ds=None, d: date | None = None) -> Budget:
    u, cfg = month_usage(s, d), config(s)
    rate, note = usd_to_gbp(ds)
    spent = u["usd"] * rate
    return Budget(round(spent, 4), cfg["monthly_cap_gbp"], u["questions"],
                  spent / u["questions"] if u["questions"] else None, note)


# --------------------------------------------------------------------------- what the advisor is shown
def _n(v, dp=2, pre="", suf="") -> str:
    try:
        if v is None or v != v:
            return "n/a"
        return f"{pre}{float(v):,.{dp}f}{suf}"
    except (TypeError, ValueError):
        return "n/a"


def _sgn(v, dp=2, suf="%") -> str:
    try:
        if v is None or v != v:
            return "n/a"
        return f"{float(v):+,.{dp}f}{suf}"
    except (TypeError, ValueError):
        return "n/a"


def portfolio_block(s: Session, v) -> list[str]:
    out = [f"PORTFOLIO (pounds; prices as fetched by the terminal): total £{v.total_base:,.2f}, of which cash "
           f"£{v.cash_base:,.2f}. Today {_sgn(v.day_change_base, 2, '')} GBP ({_sgn(v.day_change_pct)}). "
           f"Unrealised gain/loss {_sgn(v.unrealised_pl_base, 2, '')} GBP."]
    if len(v.holdings):
        for r in v.holdings.sort_values("value_base", ascending=False).to_dict("records"):
            w = (r["value_base"] / v.total_base * 100) if r.get("value_base") and v.total_base else None
            out.append(f"- {r['ticker']} ({r.get('name') or 'n/a'}) in {r['account']}: {_n(r['shares'], 4)} shares, "
                       f"avg {_n(r['avg_price'])} {r['currency']}, now {_n(r['price'])} "
                       f"[{r.get('price_source') or 'n/a'}{', STALE' if r.get('stale') else ''}], value "
                       f"£{_n(r.get('value_base'))} ({_n(w, 1)}% of portfolio), gain/loss {_sgn(r.get('return_pct'))}, "
                       f"today {_sgn(r.get('day_change_pct'))}.")
    else:
        out.append("- No holdings recorded.")
    for i in v.issues[:4]:
        out.append(f"- Data issue: {i}")
    return out


def plan_block(s: Session, v) -> list[str]:
    out = []
    try:
        from invterm.planning.isa import isa_status

        st = isa_status(s)
        out.append(f"ISA {st.tax_year}: £{st.subscribed:,.2f} of £{st.allowance:,.0f} allowance used, "
                   f"£{st.remaining:,.2f} left, {st.days_left} days to the end of the tax year.")
    except Exception:  # noqa: BLE001
        pass
    try:
        from invterm.swing import book as B

        bk = B.get_book(s)
        pot = B.pot_status(s, v, bk)
        out.append(f"SWING POT (rules the user set): {bk['pot_pct']:g}% of the portfolio = £{pot.pot_size:,.0f}; "
                   f"£{pot.in_positions:,.0f} in positions, £{pot.free:,.0f} free; risk per trade "
                   f"£{pot.risk_per_trade:,.0f}; {pot.open_count} open, {pot.slots} slots left.")
        out += [f"- {n}" for n in pot.notes[:3]]
        out.append("Swing rules back-test: " + B.expectation_line(B.latest_backtest(s)))
        df, meta = B.latest_setups(s)
        if df is not None and len(df):
            cols = [c for c in ("ticker", "setup", "entry", "stop", "target") if c in df.columns]
            out.append(f"Latest swing setups scan (run {str((meta or {}).get('run_at') or 'time n/a')[:16]}): "
                       + "; ".join(", ".join(f"{c} {r[c]}" for c in cols) for r in df.head(5).to_dict("records")))
    except Exception:  # noqa: BLE001
        pass
    limits = get_setting(s, "risk_limits", None) or {}
    if limits:
        out.append("Risk limits set in the app: " + ", ".join(f"{k}={v}" for k, v in list(limits.items())[:8]))
    return out


def market_block(board, taken: datetime | None) -> list[str]:
    if board is None or not len(board):
        return ["MARKETS: no market board available."]
    from invterm.terminal.freshness import _ago

    age = _ago(datetime.now(timezone.utc) - taken) if taken else "time unknown"
    out = [f"MARKETS (board fetched {age}; US near real time, other exchanges about 15 min delayed, closed "
           "markets show the last close):"]
    keep = ["US", "UK & Europe", "Asia-Pacific", "Futures & vol", "US sectors", "US yields", "FX", "Commodities",
            "Crypto"]
    for g in keep:
        sub = board[board["group"] == g].drop_duplicates("ticker")
        if not len(sub):
            continue
        bits = []
        for r in sub.to_dict("records"):
            if r.get("unit") == "%":
                bits.append(f"{r['label']} {_n(r['last'], 3)}% ({_sgn(r.get('chg'), 3, 'pp')})")
            else:
                bits.append(f"{r['label']} {_n(r['last'], 4 if r.get('unit') == 'x' else 2)} ({_sgn(r.get('chg_pct'))})")
        out.append(f"- {g}: " + "; ".join(bits))
    return out


def news_block(s: Session, held: list[str], limit: int = 14) -> list[str]:
    since = datetime.now(timezone.utc) - timedelta(days=3)
    rows = list(s.scalars(select(m.NewsItem).where(m.NewsItem.published_at >= since)
                          .order_by(m.NewsItem.published_at.desc()).limit(120)))
    mine = [r for r in rows if r.ticker in held][:6]
    rest = [r for r in rows if r not in mine and (r.source or "").startswith("rss:")][: max(0, limit - len(mine))]
    out = ["NEWS HEADLINES in the terminal (last 3 days; headlines only, not checked by you):"]
    for r in mine + rest:
        when = r.published_at.strftime("%d %b %H:%M") if r.published_at else "n/a"
        out.append(f"- [{when}] {r.ticker + ': ' if r.ticker else ''}{r.title} ({r.publisher or r.source})")
    return out if len(out) > 1 else ["NEWS: nothing stored in the last 3 days."]


def alerts_block(s: Session, limit: int = 6) -> list[str]:
    rows = list(s.scalars(select(m.AlertEvent).where(m.AlertEvent.acknowledged.is_(False))
                          .order_by(m.AlertEvent.created_at.desc()).limit(limit)))
    return (["OPEN ALERTS:"] + [f"- [{r.created_at:%d %b %H:%M}] {r.severity}: {r.message[:220]}" for r in rows]) \
        if rows else []


def security_block(ticker: str, fetch: Callable | None = None) -> list[str]:
    """What the terminal shows for the security in focus (quote plus headline fundamentals)."""
    if not ticker:
        return []
    try:
        if fetch is None:
            from invterm.terminal import security as sec

            q, inf = sec.live_quote(ticker), sec.info(ticker)
        else:
            q, inf = fetch(ticker)
    except Exception:  # noqa: BLE001
        return [f"SECURITY IN FOCUS: {ticker} (no data could be fetched)."]
    if not q.get("price"):
        return [f"SECURITY IN FOCUS: {ticker} (no price available)."]
    from invterm.terminal.freshness import freshness

    fr = freshness(ticker, datetime.now(timezone.utc), source=q.get("source") or "Yahoo")
    pct = (q["price"] / q["prev"] - 1) * 100 if q.get("prev") else None
    g = inf.get
    out = [f"SECURITY IN FOCUS: {ticker} · {g('longName') or g('shortName') or ''} · {g('sector') or g('quoteType') or ''}"
           f" · {g('industry') or ''}",
           f"- Price {_n(q['price'])} {q.get('currency') or ''} ({_sgn(pct)} today) [{fr.label}: {fr.detail}]; day "
           f"{_n(q.get('day_low'))}-{_n(q.get('day_high'))}; 52-week {_n(q.get('year_low'))}-{_n(q.get('year_high'))}."]
    if (g("quoteType") or "").upper() in ("ETF", "MUTUALFUND"):
        out.append("- This is a fund: company figures (P/E, margins, analyst targets) do not apply. "
                   f"Category {g('category') or 'n/a'}; fund family {g('fundFamily') or 'n/a'}.")
        return out
    frac = lambda k: (g(k) * 100) if g(k) is not None else None  # noqa: E731
    out += [f"- Trailing P/E {_n(g('trailingPE'), 1)}, forward P/E {_n(g('forwardPE'), 1)}, PEG "
            f"{_n(g('trailingPegRatio') or g('pegRatio'))}, price/sales {_n(g('priceToSalesTrailing12Months'), 1)}, "
            f"market cap {_n(g('marketCap') / 1e9 if g('marketCap') else None, 1)}bn, revenue growth "
            f"{_sgn(frac('revenueGrowth'), 1)}, profit margin {_sgn(frac('profitMargins'), 1)}, dividend yield "
            f"{_n(g('dividendYield'))}%, beta {_n(g('beta'))}.",
            f"- Analysts: mean target {_n(g('targetMeanPrice'))} (low {_n(g('targetLowPrice'))}, high "
            f"{_n(g('targetHighPrice'))}), rating {g('recommendationKey') or 'n/a'}, "
            f"{g('numberOfAnalystOpinions') or 'n/a'} analysts. Source: Yahoo, unofficial."]
    return out


def build_context(s: Session, ds, page: str = "", focus: str | None = None, extra: list[str] | None = None,
                  board=None, taken: datetime | None = None, valuation=None, fetch: Callable | None = None) -> str:
    """The snapshot of the terminal a conversation starts from (plain text, a few thousand tokens at most)."""
    if valuation is None:
        from invterm.portfolio.valuation import value_portfolio

        valuation = value_portfolio(s, ds)
    held = list(valuation.holdings["ticker"]) if len(valuation.holdings) else []
    if board is None:
        try:
            from invterm.terminal.monitor import get_board

            board, taken, _, _ = get_board(s, held, timedelta(minutes=10))
        except Exception:  # noqa: BLE001
            board = None
    now = datetime.now(timezone.utc)
    parts = [f"TERMINAL SNAPSHOT taken {now:%A %d %B %Y %H:%M} UTC. The user was on page: {page or 'n/a'}."]
    parts += [""] + portfolio_block(s, valuation)
    plan = plan_block(s, valuation)
    if plan:
        parts += ["", "PLAN AND LIMITS:"] + [p if p.startswith("- ") else f"- {p}" for p in plan]
    if focus:
        parts += [""] + security_block(focus, fetch)
    if extra:
        parts += ["", "ON THE SCREEN:"] + [str(x) for x in extra[:40]]
    parts += [""] + market_block(board, taken)
    al = alerts_block(s)
    if al:
        parts += [""] + al
    parts += [""] + news_block(s, held)
    return "\n".join(parts)


def first_message(context: str, question: str) -> str:
    return f"<terminal_snapshot>\n{context}\n</terminal_snapshot>\n\n{question}"


# --------------------------------------------------------------------------- the call
class AdvisorError(Exception):
    """A plain-English reason the advisor could not answer."""


@dataclass
class Answer:
    text: str
    usage: dict
    usd: float
    model: str
    refused: bool = False
    content: object = None  # the reply's content blocks exactly as returned, to send back on the next turn

    def as_message(self) -> dict:
        return {"role": "assistant", "content": self.content if self.content else self.text}


def _client(key: str | None = None):
    import anthropic

    key = key or api_key()
    if not key:
        raise AdvisorError("No Anthropic API key is set, so the advisor is switched off.")
    return anthropic.Anthropic(api_key=key, max_retries=2, timeout=120.0)


def stream_answer(messages: list[dict], effort: str = "medium", client=None,
                  result: dict | None = None) -> Iterator[str]:
    """Yield the answer as it is written. When the stream ends, `result["answer"]` holds an `Answer`.

    A request the model's safety system declines is re-run on Anthropic's recommended fallback model inside
    the same call (the `fallbacks` option); if the account or SDK does not accept that option the question is
    sent again without it.
    """
    import anthropic

    result = result if result is not None else {}
    client = client or _client()
    common = dict(model=MODEL, max_tokens=MAX_TOKENS, system=SYSTEM, messages=messages,
                  output_config={"effort": effort if effort in EFFORTS else "medium"},
                  cache_control={"type": "ephemeral"})

    def run(open_stream) -> Iterator[str]:
        chunks: list[str] = []
        with open_stream() as stream:
            try:
                for text in stream.text_stream:
                    chunks.append(text)
                    yield text
            except BaseException:  # the page was left, or the line dropped: what was written so far is still billed
                result["partial"] = usage_so_far(stream, "".join(chunks))
                raise
            final = stream.get_final_message()
        usage = usage_from(final)
        refused = getattr(final, "stop_reason", None) == "refusal"
        text = "".join(chunks)
        if refused and not text.strip():
            text = "The model declined to answer that question. Try asking it another way."
            yield text
        elif getattr(final, "stop_reason", None) == "max_tokens":
            tail = "\n\n_(The answer hit its length limit. Ask me to continue if you need the rest.)_"
            text += tail
            yield tail
        blocks = getattr(final, "content", None)
        result["answer"] = Answer(text, usage, cost_usd(usage), getattr(final, "model", MODEL) or MODEL, refused,
                                  blocks if blocks and not refused else None)

    try:
        started = False
        try:
            for t in run(lambda: client.beta.messages.stream(betas=[FALLBACK_BETA], fallbacks="default", **common)):
                started = True
                yield t
        except (anthropic.BadRequestError, anthropic.NotFoundError, TypeError):
            if started:
                raise
            yield from run(lambda: client.messages.stream(**common))
    except anthropic.AuthenticationError:
        raise AdvisorError("Anthropic did not accept the API key. Check it was pasted in full "
                           "(`invterm advisor-key` sets it again).") from None
    except anthropic.PermissionDeniedError:
        raise AdvisorError("This API key is not allowed to use " + MODEL_NAME + ".") from None
    except anthropic.RateLimitError:
        raise AdvisorError("Anthropic is rate-limiting this key right now. Wait a minute and ask again.") from None
    except anthropic.BadRequestError as exc:
        msg = str(getattr(exc, "message", exc))
        if "credit" in msg.lower() or "billing" in msg.lower():
            raise AdvisorError("The Anthropic account has no credit left. Add credit at console.anthropic.com "
                               "(Billing) and ask again.") from None
        raise AdvisorError(f"Anthropic rejected the request: {msg[:200]}") from None
    except anthropic.APIStatusError as exc:
        raise AdvisorError(f"Anthropic had a problem (HTTP {exc.status_code}). Try again shortly.") from None
    except anthropic.APIConnectionError:
        raise AdvisorError("Could not reach Anthropic. Check the internet connection and try again.") from None


def ask(s: Session, ds, question: str, history: list[dict] | None = None, page: str = "",
        focus: str | None = None, client=None, on_text: Callable[[str], None] | None = None) -> Answer:
    """One question, start to finish (used by the command line and tests): checks the cap, builds the snapshot
    for a new conversation, calls the model and records the cost."""
    b = budget(s, ds)
    if b.blocked:
        raise AdvisorError(f"This month's advisor cap is used up ({b.line}). Raise it on the ASK page or with "
                           "`invterm ask --cap 10`.")
    msgs = list(history or [])
    msgs.append({"role": "user", "content": question if msgs
                 else first_message(build_context(s, ds, page, focus), question)})
    box: dict = {}
    try:
        for t in stream_answer(msgs, config(s)["effort"], client, box):
            if on_text:
                on_text(t)
    except BaseException:
        if box.get("partial"):  # stopped half-way: still billed, so still counted
            record_usage(s, box["partial"])
            s.commit()
        raise
    ans: Answer = box["answer"]
    record_usage(s, ans.usage)
    return ans
