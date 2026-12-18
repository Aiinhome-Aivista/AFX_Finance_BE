"""Gathers public information about a company from free sources (no API keys).

Sources: Wikipedia + Wikidata, Screener.in (Indian listed companies), Google News RSS, the company's own website.
Only the company name / stock symbol (and the website the user typed) are sent out. Every lookup returns
None/[] on failure, so one unavailable source never stops the run.
"""
import ipaddress
import logging
import re
import socket
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests
from lxml import etree, html

log = logging.getLogger(__name__)

HEADERS = {"User-Agent": "company-research-client/1.0", "Accept-Language": "en"}
MAX_BYTES = 2_000_000
LEGAL_SUFFIXES = {"ltd", "limited", "plc", "inc", "incorporated", "llc", "llp", "pvt", "private", "corp",
                  "corporation", "co", "company", "the", "group", "gmbh", "ag", "sa"}


def name_tokens(name):
    words = re.findall(r"[a-z0-9&]+", (name or "").lower())
    return [w for w in words if w not in LEGAL_SUFFIXES] or words


def same_company(wanted, found):
    """True when every significant word of the requested name appears in the candidate title."""
    have = set(re.findall(r"[a-z0-9&]+", (found or "").lower()))
    want = name_tokens(wanted)
    return bool(want) and all(w in have for w in want)


def _get(url, params=None, allow_redirects=True):
    r = requests.get(url, params=params, headers=HEADERS, timeout=10, stream=True, allow_redirects=allow_redirects)
    body = b""
    for chunk in r.iter_content(65536):
        body += chunk
        if len(body) > MAX_BYTES:
            break
    r._content = body
    return r


def wikipedia(name):
    try:
        api = "https://en.wikipedia.org/w/api.php"
        hits = _get(api, {"action": "query", "list": "search", "srsearch": f"{name} company", "srlimit": 6,
                          "format": "json"}).json()["query"]["search"]
        title = next((h["title"] for h in hits if same_company(name, h["title"])), None)
        if not title:
            return None
        pages = _get(api, {"action": "query", "prop": "extracts|pageprops", "explaintext": 1, "titles": title,
                           "redirects": 1, "format": "json"}).json()["query"]["pages"]
        page = next(iter(pages.values()))
        return {"title": title, "text": (page.get("extract") or "")[:12000],
                "qid": (page.get("pageprops") or {}).get("wikibase_item"),
                "url": "https://en.wikipedia.org/wiki/" + title.replace(" ", "_")}
    except Exception as e:  # noqa: BLE001
        log.info("Wikipedia lookup failed: %s", e)
        return None


def _qualifier_year(claim, prop):
    try:
        return claim["qualifiers"][prop][0]["datavalue"]["value"]["time"][1:5]
    except (KeyError, IndexError, TypeError):
        return None


def wikidata(qid):
    """Structured facts: turnover by year, leadership (with start/end), industry, products."""
    if not qid:
        return None
    api = "https://www.wikidata.org/w/api.php"
    try:
        claims = _get(api, {"action": "wbgetentities", "ids": qid, "props": "claims",
                            "format": "json"}).json()["entities"][qid]["claims"]
        if not any(p in claims for p in ("P452", "P2139", "P169", "P159", "P1056", "P414")):
            return None  # not an organisation

        def values(prop):
            out = []
            for c in claims.get(prop, []):
                v = c.get("mainsnak", {}).get("datavalue", {}).get("value")
                if v is not None and c.get("rank") != "deprecated":
                    out.append((v, c))
            return out

        refs = {prop: values(prop)[:12] for prop in ("P169", "P488", "P452", "P1056", "P159")}
        revenue = values("P2139")
        ids = [v["id"] for items in refs.values() for v, _ in items if isinstance(v, dict) and "id" in v]
        ids += [v["unit"].rsplit("/", 1)[-1] for v, _ in revenue if "/Q" in v.get("unit", "")]
        labels = {}
        unique = list(dict.fromkeys(ids))[:50]
        if unique:
            ents = _get(api, {"action": "wbgetentities", "ids": "|".join(unique), "props": "labels",
                              "languages": "en", "format": "json"}).json()["entities"]
            labels = {k: e.get("labels", {}).get("en", {}).get("value") for k, e in ents.items()}

        def names(prop):
            return [labels.get(v.get("id")) for v, _ in refs[prop] if isinstance(v, dict) and labels.get(v.get("id"))]

        leaders = []
        for prop, role in (("P169", "Chief Executive Officer"), ("P488", "Chairperson")):
            for v, c in refs[prop]:
                person = labels.get(v.get("id"))
                if person:
                    leaders.append({"name": person, "role": role, "since": _qualifier_year(c, "P580"),
                                    "until": _qualifier_year(c, "P582")})
        leaders.sort(key=lambda x: (x["until"] is not None, -(int(x["since"] or 0))))

        turnover = {}
        for v, c in revenue:
            year = _qualifier_year(c, "P585")
            if year:
                unit = labels.get(v.get("unit", "").rsplit("/", 1)[-1]) or ""
                turnover[year] = {"year": year, "value": f"{float(v['amount']):,.0f}", "unit": unit, "source": "Wikidata"}
        return {
            "leaders": leaders[:6], "turnover": [turnover[y] for y in sorted(turnover)][-5:],
            "industries": names("P452"), "products": names("P1056"), "headquarters": names("P159"),
            "url": f"https://www.wikidata.org/wiki/{qid}",
        }
    except Exception as e:  # noqa: BLE001
        log.info("Wikidata lookup failed: %s", e)
        return None


def screener(name, symbol=None):
    """Sales by year (Rs crore) for Indian listed companies. Skipped if robots.txt disallows the page."""
    base = "https://www.screener.in"
    try:
        hits = _get(base + "/api/company/search/", {"q": symbol or name}).json()
        hit = next((h for h in hits if h.get("url", "").startswith("/company/")
                    and (symbol or same_company(name, h.get("name")))), None)
        if not hit:
            return None
        url = base + hit["url"]
        robots = RobotFileParser()
        res = _get(base + "/robots.txt")
        robots.parse(res.text.splitlines() if res.status_code == 200 else [])
        if not robots.can_fetch(HEADERS["User-Agent"], url):
            return None
        page = _get(url)
        if page.status_code != 200:
            return None
        doc = html.fromstring(page.content)
        tables = doc.xpath("//section[@id='profit-loss']//table")
        if not tables:
            return None
        years = [" ".join(th.text_content().split()) for th in tables[0].xpath(".//thead//th")][1:]
        for row in tables[0].xpath(".//tbody/tr"):
            cells = [" ".join(td.text_content().split()) for td in row.xpath("./td")]
            if cells and re.match(r"(Sales|Revenue)", cells[0]):
                pairs = [(y, v) for y, v in zip(years, cells[1:]) if v and y != "TTM"][-5:]
                return {"name": hit["name"], "url": url,
                        "turnover": [{"year": y, "value": v, "unit": "Rs crore", "source": "Screener"} for y, v in pairs]}
        return None
    except Exception as e:  # noqa: BLE001
        log.info("Screener lookup failed: %s", e)
        return None


def news(name, limit=6):
    try:
        res = _get("https://news.google.com/rss/search", {"q": f'"{name}"', "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})
        root = etree.fromstring(res.content, etree.XMLParser(resolve_entities=False, no_network=True, recover=True))
        items = []
        for it in root.findall(".//item"):
            title, date = (it.findtext("title") or "").strip(), ""
            try:
                date = parsedate_to_datetime(it.findtext("pubDate")).date().isoformat()
            except (TypeError, ValueError):
                pass
            if title:
                items.append({"headline": title, "date": date, "url": it.findtext("link") or ""})
        return sorted(items, key=lambda x: x["date"], reverse=True)[:limit]
    except Exception as e:  # noqa: BLE001
        log.info("News lookup failed: %s", e)
        return []


def is_public_url(url):
    """Guard for the user-supplied website: http(s) only, and every resolved address must be public."""
    try:
        p = urlparse(url)
        if p.scheme not in ("http", "https") or not p.hostname:
            return False
        infos = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == "https" else 80))
        return all(ipaddress.ip_address(i[4][0]).is_global for i in infos)
    except (OSError, ValueError):
        return False


def website(url):
    try:
        for _ in range(4):
            if not is_public_url(url):
                return None
            res = _get(url, allow_redirects=False)
            if res.is_redirect:
                url = urljoin(url, res.headers.get("location", ""))
                continue
            if res.status_code != 200:
                return None
            doc = html.fromstring(res.content)
            for bad in doc.xpath("//script|//style|//noscript"):
                bad.drop_tree()
            meta = " ".join(doc.xpath("//meta[@name='description']/@content"))
            return {"url": url, "text": f"{meta}\n{' '.join(doc.text_content().split())}"[:4000]}
        return None
    except Exception as e:  # noqa: BLE001
        log.info("Website fetch failed: %s", e)
        return None
