"""RDF sources' shared reading: profiles (which predicates mean label,
description, aliases, type, and sameAs at a source), and entities built from
a subject's triples through one, for SPARQL endpoints and linked data alike.

Triples are (predicate IRI, object term), terms as SPARQL JSON results write
them ({"type": "uri" | "literal" | "bnode", "value", "xml:lang",
"datatype"}), so every RDF source types values the same way
(remmi.knowledge.rdf) and caches them the same way.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from .model import Entity, Statement
from .rdf import RDF, term_value
from .values import MonolingualText, Resource, Value

RDFS = "http://www.w3.org/2000/01/rdf-schema#"
OWL = "http://www.w3.org/2002/07/owl#"
SKOS_NS = "http://www.w3.org/2004/02/skos/core#"
SCHEMA = "http://schema.org/"
DBO = "http://dbpedia.org/ontology/"
DBR = "http://dbpedia.org/resource/"


@dataclass(frozen=True)
class Profile:
    """Which predicates mean what at a source (each a tuple of IRIs, read in
    order): labels, descriptions, aliases, types, and sameAs links; the
    namespace bare names belong to ("Douglas_Adams" -> dbr:Douglas_Adams),
    and what a space in a bare name becomes (DBpedia: "_")."""

    labels: tuple[str, ...] = (RDFS + "label",)
    descriptions: tuple[str, ...] = (RDFS + "comment",)
    aliases: tuple[str, ...] = ()
    types: tuple[str, ...] = (RDF + "type",)
    same_as: tuple[str, ...] = (OWL + "sameAs",)
    namespace: str | None = None
    space: str | None = None
    never_fetch: frozenset[str] = field(default_factory=frozenset)

    def stub_predicates(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(self.labels + self.descriptions + self.types))


RDFS_PROFILE = Profile()
SKOS = Profile(
    labels=(SKOS_NS + "prefLabel", RDFS + "label"),
    descriptions=(SKOS_NS + "definition", SKOS_NS + "scopeNote"),
    aliases=(SKOS_NS + "altLabel",),
    types=(RDF + "type",),
    same_as=(SKOS_NS + "exactMatch", OWL + "sameAs"),
)
SCHEMA_ORG = Profile(
    labels=(SCHEMA + "name", RDFS + "label"),
    descriptions=(SCHEMA + "description",),
    aliases=(SCHEMA + "alternateName",),
    types=(RDF + "type",),
    same_as=(SCHEMA + "sameAs", OWL + "sameAs"),
)
DBPEDIA = Profile(
    labels=(RDFS + "label",),
    descriptions=(RDFS + "comment",),  # dbo:abstract is the long version
    aliases=(),
    types=(RDF + "type",),
    same_as=(OWL + "sameAs",),
    namespace=DBR,
    space="_",
    never_fetch=frozenset({OWL + "Thing"}),
)

FOAF = "http://xmlns.com/foaf/0.1/"
DCT = "http://purl.org/dc/terms/"

# Linked data from anywhere: the common vocabularies' predicates, the most
# specific first.
LINKED_DATA = Profile(
    labels=(
        SKOS_NS + "prefLabel",
        SCHEMA + "name",
        FOAF + "name",
        RDFS + "label",
        DCT + "title",
    ),
    descriptions=(
        SKOS_NS + "definition",
        SCHEMA + "description",
        DCT + "description",
        RDFS + "comment",
    ),
    aliases=(SKOS_NS + "altLabel", SCHEMA + "alternateName"),
    types=(RDF + "type",),
    same_as=(OWL + "sameAs", SKOS_NS + "exactMatch", SCHEMA + "sameAs"),
    never_fetch=frozenset({OWL + "Thing"}),
)


def entity_from_triples(
    resource: Resource,
    triples: Sequence[tuple[str, dict[str, Any]]],
    profile: Profile,
) -> Entity:
    """An Entity from its triples: every triple a statement (rank normal),
    labels and the rest read through the profile; raw keeps the triples, for
    the cache."""
    claims: dict[Resource, list[Statement]] = {}
    values: dict[str, list[Value]] = {}
    for predicate, term in triples:
        value = term_value(term)
        prop = Resource(predicate)
        claims.setdefault(prop, []).append(Statement(resource, prop, value))
        values.setdefault(predicate, []).append(value)
    labels, descriptions, aliases, types = read_profile(values, profile)
    return Entity(
        resource,
        labels=labels,
        descriptions=descriptions,
        aliases=aliases,
        types=types,
        claims=claims,
        raw={"iri": resource.iri, "triples": [list(pair) for pair in triples]},
    )


def read_profile(
    values: dict[str, list[Value]],
    profile: Profile,
) -> tuple[dict[str, str], dict[str, str], dict[str, list[str]], list[Resource]]:
    """Labels, descriptions, aliases (by language: "" for text without one),
    and types, through the profile, its predicates in order."""

    def texts(predicates: tuple[str, ...]) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for predicate in predicates:
            for value in values.get(predicate, []):
                if isinstance(value, MonolingualText):
                    found.setdefault(value.language, []).append(value.text)
                elif isinstance(value, str):
                    found.setdefault("", []).append(value)
        return found

    labels = {language: found[0] for language, found in texts(profile.labels).items()}
    descriptions = {
        language: found[0] for language, found in texts(profile.descriptions).items()
    }
    aliases = texts(profile.aliases)
    types = [
        value
        for predicate in profile.types
        for value in values.get(predicate, [])
        if isinstance(value, Resource)
    ]
    return labels, descriptions, aliases, list(dict.fromkeys(types))
