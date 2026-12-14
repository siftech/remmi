# Knowledge sources

Entities from knowledge sources (Wikidata, SPARQL endpoints, linked data,
[space catalogs](SPACE.md), [organization registries](ORGANIZATIONS.md), [places](GEO.md)), in
one shape, so a graph ingest is written once.

```python
pulled = source.pull(["Q42"], depth="full", languages=["en"])

adams = pulled.entity("Q42")
adams.label()                   # "Douglas Adams"
adams.value("P569")             # Time("+1952-03-11T00:00:00Z", precision="day")
for statement in adams.statements("P69"):   # educated at (best rank)
    school = pulled.stub(statement.value)   # label, description, types
    statement.qualifier("P580")             # start time, typed
    for reference in statement.references:
        pulled.stub(reference.value("P248"))  # the source it cites

pulled.statements_frame()       # one row per statement (pandas)
pulled.qualifiers_frame()       # one row per qualifier, by statement id
```

## Values

Every value is typed, never a string to parse, and frozen and hashable (two
`Resource`s with one IRI are equal, so they can key graph nodes). `str()` is
for display only.

| Type | What | Fields |
|---|---|---|
| `Resource` | another entity (item, property, class) | `iri`; `id` is its short form ("Q42", "dbr:Douglas_Adams") |
| `Time` | a moment | `value` as sent, `precision` ("year": 1952 never becomes 1 January), `calendar`, `timezone`; `year`, `month`, `day`, `date()` |
| `Quantity` | an amount | `amount` (Decimal, exact), `unit` (a Resource, or None), `lower`, `upper` |
| `Coordinate` | a point | `latitude`, `longitude`, `precision`, `globe` |
| `MonolingualText` | text in one language | `text`, `language` |
| `ExternalId` | an identifier elsewhere (ISBN, NORAD number) | `value` |
| `Url`, `CommonsMedia` | an address; a Commons file | `value`; `name` |
| `Literal` | anything else | `text`, `datatype` (kept, so nothing is lost) |
| `str` | plain text | |
| `SomeValue`, `NoValue` | "unknown value"; "no value" (no spouse) | |

Matching on them reads naturally:

```python
for statement in pulled.statements():
    match statement.value:
        case Resource(iri=target):
            graph.add_edge(statement.subject.iri, statement.property.iri, target)
        case Time() as moment:
            graph.set(statement.subject.iri, statement.property.iri, moment)
        case NoValue():
            ...
```

## Entities and statements

An `Entity` (pulled in full) has `labels`, `descriptions`, and `aliases` by
language, `types`, `claims` (every statement, by property, in the source's
order), `sitelinks`, `revision` and `modified` (to tell what changed since a
last load), and `raw` (the source's data as sent).

- `entity.statements(property, ranks="best")`: `"best"` is what the source
  asserts (its preferred statements if any, else its normal ones; never
  deprecated): Wikidata's "truthy" statements, SPARQL's `wdt:` values.
  `"all"` keeps every rank; or name one (`"deprecated"`).
- `entity.values(property)`, `entity.value(property)`: best-rank values.
- Properties are given by `Resource`, IRI, or short id (`"P69"`).

A `Statement` has `subject`, `property`, `value`, `rank`, `qualifiers`
(property-value pairs: `statement.qualifier("P580")`), `references`
(`Reference`s, each property-value pairs: `reference.value("P248")`), and
`id` (the source's, to update rather than reload). Sources without ranks or
qualifiers (most RDF) give rank `"normal"` and none.

A `Stub` (pulled shallow) has `labels`, `descriptions`, and `types`; a
`PropertyInfo` has `labels` and `datatype`.

## Pulls

```python
source.pull(
    ids,                    # short ids, IRIs, or Resources
    depth="full",           # or "shallow": labels, descriptions, types only
    languages=("en",),
    max_per_property=50,    # neighbors resolved through any one property
    max_neighbors=1000,     # neighbors resolved in all
    references=True,        # also resolve the sources references cite
)
```

A full pull resolves its entities' neighbors shallow: statement values first
(preferred, then normal, then deprecated), then qualifier values, then the
sources references cite, then types. Past a cap, a neighbor stays a
`Resource` without a stub: it's listed in `pulled.unresolved` (with counts by
property in `pulled.unresolved_by_property`) and the pull logs how many,
never dropping them silently. Statements are never capped. Resolve the rest
later with `source.pull(pulled.unresolved, depth="shallow")`.

`Pulled` gives `entity(id)`, `stub(value)` (from the full entity, when it was
pulled in full), `property(id)`, `label(value)`, `statements(ranks="all")`,
the frames, and `same_as(entity)`: the same thing in other sources, from
links the pull already holds (never more requests).

## Caching

`cache=` (a `ResponseCache`) holds each entity, stub, and property on its
own, for `max_age` seconds (a week by default): a pull of 50 ids, 45 of them
seen yesterday, fetches 5. Languages are part of each entry's key.

## Wikidata (`WikidataSource`)

```python
from remmi import ResponseCache
from remmi.knowledge import WikidataSource

wikidata = WikidataSource(
    user_agent="my-app/1.0 (you@example.org)",  # required by Wikimedia
    cache=ResponseCache(),
)
pulled = wikidata.pull(["Q42", "Q7186"], languages=["en", "zh"])
found = wikidata.search("Douglas Adams")  # Stubs, best first
rows = wikidata.sparql("SELECT ?item WHERE { ?item wdt:P31 wd:Q5 } LIMIT 10")
```

- **Ids:** `"Q42"`, `"wd:Q42"`, `"P31"`, lexemes (`"L7"`, `"L7-F1"`), or IRIs.
- **Entities** come from the entity API (`wbgetentities`), 50 per request,
  limited to the languages asked: labels, descriptions, aliases, every
  statement at every rank with qualifiers and references, sitelinks, and the
  revision. `entity.raw` is the API's JSON, which is also what's cached.
- **Stubs** take two requests per batch: labels and descriptions from the
  entity API, and types (best-rank P31 and P279) from one query-service query
  per 200 ids, since the API can't return only some properties' statements.
  `WikidataSource(stub_types=False)` leaves the types out, so a pull asks the
  entity API alone: for a reader that shows an entity's neighbors by their
  labels. Its stubs are cached apart from typed ones.
- **Properties** come with their labels and datatypes.
- **`search(text, language="en", type="item", limit=10, types=False)`:**
  Wikidata's own search (`wbsearchentities`), one request: the entities
  whose labels or aliases match, best first, as Stubs with their label and
  description, to tell them apart and pull the one meant. `type="property"`
  finds properties ("date of birth" is P569). `types=True` adds each item's
  types from one query-service request. Replies are kept in the cache for a
  day (`max_age=`), keyed by what's asked and never by the User-Agent, so a
  recorded search replays for anyone.
- **Never fetched:** the Gregorian and Julian calendars and the Earth (as a
  coordinate's globe).
- **`same_as`:** the English Wikipedia article's DBpedia resource; exact
  matches (P2888) and equivalent classes and properties (P1709, P1628); and
  for satellites, the NORAD number (P377) as a space object
  (`urn:norad:25544`, as `remmi.space`'s catalogs name objects).
- **`sparql(query)`:** rows from the query service, each `{variable: typed
  value}`. RDF terms are typed as everywhere else: `xsd:integer` and the
  like become `Quantity`, `xsd:date` and the like `Time` with its precision,
  language-tagged strings `MonolingualText`, WKT points `Coordinate`, and
  anything else `Literal` with its datatype.

Wikimedia's etiquette is followed:
- a descriptive User-Agent is required, and a source without one refuses to start;
- API requests go one at a time, with `maxlag=5`, and a lag reply pauses every
  request to the API for as long as it asks;
- the query service gets at most five queries at once.

## Any SPARQL endpoint (`SparqlSource`), and DBpedia

```python
from remmi.knowledge import SKOS, SparqlSource

dbpedia = SparqlSource.dbpedia(user_agent="my-app/1.0 (you@example.org)", cache=cache)
pulled = dbpedia.pull(["Douglas_Adams"])  # or "Douglas Adams", "dbr:Douglas_Adams", an IRI

getty = SparqlSource(
    "https://vocab.getty.edu/sparql",
    profile=SKOS,
    user_agent="my-app/1.0 (you@example.org)",
    name="getty",
)
```

- **An entity in full** is every triple with it as subject, keeping literals
  without a language or in a language asked. Each triple becomes a
  `Statement` of rank `"normal"`, without qualifiers or references, since
  RDF has neither. Triples pointing at the entity (inverse links) aren't
  included.
- **Profiles** say which predicates mean what, read in order:

  | Profile | Label | Description | Aliases | sameAs |
  |---|---|---|---|---|
  | `RDFS_PROFILE` (the default) | `rdfs:label` | `rdfs:comment` | | `owl:sameAs` |
  | `SKOS` | `skos:prefLabel` | `skos:definition` | `skos:altLabel` | `skos:exactMatch` |
  | `SCHEMA_ORG` | `schema:name` | `schema:description` | `schema:alternateName` | `schema:sameAs` |
  | `DBPEDIA` | `rdfs:label` | `rdfs:comment` | | `owl:sameAs` |

  In every profile, `rdf:type` gives types. `Profile(...)` makes your own.
  `DBPEDIA` also maps bare names to `dbr:` with spaces as underscores, and
  never fetches `owl:Thing`.
- **Stubs and properties** take one query per batch, for the profile's
  predicates alone.
- **Row caps:** endpoints cap rows per query (DBpedia's is 10,000, so
  `max_rows=10_000`). A batch reaching the cap is split and asked again, and
  one entity reaching it alone is read in pages, so nothing is cut off silently.
- **Safe queries:** IRIs are percent-encoded where SPARQL can't hold them,
  and language tags keep only letters, digits and hyphens, so a name can't
  change a query.
- **Unknowns are cached:** resources an endpoint doesn't know are cached as
  unknown (until `max_age`), so they aren't asked for on every pull. Every
  source does this.
- **Politeness:** at most two queries at once by default (`max_concurrent`),
  and `min_interval` for endpoints that ask for more spacing. `method="GET"`
  is for endpoints that don't take POST.

## Linked data (`LinkedDataSource`)

Any IRI with RDF behind it, dereferenced:

```python
from remmi.knowledge import LinkedDataSource

linked = LinkedDataSource(user_agent="my-app/1.0 (you@example.org)", cache=cache)
pulled = linked.pull(["http://id.loc.gov/authorities/names/n80076765"])
```

- **N-Triples first:** each IRI is asked for N-Triples by content
  negotiation, following redirects such as 303 See Other. N-Triples is
  parsed natively, a line at a time, without building a graph
  (`parse_ntriples`).
- **Other formats:** only a server that can't send N-Triples (Turtle,
  RDF/XML, JSON-LD) needs rdflib (`pip install 'remmi[rdf]'`), and only for
  that one document. Without rdflib, such a document raises a `ServiceError`
  saying so.
- **An entity** is its document's triples with it as subject, matching
  `http` and `https` alike, read through a profile. The default,
  `LINKED_DATA`, reads SKOS, schema.org, FOAF, RDFS and Dublin Core's label
  and description predicates.
- **Crawling politely:**
  - robots.txt is read once per host and obeyed: a disallowed IRI is left
    unresolved, never fetched;
  - at most one request a second to any host, and two at once;
  - documents over `max_bytes` (20 MB) are skipped;
  - 404s, 410s and documents that aren't RDF leave a resource unresolved
    rather than failing the pull.
- **Smaller caps:** each neighbor is a request of its own, to whichever host
  it names, so a full pull resolves fewer by default
  (`max_per_property=20`, `max_neighbors=100`). A hash vocabulary's document
  (`vocab#term`) is fetched once for all its terms.
- **Caching:** documents and entities are cached for `max_age`.

## Places, as every source names them

Sources that know where things are name places one way, in
`remmi.knowledge.places`, so ROR's Italy and GLEIF's Italy are one node:

- `urn:remmi:country:IT` (`country:IT`): a country, by ISO 3166-1 alpha-2
  code (`country("it")`);
- `urn:remmi:subdivision:US-CA` (`subdivision:US-CA`): a state or province,
  by ISO 3166-2 code;
- `https://sws.geonames.org/3170647/` (`geonames:3170647/`): a GeoNames
  place, by id.

A source that names a place (ROR's records name their cities and countries)
teaches `places` the name, so any source's stub for it carries the name, and
its code until one has. Names are shared by the whole process, and the
first source to name a place wins; `places.forget_names()` clears them, as
remmi's tests do before each test. The space catalogs' owners are SPADOC codes, not
ISO's, so they keep their own `urn:remmi:space:country:` names.

## Writing a source

A source subclasses `KnowledgeSource` and implements `resource(id)`,
`fetch_entities`, `fetch_stubs`, and `fetch_properties` (each given only what
the cache doesn't hold), and optionally `same_as_of(entity)`, `never_fetch`
(resources never worth a stub), and `entity_to_cache` / `entity_from_cache`
(to cache entities, as the source's own raw data). Requests go through a
`ServiceClient`, so they obey servers (see [CLIENTS.md](CLIENTS.md)).
