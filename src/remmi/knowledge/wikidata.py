"""Wikidata, through its entity API (wbgetentities) and its query service
(WDQS), as a remmi knowledge source.

    wikidata = WikidataSource(user_agent="my-app/1.0 (you@example.org)", cache=cache)
    pulled = wikidata.pull(["Q42"], languages=["en", "zh"])
    found = wikidata.search("Douglas Adams")  # Stubs, best first, to pull from
    rows = wikidata.sparql("SELECT ?item WHERE { ?item wdt:P31 wd:Q5 } LIMIT 10")

Entities come from the entity API, 50 per request, with the parts and
languages asked for. Stubs take two requests per batch: labels and
descriptions from the entity API, types (P31 and P279, best rank) from one
SPARQL query (unless `stub_types=False`), since the API can't return only
some properties' statements.
Properties come with their labels and datatypes. Calendars and the Earth
(as a coordinate's globe) are never fetched. A search (wbsearchentities)
gives Stubs, best first, its replies kept for a day.

Wikimedia's etiquette, followed: a descriptive User-Agent is required (a
WikidataSource without one refuses to start); API requests go one at a time
with maxlag, and a maxlag reply (status 200, an error in its body) pauses
every request to the API for as long as it asks; the query service gets at
most a few queries at once. The rest (Retry-After, 429s) is remmi's
ServiceClient.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlencode

from ..cache import TimedReplies
from ..client import ServiceClient, ServiceError, _retry_after, batched
from .model import Entity, PropertyInfo, Reference, Statement, Stub, best_rank
from .rdf import bindings
from .source import KnowledgeSource
from .values import (
    GREGORIAN,
    JULIAN,
    PRECISIONS,
    CommonsMedia,
    Coordinate,
    ExternalId,
    Literal,
    MonolingualText,
    NoValue,
    Quantity,
    Resource,
    SomeValue,
    Time,
    Url,
    Value,
)

ENTITY = "http://www.wikidata.org/entity/"
API = "https://www.wikidata.org/w/api.php"
QUERY_SERVICE = "https://query.wikidata.org/sparql"
DBPEDIA = "http://dbpedia.org/resource/"
NORAD = "urn:norad:"  # space objects, by NORAD number (as remmi.space names them)

INSTANCE_OF, SUBCLASS_OF = "P31", "P279"
EARTH = ENTITY + "Q2"
# Properties whose values are the same thing elsewhere, as IRIs.
EXACT_MATCHES = ("P2888", "P1709", "P1628")  # exact match, equivalent class, property
NORAD_NUMBER = "P377"  # SCN: the satellite catalog number
ROR_ID = "P6782"  # an organization's ROR id
LEI = "P1278"  # a legal entity's LEI (ISO 17442)
ROR = "https://ror.org/"
LEI_URN = "urn:lei:"
OSM_RELATION_ID = "P402"  # a place's OpenStreetMap relation
OSM_RELATION = "https://www.openstreetmap.org/relation/"

API_BATCH = 50  # the entity API's limit per request
SEARCH_LIMIT = 50  # wbsearchentities' most results per request
SEARCH_MAX_AGE = 86400.0  # a search's reply kept a day: results change
QUERY_BATCH = 200  # ids per types query
_ID = re.compile(r"^(?:wd:)?([QPL]\d+(?:-[FS]\d+)?)$")


class WikidataSource(KnowledgeSource):
    """Wikidata as a knowledge source (see the module's notes).

    user_agent: required by Wikimedia's policy: your tool and how to reach
    you ("my-app/1.0 (you@example.org)"). cache, max_age: as
    for every KnowledgeSource. maxlag: seconds of database lag past which
    the API asks us to wait (Wikimedia asks bots for 5). retries, timeout,
    max_wait: the clients' (see remmi's ServiceClient). api, query_service:
    the endpoints (a mirror's, say)."""

    name = "wikidata"
    never_fetch = frozenset({Resource(GREGORIAN), Resource(JULIAN), Resource(EARTH)})

    def __init__(
        self,
        *,
        user_agent: str,
        cache: Any = None,
        max_age: float = 7 * 86400,
        maxlag: int = 5,
        retries: int = 3,
        timeout: tuple[float, float] = (10.0, 60.0),
        max_wait: float = 120.0,
        api: str = API,
        query_service: str = QUERY_SERVICE,
        stub_types: bool = True,
    ) -> None:
        if not user_agent or not user_agent.strip():
            raise ValueError(
                "Wikimedia requires a descriptive User-Agent: your tool and how "
                "to reach you, e.g. 'my-app/1.0 (you@example.org)'",
            )
        super().__init__(cache=cache, max_age=max_age)
        self.maxlag = maxlag
        self.retries = retries
        # Stubs' types come from the query service; without them, a pull asks
        # the entity API alone (a reader that shows neighbors by their labels
        # needs nothing more).
        self.stub_types = stub_types
        # One request at a time to the API, as Wikimedia asks of bots.
        self._api = ServiceClient(
            api,
            user_agent=user_agent,
            retries=retries,
            timeout=timeout,
            max_wait=max_wait,
            max_concurrent=1,
            label="Wikidata API",
        )
        # The query service allows a few queries at once per client.
        self._query = ServiceClient(
            query_service,
            user_agent=user_agent,
            headers={"Accept": "application/sparql-results+json"},
            retries=retries,
            timeout=timeout,
            max_wait=max_wait,
            max_concurrent=5,
            label="Wikidata Query Service",
        )

    def __repr__(self) -> str:
        return f"WikidataSource({self._api.base_url!r})"

    # ----------------------------------------------------------- ids

    def resource(self, id: Resource | str) -> Resource:
        """A Resource for "Q42", "wd:Q42", "P31", "L7", or a full IRI."""
        if isinstance(id, Resource):
            return id
        found = _ID.match(id.strip())
        if found:
            return Resource(ENTITY + found.group(1))
        if id.startswith(("http://", "https://")):
            return Resource(id.replace("https://www.wikidata.org/entity/", ENTITY))
        raise ValueError(f"not a Wikidata id or IRI: {id!r}")

    # ----------------------------------------------------------- fetching

    def fetch_entities(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[Entity]:
        return [
            parse_entity(raw)
            for raw in self._get_entities(
                resources,
                languages,
                props="info|labels|descriptions|aliases|claims|sitelinks",
            )
        ]

    def fetch_stubs(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[Stub]:
        found = self._get_entities(resources, languages, props="labels|descriptions")
        types = (
            self._types([Resource(ENTITY + raw["id"]) for raw in found])
            if self.stub_types
            else {}
        )
        return [
            Stub(
                Resource(ENTITY + raw["id"]),
                labels=_texts(raw.get("labels")),
                descriptions=_texts(raw.get("descriptions")),
                types=tuple(types.get(Resource(ENTITY + raw["id"]), ())),
            )
            for raw in found
        ]

    def fetch_properties(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[PropertyInfo]:
        return [
            PropertyInfo(
                Resource(ENTITY + raw["id"]),
                labels=_texts(raw.get("labels")),
                datatype=raw.get("datatype"),
            )
            for raw in self._get_entities(resources, languages, props="labels|datatype")
        ]

    def entity_to_cache(self, entity: Entity) -> Any:
        return entity.raw  # the API's own JSON: parsed again when read

    def entity_from_cache(self, data: Any) -> Entity:
        return parse_entity(data)

    def same_as_of(self, entity: Entity) -> set[Resource]:
        """The same thing elsewhere, from what the entity already says: its
        English Wikipedia article's DBpedia resource, its exact matches and
        equivalent classes and properties, and (for a satellite) its NORAD
        number, as remmi.space's catalogs name the object (urn:norad:25544);
        and for an organization, its ROR id and LEI, as remmi.orgs names them
        (https://ror.org/03ad39j10, urn:lei:5493001KJTIIGC8Y1R12); and for a
        place, its OpenStreetMap relation, as remmi.geo names it
        (https://www.openstreetmap.org/relation/146656)."""
        found: set[Resource] = set()
        title = entity.sitelinks.get("enwiki")
        if title:
            found.add(Resource(DBPEDIA + title.replace(" ", "_")))
        for prop in EXACT_MATCHES:
            for value in entity.values(prop):
                if isinstance(value, (Url, ExternalId, str)) and str(value).startswith(
                    ("http://", "https://"),
                ):
                    found.add(Resource(str(value)))
        for value in entity.values(NORAD_NUMBER):
            number = str(value).strip()
            if number.isdigit():
                found.add(Resource(NORAD + str(int(number))))
        for value in entity.values(ROR_ID):
            local = str(value).strip().lower()
            if re.fullmatch(r"0[0-9a-z]{6}[0-9]{2}", local):
                found.add(Resource(ROR + local))
        for value in entity.values(LEI):
            code = str(value).strip().upper()
            if re.fullmatch(r"[0-9A-Z]{18}[0-9]{2}", code):
                found.add(Resource(LEI_URN + code))
        for value in entity.values(OSM_RELATION_ID):
            number = str(value).strip()
            if number.isdigit():
                found.add(Resource(OSM_RELATION + number))
        return found

    def search(
        self,
        text: str,
        *,
        language: str = "en",
        type: str = "item",
        limit: int = 10,
        types: bool = False,
        max_age: float = SEARCH_MAX_AGE,
    ) -> list[Stub]:
        """Entities whose labels or aliases match text, best first, as
        Wikidata's own search finds them (wbsearchentities): Stubs, each
        with its label and description in language (or Wikidata's fallback
        for it), to tell them apart and pull the one meant. One request.

        type: "item", or "property" ("launch date" finds the property), or
        Wikidata's other entity types. limit: at most this many (up to 50).
        types: each item's types too (best-rank P31 and P279), from one
        query-service request for them all. max_age: seconds a reply is kept
        in the cache (a day), since search results change as Wikidata does.
        """
        wanted = text.strip()
        if not wanted:
            return []
        params = {
            "action": "wbsearchentities",
            "search": wanted,
            "language": language,
            "uselang": language,
            "type": type,
            "limit": str(max(1, min(limit, SEARCH_LIMIT))),
            "format": "json",
        }

        def fetch() -> str:
            return json.dumps(self._api_get(params))

        address = f"{self._api.base_url}?{urlencode(sorted(params.items()))}"
        if self.cache is None:
            reply = json.loads(fetch())
        else:
            replies = TimedReplies(
                self.cache, "Wikidata API", kind="search", purpose="knowledge search"
            )
            replies.clock = self._clock
            reply = json.loads(replies.get(address, max_age, fetch))
        found = [
            _search_stub(hit) for hit in reply.get("search") or [] if hit.get("id")
        ]
        if not types:
            return found
        typed = self._types([stub.resource for stub in found])
        return [
            Stub(
                stub.resource,
                labels=stub.labels,
                descriptions=stub.descriptions,
                types=tuple(typed.get(stub.resource, ())),
            )
            for stub in found
        ]

    def _key(self, kind: str, resource: Resource, languages: tuple[str, ...]) -> str:
        """A cached item's key: a stub without its types is kept apart from
        one with them, so neither is taken for the other."""
        if kind == "stub" and not self.stub_types:
            kind = "stub-untyped"
        return super()._key(kind, resource, languages)

    def sparql(self, query: str) -> list[dict[str, Value]]:
        """A SPARQL query's rows from the query service, each {variable:
        typed value} (see remmi.knowledge.rdf). Wikidata's prefixes (wd:,
        wdt:, p:, ps:, pq:, ...) are predefined there."""
        reply = self._query.request("POST", "", data={"query": query}, use_cache=False)
        return bindings(reply)

    # ----------------------------------------------------------- requests

    def _get_entities(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
        *,
        props: str,
    ) -> list[dict[str, Any]]:
        """The API's JSON for each entity it knows, in batches of 50, in the
        order asked; missing ones are left out."""
        local = [_local(resource) for resource in resources]
        found: list[dict[str, Any]] = []
        for batch in batched([name for name in local if name], API_BATCH):
            params = {
                "action": "wbgetentities",
                "ids": "|".join(batch),
                "props": props,
                "format": "json",
            }
            if languages and "labels" in props:
                params["languages"] = "|".join(languages)
                params["languagefallback"] = "1"
            reply = self._api_get(params)
            entities = reply.get("entities", {})
            for name in batch:
                raw = entities.get(name)
                if raw is not None and "missing" not in raw:
                    found.append(raw)
        return found

    def _api_get(self, params: dict[str, str]) -> dict[str, Any]:
        """One API request, with maxlag: a lagged reply pauses every request
        to the API for as long as it asks, then this one is tried again."""
        for attempt in range(self.retries + 1):
            response = self._api.request(
                "GET",
                "",
                params={**params, "maxlag": str(self.maxlag)},
                expect="response",
            )
            try:
                reply = response.json()
            except ValueError as error:
                raise ServiceError("Wikidata API: the reply wasn't JSON") from error
            error = reply.get("error")
            if not error:
                return reply
            if error.get("code") == "maxlag" and attempt < self.retries:
                wait = _retry_after(response) or 5.0
                self._api.pause(wait)  # every request to the API waits
                continue
            raise ServiceError(
                f"Wikidata API: {error.get('code')}: {error.get('info', '')}",
                retry_after=_retry_after(response),
            )
        raise AssertionError("unreachable")  # the loop returns or raises

    def _types(self, resources: Sequence[Resource]) -> dict[Resource, list[Resource]]:
        """Each item's types: its best-rank P31 and P279 values (WDQS's wdt:
        values are best rank), from one query per batch."""
        types: dict[Resource, list[Resource]] = {}
        items = [resource for resource in resources if _local(resource).startswith("Q")]
        for batch in batched(items, QUERY_BATCH):
            values = " ".join(f"wd:{_local(resource)}" for resource in batch)
            query = (
                "SELECT ?item ?type WHERE { "
                f"VALUES ?item {{ {values} }} "
                f"{{ ?item wdt:{INSTANCE_OF} ?type }} "
                f"UNION {{ ?item wdt:{SUBCLASS_OF} ?type }} }}"
            )
            for row in self.sparql(query):
                item, kind = row.get("item"), row.get("type")
                if isinstance(item, Resource) and isinstance(kind, Resource):
                    if kind not in types.setdefault(item, []):
                        types[item].append(kind)
        return types


# ----------------------------------------------------------- parsing


def parse_entity(raw: dict[str, Any]) -> Entity:
    """The entity API's JSON for one entity, as an Entity (raw kept)."""
    subject = Resource(ENTITY + raw["id"])
    claims: dict[Resource, list[Statement]] = {}
    for prop, statements in (raw.get("claims") or raw.get("statements") or {}).items():
        claims[Resource(ENTITY + prop)] = [
            parse_statement(subject, statement) for statement in statements
        ]
    entity = Entity(
        subject,
        labels=_texts(raw.get("labels") or raw.get("lemmas")),
        descriptions=_texts(raw.get("descriptions")),
        aliases={
            language: [alias["value"] for alias in aliases]
            for language, aliases in (raw.get("aliases") or {}).items()
        },
        claims=claims,
        sitelinks={
            site: link["title"] for site, link in (raw.get("sitelinks") or {}).items()
        },
        revision=str(raw["lastrevid"]) if "lastrevid" in raw else None,
        modified=raw.get("modified"),
        raw=raw,
    )
    entity.types = [
        statement.value
        for prop in (INSTANCE_OF, SUBCLASS_OF)
        for statement in best_rank(claims.get(Resource(ENTITY + prop), []))
        if isinstance(statement.value, Resource)
    ]
    return entity


def parse_statement(subject: Resource, raw: dict[str, Any]) -> Statement:
    """One statement: its main value, rank, qualifiers (in the order the
    source gives), and references."""
    prop, value = parse_snak(raw["mainsnak"])
    return Statement(
        subject,
        prop,
        value,
        rank=raw.get("rank", "normal"),
        qualifiers=_snaks(raw.get("qualifiers"), raw.get("qualifiers-order")),
        references=tuple(
            Reference(_snaks(reference.get("snaks"), reference.get("snaks-order")))
            for reference in raw.get("references", [])
        ),
        id=raw.get("id"),
    )


def parse_snak(snak: dict[str, Any]) -> tuple[Resource, Value]:
    """A snak (a property and its value) as a Resource and a typed value."""
    prop = Resource(ENTITY + snak["property"])
    kind = snak.get("snaktype", "value")
    if kind == "somevalue":
        return prop, SomeValue()
    if kind == "novalue":
        return prop, NoValue()
    return prop, parse_datavalue(snak.get("datavalue") or {}, snak.get("datatype"))


def parse_datavalue(datavalue: dict[str, Any], datatype: str | None) -> Value:
    """A datavalue as a typed value, by its type and the property's datatype."""
    kind, value = datavalue.get("type"), datavalue.get("value")
    if kind == "wikibase-entityid":
        return Resource(ENTITY + value["id"])
    if kind == "string":
        if datatype == "external-id":
            return ExternalId(value)
        if datatype == "url":
            return Url(value)
        if datatype == "commonsMedia":
            return CommonsMedia(value)
        if datatype in (None, "string"):
            return value
        return Literal(value, f"wikidata:{datatype}")  # math, geo-shape, ...
    if kind == "time":
        precision = value.get("precision", 11)
        return Time(
            value["time"],
            precision=(
                PRECISIONS[precision] if 0 <= precision < len(PRECISIONS) else "day"
            ),
            calendar=_resource(value.get("calendarmodel")),
            timezone=value.get("timezone", 0),
        )
    if kind == "quantity":
        unit = value.get("unit", "1")
        return Quantity(
            _decimal(value["amount"]),
            unit=None if unit == "1" else _resource(unit),
            lower=_decimal(value.get("lowerBound")),
            upper=_decimal(value.get("upperBound")),
        )
    if kind == "monolingualtext":
        return MonolingualText(value["text"], value["language"])
    if kind == "globecoordinate":
        return Coordinate(
            value["latitude"],
            value["longitude"],
            precision=value.get("precision"),
            globe=_resource(value.get("globe")),
        )
    return Literal(json.dumps(value, sort_keys=True), f"wikidata:{kind}")


def _snaks(
    snaks: dict[str, list[dict[str, Any]]] | None,
    order: list[str] | None,
) -> tuple[tuple[Resource, Value], ...]:
    """Snaks by property, as (property, value) pairs in the source's order."""
    if not snaks:
        return ()
    return tuple(
        parse_snak(snak)
        for prop in (order or list(snaks))
        for snak in snaks.get(prop, [])
    )


def _search_stub(hit: dict[str, Any]) -> Stub:
    """One wbsearchentities result as a Stub: its label and description as
    displayed (in the language asked, or the fallback Wikidata chose, under
    that language's code), else as given."""
    display = hit.get("display") or {}
    texts: dict[str, dict[str, str]] = {"label": {}, "description": {}}
    for part in texts:
        shown = display.get(part) or {}
        if shown.get("value"):
            texts[part][shown.get("language") or ""] = shown["value"]
        elif hit.get(part):
            texts[part][""] = hit[part]
    return Stub(
        Resource(ENTITY + hit["id"]),
        labels=texts["label"],
        descriptions=texts["description"],
    )


def _texts(texts: dict[str, Any] | None) -> dict[str, str]:
    """{language: {"language", "value"}} as {language: value}."""
    return {language: text["value"] for language, text in (texts or {}).items()}


def _resource(iri: str | None) -> Resource | None:
    if not iri:
        return None
    return Resource(iri.replace("https://www.wikidata.org/entity/", ENTITY))


def _decimal(text: str | None) -> Decimal | None:
    if text is None:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _local(resource: Resource) -> str:
    """An entity's id ("Q42") from its IRI; "" for IRIs outside Wikidata."""
    if resource.iri.startswith(ENTITY):
        return resource.iri[len(ENTITY) :]
    return ""
