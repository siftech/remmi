# Changelog

Notable changes to remmi, newest first: what changed, and what callers must
do about it. The layout follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
with entries under Added, Changed, Fixed, and Removed. Versions follow
[Semantic Versioning](https://semver.org/); below 1.0, a minor version may
break things, so such entries start with **Breaking:** and say what to change.

## Unreleased

## 0.23.0 (2026-12-20)

### Added

- remmi's clients can be copied into another process (pickled: a
  background job, a worker a server spawns), each copy starting with its
  own sessions, locks, and connections: `ResponseCache`, `ServiceClient`,
  `ChatClient`, `McpClient`, `RobotsRules`, and `SpaceTrackClient` (whose
  copy logs in again). Settings, addresses, keys, and the cache's file come
  along; a cache's copy reopens the same file. `remmi.processes.PerProcess`
  is the pattern, for clients of your own: name the attributes that are the
  process's own in `_per_process`, and make them in `_start_process`.

## 0.22.0 (2026-12-14)

### Added

- `WikidataSource(stub_types=False)`: stubs without their types, so a pull
  asks the entity API alone and never the query service. For a reader that
  shows an entity's neighbors by their labels. Its stubs are cached apart
  from typed ones, so neither is taken for the other.

## 0.21.0 (2026-12-14)

Wikidata can be searched.

### Added

- `WikidataSource.search(text, language=, type=, limit=, types=, max_age=)`:
  Wikidata's own search (`wbsearchentities`), as Stubs best first, each with
  its label and description (in the language asked, or Wikidata's fallback
  for it). `type="property"` finds properties; `types=True` adds items'
  types from one query-service request. Up to 50 results, one request, with
  `maxlag` as for every API request. Replies are kept in the cache for a day,
  keyed by what's asked, never by the User-Agent.

## 0.20.1 (2026-12-08)

The first release after remmi reached PyPI. No change to remmi's code.

### Added

- The README's PyPI badge, with the latest version.

### Changed

- The README's Python badge reads the supported versions from PyPI (the
  classifiers), in place of `pyproject.toml` on GitHub.

## 0.20.0 (2026-12-07)

remmi needs nothing of mbdr's installed.

### Changed

- `MbdrEmbedder.embed` speaks mbdr's `/embed` protocol itself, as `chunk`
  already spoke `/chunk`: the framed binary stream read straight into one
  matrix as each batch arrives, more than `request_rows` texts as several
  requests into the same matrix, and the stream's errors (a server error
  mid-stream, a stream cut short, fewer rows than declared) as `ServiceError`.
  Requests now go through `ServiceClient`, so they get its retries and
  pacing, like every remmi client's. `pip install mbdr` is no longer needed.
- The boundary test allows no exceptions: remmi imports only what it
  declares.

### Removed

- **Breaking:** `BedderEmbedder`, `MbdrEmbedder`'s old name, without the
  deprecation period 0.19.0 announced (nothing outside SIFT used it): use
  `MbdrEmbedder`. With it go the fallback to the old `bedder.client`, and
  remmi's use of mbdr's client altogether (see above).

## 0.19.1 (2026-12-07)

remmi names none of the libraries built on it. No change to remmi's code.

### Changed

- `tests/test_boundary.py` checks that remmi imports only the standard
  library and what `pyproject.toml` declares (an allowlist), rather than
  naming the libraries it must not import.
- The README's development notes and the changelog's history describe
  those libraries generically.

## 0.19.0 (2026-12-07)

Ready for public release on GitHub (`siftech/remmi`) and PyPI, under the
Apache License 2.0.

### Added

- `LICENSE` (Apache-2.0) and `NOTICE`, in the wheel too, with the license in
  the package metadata (PEP 639), authors, keywords, classifiers, and project
  URLs.
- `SECURITY.md` (private vulnerability reporting, and how remmi handles
  credentials and what its cache keeps), `CONTRIBUTING.md` (issues welcome;
  no pull requests for now), and an issue-template link to private reporting.
- GitHub workflows: `check.yml` runs `poe check` on Python 3.11 to 3.13 and
  builds the wheel, checks it, and installs it without extras;
  `publish.yml` publishes to PyPI through trusted publishing when a `v*` tag
  is pushed. `tools/check_dist.py` checks the wheel holds every package and
  the license files. The actions are versions that run on Node.js 24 (as
  mbdr's), and Dependabot proposes their updates monthly.
- `remmi[frames]` (pandas), for DataFrames: the space catalogs' frames and a
  pull's `statements_frame`. pandas was never declared outside the dev group;
  the errors without it now name the extra. `remmi[all]` installs every
  extra.
- The README's badges (checks, Python versions, license, code style), an
  installation section, and its license and security sections.

### Changed

- **`MbdrEmbedder`** is `BedderEmbedder`'s new name: the bedder embedding
  service is now mbdr (https://github.com/siftech/mbdr, `pip install mbdr`),
  and `MbdrEmbedder` imports `mbdr.client`, falling back to the old
  `bedder.client` where only that is installed. `BedderEmbedder` still
  works, with a `DeprecationWarning`, until remmi 0.21: change the name in
  your code. Cached vectors and chunks stay valid (no key names the service).
- The README links the repository's files (its header images, the guides,
  the changelog) by full GitHub URL, so they work on PyPI too.
- The examples' user agents are placeholders (`"my-app/1.0
  (you@example.org)"`), with a note on giving your own: requests are sent
  under the name you give.
- The docs describe domain libraries in general rather than by name.

## 0.18.2 (2026-12-07)

### Added

- `remmi.knowledge.places.forget_names()`, forgetting every place name
  learned, as `remmi.client.forget_hosts()` forgets hosts: for tests.

### Fixed

- The tests no longer depend on their order: place names, shared by the
  whole process with the first to name a place winning, are forgotten before
  and after each test, so Nominatim's tests (naming Italy "Italia") no longer
  rename ROR's Italy when they run first.
- The frames tests no longer depend on pandas happening to be installed:
  pandas is in the dev group. Run `poetry lock` and `poetry install` after
  applying this release.

## 0.18.1 (2026-12-07)

A logo. No change to remmi's code.

### Added

- The logo, "Chorus": three talkers in SIFT purple, teal, and light purple,
  the services remmi speaks to, whose dotted lines curve into one common
  stream; the stream rises over the word and lands as the dot of its i.
  The word is Montserrat SemiBold, as in the logos of SIFT and its other
  projects. In `docs/assets/`: light, dark, and one-color SVGs (the letters
  outlined, so no font is needed), the README's PNG renders, a square mark
  for avatars and favicons, and a 1280×640 social preview card for when
  remmi is on GitHub. `docs/assets/README.md` describes each.
- The README opens with the logo, switching between light and dark with
  the reader's theme where the host supports it.
- Tests that every image the README's header links is in the repository,
  and that the logo's SVGs use no font.

## 0.18.0 (2026-12-06)

### Added

- `remmi.news`: news stories as `Article` records, shallow (what a feed or
  GDELT says) or full (with the story's text). See docs/NEWS.md.
  - `FeedClient`: RSS 2.0, RSS 1.0, Atom, and JSON Feed, parsed natively;
    each feed asked for at most every 15 minutes, then conditionally (ETag,
    Last-Modified); `read_many` merges and dedupes. `KNOWN_FEEDS` starts
    with SpaceNews, Gizmodo, and BBC News.
  - `google_news(query, site=, when=)`: Google News search feeds, for
    outlets without public feeds (Reuters, AP). Shallow only: their links
    are Google's, and remmi doesn't decode them.
  - `GdeltClient`: GDELT's DOC 2.0 article search (65 languages, publishers'
    own URLs), one request every five seconds, cached 15 minutes.
  - `ArticleFetcher`: articles in full, extracted with trafilatura. It obeys
    robots.txt, leaves a second between requests to one host, and caches
    extractions for 30 days. `full_domains=` is an allowlist of outlets
    cleared for full text. Stories that stay shallow say why (`note`).
- The `news` extra: trafilatura, for full articles. **Run `poetry lock`.**
- `remmi.robots.RobotsRules`: robots.txt, read once per host, shared by
  linked data and news.

## 0.17.0 (2026-12-06)

### Added

- `remmi.geo.NominatimSource`: OpenStreetMap's Nominatim geocoder as a
  knowledge source: `search` (free-form or structured), `geocode`,
  `reverse`, and pulls of OSM objects (50 to a request). Places become
  entities named by their OSM IRIs, with:
  - names by language;
  - OSM's tag as their type;
  - coordinates;
  - countries and states as `remmi.knowledge.places` names them;
  - city, postcode, population, website, and extra tags;
  - same_as to Wikidata and DBpedia.
  It keeps to the usage policy
  (https://operations.osmfoundation.org/policies/nominatim/):
  - one request a second, one at a time;
  - a required, non-stock User-Agent;
  - replies cached for 90 days (in memory without a cache);
  - at most `max_requests` (500) requests per source, then
    `RequestCapReached`;
  - `attribution()` ("© OpenStreetMap contributors"). See docs/GEO.md.
- `WikidataSource.same_as_of`: an item's OSM relation (P402) as its
  OpenStreetMap IRI.

## 0.16.0 (2026-12-06)

### Added

- `remmi.space.GcatSource`: Jonathan McDowell's General Catalog of
  Artificial Space Objects as a knowledge source, from its published tables.
  Each table is downloaded at most once a day, cached, and indexed in memory,
  so pulls and searches cost no requests after that.
  - Objects are `urn:norad:N` (joining CelesTrak, Space-Track, and Wikidata)
    or `gcat:<JCAT>`, with owners, state, and manufacturer as organizations;
    masses and dimensions with units; orbits, dates, and payload details.
  - Organizations (`gcat:org:<code>`) are entities in `remmi.orgs`' terms.
  - `search` (names, ranked), `search_orgs`, `records` and `frame` for any
    table, and `attribution()` (GCAT is CC-BY).
- `remmi.space.vague_date`: GCAT's vague dates as Times at their precision,
  with uncertain and scheduled dates marked.
- `remmi.orgs.common`: the fields `org:sector`, `org:dissolved`,
  `org:gcat_code`, and `org:gcat_unified_code`.

## 0.15.0 (2026-12-06)

### Added

- `remmi.orgs.GleifSource`: GLEIF's LEI records as a knowledge source.
  Entities are named `urn:lei:<LEI>`. Each has:
  - legal and other names;
  - GLEIF's category as its type;
  - status and legal form (ISO 20275, `org:legal-form:<code>`, named from
    GLEIF's ELF list);
  - jurisdiction, country, state, city, and addresses;
  - registration authority and number, BICs, and successors.
  Direct and ultimate parents and direct children are statements too.
  Declined parents are unknown or no value, with GLEIF's reason as a
  qualifier. Also `search` (full text or legal names, with country, status,
  and category filters) and `fuzzy` (misspelled names). Records come 100 to
  a request, within 50 requests a minute (GLEIF asks for 60 at most), and
  are cached for 7 days. See docs/ORGANIZATIONS.md.
- `WikidataSource.same_as_of`: an item's LEI (P1278) as `urn:lei:<LEI>` and
  its ROR id (P6782) as its ROR IRI, so Wikidata, GLEIF, and ROR entities
  join.
- `remmi.orgs.common`: GLEIF's fields, legal forms (`legal_form(code)`),
  and kinds of more than one word (`org_type("sole proprietor")`).

## 0.14.0 (2026-12-06)

### Added

- `remmi.orgs.RorSource`: ROR, the Research Organization Registry, as a
  knowledge source. Records become entities with:
  - labels by language, and aliases and acronyms;
  - ROR's types, and a description composed from types and location;
  - locations, coordinates, and countries;
  - relationships (parent, child, related, predecessor, successor);
  - external ids (the preferred one ranked preferred), websites, and domains;
  - same_as for their Wikidata items and DBpedia resources.
  Also `search` (with type, country, and status filters), `affiliation`
  (ROR's scored matches for messy affiliation strings), `match` (the chosen
  one), and `lookup` (by external id). ROR's budget is kept: 2,000 requests
  in 5 minutes with a client id, 50 without. Records, searches, and matches
  are cached for 30 days. See docs/ORGANIZATIONS.md.
- `remmi.orgs.common`: field names that organization registries share
  (`org:parent`, `org:country`, ...), with labels.
- `remmi.knowledge.places`: one way to name places across sources:
  countries (ISO 3166-1), states and provinces (ISO 3166-2), and GeoNames
  places, with the names sources give them shared for stubs.
- `remmi.cache.TimedReplies`: replies retired by age as well as disuse
  (moved from `remmi.space.common`, which still exports it), with a key
  kind and purpose of its own per service.

## 0.13.0 (2026-12-05)

### Added

- `remmi.knowledge.LinkedDataSource`: any IRI with RDF behind it,
  dereferenced as a knowledge source. N-Triples is asked for first and parsed
  natively, without building a graph (`parse_ntriples`). Only servers that
  can't send it need rdflib (the new `remmi[rdf]` extra), for that one
  document. It crawls politely:
  - robots.txt is obeyed;
  - at most one request a second to any host, and two at once;
  - oversized documents are skipped;
  - 404s and documents that aren't RDF leave a resource unresolved;
  - caps are smaller by default, since each neighbor is a request;
  - a hash vocabulary is read once for all its terms.
  See docs/KNOWLEDGE.md.
- `LINKED_DATA`, a profile reading SKOS, schema.org, FOAF, RDFS, and Dublin
  Core.
- The `rdf` extra (rdflib), needed only for linked data that isn't in
  N-Triples. Run `poetry lock` after updating.

### Changed

- Profiles and reading entities from triples moved to
  `remmi.knowledge.triples`, shared by SPARQL endpoints and linked data. They
  can still be imported from `remmi.knowledge` and `remmi.knowledge.sparql`.

## 0.12.0 (2026-12-05)

### Added

- `remmi.space`: `CelesTrakClient` (no account) and `SpaceTrackClient` (an
  account, passed in like `ChatClient`'s key). Orbital elements, catalogs,
  decay and reentry predictions, and any Space-Track class, as DataFrames from
  CSV. Catalog records also come as knowledge-source entities (`pull`), named
  `urn:norad:N` by both and by Wikidata, with typed values in Wikidata's units.
  Each keeps its service's rules:
  - CelesTrak: replies kept until its data updates; refusals never repeated;
    15 minutes' rest after server errors.
  - Space-Track: 25 requests a minute and 250 an hour; one login, renewed when
    the session expires; replies kept as long as their data stays current.
  See docs/SPACE.md.

### Changed

- **Breaking:** `WikidataSource.same_as` names a satellite by its NORAD number
  as `urn:norad:N` (was `https://www.space-track.org/object/N`), the name
  `remmi.space`'s catalogs give it. The `norad:` prefix shows it; `space:` shows
  remmi's catalog fields.

### Fixed

- A pull's `label` and `stub`, and the statements and qualifiers frames, no
  longer fail on plain-text values a source can't read as ids (Wikidata's
  string values, say): those are values, without labels.

## 0.11.0 (2026-12-05)

### Added

- `remmi.knowledge.SparqlSource`: any SPARQL endpoint as a knowledge source,
  with a `Profile` saying which predicates mean label, description, aliases,
  type, and sameAs (`RDFS_PROFILE`, `SKOS`, `SCHEMA_ORG`, `DBPEDIA`), and
  `SparqlSource.dbpedia(...)`. An entity in full is its triples as statements;
  batches reaching the endpoint's row cap are split, and a single entity
  reaching it is read in pages. IRIs and language tags are made safe for
  queries. See docs/KNOWLEDGE.md.

### Changed

- Every knowledge source caches resources it doesn't know as unknown (until
  `max_age`), so a pull doesn't ask for them again each time.

## 0.10.0 (2026-12-05)

### Added

- `remmi.knowledge.WikidataSource`: Wikidata as a knowledge source
  (docs/KNOWLEDGE.md). Full pulls from the entity API (every statement at
  every rank, qualifiers, references, sitelinks, revision), stubs with types
  from the query service, properties with datatypes, `same_as` (DBpedia
  through the English Wikipedia article, exact matches, NORAD numbers as
  Space-Track objects), and `sparql(query)` with typed rows. Follows
  Wikimedia's etiquette: a User-Agent is required, API requests go one at a
  time with `maxlag`, and lag replies pause the API as they ask.
- `remmi.knowledge.rdf`: SPARQL JSON terms as typed values (`term_value`,
  `bindings`), for every RDF source.
- `ServiceClient.pause(seconds)`: pause a host for servers that ask in a
  reply's body rather than its status.

## 0.9.0 (2026-12-05)

### Added

- `remmi.knowledge`: the shared model for knowledge sources (Wikidata,
  SPARQL endpoints, linked data, space catalogs), so a graph ingest is written
  once (docs/KNOWLEDGE.md).
  - Typed, frozen, hashable values: `Resource` (by IRI, with a short id),
    `Time` (with its precision and calendar: a year-only date is never 1
    January), `Quantity` (Decimal amount, unit, bounds), `Coordinate`,
    `MonolingualText`, `ExternalId`, `Url`, `CommonsMedia`, `Literal` (any
    other datatype, kept), and the `SomeValue` and `NoValue` markers.
  - `Entity`, `Statement` (rank, qualifiers, references, id), `Reference`,
    `Stub`, `PropertyInfo`, and `best_rank` (what a source asserts).
  - `KnowledgeSource.pull(ids, depth="full"|"shallow", languages=,
    max_per_property=, max_neighbors=, references=)`: a full pull resolves its
    entities' neighbors shallow, in priority order within the caps, listing
    and logging any left unresolved. `Pulled` gives entities, stubs,
    properties, labels, `same_as`, and statements and qualifiers frames
    (pandas, when installed).
  - Each entity, stub, and property cached on its own (`cache=`,
    `max_age=`), so a batch fetches only what's new or stale.

## 0.8.0 (2026-12-04)

### Changed

- **Breaking:** a `Retry-After` longer than `max_wait` is obeyed rather than
  cut short: the request fails at once with `ServiceError` (its new
  `retry_after` says how long the server asked for) instead of retrying after
  `max_wait`. Catch it and retry later, or raise `max_wait`.
- **Breaking:** `min_interval` is per host, shared by every client and thread
  in the process (it was per client), so two clients of one service can't
  double its rate. Clients of one host share the strictest setting.
- A refusal (408, 429, gateway errors) pauses every request to that host, from
  every client and thread, for as long as the server asked (else the
  backoff), not just the request refused.
- remmi's own backoff (1, 2, 4, ... seconds) has jitter, up to half again, so
  threads refused together don't retry in step.

### Added

- `ServiceClient(rate_limits={window seconds: most requests})`: a request
  budget per host (`{60: 25, 3600: 250}`), for services that set one. A turn
  further off than `max_wait` fails with `retry_after` rather than waiting.
- `ServiceClient(max_concurrent=n)`: at most n requests out at once per host.
- `RateLimit-*` and `X-RateLimit-*` headers reporting nothing left pause the
  host until their reset (seconds, or an epoch moment).
- `ServiceError.retry_after`: the seconds a server asked to wait, when the
  client wouldn't wait that long.
- `remmi.client.forget_hosts()`: clears the shared host state (for tests).

## 0.7.1 (2026-11-08)

### Fixed

- Embedding's log messages carry thousands separators, and the per-request
  "embedded … with …" line is a debug message, leaving one line per call
  (with how many came from the cache).

## 0.7.0 (2026-11-08)

### Added

- Cache entries record their **purpose** (what the request was for) and
  **owner** (who wrote it): `ResponseCache(..., owner=)`, `put(...,
  purpose=)`, `clear(purpose=, owner=)` alongside model and endpoint, and
  breakdowns by purpose (count and size) and owner in `stats()` and
  `python -m remmi.cache info`; `clear --purpose`, `--owner`. Neither is part
  of a key. Files from earlier versions gain the columns when opened.
- Clients label their entries: the bedder client `chunking` and `embedding`;
  the chat client `chat` by default, or the `purpose=` given to `complete`,
  `stream`, or `complete_many` (recorded, never sent); `ServiceClient(...,
  purpose=)`, overridable per request.

## 0.6.1 (2026-11-08)

### Added

- Chunking logs its plan before sending (at INFO, on the "remmi" logger): how
  many texts the cache answered, how many it sends in how many requests, and
  the limits shaping the requests.

## 0.6.0 (2026-11-08)

### Added

- `BedderEmbedder.chunk` (`remmi.chunking`): semantic chunking through bedder's
  `/chunk` (chunker 1.4.0 and later), returning spans (`ChunkedText`, `Chunk`)
  and what made them (`ChunkingInfo`), with sentence spans and chunk vectors
  on request. Cached per text, keyed by the text, its language, the options,
  and the chunker's version, model, and compute precision (from bedder's
  `/info`); batches split to bedder's published limits; over-long texts
  refused before sending. See "Chunking" in `docs/CLIENTS.md`.

## 0.5.2 (2026-11-08)

### Added

- `poe archive` packs the last commit as `../<repository>.zip` (named for the
  repository's folder), warning about uncommitted changes, which it leaves out.

## 0.5.1 (2026-11-08)

### Added

- `poe release` and `poe tag` refuse to run unless `CHANGELOG.md` has a
  section for the version being released (`poe require-changelog`), so a
  release can't go out without its notes.

## 0.5.0

### Added

- `ResponseCache` (`remmi.cache`): a cache of service replies, so the same
  request isn't sent twice. Opt-in per client: `ServiceClient(cache=...)`
  (plain replies; `use_cache=False` per request), `ChatClient(cache=...)`
  (finished completions, replayed as events), and `BedderEmbedder(cache=...)`
  (vectors per text, so only new texts are sent; if the server's model
  changed, everything is embedded afresh). One SQLite file in the project
  (`<project>/.cache/remmi/responses.sqlite`), never in a home folder; limited
  by size and age; logging its size and ages at first use in each process;
  retired wholesale by changing its `version`; and inspected or cleared with
  `python -m remmi.cache info | prune | clear`. Failures, streams stopped
  early, and MCP tool calls are never cached. See `docs/CACHE.md`.

## 0.4.0

### Added

- A thinking model's reasoning comes apart from its text. `stream()` yields
  `("thinking", piece)` events, from a server's `reasoning_content`,
  `reasoning`, or `thinking` field, or split out of inline `<think>` or
  `<thinking>` tags (even a tag cut between two pieces); `complete()` collects
  them in `ChatResult.thinking`, never in `text`. Callers that read
  `str(result)` see only the answer, as before; to show or keep the
  reasoning, read `result.thinking`. Callers iterating `stream()` should
  ignore event kinds they don't handle.
- `complete(on_event=...)`: `on_event(kind, value)` sees every event as it
  arrives (`"text"`, `"thinking"`, `"tool_call"`), unthrottled, for callers
  that show a model's work live. `on_text` is unchanged.
- `StopStream`: an `on_event` callback raises it to end a completion early
  (say, when the model starts repeating itself). The stream is closed at
  once; the result holds everything that arrived, its `finish_reason` is
  `"stopped"`, and it isn't `truncated`.
