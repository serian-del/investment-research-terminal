"""World market news: free public feeds from several regions, sorted into regions and topics, with the
items that touch what you own marked.

Sources are RSS feeds that publishers offer for exactly this (headline, link, time), official central
bank releases, and Yahoo's headlines for the main regional indices and sectors. Only the headline, the
publisher's own one-line description and the link are kept; the article opens at the publisher.
Region and topic are worked out from the wording each time the feed is shown, so nothing extra is stored
and better rules apply to old items too.
"""
from __future__ import annotations

import html
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import pandas as pd

from invterm.providers.base import NewsArticle

log = logging.getLogger(__name__)

BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/126.0 Safari/537.36")
REGIONS = ["US", "UK", "Europe", "Japan", "China", "India", "Asia", "Emerging", "Global"]
# The views offered on screen and the regions each one takes in.
VIEWS: dict[str, set[str] | None] = {"World": None, "For you": None, "US": {"US"}, "UK": {"UK"},
                                     "Europe": {"Europe"}, "Asia": {"Japan", "China", "India", "Asia"},
                                     "Emerging": {"Emerging", "India", "China"}, "Rates": None}
REFRESH_MINUTES = 20
KEEP_DAYS = 45
PER_FEED = 40


@dataclass(frozen=True)
class Feed:
    key: str            # short id, stored as the item's source ("rss:<key>")
    publisher: str
    url: str
    region: str         # where its news is mostly about, unless the headline says otherwise
    topic: str | None = None
    verification: str = "reported"
    broad: bool = False  # a general business feed: also carries lifestyle and human-interest pieces


FEEDS: list[Feed] = [
    Feed("ft", "Financial Times", "https://www.ft.com/markets?format=rss", "Global"),
    Feed("wsj", "WSJ Markets", "https://feeds.content.dowjones.io/public/rss/RSSMarketsMain", "US"),
    Feed("mw", "MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories", "US", broad=True),
    Feed("mwb", "MarketWatch Bulletins", "https://feeds.content.dowjones.io/public/rss/mw_bulletins", "US"),
    Feed("cnbc", "CNBC", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114", "US",
         broad=True),
    Feed("cnbcw", "CNBC World", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100727362",
         "Global", broad=True),
    Feed("cnbce", "CNBC Europe", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=19794221",
         "Europe"),
    Feed("cnbca", "CNBC Asia", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=19832390",
         "Asia"),
    Feed("inv", "Investing.com", "https://www.investing.com/rss/news_25.rss", "Global", broad=True),
    Feed("bbc", "BBC Business", "https://feeds.bbci.co.uk/news/business/rss.xml", "UK", broad=True),
    Feed("guardian", "The Guardian", "https://www.theguardian.com/business/rss", "UK", broad=True),
    Feed("cityam", "City AM", "https://www.cityam.com/feed/", "UK", broad=True),
    Feed("nikkei", "Nikkei Asia", "https://asia.nikkei.com/rss/feed/nar", "Asia"),
    Feed("scmp", "South China Morning Post", "https://www.scmp.com/rss/92/feed", "China"),
    Feed("et", "Economic Times", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms", "India"),
    Feed("fed", "Federal Reserve", "https://www.federalreserve.gov/feeds/press_monetary.xml", "US", "Central banks",
         "verified"),
    Feed("ecb", "European Central Bank", "https://www.ecb.europa.eu/rss/press.html", "Europe", "Central banks",
         "verified"),
    Feed("boe", "Bank of England", "https://www.bankofengland.co.uk/rss/news", "UK", "Central banks", "verified"),
]
FEED_BY_KEY = {f.key: f for f in FEEDS}

# Yahoo's own headline list for an index, region fund or sector fund: (symbol, region, topic)
YAHOO_BEATS: list[tuple[str, str, str | None]] = [
    ("^GSPC", "US", None), ("^FTSE", "UK", None), ("^STOXX50E", "Europe", None), ("^N225", "Japan", None),
    ("^HSI", "China", None), ("^NSEI", "India", None), ("EEM", "Emerging", None),
    ("XLK", "US", "Technology"), ("XLF", "US", "Financials"), ("XLE", "US", "Energy"), ("XLV", "US", "Healthcare"),
    ("XLI", "US", "Industrials"), ("XLY", "US", "Consumer"), ("XLU", "US", "Utilities & property"),
]
BEAT_BY_SYMBOL = {s: (r, t) for s, r, t in YAHOO_BEATS}

# --------------------------------------------------------------------------- reading a feed
_ITEM = re.compile(r"<(item|entry)\b[^>]*>(.*?)</\1>", re.S | re.I)
_TRACKING = re.compile(r"^(utm_|at_|ito$|cmp$|cmpid$|ref$|mod$|siteid$|__source$|taid$|src$)", re.I)


def _tag(block: str, name: str) -> str | None:
    mt = re.search(rf"<{name}\b[^>]*>(.*?)</{name}>", block, re.S | re.I)
    if not mt:
        return None
    v = mt.group(1).strip()
    cd = re.match(r"<!\[CDATA\[(.*?)\]\]>", v, re.S)
    v = cd.group(1) if cd else v
    v = re.sub(r"<[^>]+>", " ", html.unescape(v))   # descriptions can carry markup: keep the words only
    return re.sub(r"\s+", " ", html.unescape(v)).strip() or None


def _link(block: str) -> str | None:
    v = _tag(block, "link")
    if v and v.startswith("http"):
        return v
    mt = re.search(r"<link\b[^>]*href=[\"']([^\"']+)[\"']", block, re.I)  # Atom
    if mt:
        return html.unescape(mt.group(1))
    g = _tag(block, "guid") or _tag(block, "id")
    return g if g and g.startswith("http") else None


def clean_url(url: str) -> str:
    """Drop tracking parameters and the fragment so the same article is stored once."""
    try:
        p = urlsplit(url.strip())
    except ValueError:
        return url
    if p.scheme not in ("http", "https"):
        return ""
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not _TRACKING.match(k)]
    return urlunsplit((p.scheme, p.netloc, p.path, urlencode(q), ""))


def _when(block: str) -> datetime | None:
    for name in ("pubDate", "published", "updated", "dc:date"):
        v = _tag(block, name)
        if not v:
            continue
        try:
            d = parsedate_to_datetime(v)
        except (TypeError, ValueError):
            try:
                d = datetime.fromisoformat(v.replace("Z", "+00:00"))
            except ValueError:
                continue
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.astimezone(timezone.utc)
    return None


def parse_feed(text: str, feed: Feed, now: datetime | None = None, limit: int = PER_FEED) -> list[NewsArticle]:
    """Headlines from an RSS or Atom document. Tolerant of sloppy markup; never executes anything in it."""
    now = now or datetime.now(timezone.utc)
    out = []
    for _, block in _ITEM.findall(text or "")[: limit * 2]:
        title, url = _tag(block, "title"), clean_url(_link(block) or "")
        if not title or not url:
            continue
        when = _when(block)
        if when is not None and when > now + timedelta(hours=1):
            when = now  # a clock that runs ahead must not pin an item to the top
        if when is not None and when < now - timedelta(days=KEEP_DAYS):
            continue
        desc = _tag(block, "description") or _tag(block, "summary")
        out.append(NewsArticle(ticker=None, title=title[:500], url=url, publisher=feed.publisher, published_at=when,
                               category="news", verification=feed.verification, source=f"rss:{feed.key}"[:32],
                               summary=(desc[:600] if desc and desc != title else None)))
        if len(out) >= limit:
            break
    return out


# --------------------------------------------------------------------------- region and topic
_REGION_WORDS: list[tuple[str, re.Pattern]] = [(r, re.compile(p, re.I)) for r, p in [
    ("China", r"\b(china|chinese|beijing|shanghai|shenzhen|hong kong|hang seng|yuan|renminbi|pboc|alibaba|tencent|byd)\b"),
    ("Japan", r"\b(japan|japanese|tokyo|nikkei|topix|\byen\b|boj|bank of japan|toyota|softbank|sony)\b"),
    ("India", r"\b(india|indian|mumbai|sensex|nifty|rupee|rbi|reliance|infosys|tata)\b"),
    ("UK", r"\b(uk|u\.k\.|britain|british|london|ftse|bank of england|boe|sterling|gilt|gilts|chancellor|"
           r"hmrc|ofgem|ofcom|city of london)\b"),
    ("Europe", r"\b(europe|european|eurozone|euro zone|euro area|ecb|\bdax\b|cac 40|stoxx|germany|german|france|"
               r"french|italy|italian|spain|spanish|netherlands|dutch|swiss|switzerland|bund|bunds|brussels)\b"),
    ("Emerging", r"\b(emerging markets?|brazil|brazilian|mexico|mexican|turkey|turkish|south africa|argentina|"
                 r"indonesia|vietnam|saudi|nigeria|egypt|chile|peso|lira|rand)\b"),
    ("Asia", r"\b(asia|asian|korea|korean|kospi|taiwan|taiwanese|tsmc|samsung|singapore|australia|australian|asx)\b"),
    ("US", r"\b(u\.s\.|us stocks|wall street|s&p 500|s&p500|nasdaq|dow jones|the dow|federal reserve|the fed|fomc|"
           r"treasury yields?|treasuries|white house|congress|nyse|america|american)\b"),
]]
_TOPIC_WORDS: list[tuple[str, re.Pattern]] = [(t, re.compile(p, re.I)) for t, p in [
    ("Central banks", r"\b(federal reserve|the fed|fomc|ecb|bank of england|boe|boj|bank of japan|pboc|rbi|"
                      r"rate (cut|hike|rise|decision|hold)s?|interest rates?|monetary policy|inflation|cpi|"
                      r"bond yields?|treasury yields?|gilts?|quantitative)\b"),
    ("Technology", r"\b(ai\b|artificial intelligence|chips?|chipmakers?|semiconductors?|nvidia|tsmc|apple|microsoft|"
                   r"alphabet|google|meta|amazon|openai|software|cloud|data cent(er|re)s?|tech stocks?|big tech)\b"),
    ("Energy", r"\b(oil|crude|brent|opec|natural gas|\blng\b|energy stocks?|shell|bp|exxon|chevron|refiner)"),
    ("Financials", r"\b(banks?|banking|lenders?|insurers?|hedge funds?|private equity|jpmorgan|goldman|hsbc|barclays|"
                   r"lloyds|asset managers?)\b"),
    ("Healthcare", r"\b(drugs?|drugmakers?|pharma|pharmaceuticals?|biotech|fda|vaccine|obesity|astrazeneca|gsk|"
                   r"novo nordisk|eli lilly|pfizer)\b"),
    ("Consumer", r"\b(retail|retailers?|consumer|shoppers?|supermarkets?|luxury|carmakers?|automakers?|tesla|"
                 r"spending|housing market|house prices)\b"),
    ("Commodities", r"\b(gold|silver|copper|iron ore|commodit(y|ies)|wheat|miners?|mining)\b"),
    ("Currencies", r"\b(dollar|sterling|the pound|euro\b|yen\b|yuan|currency|currencies|forex|exchange rate)\b"),
    ("Crypto", r"\b(bitcoin|crypto|cryptocurrency|ether|ethereum|stablecoin)\b"),
    ("Deals", r"\b(merger|acquisition|acquire[sd]?|takeover|buyout|ipo|listing|bid for|stake in)\b"),
    ("Trade & politics", r"\b(tariffs?|sanctions?|trade (war|deal|talks)|election|budget|war\b|ceasefire|geopolit)"),
    ("Earnings", r"\b(earnings|results|profits?|revenue|guidance|forecasts?|outlook|quarter(ly)?)\b"),
]]
TOPICS = [t for t, _ in _TOPIC_WORDS] + ["Markets"]
# Abbreviations that are only a place when written in capitals ("US agencies", not "tell us").
_REGION_CAPS = {"US": re.compile(r"\bUS\b|\bU\.S\.|\bUSA\b|\bFed\b"), "Europe": re.compile(r"\bEU\b"),
                "UK": re.compile(r"\bUK\b")}
# Advice columns, lifestyle pieces and stock-tip listicles: not market news.
_NOISE = re.compile(
    r"\b(my (wife|husband|mother|father|son|daughter|brother|sister|mom|mum|dad|parents?|in-laws?|boyfriend|"
    r"girlfriend|partner|friend|ex|boss|kids?|children|adviser|advisor)\b|i have a? ?\$|estate planning|"
    r"retirement account|i['’]m \d\d\b|i am \d\d\b|we['’]re (both )?\d\d\b|"
    r"\d\d-year-old|who['’]s right\?|nest egg|social security|medicare|401\(k\)|roth ira|gift guide|recipe|"
    r"review:|horoscope|crossword|\bquiz\b|if you can only buy|stocks? to buy (now|and hold|before)|"
    r"\d+ (dividend |growth |ai |top |best |unstoppable |magnificent )?stocks? (to|that|with|i|you)|"
    r"millionaire[- ]maker|could make you|set you up for life|should you buy|is it too late to buy|"
    r"down \d+%,? (should|is)|prediction:|where will .* be in \d+ years?|"
    r"(sold|sells|lists|listed|buys|bought) (his|her|their) .{0,40}\b(condo|mansion|penthouse|home|house|estate)\b|"
    r"\b(condo|mansion|penthouse)\b.{0,40}\bfor \$[\d.]+ ?(million|m)\b)", re.I)
LOW_SIGNAL = ("motley fool", "24/7 wall st", "zacks", "insider monkey", "trefis", "simply wall st", "gurufocus",
              "benzinga", "tipranks", "investorplace", "stockstory")


# Words that show a headline from a general business feed is about markets, the economy or a company's money.
_MARKET = re.compile(
    r"[$£€%]|\b(stocks?|shares?|markets?|index|indices|investors?|investing|investments?|econom(y|ic|ies|ists?)|gdp|"
    r"jobs|payrolls|unemployment|growth|recession|prices?|trade|exports?|imports?|bonds?|yields?|rall(y|ies)|"
    r"sell-?off|slumps?|surges?|plunges?|soars?|tumbles?|record high|[bm]illions?|trillions?|\d+(bn|m)|ceo|"
    r"chief executive|boss|chair(man)?|profits?|sales|revenues?|dividends?|buybacks?|shareholders?|funds?|etfs?|"
    r"equit(y|ies)|futures|nasdaq|dow|ftse|nikkei|sensex|nifty|valuations?|debt|deficit|tax(es)?|budget|"
    r"regulat\w+|watchdog|antitrust|lawsuit|fine[ds]?|strikes?|layoffs?|job cuts|factor(y|ies)|manufactur\w+|"
    r"output|demand|supply|compan(y|ies)|firms?|business(es)?|industr(y|ies)|sectors?|startups?|bankrupt\w*|"
    r"insolven\w+|bailout|deal|orders?|bids?|stake|listing|ipo|trust|assets?|pensions?|wages?|pay|costs?|"
    r"airlines?|carmakers?|retailers?|grid|power plants?|patent|batter(y|ies)|aircraft|msci|sec)\b", re.I)


def is_noise(title: str, publisher: str | None = None, source: str | None = None) -> bool:
    """True for items that are not news about markets or companies: advice columns and tip lists from anyone,
    and pieces in a general business feed (BBC, City AM...) that never mention markets, money or a company."""
    title, pub = title or "", (publisher or "").lower()
    if _NOISE.search(title) or any(p in pub for p in LOW_SIGNAL):
        return True
    feed = FEED_BY_KEY.get(source[4:]) if source and source.startswith("rss:") else None
    return bool(feed and feed.broad and not _MARKET.search(title))


def region_of(title: str, source: str | None = None, ticker: str | None = None) -> str:
    """Where a headline is about: its own wording first, then the feed or exchange it came from."""
    title = title or ""
    for region, pat in _REGION_WORDS:
        caps = _REGION_CAPS.get(region)
        if pat.search(title) or (caps is not None and caps.search(title)):
            return region
    if source and source.startswith("rss:"):
        f = FEED_BY_KEY.get(source[4:])
        if f:
            return f.region
    if ticker:
        if ticker in BEAT_BY_SYMBOL:
            return BEAT_BY_SYMBOL[ticker][0]
        from invterm.providers.markets import region_for

        r = region_for(ticker)
        return {"EU": "Europe", "JP": "Japan", "HK": "China", "CN": "China", "IN": "India"}.get(r, r) \
            if r in ("US", "UK", "EU", "JP", "HK", "CN", "IN", "Europe", "Japan", "China", "India", "Asia") else "Global"
    return "Global"


def topic_of(title: str, source: str | None = None, ticker: str | None = None) -> str:
    if source and source.startswith("rss:"):
        f = FEED_BY_KEY.get(source[4:])
        if f and f.topic:
            return f.topic
    for topic, pat in _TOPIC_WORDS:
        if pat.search(title or ""):
            return topic
    if ticker in BEAT_BY_SYMBOL and BEAT_BY_SYMBOL[ticker][1]:
        return BEAT_BY_SYMBOL[ticker][1]
    return "Markets"


# --------------------------------------------------------------------------- what touches your portfolio
# Names people actually use in headlines for the biggest companies inside S&P 500 and world trackers.
ALIASES: dict[str, tuple[str, ...]] = {
    "NVDA": ("nvidia",), "AAPL": ("apple", "iphone", "tim cook"), "MSFT": ("microsoft",), "AMZN": ("amazon",),
    "GOOGL": ("alphabet", "google", "sundar pichai"), "META": ("meta platforms", "facebook", "instagram"), "AVGO": ("broadcom",),
    "TSLA": ("tesla", "elon musk"), "BRK-B": ("berkshire",), "JPM": ("jpmorgan", "jp morgan"), "LLY": ("eli lilly", "lilly"),
    "AMD": ("amd", "advanced micro"), "TSM": ("tsmc", "taiwan semiconductor"), "ASML": ("asml",), "MU": ("micron",),
}
FUND_WORDS = {"S&P 500": re.compile(r"\b(s&p 500|s&p500|wall street|us stocks|u\.s\. stocks)\b", re.I),
              "NASDAQ-100": re.compile(r"\b(nasdaq)\b", re.I),
              "FTSE All-World": re.compile(r"\b(global stocks|world stocks|global equities|global markets)\b", re.I),
              "FTSE 100": re.compile(r"\b(ftse 100)\b", re.I)}


def _name_words(name: str | None) -> tuple[str, ...]:
    """'Microsoft Corporation' -> ('microsoft',). Generic words alone are not a match."""
    if not isinstance(name, str) or not name:
        return ()
    core = re.sub(r"\b(corporation|corp|inc|plc|ltd|limited|group|holdings?|company|co|sa|ag|nv|se|the|class [a-c])\b\.?",
                  " ", name, flags=re.I)
    core = re.sub(r"[^A-Za-z0-9& ]", " ", core).strip().lower()
    return (core,) if len(core) >= 4 else ()


def build_matcher(holdings: list[tuple[str, str | None]], inside_funds: list[str] | None = None):
    """Returns relevance(title, ticker) -> (mark, what it is about). `holdings` is [(ticker, name)]:
    ★ you own it (a share you hold, by ticker or company name); ◆ it is inside your funds (one of the largest
    companies in an index you track, in which case the ticker is returned, or the index itself, by name)."""
    from invterm.providers.markets import is_fund, tracked_index

    own: dict[str, re.Pattern] = {}
    indices = set()
    for t, name in holdings:
        t = t.upper()
        if is_fund(name):
            idx = tracked_index(name)
            if idx:
                indices.add(idx)
            continue
        words = set(ALIASES.get(t, ())) | set(_name_words(name))
        base = t.split(".")[0]
        if len(base) >= 3:
            words.add(base.lower())
        if words:
            own[t] = re.compile(r"\b(" + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)) + r")\b",
                                re.I)
    held = {t.upper() for t, _ in holdings}
    inside = {t.upper(): re.compile(r"\b(" + "|".join(re.escape(w) for w in ALIASES[t.upper()]) + r")\b", re.I)
              for t in (inside_funds or []) if t.upper() in ALIASES and t.upper() not in own} if indices else {}
    fund_pats = [(idx, p) for idx, p in FUND_WORDS.items() if idx in indices]

    def relevance(title: str, ticker: str | None = None) -> tuple[str, str | None]:
        title = title or ""
        tk = (ticker or "").upper()
        if tk and tk in own:
            return "★", tk
        for t, pat in own.items():
            if pat.search(title):
                return "★", t
        if tk and tk in held:
            return "★", tk  # a fund you hold, named by the item itself
        if tk and tk in inside:
            return "◆", tk
        for t, pat in inside.items():
            if pat.search(title):
                return "◆", t
        for idx, pat in fund_pats:
            if pat.search(title):
                return "◆", idx
        return "", None

    return relevance


# --------------------------------------------------------------------------- fetch and store
def fetch_world(feeds: list[Feed] | None = None, beats: list[tuple[str, str, str | None]] | None = None,
                get=None, yahoo=None, timeout: float = 10.0) -> tuple[list[NewsArticle], dict[str, str]]:
    """Download every feed side by side. Network only: touches no database. Returns (articles, status per
    source) where a status is "ok 25" or "failed: reason". One source failing never stops the others."""
    feeds = FEEDS if feeds is None else feeds
    beats = YAHOO_BEATS if beats is None else beats
    if get is None:
        from invterm.providers import http

        def get(url):
            return http.get(url, headers={"User-Agent": BROWSER_UA, "Accept": "application/rss+xml, application/xml, "
                                          "text/xml, */*"}, timeout=timeout, retries=0).text
    if yahoo is None and beats:
        from invterm.providers.yahoo import YahooProvider

        yahoo = YahooProvider().get_news
    status: dict[str, str] = {}

    def one_feed(f: Feed):
        try:
            arts = parse_feed(get(f.url), f)
            return f.publisher, arts, f"ok {len(arts)}" if arts else "failed: no items in the feed"
        except Exception as exc:  # noqa: BLE001 - reported per source
            return f.publisher, [], f"failed: {str(exc)[:90] or type(exc).__name__}"

    def one_beat(b):
        sym = b[0]
        try:
            arts = [a for a in (yahoo(sym) or []) if a.url and a.title][:12]
            for a in arts:
                a.url = clean_url(a.url)
            return f"Yahoo {sym}", arts, f"ok {len(arts)}"
        except Exception as exc:  # noqa: BLE001
            return f"Yahoo {sym}", [], f"failed: {str(exc)[:90] or type(exc).__name__}"

    jobs = [(one_feed, f) for f in feeds] + [(one_beat, b) for b in beats]
    out: list[NewsArticle] = []
    if jobs:
        with ThreadPoolExecutor(max_workers=8) as pool:
            for name, arts, st in pool.map(lambda j: j[0](j[1]), jobs):
                status[name] = st
                out += arts
    return out, status


def store_world(s, articles: list[NewsArticle], status: dict[str, str] | None = None,
                now: datetime | None = None) -> int:
    """Save new headlines (an article already stored is skipped), note when and how each source did, and drop
    feed items older than KEEP_DAYS."""
    from sqlalchemy import delete

    from invterm.db import models as m
    from invterm.db.session import set_setting
    from invterm.research.news import _store_articles

    now = now or datetime.now(timezone.utc)
    n = _store_articles(s, [a for a in articles if a.url])
    s.execute(delete(m.NewsItem).where(m.NewsItem.source.like("rss:%"),
                                       m.NewsItem.published_at < now - timedelta(days=KEEP_DAYS)))
    set_setting(s, "world_news_last", now.isoformat())
    if status is not None:
        set_setting(s, "world_news_status", status)
    s.flush()
    return n


def is_stale(s, minutes: int = REFRESH_MINUTES, now: datetime | None = None) -> bool:
    from invterm.db.session import get_setting

    last = get_setting(s, "world_news_last")
    try:
        return last is None or (now or datetime.now(timezone.utc)) - datetime.fromisoformat(last) >= timedelta(minutes=minutes)
    except (TypeError, ValueError):
        return True


def refresh_world_news(s, force: bool = False) -> str:
    """Fetch and store in one call (jobs and the command line). Skipped when it ran in the last 20 minutes."""
    from invterm.config import get_settings

    if get_settings().offline:
        return "sample mode: no live feeds"
    if not force and not is_stale(s):
        return "fresh"
    s.commit()  # nothing is held open in the database while the feeds download
    arts, status = fetch_world()
    n = store_world(s, arts, status)
    bad = [k for k, v in status.items() if v.startswith("failed")]
    return f"{n} new headlines from {len(status) - len(bad)} of {len(status)} sources" + (
        f" (not reachable: {', '.join(bad[:6])}{'…' if len(bad) > 6 else ''})" if bad else "")


_bg = {"running": False, "tried": 0.0}
_bg_lock = threading.Lock()


def refresh_in_background(engine, min_gap: float = 300.0) -> bool:
    """Start one download on a side thread so the screen never waits for it. Returns True if one was started.
    At most one runs at a time, and a failed attempt is not repeated for five minutes."""
    with _bg_lock:
        if _bg["running"] or time.monotonic() - _bg["tried"] < min_gap:
            return False
        _bg["running"], _bg["tried"] = True, time.monotonic()

    def work():
        from invterm.db.session import session_scope

        try:
            arts, status = fetch_world()
            with session_scope(engine) as s:
                store_world(s, arts, status)
        except Exception:  # noqa: BLE001 - a news refresh must never break the app
            log.exception("world news refresh failed")
        finally:
            _bg["running"] = False

    threading.Thread(target=work, name="world-news", daemon=True).start()
    return True


# --------------------------------------------------------------------------- the feed as shown
def _norm(title: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", (title or "").lower())[:70]


COLUMNS = ["published", "mark", "ticker", "region", "topic", "title", "publisher", "url", "summary", "verification",
           "category", "why"]


def _why(mark: str, hit: str | None) -> str | None:
    if mark == "★":
        return f"You own {hit}." if hit else "About something you own."
    if mark == "◆":
        return (f"{hit} is one of the largest companies inside your funds." if hit and hit in ALIASES
                else f"About the {hit}, which your funds track." if hit else "About an index your funds track.")
    return None


def world_frame(s, holdings: list[tuple[str, str | None]], inside_funds: list[str] | None = None, days: int = 3,
                limit: int = 150, view: str = "World", topic: str | None = None, per_ticker: int = 3,
                kinds: tuple[str, ...] = ("news",), quality: bool = True) -> pd.DataFrame:
    """Recent headlines, newest first (columns: COLUMNS). `view` is one of VIEWS: "World" is every market-wide
    source, "For you" only what touches your holdings (★) or the companies and indices inside your funds (◆),
    "Rates" central banks and bond yields, the rest a region. Only "For you" depends on what you own: every
    other view shows the same headlines to anyone and uses your holdings for the ★ and ◆ marks alone. So the
    news fetched for one company because you hold or follow it appears in "For you" only, one company cannot
    fill the list (`per_ticker` items each, your own included), the same headline from two feeds appears once,
    and with `quality` advice columns and stock-tip lists are left out."""
    from sqlalchemy import select

    from invterm.db import models as m

    since = datetime.now(timezone.utc) - timedelta(days=days)
    for_you = view == "For you"
    regions = VIEWS.get(view)
    if view == "Rates":
        topic = "Central banks"
    q = (select(m.NewsItem).where(m.NewsItem.published_at >= since, m.NewsItem.category.in_(kinds))
         .order_by(m.NewsItem.published_at.desc()).limit(4000))
    rel = build_matcher(holdings, inside_funds)
    rows, seen, count = [], set(), {}
    for r in s.scalars(q):
        key = _norm(r.title)
        if key in seen:
            continue
        mark, hit = rel(r.title, r.ticker)
        if for_you and not mark:
            continue
        # Outside "For you" the feed is the same whoever is looking: headlines the terminal fetched for one
        # company because you hold or follow it stay out, and a holding gets no pass on the rules below.
        if not for_you and r.ticker and r.ticker not in BEAT_BY_SYMBOL and not (r.source or "").startswith("rss:"):
            continue
        if quality and not for_you and r.category == "news" and is_noise(r.title, r.publisher, r.source):
            continue
        reg = region_of(r.title, r.source, r.ticker)
        top = topic_of(r.title, r.source, r.ticker)
        if regions and reg not in regions:
            continue
        if topic and top != topic:
            continue
        own_tk = r.ticker if r.ticker and not r.ticker.startswith("^") and r.ticker not in BEAT_BY_SYMBOL else None
        tk = (hit if hit in ALIASES or (hit and hit == (r.ticker or "").upper()) or mark == "★" else None) or own_tk
        if tk and not for_you:
            count[tk] = count.get(tk, 0) + 1
            if count[tk] > per_ticker:
                continue
        seen.add(key)
        rows.append({"published": r.published_at, "mark": mark, "ticker": tk, "region": reg, "topic": top,
                     "title": r.title, "publisher": r.publisher or r.source, "url": r.url, "summary": r.summary,
                     "verification": r.verification, "category": r.category, "why": _why(mark, hit)})
        if len(rows) >= limit:
            break
    return pd.DataFrame(rows, columns=COLUMNS)


def sources_frame(s) -> pd.DataFrame:
    """Each source and how its last download went."""
    from invterm.db.session import get_setting

    status = get_setting(s, "world_news_status", {}) or {}
    rows = [{"source": f.publisher, "covers": f.region + (f" · {f.topic}" if f.topic else ""),
             "last download": status.get(f.publisher, "not tried yet")} for f in FEEDS]
    rows += [{"source": f"Yahoo headlines for {sym}", "covers": reg + (f" · {top}" if top else ""),
              "last download": status.get(f"Yahoo {sym}", "not tried yet")} for sym, reg, top in YAHOO_BEATS]
    return pd.DataFrame(rows)
