"""GDELT's DOC 2.0 API: a free search over the world's online news (65
languages, searched in English), giving articles' metadata (title, URL,
outlet, date, language, country) as shallow Articles, for ArticleFetcher to
take in full.

    gdelt = GdeltClient(user_agent="my-app/1.0 (you@example.org)", cache=cache)
    gdelt.search("satellite launch", timespan="1w", domains=["reuters.com"])

GDELT finds stories across thousands of outlets, with their own URLs, so
it's also the way to Reuters' and AP's stories (which have no public feeds).
Article lists cover the last three months.

Politeness: GDELT asks for at most one request every five seconds; remmi
spaces them so, and caches each search for max_age (15 minutes by default).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from ..cache import TimedReplies
from ..client import ServiceClient, ServiceError
from .articles import Article, parse_date

BASE = "https://api.gdeltproject.org/api/v2/doc/doc"
MIN_INTERVAL = 5.0  # GDELT: at most one request every five seconds
MAX_RECORDS = 250  # GDELT's most per request
MAX_AGE = 900.0


def gdelt_query(
    text: str,
    *,
    domains: Sequence[str] = (),
    languages: Sequence[str] = (),
    countries: Sequence[str] = (),
) -> str:
    """GDELT's query syntax: the text (its own operators pass through:
    "quoted phrases", OR, -excluded), then domain:, sourcelang:, and
    sourcecountry: filters, each list ORed in parentheses."""
    parts = [text.strip()] if text.strip() else []
    for operator, values in (
        ("domain", domains),
        ("sourcelang", languages),
        ("sourcecountry", countries),
    ):
        terms = [f"{operator}:{value.strip()}" for value in values if value.strip()]
        if len(terms) == 1:
            parts.append(terms[0])
        elif terms:
            parts.append("(" + " OR ".join(terms) + ")")
    return " ".join(parts)


class GdeltClient:
    """GDELT's article search (see the module's notes). user_agent: your
    tool and how to reach you. cache: a remmi ResponseCache, keeping each
    search for max_age seconds."""

    def __init__(
        self,
        *,
        user_agent: str,
        cache: Any = None,
        max_age: float = MAX_AGE,
        min_interval: float = MIN_INTERVAL,
        timeout: tuple[float, float] = (10.0, 60.0),
        retries: int = 1,
        max_wait: float = 120.0,
        base: str = BASE,
    ) -> None:
        if not user_agent or not user_agent.strip():
            raise ValueError("give a User-Agent saying who you are")
        self.cache = cache
        self.max_age = max_age
        self._base = base
        self._client = ServiceClient(
            user_agent=user_agent,
            timeout=timeout,
            retries=retries,
            max_wait=max_wait,
            min_interval=min_interval,
            max_concurrent=1,
            label="GDELT",
        )
        self._replies = TimedReplies(
            cache, "gdelt", kind="gdelt", purpose="news search"
        )
        self._memory: dict[str, str] = {}

    def search(
        self,
        text: str,
        *,
        domains: Sequence[str] = (),
        languages: Sequence[str] = (),
        countries: Sequence[str] = (),
        timespan: str | None = "1w",
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = MAX_RECORDS,
        sort: str = "datedesc",
    ) -> list[Article]:
        """Stories matching text, as shallow Articles (source "gdelt").

        domains: outlets ("reuters.com"). languages: GDELT's language names
        or codes ("english", "eng"). countries: source countries (GDELT's
        FIPS codes or names: "US", "unitedkingdom"). timespan: how far back
        ("24h", "1w", "3m"), or start and end instead. limit: at most 250.
        sort: "datedesc", "dateasc", or "hybridrel" (relevance)."""
        params = {
            "query": gdelt_query(
                text,
                domains=domains,
                languages=languages,
                countries=countries,
            ),
            "mode": "artlist",
            "format": "json",
            "maxrecords": str(max(1, min(int(limit), MAX_RECORDS))),
            "sort": sort,
        }
        if start is not None or end is not None:
            if start is not None:
                params["startdatetime"] = start.strftime("%Y%m%d%H%M%S")
            if end is not None:
                params["enddatetime"] = end.strftime("%Y%m%d%H%M%S")
        elif timespan:
            params["timespan"] = timespan
        reply = self._reply(params)
        return [
            gdelt_article(item)
            for item in reply.get("articles") or []
            if item.get("url")
        ]

    def _reply(self, params: dict[str, str]) -> dict[str, Any]:
        address = f"{self._base}?{urlencode(sorted(params.items()))}"

        def fetch() -> str:
            text = self._client.request(
                "GET",
                self._base,
                params=params,
                expect="text",
                use_cache=False,
            )
            stripped = (text or "").strip()
            if not stripped:
                return "{}"
            if not stripped.startswith("{"):
                # GDELT explains a bad query in plain text, with a 200.
                raise ServiceError(f"GDELT: {stripped[:200]}")
            json.loads(stripped)  # refuse (and don't cache) broken JSON
            return stripped

        if self.cache is None:
            if address not in self._memory:
                self._memory[address] = fetch()
            return json.loads(self._memory[address])
        return json.loads(self._replies.get(address, self.max_age, fetch))


def gdelt_article(item: dict[str, Any]) -> Article:
    """One of GDELT's articles as a shallow Article."""
    return Article(
        url=str(item.get("url") or ""),
        title=str(item.get("title") or "").strip(),
        outlet=str(item.get("domain") or ""),
        published=parse_date(item.get("seendate")),
        language=str(item.get("language") or ""),
        source="gdelt",
        extra={
            key: item[key]
            for key in ("sourcecountry", "socialimage", "url_mobile")
            if item.get(key)
        },
    )
