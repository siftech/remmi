# Space catalogs

Three catalogs of space objects, as DataFrames and as knowledge-source
entities (see [KNOWLEDGE.md](KNOWLEDGE.md)), each kept within its service's
rules:

- **CelesTrak** (`CelesTrakClient`, no account): current orbital elements and
  the satellite catalog.
- **Space-Track** (`SpaceTrackClient`, with an account): the catalog, current
  and historical elements, decay and reentry predictions, and any other class.
- **GCAT** (`GcatSource`, no account): Jonathan McDowell's General Catalog of
  Artificial Space Objects, from its published tables: owners, operators,
  manufacturers, masses, dimensions, missions, and organizations. See
  [GCAT](#gcat-gcatsource) below.

```python
from remmi import ResponseCache
from remmi.space import CelesTrakClient, SpaceTrackClient

cache = ResponseCache()
celestrak = CelesTrakClient(user_agent="my-app/1.0 (you@example.org)", cache=cache)
space_track = SpaceTrackClient(
    identity=settings.spacetrack_identity,  # passed in, as ChatClient's api_key
    password=settings.spacetrack_password,
    user_agent="my-app/1.0 (you@example.org)",
    cache=cache,
)

celestrak.gp([25544])                     # the ISS's current elements
celestrak.gp(group="stations")            # or name=, intdes="1998-067", special="DECAYING"
celestrak.satcat(intdes="1998-067")

space_track.gp([25544])                   # latest elements
space_track.gp(DECAY_DATE=None, EPOCH=">now-30")   # still up, elements this month
space_track.gp_history(25544, "2026-01-01", "2026-02-01")
space_track.satcat([25544, 48274])
space_track.decay([25544]); space_track.tip([25544])
space_track.query("launch_site")          # any class, in Space-Track's predicate syntax

pulled = space_track.pull([25544])        # catalog records as entities
```

## Frames

Replies come as CSV, a third the size of JSON, and become DataFrames:
- **Numbers** become numbers, but only when every value in the column is
  one, so ids like `1998-067A` stay text.
- **Times** (`EPOCH`, `LAUNCH`, `DECAY_DATE`, ...) become UTC timestamps.
- **Columns** keep each catalog's own names. Space-Track's catalog says
  `SATNAME` and `INTLDES` where CelesTrak's says `OBJECT_NAME` and
  `OBJECT_ID`; the entities below read either.

## Entities, named alike everywhere

`pull([25544])` gives each object as an `Entity`, named alike by both
catalogs and by Wikidata's `same_as`, so one object is one node:

- **Objects:** `urn:norad:25544`, by NORAD catalog number. `25544`, `"25544"`
  and `"norad:25544"` all work as ids.
- **Fields as statements:** `urn:remmi:space:name`, `cospar_id`,
  `object_type`, `owner`, `launch_date`, `launch_site`, `decay_date`,
  `period`, `inclination`, `apogee`, `perigee`, and the radar cross section.
- **Typed values:**
  - dates become `Time` (day precision);
  - amounts become `Quantity` in Wikidata's units (minute, degree,
    kilometre, square metre), so they compare with Wikidata's own;
  - the COSPAR id becomes an `ExternalId`;
  - CelesTrak's object types (`PAY`, `R/B`, `DEB`, `UNK`) read as
    Space-Track's (`PAYLOAD`, `ROCKET BODY`, `DEBRIS`, `UNKNOWN`).
- **Owners and launch sites** are `Resource`s (`urn:remmi:space:country:US`,
  `urn:remmi:space:site:TTMTR`). Space-Track names them in stubs, from its
  boxscore and launch-site tables (fetched at most monthly). CelesTrak has no
  such tables, so its stubs carry the codes.

## Each service's rules

**CelesTrak** (its usage policy):
- **Cached until the data changes:** GP data is kept 2 hours (it updates
  every 2 hours) and the catalog 12, with `cache=`. Repeats within an update
  get a 403 from CelesTrak anyway.
- **Never repeat a refusal:** anything but 200 stops the request without a
  retry. Repeating a 403 or 404 changes nothing, and many errors get an
  address blocked.
- **Rest after server errors:** a 500 or 503 also pauses every request to
  CelesTrak for 15 minutes, as it asks. Requests during the pause fail at once
  (`ServiceError` with `retry_after`).
- **Messages are errors:** a reply that's a message, not data (an invalid
  query), raises and isn't cached. "No ... found" is an empty result.
- **One number per request:** CelesTrak takes one catalog number at a time, so
  for many objects a group or launch (`intdes=`) is kinder.

**Space-Track** (its API limits):
- **Under the budget:** fewer than 30 requests a minute and 300 an hour; an
  account going over is suspended. remmi allows 25 and 250. It waits for a
  turn within a minute; a turn further off than `max_wait` (default 2
  minutes) raises `ServiceError` with `retry_after` rather than holding the
  caller for up to an hour.
- **Logins:** one login per client, on first use, and again when the session
  expires. Requests go one at a time on one session.
- **Cached by how often data changes:** latest elements, decay and TIP an
  hour; the catalog a day; owners and sites a month. History for a period
  already over is kept for good, and one reaching today for an hour.
- **The password** is never logged, shown in `repr`, or part of a cache key.
- **100 numbers per query.** `close()` (or `with`) logs out.

Budgets are per process: several processes sharing one account each keep
their own, so give them a share of the budget each, or ask for a shared one.

## GCAT (`GcatSource`)

GCAT isn't an API but a set of tab-separated tables, revised as the catalog
is. `GcatSource` downloads the ones it needs, at most once a day, and
indexes them in memory, so pulls and searches cost no requests after that.

```python
from remmi.space import GcatSource
from remmi.space.gcat import SPACE
from remmi.knowledge import Resource

gcat = GcatSource(user_agent="my-app/1.0 (you@example.org)", cache=cache)
pulled = gcat.pull([25544])                 # or "norad:25544", or "S25544"
iss = pulled.entity("norad:25544")
iss.values(Resource(SPACE + "owner"))       # gcat:org:RSA, gcat:org:NASA
pulled.stub("gcat:org:NASA").label()        # "National Aeronautics and ..."

gcat.search("Zarya")                        # objects by name, best first
gcat.search_orgs("Roscosmos")               # organizations by name or code
gcat.pull(["gcat:org:KHRUN"])               # organizations are entities too
gcat.frame("satcat")                        # a whole table, as a DataFrame
gcat.attribution()                          # the credit GCAT's license asks for
```

**Tables.** `catalogs=("satcat",)` by default: objects in the US catalog,
with their payload details (psatcat). Add `"auxcat"` (orbital objects the US
catalog omits) or `"ftocat"` (objects that failed to reach orbit). The
organizations table is read when an entity names an organization. Any table
is available as records or a frame (`records("orgs")`, `frame("psatcat")`).

**Objects.** Named `urn:norad:N` when they have a US catalog number, so
GCAT's entity for 25544 is CelesTrak's, Space-Track's, and Wikidata's
(`same_as` of P377). Others are `urn:remmi:space:gcat:<JCAT>`
(`gcat:A00123`). Each has:

- **Labels:** its name; the pre-launch and alternative names as aliases.
- **Description:** composed by remmi: kind, launch year, owners ("payload
  launched in 1998, owned by Roscosmos and NASA").
- **Types:** `space:type:payload`, `rocket-stage`, `component`, or `debris`
  (GCAT's type's first letter); `space:object_type` gives it in
  Space-Track's words (PAYLOAD, ROCKET BODY, DEBRIS).
- **Statements**, under the same names CelesTrak's and Space-Track's
  entities use where they mean the same: `cospar_id`, `launch_date`,
  `owner`, `perigee`, `apogee`, `inclination`, `orbit_center`. And GCAT's
  own:
  - `gcat_id`, `norad_number`, `launch_tag`, `gcat_type`;
  - `parent` (the object it separated from) or `departed_from` (a body);
  - `separation_date`, `phase_end_date`, `gcat_status`, `destination`;
  - `state`, `manufacturer` (organizations), `bus`, `motor`;
  - `mass`, `dry_mass`, `total_mass` (kilograms), `length`, `diameter`,
    `span` (metres), `shape`, `orbit_epoch`, `orbit_category`;
  - for payloads: `program`, `mission_class`, `mission_category`,
    `discipline`, `result`, `un_state`, `un_registration`, `last_contact`,
    `end_of_operations`, `end_of_transmissions`, `comment`.
  - A total mass of 0 (GCAT's "attached to another object") is left out.

**Organizations** (`gcat:org:<OrgCode>`: owners, manufacturers, states)
read like `remmi.orgs`' organizations: labels in the host language and
English, roles as `org:type:` kinds (country, launch agency, spacecraft
owner, spacecraft manufacturer, ...), and `org:country` (the host state, a
GCAT organization), `org:parent`, `org:sector` (civil government,
commercial, ...), `org:established`, `org:dissolved`, `org:city`,
`org:coordinates`, and `org:gcat_code`. GCAT's state codes aren't ISO's, so
they aren't `remmi.knowledge.places`' countries.

**Vague dates.** GCAT writes dates at the precision it knows them ("1998 Nov
20 0640:07", "1957 Oct", "21C"); `vague_date` reads them as Times at that
precision. A trailing "?" (uncertain) or "s" (scheduled) becomes the
qualifier `space:date_quality`; "?" alone is an unknown value; "*" (still
current) leaves the statement out. An estimated amount (GCAT's "?" flag)
gets the qualifier `space:value_quality` = "estimate".

**GCAT's terms, and its server:**
- **License:** CC-BY. Credit "Jonathan C. McDowell, General Catalog of
  Artificial Space Objects, https://planet4589.org/space/gcat" wherever the
  data is shown (`attribution()`).
- **Once a day:** each table is fetched at most once per `max_age` (a day),
  kept in the cache for other processes, and in memory for this one. It's one
  person's site: one request at a time, a second apart.
- **Never cache an error:** a reply that isn't a table (an error page) is
  refused and not cached.

