"""KnowledgeSource: what every knowledge source shares. A source says how to
fetch entities in full, stubs, and properties; this pulls with them: shallow
or full, a full pull's neighbors resolved shallow within caps, and each
entity cached on its own.

A full pull's neighbors are the resources its entities mention: statement
values first (preferred, then normal, then deprecated, each in the source's
order), then qualifier values, then the sources references cite. Two caps
bound them: max_per_property (distinct neighbors reached through any one
property) and max_neighbors (in all). Neighbors past a cap stay as Resources
without a stub, listed in Pulled.unresolved with counts by property, and
logged: never silently dropped. Statements are never capped.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from .model import RANKS, Entity, PropertyInfo, Pulled, Stub
from .values import Resource

logger = logging.getLogger("remmi.knowledge")

DEPTHS = ("full", "shallow")


class KnowledgeSource:
    """Base for knowledge sources. A source implements:

    * resource(id): a Resource for a short id, an IRI, or a Resource;
    * fetch_entities(resources, languages): Entities, in full;
    * fetch_stubs(resources, languages): Stubs;
    * fetch_properties(resources, languages): PropertyInfos;
    * same_as_of(entity): the entity's links to other sources (optional);
    * never_fetch: resources never worth a stub (calendars, say).

    Each fetch receives only what the cache doesn't hold, and returns what it
    found (missing entities are simply absent). cache: a remmi ResponseCache,
    holding each entity, stub, and property on its own for max_age seconds,
    so a batch fetches only what's new or stale.
    """

    name = "source"  # part of cache keys
    never_fetch: frozenset[Resource] = frozenset()

    def __init__(self, *, cache: Any = None, max_age: float = 7 * 86400) -> None:
        self.cache = cache
        self.max_age = max_age
        self._clock: Callable[[], float] = time.time  # injectable for tests

    # ----------------------------------------------------------- for sources

    def resource(self, id: Resource | str) -> Resource:
        return id if isinstance(id, Resource) else Resource(id)

    def fetch_entities(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[Entity]:
        raise NotImplementedError

    def fetch_stubs(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[Stub]:
        raise NotImplementedError

    def fetch_properties(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[PropertyInfo]:
        raise NotImplementedError

    def same_as_of(self, entity: Entity) -> set[Resource]:
        return set()

    # Entities, stubs, and properties as JSON-ready data and back, for the
    # cache. A source caching its own raw replies overrides these.
    def entity_to_cache(self, entity: Entity) -> Any:
        return None  # not cached unless the source says how

    def entity_from_cache(self, data: Any) -> Entity:
        raise NotImplementedError

    def stub_to_cache(self, stub: Stub) -> Any:
        return {
            "iri": stub.resource.iri,
            "labels": stub.labels,
            "descriptions": stub.descriptions,
            "types": [kind.iri for kind in stub.types],
        }

    def stub_from_cache(self, data: Any) -> Stub:
        return Stub(
            Resource(data["iri"]),
            labels=data["labels"],
            descriptions=data["descriptions"],
            types=tuple(Resource(iri) for iri in data["types"]),
        )

    def property_to_cache(self, info: PropertyInfo) -> Any:
        return {
            "iri": info.resource.iri,
            "labels": info.labels,
            "datatype": info.datatype,
        }

    def property_from_cache(self, data: Any) -> PropertyInfo:
        return PropertyInfo(
            Resource(data["iri"]),
            labels=data["labels"],
            datatype=data["datatype"],
        )

    # ----------------------------------------------------------- pulling

    def pull(
        self,
        ids: Iterable[Resource | str],
        *,
        depth: str = "full",
        languages: Sequence[str] = ("en",),
        max_per_property: int | None = 50,
        max_neighbors: int | None = 1000,
        references: bool = True,
    ) -> Pulled:
        """Pull entities (by short id, IRI, or Resource).

        depth: "full" (everything about them, and their neighbors shallow) or
        "shallow" (labels, descriptions, types). languages: those wanted for
        labels, descriptions, and aliases. max_per_property, max_neighbors:
        the caps on neighbors resolved (None: no cap). references: also
        resolve the sources references cite."""
        if depth not in DEPTHS:
            raise ValueError(f"depth: one of {DEPTHS}")
        languages = tuple(languages)
        wanted = list(dict.fromkeys(self.resource(id) for id in ids))
        pulled = Pulled(resolve=self.resource, same_as_of=self.same_as_of)
        if depth == "shallow":
            for stub in self._cached("stub", wanted, languages, self.fetch_stubs):
                pulled.stubs[stub.resource] = stub
            return pulled
        for entity in self._cached("entity", wanted, languages, self.fetch_entities):
            pulled.entities[entity.resource] = entity
        chosen, unresolved = neighbors(
            list(pulled.entities.values()),
            max_per_property=max_per_property,
            max_neighbors=max_neighbors,
            references=references,
            skip=set(pulled.entities) | set(self.never_fetch),
        )
        for stub in self._cached("stub", chosen, languages, self.fetch_stubs):
            pulled.stubs[stub.resource] = stub
        pulled.unresolved = [resource for resource, _ in unresolved]
        for _, through in unresolved:
            pulled.unresolved_by_property[through] = (
                pulled.unresolved_by_property.get(through, 0) + 1
            )
        if unresolved:
            counts = sorted(
                pulled.unresolved_by_property.items(),
                key=lambda pair: -pair[1],
            )
            logger.info(
                "%s: %d neighbors left unresolved by the caps (%s)",
                self.name,
                len(unresolved),
                ", ".join(f"{prop.id}: {count}" for prop, count in counts[:5]),
            )
        used = used_properties(pulled.entities.values())
        for info in self._cached("property", used, languages, self.fetch_properties):
            pulled.properties[info.resource] = info
        return pulled

    # ----------------------------------------------------------- caching

    def _cached(
        self,
        kind: str,
        resources: Sequence[Resource],
        languages: tuple[str, ...],
        fetch: Callable[[Sequence[Resource], Sequence[str]], list[Any]],
    ) -> list[Any]:
        """Each resource's entity, stub, or property: from the cache when
        held and fresh, else fetched (only those), and cached. In the order
        asked; resources the source doesn't know are left out, and cached as
        unknown too, so they aren't asked for again until stale."""
        if not resources:
            return []
        to_cache, from_cache = self._codec(kind)
        keys = (
            {resource: self._key(kind, resource, languages) for resource in resources}
            if self.cache is not None
            else {}
        )
        held: dict[Resource, Any] = {}
        unknown: set[Resource] = set()  # known not to be there
        if self.cache is not None:
            found = self.cache.get_many(keys.values())
            oldest = self._clock() - self.max_age
            for resource, key in keys.items():
                entry = found.get(key)
                if entry is None or entry.get("stored", 0) < oldest:
                    continue
                if entry.get("unknown"):
                    unknown.add(resource)
                else:
                    held[resource] = from_cache(entry["data"])
        missing = [
            resource
            for resource in resources
            if resource not in held and resource not in unknown
        ]
        fetched = (
            {item.resource: item for item in fetch(missing, languages)}
            if missing
            else {}
        )
        if self.cache is not None and missing:
            now = self._clock()
            entries = {}
            for resource, item in fetched.items():
                data = to_cache(item)
                if data is not None and resource in keys:
                    entries[keys[resource]] = {"stored": now, "data": data}
            for resource in missing:  # asked, and not there
                if resource not in fetched:
                    entries[keys[resource]] = {"stored": now, "unknown": True}
            if entries:
                self.cache.put_many(
                    entries, endpoint=self.name, purpose=f"knowledge {kind}"
                )
        return [
            held.get(resource) or fetched[resource]
            for resource in resources
            if resource in held or resource in fetched
        ]

    def _codec(self, kind: str) -> tuple[Callable[[Any], Any], Callable[[Any], Any]]:
        return {
            "entity": (self.entity_to_cache, self.entity_from_cache),
            "stub": (self.stub_to_cache, self.stub_from_cache),
            "property": (self.property_to_cache, self.property_from_cache),
        }[kind]

    def _key(self, kind: str, resource: Resource, languages: tuple[str, ...]) -> str:
        return self.cache.key(
            "KNOWLEDGE",
            f"{self.name}/{kind}",
            json={"iri": resource.iri, "languages": list(languages)},
        )


def neighbors(
    entities: Sequence[Entity],
    *,
    max_per_property: int | None,
    max_neighbors: int | None,
    references: bool = True,
    skip: set[Resource] | None = None,
) -> tuple[list[Resource], list[tuple[Resource, Resource]]]:
    """The resources entities mention, in priority order (see the module's
    notes), split into those within the caps and those past them (each with
    the property it was first reached through). Resources in skip (those
    pulled in full, those never fetched) are left out of both."""
    skip = skip or set()
    order: list[tuple[Resource, Resource]] = []  # (neighbor, through property)
    seen: set[Resource] = set()

    def note(value: Any, through: Resource) -> None:
        if isinstance(value, Resource) and value not in skip and value not in seen:
            seen.add(value)
            order.append((value, through))
        unit = getattr(value, "unit", None) or getattr(value, "globe", None)
        if isinstance(unit, Resource) and unit not in skip and unit not in seen:
            seen.add(unit)
            order.append((unit, through))

    for rank in RANKS:  # statement values, by rank
        for entity in entities:
            for statements in entity.claims.values():
                for statement in statements:
                    if statement.rank == rank:
                        note(statement.value, statement.property)
    for entity in entities:  # qualifier values
        for statement in entity.statements(ranks="all"):
            for prop, value in statement.qualifiers:
                note(value, prop)
    if references:  # what references cite
        for entity in entities:
            for statement in entity.statements(ranks="all"):
                for reference in statement.references:
                    for prop, value in reference.snaks:
                        note(value, prop)
    for entity in entities:  # types last: most are already statement values
        for kind in entity.types:
            note(kind, Resource("http://www.w3.org/1999/02/22-rdf-syntax-ns#type"))

    chosen: list[Resource] = []
    over: list[tuple[Resource, Resource]] = []
    per_property: dict[Resource, int] = {}
    for resource, through in order:
        within_property = (
            max_per_property is None or per_property.get(through, 0) < max_per_property
        )
        within_total = max_neighbors is None or len(chosen) < max_neighbors
        if within_property and within_total:
            chosen.append(resource)
            per_property[through] = per_property.get(through, 0) + 1
        else:
            over.append((resource, through))
    return chosen, over


def used_properties(entities: Iterable[Entity]) -> list[Resource]:
    """Every property entities use: in statements, qualifiers, and references."""
    used: dict[Resource, None] = {}
    for entity in entities:
        for statement in entity.statements(ranks="all"):
            used[statement.property] = None
            for prop, _ in statement.qualifiers:
                used[prop] = None
            for reference in statement.references:
                for prop, _ in reference.snaks:
                    used[prop] = None
    return list(used)
