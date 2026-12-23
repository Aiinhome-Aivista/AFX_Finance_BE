"""Company-name suggestions for the Company Profile form (autocomplete).

Free public sources, no API keys: Screener.in's search (Indian listed companies) and Yahoo Finance's search (global
listed companies). Only the text the user typed in the box is sent out. A source that is down is skipped, so the
box simply shows fewer (or no) suggestions and the user can still type any name by hand.
"""
import logging
import re
import threading
import time

import requests

log = logging.getLogger(__name__)
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; company-search/1.0)", "Accept": "application/json"}
MIN_CHARS, MAX_CHARS, LIMIT = 2, 80, 8
_CACHE, _LOCK, TTL, CACHE_MAX = {}, threading.Lock(), 600, 300


def _screener(q):
    r = requests.get("https://www.screener.in/api/company/search/", params={"q": q}, headers=HEADERS, timeout=5)
    out = []
    for h in r.json() if r.status_code == 200 else []:
        if str(h.get("url", "")).startswith("/company/") and h.get("name"):
            symbol = str(h["url"]).strip("/").split("/")[1] if h["url"].count("/") >= 2 else ""
            out.append({"name": h["name"], "symbol": symbol, "exchange": "India", "source": "screener"})
    return out


def _yahoo(q):
    r = requests.get("https://query2.finance.yahoo.com/v1/finance/search",
                     params={"q": q, "quotesCount": LIMIT, "newsCount": 0, "listsCount": 0}, headers=HEADERS, timeout=5)
    out = []
    for h in (r.json().get("quotes") if r.status_code == 200 else []) or []:
        name = h.get("longname") or h.get("shortname")
        if name and h.get("quoteType") in ("EQUITY", None):
            out.append({"name": name, "symbol": h.get("symbol") or "", "exchange": h.get("exchDisp") or h.get("exchange") or "", "source": "yahoo"})
    return out


def clean_query(q):
    return re.sub(r"\s+", " ", str(q or "")).strip()[:MAX_CHARS]


def merge(*groups):
    """One entry per official name (case-insensitive), the first source's entry wins, at most LIMIT in total."""
    seen, out = set(), []
    for item in (i for g in groups for i in g):
        key = item["name"].strip().lower()
        if key and key not in seen:
            seen.add(key)
            out.append({k: item[k] for k in ("name", "symbol", "exchange")})
    return out[:LIMIT]


def search(q, sources=None):
    q = clean_query(q)
    if len(q) < MIN_CHARS:
        return []
    key = q.lower()
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < TTL:
            return hit[1]
    results = []
    for fn in sources or (_screener, _yahoo):
        try:
            results.append(fn(q))
        except Exception as e:  # noqa: BLE001 - one source being down must never break the form
            log.info("company search source %s failed: %s", getattr(fn, "__name__", fn), e)
            results.append([])
    out = merge(*results)
    if any(results):  # never cache an outage
        with _LOCK:
            if len(_CACHE) >= CACHE_MAX:
                _CACHE.clear()
            _CACHE[key] = (now, out)
    return out
