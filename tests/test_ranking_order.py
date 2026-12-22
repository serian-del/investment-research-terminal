"""Scans must not walk the universe alphabetically: a limited scan used to cover only A–C tickers,
so every 'top pick' started with A, B or C."""
from invterm.research.screener import load_seed_universe, mark_scanned, scan_order


def test_scan_order_not_alphabetical_and_covers_regions(session):
    load_seed_universe(session)
    order = scan_order(session)
    first = order[:40]
    assert first != sorted(first)
    assert len({t[0] for t in first}) > 8                      # many initial letters, not just A–C
    assert any(t.endswith(".L") for t in first)                # UK included
    assert any("." in t and not t.endswith(".L") for t in first)  # Europe included


def test_scan_order_moves_on_to_unscanned(session):
    load_seed_universe(session)
    a = scan_order(session)[:30]
    mark_scanned(session, a)
    b = scan_order(session)[:30]
    assert not set(a) & set(b)
    assert set(a) <= set(scan_order(session)[-30:])            # just-scanned go to the back
