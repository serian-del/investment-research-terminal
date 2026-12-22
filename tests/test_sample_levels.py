import pytest
from datetime import date

from invterm.providers.sample import SAMPLE_LEVELS, SampleProvider, sample_level
from invterm.terminal.monitor import sample_batch


def test_sample_prices_sit_at_believable_levels():
    p = SampleProvider(end=date(2026, 12, 18))
    for t in ("AAPL", "MSFT", "GOOGL"):
        assert p.get_history(t).bars["close"].iloc[-1] == pytest.approx(sample_level(t))
        assert abs(sample_level(t) / SAMPLE_LEVELS[t] - 1) <= 0.02
    out, _ = sample_batch(["^GSPC", "^FTSE", "^TNX", "^VIX"])
    for sym, q in out.items():
        assert q["prev"] == sample_level(sym) and abs(q["last"] / q["prev"] - 1) <= 0.03


def test_daily_moves_are_unchanged_by_the_level():
    p = SampleProvider(end=date(2026, 12, 18))
    c = p.get_history("AAPL").bars["close"]
    assert c.pct_change().abs().max() < 0.2          # still a plausible daily walk


def test_currencies_sit_at_real_levels_and_move_little():
    out, _ = sample_batch(["GBPUSD=X", "EURUSD=X", "USDJPY=X"])
    assert 1.2 < out["GBPUSD=X"]["last"] < 1.5 and 100 < out["USDJPY=X"]["last"] < 200
    assert all(abs(q["last"] / q["prev"] - 1) <= 0.006 for q in out.values())


def test_every_heatmap_and_board_symbol_has_a_level():
    from invterm.terminal.universe import DEFAULT_MONITOR, HEATMAPS

    syms = {sym for v in HEATMAPS.values() for _, sym in v} | {sym for v in DEFAULT_MONITOR.values() for _, sym, _ in v}
    assert not sorted(x for x in syms if x.upper() not in SAMPLE_LEVELS)
