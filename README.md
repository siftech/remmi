<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/siftech/remmi/main/docs/assets/remmi-logo-dark.png">
    <img alt="remmi" src="https://raw.githubusercontent.com/siftech/remmi/main/docs/assets/remmi-logo-light.png" width="380">
  </picture>
</h1>

<p align="center">
  <a href="https://github.com/siftech/remmi/actions/workflows/check.yml"><img alt="Check" src="https://github.com/siftech/remmi/actions/workflows/check.yml/badge.svg"></a>
  <a href="https://github.com/siftech/remmi/blob/main/pyproject.toml"><img alt="Python" src="https://img.shields.io/python/required-version-toml?tomlFilePath=https%3A%2F%2Fraw.githubusercontent.com%2Fsiftech%2Fremmi%2Fmain%2Fpyproject.toml"></a>
  <a href="https://github.com/siftech/remmi/blob/main/LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/github/license/siftech/remmi"></a>
  <a href="https://github.com/psf/black"><img alt="Code style: black" src="https://img.shields.io/badge/code%20style-black-000000.svg"></a>
  <a href="https://github.com/astral-sh/ruff"><img alt="Ruff" src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json"></a>
</p>

**remmi**: clients for remote services (chat, embeddings, knowledge sources,
catalogs, news), each giving its answers in one shape.

```bash
pip install remmi                  # the clients; the base needs only requests
pip install "remmi[embeddings]"    # NumPy, for embeddings (and mbdr's client: pip install mbdr)
pip install "remmi[rdf]"           # rdflib, for linked data in Turtle, RDF/XML, JSON-LD
pip install "remmi[news]"          # trafilatura, for full news articles
pip install "remmi[frames]"        # pandas, for DataFrames (space catalogs, statements)
pip install "remmi[all]"           # every extra
```

Guides: [clients](https://github.com/siftech/remmi/blob/main/docs/CLIENTS.md) (conventions, the machinery, chat, embeddings),
[MCP](https://github.com/siftech/remmi/blob/main/docs/MCP.md) (tools on Model Context Protocol servers), [the response
cache](https://github.com/siftech/remmi/blob/main/docs/CACHE.md), [knowledge sources](https://github.com/siftech/remmi/blob/main/docs/KNOWLEDGE.md) (Wikidata,
SPARQL endpoints, DBpedia, linked data), [space catalogs](https://github.com/siftech/remmi/blob/main/docs/SPACE.md)
(CelesTrak, Space-Track, GCAT), [organization registries](https://github.com/siftech/remmi/blob/main/docs/ORGANIZATIONS.md)
(ROR, GLEIF), [places](https://github.com/siftech/remmi/blob/main/docs/GEO.md) (Nominatim), and
[news](https://github.com/siftech/remmi/blob/main/docs/NEWS.md) (feeds, GDELT, full articles).

Remote model interface: clients for models and other remote services, built on
one piece of shared machinery. remmi knows models and the wire, not domains:
domain libraries build their own clients on it, and remmi depends on none of
them (and has no UI).

```python
from remmi import ServiceClient

wikidata = ServiceClient(
    "https://query.wikidata.org",
    user_agent="my-app/1.0 (you@example.org)",  # Wikidata asks for one
    min_interval=1.0,  # politeness: at most one request a second
)
rows = wikidata.request("GET", "/sparql", params={"query": query, "format": "json"})
```

`ServiceClient` gives every client:

- **Sessions per thread** (a requests Session isn't guaranteed thread-safe).
- **Retries** on lost connections, timeouts, and refusals worth retrying (408,
  429, and gateway errors), waiting as the server's `Retry-After` says when it
  says (seconds or a date), else 1, 2, 4, ... seconds, never past `max_wait`.
- **Obeying servers:** a wait a server asks for is never cut short (past
  `max_wait`, the request fails with `retry_after`); a refusal pauses every
  request to that host; rate-limit headers are heeded.
- **Politeness** per host, across clients and threads: `user_agent`,
  `min_interval`, `rate_limits` (a budget per window), and `max_concurrent`.
- **Any request:** `request(method, path, json=, params=, data=, headers=,
  expect=)`, with replies as parsed JSON, text, bytes, or the response itself
  (for streams); `post_json` for the common model call.
- **Errors** as `ServiceError`, with the server's own message and `status`.
- **Batching:** `batched(items, size)`, and the `Progress` convention,
  `progress(done, total)` after each batch.

## Clients

- **`remmi.chat`:** `ChatClient`, streaming chat completions from
  OpenAI-compatible endpoints (`stream`, `complete`, and `complete_many` for
  batches across threads), with `ChatResult` and its timing and usage.
- **Tool calls** in `ChatClient` (`tools=`, `ToolCall`, `tool_message`): see
  [docs/CLIENTS.md](https://github.com/siftech/remmi/blob/main/docs/CLIENTS.md).
- **`remmi.parts`:** images, files, and text as message parts, with
  `accepts=` checks and digests for provenance; see
  [docs/CLIENTS.md](https://github.com/siftech/remmi/blob/main/docs/CLIENTS.md).
- **`remmi.cache`:** `ResponseCache`, so the same request isn't sent twice:
  kept in the project, limited by size and age, reporting on itself at first
  use, with `python -m remmi.cache info | prune | clear`. See
  [docs/CACHE.md](https://github.com/siftech/remmi/blob/main/docs/CACHE.md).
- **`remmi.mcp`:** `McpClient`, for tools on Model Context Protocol servers
  (the 2026-07-28 specification, over HTTP): listing and calling tools, calls
  needing input, and tasks. See [docs/MCP.md](https://github.com/siftech/remmi/blob/main/docs/MCP.md).
- **`remmi.embeddings`** (`pip install 'remmi[embeddings]'`): `Embedder`, the
  contract (texts in, vectors and their `EmbeddingInfo` out), and
  `MbdrEmbedder`, for the [mbdr](https://github.com/siftech/mbdr) embedding
  service, which also chunks texts semantically (`MbdrEmbedder.chunk`, in
  `remmi.chunking`). See "Chunking" in
  [docs/CLIENTS.md](https://github.com/siftech/remmi/blob/main/docs/CLIENTS.md).

Domains build their own clients on `ServiceClient`, and add domain
conveniences on top of these (embedding a whole corpus from its own text
store, say).

- **`remmi.knowledge`:** knowledge sources in one shape: typed values,
  entities with ranked statements, qualifiers, and references, and pulls whose
  neighbors resolve within caps. `WikidataSource`, `SparqlSource` for any
  endpoint (with a DBpedia preset), and `LinkedDataSource` for any IRI with RDF
  behind it. See [docs/KNOWLEDGE.md](https://github.com/siftech/remmi/blob/main/docs/KNOWLEDGE.md).
- **`remmi.space`:** `CelesTrakClient` and `SpaceTrackClient`: orbital
  elements and catalogs as DataFrames, and catalog records as entities, each
  kept within its service's rules. `GcatSource`: Jonathan McDowell's GCAT
  (owners, manufacturers, masses, missions, organizations), indexed from its
  published tables. See [docs/SPACE.md](https://github.com/siftech/remmi/blob/main/docs/SPACE.md).
- **`remmi.geo`:** `NominatimSource`: OpenStreetMap's geocoder (search,
  reverse, OSM objects as entities) within its usage policy: one request a
  second, a required User-Agent, cached replies, and a cap on requests. See
  [docs/GEO.md](https://github.com/siftech/remmi/blob/main/docs/GEO.md).
- **`remmi.news`:** `FeedClient`, `GdeltClient`, and `ArticleFetcher`: news
  stories from feeds (RSS, Atom, JSON Feed, Google News searches) and
  GDELT's worldwide search, shallow or in full (text extracted with
  trafilatura, from `remmi[news]`), fetched politely. See
  [docs/NEWS.md](https://github.com/siftech/remmi/blob/main/docs/NEWS.md).
- **`remmi.orgs`:** `RorSource`: the Research Organization Registry as a
  knowledge source, with search, affiliation matching, and lookups by
  external id, within ROR's budget. `GleifSource`: legal entities by LEI,
  with their parents and children, full-text and fuzzy search. See
  [docs/ORGANIZATIONS.md](https://github.com/siftech/remmi/blob/main/docs/ORGANIZATIONS.md).

Planned: knowledge sources as LLM tools, resumable batch runs, and web pages.

## Development

```bash
poetry install --all-extras   # remmi, its extras, and the dev tools
poetry run poe check          # formatting, lint, and tests: what CI runs
```

The pieces of `check`, also available on their own:

| Task | What it does |
|---|---|
| `poe format` | reformat with black, in place |
| `poe format-check` | report what black would change, without changing it |
| `poe lint` | ruff: unused and undefined names, import order, likely bugs, outdated syntax |
| `poe lint-fix` | ruff, fixing what it can (import order, mostly) |
| `poe archive` | pack the last commit as `../<repository>.zip`, to send |
| `poe test` | pytest |

Tools are in Poetry's `dev` group, so apps depending on remmi never install
them. The tests run without a network: services are stand-ins that answer with
scripted replies.

remmi imports only the standard library and what its `pyproject.toml`
declares, so it has no interface and depends on nothing built on it:
`tests/test_boundary.py` fails if it imports anything else.

## Releases

What each release changed is in [CHANGELOG.md](https://github.com/siftech/remmi/blob/main/CHANGELOG.md); add to its
"Unreleased" section with each change, so a release only has to name it.

The version lives in one place, `pyproject.toml`; the package reads it from
its installed metadata (`remmi.__version__`).

```bash
poetry version minor        # 0.2.0 -> 0.3.0 (or patch, major)
# CHANGELOG.md: rename "Unreleased" to "0.3.0 (YYYY-MM-DD)", with a new,
# empty "Unreleased" above it
git commit -am "Release 0.3.0"
poetry run poe release      # format, lint, and tests, then tag v0.3.0
git push --follow-tags     # the branch and its tag: publishes to PyPI
```

Pushing a version tag runs `.github/workflows/publish.yml`: it builds the
wheel and source archive, checks the tag matches the version and the wheel
holds every remmi package and the license files (`tools/check_dist.py`),
and publishes to PyPI through PyPI's trusted publishing, with no token
stored anywhere.

`poe release` and `poe tag` also refuse to run when `CHANGELOG.md` has no
section for the version (`poe require-changelog`). `poe tag` tags the current
commit with the version alone; git refuses a tag
that already exists, so a forgotten version bump fails rather than moving a
tag. Both refuse to run with uncommitted changes (`poe require-clean`), since
the checks read the working files while the tag marks the last commit: a
clean tree makes them describe the same thing.

## Issues and security

Issues are welcome at [github.com/siftech/remmi/issues](https://github.com/siftech/remmi/issues);
pull requests aren't accepted for now ([CONTRIBUTING.md](https://github.com/siftech/remmi/blob/main/CONTRIBUTING.md)).
Report vulnerabilities privately, as [SECURITY.md](https://github.com/siftech/remmi/blob/main/SECURITY.md) says; it
also covers credentials and what the response cache keeps.

## License

remmi is licensed under the [Apache License 2.0](https://github.com/siftech/remmi/blob/main/LICENSE).
Copyright 2026 Smart Information Flow Technologies, LLC.

remmi is a client: the data it fetches stays under each service's own terms
and licenses (Wikidata's, OpenStreetMap's, GCAT's, and so on), which its
guides cite. Using a service through remmi means agreeing to that service's
terms.
