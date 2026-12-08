"""Articles: news stories as remmi's news clients find them, shallow (what a
feed or GDELT says) or full (with the article's text)."""

from __future__ import annotations

import html
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

DEPTHS = ("shallow", "full")


@dataclass(frozen=True)
class Article:
    """A news story.

    url: the story's address (for Google News items, Google's link, which
    remmi doesn't decode). title, outlet (the publication's name), published
    (UTC), summary (plain text), language (as the source gave it: "en",
    "English"), author. source: where remmi found it ("feed",
    "google-news", "gdelt"), and feed: the feed's URL, if any. depth:
    "shallow" (no text) or "full" (text holds the article's main text).
    note: why an article asked for in full stayed shallow (a paywall, robots
    .txt, a bot wall). extra: whatever else the source said (GDELT's source
    country, say)."""

    url: str
    title: str = ""
    outlet: str = ""
    published: datetime | None = None
    summary: str = ""
    language: str = ""
    author: str = ""
    source: str = "feed"
    feed: str = ""
    depth: str = "shallow"
    text: str = ""
    note: str = ""
    extra: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)

    @property
    def domain(self) -> str:
        """The story's host, without "www." ("spacenews.com")."""
        host = urlsplit(self.url).netloc.lower()
        return host[4:] if host.startswith("www.") else host

    @property
    def fetchable(self) -> bool:
        """Whether remmi may fetch it in full: Google News items are shallow
        only (their links are Google's, and remmi doesn't decode them)."""
        return self.source != "google-news"

    def to_dict(self) -> dict[str, Any]:
        """The article as JSON-ready data (published as ISO 8601 UTC)."""
        data = asdict(self)
        data["published"] = utc_iso(self.published)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Article:
        values = dict(data)
        values["published"] = parse_date(values.get("published"))
        known = set(cls.__dataclass_fields__)
        return cls(**{key: value for key, value in values.items() if key in known})


def parse_date(value: Any) -> datetime | None:
    """A date as feeds and APIs write it, as an aware UTC datetime: RFC 822
    ("Sun, 06 Dec 2026 16:39:00 GMT"), ISO 8601 ("2026-12-06T16:39:00Z"),
    GDELT's compact form ("20261206T163900Z"), or a datetime. None when it
    can't be read."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        moment = value
    else:
        text = str(value).strip()
        moment = None
        compact = re.fullmatch(r"(\d{8})T(\d{6})Z?", text)
        if compact:
            moment = datetime.strptime(
                compact.group(1) + compact.group(2),
                "%Y%m%d%H%M%S",
            )
        if moment is None:
            try:
                moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                moment = None
        if moment is None:
            try:
                moment = parsedate_to_datetime(text)
            except (TypeError, ValueError, IndexError):
                return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def utc_iso(moment: datetime | None) -> str | None:
    """A datetime as ISO 8601 UTC ("2026-12-06T16:39:00Z"); None for None."""
    if moment is None:
        return None
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def plain_text(markup: str | None) -> str:
    """HTML (a feed's summary) as plain text: tags dropped, entities
    decoded, whitespace collapsed."""
    if not markup:
        return ""
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", markup, flags=re.I | re.S)
    text = re.sub(r"<br\s*/?>|</p>", "\n", text, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    lines = (" ".join(line.split()) for line in text.splitlines())
    return "\n".join(line for line in lines if line)
