"""What remmi's space catalogs share: replies cached as long as their data
stays current, CSV replies as DataFrames, and catalog (SATCAT) records as
knowledge-source entities named the same way by every catalog.

Names (IRIs), source-neutral so Space-Track, CelesTrak, and Wikidata name
one object one way:

    urn:norad:25544               the object, by its NORAD catalog number
    urn:remmi:space:name, ...     catalog fields, as properties
    urn:remmi:space:country:US    an owner (the catalogs' SPADOC codes)
    urn:remmi:space:site:TYMSC    a launch site (the catalogs' codes)

Amounts carry Wikidata's units (kilometre, minute, degree), so they compare
with Wikidata's own.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from ..cache import TimedReplies  # noqa: F401  (shared; also imported from here)
from ..knowledge.model import Entity, PropertyInfo, Statement, Stub
from ..knowledge.source import KnowledgeSource
from ..knowledge.values import ExternalId, Quantity, Resource, Time, Value

NORAD = "urn:norad:"
SPACE = "urn:remmi:space:"
COUNTRY = SPACE + "country:"
SITE = SPACE + "site:"

WIKIDATA = "http://www.wikidata.org/entity/"
KILOMETRE = Resource(WIKIDATA + "Q828224")
MINUTE = Resource(WIKIDATA + "Q7727")
DEGREE = Resource(WIKIDATA + "Q28390")
SQUARE_METRE = Resource(WIKIDATA + "Q25343")

# CelesTrak's object types, in Space-Track's words, so both read alike.
OBJECT_TYPES = {
    "PAY": "PAYLOAD",
    "R/B": "ROCKET BODY",
    "DEB": "DEBRIS",
    "UNK": "UNKNOWN",
}

# Catalog fields as properties: (name, label, the catalogs' column names,
# kind). Space-Track's and CelesTrak's columns differ; either fills a field.
FIELDS = (
    ("name", "name", ("OBJECT_NAME", "SATNAME"), "text"),
    ("cospar_id", "COSPAR ID", ("OBJECT_ID", "INTLDES"), "id"),
    ("object_type", "object type", ("OBJECT_TYPE",), "type"),
    ("owner", "owner", ("OWNER", "COUNTRY"), "country"),
    ("launch_date", "launch date", ("LAUNCH_DATE", "LAUNCH"), "date"),
    ("launch_site", "launch site", ("LAUNCH_SITE", "SITE"), "site"),
    ("decay_date", "decay date", ("DECAY_DATE", "DECAY"), "date"),
    ("period", "orbital period", ("PERIOD",), MINUTE),
    ("inclination", "inclination", ("INCLINATION",), DEGREE),
    ("apogee", "apogee", ("APOGEE",), KILOMETRE),
    ("perigee", "perigee", ("PERIGEE",), KILOMETRE),
    ("radar_cross_section", "radar cross section", ("RCS",), SQUARE_METRE),
    ("rcs_size", "radar cross section size", ("RCS_SIZE",), "text"),
    ("operational_status", "operational status", ("OPS_STATUS_CODE",), "text"),
    ("orbit_center", "orbit center", ("ORBIT_CENTER",), "text"),
    ("orbit_type", "orbit type", ("ORBIT_TYPE",), "text"),
)
FIELD_LABELS = {SPACE + name: label for name, label, _, _ in FIELDS}

# Columns read as UTC times in frames, whichever catalog they come from.
TIME_COLUMNS = frozenset(
    {
        "EPOCH",
        "CREATION_DATE",
        "LAUNCH",
        "LAUNCH_DATE",
        "DECAY",
        "DECAY_DATE",
        "DECAY_EPOCH",
        "MSG_EPOCH",
        "WINDOW",
    },
)


def norad(number: int | str | Resource) -> Resource:
    """An object's Resource, from its NORAD number (or the Resource)."""
    if isinstance(number, Resource):
        return number
    text = str(number).strip()
    if text.startswith(NORAD):
        return Resource(text)
    if text.startswith("norad:"):
        text = text[len("norad:") :]
    if not text.isdigit():
        raise ValueError(f"not a NORAD catalog number: {number!r}")
    return Resource(NORAD + str(int(text)))


def norad_number(resource: Resource) -> int | None:
    if resource.iri.startswith(NORAD):
        return int(resource.iri[len(NORAD) :])
    return None


def csv_records(text: str) -> list[dict[str, str]]:
    """A CSV reply's rows, as dicts (empty strings for missing values)."""
    text = text.lstrip("﻿")
    if not text.strip():
        return []
    return [dict(row) for row in csv.DictReader(io.StringIO(text))]


def frame(records: Sequence[Mapping[str, Any]]) -> Any:
    """Records as a DataFrame: numbers as numbers, times as UTC timestamps,
    missing values missing."""
    try:
        import pandas
    except ImportError as error:
        raise ImportError(
            "remmi.space returns DataFrames: pip install 'remmi[frames]'",
        ) from error
    table = pandas.DataFrame(list(records))
    for column in table.columns:
        values = table[column].replace("", None)
        if column in TIME_COLUMNS:
            table[column] = pandas.to_datetime(values, utc=True, errors="coerce")
            continue
        numbers = pandas.to_numeric(values, errors="coerce")
        # Numbers only when every present value is one (not ids like "1998-067A").
        table[column] = (
            numbers if numbers.notna().sum() == values.notna().sum() else values
        )
    return table


def satcat_entity(record: Mapping[str, str]) -> Entity | None:
    """A catalog record as an Entity: the object (urn:norad:N), labeled with
    its name, its fields as statements with typed values. None without a
    NORAD number."""
    number = str(record.get("NORAD_CAT_ID", "")).strip()
    if not number.isdigit():
        return None
    subject = norad(number)
    claims: dict[Resource, list[Statement]] = {}
    for name, _, columns, kind in FIELDS:
        text = next((record[column] for column in columns if record.get(column)), "")
        value = _field_value(text.strip(), kind)
        if value is not None:
            prop = Resource(SPACE + name)
            claims[prop] = [Statement(subject, prop, value)]
    catalog_number = Resource(SPACE + "norad_number")
    claims[catalog_number] = [
        Statement(subject, catalog_number, ExternalId(str(int(number))))
    ]
    name = next(
        (record[column] for column in ("OBJECT_NAME", "SATNAME") if record.get(column)),
        "",
    )
    return Entity(
        subject,
        labels={"": name.strip()} if name.strip() else {},
        claims=claims,
        raw=dict(record),
    )


def _field_value(text: str, kind: Any) -> Value | None:
    if not text:
        return None
    if isinstance(kind, Resource):  # an amount, in that unit
        try:
            return Quantity(Decimal(text), unit=kind)
        except InvalidOperation:
            return None
    if kind == "date":
        return Time(text[:10], precision="day")
    if kind == "id":
        return ExternalId(text)
    if kind == "type":
        return OBJECT_TYPES.get(text, text)
    if kind == "country":
        return Resource(COUNTRY + text)
    if kind == "site":
        return Resource(SITE + text)
    return text


class SatcatSource(KnowledgeSource):
    """A space catalog's SATCAT records as a knowledge source: pull objects
    by NORAD number ("25544", 25544, "norad:25544", or urn:norad:25544).
    A catalog implements satcat_records(numbers) and may implement
    place_names() (country and site codes -> names) for stubs."""

    def resource(self, id: Resource | str | int) -> Resource:
        """An object by NORAD number (25544, "25544", "norad:25544"); any
        other Resource or IRI (a country, a site, a field) as it is."""
        if isinstance(id, Resource):
            return id
        if isinstance(id, str) and id.startswith(("urn:", "http://", "https://")):
            return Resource(id) if not id.startswith(NORAD) else norad(id)
        return norad(id)

    def satcat_records(self, numbers: Sequence[int]) -> list[dict[str, str]]:
        raise NotImplementedError

    def place_names(self) -> dict[str, str]:
        """Names of countries and launch sites, by their IRIs; {} when the
        catalog has none (stubs are then labeled with their codes)."""
        return {}

    def fetch_entities(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[Entity]:
        numbers = [
            number for number in map(norad_number, resources) if number is not None
        ]
        found = (satcat_entity(record) for record in self.satcat_records(numbers))
        return [entity for entity in found if entity is not None]

    def fetch_stubs(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[Stub]:
        stubs = []
        places = None
        objects = [resource for resource in resources if resource.iri.startswith(NORAD)]
        entities = {
            entity.resource: entity
            for entity in self.fetch_entities(objects, languages)
        }
        for resource in resources:
            if resource in entities:
                stubs.append(entities[resource].stub())
            elif resource.iri.startswith((COUNTRY, SITE)):
                if places is None:
                    places = self.place_names()
                code = resource.iri.rsplit(":", 1)[-1]
                stubs.append(
                    Stub(resource, labels={"": places.get(resource.iri, code)})
                )
        return stubs

    def fetch_properties(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[PropertyInfo]:
        labels = {**FIELD_LABELS, SPACE + "norad_number": "NORAD catalog number"}
        return [
            PropertyInfo(resource, labels={"en": labels[resource.iri]})
            for resource in resources
            if resource.iri in labels
        ]

    def entity_to_cache(self, entity: Entity) -> Any:
        return entity.raw

    def entity_from_cache(self, data: Any) -> Entity:
        return satcat_entity(data)

    def same_as_of(self, entity: Entity) -> set[Resource]:
        return set()  # the object's own IRI is what other sources use


def selector(**selectors: Any) -> tuple[str, Any]:
    """The one selector given (CelesTrak takes one per request)."""
    given = [(name, value) for name, value in selectors.items() if value is not None]
    if len(given) != 1:
        names = ", ".join(selectors)
        raise ValueError(f"give exactly one of: {names}")
    return given[0]


def as_list(values: Any) -> list[Any]:
    if values is None:
        return []
    if isinstance(values, (str, int, Resource)):
        return [values]
    return list(values) if isinstance(values, Iterable) else [values]
