"""Nominatim, OpenStreetMap's geocoder: place names to places and back, as
a remmi knowledge source, kept within the OpenStreetMap Foundation's usage
policy for nominatim.openstreetmap.org:

    https://operations.osmfoundation.org/policies/nominatim/

    places = NominatimSource(user_agent="my-app/1.0 (you@example.org)", cache=cache)
    places.geocode("Pisa, Italy")             # the best match, or None
    places.search(city="Pisa", country="Italy")   # structured, more precise
    places.reverse(43.7167, 10.4)             # what's at a point
    pulled = places.pull(["osm:relation/42527"])  # OSM objects as entities

The policy, and how remmi keeps it:
* At most 1 request a second for the whole application: remmi spaces every
  request to the host a second apart, one at a time, across every
  NominatimSource in the process. The policy counts all your users and
  processes together, so don't run several geocoding processes at once.
* A custom User-Agent identifying the application: required here (a
  NominatimSource won't start without one, or with a stock one).
* Cache results: every reply is kept for max_age (90 days by default) in
  the cache given, or in memory for the process without one, and remmi asks
  again only after that.
* No bulk or periodic geocoding beyond small one-off jobs, and no
  autocomplete: each NominatimSource stops after max_requests requests (500
  by default), raising RequestCapReached, so a runaway loop can't become a
  bulk job. For more, run your own Nominatim (base=...), or use a commercial
  provider.
* Attribution: show "© OpenStreetMap contributors" (the data is ODbL)
  wherever results appear (ATTRIBUTION, attribution()).

Places become Entities named by their OpenStreetMap IRIs
(https://www.openstreetmap.org/relation/42527, shown osm:relation/42527):

* labels: the name, language-neutral (""), and each name:<language> in its
  language; other names (official, short, old, alternative) as aliases;
* a description: Nominatim's display name ("Pisa, Toscana, Italia");
* types: the OSM tag that classifies it, as its OSM wiki page
  (https://wiki.openstreetmap.org/wiki/Tag:place=city);
* statements: coordinates, country and states or provinces (remmi.knowledge
  .places' names, so they join ROR's and GLEIF's), city, postcode, OSM id,
  place rank, and any extra tags (population, website, Wikipedia, ...);
* same_as: its Wikidata item, and the DBpedia resource for its English
  Wikipedia article.
"""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote, urlencode

from ..cache import TimedReplies
from ..client import ServiceClient, batched
from ..knowledge.model import Entity, PropertyInfo, Statement, Stub
from ..knowledge.places import (
    country,
    is_place,
    learn_name,
    place_code,
    place_name,
    subdivision,
)
from ..knowledge.source import KnowledgeSource
from ..knowledge.values import (
    Coordinate,
    ExternalId,
    Quantity,
    Resource,
    Url,
    Value,
    register_prefix,
)
from ..orgs.common import dbpedia_of

BASE = "https://nominatim.openstreetmap.org"
POLICY = "https://operations.osmfoundation.org/policies/nominatim/"
OSM = "https://www.openstreetmap.org/"
OSM_TAG = "https://wiki.openstreetmap.org/wiki/Tag:"
GEO = "urn:remmi:geo:"
GEO_TAG = GEO + "tag:"
WIKIDATA = "http://www.wikidata.org/entity/"
ATTRIBUTION = "© OpenStreetMap contributors (ODbL)"
MAX_AGE = 90 * 86400.0
MAX_REQUESTS = 500
BATCH = 50  # ids per /lookup request: Nominatim's limit
MIN_INTERVAL = 1.0  # the policy's absolute maximum: 1 request a second
MEMORY_SIZE = 1024  # replies kept in memory when there's no cache

register_prefix(OSM, "osm:")
register_prefix(OSM_TAG, "osm-tag:")
register_prefix(GEO, "geo:")

OSM_TYPES = {"N": "node", "W": "way", "R": "relation"}
# User-Agents HTTP libraries send unless told otherwise: the policy refuses them.
STOCK_AGENTS = ("python-requests", "python-urllib", "python-httpx", "curl/", "wget/")
# Names that become aliases (namedetails keys).
ALIAS_KEYS = ("official_name", "short_name", "alt_name", "old_name", "loc_name")
# Address parts that name the place's city, first found wins.
CITY_KEYS = ("city", "town", "village", "municipality", "hamlet")

FIELD_LABELS = {
    GEO + "coordinates": "coordinates",
    GEO + "country": "country",
    GEO + "subdivision": "state or province",
    GEO + "city": "city",
    GEO + "postcode": "postcode",
    GEO + "osm_id": "OpenStreetMap id",
    GEO + "place_rank": "place rank",
    GEO + "wikipedia": "Wikipedia article",
    GEO + "website": "website",
    GEO + "population": "population",
}


class RequestCapReached(RuntimeError):
    """A NominatimSource has made max_requests requests: Nominatim's policy
    rules out bulk geocoding, so remmi stops rather than keep going. Make a
    new source (or raise max_requests) only for a job that's still small,
    or run your own Nominatim."""


def osm_resource(id: Resource | str) -> Resource:
    """An OSM object's Resource from "R42527", "relation/42527",
    "osm:relation/42527", or its IRI."""
    if isinstance(id, Resource):
        return id
    text = str(id).strip()
    for prefix in (OSM, "http://www.openstreetmap.org/", "osm:"):
        if text.startswith(prefix):
            text = text[len(prefix) :]
            break
    found = re.fullmatch(r"([NWR])(\d+)", text.upper()) or re.fullmatch(
        r"(node|way|relation)/(\d+)",
        text.lower(),
    )
    if not found:
        raise ValueError(f"not an OpenStreetMap object: {id!r}")
    kind = OSM_TYPES.get(found.group(1), found.group(1))
    return Resource(f"{OSM}{kind}/{int(found.group(2))}")


def osm_short_id(resource: Resource) -> str | None:
    """An OSM Resource as Nominatim's lookup id ("R42527"); None for any other."""
    found = re.fullmatch(rf"{re.escape(OSM)}(node|way|relation)/(\d+)", resource.iri)
    if not found:
        return None
    return found.group(1)[0].upper() + found.group(2)


def osm_tag(key: str, value: str) -> Resource:
    """An OSM tag's Resource: its wiki page (Tag:place=city)."""
    return Resource(f"{OSM_TAG}{quote(key)}={quote(value)}")


def place_entity(result: Mapping[str, Any]) -> Entity | None:
    """A Nominatim jsonv2 result (with addressdetails, extratags, and
    namedetails) as an Entity; None for a result without an OSM object."""
    try:
        subject = osm_resource(f"{result.get('osm_type')}/{result.get('osm_id')}")
    except ValueError:
        return None
    claims: dict[Resource, list[Statement]] = {}

    def add(name: str, value: Value | None) -> None:
        if value is None or value == "":
            return
        prop = Resource(GEO + name)
        if value not in [statement.value for statement in claims.get(prop, [])]:
            claims.setdefault(prop, []).append(Statement(subject, prop, value))

    names = result.get("namedetails") or {}
    labels: dict[str, str] = {}
    main = str(names.get("name") or result.get("name") or "").strip()
    if main:
        labels[""] = main
    for key, value in names.items():
        if (
            key.startswith("name:")
            and value
            and re.fullmatch(r"[a-z]{2,3}(-\w+)?", key[5:])
        ):
            labels.setdefault(key[5:], str(value))
    aliases = [
        str(names[key]).strip()
        for key in ALIAS_KEYS
        if names.get(key) and str(names[key]).strip() not in labels.values()
    ]

    try:
        add("coordinates", Coordinate(float(result["lat"]), float(result["lon"])))
    except (KeyError, TypeError, ValueError):
        pass
    address = result.get("address") or {}
    nation = country(address.get("country_code"))
    learn_name(nation, address.get("country"))
    add("country", nation)
    for key in sorted(address):
        if key.startswith("ISO3166-2-lvl"):
            region = subdivision(address[key])
            learn_name(region, address.get("state") if key.endswith("lvl4") else None)
            add("subdivision", region)
    add("city", next((address[key] for key in CITY_KEYS if address.get(key)), ""))
    add("postcode", address.get("postcode", ""))
    add("osm_id", ExternalId(osm_short_id(subject) or ""))
    try:
        add("place_rank", Quantity(Decimal(str(result["place_rank"]))))
    except (KeyError, InvalidOperation):
        pass
    for key, value in sorted((result.get("extratags") or {}).items()):
        if key == "wikipedia":
            add("wikipedia", _wikipedia_url(str(value)))
        elif key in ("website", "url", "contact:website"):
            add("website", Url(str(value)))
        elif key == "population":
            try:
                add("population", Quantity(Decimal(str(value).replace(",", ""))))
            except InvalidOperation:
                add("tag:population", str(value))
        else:
            add("tag:" + key, str(value))

    category = result.get("category") or result.get("class")
    kind = result.get("type")
    types = [osm_tag(category, kind)] if category and kind else []
    display = str(result.get("display_name") or "").strip()
    return Entity(
        subject,
        labels=labels,
        descriptions={"": display} if display else {},
        aliases={"": aliases} if aliases else {},
        types=types,
        claims=claims,
        raw=dict(result),
    )


def _wikipedia_url(value: str) -> Url | None:
    """An OSM wikipedia tag ("en:Pisa") as its article's URL."""
    language, _, title = value.partition(":")
    if not title or not re.fullmatch(r"[a-z]{2,3}(-[a-z]+)?", language):
        return None
    return Url(
        f"https://{language}.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}"
    )


def tag_label(resource: Resource) -> str | None:
    """An OSM tag's label ("city", "university"), or its key when the value
    is just "yes" ("building"); None for anything else."""
    if not resource.iri.startswith(OSM_TAG):
        return None
    key, _, value = resource.iri[len(OSM_TAG) :].partition("=")
    words = value if value and value != "yes" else key
    return words.replace("_", " ").replace("%20", " ")


class NominatimSource(KnowledgeSource):
    """Nominatim as a knowledge source, within its usage policy (see the
    module's notes).

    user_agent: required: your application's name, version, and how to
    reach you ("my-app/1.0 (you@example.org)"). email: optionally, an
    address Nominatim's operators can reach you at (sent as `email`; never
    logged or cached). cache: a remmi ResponseCache, holding every reply for
    max_age. max_requests: the most requests this source makes before
    raising RequestCapReached. languages: the languages names and display
    names come in (Nominatim's accept-language). base: another Nominatim
    (your own); the one-a-second pacing still applies unless min_interval
    is lowered, which only your own instance allows."""

    name = "nominatim"

    def __init__(
        self,
        *,
        user_agent: str,
        email: str | None = None,
        cache: Any = None,
        max_age: float = MAX_AGE,
        max_requests: int = MAX_REQUESTS,
        languages: Sequence[str] = ("en",),
        timeout: tuple[float, float] = (10.0, 60.0),
        retries: int = 1,
        max_wait: float = 120.0,
        base: str = BASE,
        min_interval: float = MIN_INTERVAL,
    ) -> None:
        agent = str(user_agent or "").strip()
        if not agent or agent.lower().startswith(STOCK_AGENTS):
            raise ValueError(
                "Nominatim's usage policy requires a User-Agent naming your "
                f"application (see {POLICY})",
            )
        if base.rstrip("/") == BASE and min_interval < MIN_INTERVAL:
            raise ValueError(
                "nominatim.openstreetmap.org allows at most 1 request a second "
                f"(see {POLICY})",
            )
        super().__init__(cache=cache, max_age=max_age)
        self._client = ServiceClient(
            base,
            user_agent=agent,
            timeout=timeout,
            retries=retries,
            max_wait=max_wait,
            min_interval=min_interval,
            max_concurrent=1,
            label="Nominatim",
        )
        self._replies = TimedReplies(
            cache,
            self.name,
            kind="nominatim",
            purpose="geocoding",
        )
        self._email = email
        self.languages = tuple(languages)
        self.max_requests = max_requests
        self.requests_made = 0
        # Without a cache, replies are still kept for this process (the
        # policy asks for caching), most recent last.
        self._memory: OrderedDict[str, str] = OrderedDict()

    def __repr__(self) -> str:  # never shows the email
        return f"NominatimSource({self._client.base_url!r})"

    def attribution(self) -> str:
        """The credit OpenStreetMap's license asks for, wherever results show."""
        return ATTRIBUTION

    # ----------------------------------------------------------- lookups

    def resource(self, id: Resource | str) -> Resource:
        """An OSM object by "R42527", "relation/42527", "osm:relation/42527",
        or its IRI; any other Resource or IRI (a country) as it is."""
        if isinstance(id, Resource):
            return id
        text = str(id).strip()
        if (
            text.startswith(("urn:", "http://", "https://"))
            and "openstreetmap.org/" not in text
        ):
            return Resource(text)
        return osm_resource(text)

    def search(
        self,
        query: str | None = None,
        *,
        street: str | None = None,
        city: str | None = None,
        county: str | None = None,
        state: str | None = None,
        country: str | None = None,
        postalcode: str | None = None,
        countrycodes: Sequence[str] | str | None = None,
        featuretype: str | None = None,
        limit: int = 10,
    ) -> list[Entity]:
        """Places matching a free-form query ("Pisa, Italy"), or a
        structured one (street, city, county, state, country, postalcode;
        more precise, and not combinable with query), best first.
        countrycodes: ISO 3166-1 alpha-2 codes to limit to. featuretype:
        "country", "state", "city", or "settlement". limit: at most 40."""
        structured = {
            "street": street,
            "city": city,
            "county": county,
            "state": state,
            "country": country,
            "postalcode": postalcode,
        }
        structured = {key: value for key, value in structured.items() if value}
        if bool(query) == bool(structured):
            raise ValueError("give a query, or structured parts, but not both")
        params = {"q": query} if query else dict(structured)
        if countrycodes:
            codes = [countrycodes] if isinstance(countrycodes, str) else countrycodes
            params["countrycodes"] = ",".join(code.lower() for code in codes)
        if featuretype:
            params["featureType"] = featuretype
        params["limit"] = str(max(1, min(int(limit), 40)))
        return self._entities(self._get("/search", params))

    def geocode(self, query: str, **options: Any) -> Entity | None:
        """The best match for a query, or None."""
        found = self.search(query, limit=1, **options)
        return found[0] if found else None

    def reverse(
        self,
        latitude: float,
        longitude: float,
        *,
        zoom: int = 18,
    ) -> Entity | None:
        """The place at a point: zoom says how detailed (3 a country, 10 a
        city, 18 a building); None where there's nothing (the open sea)."""
        reply = self._get(
            "/reverse",
            {"lat": f"{latitude:.6f}", "lon": f"{longitude:.6f}", "zoom": str(zoom)},
        )
        if not isinstance(reply, Mapping) or reply.get("error"):
            return None
        return place_entity(reply)

    # ----------------------------------------------------------- for pulls

    def fetch_entities(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[Entity]:
        ids = [short for short in map(osm_short_id, resources) if short]
        found = []
        for batch in batched(ids, BATCH):
            found.extend(
                self._entities(self._get("/lookup", {"osm_ids": ",".join(batch)}))
            )
        return found

    def fetch_stubs(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[Stub]:
        stubs = [entity.stub() for entity in self.fetch_entities(resources, languages)]
        for resource in resources:
            if is_place(resource):
                name = place_name(resource) or place_code(resource)
                stubs.append(Stub(resource, labels={"": name}))
            elif tag_label(resource) is not None:
                stubs.append(Stub(resource, labels={"en": tag_label(resource)}))
        return stubs

    def fetch_properties(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[PropertyInfo]:
        found = []
        for resource in resources:
            label = FIELD_LABELS.get(resource.iri)
            if label is None and resource.iri.startswith(GEO_TAG):
                label = resource.iri[len(GEO_TAG) :].replace("_", " ").replace(":", " ")
            if label is not None:
                found.append(PropertyInfo(resource, labels={"en": label}))
        return found

    def entity_to_cache(self, entity: Entity) -> Any:
        return entity.raw

    def entity_from_cache(self, data: Any) -> Entity:
        return place_entity(data)

    def same_as_of(self, entity: Entity) -> set[Resource]:
        """Its Wikidata item (OSM's wikidata tag), and its English Wikipedia
        article's DBpedia resource."""
        found = set()
        item = str((entity.raw.get("extratags") or {}).get("wikidata") or "").strip()
        if re.fullmatch(r"Q\d+", item):
            found.add(Resource(WIKIDATA + item))
        for value in entity.values(Resource(GEO + "wikipedia")):
            resource = dbpedia_of(str(value))
            if resource is not None:
                found.add(resource)
        return found

    # ----------------------------------------------------------- requests

    def _entities(self, reply: Any) -> list[Entity]:
        results = reply if isinstance(reply, list) else []
        found = (place_entity(result) for result in results)
        return [entity for entity in found if entity is not None]

    def _get(self, path: str, params: Mapping[str, str]) -> Any:
        """A reply, from the cache when younger than max_age, else from
        Nominatim (counted against max_requests). The email is sent but is
        never part of the cache's key."""
        params = {
            **params,
            "format": "jsonv2",
            "addressdetails": "1",
            "extratags": "1",
            "namedetails": "1",
            "accept-language": ",".join(self.languages),
        }
        address = f"{self._client.url(path)}?{urlencode(sorted(params.items()))}"

        def fetch() -> str:
            if self.requests_made >= self.max_requests:
                raise RequestCapReached(
                    f"this NominatimSource has made {self.requests_made} requests, "
                    f"its max_requests; Nominatim rules out bulk geocoding ({POLICY})",
                )
            self.requests_made += 1
            sent = {**params, "email": self._email} if self._email else params
            reply = self._client.request("GET", path, params=sent, use_cache=False)
            return json.dumps(reply)

        if self.cache is not None:
            return json.loads(self._replies.get(address, self.max_age, fetch))
        if address not in self._memory:
            self._memory[address] = fetch()
            while len(self._memory) > MEMORY_SIZE:
                self._memory.popitem(last=False)
        self._memory.move_to_end(address)
        return json.loads(self._memory[address])
