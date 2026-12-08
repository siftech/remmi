# Response cache

A cache of service replies, so the same request isn't sent twice: rerunning a
build during development doesn't score or embed the same texts again.

```python
from remmi import ResponseCache
from remmi.chat import ChatClient
from remmi.embeddings import MbdrEmbedder

cache = ResponseCache()  # <project>/.cache/remmi/responses.sqlite
llm = ChatClient(host, model, cache=cache)
embedder = MbdrEmbedder(url, cache=cache)
```

Caching is **opt-in, per client**: only the caller knows whether a request is
repeatable. A completion at temperature 0 with a fixed seed is; a creative one
isn't, and shouldn't be given a cache.

```python
ResponseCache(
    path=None,  # default: <project>/.cache/remmi/responses.sqlite
    *,
    version="",  # part of every key: change it to retire every older entry
    max_size=2_000_000_000,  # bytes of stored replies; least recently used go first
    max_age_days=30.0,  # entries unused this long are dropped
)
```

## What's cached

- **`ServiceClient(..., cache=cache)`:** plain replies (JSON, text, bytes),
  keyed by the request: method, address, parameters, and body, written
  canonically. Headers and credentials are never part of a key or an entry.
  One request can opt out: `request(..., use_cache=False)`.
- **`ChatClient(..., cache=cache)`:** finished completions, keyed by the model,
  messages, and options, and replayed as a stream's events (thinking, then
  text, then tool calls), with the closing details marked `"cached": True`.
  Callers see no other difference.
- **`MbdrEmbedder.chunk`,** with the same cache: chunks **per text**, keyed
  by its language and the chunker's version too, so rebuilds re-chunk nothing
  unchanged.
- **`MbdrEmbedder(..., cache=cache)`:** vectors **per text**, so texts
  embedded before aren't sent again however they're batched; only the rest
  go to the server, and progress counts cached texts as done.

**Never cached:** failed requests; streams stopped early (`StopStream`, or a
caller closing them) or failing midway, so an incomplete answer is never
replayed; `ServiceClient` streams; and MCP tool calls (`McpClient`), which can
have side effects, whatever the setting.

## Where it lives

In the project, never in a home folder: by default
`<project>/.cache/remmi/responses.sqlite`, where the project is the nearest
folder, from where the program runs, holding `pyproject.toml` or `.git`
(`remmi.cache.project_root()`). Deleting the project deletes its cache. Keep
`.cache/` in the project's `.gitignore`.

It's one SQLite file, safe for several threads and processes at once (batch
runs, background callbacks), with each reply compressed.

## Keeping it in bounds

Caches grow, and go stale without anyone noticing, so this one limits itself
and reports on itself:

- **Age:** entries unused for `max_age_days` (30 by default) are dropped.
- **Size:** past `max_size` (2 GB of stored replies by default), the least
  recently used go first, down to 90% of the limit. Both limits are applied
  as the cache is written (every 500 entries stored), and with `prune()`.
- **The first time a process uses a cache,** it logs one line, a warning when
  the cache is near its size limit:

  ```
  remmi cache /work/app/.cache/remmi/responses.sqlite: 1.4 GB in 52,310 entries,
  least recently used 12 days ago (limits: 2.0 GB, 30 days unused);
  `python -m remmi.cache info` for more, `clear` to empty it
  ```

  It goes through remmi's logger, `remmi`, at INFO.

## When answers change: staleness

A cache can't tell when a server starts answering differently under the same
model name (new weights, a new prompt template). Three defenses:

- **A version label** you control: `ResponseCache(version="2026-11")`. It's part
  of every key, so changing it makes every older entry unreachable at once
  (they then age out). After a model update, bump it.
- **Embeddings check themselves:** whenever texts are sent, the server says
  which model produced the vectors; if that differs from the cached vectors'
  model, they're discarded and every text is embedded afresh, with a warning,
  so vectors from two models are never mixed. (A call answered entirely from
  the cache can't check, which is what the version label is for.)
- **Clearing by model:** entries record which model and address produced
  them, so `cache.clear(model="bge-m3")` removes just those.

## What each entry was for, and whose

Every entry records its **purpose**, as the client writing it says:
`chunking` and `embedding` (the mbdr client), `chat` (the chat client, by
default), and whatever a caller names (a translator might say
`translation`, a summarizer `summaries`). And
its **owner**: `ResponseCache(..., owner="analyst")` records a name on
every entry that cache writes; by default, nobody. Neither is part of a key:
the same request gets the same reply, whoever asks and why, so a shared
cache still shares.

So `clear` can take exactly one kind of work (`--purpose claims`), or one
person's (`--owner`), and `info` shows where the space goes, purpose by
purpose. Files from earlier versions gain the two columns when opened; their
entries read as untagged.

## From a shell

```bash
python -m remmi.cache info                    # size, entries, ages; by purpose, model, owner
python -m remmi.cache prune                   # apply the limits now
python -m remmi.cache clear                   # empty it
python -m remmi.cache clear --model bge-m3    # just one model's entries
python -m remmi.cache clear --purpose translation  # just one purpose's entries
python -m remmi.cache clear --purpose translation --owner analyst   # selections combine
python -m remmi.cache info --path other.sqlite
```

## In code

| | |
|---|---|
| `cache.stats()` | `CacheStats`: file size, stored size, entries, ages, entries per model |
| `cache.prune()` | apply the limits now; how many entries were dropped |
| `cache.clear(model=None, endpoint=None)` | remove those entries (all, by default), and shrink the file |
| `cache.hits`, `cache.misses` | this object's lookups so far |
| `cache.key(...)`, `get`, `get_many`, `put`, `put_many` | for clients of your own |
