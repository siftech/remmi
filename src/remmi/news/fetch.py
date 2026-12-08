"""Articles in full: each story's page fetched politely and its main text
extracted (trafilatura, from remmi[news]).

    fetcher = ArticleFetcher(user_agent="my-app/1.0 (you@example.org)", cache=cache)
    full = fetcher.fetch(feeds.read(KNOWN_FEEDS["spacenews"], limit=10))
    full[0].text            # the story's text; full[0].depth == "full"

What stays shallow, and says why (Article.note), rather than failing the
batch: Google News items (their links are Google's; remmi doesn't decode
them), outlets outside full_domains (when given: an allowlist of outlets
cleared for full text), pages robots.txt disallows, refusals (paywalls, bot
walls: 401, 402, 403, 451), pages gone (404, 410), pages that aren't HTML
or are too large, and pages with no article text found.

Politeness: robots.txt is read once per host and obeyed; requests to one
host are a second apart (min_interval), one at a time; each page's
extraction is cached for max_age (30 days by default), so a story is
fetched once. Server errors that outlast the retries leave the story
shallow, and aren't cached, so a later run tries again.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from typing import Any

from ..cache import TimedReplies
from ..client import ServiceClient, ServiceError
from ..robots import RobotsRules
from .articles import Article, parse_date

logger = logging.getLogger("remmi.news")

MAX_AGE = 30 * 86400.0
MAX_BYTES = 5_000_000
REFUSALS = {401, 402, 403, 451}  # paywalls and bot walls: don't push
GONE = {404, 410}

# An extractor: (html, url) -> {"text", "title", "author", "date",
# "sitename", "language"}, or None when it finds no article.
Extractor = Callable[[str, str], dict[str, Any] | None]


def trafilatura_extract(html: str, url: str) -> dict[str, Any] | None:
    """The page's main text and metadata, by trafilatura (remmi[news])."""
    try:
        import trafilatura
    except ImportError as error:
        raise ImportError(
            "full articles need trafilatura: pip install 'remmi[news]'",
        ) from error
    found = trafilatura.extract(
        html,
        url=url,
        output_format="json",
        with_metadata=True,
        include_comments=False,
    )
    return json.loads(found) if found else None


class ArticleFetcher:
    """Fetches articles in full (see the module's notes).

    user_agent: your tool and how to reach you (robots.txt is read for
    it). cache: a remmi ResponseCache, keeping each page's extraction for
    max_age. full_domains: if given, only these outlets' stories are
    fetched ("spacenews.com"; subdomains included); the rest stay shallow.
    extract: the extractor (trafilatura by default)."""

    def __init__(
        self,
        *,
        user_agent: str,
        cache: Any = None,
        max_age: float = MAX_AGE,
        full_domains: Iterable[str] | None = None,
        min_interval: float = 1.0,
        max_bytes: int = MAX_BYTES,
        timeout: tuple[float, float] = (10.0, 60.0),
        retries: int = 1,
        max_wait: float = 120.0,
        extract: Extractor | None = None,
    ) -> None:
        if not user_agent or not user_agent.strip():
            raise ValueError(
                "articles are crawled: give a User-Agent saying who you are"
            )
        self.cache = cache
        self.max_age = max_age
        self.max_bytes = max_bytes
        self.full_domains = (
            None
            if full_domains is None
            else tuple(domain.lower().removeprefix("www.") for domain in full_domains)
        )
        self.extract = extract or trafilatura_extract
        self._client = ServiceClient(
            user_agent=user_agent,
            headers={"Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5"},
            timeout=timeout,
            retries=retries,
            max_wait=max_wait,
            min_interval=min_interval,
            max_concurrent=1,
            label="news articles",
        )
        self._robots = RobotsRules(self._client, user_agent)
        self._replies = TimedReplies(
            cache,
            "news-articles",
            kind="news-article",
            purpose="news articles",
        )
        self._memory: dict[str, str] = {}

    def fetch(self, articles: Sequence[Article]) -> list[Article]:
        """The articles in full where allowed and found, the rest shallow
        with a note saying why; in the order given."""
        return [self.fetch_one(article) for article in articles]

    def fetch_url(self, url: str) -> Article:
        """One page, by URL, as an Article (full when its text is found)."""
        return self.fetch_one(Article(url=url, source="web"))

    def fetch_one(self, article: Article) -> Article:
        if article.depth == "full":
            return article
        if not article.fetchable:
            return replace(article, note="Google News links are shallow only")
        if self.full_domains is not None and not self._cleared(article.domain):
            return replace(article, note="outlet not in full_domains")
        try:
            found = self._extraction(article.url)
        except ServiceError as error:
            logger.info("news: %s: %s; left shallow", article.url, error)
            status = f"HTTP {error.status}" if error.status else "unreachable"
            return replace(article, note=f"{status}; will retry on a later run")
        if found.get("note"):
            return replace(article, note=found["note"])
        return replace(
            article,
            depth="full",
            text=found["text"],
            title=article.title or found.get("title") or "",
            author=article.author or found.get("author") or "",
            outlet=article.outlet or found.get("sitename") or "",
            published=article.published or parse_date(found.get("date")),
            language=article.language or found.get("language") or "",
            note="",
        )

    def _cleared(self, domain: str) -> bool:
        return any(
            domain == allowed or domain.endswith("." + allowed)
            for allowed in self.full_domains or ()
        )

    def _extraction(self, url: str) -> dict[str, Any]:
        """The page's extraction ({"text", ...}, or {"note": why not}),
        cached; a ServiceError for failures worth retrying later (never
        cached)."""

        def fetch() -> str:
            return json.dumps(self._fetch_and_extract(url))

        if self.cache is None:
            if url not in self._memory:
                self._memory[url] = fetch()
            return json.loads(self._memory[url])
        return json.loads(self._replies.get(url, self.max_age, fetch))

    def _fetch_and_extract(self, url: str) -> dict[str, Any]:
        if not self._robots.allowed(url):
            return {"note": "robots.txt disallows it"}
        try:
            response = self._client.request(
                "GET",
                url,
                expect="response",
                use_cache=False,
                accept_statuses=sorted(REFUSALS | GONE),
            )
        except ServiceError as error:
            if error.status in REFUSALS | GONE:
                return {"note": f"HTTP {error.status}"}
            raise
        if response.status_code in REFUSALS | GONE:
            return {"note": f"HTTP {response.status_code}"}
        kind = (
            (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        )
        if kind and "html" not in kind:
            return {"note": f"not a web page ({kind})"}
        content = response.content or b""
        if len(content) > self.max_bytes:
            return {"note": f"page over max_bytes ({len(content)} bytes)"}
        encoding = getattr(response, "encoding", None) or "utf-8"
        html = content.decode(encoding, errors="replace")
        found = self.extract(html, url)
        text = str((found or {}).get("text") or "").strip()
        if not text:
            return {"note": "no article text found"}
        return {
            "text": text,
            "title": str(found.get("title") or ""),
            "author": str(found.get("author") or ""),
            "date": str(found.get("date") or ""),
            "sitename": str(found.get("sitename") or ""),
            "language": str(found.get("language") or ""),
        }
