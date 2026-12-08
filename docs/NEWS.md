# News

Stories from news feeds and from GDELT's worldwide search, as `Article`
records: **shallow** (what the feed or GDELT says: URL, title, outlet, date,
summary, language) or **full** (with the story's main text, fetched politely
and extracted). `remmi.news`.

```python
from remmi.news import KNOWN_FEEDS, ArticleFetcher, FeedClient, GdeltClient, google_news

agent = "my-app/1.0 (you@example.org)"
feeds = FeedClient(user_agent=agent, cache=cache)
gdelt = GdeltClient(user_agent=agent, cache=cache)
fetcher = ArticleFetcher(user_agent=agent, cache=cache)   # needs remmi[news]

stories = feeds.read_many(
    [
        KNOWN_FEEDS["spacenews"],
        KNOWN_FEEDS["gizmodo"],
        google_news("satellite", site="reuters.com", when="7d"),
    ],
)                                          # shallow, newest first, each once
found = gdelt.search("satellite launch", domains=["reuters.com"], timespan="1w")
full = fetcher.fetch(stories + found)      # full where allowed; else a note
```

Shallow needs nothing beyond remmi. Full text needs `remmi[news]`
(trafilatura).

## Articles

`Article` (frozen): `url`, `title`, `outlet`, `published` (UTC datetime),
`summary` (plain text), `language`, `author`, `source` (`"feed"`,
`"google-news"`, `"gdelt"`, `"web"`), `feed`, `depth` (`"shallow"` or
`"full"`), `text`, `note` (why a story asked for in full stayed shallow),
and `extra` (GDELT's source country, say). `to_dict()` and `from_dict()`
for storage; `domain` and `fetchable` for filtering.

## Feeds (`FeedClient`)

- **Any feed:** RSS 2.0, RSS 1.0, Atom, or JSON Feed, parsed natively (lxml's
  forgiving parser recovers broken feeds when lxml is installed). Summaries
  come as plain text, dates as UTC, in the feed's declared encoding.
- **Known feeds** (`KNOWN_FEEDS`): `spacenews`, `gizmodo`, `bbc-news`,
  `bbc-world`. Any feed URL works, and `Feed(url, name, outlet)` names one.
- **Google News searches** (`google_news(query, site=, when=, language=,
  country=)`) reach outlets without public feeds, such as Reuters and AP.
  Their links are Google's redirects, which only Google can expand, so
  these stories are **shallow only**: remmi doesn't decode the links.
  Titles lose Google's " - Outlet" suffix, and `outlet` names the outlet.
- **Politely:** each feed is asked for at most every `refresh` (15 minutes),
  then with its ETag and Last-Modified, so an unchanged feed costs a 304.
  Requests to one host are a second apart. Feeds are kept in the cache for
  other processes, or in memory without one.
- `read(feed, limit=)` gives one feed's stories, newest first.
  `read_many(feeds)` merges several, each story once, skipping (and
  logging) a feed that fails.

## GDELT (`GdeltClient`)

GDELT's DOC 2.0 API searches the world's online news, in 65 languages,
with English search terms. It gives articles' metadata with the
publishers' own URLs, so its stories can be fetched in full (Reuters' and
AP's included, as far as their pages allow).

- `search(text, domains=, languages=, countries=, timespan="1w" | start=,
  end=, limit=250, sort="datedesc")`. GDELT's own operators pass through in
  `text` ("quoted phrases", OR, -excluded); `gdelt_query` shows the query
  sent.
- `published` is when GDELT saw the story, usually within minutes of
  publication. Article lists cover the last three months.
- **Politely:** one request every five seconds, as GDELT asks, and each
  search cached for 15 minutes. A query GDELT rejects (it answers in plain
  text) raises a `ServiceError` with GDELT's explanation.

## Full articles (`ArticleFetcher`)

`fetch(articles)` returns the articles in order, each full (`text` filled,
and `author`, `outlet`, `published`, `language` filled where the feed left
them empty) or still shallow with a `note`:

| Note | Why |
|---|---|
| Google News links are shallow only | remmi doesn't decode Google's links |
| outlet not in full_domains | `full_domains=` is an allowlist, when given |
| robots.txt disallows it | robots.txt is read once per host and obeyed |
| HTTP 401, 402, 403, 451 | a paywall or bot wall: not pushed |
| HTTP 404, 410 | gone |
| not a web page (...) | a PDF, say |
| page over max_bytes | 5 MB by default |
| no article text found | the extractor found no story |
| HTTP 5xx; will retry on a later run | not cached, so the next run tries again |

- **Which outlets in full:** full text of commercial outlets in a corpus is a
  copyright and terms-of-use question. `full_domains=["spacenews.com", ...]`
  limits full text to outlets you've cleared; everything else stays
  shallow.
- **Politely:** a second between requests to one host, one at a time;
  each page's extraction (not its HTML) cached for 30 days, so a story is
  fetched once.
- **Extraction:** trafilatura (`trafilatura.extract`, JSON with metadata).
  `extract=` takes another extractor: `(html, url) -> {"text", "title",
  "author", "date", "sitename", "language"}` or None.
- `fetch_url(url)` fetches one page that no feed named.
