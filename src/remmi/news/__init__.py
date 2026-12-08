"""News: stories from feeds (RSS, Atom, JSON Feed; Google News searches)
and from GDELT's search, as Articles: shallow (what the feed or GDELT says)
or full (with the story's text, fetched politely and extracted with
trafilatura, from remmi[news]). See docs/NEWS.md."""

from .articles import Article, parse_date, plain_text
from .feeds import KNOWN_FEEDS, Feed, FeedClient, google_news, parse_feed
from .fetch import ArticleFetcher
from .gdelt import GdeltClient, gdelt_query

__all__ = [
    "KNOWN_FEEDS",
    "Article",
    "ArticleFetcher",
    "Feed",
    "FeedClient",
    "GdeltClient",
    "gdelt_query",
    "google_news",
    "parse_date",
    "parse_feed",
    "plain_text",
]
