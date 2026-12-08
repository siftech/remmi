"""remmi.news against fakes: feeds of every kind parsed into Articles,
polite feed reading (refresh, ETag, 304), Google News items shallow only,
GDELT's search, and articles fetched in full or left shallow with a reason."""

import json
import sys
import types
from datetime import UTC, datetime

import pytest

from remmi import ResponseCache, ServiceError
from remmi.news import (
    KNOWN_FEEDS,
    Article,
    ArticleFetcher,
    Feed,
    FeedClient,
    GdeltClient,
    gdelt_query,
    google_news,
    parse_date,
    parse_feed,
)

AGENT = "remmi-tests/1.0 (tests@example.org)"

RSS = """<?xml version="1.0" encoding="ISO-8859-1"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
<channel>
  <title>SpaceNews</title>
  <language>en-US</language>
  <item>
    <title>Older launch</title>
    <link>https://spacenews.com/older-launch/</link>
    <pubDate>Sat, 05 Dec 2026 10:00:00 +0000</pubDate>
    <description>&lt;p&gt;A rocket &amp;amp; a satellite. Caf\xe9.&lt;/p&gt;</description>
    <dc:creator>Jeff Foust</dc:creator>
  </item>
  <item>
    <title>Newer launch</title>
    <link>https://spacenews.com/newer-launch/</link>
    <pubDate>Sun, 06 Dec 2026 09:30:00 GMT</pubDate>
    <description>Another one.</description>
  </item>
  <item><title>No link at all</title></item>
</channel>
</rss>
""".encode("latin-1")

ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xml:lang="en">
  <title>Example Atom</title>
  <entry>
    <title>An Atom story</title>
    <link rel="alternate" href="https://example.org/atom-story"/>
    <link rel="enclosure" href="https://example.org/image.jpg"/>
    <published>2026-12-06T12:00:00Z</published>
    <summary type="html">&lt;b&gt;Bold&lt;/b&gt; summary</summary>
    <author><name>Ada</name></author>
  </entry>
</feed>
"""

JSON_FEED = json.dumps(
    {
        "version": "https://jsonfeed.org/version/1.1",
        "title": "Example JSON",
        "items": [
            {
                "id": "1",
                "url": "https://example.org/json-story",
                "title": "A JSON story",
                "content_text": "Plain text.",
                "date_published": "2026-12-06T08:00:00-06:00",
                "authors": [{"name": "Grace"}],
            },
            {"id": "2", "title": "No URL"},
        ],
    },
)

GOOGLE = """<rss version="2.0"><channel><title>"launch" - Google News</title>
<item>
  <title>Rocket lifts off - Reuters</title>
  <link>https://news.google.com/rss/articles/CBMiOPAQUE?oc=5</link>
  <pubDate>Sun, 06 Dec 2026 11:00:00 GMT</pubDate>
  <source url="https://www.reuters.com">Reuters</source>
</item>
</channel></rss>
"""

BROKEN = "<rss><channel><item><title>Fish & chips</title><link>https://example.org/f</link></item></channel></rss>"


def test_rss_items_become_shallow_articles_in_their_encoding():
    feed = KNOWN_FEEDS["spacenews"]
    response = FakeResponse(RSS, headers={"Content-Type": "application/rss+xml"})
    from remmi.news.feeds import decoded

    articles = parse_feed(decoded(response), feed)
    assert [article.title for article in articles] == ["Older launch", "Newer launch"]
    older = articles[0]
    assert older.url == "https://spacenews.com/older-launch/"
    assert older.outlet == "SpaceNews"
    assert older.published == datetime(2026, 12, 5, 10, tzinfo=UTC)
    assert older.summary == "A rocket & a satellite. Café."
    assert older.author == "Jeff Foust"
    assert older.language == "en-US"
    assert older.depth == "shallow" and older.text == ""
    assert older.feed == feed.url
    assert older.domain == "spacenews.com"


def test_atom_and_json_feeds():
    atom = parse_feed(ATOM)
    assert atom[0].url == "https://example.org/atom-story"  # not the enclosure
    assert atom[0].summary == "Bold summary"
    assert atom[0].author == "Ada"
    assert atom[0].outlet == "Example Atom"
    assert atom[0].language == "en"
    stories = parse_feed(JSON_FEED)
    assert [story.title for story in stories] == ["A JSON story"]
    assert stories[0].published == datetime(2026, 12, 6, 14, tzinfo=UTC)
    assert stories[0].author == "Grace"


def test_broken_feeds_are_recovered_when_lxml_is_there():
    pytest.importorskip("lxml")
    assert [article.url for article in parse_feed(BROKEN)] == ["https://example.org/f"]


def test_google_news_feeds_are_shallow_only_and_name_the_outlet():
    feed = google_news("launch", site="reuters.com", when="7d")
    assert feed.url.startswith("https://news.google.com/rss/search?q=launch+site")
    assert "when%3A7d" in feed.url and "ceid=US%3Aen" in feed.url
    story = parse_feed(GOOGLE, feed)[0]
    assert story.title == "Rocket lifts off"
    assert story.outlet == "Reuters"
    assert story.source == "google-news" and not story.fetchable


def test_dates_in_every_form():
    moment = datetime(2026, 12, 6, 16, 39, tzinfo=UTC)
    assert parse_date("Sun, 06 Dec 2026 16:39:00 GMT") == moment
    assert parse_date("2026-12-06T10:39:00-06:00") == moment
    assert parse_date("2026-12-06T16:39:00Z") == moment
    assert parse_date("20261206T163900Z") == moment
    assert parse_date("not a date") is None
    article = Article(url="https://example.org/a", published=moment)
    assert article.to_dict()["published"] == "2026-12-06T16:39:00Z"
    assert Article.from_dict(article.to_dict()) == article


# ------------------------------------------------------------ fakes


class FakeResponse:
    def __init__(self, body, status=200, headers=None):
        self.status_code = status
        self.content = body if isinstance(body, bytes) else body.encode("utf-8")
        self.text = self.content.decode("utf-8", errors="replace")
        self.headers = headers or {}
        self.encoding = None

    def json(self):
        return json.loads(self.text)


class FakeWeb:
    """Answers by URL from `pages` (a body, or (status, body, headers)),
    recording each request with its headers."""

    def __init__(self, pages):
        self.pages = pages
        self.sent = []

    def get(self, url, params=None, headers=None, **options):
        self.sent.append((url, dict(params or {}), dict(headers or {})))
        page = self.pages.get(url)
        if page is None:
            return FakeResponse("not found", status=404)
        if callable(page):
            page = page(headers or {})
        if isinstance(page, tuple):
            status, body, page_headers = page
            return FakeResponse(body, status=status, headers=page_headers)
        return FakeResponse(page, headers={"Content-Type": "text/html"})


def wired(client, pages):
    """A client (FeedClient, GdeltClient, ArticleFetcher) answered by
    FakeWeb, on a fake clock."""
    service = client._client
    fake = FakeWeb(pages)
    clock = {"now": 1000.0}

    def sleep(seconds):
        clock["now"] += seconds

    service._session = lambda: fake
    service._sleep = sleep
    service._clock = lambda: clock["now"]
    service._random = lambda: 0.0
    if hasattr(client, "clock"):
        client.clock = lambda: clock["now"]
    if hasattr(client, "_replies"):
        client._replies.clock = lambda: clock["now"]
    return fake, clock


# ------------------------------------------------------------ feeds


def test_a_feed_is_asked_for_at_most_every_refresh_then_conditionally():
    feeds = FeedClient(user_agent=AGENT)
    url = KNOWN_FEEDS["spacenews"].url
    answers = []

    def page(headers):
        answers.append(dict(headers))
        if headers.get("If-None-Match") == '"v1"':
            return (304, b"", {})
        return (200, RSS, {"ETag": '"v1"', "Last-Modified": "Sun, 06 Dec 2026"})

    fake, clock = wired(feeds, {url: page})
    first = feeds.read(KNOWN_FEEDS["spacenews"])
    assert [article.title for article in first] == ["Newer launch", "Older launch"]
    feeds.read(KNOWN_FEEDS["spacenews"])
    assert len(fake.sent) == 1  # within refresh: no request
    clock["now"] += 901
    again = feeds.read(KNOWN_FEEDS["spacenews"], limit=1)
    assert len(fake.sent) == 2
    assert answers[1]["If-None-Match"] == '"v1"'
    assert answers[1]["If-Modified-Since"] == "Sun, 06 Dec 2026"
    assert [article.title for article in again] == ["Newer launch"]  # from the 304
    assert fake.sent[0][2]["User-Agent"] == AGENT


def test_feeds_are_kept_in_the_cache_for_other_processes(tmp_path):
    cache = ResponseCache(tmp_path / "cache.sqlite")
    url = "https://example.org/atom"
    first = FeedClient(user_agent=AGENT, cache=cache)
    fake, clock = wired(first, {url: (200, ATOM, {})})
    first.read(url)
    second = FeedClient(user_agent=AGENT, cache=cache)
    other, other_clock = wired(second, {url: (200, ATOM, {})})
    other_clock["now"] = clock["now"]
    assert second.read(url)[0].title == "An Atom story"
    assert other.sent == []


def test_read_many_merges_dedupes_and_skips_a_failing_feed():
    feeds = FeedClient(user_agent=AGENT)
    pages = {
        "https://example.org/rss": (200, RSS, {}),
        "https://example.org/again": (200, RSS, {}),
        "https://example.org/json": (200, JSON_FEED, {}),
    }
    wired(feeds, pages)
    found = feeds.read_many(
        [
            "https://example.org/rss",
            "https://example.org/again",
            "https://example.org/missing",  # a 404: logged, skipped
            Feed("https://example.org/json", outlet="Example"),
        ],
    )
    assert [article.title for article in found] == [
        "A JSON story",
        "Newer launch",
        "Older launch",
    ]


def test_a_user_agent_is_required():
    with pytest.raises(ValueError):
        FeedClient(user_agent=" ")
    with pytest.raises(ValueError):
        ArticleFetcher(user_agent="")
    with pytest.raises(ValueError):
        GdeltClient(user_agent="")


# ------------------------------------------------------------ GDELT


GDELT_REPLY = json.dumps(
    {
        "articles": [
            {
                "url": "https://www.reuters.com/science/rocket-2026-12-06/",
                "url_mobile": "",
                "title": "Rocket lifts off",
                "seendate": "20261206T113000Z",
                "socialimage": "https://www.reuters.com/image.jpg",
                "domain": "reuters.com",
                "language": "English",
                "sourcecountry": "United States",
            },
        ],
    },
)


def test_gdelt_queries_and_filters():
    assert gdelt_query("launch") == "launch"
    assert (
        gdelt_query(
            '"satellite launch"',
            domains=["reuters.com", "apnews.com"],
            languages=["english"],
        )
        == '"satellite launch" (domain:reuters.com OR domain:apnews.com) sourcelang:english'
    )


def test_gdelt_search_gives_shallow_articles_with_publisher_urls():
    gdelt = GdeltClient(user_agent=AGENT)
    base = "https://api.gdeltproject.org/api/v2/doc/doc"
    fake, clock = wired(gdelt, {base: (200, GDELT_REPLY, {})})
    found = gdelt.search("rocket", domains=["reuters.com"], timespan="24h", limit=999)
    story = found[0]
    assert story.url == "https://www.reuters.com/science/rocket-2026-12-06/"
    assert story.source == "gdelt" and story.fetchable
    assert story.outlet == "reuters.com"
    assert story.published == datetime(2026, 12, 6, 11, 30, tzinfo=UTC)
    assert story.extra["sourcecountry"] == "United States"
    params = fake.sent[0][1]
    assert params["query"] == "rocket domain:reuters.com"
    assert params["mode"] == "artlist" and params["format"] == "json"
    assert params["maxrecords"] == "250" and params["timespan"] == "24h"
    gdelt.search("rocket", domains=["reuters.com"], timespan="24h", limit=999)
    assert len(fake.sent) == 1  # the same search: remembered


def test_gdelt_spaces_requests_five_seconds_apart():
    gdelt = GdeltClient(user_agent=AGENT)
    base = "https://api.gdeltproject.org/api/v2/doc/doc"
    fake, clock = wired(gdelt, {base: (200, GDELT_REPLY, {})})
    gdelt.search("one")
    start = clock["now"]
    gdelt.search("two")
    assert clock["now"] - start >= 5.0


def test_gdelt_explains_bad_queries_in_text_which_becomes_an_error():
    gdelt = GdeltClient(user_agent=AGENT)
    base = "https://api.gdeltproject.org/api/v2/doc/doc"
    wired(
        gdelt, {base: (200, "Your search contained a phrase that was too short.", {})}
    )
    with pytest.raises(ServiceError, match="too short"):
        gdelt.search('"a"')


# ------------------------------------------------------------ articles


PAGE = "<html><body><article><p>The whole story.</p></article></body></html>"


def fake_extract(html, url):
    if "whole story" not in html:
        return None
    return {
        "text": "The whole story.",
        "title": "Extracted title",
        "author": "Jeff Foust",
        "date": "2026-12-05",
        "sitename": "SpaceNews",
        "language": "en",
    }


def fetcher_with(pages, **options):
    fetcher = ArticleFetcher(user_agent=AGENT, extract=fake_extract, **options)
    fake, clock = wired(fetcher, pages)
    return fetcher, fake


def test_full_articles_get_their_text_and_fill_what_the_feed_lacked():
    fetcher, fake = fetcher_with(
        {
            "https://spacenews.com/a/": PAGE,
            "https://spacenews.com/robots.txt": (200, "", {}),
        },
    )
    shallow = Article(url="https://spacenews.com/a/", title="Feed title")
    full = fetcher.fetch([shallow])[0]
    assert full.depth == "full" and full.text == "The whole story."
    assert full.title == "Feed title"  # the feed's title kept
    assert full.author == "Jeff Foust" and full.outlet == "SpaceNews"
    assert full.published == datetime(2026, 12, 5, tzinfo=UTC)
    fetcher.fetch([shallow])
    pages = [url for url, _, _ in fake.sent if not url.endswith("robots.txt")]
    assert pages == ["https://spacenews.com/a/"]  # fetched once


def test_what_stays_shallow_says_why():
    pages = {
        "https://example.org/robots.txt": (
            200,
            "User-agent: *\nDisallow: /private/",
            {},
        ),
        "https://example.org/private/a": PAGE,
        "https://example.org/paywall": (402, "pay up", {}),
        "https://example.org/blocked": (403, "bot wall", {"Content-Type": "text/html"}),
        "https://example.org/gone": (410, "", {}),
        "https://example.org/pdf": (200, b"%PDF", {"Content-Type": "application/pdf"}),
        "https://example.org/empty": "<html><body>Nothing here.</body></html>",
        "https://example.org/broken": (503, "down", {}),
    }
    fetcher, fake = fetcher_with(pages)
    google = parse_feed(GOOGLE, google_news("launch"))[0]
    urls = [
        "https://example.org/private/a",
        "https://example.org/paywall",
        "https://example.org/blocked",
        "https://example.org/gone",
        "https://example.org/pdf",
        "https://example.org/empty",
        "https://example.org/broken",
    ]
    results = fetcher.fetch([google] + [Article(url=url) for url in urls])
    notes = [article.note for article in results]
    assert notes == [
        "Google News links are shallow only",
        "robots.txt disallows it",
        "HTTP 402",
        "HTTP 403",
        "HTTP 410",
        "not a web page (application/pdf)",
        "no article text found",
        "HTTP 503; will retry on a later run",
    ]
    assert all(article.depth == "shallow" for article in results)
    assert not any("news.google.com" in url for url, _, _ in fake.sent)


def test_full_domains_is_an_allowlist():
    fetcher, fake = fetcher_with(
        {"https://www.spacenews.com/a": PAGE, "https://gizmodo.com/b": PAGE},
        full_domains=["spacenews.com"],
    )
    cleared, other = fetcher.fetch(
        [
            Article(url="https://www.spacenews.com/a"),
            Article(url="https://gizmodo.com/b"),
        ],
    )
    assert cleared.depth == "full"
    assert other.depth == "shallow" and other.note == "outlet not in full_domains"
    assert not any("gizmodo" in url for url, _, _ in fake.sent)


def test_requests_to_one_host_are_a_second_apart():
    pages = {f"https://example.org/{index}": PAGE for index in range(3)}
    fetcher, fake = fetcher_with(pages)
    clock_before = fetcher._client._clock()
    fetcher.fetch([Article(url=f"https://example.org/{index}") for index in range(3)])
    # robots.txt and three pages: at least three intervals of a second.
    assert fetcher._client._clock() - clock_before >= 3.0


def test_the_default_extractor_is_trafilatura(monkeypatch):
    calls = []

    def extract(html, **options):
        calls.append(options)
        return json.dumps({"text": "From trafilatura.", "title": "T"})

    monkeypatch.setitem(
        sys.modules, "trafilatura", types.SimpleNamespace(extract=extract)
    )
    fetcher = ArticleFetcher(user_agent=AGENT)
    wired(fetcher, {"https://example.org/a": PAGE})
    article = fetcher.fetch_url("https://example.org/a")
    assert article.text == "From trafilatura." and article.depth == "full"
    assert calls[0]["output_format"] == "json" and calls[0]["with_metadata"] is True
    assert calls[0]["url"] == "https://example.org/a"


def test_extractions_are_cached_for_other_processes(tmp_path):
    cache = ResponseCache(tmp_path / "cache.sqlite")
    first, fake = fetcher_with({"https://example.org/a": PAGE}, cache=cache)
    first.fetch_url("https://example.org/a")
    second, other = fetcher_with({"https://example.org/a": PAGE}, cache=cache)
    second._replies.clock = first._replies.clock
    assert second.fetch_url("https://example.org/a").text == "The whole story."
    assert other.sent == []
