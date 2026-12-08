"""What a pull from a knowledge source returns: entities (pulled in full),
stubs (their neighbors, pulled shallow), the properties used, and what the
caps left unresolved. The same shapes from every source.

    pulled = wikidata.pull(["Q42"])
    adams = pulled.entity("Q42")
    for statement in adams.statements("P69"):  # educated at, best rank
        school = pulled.stub(statement.value)  # label, description, types
        for reference in statement.references:
            source = pulled.stub(reference.value("P248"))  # stated in
    pulled.statements_frame()  # every statement, one row each (pandas)
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from .values import Resource, Value

RANKS = ("preferred", "normal", "deprecated")

Snak = tuple[Resource, Value]  # a property and its value (a qualifier, say)


@dataclass(frozen=True)
class Reference:
    """One source backing a statement: property-value pairs (stated in,
    reference URL, retrieved on), as typed values."""

    snaks: tuple[Snak, ...] = ()

    def values(self, property: Resource | str) -> list[Value]:
        """This reference's values for a property (by Resource, IRI, or
        short id: "P248")."""
        return [value for prop, value in self.snaks if _same(prop, property)]

    def value(self, property: Resource | str) -> Value | None:
        """Its first value for a property, or None."""
        found = self.values(property)
        return found[0] if found else None


@dataclass(frozen=True)
class Statement:
    """subject's property is value, with how much the source stands by it
    (rank: preferred, normal, or deprecated), qualifiers refining it ("from
    1974 to 1977"), and the references backing it. Sources without ranks or
    qualifiers (most RDF) give rank "normal" and none."""

    subject: Resource
    property: Resource
    value: Value
    rank: str = "normal"
    qualifiers: tuple[Snak, ...] = ()
    references: tuple[Reference, ...] = ()
    id: str | None = None  # the source's own id, to update rather than reload

    def qualifier_values(self, property: Resource | str) -> list[Value]:
        return [value for prop, value in self.qualifiers if _same(prop, property)]

    def qualifier(self, property: Resource | str) -> Value | None:
        """The first value of a qualifier ("P580": start time), or None."""
        found = self.qualifier_values(property)
        return found[0] if found else None


def best_rank(statements: Iterable[Statement]) -> list[Statement]:
    """What a source asserts: its preferred statements if any, else its
    normal ones; never deprecated ones (Wikidata's "truthy" statements, SPARQL's
    wdt: values)."""
    statements = list(statements)
    preferred = [statement for statement in statements if statement.rank == "preferred"]
    if preferred:
        return preferred
    return [statement for statement in statements if statement.rank == "normal"]


@dataclass
class Entity:
    """An entity pulled in full: its labels, descriptions, and aliases (by
    language), its types, every statement at every rank, its links to other
    sites, its revision (to tell what changed since), and the source's own
    data as it was sent (raw)."""

    resource: Resource
    labels: dict[str, str] = field(default_factory=dict)
    descriptions: dict[str, str] = field(default_factory=dict)
    aliases: dict[str, list[str]] = field(default_factory=dict)
    types: list[Resource] = field(default_factory=list)
    claims: dict[Resource, list[Statement]] = field(default_factory=dict)
    sitelinks: dict[str, str] = field(default_factory=dict)
    revision: str | None = None
    modified: str | None = None
    raw: Any = None

    @property
    def id(self) -> str:
        return self.resource.id

    def label(self, language: str = "en") -> str | None:
        """Its label in `language`, else in English, else in any language."""
        return _in_language(self.labels, language)

    def description(self, language: str = "en") -> str | None:
        return _in_language(self.descriptions, language)

    def properties(self) -> list[Resource]:
        """The properties it has statements for, in the source's order."""
        return list(self.claims)

    def statements(
        self,
        property: Resource | str | None = None,
        *,
        ranks: str = "best",
    ) -> list[Statement]:
        """Its statements for one property (all properties without one).
        ranks: "best" (what the source asserts: see best_rank), "all", or
        one rank ("deprecated")."""
        if property is None:
            groups = list(self.claims.values())
        else:
            groups = [
                statements
                for prop, statements in self.claims.items()
                if _same(prop, property)
            ]
        found = []
        for statements in groups:
            if ranks == "best":
                found += best_rank(statements)
            elif ranks == "all":
                found += statements
            elif ranks in RANKS:
                found += [
                    statement for statement in statements if statement.rank == ranks
                ]
            else:
                raise ValueError(f"ranks: 'best', 'all', or one of {RANKS}")
        return found

    def values(self, property: Resource | str) -> list[Value]:
        """Its best-rank values for a property."""
        return [statement.value for statement in self.statements(property)]

    def value(self, property: Resource | str) -> Value | None:
        """Its first best-rank value for a property, or None."""
        found = self.values(property)
        return found[0] if found else None

    def stub(self) -> Stub:
        """This entity as a stub (as its neighbors see it)."""
        return Stub(
            self.resource,
            labels=dict(self.labels),
            descriptions=dict(self.descriptions),
            types=tuple(self.types),
        )


@dataclass(frozen=True)
class Stub:
    """An entity pulled shallow: who it is (labels, descriptions) and what
    it is (types), without its statements. Its labels and descriptions are
    in the languages pulled."""

    resource: Resource
    labels: dict[str, str] = field(default_factory=dict, hash=False, compare=False)
    descriptions: dict[str, str] = field(
        default_factory=dict, hash=False, compare=False
    )
    types: tuple[Resource, ...] = ()

    @property
    def id(self) -> str:
        return self.resource.id

    def label(self, language: str = "en") -> str | None:
        return _in_language(self.labels, language)

    def description(self, language: str = "en") -> str | None:
        return _in_language(self.descriptions, language)


@dataclass(frozen=True)
class PropertyInfo:
    """A property used in a pull: its labels (for naming edges) and its
    datatype (Wikidata's: "wikibase-item", "time", "external-id", ...;
    None where the source doesn't say)."""

    resource: Resource
    labels: dict[str, str] = field(default_factory=dict, hash=False, compare=False)
    datatype: str | None = None

    @property
    def id(self) -> str:
        return self.resource.id

    def label(self, language: str = "en") -> str | None:
        return _in_language(self.labels, language)


@dataclass
class Pulled:
    """A pull's results: the entities pulled in full (entity), their
    neighbors pulled shallow (stub), the properties used (property), and
    the neighbors the caps left unresolved (unresolved, with counts by the
    property each was reached through in unresolved_by_property).

    resolve turns what a caller has (a short id, an IRI, a Resource) into
    the source's Resource; same_as_of gives an entity's links to other
    sources (see same_as)."""

    entities: dict[Resource, Entity] = field(default_factory=dict)
    stubs: dict[Resource, Stub] = field(default_factory=dict)
    properties: dict[Resource, PropertyInfo] = field(default_factory=dict)
    unresolved: list[Resource] = field(default_factory=list)
    unresolved_by_property: dict[Resource, int] = field(default_factory=dict)
    resolve: Callable[[Resource | str], Resource] = Resource
    same_as_of: Callable[[Entity], set[Resource]] | None = None

    def entity(self, id: Resource | str) -> Entity:
        """An entity pulled in full, by short id, IRI, or Resource
        (KeyError for one that wasn't)."""
        resource = self.resolve(id)
        if resource not in self.entities:
            raise KeyError(f"{resource} wasn't pulled in full")
        return self.entities[resource]

    def stub(self, value: Resource | str | Any) -> Stub | None:
        """Who a resource is (label, description, types): from its stub, or
        from its full entity when it was pulled in full. None for one left
        unresolved, and for values that aren't resources."""
        resource = self._resource(value)
        if resource is None:
            return None
        if resource in self.entities:
            return self.entities[resource].stub()
        return self.stubs.get(resource)

    def property(self, id: Resource | str) -> PropertyInfo | None:
        resource = self._resource(id)
        return None if resource is None else self.properties.get(resource)

    def label(self, value: Resource | str | Any, language: str = "en") -> str | None:
        """A resource's label, from wherever the pull has it; None otherwise
        (and for values that aren't resources)."""
        resource = self._resource(value)
        if resource is not None and resource in self.properties:
            return self.properties[resource].label(language)
        stub = self.stub(value)
        return stub.label(language) if stub is not None else None

    def _resource(self, value: Any) -> Resource | None:
        """The source's Resource for a value naming one; None for anything
        else (a number, plain text the source can't read as an id)."""
        if isinstance(value, Resource):
            return value
        if not isinstance(value, (str, int)):
            return None
        try:
            return self.resolve(value)
        except ValueError:
            return None

    def same_as(self, entity: Entity | Resource | str) -> set[Resource]:
        """The same thing in other sources, from links the pull already has
        (Wikidata's external ids and sitelinks, owl:sameAs): never more
        requests. Empty when the source knows none."""
        if not isinstance(entity, Entity):
            entity = self.entity(entity)
        return set() if self.same_as_of is None else self.same_as_of(entity)

    def statements(self, *, ranks: str = "all") -> Iterator[Statement]:
        """Every statement of every entity pulled in full, at the ranks
        asked ("all" by default: a graph keeps ranks as data)."""
        for entity in self.entities.values():
            yield from entity.statements(ranks=ranks)

    def statements_frame(self, *, ranks: str = "all", language: str = "en") -> Any:
        """One row per statement (pandas): subject, property, statement id,
        rank, the value (as the typed value), its type's name, its short
        form, and the subject's, property's, and value's labels where the
        pull has them."""
        pandas = _pandas()
        rows = []
        for statement in self.statements(ranks=ranks):
            value = statement.value
            rows.append(
                {
                    "subject": statement.subject.id,
                    "subject_label": self.label(statement.subject, language),
                    "property": statement.property.id,
                    "property_label": self.label(statement.property, language),
                    "statement_id": statement.id,
                    "rank": statement.rank,
                    "value": value,
                    "value_type": type(value).__name__,
                    "value_text": str(value),
                    "value_label": _label_of(self, value, language),
                    "qualifiers": len(statement.qualifiers),
                    "references": len(statement.references),
                },
            )
        return pandas.DataFrame(rows, columns=_STATEMENT_COLUMNS)

    def qualifiers_frame(self, *, ranks: str = "all", language: str = "en") -> Any:
        """One row per qualifier (pandas), keyed by statement id: the
        statement's subject and property, the qualifier's property and
        value (typed, its type's name, its short form), and labels."""
        pandas = _pandas()
        rows = []
        for statement in self.statements(ranks=ranks):
            for prop, value in statement.qualifiers:
                rows.append(
                    {
                        "statement_id": statement.id,
                        "subject": statement.subject.id,
                        "property": statement.property.id,
                        "qualifier": prop.id,
                        "qualifier_label": self.label(prop, language),
                        "value": value,
                        "value_type": type(value).__name__,
                        "value_text": str(value),
                        "value_label": _label_of(self, value, language),
                    },
                )
        return pandas.DataFrame(rows, columns=_QUALIFIER_COLUMNS)


_STATEMENT_COLUMNS = [
    "subject",
    "subject_label",
    "property",
    "property_label",
    "statement_id",
    "rank",
    "value",
    "value_type",
    "value_text",
    "value_label",
    "qualifiers",
    "references",
]
_QUALIFIER_COLUMNS = [
    "statement_id",
    "subject",
    "property",
    "qualifier",
    "qualifier_label",
    "value",
    "value_type",
    "value_text",
    "value_label",
]


def _label_of(pulled: Pulled, value: Any, language: str) -> str | None:
    """A value's label in a frame: for resources only (plain text that
    happens to look like an id is a value, not a reference)."""
    return pulled.label(value, language) if isinstance(value, Resource) else None


def _same(resource: Resource, wanted: Resource | str) -> bool:
    """Whether a resource is the one wanted: by Resource, IRI, or short id."""
    if isinstance(wanted, Resource):
        return resource == wanted
    return wanted in (resource.iri, resource.id)


def _in_language(texts: dict[str, str], language: str) -> str | None:
    """Text in a language, else English, else any; None without any."""
    for wanted in (language, "en"):
        if wanted in texts:
            return texts[wanted]
    return next(iter(texts.values()), None)


def _pandas() -> Any:
    try:
        import pandas
    except ImportError as error:
        raise ImportError(
            "frames need pandas (pip install 'remmi[frames]'); the rest of a "
            "pull doesn't",
        ) from error
    return pandas
