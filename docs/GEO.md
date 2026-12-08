# Places (Nominatim)

OpenStreetMap's geocoder, Nominatim, as a [knowledge source](KNOWLEDGE.md):
place names to places, points to places, and OpenStreetMap objects as
entities: `remmi.geo.NominatimSource`.

**Read the usage policy before using it:**
<https://operations.osmfoundation.org/policies/nominatim/>. The public
server at nominatim.openstreetmap.org is run by volunteers for light,
interactive use. It isn't for bulk or periodic geocoding, and it isn't for
autocomplete. remmi keeps to the policy (below), but how you use it is up to
you.

```python
from remmi.geo import NominatimSource

places = NominatimSource(
    user_agent="my-app/1.0 (you@example.org)",  # required: names your app
    cache=cache,
)
pisa = places.geocode("Pisa, Italy")          # the best match, or None
places.search(city="Pisa", country="Italy")   # structured: more precise
places.reverse(43.7229, 10.3966)              # what's at a point
pulled = places.pull(["osm:relation/42527"])  # OSM objects, by id
places.attribution()                          # "© OpenStreetMap contributors (ODbL)"
```

## The usage policy, and how remmi keeps it

- **At most 1 request a second, for the whole application.** remmi spaces
  every request to the host a second apart, one at a time, across every
  `NominatimSource` in the process. The policy counts all your users and
  processes together, so don't run several geocoding processes at once.
  Asking the public server for anything faster raises a `ValueError`.
- **A custom User-Agent naming your application.** `user_agent` is required,
  and a library's stock one (`python-requests/...`, `curl/...`) is refused.
  `email=` optionally gives Nominatim's operators a way to reach you. It's
  sent with each request, never logged, shown, or part of a cache key.
- **Cache results.** Every reply is kept for `max_age` (90 days by default),
  in the `cache` given or, without one, in memory for the process. remmi
  asks again only after that.
- **No bulk geocoding.** Each `NominatimSource` stops after `max_requests`
  requests (500 by default), raising `RequestCapReached`, so a runaway loop
  can't become a bulk job. Cache hits don't count. For more than a small,
  one-off job, run your own Nominatim (`base=...`, where `min_interval` may
  be lowered) or use a commercial provider.
- **Attribution.** The data is ODbL: show "© OpenStreetMap contributors"
  wherever results appear (`ATTRIBUTION`, `attribution()`).

## Places as entities

Each is named by its OpenStreetMap IRI
(`https://www.openstreetmap.org/relation/42527`, shown
`osm:relation/42527`; `"R42527"` and `"relation/42527"` work too):

- **Labels:** the name, language-neutral (`""`), and each `name:<language>`
  in its language. Official, short, old, and alternative names are aliases.
- **Description:** Nominatim's display name ("Pisa, Toscana, Italia"), in
  `languages` (`accept-language`; English by default).
- **Types:** the OSM tag that classifies it, as its OSM wiki page
  (`https://wiki.openstreetmap.org/wiki/Tag:place=city`), labeled "city".
- **Statements** (`urn:remmi:geo:`, shown `geo:`): `geo:coordinates`,
  `geo:country` and `geo:subdivision` (as `remmi.knowledge.places` names
  them, so they join ROR's and GLEIF's countries), `geo:city`,
  `geo:postcode`, `geo:osm_id`, `geo:place_rank`, `geo:population`,
  `geo:website`, `geo:wikipedia`, and every other extra tag as
  `geo:tag:<key>`.
- **same_as:** its Wikidata item (OSM's `wikidata` tag), and the DBpedia
  resource for its English Wikipedia article. Wikidata gives the other
  direction: `WikidataSource`'s same_as names an item's OSM relation (P402).

A pull looks objects up 50 to a request. Its stubs (countries, states, tags)
need no requests: places are named from what Nominatim's replies said.
