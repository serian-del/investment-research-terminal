"""DS: search inside company documents.

    US    SEC EDGAR full-text search (official, free): every filing since 2001, searched by the words inside it.
    UK    London Stock Exchange announcements (RNS) through Investegate: by company, filtered by headline words.

`who_mentions` turns the same search into a rough supply-chain map (SPLC): the companies whose own annual
reports name a given company are its suppliers, customers, partners and rivals. The filing says which.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

import pandas as pd

from invterm.terminal.security import _offline, _safe, ttl_cache

EFTS = "https://efts.sec.gov/LATEST/search-index"
FORM_GROUPS = {"Any filing": "", "Annual reports (10-K, 20-F)": "10-K,20-F", "Quarterly reports (10-Q)": "10-Q",
               "News and results (8-K, 6-K)": "8-K,6-K", "Insider deals (Form 4)": "4",
               "Big holders (13D, 13G)": "SC 13D,SC 13G", "IPO papers (S-1, F-1)": "S-1,F-1",
               "Proxy statements": "DEF 14A"}
_NAME = re.compile(r"^(.*?)\s*(?:\(([A-Z0-9.,\- ]+)\))?\s*\(CIK (\d+)\)\s*$")


def _headers() -> dict:
    from invterm.config import get_settings

    return {"User-Agent": get_settings().sec_user_agent, "Accept-Encoding": "gzip, deflate"}


def split_display_name(text: str) -> tuple[str, str, str]:
    """'ALPHABET INC  (GOOGL)  (CIK 0001652044)' -> ('ALPHABET INC', 'GOOGL', '0001652044')."""
    mt = _NAME.match((text or "").strip())
    if not mt:
        return (text or "").strip(), "", ""
    ticker = (mt.group(2) or "").split(",")[0].strip()
    return re.sub(r"\s+", " ", mt.group(1)).strip(), ticker, mt.group(3)


def parse_efts(payload: dict) -> pd.DataFrame:
    """EDGAR full-text search answer -> filed date, company, ticker, form, document, link."""
    rows = []
    for h in (((payload or {}).get("hits") or {}).get("hits") or []):
        src = h.get("_source") or {}
        name, ticker, cik = split_display_name((src.get("display_names") or [""])[0])
        adsh, _, fname = str(h.get("_id") or "").partition(":")
        cik = cik or (src.get("ciks") or [""])[0]
        url = (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{adsh.replace('-', '')}/{fname}"
               if cik and adsh and fname else "")
        rows.append({"filed": src.get("file_date"), "company": name, "ticker": ticker,
                     "form": src.get("form") or src.get("root_form") or "",
                     "document": src.get("file_description") or src.get("file_type") or "",
                     "period": src.get("period_ending") or "", "url": url, "cik": cik})
    df = pd.DataFrame(rows)
    if len(df):
        df.attrs["total"] = (((payload or {}).get("hits") or {}).get("total") or {}).get("value")
    return df


def build_query(text: str, exact: bool = False) -> str:
    text = (text or "").strip()
    if exact and text and not (text.startswith('"') and text.endswith('"')):
        return f'"{text}"'
    return text


@ttl_cache(900)
def search_sec(text: str, forms: str = "", days: int = 365, exact: bool = False, company: str = "",
               start: int = 0) -> pd.DataFrame:
    """Search the text of SEC filings. `company` narrows to one name or ticker; `days` is how far back."""
    q = build_query(text, exact)
    if _offline() or not (q or company):
        return pd.DataFrame()
    from invterm.providers import http

    params = {"q": q, "dateRange": "custom", "startdt": (date.today() - timedelta(days=days)).isoformat(),
              "enddt": date.today().isoformat(), "from": start}
    if forms:
        params["forms"] = forms
    if company:
        params["entityName"] = company
    raw = _safe(lambda: http.get(EFTS, params=params, headers=_headers(), timeout=25, retries=1).json())
    return parse_efts(raw) if isinstance(raw, dict) else pd.DataFrame()


def short_name(name: str) -> str:
    """'Microsoft Corporation' -> 'Microsoft': the form other companies use when they write about it."""
    n = re.sub(r"[,.]", " ", name or "")
    n = re.sub(r"\b(incorporated|inc|corp|corporation|company|co|plc|ltd|limited|holdings?|group|sa|ag|nv|se|"
               r"class [abc]|the)\b", " ", n, flags=re.I)
    return re.sub(r"\s+", " ", n).strip()


def mention_table(hits: pd.DataFrame, own_ticker: str = "", own_name: str = "") -> pd.DataFrame:
    """Search hits -> one row per company that names the target, with how many of its documents do."""
    if hits is None or not len(hits):
        return pd.DataFrame(columns=["company", "ticker", "documents", "latest", "url"])
    own_t, own_n = own_ticker.split(".")[0].upper(), short_name(own_name).upper()
    h = hits[(hits["ticker"].str.upper() != own_t) | (own_t == "")]
    if own_n:
        h = h[~h["company"].str.upper().str.contains(re.escape(own_n), na=False)]
    if not len(h):
        return pd.DataFrame(columns=["company", "ticker", "documents", "latest", "url"])
    h = h.sort_values("filed", ascending=False)
    g = h.groupby("company", sort=False).agg(ticker=("ticker", "first"), documents=("url", "count"),
                                              latest=("filed", "first"), url=("url", "first")).reset_index()
    return g.sort_values(["documents", "latest"], ascending=[False, False]).reset_index(drop=True)


@ttl_cache(6 * 3600)
def who_mentions(name: str, ticker: str = "", pages: int = 3) -> pd.DataFrame:
    """SPLC: US-listed companies whose annual reports of the last 15 months name `name`."""
    target = short_name(name)
    if _offline() or len(target) < 3:
        return pd.DataFrame()
    frames = [search_sec(target, "10-K,20-F", 460, True, "", i * 100) for i in range(pages)]
    frames = [f for f in frames if len(f)]
    if not frames:
        return pd.DataFrame()
    return mention_table(pd.concat(frames, ignore_index=True), ticker, name)


@ttl_cache(1800)
def search_rns(ticker: str, words: str = "") -> pd.DataFrame:
    """UK announcements for one London ticker, optionally only those whose headline has all of `words`."""
    if _offline() or not ticker.strip():
        return pd.DataFrame()
    from invterm.providers import extra_sources as ex

    t = ticker.strip().upper()
    t = t if t.endswith(".L") else f"{t}.L"
    arts = _safe(lambda: ex.rns(t), []) or []
    rows = [{"filed": a.published_at, "company": t, "ticker": t, "form": "RNS", "document": a.title, "url": a.url}
            for a in arts]
    df = pd.DataFrame(rows)
    need = [w.lower() for w in words.split() if w.strip()]
    if len(df) and need:
        df = df[df["document"].str.lower().map(lambda s: all(w in s for w in need))]
    return df.reset_index(drop=True)


# --------------------------------------------------------------------------- reading inside one filing
_TAGS = re.compile(r"(?is)<(script|style|head|ix:header)\b.*?</\1>|<[^>]+>")
_ENT = {"&nbsp;": " ", "&#160;": " ", "&amp;": "&", "&#38;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"',
        "&#8217;": "’", "&#8220;": "“", "&#8221;": "”", "&#8211;": "–", "&#8212;": "—", "&rsquo;": "’",
        "&ldquo;": "“", "&rdquo;": "”", "&ndash;": "–", "&mdash;": "—", "&#x2019;": "’", "&#x201c;": "“",
        "&#x201d;": "”", "&#39;": "'", "&apos;": "'"}
_ENT_RE = re.compile("|".join(re.escape(k) for k in _ENT), re.I)
MAX_FILING_BYTES = 12_000_000


def strip_html(html: str) -> str:
    """A filing's HTML -> its words, with tags, scripts and repeated white space removed."""
    text = _TAGS.sub(" ", html or "")
    text = _ENT_RE.sub(lambda m: _ENT.get(m.group(0).lower(), " "), text)
    text = re.sub(r"&#?\w{1,8};", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def passages(text: str, words: str, exact: bool = True, width: int = 260, limit: int = 6) -> list[dict]:
    """Where the searched words appear in a document: up to `limit` snippets, each split into the text before
    the match, the match itself and the text after, cut at word boundaries. With `exact` the whole phrase must
    appear; otherwise any of the words counts."""
    words = (words or "").strip().strip('"')
    if not text or not words:
        return []
    terms = [words] if exact else [w for w in re.split(r"\s+", words) if len(w) > 2]
    if not terms:
        return []
    pat = re.compile("|".join(r"\s+".join(re.escape(p) for p in t.split()) for t in terms), re.I)
    out, last_end = [], -1
    for m in pat.finditer(text):
        if m.start() < last_end:   # inside the previous snippet: one passage, not two
            continue
        a, b = max(0, m.start() - width), min(len(text), m.end() + width)
        if a > 0:
            a = text.find(" ", a, m.start()) + 1 or a
        if b < len(text):
            b = text.rfind(" ", m.end(), b) if text.rfind(" ", m.end(), b) > 0 else b
        out.append({"before": ("… " if a > 0 else "") + text[a:m.start()], "match": m.group(0),
                    "after": text[m.end():b] + (" …" if b < len(text) else "")})
        last_end = b
        if len(out) >= limit:
            break
    return out


def count_matches(text: str, words: str, exact: bool = True) -> int:
    words = (words or "").strip().strip('"')
    if not text or not words:
        return 0
    terms = [words] if exact else [w for w in re.split(r"\s+", words) if len(w) > 2]
    if not terms:
        return 0
    return len(re.findall("|".join(r"\s+".join(re.escape(p) for p in t.split()) for t in terms), text, re.I))


@ttl_cache(3600)
def filing_text(url: str) -> str:
    """The words of one SEC document. '' when it cannot be read here (a PDF or image, a very large file, or
    the SEC refusing the request)."""
    if _offline() or not str(url).startswith("https://www.sec.gov/Archives/"):
        return ""
    if not re.search(r"\.(htm|html|txt)$", url, re.I):
        return ""
    from invterm.providers import http

    def get():
        r = http.get(url, headers=_headers(), timeout=30, retries=1)
        return r.text if len(r.content) <= MAX_FILING_BYTES else ""

    return strip_html(_safe(get, "") or "")
