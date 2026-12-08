"""News feeds (RSS 2.0, RSS 1.0, Atom, JSON Feed) as shallow Articles,
read politely: each feed at most once per refresh interval, and then with
ETag and Last-Modified, so an unchanged feed costs a "304 Not Modified".

    feeds = FeedClient(user_agent="my-app/1.0 (you@example.org)", cache=cache)
    feeds.read(KNOWN_FEEDS["spacenews"])        # Articles, newest first
    feeds.read("https://gizmodo.com/feed")      # any feed, by URL
    feeds.read(google_news("launch", site="reuters.com", when="7d"))

Feeds are parsed natively (the standard library's XML parser, or lxml's
forgiving one for broken feeds when lxml is installed): no feed library.

Google News search feeds reach outlets without feeds of their own (Reuters,
AP). Their links are Google's redirects, which only Google can expand, so
their Articles are shallow only (Article.fetchable is False).
"""

from __future__ import annotations

import json
import logging
import re
import time
import xml.etree.ElementTree as ElementTree
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from ..client import ServiceClient
from .articles import Article, parse_date, plain_text

logger = logging.getLogger("remmi.news")

REFRESH = 900.0  # a feed is asked for at most every 15 minutes
GOOGLE_NEWS = "https://news.google.com/rss/search"


@dataclass(frozen=True)
class Feed:
    """A feed: its URL, a name, and the outlet its stories come from (when
    the feed doesn't say, or says it differently). source: "feed", or
    "google-news" for Google News search feeds (shallow only)."""

    url: str
    name: str = ""
    outlet: str = ""
    source: str = "feed"


# A few feeds to start from; add your own, or pass any feed's URL.
KNOWN_FEEDS = {
    "spacenews": Feed("https://spacenews.com/feed/", "SpaceNews", "SpaceNews"),
    "gizmodo": Feed("https://gizmodo.com/feed", "Gizmodo", "Gizmodo"),
    "bbc-news": Feed(
        "https://feeds.bbci.co.uk/news/rss.xml",
        "BBC News: top stories",
        "BBC News",
    ),
    "bbc-world": Feed(
        "https://feeds.bbci.co.uk/news/world/rss.xml",
        "BBC News: world",
        "BBC News",
    ),
}


def google_news(
    query: str,
    *,
    site: str | None = None,
    when: str | None = None,
    language: str = "en",
    country: str = "US",
) -> Feed:
    """A Google News search feed: stories matching query, from one site if
    given ("reuters.com"), from the last `when` ("24h", "7d") if given, in
    Google News' edition for language and country. Shallow only."""
    terms = [query.strip()]
    if site:
        terms.append(f"site:{site.strip()}")
    if when:
        terms.append(f"when:{when.strip()}")
    params = {
        "q": " ".join(term for term in terms if term),
        "hl": f"{language}-{country}",
        "gl": country,
        "ceid": f"{country}:{language}",
    }
    name = f"Google News: {params['q']}"
    return Feed(f"{GOOGLE_NEWS}?{urlencode(params)}", name, "", source="google-news")


# ------------------------------------------------------------ parsing


def parse_feed(text: str, feed: Feed | None = None) -> list[Article]:
    """A feed's items as shallow Articles, in the feed's order: RSS 2.0,
    RSS 1.0, Atom, or JSON Feed. Items without a link are left out."""
    feed = feed or Feed("")
    stripped = text.lstrip("﻿ \t\r\n")
    if stripped.startswith("{"):
        return _json_feed(json.loads(stripped), feed)
    root = _xml(stripped)
    if _local(root.tag) == "feed":
        return _atom(root, feed)
    return _rss(root, feed)


def _xml(text: str) -> ElementTree.Element:
    """The feed's XML; lxml's recovering parser for broken XML, if lxml is
    installed. The text is already decoded, so its XML declaration (which may
    name another encoding) is dropped before parsing it as UTF-8."""
    text = re.sub(r"^\s*<\?xml[^>]*\?>", "", text)
    try:
        return ElementTree.fromstring(text.encode("utf-8"))
    except ElementTree.ParseError:
        try:
            from lxml import etree
        except ImportError:
            raise
        parser = etree.XMLParser(recover=True, resolve_entities=False, no_network=True)
        recovered = etree.fromstring(text.encode("utf-8"), parser)
        if recovered is None:
            raise
        return ElementTree.fromstring(etree.tostring(recovered))


def _local(tag: Any) -> str:
    """A tag's name without its namespace ("{http://...}item" -> "item")."""
    return str(tag).rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _child(element: ElementTree.Element, *names: str) -> ElementTree.Element | None:
    for child in element:
        if _local(child.tag) in names:
            return child
    return None


def _text(element: ElementTree.Element, *names: str) -> str:
    """The text of the first child with one of these names (namespaces
    ignored; "dc:creator" is "creator")."""
    for name in names:
        child = _child(element, name)
        if child is not None and (child.text or "").strip():
            return child.text.strip()
    return ""


def _rss(root: ElementTree.Element, feed: Feed) -> list[Article]:
    channel = _child(root, "channel")
    outlet = feed.outlet or (_text(channel, "title") if channel is not None else "")
    language = _text(channel, "language") if channel is not None else ""
    items = [element for element in root.iter() if _local(element.tag) == "item"]
    found = []
    for item in items:
        link = _text(item, "link")
        guid = _child(item, "guid")
        if not link and guid is not None and guid.get("isPermaLink") != "false":
            link = (guid.text or "").strip()
        if not link:
            continue
        title = plain_text(_text(item, "title"))
        source = _child(item, "source")
        item_outlet = (source.text or "").strip() if source is not None else ""
        if feed.source == "google-news" and item_outlet:
            # Google News titles end " - <outlet>": the outlet has its own field.
            suffix = f" - {item_outlet}"
            title = title[: -len(suffix)] if title.endswith(suffix) else title
        found.append(
            Article(
                url=link,
                title=title,
                outlet=item_outlet or outlet,
                published=parse_date(_text(item, "pubDate", "date")),
                summary=plain_text(_text(item, "description")),
                language=language,
                author=plain_text(_text(item, "creator", "author")),
                source=feed.source,
                feed=feed.url,
            ),
        )
    return found


def _atom(root: ElementTree.Element, feed: Feed) -> list[Article]:
    outlet = feed.outlet or plain_text(_text(root, "title"))
    language = root.get("{http://www.w3.org/XML/1998/namespace}lang", "")
    found = []
    for entry in root:
        if _local(entry.tag) != "entry":
            continue
        link = ""
        for candidate in entry:
            if _local(candidate.tag) == "link" and candidate.get(
                "rel", "alternate"
            ) == ("alternate"):
                link = candidate.get("href", "")
                break
        if not link:
            continue
        author = _child(entry, "author")
        found.append(
            Article(
                url=link,
                title=plain_text(_text(entry, "title")),
                outlet=outlet,
                published=parse_date(_text(entry, "published", "updated")),
                summary=plain_text(_text(entry, "summary", "content")),
                language=language,
                author=_text(author, "name") if author is not None else "",
                source=feed.source,
                feed=feed.url,
            ),
        )
    return found


def _json_feed(data: dict[str, Any], feed: Feed) -> list[Article]:
    outlet = feed.outlet or str(data.get("title") or "")
    found = []
    for item in data.get("items") or []:
        link = item.get("url") or item.get("external_url") or ""
        if not link:
            continue
        authors = item.get("authors") or (
            [item["author"]] if item.get("author") else []
        )
        found.append(
            Article(
                url=link,
                title=str(item.get("title") or ""),
                outlet=outlet,
                published=parse_date(
                    item.get("date_published") or item.get("date_modified")
                ),
                summary=plain_text(
                    item.get("summary") or item.get("content_text") or ""
                ),
                language=str(item.get("language") or data.get("language") or ""),
                author=", ".join(str(author.get("name", "")) for author in authors),
                source=feed.source,
                feed=feed.url,
            ),
        )
    return found


# ------------------------------------------------------------ reading


class FeedClient:
    """Reads feeds politely (see the module's notes).

    user_agent: your tool and how to reach you. cache: a remmi
    ResponseCache, keeping each feed (and its ETag and Last-Modified) for
    other processes; without one, this process remembers them. refresh: the
    least time between requests for one feed (15 minutes by default).
    min_interval: the least time between requests to one host."""

    def __init__(
        self,
        *,
        user_agent: str,
        cache: Any = None,
        refresh: float = REFRESH,
        min_interval: float = 1.0,
        timeout: tuple[float, float] = (10.0, 60.0),
        retries: int = 1,
        max_wait: float = 120.0,
    ) -> None:
        if not user_agent or not user_agent.strip():
            raise ValueError("give a User-Agent saying who you are")
        self.cache = cache
        self.refresh = refresh
        self._client = ServiceClient(
            user_agent=user_agent,
            headers={
                "Accept": (
                    "application/rss+xml, application/atom+xml, "
                    "application/feed+json, application/xml;q=0.9, */*;q=0.8"
                ),
            },
            timeout=timeout,
            retries=retries,
            max_wait=max_wait,
            min_interval=min_interval,
            max_concurrent=1,
            label="feeds",
        )
        self.clock = time.time  # injectable, for tests
        self._memory: dict[str, dict[str, Any]] = {}

    def read(self, feed: Feed | str, *, limit: int | None = None) -> list[Article]:
        """A feed's stories as shallow Articles, newest first (undated
        last), at most limit of them."""
        feed = feed if isinstance(feed, Feed) else Feed(str(feed))
        text = self._feed_text(feed.url)
        articles = parse_feed(text, feed)
        articles.sort(
            key=lambda article: (
                article.published is None,
                -(article.published.timestamp() if article.published else 0),
            ),
        )
        return articles[:limit] if limit is not None else articles

    def read_many(
        self,
        feeds: Iterable[Feed | str],
        *,
        limit: int | None = None,
    ) -> list[Article]:
        """Several feeds' stories, each story once (by URL), newest first.
        A feed that fails is logged and skipped."""
        seen: dict[str, Article] = {}
        for feed in feeds:
            try:
                articles = self.read(feed)
            except Exception as error:  # one bad feed shouldn't sink the rest
                url = feed.url if isinstance(feed, Feed) else feed
                logger.warning("news: feed %s failed: %s", url, error)
                continue
            for article in articles:
                seen.setdefault(article.url, article)
        found = sorted(
            seen.values(),
            key=lambda article: (
                article.published is None,
                -(article.published.timestamp() if article.published else 0),
            ),
        )
        return found[:limit] if limit is not None else found

    def _feed_text(self, url: str) -> str:
        """A feed's text: as kept, while younger than refresh; else asked
        for again, conditionally on its ETag and Last-Modified."""
        kept = self._kept(url)
        now = self.clock()
        if kept is not None and now - kept["stored"] < self.refresh:
            return kept["text"]
        headers = {}
        if kept is not None and kept.get("etag"):
            headers["If-None-Match"] = kept["etag"]
        if kept is not None and kept.get("last_modified"):
            headers["If-Modified-Since"] = kept["last_modified"]
        response = self._client.request(
            "GET",
            url,
            headers=headers,
            expect="response",
            use_cache=False,
        )
        if response.status_code == 304 and kept is not None:
            entry = {**kept, "stored": now}
        else:
            entry = {
                "stored": now,
                "text": decoded(response),
                "etag": response.headers.get("ETag", ""),
                "last_modified": response.headers.get("Last-Modified", ""),
            }
        self._keep(url, entry)
        return entry["text"]

    def _kept(self, url: str) -> dict[str, Any] | None:
        if self.cache is None:
            return self._memory.get(url)
        return self.cache.get(self.cache.key("GET", url, expect="news-feed"))

    def _keep(self, url: str, entry: dict[str, Any]) -> None:
        if self.cache is None:
            self._memory[url] = entry
            return
        self.cache.put(
            self.cache.key("GET", url, expect="news-feed"),
            entry,
            endpoint=url.split("/")[2] if "//" in url else url,
            purpose="news feed",
        )


def decoded(response: Any) -> str:
    """A feed's bytes as text, in the encoding its XML declaration names,
    else the one HTTP names, else UTF-8."""
    content = response.content or b""
    declared = re.match(rb"^\s*<\?xml[^>]*encoding=[\"']([\w.-]+)", content)
    encoding = (
        declared.group(1).decode("ascii")
        if declared
        else getattr(response, "encoding", None) or "utf-8"
    )
    try:
        return content.decode(encoding, errors="replace")
    except LookupError:  # an encoding Python doesn't know
        return content.decode("utf-8", errors="replace")


def known_feeds(names: Sequence[str]) -> list[Feed]:
    """KNOWN_FEEDS by name, in order."""
    return [KNOWN_FEEDS[name] for name in names]
