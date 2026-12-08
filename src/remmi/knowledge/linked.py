"""Linked data: any IRI with RDF behind it, dereferenced, as a knowledge
source.

    linked = LinkedDataSource(user_agent="my-app/1.0 (you@example.org)", cache=cache)
    pulled = linked.pull(["http://id.loc.gov/authorities/names/n80076765"])

Fetching an entity asks its IRI for N-Triples first (content negotiation,
following redirects such as 303 See Other), parsed natively, a line at a
time, without building a graph. Only for a server that can't send N-Triples
(Turtle, RDF/XML, JSON-LD) is rdflib used, if installed (remmi[rdf]), on
that one document. An entity is its document's triples with the entity as
subject, read through a profile (LINKED_DATA by default: SKOS, schema.org,
FOAF, RDFS, and Dublin Core's label and description predicates).

Fetching is crawling, so it's polite:
* robots.txt is read once per host and obeyed: a disallowed IRI is left
  unresolved, never fetched;
* at most one request a second to any host (min_interval), two at once;
* a document larger than max_bytes is skipped, not read;
* a full pull resolves fewer neighbors by default (100), since each is a
  request of its own; a hash IRI's document (vocab#term) is fetched once for
  every term in it.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from typing import Any
from urllib.parse import urldefrag, urlsplit

from ..client import ServiceClient, ServiceError
from ..robots import RobotsRules
from .model import Entity, PropertyInfo, Pulled, Stub
from .ntriples import parse_ntriples
from .rdf import term_value
from .source import KnowledgeSource
from .triples import LINKED_DATA, Profile, entity_from_triples, read_profile
from .values import Resource

logger = logging.getLogger("remmi.knowledge")

# N-Triples first: parsed natively. The rest need rdflib.
ACCEPT = (
    "application/n-triples, text/plain;q=0.9, text/turtle;q=0.5, "
    "application/ld+json;q=0.4, application/rdf+xml;q=0.3"
)
RDFLIB_FORMATS = {
    "text/turtle": "turtle",
    "application/x-turtle": "turtle",
    "application/ld+json": "json-ld",
    "application/json": "json-ld",
    "application/rdf+xml": "xml",
    "application/xml": "xml",
    "text/xml": "xml",
    "text/n3": "n3",
}


class LinkedDataSource(KnowledgeSource):
    """Any IRI with RDF behind it (see the module's notes).

    profile: which predicates mean what (LINKED_DATA by default). user_agent:
    your tool and how to reach you (robots.txt is read for it). cache,
    max_age: as for every source; documents are cached too. min_interval,
    max_concurrent: per host. max_bytes: the largest document read.
    retries, timeout, max_wait: as for remmi's ServiceClient."""

    name = "linked-data"

    def __init__(
        self,
        *,
        user_agent: str,
        profile: Profile = LINKED_DATA,
        cache: Any = None,
        max_age: float = 7 * 86400,
        min_interval: float = 1.0,
        max_concurrent: int = 2,
        max_bytes: int = 20_000_000,
        retries: int = 2,
        timeout: tuple[float, float] = (10.0, 60.0),
        max_wait: float = 120.0,
    ) -> None:
        if not user_agent or not user_agent.strip():
            raise ValueError(
                "linked data is crawled: give a User-Agent saying who you are"
            )
        super().__init__(cache=cache, max_age=max_age)
        self.profile = profile
        self.user_agent = user_agent
        self.max_bytes = max_bytes
        self.never_fetch = frozenset(Resource(iri) for iri in profile.never_fetch)
        self._client = ServiceClient(
            user_agent=user_agent,
            headers={"Accept": ACCEPT},
            retries=retries,
            timeout=timeout,
            max_wait=max_wait,
            min_interval=min_interval,
            max_concurrent=max_concurrent,
            label="linked data",
        )
        self._robots = RobotsRules(self._client, user_agent)
        self._documents: dict[str, list[tuple[str, str, dict[str, Any]]] | None] = {}

    def __repr__(self) -> str:
        return "LinkedDataSource()"

    def resource(self, id: Resource | str) -> Resource:
        if isinstance(id, Resource):
            return id
        id = id.strip()
        if not id.startswith(("http://", "https://")):
            raise ValueError(f"linked data needs an http(s) IRI: {id!r}")
        return Resource(id)

    def pull(
        self,
        ids: Iterable[Resource | str],
        *,
        depth: str = "full",
        languages: Sequence[str] = ("en",),
        max_per_property: int | None = 20,
        max_neighbors: int | None = 100,
        references: bool = True,
    ) -> Pulled:
        """As every source's pull, with smaller caps by default: each
        neighbor here is a request of its own, to whichever host it names."""
        self._documents = {}  # documents read once per pull (and cached)
        return super().pull(
            ids,
            depth=depth,
            languages=languages,
            max_per_property=max_per_property,
            max_neighbors=max_neighbors,
            references=references,
        )

    # ----------------------------------------------------------- fetching

    def fetch_entities(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[Entity]:
        entities = []
        for resource in resources:
            triples = self._about(resource, languages)
            if triples is not None:
                entities.append(entity_from_triples(resource, triples, self.profile))
        return entities

    def fetch_stubs(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[Stub]:
        stubs = []
        for resource in resources:
            triples = self._about(resource, languages)
            if triples is None:
                continue
            labels, descriptions, _, types = read_profile(
                _values(triples), self.profile
            )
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
        found = []
        for resource in resources:
            triples = self._about(resource, languages)
            if triples is not None:
                found.append(
                    PropertyInfo(
                        resource, labels=read_profile(_values(triples), self.profile)[0]
                    ),
                )
        return found

    def entity_to_cache(self, entity: Entity) -> Any:
        return entity.raw

    def entity_from_cache(self, data: Any) -> Entity:
        return entity_from_triples(
            Resource(data["iri"]),
            [(predicate, term) for predicate, term in data["triples"]],
            self.profile,
        )

    def same_as_of(self, entity: Entity) -> set[Resource]:
        return {
            statement.value
            for prop in self.profile.same_as
            for statement in entity.statements(prop)
            if isinstance(statement.value, Resource)
        }

    # ----------------------------------------------------------- documents

    def _about(
        self,
        resource: Resource,
        languages: Sequence[str],
    ) -> list[tuple[str, dict[str, Any]]] | None:
        """The (predicate, term) pairs a resource's document says about it,
        literals in the languages asked; None when it can't be read (not
        allowed by robots.txt, not found, not RDF, too large)."""
        document = self._document(urldefrag(resource.iri)[0])
        if document is None:
            return None
        wanted = {resource.iri, _other_scheme(resource.iri)}
        pairs = [
            (predicate, term)
            for subject, predicate, term in document
            if subject in wanted and _in_languages(term, languages)
        ]
        return pairs or None

    def _document(self, url: str) -> list[tuple[str, str, dict[str, Any]]] | None:
        """A document's triples: read once per pull, cached for max_age."""
        if url in self._documents:
            return self._documents[url]
        triples = None
        key = None
        if self.cache is not None:
            key = self.cache.key("GET", url, expect="linked-data")
            entry = self.cache.get(key)
            if (
                entry is not None
                and entry.get("stored", 0) >= self._clock() - self.max_age
            ):
                triples = (
                    [tuple(triple) for triple in entry["triples"]]
                    if entry["triples"] is not None
                    else None
                )
                self._documents[url] = triples
                return triples
        triples = self._fetch(url)
        if self.cache is not None:
            self.cache.put(
                key,
                {"stored": self._clock(), "triples": triples},
                endpoint=urlsplit(url).netloc,
                purpose="linked data",
            )
        self._documents[url] = triples
        return triples

    def _fetch(self, url: str) -> list[tuple[str, str, dict[str, Any]]] | None:
        if not self._allowed(url):
            logger.info("linked data: robots.txt disallows %s; left unresolved", url)
            return None
        try:
            response = self._client.request("GET", url, expect="response", retries=None)
        except ServiceError as error:
            if error.status in (404, 410, 406, 403):
                logger.info(
                    "linked data: %s: HTTP %s; left unresolved", url, error.status
                )
                return None
            raise
        content = response.content or b""
        if len(content) > self.max_bytes:
            logger.info(
                "linked data: %s is %d bytes, over max_bytes; skipped",
                url,
                len(content),
            )
            return None
        kind = (
            (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        )
        text = content.decode(response.encoding or "utf-8", errors="replace")
        base = getattr(response, "url", None) or url
        if kind in ("application/n-triples", "text/plain"):
            return list(parse_ntriples(text))
        if kind in RDFLIB_FORMATS:
            return _parse_with_rdflib(text, RDFLIB_FORMATS[kind], base)
        logger.info(
            "linked data: %s sent %s, not RDF; left unresolved", url, kind or "nothing"
        )
        return None

    def _allowed(self, url: str) -> bool:
        """Whether robots.txt lets this User-Agent fetch the URL (see
        remmi.robots)."""
        return self._robots.allowed(url)


def _parse_with_rdflib(
    text: str,
    format: str,
    base: str,
) -> list[tuple[str, str, dict[str, Any]]]:
    """A document in a format other than N-Triples, through rdflib (one
    document's graph, read and let go)."""
    try:
        import rdflib
    except ImportError as error:
        raise ServiceError(
            f"{base}: sent {format}, which needs rdflib: pip install 'remmi[rdf]' "
            "(N-Triples needs nothing)",
        ) from error
    graph = rdflib.Graph()
    graph.parse(data=text, format=format, publicID=base)
    triples = []
    for subject, predicate, obj in graph:
        if isinstance(subject, rdflib.BNode):
            subject_text = f"_:{subject}"
        else:
            subject_text = str(subject)
        triples.append((subject_text, str(predicate), _rdflib_term(obj, rdflib)))
    return triples


def _rdflib_term(node: Any, rdflib: Any) -> dict[str, Any]:
    if isinstance(node, rdflib.URIRef):
        return {"type": "uri", "value": str(node)}
    if isinstance(node, rdflib.BNode):
        return {"type": "bnode", "value": f"_:{node}"}
    term = {"type": "literal", "value": str(node)}
    if getattr(node, "language", None):
        term["xml:lang"] = node.language.lower()
    elif getattr(node, "datatype", None):
        term["datatype"] = str(node.datatype)
    return term


def _values(pairs: Sequence[tuple[str, dict[str, Any]]]) -> dict[str, list[Any]]:
    values: dict[str, list[Any]] = {}
    for predicate, term in pairs:
        values.setdefault(predicate, []).append(term_value(term))
    return values


def _in_languages(term: dict[str, Any], languages: Sequence[str]) -> bool:
    """Whether a term is kept: anything but a language-tagged literal, or one
    in a language asked (its base language: "en-GB" for "en")."""
    language = term.get("xml:lang")
    if not language or not languages:
        return True
    return language.split("-")[0] in {
        wanted.split("-")[0].lower() for wanted in languages
    }


def _other_scheme(iri: str) -> str:
    """The IRI with http and https swapped: documents often name their
    subject with the other."""
    if iri.startswith("https://"):
        return "http://" + iri[len("https://") :]
    if iri.startswith("http://"):
        return "https://" + iri[len("http://") :]
    return iri
