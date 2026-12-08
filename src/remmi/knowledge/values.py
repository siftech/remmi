"""The values a knowledge source's statements hold, the same types from every
source (Wikidata, SPARQL endpoints, linked data, space catalogs), so a graph
ingest is written once: match on the type, never parse a string.

Every type is frozen and hashable: two Resource("…/Q5") are equal, so values
can key dictionaries and graph nodes. str() is for display only.

    Resource       another entity (an item, a property, a class), by IRI
    Time           a moment, with its precision ("year" for "1952") and calendar
    Quantity       a Decimal amount, with its unit and bounds when known
    Coordinate     a latitude and longitude, with its precision and globe
    MonolingualText  text in one language
    ExternalId     an identifier in another system (an ISBN, a NORAD number)
    Url            a web address
    CommonsMedia   a file on Wikimedia Commons, by name
    Literal        anything else, as text with its datatype (IRI) kept
    str            plain text
    SomeValue      "there is a value, but it's unknown"
    NoValue        "there is no value" (no spouse), not the same thing
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass
from decimal import Decimal

# IRI namespaces and the prefixes their short forms use, longest first when
# looked up. Wikidata's entities show bare ("Q42", "P31"), as people write
# them; everything else as prefix:name.
PREFIXES: dict[str, str] = {
    "http://www.wikidata.org/entity/": "",
    "http://www.wikidata.org/prop/direct/": "wdt:",
    "http://dbpedia.org/resource/": "dbr:",
    "http://dbpedia.org/ontology/": "dbo:",
    "http://dbpedia.org/property/": "dbp:",
    "http://www.w3.org/1999/02/22-rdf-syntax-ns#": "rdf:",
    "http://www.w3.org/2000/01/rdf-schema#": "rdfs:",
    "http://www.w3.org/2002/07/owl#": "owl:",
    "http://www.w3.org/2001/XMLSchema#": "xsd:",
    "http://www.w3.org/2004/02/skos/core#": "skos:",
    "http://schema.org/": "schema:",
    "https://schema.org/": "schema:",
    "http://xmlns.com/foaf/0.1/": "foaf:",
    "http://purl.org/dc/terms/": "dct:",
    "urn:norad:": "norad:",  # space objects, by NORAD catalog number
    "urn:remmi:space:": "space:",  # remmi's space-catalog fields, countries, sites
}


def register_prefix(namespace: str, prefix: str) -> None:
    """Show IRIs in `namespace` as prefix:name (prefix given with its colon,
    "geo:"), for a source of an app's own."""
    PREFIXES[namespace] = prefix


@dataclass(frozen=True)
class Resource:
    """Another entity, by its IRI: what a statement points to, what a
    property is, what an entity is an instance of."""

    iri: str

    @property
    def id(self) -> str:
        """The short form: "Q42", "dbr:Douglas_Adams", or the IRI itself
        when no known namespace holds it."""
        for namespace in sorted(PREFIXES, key=len, reverse=True):
            if self.iri.startswith(namespace):
                return PREFIXES[namespace] + self.iri[len(namespace) :]
        return self.iri

    def __str__(self) -> str:
        return self.id


# Wikidata's precisions, by their number (0 to 14).
PRECISIONS = (
    "billion years",
    "hundred million years",
    "ten million years",
    "million years",
    "hundred thousand years",
    "ten thousand years",
    "millennium",
    "century",
    "decade",
    "year",
    "month",
    "day",
    "hour",
    "minute",
    "second",
)

_TIME = re.compile(
    r"^(?P<sign>[+-]?)(?P<year>\d+)(?:-(?P<month>\d\d)(?:-(?P<day>\d\d)"
    r"(?:T(?P<hour>\d\d):(?P<minute>\d\d)(?::(?P<second>\d\d))?)?)?)?",
)

GREGORIAN = "http://www.wikidata.org/entity/Q1985727"
JULIAN = "http://www.wikidata.org/entity/Q1985786"


@dataclass(frozen=True)
class Time:
    """A moment as the source gave it ("+1952-03-11T00:00:00Z"), with its
    precision ("year": only the year is known, whatever the rest says) and,
    when known, its calendar (Gregorian or Julian, as Resources). Parts
    finer than the precision are None, so 1952 never becomes 1 January."""

    value: str
    precision: str = "day"
    calendar: Resource | None = None
    timezone: int = 0  # minutes from UTC

    def __post_init__(self) -> None:
        if self.precision not in PRECISIONS:
            raise ValueError(f"unknown precision {self.precision!r}")

    def _part(self, name: str, needs: str) -> int | None:
        if PRECISIONS.index(self.precision) < PRECISIONS.index(needs):
            return None
        found = _TIME.match(self.value)
        if found is None or found.group(name) is None:
            return None
        return int(found.group(name))

    @property
    def year(self) -> int | None:
        """The year (negative before the common era), at any precision of a
        year or finer."""
        found = _TIME.match(self.value)
        if found is None or PRECISIONS.index(self.precision) < PRECISIONS.index(
            "year",
        ):
            return None
        year = int(found.group("year"))
        return -year if found.group("sign") == "-" else year

    @property
    def month(self) -> int | None:
        return self._part("month", "month")

    @property
    def day(self) -> int | None:
        return self._part("day", "day")

    def date(self) -> datetime.date | None:
        """A Python date, for a day (or finer) in the Gregorian calendar
        within years 1 to 9999; None otherwise (a Julian date isn't the same
        day in Python's calendar)."""
        if self.calendar is not None and self.calendar.iri != GREGORIAN:
            return None
        year, month, day = self.year, self.month, self.day
        if None in (year, month, day) or not 1 <= year <= 9999:
            return None
        try:
            return datetime.date(year, month, day)
        except ValueError:
            return None

    def __str__(self) -> str:
        year = self.year
        if year is None:  # coarser than a year: say what's known
            found = _TIME.match(self.value)
            return f"{found.group('sign')}{int(found.group('year'))} ({self.precision})"
        shown = f"{year:04d}" if year >= 0 else f"-{-year:04d}"
        if self.month:
            shown += f"-{self.month:02d}"
            if self.day:
                shown += f"-{self.day:02d}"
        return shown


@dataclass(frozen=True)
class Quantity:
    """An amount (Decimal, exact as sent), with its unit when it has one
    (a Resource: kilogram, metre) and its bounds when given."""

    amount: Decimal
    unit: Resource | None = None
    lower: Decimal | None = None
    upper: Decimal | None = None

    def __str__(self) -> str:
        return str(self.amount) if self.unit is None else f"{self.amount} {self.unit}"


@dataclass(frozen=True)
class Coordinate:
    """A point: latitude and longitude in degrees, the precision it's known
    to (degrees), and its globe (Earth unless said otherwise)."""

    latitude: float
    longitude: float
    precision: float | None = None
    globe: Resource | None = None

    def __str__(self) -> str:
        return f"{self.latitude:g}, {self.longitude:g}"


@dataclass(frozen=True)
class MonolingualText:
    """Text in one language ("en", "zh-hans")."""

    text: str
    language: str

    def __str__(self) -> str:
        return self.text


@dataclass(frozen=True)
class ExternalId:
    """An identifier in another system (an ISBN, a NORAD catalog number):
    text, but not prose."""

    value: str

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class Url:
    value: str

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class CommonsMedia:
    """A file on Wikimedia Commons, by its name ("Douglas adams portrait.jpg")."""

    name: str

    def __str__(self) -> str:
        return self.name


@dataclass(frozen=True)
class Literal:
    """A value of a type none of the others is: its text as sent, and its
    datatype's IRI (or a source's name for it), so nothing is lost."""

    text: str
    datatype: str | None = None

    def __str__(self) -> str:
        return self.text


@dataclass(frozen=True)
class SomeValue:
    """There is a value, but it isn't known (Wikidata's "unknown value")."""

    def __str__(self) -> str:
        return "unknown value"


@dataclass(frozen=True)
class NoValue:
    """There is no value (Wikidata's "no value": no spouse, no children),
    which says more than having no statement at all."""

    def __str__(self) -> str:
        return "no value"


Value = (
    Resource
    | Time
    | Quantity
    | Coordinate
    | MonolingualText
    | ExternalId
    | Url
    | CommonsMedia
    | Literal
    | SomeValue
    | NoValue
    | str
)
