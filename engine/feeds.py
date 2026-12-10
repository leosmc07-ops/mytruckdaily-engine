"""Stories from the trucking RSS feeds. A feed that answers 404 / 403 / 5xx or times out is skipped and logged.

Full article text comes from the feed (content:encoded) when it has it, otherwise from the article page. A story
is never used twice: its canonical URL and normalised title are checked against mtd_stories, and near-identical
headlines (the same news from another outlet) published in the last 10 days are skipped too.
"""
import calendar
import hashlib
import html
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from urllib.parse import urlsplit, urlunsplit

import requests

from engine.config import UA, log

FEEDS = [
    ("FreightWaves", "https://www.freightwaves.com/feed"),
    ("FMCSA", "https://www.fmcsa.dot.gov/newsroom/rss.xml"),
    ("Transport Topics", "https://www.ttnews.com/rss.xml"),
    ("CCJ", "https://www.ccjdigital.com/rss"),
    ("Overdrive", "https://www.overdriveonline.com/feed"),
]
MIN_TEXT = 700            # characters of article text needed to write from
MAX_TEXT = 12000          # characters sent to the model
SKIP_TITLE = re.compile(r"podcast|webinar|sponsored|what the truck|daily dose|freightwaves now|watch:|video:|"
                        r"\bpodcast\b|newsletter|press release roundup|\bjobs?\b report card", re.I)

# relevance to US truck drivers, owner-operators and small fleets
KEYWORDS = {
    3: ["truck driver", "drivers", "owner-operator", "owner operator", "trucker", "fmcsa", "cdl", "diesel", "spot rate",
        "contract rate", "freight rates", "capacity", "broker", "hours of service", "eld", "english proficiency",
        "detention", "truck parking", "cargo theft", "double brokering", "insurance", "dot ", "inspection"],
    2: ["trucking", "carrier", "freight", "fleet", "load", "tender", "reefer", "flatbed", "dry van", "rates",
        "tariff", "regulation", "rule", "safety", "crash", "fuel", "toll", "emissions", "epa"],
    -3: ["ocean", "container ship", "vessel", "air cargo", "airline", "port of", "maritime", "drone delivery"],
    -2: ["acquires", "acquisition", "earnings call", "names new", "appoints", "promoted to", "ceo", "succeed"],
}


@dataclass
class Story:
    source: str
    title: str
    url: str
    published: datetime
    text: str = ""
    score: float = 0.0
    numbers: int = 0
    extra: dict = field(default_factory=dict)

    @property
    def url_key(self) -> str:
        return url_key(self.url)

    @property
    def title_key(self) -> str:
        return title_key(self.title)


# ---------------------------------------------------------------------- keys
def canonical_url(url: str) -> str:
    p = urlsplit(url.strip())
    return urlunsplit((p.scheme.lower() or "https", p.netloc.lower().removeprefix("www."), p.path.rstrip("/"), "", ""))


def url_key(url: str) -> str:
    return "u:" + hashlib.sha1(canonical_url(url).encode()).hexdigest()[:20]


def _words(title: str) -> List[str]:
    return re.findall(r"[a-z0-9]+", html.unescape(title).lower())


def title_key(title: str) -> str:
    return "t:" + hashlib.sha1(" ".join(_words(title)).encode()).hexdigest()[:20]


STOP = set("a an the of to in on for and or is are as at by with from its it this that be will new over after".split())


def similar(a: str, b: str, threshold: float = 0.6) -> bool:
    wa, wb = set(_words(a)) - STOP, set(_words(b)) - STOP
    if not wa or not wb:
        return False
    return len(wa & wb) / len(wa | wb) >= threshold


# ---------------------------------------------------------------------- text
def html_to_text(raw: str) -> str:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(raw or "", "html.parser")
    for tag in soup(["script", "style", "noscript", "figure", "figcaption", "aside", "form", "iframe"]):
        tag.decompose()
    paras = [p.get_text(" ", strip=True) for p in soup.find_all(["p", "li", "h2", "h3"])]
    text = "\n".join(p for p in paras if len(p) > 1) or soup.get_text(" ", strip=True)
    return re.sub(r"[ \t\xa0]+", " ", html.unescape(text)).strip()


def article_text(url: str, session: Optional[requests.Session] = None) -> str:
    """Main text of an article page (<article> paragraphs, else all paragraphs). '' when the page can't be read."""
    from bs4 import BeautifulSoup
    s = session or requests
    try:
        r = s.get(url, headers={"User-Agent": UA}, timeout=25)
    except requests.RequestException as e:
        log(f"   article fetch failed ({type(e).__name__}): {url}")
        return ""
    if r.status_code != 200:
        log(f"   article fetch HTTP {r.status_code}: {url}")
        return ""
    soup = BeautifulSoup(r.text, "html.parser")
    body = soup.find("article") or soup.find("main") or soup
    return html_to_text(str(body))


NUM = re.compile(r"\d")


def count_figures(text: str) -> int:
    return len(re.findall(r"(?<![\w.])\$?\d[\d,]*(?:\.\d+)?%?", text))


def score(story: Story, now: datetime) -> float:
    t = (story.title + " " + story.text[:3000]).lower()
    s = 0.0
    for w, words in KEYWORDS.items():
        s += w * sum(1 for k in words if k in t)
    age_h = max((now - story.published).total_seconds() / 3600, 0)
    s += max(0.0, 12 - age_h / 4)                    # fresher is better (0 after 48 h)
    s += min(story.numbers, 8) * 0.75                 # figures make better stat slides
    return s


# ---------------------------------------------------------------------- fetch
def fetch_feed(name: str, url: str, session: requests.Session, now: datetime, max_age: timedelta) -> List[Story]:
    import feedparser
    try:
        r = session.get(url, headers={"User-Agent": UA, "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.5"},
                        timeout=25)
    except requests.RequestException as e:
        log(f"   feed {name}: skipped ({type(e).__name__})")
        return []
    if r.status_code != 200:
        log(f"   feed {name}: skipped (HTTP {r.status_code})")
        return []
    parsed = feedparser.parse(r.content)
    out = []
    for e in parsed.entries:
        title = html.unescape(e.get("title", "")).strip()
        link = e.get("link", "").strip()
        when = e.get("published_parsed") or e.get("updated_parsed")
        if not title or not link or not when:
            continue
        published = datetime.fromtimestamp(calendar.timegm(when), timezone.utc)
        if now - published > max_age or SKIP_TITLE.search(title):
            continue
        content = (e.get("content") or [{}])[0].get("value", "") or e.get("summary", "")
        out.append(Story(name, title, link, published, html_to_text(content)))
    log(f"   feed {name}: {len(out)} recent stories")
    return out


def candidates(used_keys: set, recent_titles: List[str], now: Optional[datetime] = None, limit: int = 6,
               session: Optional[requests.Session] = None, feeds=None) -> List[Story]:
    """Best unused stories across all feeds, with full text, best first."""
    now = now or datetime.now(timezone.utc)
    session = session or requests.Session()
    pool: List[Story] = []
    for hours in (48, 96):
        pool = []
        for name, url in feeds or FEEDS:
            pool += fetch_feed(name, url, session, now, timedelta(hours=hours))
        pool = [s for s in pool if s.url_key not in used_keys and s.title_key not in used_keys]
        if len(pool) >= 3:
            break
    fresh, seen = [], list(recent_titles)
    for s in sorted(pool, key=lambda s: s.published, reverse=True):
        if any(similar(s.title, t) for t in seen):
            continue
        seen.append(s.title)
        fresh.append(s)
    for s in fresh:
        s.numbers = count_figures(s.text)
        s.score = score(s, now)
    fresh.sort(key=lambda s: s.score, reverse=True)
    picked = []
    for s in fresh:
        if len(s.text) < MIN_TEXT:
            s.text = article_text(s.url, session) or s.text
            s.numbers = count_figures(s.text)
        if len(s.text) < MIN_TEXT:
            log(f"   skip (too little text, {len(s.text)} chars): {s.title[:80]}")
            continue
        s.text = s.text[:MAX_TEXT]
        picked.append(s)
        if len(picked) >= limit:
            break
    log(f"   {len(picked)} candidate stories: " + " | ".join(f"{s.source}: {s.title[:50]}" for s in picked))
    return picked
