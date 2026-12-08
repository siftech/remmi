"""Any SPARQL endpoint as a knowledge source, with a profile saying which
predicates mean label, description, aliases, type, and sameAs there; and a
DBpedia preset.

    dbpedia = SparqlSource.dbpedia(user_agent="my-app/1.0 (you@example.org)")
    pulled = dbpedia.pull(["Douglas_Adams"])   # or "dbr:Douglas_Adams", or an IRI

    getty = SparqlSource("https://vocab.getty.edu/sparql", profile=SKOS, user_agent=...)

An entity in full is every triple with it as subject (literals only in the
languages asked, or without a language), each as a Statement of rank
"normal" without qualifiers or references, as RDF has none. Its labels,
descriptions, aliases, and types are read from those triples through the
profile. Stubs and properties are one small query per batch, for the
profile's predicates alone.

Endpoints cap how many rows a query returns (DBpedia's: 10,000). A batch
reaching the cap is split and asked again; one entity reaching it alone is
read in pages, so nothing is cut off silently.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from ..client import ServiceClient, batched
from .model import Entity, PropertyInfo, Stub
from .rdf import bindings, term_value
from .source import KnowledgeSource
from .triples import (  # noqa: F401  (profiles, from here as before)
    DBPEDIA,
    RDFS_PROFILE,
    SCHEMA_ORG,
    SKOS,
    Profile,
    entity_from_triples,
    read_profile,
)
from .values import PREFIXES, Resource, Value

logger = logging.getLogger("remmi.knowledge")

# IRIREF can't hold these (SPARQL 1.1, 19.8): they're percent-encoded.
_NOT_IN_IRI = '<>"{}|^`\\ '


class SparqlSource(KnowledgeSource):
    """A SPARQL endpoint as a knowledge source (see the module's notes).

    endpoint: the query URL. profile: which predicates mean what (Profile;
    RDFS_PROFILE, SKOS, SCHEMA_ORG, DBPEDIA). user_agent: your tool and how
    to reach you (public endpoints ask for one). batch: entities per query;
    max_rows: the endpoint's cap on rows per query. max_concurrent,
    min_interval, retries, timeout, max_wait: politeness and patience, as for
    remmi's ServiceClient. method: "POST" (most endpoints) or "GET". name:
    this source's name in cache keys and logs."""

    def __init__(
        self,
        endpoint: str,
        *,
        profile: Profile = RDFS_PROFILE,
        user_agent: str | None = None,
        cache: Any = None,
        max_age: float = 7 * 86400,
        batch: int = 20,
        max_rows: int = 10_000,
        max_concurrent: int | None = 2,
        min_interval: float | None = None,
        retries: int = 3,
        timeout: tuple[float, float] = (10.0, 120.0),
        max_wait: float = 120.0,
        method: str = "POST",
        name: str | None = None,
    ) -> None:
        super().__init__(cache=cache, max_age=max_age)
        self.endpoint = endpoint
        self.profile = profile
        self.batch = batch
        self.max_rows = max_rows
        self.method = method.upper()
        self.name = name or endpoint
        self.never_fetch = frozenset(Resource(iri) for iri in profile.never_fetch)
        self._client = ServiceClient(
            endpoint,
            user_agent=user_agent,
            headers={"Accept": "application/sparql-results+json"},
            retries=retries,
            timeout=timeout,
            max_wait=max_wait,
            max_concurrent=max_concurrent,
            min_interval=min_interval,
            label=f"SPARQL {endpoint}",
        )

    @classmethod
    def dbpedia(cls, *, user_agent: str, **options: Any) -> SparqlSource:
        """DBpedia's public endpoint, with its profile ("Douglas_Adams",
        "dbr:Douglas_Adams", or "Douglas Adams" all name one resource)."""
        options.setdefault("name", "dbpedia")
        return cls(
            "https://dbpedia.org/sparql",
            profile=DBPEDIA,
            user_agent=user_agent,
            **options,
        )

    def __repr__(self) -> str:
        return f"SparqlSource({self.endpoint!r})"

    # ----------------------------------------------------------- ids

    def resource(self, id: Resource | str) -> Resource:
        """A Resource for an IRI, a prefixed name ("dbr:Douglas_Adams"), or
        a bare name in the profile's namespace ("Douglas_Adams")."""
        if isinstance(id, Resource):
            return id
        id = id.strip()
        if id.startswith(("http://", "https://", "urn:")):
            return Resource(id)
        prefix, colon, local = id.partition(":")
        if colon:
            for namespace, known in PREFIXES.items():
                if known == prefix + ":":
                    return Resource(namespace + local)
        if self.profile.namespace and not colon:
            name = id.replace(" ", self.profile.space) if self.profile.space else id
            return Resource(self.profile.namespace + name)
        raise ValueError(f"not an IRI or a name {self.name} knows: {id!r}")

    # ----------------------------------------------------------- fetching

    def fetch_entities(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[Entity]:
        triples: dict[Resource, list[tuple[str, dict[str, Any]]]] = {}
        for batch in batched(list(resources), self.batch):
            for subject, predicate, term in self._triples(batch, None, languages):
                triples.setdefault(subject, []).append((predicate, term))
        return [
            self._entity(resource, triples[resource])
            for resource in resources
            if resource in triples
        ]

    def fetch_stubs(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[Stub]:
        found = self._described(resources, self.profile.stub_predicates(), languages)
        stubs = []
        for resource, values in found.items():
            labels, descriptions, _, types = self._read(values)
            stubs.append(
                Stub(
                    resource,
                    labels=labels,
                    descriptions=descriptions,
                    types=tuple(types),
                ),
            )
        return stubs

    def fetch_properties(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[PropertyInfo]:
        found = self._described(resources, self.profile.labels, languages)
        return [
            PropertyInfo(resource, labels=self._read(values)[0])
            for resource, values in found.items()
        ]

    def entity_to_cache(self, entity: Entity) -> Any:
        return entity.raw  # {"iri", "triples": [[predicate, term], ...]}

    def entity_from_cache(self, data: Any) -> Entity:
        return self._entity(
            Resource(data["iri"]),
            [(predicate, term) for predicate, term in data["triples"]],
        )

    def same_as_of(self, entity: Entity) -> set[Resource]:
        return {
            statement.value
            for prop in self.profile.same_as
            for statement in entity.statements(prop)
            if isinstance(statement.value, Resource)
        }

    def sparql(self, query: str) -> list[dict[str, Value]]:
        """A query's rows, each {variable: typed value} (remmi.knowledge.rdf)."""
        return bindings(self._ask(query))

    def _entity(
        self,
        resource: Resource,
        triples: list[tuple[str, dict[str, Any]]],
    ) -> Entity:
        return entity_from_triples(resource, triples, self.profile)

    def _read(
        self,
        values: dict[str, list[Value]],
    ) -> tuple[dict[str, str], dict[str, str], dict[str, list[str]], list[Resource]]:
        return read_profile(values, self.profile)

    # ----------------------------------------------------------- queries

    def _described(
        self,
        resources: Sequence[Resource],
        predicates: Sequence[str],
        languages: Sequence[str],
    ) -> dict[Resource, dict[str, list[Value]]]:
        """Each resource's values of the predicates, by predicate."""
        found: dict[Resource, dict[str, list[Value]]] = {}
        for batch in batched(list(resources), self.batch * 5):
            for subject, predicate, term in self._triples(batch, predicates, languages):
                found.setdefault(subject, {}).setdefault(predicate, []).append(
                    term_value(term),
                )
        return found

    def _triples(
        self,
        subjects: Sequence[Resource],
        predicates: Sequence[str] | None,
        languages: Sequence[str],
    ) -> list[tuple[Resource, str, dict[str, Any]]]:
        """(subject, predicate, object term) for the subjects (and the
        predicates, when given), literals in the languages asked. A batch
        reaching the endpoint's row cap is split and asked again; one subject
        reaching it alone is read in pages."""
        query = _triples_query(subjects, predicates, languages)
        rows = self._ask(query)["results"]["bindings"]
        if len(rows) < self.max_rows:
            return [_triple(row) for row in rows]
        if len(subjects) > 1:
            half = len(subjects) // 2
            return self._triples(
                subjects[:half], predicates, languages
            ) + self._triples(
                subjects[half:],
                predicates,
                languages,
            )
        logger.info(
            "%s: %s has %d+ triples; reading them in pages",
            self.name,
            subjects[0].id,
            self.max_rows,
        )
        found, offset = [], 0
        while True:
            page = self._ask(
                f"{query} ORDER BY ?p ?o LIMIT {self.max_rows} OFFSET {offset}",
            )["results"]["bindings"]
            found += [_triple(row) for row in page]
            if len(page) < self.max_rows:
                return found
            offset += self.max_rows

    def _ask(self, query: str) -> dict[str, Any]:
        if self.method == "GET":
            return self._client.request(
                "GET", "", params={"query": query}, use_cache=False
            )
        return self._client.request("POST", "", data={"query": query}, use_cache=False)


def _triples_query(
    subjects: Sequence[Resource],
    predicates: Sequence[str] | None,
    languages: Sequence[str],
) -> str:
    """SELECT ?s ?p ?o for the subjects (and predicates), keeping literals
    without a language or in one asked."""
    values = " ".join(_iri(subject.iri) for subject in subjects)
    query = f"SELECT ?s ?p ?o WHERE {{ VALUES ?s {{ {values} }} "
    if predicates:
        query += (
            f"VALUES ?p {{ {' '.join(_iri(predicate) for predicate in predicates)} }} "
        )
    query += "?s ?p ?o . "
    if languages:
        wanted = " || ".join(
            f'langMatches(lang(?o), "{_language(language)}")' for language in languages
        )
        query += f'FILTER(!isLiteral(?o) || lang(?o) = "" || {wanted}) '
    return query + "}"


def _triple(row: dict[str, Any]) -> tuple[Resource, str, dict[str, Any]]:
    return Resource(row["s"]["value"]), row["p"]["value"], row["o"]


def _iri(iri: str) -> str:
    """An IRI for a query, with the characters IRIREF can't hold
    percent-encoded (so a name can't break out of its brackets)."""
    safe = "".join(
        (
            f"%{ord(character):02X}"
            if character in _NOT_IN_IRI or ord(character) < 0x20
            else character
        )
        for character in iri
    )
    return f"<{safe}>"


def _language(language: str) -> str:
    """A language tag for a query: letters, digits, and hyphens only."""
    cleaned = "".join(
        character for character in language if character.isalnum() or character == "-"
    )
    if not cleaned:
        raise ValueError(f"not a language tag: {language!r}")
    return cleaned
