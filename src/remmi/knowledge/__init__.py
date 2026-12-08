"""Knowledge sources: entities from Wikidata, SPARQL endpoints, linked data,
and space catalogs, in one shape (see docs/KNOWLEDGE.md).

    from remmi.knowledge import Resource, Time, Quantity
    pulled = source.pull(["Q42"], depth="full")
    for statement in pulled.statements():
        match statement.value:
            case Resource(iri=target): ...
            case Time() as moment: ...
"""

from .linked import LinkedDataSource
from .model import (
    RANKS,
    Entity,
    PropertyInfo,
    Pulled,
    Reference,
    Statement,
    Stub,
    best_rank,
)
from .ntriples import parse_ntriples
from .source import KnowledgeSource
from .sparql import SparqlSource
from .triples import DBPEDIA, LINKED_DATA, RDFS_PROFILE, SCHEMA_ORG, SKOS, Profile
from .values import (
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
    register_prefix,
)
from .wikidata import WikidataSource

__all__ = [
    "DBPEDIA",
    "PRECISIONS",
    "RANKS",
    "RDFS_PROFILE",
    "SCHEMA_ORG",
    "SKOS",
    "CommonsMedia",
    "Coordinate",
    "Entity",
    "ExternalId",
    "KnowledgeSource",
    "LINKED_DATA",
    "LinkedDataSource",
    "Literal",
    "MonolingualText",
    "NoValue",
    "Profile",
    "PropertyInfo",
    "Pulled",
    "Quantity",
    "Reference",
    "Resource",
    "SomeValue",
    "SparqlSource",
    "Statement",
    "Stub",
    "Time",
    "Url",
    "Value",
    "WikidataSource",
    "best_rank",
    "parse_ntriples",
    "register_prefix",
]
