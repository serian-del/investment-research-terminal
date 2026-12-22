from datetime import date

from invterm.providers.sample import SampleProvider


def test_a_weekend_range_returns_no_bars_instead_of_failing():
    p = SampleProvider(end=date(2026, 12, 20))          # a Sunday
    h = p.get_history("AAPL", date(2026, 12, 19), date(2026, 12, 20))
    assert len(h.bars) == 0
    assert h.provenance.as_of.date() == date(2026, 12, 18)   # the Friday before


def test_a_normal_range_still_has_bars():
    p = SampleProvider(end=date(2026, 12, 20))
    assert len(p.get_history("AAPL", date(2026, 12, 14), date(2026, 12, 20)).bars) == 5
