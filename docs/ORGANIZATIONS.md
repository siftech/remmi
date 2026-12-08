# Organization registries

Registries of organizations as [knowledge sources](KNOWLEDGE.md), named so
they agree with one another and with places: `remmi.orgs`.

| Source | What it holds | Account |
|---|---|---|
| `RorSource` | ROR: research organizations (universities, funders, labs, agencies, companies that do research) | optional client id |
| `GleifSource` | GLEIF: legal entities by LEI (companies, funds, branches, government entities), and who owns whom | none |

Fields every registry shares are named once, under `urn:remmi:org:` (shown
`org:`): `org:parent`, `org:country`, `org:website`, and so on, with labels
for naming edges (`PropertyInfo`). Kinds of organization are
`org:type:<kind>`, and legal forms (ISO 20275's ELF codes)
`org:legal-form:<code>`. Places are `remmi.knowledge.places`' names
(`country:IT`, `geonames:3170647/`; see [KNOWLEDGE.md](KNOWLEDGE.md)).

## ROR (`RorSource`)

```python
from remmi.orgs import RorSource, field

ror = RorSource(
    client_id=ror_client_id,   # optional: the larger budget (below)
    user_agent="my-app/1.0 (you@example.org)",
    cache=cache,
)
pulled = ror.pull(["ror:03ad39j10"])        # or "03ad39j10", or the IRI
pisa = pulled.entity("ror:03ad39j10")
pisa.label("en")                  # "University of Pisa"
pisa.value(field("country"))      # Resource("urn:remmi:country:IT")
pisa.values(field("child"))       # ROR IRIs, stubs in pulled

ror.search("University of Pisa", country="IT", types="education")
ror.affiliation("Dept. of Physics, Univ. of Pisa, Largo Pontecorvo 3, Italy")
ror.match("Dept. of Physics, Univ. of Pisa, Largo Pontecorvo 3, Italy")
ror.lookup("Q645663")             # records listing this external id
```

**Records as entities.** Each is named by its ROR IRI
(`https://ror.org/03ad39j10`, shown `ror:03ad39j10`):

- **Labels:** the display name language-neutral (`""`), and each name ROR
  tags with a language under that language. Aliases and acronyms are aliases.
- **Description:** composed by remmi from the types and location ("education,
  funder organization in Pisa, Italy"), since ROR has none; inactive and
  withdrawn records say so.
- **Types:** ROR's kinds (`education`, `funder`, `healthcare`, `company`,
  `archive`, `nonprofit`, `government`, `facility`, `other`) as `org:type:…`.
- **Statements:** `org:acronym`, `org:status`, `org:established` (a year),
  `org:location` (GeoNames places), `org:coordinates`, `org:country`, the
  relationships `org:parent`, `org:child`, `org:related`, `org:predecessor`,
  and `org:successor` (ROR IRIs), external ids (`org:isni`, `org:fundref`,
  `org:wikidata`, `org:grid`, and any type ROR adds later under its own
  name), `org:website`, `org:wikipedia`, `org:domain`, and `org:ror_id`.
  Where ROR names a preferred external id, it has rank preferred and the
  rest normal.
- **same_as:** its Wikidata items, and the DBpedia resource for its English
  Wikipedia article (as `WikidataSource` gives them).

**Neighbors.** A full pull's related organizations get stubs named as the
relationships that reach them name them, without a request each.
`RorSource(neighbor_records=True)` fetches each neighbor's record instead,
for stubs with types and descriptions, at a request per neighbor. Places and
kinds need no requests.

**Search or match?** `search(query)` is ROR's own search, for names (and ids,
in quotes), with filters for `types`, `country`, and `status`, paging until
`limit` (20 a page, a request each). `affiliation(text)` is ROR's affiliation
matching, for strings as they appear in papers. It gives `RorMatch`es with a
score, a matching type, and whether ROR *chose* the match. ROR advises going
by `chosen` rather than score, and a person reviewing matches. `match(text)`
gives just the chosen organization, or None. `lookup(id)` finds records that
list an external id (an ISNI, with or without its spaces; a Crossref Funder
ID; a Wikidata item; a GRID id), not ones that merely mention it.

**ROR's usage policy, followed:**

- **Budget:** with a client id (sent as the `Client-Id` header), at most
  2,000 requests in any 5 minutes; without one, 50, as ROR documents. ROR
  doesn't enforce these yet, but remmi keeps to them, for every `RorSource`
  in the process. The client id is passed in, never read from the
  environment, never logged, and never part of a cache key. (ROR has
  paused new client id registrations for now; check ror.org.)
- **Server advice:** Retry-After and 429s are obeyed, as by every remmi
  client.
- **Caching:** records, searches, and matches are cached for `max_age`
  (30 days by default, since ROR releases data about monthly). Records
  already seen in this process, in a search, say, aren't requested again.
- **Bulk work:** for more than a few thousand records, ROR publishes the
  whole registry as a data dump on Zenodo. That's the polite route.

## GLEIF (`GleifSource`)

```python
from remmi.orgs import GleifSource, field

gleif = GleifSource(user_agent="my-app/1.0 (you@example.org)", cache=cache)
pulled = gleif.pull(["lei:W38RGI023J3WT1HWRP32"])   # or the bare LEI
siemens = pulled.entity("lei:W38RGI023J3WT1HWRP32")
siemens.value(field("direct_parent"))     # an LEI, or unknown (see below)
siemens.values(field("direct_child"))     # LEIs, stubs in pulled
siemens.value(field("legal_form"))        # org:legal-form:SQKS

gleif.search("Siemens", country="DE")     # full text: names, addresses, ids
gleif.search("Siemens AG", legal_name_only=True)
gleif.fuzzy("Siemns Aktiengeselschaft")   # forgiving of misspellings
```

**Records as entities.** Each is named `urn:lei:<LEI>` (shown `lei:<LEI>`):

- **Labels:** the legal name, language-neutral (`""`) and in its language;
  legal names in other languages under theirs. Trading, previous, and
  transliterated names are aliases.
- **Description:** composed by remmi: its kind and where it's registered
  ("legal entity in München, DE"); inactive entities say so.
- **Types:** GLEIF's category as `org:type:legal-entity`, `branch`, `fund`,
  `sole-proprietor`, `government-entity`, or `international-organization`.
- **Statements:** `org:status`, `org:registration_status` (the LEI's:
  issued, lapsed, ...), `org:legal_form` (a legal form, or GLEIF's text
  when there's no ELF code yet), `org:jurisdiction`, `org:country`,
  `org:subdivision`, `org:city`, `org:legal_address`,
  `org:headquarters_address`, `org:registration_authority` and
  `org:registration_number`, `org:established`, `org:previous_name`,
  `org:trading_name`, `org:bic`, `org:mic`, `org:opencorporates_id`,
  `org:successor`, and `org:lei`.
- **Who owns whom** (GLEIF's level 2 data: accounting consolidation, not
  every kind of control): `org:direct_parent`, `org:ultimate_parent`, and
  `org:direct_child`. When an entity declined to report a parent, the
  statement is still there: its value `SomeValue` (a parent exists but isn't
  given, as for natural persons) or `NoValue` (`NO_KNOWN_PERSON`), with
  GLEIF's reason as the qualifier `org:exception_reason`.
- **same_as:** its OpenCorporates company, when GLEIF names one. Wikidata
  gives the other direction: `WikidataSource`'s same_as now names an item's
  LEI (P1278) as `urn:lei:` and its ROR id (P6782) as a ROR IRI.

**What a pull costs.** Records come in batches (100 LEIs a request). With
`relationships=True` (the default), each entity pulled in full costs up to
three more requests: its direct parent, its ultimate parent (or the
exceptions), and the first page of its direct children (`max_children`, at
most 200; `raw["related"]["direct-children-total"]` says how many there are
in all). Parents and children arrive as whole records, so their stubs cost
nothing. Legal forms' names come from GLEIF's ELF list, once each.
`relationships=False` makes a pull one batch.

**Search.** `search(text)` is GLEIF's full-text search (names, addresses,
ids); `legal_name_only=True` matches legal names alone. Filters: `country`
(of the legal address), `status`, and `category`. Found entities have no
parents or children yet; pull them for those (their records are already in
hand). `fuzzy(text)` uses GLEIF's fuzzy completions on legal names, then
fetches the records: two requests.

**GLEIF's terms, followed:**

- **Budget:** GLEIF asks for at most 60 requests a minute; remmi keeps to 50,
  one at a time, for every `GleifSource` in the process.
- **Server advice:** Retry-After and 429s are obeyed.
- **Caching:** entities (with their relationships), stubs, and searches are
  cached for `max_age` (7 days by default; GLEIF's data changes daily).
  Records already seen in this process aren't requested again.
- **Bulk work:** GLEIF publishes the whole index daily as golden copy files.
  That's the route past a few thousand records.
- **License:** the data is CC0, so no attribution is required.
