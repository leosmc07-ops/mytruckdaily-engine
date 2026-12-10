from datetime import datetime, timedelta, timezone

from engine import feeds
from tests.conftest import FakeResponse

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


def rss(items):
    body = "".join(
        f"<item><title>{t}</title><link>{l}</link><pubDate>{d:%a, %d %b %Y %H:%M:%S +0000}</pubDate>"
        f"<content:encoded><![CDATA[{c}]]></content:encoded></item>" for t, l, d, c in items)
    return ('<?xml version="1.0"?><rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">'
            f"<channel><title>x</title>{body}</channel></rss>")


LONG = "<p>" + "Truck drivers and carriers saw spot rates rise 12% as diesel hit $3.59 a gallon. " * 12 + "</p>"


class Session:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, url, **kw):
        self.calls.append(url)
        r = self.routes.get(url)
        if isinstance(r, Exception):
            raise r
        return r or FakeResponse(404, text="not found")


def test_404_and_403_feeds_are_skipped():
    ok = rss([("Spot rates jump for truck drivers", "https://a.com/1", NOW - timedelta(hours=2), LONG)])
    s = Session({"https://ok/feed": FakeResponse(200, text=ok, content=ok.encode()),
                 "https://blocked/feed": FakeResponse(403, text="forbidden")})
    out = feeds.candidates(set(), [], now=NOW, session=s,
                           feeds=[("Missing", "https://missing/feed"), ("Blocked", "https://blocked/feed"),
                                  ("OK", "https://ok/feed")])
    assert [x.title for x in out] == ["Spot rates jump for truck drivers"]


def test_network_error_feed_is_skipped():
    import requests
    ok = rss([("Diesel prices fall for truckers", "https://a.com/2", NOW - timedelta(hours=1), LONG)])
    s = Session({"https://down/feed": requests.ConnectionError("boom"),
                 "https://ok/feed": FakeResponse(200, text=ok, content=ok.encode())})
    out = feeds.candidates(set(), [], now=NOW, session=s, feeds=[("Down", "https://down/feed"), ("OK", "https://ok/feed")])
    assert len(out) == 1


def test_used_stories_are_never_returned():
    items = [("Story A about truck drivers", "https://a.com/a?utm=x", NOW - timedelta(hours=1), LONG),
             ("Story B about carriers and brokers", "https://a.com/b", NOW - timedelta(hours=2), LONG)]
    x = rss(items)
    s = Session({"https://ok/feed": FakeResponse(200, text=x, content=x.encode())})
    used = {feeds.url_key("https://www.a.com/a/")}          # same article, different URL form
    out = feeds.candidates(used, [], now=NOW, session=s, feeds=[("OK", "https://ok/feed")])
    assert [o.title for o in out] == ["Story B about carriers and brokers"]
    used = {feeds.title_key("Story B about carriers and brokers")}
    out = feeds.candidates(used, [], now=NOW, session=s, feeds=[("OK", "https://ok/feed")])
    assert [o.title for o in out] == ["Story A about truck drivers"]


def test_same_news_from_another_outlet_is_skipped():
    x = rss([("FMCSA pivots broker transparency push to cargo theft fight", "https://b.com/1", NOW, LONG)])
    s = Session({"https://ok/feed": FakeResponse(200, text=x, content=x.encode())})
    recent = ["Broker transparency: FMCSA pivots push to cargo theft fight"]
    assert feeds.candidates(set(), recent, now=NOW, session=s, feeds=[("OK", "https://ok/feed")]) == []


def test_short_feed_text_falls_back_to_article_page():
    x = rss([("Short summary story for truck drivers", "https://c.com/s", NOW, "<p>Too short.</p>")])
    page = f"<html><body><nav>menu</nav><article>{LONG}</article></body></html>"
    s = Session({"https://ok/feed": FakeResponse(200, text=x, content=x.encode()),
                 "https://c.com/s": FakeResponse(200, text=page)})
    out = feeds.candidates(set(), [], now=NOW, session=s, feeds=[("OK", "https://ok/feed")])
    assert len(out) == 1 and "spot rates rise 12%" in out[0].text and "menu" not in out[0].text


def test_old_and_podcast_items_are_skipped():
    x = rss([("WHAT THE TRUCK?!? episode", "https://d.com/p", NOW, LONG),
             ("Old trucking news", "https://d.com/o", NOW - timedelta(days=9), LONG)])
    s = Session({"https://ok/feed": FakeResponse(200, text=x, content=x.encode())})
    assert feeds.candidates(set(), [], now=NOW, session=s, feeds=[("OK", "https://ok/feed")]) == []
