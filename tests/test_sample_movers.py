from invterm.terminal import security as sec


def test_sample_mode_fills_us_movers(monkeypatch):
    monkeypatch.setattr(sec, "_offline", lambda: True)
    sec.most.cache_clear() if hasattr(sec.most, "cache_clear") else None
    up, down = sec._sample_most("day_gainers", 8), sec._sample_most("day_losers", 8)
    assert len(up) and len(down)
    assert (up["chg_pct"] > 0).all() and (down["chg_pct"] < 0).all()
    assert list(up["chg_pct"]) == sorted(up["chg_pct"], reverse=True)
