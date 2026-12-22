"""How fresh is a number? One honest badge for every panel: LIVE, DELAYED, CLOSED, STALE or NO DATA.

The free feeds differ by exchange: US prices arrive within seconds, London and Europe about 15 minutes late,
and when an exchange is shut the last price is simply the close. A figure is STALE when the market is open but
the app has not managed to refresh it for a while.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from invterm.providers.markets import exchange_for, market_status

STALE_AFTER = timedelta(minutes=30)
ALWAYS_OPEN = ("=X", "-USD", "-GBP", "-EUR")  # currencies and crypto trade round the clock (currencies shut at weekends)


@dataclass(frozen=True)
class Fresh:
    label: str      # LIVE / DELAYED / CLOSED / STALE / NO DATA
    detail: str     # plain words for the tooltip or caption
    css: str        # live / delayed / closed / stale

    short: str = ""  # a few words for a panel header

    @property
    def text(self) -> str:
        return f"{self.label} · {self.detail}"


def _ago(age: timedelta) -> str:
    sec = max(0, int(age.total_seconds()))
    if sec < 90:
        return f"{sec}s ago"
    if sec < 5400:
        return f"{sec // 60}m ago"
    if sec < 172800:
        return f"{sec // 3600}h ago"
    return f"{sec // 86400}d ago"


def freshness(symbol: str | None, taken: datetime | None, now: datetime | None = None, source: str = "Yahoo",
              delay_min: int | None = None) -> Fresh:
    """Badge for a price (or a panel standing on `symbol`'s market) that the app fetched at `taken`."""
    now = now or datetime.now(timezone.utc)
    if taken is None:
        return Fresh("NO DATA", f"nothing from {source} yet", "stale", "no data yet")
    if taken.tzinfo is None:
        taken = taken.replace(tzinfo=timezone.utc)
    age = now - taken
    got = f"{source}, fetched {_ago(age)}"
    sym = (symbol or "").upper()
    if any(sym.endswith(x) for x in ALWAYS_OPEN):
        weekend_fx = sym.endswith("=X") and (now.weekday() == 5 or (now.weekday() == 6 and now.hour < 21))
        status, delay = ("closed" if weekend_fx else "open"), 0
    elif sym.startswith("^") or sym.endswith("=F") or not sym:
        # indices and futures: delayed on the free feed, hours vary; everything is shut on Saturday and for
        # most of Sunday (futures reopen Sunday night UK time)
        weekend = now.weekday() == 5 or (now.weekday() == 6 and (now.hour < 22 or sym.startswith("^")))
        status, delay = ("closed" if weekend else "unknown"), 15
    else:
        ex = exchange_for(sym)
        status = market_status(sym, now)
        delay = ex.free_feed_delay_min if ex else 15
    if delay_min is not None:
        delay = delay_min
    if status == "unknown" and now.weekday() >= 5:
        status = "closed"  # an exchange this app has no hours for: every stock market is shut at the weekend
    ago = _ago(age)
    if status == "closed":
        return Fresh("CLOSED", f"last close · {got}", "closed", "last close")
    if age > STALE_AFTER:
        late = ago.replace(" ago", "")
        return Fresh("STALE", f"not refreshed for {late} · {source}", "stale", f"not refreshed for {late}")
    if status == "unknown":
        return Fresh("DELAYED", f"up to {delay} min behind when open · {got}", "delayed",
                     f"up to {delay} min behind")
    if delay:
        return Fresh("DELAYED", f"about {delay} min behind the exchange · {got}", "delayed",
                     f"~{delay} min behind")
    return Fresh("LIVE", f"near real time · {got}", "live", f"near real time · {ago}")


def panel(symbols: list[str], taken: datetime | None, now: datetime | None = None, source: str = "Yahoo") -> Fresh:
    """One badge for a panel that mixes markets: the least fresh of what it shows that is still trading,
    or CLOSED when everything in it is shut."""
    rank = {"NO DATA": 4, "STALE": 3, "DELAYED": 2, "LIVE": 1, "CLOSED": 0}
    each = [freshness(s, taken, now, source) for s in symbols] or [freshness(None, taken, now, source)]
    worst = max(each, key=lambda f: rank[f.label])
    if worst.label in ("LIVE", "DELAYED") and any(f.label == "CLOSED" for f in each):
        return Fresh(worst.label, worst.detail + " · some of these markets are closed and show their last close",
                     worst.css, worst.short.split(" · ")[0] + " · some closed")
    return worst
