"""ROR, the Research Organization Registry: universities, funders,
laboratories, agencies, and companies that do research, as a remmi
knowledge source, with ROR's search and affiliation matching.

    ror = RorSource(client_id=None, user_agent="my-app/1.0 (you@example.org)")
    pulled = ror.pull(["ror:01an7q238"])     # or "01an7q238", or the full IRI
    ror.search("University of Pisa", country="IT")    # Entities
    ror.affiliation("Dept. of Physics, Univ. of Pisa, Italy")  # scored matches
    ror.match("Dept. of Physics, Univ. of Pisa, Italy")  # the chosen one, or None
    ror.lookup("Q645663")                  # records holding an external id

Records become Entities named by their ROR IRIs (https://ror.org/01an7q238):

* labels: the display name language-neutral (""), and each name ROR tags
  with a language under that language; aliases and acronyms as aliases;
* a description remmi composes from the types and location ("education
  organization in Pisa, Italy"), since ROR has none;
* types: ROR's (education, funder, company, ...) as org:type:education;
* statements: acronyms, status, year established, locations (GeoNames
  places), coordinates, country, relationships (parent, child, related,
  predecessor, successor, as ROR IRIs), external ids (ISNI, Crossref Funder
  ID, Wikidata, GRID; the preferred one preferred), website, Wikipedia
  article, domains;
* same_as: its Wikidata items, and the DBpedia resource for its English
  Wikipedia article.

A full pull's related organizations (parents, children, ...) get stubs
named as the relationships that reach them name them, without a request
each; RorSource(neighbor_records=True) fetches each one's record instead, for
stubs with types and descriptions (a request per neighbor, against the
budget below).

ROR's usage policy, followed:
* With a client id (sent as Client-Id; register at ror.org), at most 2,000
  requests in any 5 minutes; without one, 50. Shared by every RorSource in
  the process (as all remmi clients share a host's budget).
* Retry-After and 429s are obeyed (remmi's ServiceClient).
* Records are cached for 30 days by default (ROR releases data about
  monthly), and so are searches and matches; within a process, records
  already seen (in a search, say) aren't asked for again.
For whole-registry work, ROR publishes the registry as a data dump on
Zenodo; that's the polite route past a few thousand records.
"""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from ..cache import TimedReplies
from ..client import ServiceClient, ServiceError
from ..knowledge.model import Entity, PropertyInfo, Statement, Stub
from ..knowledge.places import (
    country,
    geonames,
    is_place,
    learn_name,
    place_code,
    place_name,
)
from ..knowledge.source import KnowledgeSource
from ..knowledge.values import (
    Coordinate,
    ExternalId,
    Resource,
    Time,
    Url,
    Value,
    register_prefix,
)
from .common import (
    WIKIDATA,
    dbpedia_of,
    field,
    field_label,
    org_type,
    type_label,
)

BASE = "https://api.ror.org/v2"
ROR = "https://ror.org/"
MAX_AGE = 30 * 86400  # ROR releases data about monthly
BUDGET_WINDOW = 300.0  # ROR's limits are per 5 minutes
BUDGET_WITH_CLIENT_ID = 2000
BUDGET_WITHOUT_CLIENT_ID = 50
PAGE_SIZE = 20  # ROR's, fixed
MEMO_SIZE = 4096  # records kept in memory, most recently seen

register_prefix(ROR, "ror:")

# A ROR id: 0, six characters of Crockford base32 (no i, l, o, u), and a
# two-digit checksum.
_ROR_ID = re.compile(r"^0[0-9a-hjkmnp-tv-z]{6}[0-9]{2}$")

RELATIONSHIPS = ("parent", "child", "related", "predecessor", "successor")
LINK_FIELDS = {"website": "website", "wikipedia": "wikipedia"}
# ROR's external-id types, as fields; types ROR adds later become fields
# named after them (see _external_ids).
EXTERNAL_ID_FIELDS = {
    "isni": "isni",
    "fundref": "fundref",
    "wikidata": "wikidata",
    "grid": "grid",
}


@dataclass(frozen=True)
class RorMatch:
    """One of ROR's candidates for an affiliation string: the organization,
    ROR's confidence (0 to 1), whether ROR chose it (ROR advises going by
    chosen, not by score), how it matched (EXACT, PHRASE, COMMON TERMS,
    FUZZY, HEURISTICS, ACRONYM), and the part of the string it matched."""

    entity: Entity
    score: float
    chosen: bool
    matching_type: str
    substring: str


def ror_resource(id: Resource | str) -> Resource:
    """A ROR organization's Resource from its id ("01an7q238"), its short
    form ("ror:01an7q238"), or its IRI (http or https)."""
    if isinstance(id, Resource):
        return id
    text = str(id).strip()
    for prefix in (ROR, "http://ror.org/", "ror:", "ror.org/"):
        if text.lower().startswith(prefix):
            text = text[len(prefix) :]
            break
    text = text.strip("/").lower()
    if not _ROR_ID.match(text):
        raise ValueError(f"not a ROR id: {id!r}")
    return Resource(ROR + text)


def ror_id(resource: Resource) -> str | None:
    """A ROR Resource's id ("01an7q238"); None for anything else."""
    if resource.iri.startswith(ROR):
        return resource.iri[len(ROR) :]
    return None


def ror_entity(record: Mapping[str, Any]) -> Entity:
    """A ROR v2 record as an Entity (see the module's notes). Also teaches
    remmi.knowledge.places the names of its places."""
    subject = ror_resource(record["id"])
    claims: dict[Resource, list[Statement]] = {}

    def add(name: str, value: Value | None, rank: str = "normal") -> None:
        if value is None or value == "":
            return
        prop = field(name)
        claims.setdefault(prop, []).append(Statement(subject, prop, value, rank=rank))

    labels, aliases, acronyms = _names(record.get("names") or [])
    for acronym in acronyms:
        add("acronym", acronym)
    add("status", record.get("status"))
    established = record.get("established")
    if isinstance(established, int) or str(established or "").isdigit():
        add("established", Time(f"{int(established):04d}", precision="year"))
    places = []  # "Pisa, Italy", for the description
    for location in record.get("locations") or []:
        details = location.get("geonames_details") or {}
        place = geonames(location.get("geonames_id"))
        learn_name(place, details.get("name"))
        add("location", place)
        latitude, longitude = details.get("lat"), details.get("lng")
        if latitude is not None and longitude is not None:
            add("coordinates", Coordinate(float(latitude), float(longitude)))
        nation = country(details.get("country_code"))
        learn_name(nation, details.get("country_name"))
        if nation is not None and nation not in [
            statement.value for statement in claims.get(field("country"), [])
        ]:
            add("country", nation)
        where = ", ".join(
            part for part in (details.get("name"), details.get("country_name")) if part
        )
        if where and where not in places:
            places.append(where)
    for relationship in record.get("relationships") or []:
        kind = str(relationship.get("type", "")).lower()
        if kind not in RELATIONSHIPS:
            continue
        try:
            other = ror_resource(relationship.get("id", ""))
        except ValueError:
            continue
        add(kind, other)
    for name, value, rank in _external_ids(record.get("external_ids") or []):
        add(name, ExternalId(value), rank)
    for link in record.get("links") or []:
        name = LINK_FIELDS.get(str(link.get("type", "")).lower())
        if name and link.get("value"):
            add(name, Url(link["value"]))
    for domain in record.get("domains") or []:
        add("domain", domain)
    add("ror_id", ExternalId(ror_id(subject)))

    kinds = [org_type(kind) for kind in record.get("types") or [] if kind]
    return Entity(
        subject,
        labels=labels,
        descriptions=_description(record, places),
        aliases=aliases,
        types=kinds,
        claims=claims,
        modified=((record.get("admin") or {}).get("last_modified") or {}).get("date"),
        raw=dict(record),
    )


def _names(
    names: Iterable[Mapping[str, Any]],
) -> tuple[dict[str, str], dict[str, list[str]], list[str]]:
    """Labels (the display name under "" first, then each language's first
    label), aliases by language (aliases, acronyms, and further labels), and
    acronyms."""
    labels: dict[str, str] = {}
    aliases: dict[str, list[str]] = {}
    acronyms: list[str] = []
    ordered = sorted(names, key=lambda name: "ror_display" not in name.get("types", []))
    for name in ordered:
        value = str(name.get("value") or "").strip()
        if not value:
            continue
        kinds = name.get("types") or []
        language = name.get("lang") or ""
        if "ror_display" in kinds:
            labels.setdefault("", value)
        if "acronym" in kinds:
            acronyms.append(value)
        if ("label" in kinds or "ror_display" in kinds) and language not in labels:
            labels[language] = value
        elif value not in labels.values():
            aliases.setdefault(language, [])
            if value not in aliases[language]:
                aliases[language].append(value)
    return labels, aliases, acronyms


def _external_ids(
    external_ids: Iterable[Mapping[str, Any]],
) -> list[tuple[str, str, str]]:
    """(field, id, rank) for each external id: the preferred one preferred
    (when ROR names one, which it often doesn't), the rest normal."""
    found = []
    for group in external_ids:
        kind = str(group.get("type", "")).strip().lower()
        if not kind:
            continue
        name = EXTERNAL_ID_FIELDS.get(kind, re.sub(r"\W+", "_", kind))
        preferred = group.get("preferred")
        for value in group.get("all") or []:
            text = str(value).strip()
            if text:
                rank = "preferred" if preferred and text == preferred else "normal"
                found.append((name, text, rank))
    return found


def _description(record: Mapping[str, Any], places: list[str]) -> dict[str, str]:
    """remmi's description of a record: its types and where it is, with its
    status if not active ("education organization in Pisa, Italy")."""
    kinds = [kind for kind in record.get("types") or [] if kind and kind != "other"]
    text = (", ".join(kinds) + " organization") if kinds else "organization"
    if places:
        text += " in " + "; ".join(places[:2])
    status = str(record.get("status") or "active")
    if status != "active":
        text += f" ({status})"
    return {"en": text}


class RorSource(KnowledgeSource):
    """ROR's registry as a knowledge source, with search and affiliation
    matching (see the module's notes).

    client_id: your ROR client id, for the larger budget (optional; never
    logged or cached). user_agent: your tool and how to reach you (optional,
    but kind). cache: a remmi ResponseCache, holding records, searches, and
    matches for max_age seconds. neighbor_records: whether a full pull's
    related organizations get stubs from their own records (types and
    descriptions, a request each) rather than from the names their
    relationships give. timeout, retries, max_wait: as for remmi's
    ServiceClient."""

    name = "ror"

    def __init__(
        self,
        *,
        client_id: str | None = None,
        user_agent: str | None = None,
        cache: Any = None,
        max_age: float = MAX_AGE,
        neighbor_records: bool = False,
        timeout: tuple[float, float] = (10.0, 60.0),
        retries: int = 2,
        max_wait: float = 120.0,
        base: str = BASE,
    ) -> None:
        super().__init__(cache=cache, max_age=max_age)
        budget = BUDGET_WITH_CLIENT_ID if client_id else BUDGET_WITHOUT_CLIENT_ID
        self._client = ServiceClient(
            base,
            headers={"Client-Id": client_id} if client_id else None,
            user_agent=user_agent,
            timeout=timeout,
            retries=retries,
            max_wait=max_wait,
            rate_limits={BUDGET_WINDOW: budget},
            max_concurrent=1,
            label="ROR",
        )
        self._replies = TimedReplies(
            cache,
            self.name,
            kind="ror",
            purpose="organization registry",
        )
        self.neighbor_records = neighbor_records
        # Records seen in this process, by id, most recent last.
        self._memo: OrderedDict[str, dict[str, Any]] = OrderedDict()
        # Organizations' names as relationships give them, by IRI, for
        # neighbors' stubs without a request each.
        self._related: dict[str, str] = {}

    def __repr__(self) -> str:  # never shows the client id
        return f"RorSource({self._client.base_url!r})"

    # ----------------------------------------------------------- lookups

    def resource(self, id: Resource | str) -> Resource:
        """An organization by ROR id, short form, or IRI; a Resource (a
        country, a kind) as it is."""
        if isinstance(id, Resource):
            return id
        text = str(id).strip()
        if text.startswith(("urn:", "http://", "https://")) and "ror.org/" not in text:
            return Resource(text)
        return ror_resource(text)

    def search(
        self,
        query: str,
        *,
        types: str | Sequence[str] | None = None,
        country: str | None = None,
        status: str | None = None,
        limit: int = PAGE_SIZE,
    ) -> list[Entity]:
        """Organizations whose names (or ids) match a short query, best
        first, as ROR's own search finds them: for names, not messy
        affiliation strings (use affiliation() for those). ROR's query
        syntax passes through: quotes find an exact phrase or id.

        types: ROR types ("education", "funder", ...). country: an ISO
        3166-1 alpha-2 code. status: "active", "inactive", or "withdrawn".
        limit: at most this many (ROR sends 20 a page; each page is a
        request)."""
        filters = []
        for kind in [types] if isinstance(types, str) else types or []:
            filters.append(f"types:{kind}")
        if country:
            filters.append(f"locations.geonames_details.country_code:{country.upper()}")
        if status:
            filters.append(f"status:{status}")
        found: list[Entity] = []
        page = 1
        while len(found) < limit:
            params = {"query": query, "page": str(page)}
            if filters:
                params["filter"] = ",".join(filters)
            reply = self._get_json("/organizations", params)
            items = reply.get("items") or []
            for record in items:
                self._remember(record)
                found.append(self._entity(record))
            total = int(reply.get("number_of_results") or 0)
            if not items or page * PAGE_SIZE >= total:
                break
            page += 1
        return found[:limit]

    def affiliation(self, text: str) -> list[RorMatch]:
        """ROR's candidates for an affiliation string as it appears in a
        paper ("Dept. of Physics, Univ. of Pisa, Largo Pontecorvo 3, Pisa,
        Italy"), most likely first. ROR advises a person review matches, and
        trusting chosen over score."""
        reply = self._get_json("/organizations", {"affiliation": text})
        matches = []
        for item in reply.get("items") or []:
            record = item.get("organization")
            if not record:
                continue
            self._remember(record)
            matches.append(
                RorMatch(
                    entity=self._entity(record),
                    score=float(item.get("score") or 0.0),
                    chosen=bool(item.get("chosen")),
                    matching_type=str(item.get("matching_type") or ""),
                    substring=str(item.get("substring") or ""),
                ),
            )
        return matches

    def match(self, text: str) -> Entity | None:
        """The organization ROR chooses for an affiliation string, or None
        when it isn't confident enough to choose one."""
        return next(
            (found.entity for found in self.affiliation(text) if found.chosen),
            None,
        )

    def lookup(self, external_id: str) -> list[Entity]:
        """Organizations holding an external id (an ISNI, a Crossref Funder
        ID, a Wikidata item, a GRID id): those whose records list it, not
        merely mention it."""
        wanted = _comparable(external_id)
        if not wanted:
            return []
        return [
            entity
            for entity in self.search(f'"{external_id.strip()}"', limit=PAGE_SIZE)
            if any(
                _comparable(value) == wanted
                for group in entity.raw.get("external_ids") or []
                for value in group.get("all") or []
            )
        ]

    # ----------------------------------------------------------- for pulls

    def fetch_entities(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[Entity]:
        found = []
        for resource in resources:
            record = self._record(resource)
            if record is not None:
                found.append(self._entity(record))
        return found

    def fetch_stubs(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[Stub]:
        stubs = []
        for resource in resources:
            if ror_id(resource) is not None:
                named = self._related.get(resource.iri)
                if named and not self.neighbor_records:
                    stubs.append(Stub(resource, labels={"": named}))
                    continue
                record = self._record(resource)
                if record is not None:
                    stubs.append(ror_entity(record).stub())
            elif is_place(resource):
                name = place_name(resource) or place_code(resource)
                stubs.append(Stub(resource, labels={"": name}))
            elif type_label(resource) is not None:
                stubs.append(Stub(resource, labels={"en": type_label(resource)}))
        return stubs

    def fetch_properties(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[PropertyInfo]:
        found = []
        for resource in resources:
            label = field_label(resource)
            if label is not None:
                found.append(PropertyInfo(resource, labels={"en": label}))
        return found

    def entity_to_cache(self, entity: Entity) -> Any:
        return entity.raw

    def entity_from_cache(self, data: Any) -> Entity:
        return self._entity(data)

    def same_as_of(self, entity: Entity) -> set[Resource]:
        """Its Wikidata items, and its English Wikipedia article's DBpedia
        resource."""
        found: set[Resource] = set()
        for statement in entity.statements(field("wikidata"), ranks="all"):
            item = str(statement.value).strip().upper()
            if re.fullmatch(r"Q\d+", item):
                found.add(Resource(WIKIDATA + item))
        for value in entity.values(field("wikipedia")):
            resource = dbpedia_of(str(value))
            if resource is not None:
                found.add(resource)
        return found

    # ----------------------------------------------------------- requests

    def _entity(self, record: Mapping[str, Any]) -> Entity:
        """A record as an Entity, noting the names its relationships give
        (for its neighbors' stubs)."""
        for relationship in record.get("relationships") or []:
            label = str(relationship.get("label") or "").strip()
            try:
                other = ror_resource(relationship.get("id", ""))
            except ValueError:
                continue
            if label:
                self._related.setdefault(other.iri, label)
        return ror_entity(record)

    def _record(self, resource: Resource) -> dict[str, Any] | None:
        """A record, from memory or ROR; None when ROR doesn't know it."""
        local = ror_id(resource)
        if local is None:
            return None
        if local in self._memo:
            self._memo.move_to_end(local)
            return self._memo[local]
        try:
            record = self._client.request(
                "GET",
                f"/organizations/{local}",
                use_cache=False,  # the source's cache holds entities
            )
        except ServiceError as error:
            if error.status == 404:
                return None
            raise
        self._remember(record)
        return record

    def _remember(self, record: Mapping[str, Any]) -> None:
        try:
            local = ror_id(ror_resource(record.get("id", "")))
        except ValueError:
            return
        self._memo[local] = dict(record)
        self._memo.move_to_end(local)
        while len(self._memo) > MEMO_SIZE:
            self._memo.popitem(last=False)

    def _get_json(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        """A search's or match's reply, cached for max_age (the client id is
        a header, so never part of the address or the key)."""
        address = f"{self._client.url(path)}?{urlencode(sorted(params.items()))}"

        def fetch() -> str:
            reply = self._client.request("GET", path, params=params, use_cache=False)
            return json.dumps(reply)

        return json.loads(self._replies.get(address, self.max_age, fetch))


def _comparable(value: Any) -> str:
    """An id as compared: case and spaces ignored (ISNIs come spaced)."""
    return re.sub(r"\s+", "", str(value or "")).upper()
