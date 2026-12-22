"""The investment hub: heatmaps, freshness badges, the per-security verdict and the AI advisor (no network:
the advisor is driven by a stand-in client)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

UTC = timezone.utc
MON = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)   # a Monday: London and New York both open
SAT = datetime(2026, 12, 5, 18, 0, tzinfo=UTC)


# --------------------------------------------------------------------------- freshness
def test_freshness_by_market():
    from invterm.terminal.freshness import freshness

    just = MON - timedelta(seconds=40)
    assert freshness("GOOGL", just, MON).label == "LIVE"
    lse = freshness("CSP1.L", just, MON)
    assert lse.label == "DELAYED" and "15 min" in lse.detail
    assert freshness("7203.T", just, MON).label == "CLOSED"          # Tokyo is shut at 15:00 UTC
    assert freshness("^GSPC", just, MON).label == "DELAYED"          # indices: delayed on the free feed
    assert freshness("BTC-USD", SAT - timedelta(seconds=5), SAT).label == "LIVE"
    assert freshness("GBPUSD=X", SAT, SAT).label == "CLOSED"         # currencies shut at the weekend
    assert freshness("GOOGL", MON - timedelta(hours=2), MON).label == "STALE"
    assert freshness("GOOGL", None, MON).label == "NO DATA"
    for sym in ("GOOGL", "CSP1.L", "^GSPC", "ES=F", "000001.SS"):     # nothing claims to be live on a Saturday
        assert freshness(sym, SAT, SAT).label == "CLOSED", sym
    assert freshness("GOOGL", just, MON, source="Finnhub real time", delay_min=0).detail.startswith("near real time")


def test_panel_badge_is_the_least_fresh_open_market():
    from invterm.terminal.freshness import panel

    just = MON - timedelta(seconds=10)
    assert panel(["GOOGL", "AAPL"], just, MON).label == "LIVE"
    assert panel(["GOOGL", "CSP1.L"], just, MON).label == "DELAYED"
    assert panel(["GOOGL", "CSP1.L"], MON - timedelta(hours=1), MON).label == "STALE"
    assert panel(["GOOGL", "CSP1.L", "^FTSE"], SAT, SAT).label == "CLOSED"
    assert panel([], None, MON).label == "NO DATA"


# --------------------------------------------------------------------------- heatmaps
def test_heatmap_groups_are_well_formed():
    from invterm.providers.markets import is_plausible_ticker
    from invterm.terminal.universe import HEATMAP_HOME, HEATMAPS

    assert set(HEATMAP_HOME) <= set(HEATMAPS)
    assert len(HEATMAPS["US sectors"]) == 11 and len(HEATMAPS["Europe sectors"]) >= 12
    for group, items in HEATMAPS.items():
        syms = [s for _, s in items]
        assert len(syms) == len(set(syms)), group
        assert all(is_plausible_ticker(s) for s in syms), group


def test_heatmap_rows_and_leaders():
    from invterm.terminal import heatmap as H

    groups = {"G": [("Up", "AAA"), ("Down", "BBB"), ("Missing", "CCC"), ("Flat", "DDD")]}
    quotes = {"AAA": {"last": 110.0, "prev": 100.0, "as_of": "2026-12-04", "spark": [90, 92, 95, 99, 100, 100, 110]},
              "BBB": {"last": 95.0, "prev": 100.0, "as_of": "2026-12-04", "spark": [100, 95]},
              "DDD": {"last": 50.0, "prev": None, "spark": []}}
    df = H.rows_from(groups, quotes)
    assert list(df["label"]) == ["Up", "Down", "Flat"]               # no price, no tile
    up = df.set_index("label").loc["Up"]
    assert up["chg_pct"] == pytest.approx(10.0) and up["wk_pct"] == pytest.approx((110 / 92 - 1) * 100)
    assert df.set_index("label").loc["Down"]["wk_pct"] == pytest.approx(-5.0)
    flat = df.set_index("label").loc["Flat"]
    assert flat["chg_pct"] != flat["chg_pct"] and flat["wk_pct"] != flat["wk_pct"]   # unknown, not zero
    top, bottom = H.leaders(df, "chg_pct", 1)
    assert list(top["label"]) == ["Up"] and list(bottom["label"]) == ["Down"]


def test_heatmap_fetch_caches_and_survives_a_failed_refresh():
    from invterm.terminal import heatmap as H

    H._CACHE.clear()
    calls = []

    def good(syms):
        calls.append(list(syms))
        return {s: {"last": 10.0, "prev": 9.0, "spark": [9, 10]} for s in syms}, []

    df, errors, at = H.heat_rows(["US sectors"], fetcher=good)
    assert len(df) == 11 and not errors and len(calls) == 1

    def boom(syms):
        raise RuntimeError("network down")

    df2, errors2, at2 = H.heat_rows(["US sectors"], fetcher=boom)
    assert len(df2) == 11 and errors2 and at2 == at                  # the last good map, with a note
    assert H.heat_rows(["nonsense"], fetcher=good)[0].empty
    H._CACHE.clear()


# --------------------------------------------------------------------------- verdict
def _row(**kw):
    base = {"ticker": "XYZ", "price": 100.0, "currency": "USD", "lt_label": "BUY", "lt_score": 72.0,
            "lt_confidence": "High", "fair_value": 120.0, "upside": 0.2, "valuation_label": "undervalued",
            "trend": "Uptrend", "above_sma200": True, "rsi14": 55.0, "swing_label": "HOLD", "swing_score": 50.0,
            "swing_entry_low": 98.0, "swing_entry_high": 100.0, "swing_stop": 94.0, "swing_target": 110.0,
            "swing_rr": 2.5, "held": False, "price_stale": False}
    base.update(kw)
    return base


def test_verdict_for_a_company():
    from invterm.research.verdict import verdict

    v = verdict(_row(), "Tested 2023-2026 with costs: lost money.")
    assert v["stance"] == "BUY" and v["headline"].startswith("Buy") and "cheap" in v["headline"]
    text = " ".join(v["lines"])
    assert "72 out of 100" in text and "+20% to fair value" in text and "stop 94.00" in text
    assert v["caveats"] == ["Tested 2023-2026 with costs: lost money."]   # a swing plan never goes out alone


def test_verdict_reads_long_valuation_labels_and_flags_low_confidence():
    from invterm.research.verdict import verdict

    v = verdict(_row(lt_label="HOLD", lt_confidence="low", upside=-0.36, fair_value=64.0,
                     valuation_label="overvalued (single method, low confidence)", swing_label=None, held=True))
    assert "expensive" in v["headline"] and "above the model's fair value" in " ".join(v["lines"])
    assert "You already hold this." in v["lines"]
    assert any("Low confidence" in c for c in v["caveats"])


def test_verdict_never_scores_a_fund_as_a_company():
    """An ETF has no revenue or margins: the company score would be SELL for 'insufficient data'."""
    from invterm.research.verdict import verdict

    v = verdict(_row(lt_label="SELL", lt_score=30.0, lt_confidence="low", fair_value=None, upside=None,
                     valuation_label=None), is_fund=True)
    assert v["stance"] == "FUND" and "Sell" not in v["headline"]
    assert not any("SELL" in line for line in v["lines"])
    assert verdict(_row(lt_label=None, swing_label=None, fair_value=None))["stance"] == "NO VIEW"


# --------------------------------------------------------------------------- advisor: money
def test_advisor_cost_and_monthly_total(session):
    from invterm.advisor import core as A

    use = {"input": 3000, "output": 1000, "cache_read": 10_000, "cache_write": 1000}
    assert A.cost_usd(use) == pytest.approx(3000 * 4e-6 + 1000 * 20e-6 + 10_000 * 0.2e-6 + 1000 * 5e-6)
    assert A.month_usage(session)["questions"] == 0
    A.record_usage(session, use, date(2026, 12, 5))
    A.record_usage(session, use, date(2026, 12, 6))
    A.record_usage(session, use, date(2027, 1, 2))
    dec = A.month_usage(session, date(2026, 12, 31))
    assert dec["questions"] == 2 and dec["usd"] == pytest.approx(2 * A.cost_usd(use))
    assert A.month_usage(session, date(2027, 1, 31))["questions"] == 1     # a new month starts from zero


def test_advisor_budget_cap(session):
    from invterm.advisor import core as A

    assert A.config(session) == A.DEFAULTS
    A.save_config(session, monthly_cap_gbp=0.05, effort="nonsense", made_up=1)
    cfg = A.config(session)
    assert cfg == {"monthly_cap_gbp": 0.05, "effort": "medium"}
    assert not A.budget(session).blocked
    A.record_usage(session, {"input": 10_000, "output": 2_000})           # 8 cents, about 6p
    b = A.budget(session)
    assert b.blocked and b.left_gbp == 0 and "1 question" in b.line and b.rate_note == "estimate"


def test_advisor_is_off_without_a_key(settings, monkeypatch):
    from invterm import config
    from invterm.advisor import core as A

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("INVTERM_ANTHROPIC_API_KEY", raising=False)
    config.reset_settings_cache()
    assert not A.available()
    with pytest.raises(A.AdvisorError):
        A._client()
    monkeypatch.setenv("INVTERM_ANTHROPIC_API_KEY", "sk-ant-test")
    config.reset_settings_cache()
    assert A.available() and "sk-ant-test" not in str(config.get_settings().redacted())
    config.reset_settings_cache()


# --------------------------------------------------------------------------- advisor: what it is shown
@pytest.fixture()
def book(session, ds):
    from invterm.portfolio import service as ps

    ps.add_or_update_holding(session, "AAPL", 10, "USD", 150.0, account="General Investment")
    ps.add_or_update_holding(session, "VOD.L", 500, "GBP", 0.80, account="Stocks & Shares ISA")
    ps.set_cash(session, "GBP", 250)
    session.flush()
    return session, ds


def _fake_security(ticker):
    return ({"price": 100.0, "prev": 98.0, "currency": "USD", "day_low": 97.0, "day_high": 101.0},
            {"longName": "Example Corp", "sector": "Technology", "trailingPE": 20.0, "marketCap": 5e9,
             "quoteType": "EQUITY"})


def test_advisor_context_holds_the_portfolio_and_says_where_numbers_come_from(book):
    import pandas as pd

    from invterm.advisor import core as A

    s, ds = book
    board = pd.DataFrame([{"group": "US", "label": "S&P 500", "ticker": "^GSPC", "last": 7000.0, "chg_pct": -1.2,
                           "chg": -85.0, "unit": ""},
                          {"group": "US yields", "label": "10Y", "ticker": "^TNX", "last": 4.5, "chg_pct": None,
                           "chg": 0.02, "unit": "%"}])
    ctx = A.build_context(s, ds, "DES · Security Research", "XYZ", ["Verdict on screen: Hold"], board,
                          datetime.now(UTC) - timedelta(minutes=3), fetch=_fake_security)
    assert "AAPL" in ctx and "VOD.L" in ctx and "General Investment" in ctx and "Stocks & Shares ISA" in ctx
    assert "cash £250.00" in ctx and "ISA " in ctx and "allowance" in ctx
    assert "SECURITY IN FOCUS: XYZ" in ctx and "Example Corp" in ctx and "market cap 5.0bn" in ctx
    assert "S&P 500 7,000.00 (-1.20%)" in ctx and "10Y 4.500% (+0.020pp)" in ctx and "fetched 3m ago" in ctx
    assert "Verdict on screen: Hold" in ctx and "DES · Security Research" in ctx
    assert "SWING POT" in ctx and "back-test" in ctx                 # swing ideas always travel with their record
    assert len(ctx) < 12_000                                         # a few thousand tokens, not a data dump
    assert A.first_message(ctx, "Q?").endswith("</terminal_snapshot>\n\nQ?")


def test_advisor_context_for_a_fund_skips_company_figures():
    from invterm.advisor import core as A

    lines = A.security_block("CSP1.L", lambda t: ({"price": 109.2, "prev": 110.0, "currency": "GBP"},
                                                  {"quoteType": "ETF", "longName": "Vanguard S&P 500"}))
    text = "\n".join(lines)
    assert "This is a fund" in text and "P/E" not in text.replace("(P/E", "") and "Analysts:" not in text
    assert A.security_block("NOPE", lambda t: ({}, {}))[0].endswith("(no price available).")
    assert A.security_block("") == []


# --------------------------------------------------------------------------- advisor: the call
class _Stream:
    def __init__(self, words, stop="end_turn", usage=None):
        self.words, self.stop = words, stop
        self.usage = usage or SimpleNamespace(input_tokens=3000, output_tokens=800, cache_read_input_tokens=0,
                                              cache_creation_input_tokens=0)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    @property
    def text_stream(self):
        yield from self.words

    def get_final_message(self):
        return SimpleNamespace(usage=self.usage, stop_reason=self.stop, model="claude-opus-5-5",
                               content=[SimpleNamespace(type="text", text="".join(self.words))])


class _Client:
    """Records what would have been sent to Anthropic. `beta_fails` mimics an account without `fallbacks`."""

    def __init__(self, words=("Hold. ", "Do not add."), stop="end_turn", beta_fails=False):
        self.calls, self.words, self.stop, self.beta_fails = [], list(words), stop, beta_fails
        outer = self

        class _Msgs:
            def __init__(self, kind):
                self.kind = kind

            def stream(self, **kw):
                outer.calls.append((self.kind, kw))
                if self.kind == "beta" and outer.beta_fails:
                    raise TypeError("unexpected keyword argument 'fallbacks'")
                return _Stream(outer.words, outer.stop)

        self.messages = _Msgs("plain")
        self.beta = SimpleNamespace(messages=_Msgs("beta"))


def test_advisor_request_shape():
    from invterm.advisor import core as A

    c, box = _Client(), {}
    out = "".join(A.stream_answer([{"role": "user", "content": "hi"}], "low", c, box))
    assert out == "Hold. Do not add."
    kind, kw = c.calls[0]
    assert kind == "beta" and kw["model"] == "claude-opus-5-5" and kw["fallbacks"] == "default"
    assert kw["betas"] == [A.FALLBACK_BETA] and kw["output_config"] == {"effort": "low"}
    assert kw["cache_control"] == {"type": "ephemeral"} and kw["system"] == A.SYSTEM
    for banned in ("thinking", "temperature", "top_p", "tool_choice"):     # this model rejects or ignores these
        assert banned not in kw
    ans = box["answer"]
    assert ans.usd == pytest.approx(3000 * 4e-6 + 800 * 20e-6) and not ans.refused
    assert ans.as_message()["role"] == "assistant" and ans.as_message()["content"][0].text == out


def test_advisor_retries_without_fallbacks_when_the_account_lacks_them():
    from invterm.advisor import core as A

    c, box = _Client(beta_fails=True), {}
    assert "".join(A.stream_answer([{"role": "user", "content": "hi"}], "medium", c, box)) == "Hold. Do not add."
    assert [k for k, _ in c.calls] == ["beta", "plain"] and "fallbacks" not in c.calls[1][1]


def test_advisor_refusal_and_length_limit_are_said_plainly():
    from invterm.advisor import core as A

    box = {}
    out = "".join(A.stream_answer([{"role": "user", "content": "x"}], "medium", _Client(words=[], stop="refusal"), box))
    assert "declined" in out and box["answer"].refused and box["answer"].as_message()["content"] == out
    box = {}
    out = "".join(A.stream_answer([{"role": "user", "content": "x"}], "medium", _Client(stop="max_tokens"), box))
    assert out.startswith("Hold. Do not add.") and "length limit" in out


def test_ask_records_cost_and_stops_at_the_cap(book):
    from invterm.advisor import core as A

    s, ds = book
    c = _Client()
    ans = A.ask(s, ds, "Should I add to AAPL?", client=c, page="MKT")
    sent = c.calls[0][1]["messages"]
    assert len(sent) == 1 and "<terminal_snapshot>" in sent[0]["content"] and "AAPL" in sent[0]["content"]
    assert sent[0]["content"].endswith("Should I add to AAPL?")
    assert A.month_usage(s)["questions"] == 1 and A.month_usage(s)["usd"] == pytest.approx(ans.usd)
    # a follow-up reuses the conversation and does not rebuild the snapshot
    hist = [sent[0], ans.as_message()]
    A.ask(s, ds, "And VOD?", history=hist, client=c)
    assert c.calls[1][1]["messages"][-1] == {"role": "user", "content": "And VOD?"}
    A.save_config(s, monthly_cap_gbp=0.01)
    with pytest.raises(A.AdvisorError, match="cap"):
        A.ask(s, ds, "One more?", client=c)
    assert len(c.calls) == 2                                           # nothing was sent once the cap was hit


def test_system_prompt_keeps_its_guard_rails():
    from invterm.advisor.core import SYSTEM

    for must in ("cannot place trades", "not regulated financial advice", "Never invent", "did not show a reliable edge",
                 "missing rather than guessing"):
        assert must in SYSTEM, must


# --------------------------------------------------------------------------- live US quote
def test_finnhub_live_quote_only_when_fresh(settings, monkeypatch):
    import time

    from invterm import config
    from invterm.providers import free_sources, markets
    from invterm.terminal import security as sec

    sec._CACHE.clear()
    assert sec._finnhub_quote("GOOGL") is None                          # sample-data mode never calls out
    sec._CACHE.clear()
    monkeypatch.setenv("INVTERM_OFFLINE", "false")
    monkeypatch.setenv("INVTERM_FINNHUB_API_KEY", "k")
    config.reset_settings_cache()
    monkeypatch.setattr(markets, "market_status", lambda *a, **k: "open")
    reply = {"c": 140.5, "pc": 138.0, "t": time.time() - 20}
    monkeypatch.setattr(free_sources.FinnhubProvider, "_call", lambda self, path, **p: reply)
    q = sec._finnhub_quote("GOOGL")
    assert q["price"] == 140.5 and q["prev"] == 138.0
    sec._CACHE.clear()
    reply["t"] = time.time() - 3600                                    # an old trade is not "real time"
    assert sec._finnhub_quote("GOOGL") is None
    sec._CACHE.clear()
    monkeypatch.setattr(markets, "market_status", lambda *a, **k: "closed")
    reply["t"] = time.time()
    assert sec._finnhub_quote("GOOGL") is None
    sec._CACHE.clear()
    config.reset_settings_cache()
