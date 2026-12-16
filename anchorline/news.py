"""News and filings ingestion, de-duplication and ticker mapping.

Sources (all public): Alpaca News API, SEC EDGAR current filings (8-K, SC 13D), press-release wires
(GlobeNewswire, PR Newswire, Business Wire RSS), Federal Reserve releases (macro context only).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import re
import time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

import requests

from . import config as C
from .db import ex, log, q1, now_iso

UA = C.env("SEC_USER_AGENT", "AnchorlinePilot learning-exercise research contact@example.com")
TICKER_RE = re.compile(r"\((?:NASDAQ|NYSE|NYSE American|NYSE MKT|AMEX|Nasdaq|NasdaqGS|NasdaqCM|NasdaqGM)\s*[:\-]\s*([A-Z]{1,5}(?:\.[A-Z])?)\)")
TAG_RE = re.compile(r"<[^>]+>")

RSS_FEEDS = [
    ("globenewswire", "https://www.globenewswire.com/RssFeed/orgclass/1/feedTitle/GlobeNewswire%20-%20News%20about%20Public%20Companies"),
    ("prnewswire", "https://www.prnewswire.com/rss/news-releases-list.rss"),
    ("businesswire", "https://feed.businesswire.com/rss/home/?rss=G1QFDERJXkJeEFpRWA=="),
]
FED_FEED = ("federalreserve", "https://www.federalreserve.gov/feeds/press_all.xml")
SEC_8K = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&company=&dateb=&owner=include&start=0&count=100&output=atom"
SEC_13D = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=SC+13D&company=&dateb=&owner=include&start=0&count=40&output=atom"

# 8-K items that tend to carry tradable information
GOOD_8K_ITEMS = {"1.01": "material agreement", "2.01": "acquisition/disposition", "2.02": "earnings results",
                 "5.02": "executive change", "7.01": "reg FD", "8.01": "other events", "3.02": "unregistered equity sale",
                 "1.02": "agreement termination", "2.05": "restructuring", "2.06": "impairment"}

_cik_map: dict[str, str] | None = None


def _get(url, headers=None, tries=3):
    h = {"User-Agent": UA, "Accept": "*/*"}
    h.update(headers or {})
    d = 1.0
    for i in range(tries):
        try:
            r = requests.get(url, headers=h, timeout=20)
            if r.status_code in (429, 500, 502, 503) and i < tries - 1:
                time.sleep(d); d *= 2
                continue
            return r
        except requests.RequestException as e:
            if i == tries - 1:
                log("fetch_failed", level="warn", url=url, error=str(e))
                return None
            time.sleep(d); d *= 2
    return None


def _clean(s: str | None) -> str:
    return html.unescape(TAG_RE.sub(" ", s or "")).strip()[:1500]


def _id(url: str, headline: str) -> str:
    return hashlib.sha1((url or headline).encode()).hexdigest()[:20]


def _store(source, kind, headline, summary, url, published, tickers, meta=None) -> bool:
    if not headline or not url:
        return False
    nid = _id(url, headline)
    if q1("SELECT 1 x FROM news_items WHERE id=?", (nid,)):
        return False
    ex("INSERT INTO news_items(id,source,kind,headline,summary,url,published_at,fetched_at,tickers,meta) VALUES(?,?,?,?,?,?,?,?,?,?)",
       (nid, source, kind, headline[:400], summary, url, published, now_iso(), json.dumps(tickers), json.dumps(meta or {})))
    return True


def _iso(s) -> str:
    try:
        d = parsedate_to_datetime(s)
    except Exception:  # noqa: BLE001
        try:
            d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:  # noqa: BLE001
            d = dt.datetime.now(dt.timezone.utc)
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(dt.timezone.utc).isoformat(timespec="seconds")


# ---------------- sources ----------------
def ingest_alpaca(broker, hours=30) -> int:
    start = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)).isoformat(timespec="seconds")
    n, token = 0, None
    for _ in range(4):
        try:
            d = broker.news(start, 50, token)
        except Exception as e:  # noqa: BLE001
            log("news_source_error", level="warn", source="alpaca", error=str(e)); break
        for a in d.get("news", []):
            syms = [s for s in a.get("symbols", []) if re.fullmatch(r"[A-Z]{1,5}", s)]
            if _store(f"alpaca/{(a.get('source') or 'news').lower()}", "stock", a.get("headline", ""),
                      _clean(a.get("summary")), a.get("url", ""), _iso(a.get("created_at", "")), syms[:4]):
                n += 1
        token = d.get("next_page_token")
        if not token:
            break
    return n


def _cik_to_ticker() -> dict[str, str]:
    global _cik_map
    if _cik_map is None:
        r = _get("https://www.sec.gov/files/company_tickers.json")
        _cik_map = {}
        if r is not None and r.status_code == 200:
            for v in r.json().values():
                _cik_map[str(v["cik_str"]).zfill(10)] = v["ticker"]
    return _cik_map


def ingest_edgar() -> int:
    n = 0
    cmap = _cik_to_ticker()
    for url, form in ((SEC_8K, "8-K"), (SEC_13D, "SC 13D")):
        r = _get(url)
        time.sleep(0.3)  # SEC fair-access: <=10 req/s, descriptive User-Agent
        if r is None or r.status_code != 200:
            log("news_source_error", level="warn", source="sec", status=getattr(r, "status_code", None)); continue
        try:
            root = ET.fromstring(r.content)
        except ET.ParseError:
            continue
        ns = {"a": "http://www.w3.org/2005/Atom"}
        for e in root.findall("a:entry", ns):
            title = e.findtext("a:title", "", ns)
            link = (e.find("a:link", ns).get("href") if e.find("a:link", ns) is not None else "")
            summ = _clean(e.findtext("a:summary", "", ns))
            upd = _iso(e.findtext("a:updated", "", ns))
            m = re.search(r"\((\d{10})\)", title)
            tick = cmap.get(m.group(1)) if m else None
            if not tick:
                continue  # can't map to a listed ticker
            items = re.findall(r"Item (\d\.\d\d)", summ)
            if form == "8-K" and not any(i in GOOD_8K_ITEMS for i in items):
                continue
            desc = ", ".join(GOOD_8K_ITEMS.get(i, i) for i in items) or form
            if _store("sec_edgar", "filing", f"{title.split(' - ',1)[-1].strip()} files {form}: {desc}"[:300],
                      f"{form} filing. Items: {', '.join(items) or 'n/a'}. {summ}"[:800], link, upd, [tick],
                      {"form": form, "items": items}):
                n += 1
    return n


def ingest_rss() -> int:
    n = 0
    for name, url in RSS_FEEDS:
        r = _get(url, headers={"User-Agent": "Mozilla/5.0 (compatible; AnchorlineResearch/1.0)"})
        if r is None or r.status_code != 200:
            log("news_source_error", level="warn", source=name, status=getattr(r, "status_code", None)); continue
        try:
            root = ET.fromstring(r.content)
        except ET.ParseError:
            continue
        for it in root.iter("item"):
            title, link = _clean(it.findtext("title")), (it.findtext("link") or "").strip()
            desc = _clean(it.findtext("description"))
            tick = sorted(set(TICKER_RE.findall(f"{title} {desc}")))[:3]
            if not tick:
                continue
            if _store(name, "stock", title, desc, link, _iso(it.findtext("pubDate") or ""), tick):
                n += 1
    return n


def ingest_macro() -> int:
    name, url = FED_FEED
    r = _get(url)
    n = 0
    if r is None or r.status_code != 200:
        return 0
    try:
        root = ET.fromstring(r.content)
    except ET.ParseError:
        return 0
    for it in list(root.iter("item"))[:15]:
        if _store(name, "macro", _clean(it.findtext("title")), _clean(it.findtext("description")),
                  (it.findtext("link") or "").strip(), _iso(it.findtext("pubDate") or ""), []):
            n += 1
    return n


def ingest_all(broker) -> dict:
    out = {}
    for name, fn in (("alpaca", lambda: ingest_alpaca(broker)), ("edgar", ingest_edgar),
                     ("rss", ingest_rss), ("macro", ingest_macro)):
        try:
            out[name] = fn()
        except Exception as e:  # noqa: BLE001
            out[name] = f"error: {e}"
            log("ingest_error", level="warn", source=name, error=str(e))
    log("news_ingested", **out)
    return out
