"""RDF terms as remmi's typed values: SPARQL JSON results' terms ({"type":
"uri", "value": ...}), mapped by their datatype, so every RDF source gives
the same types Wikidata does.

    xsd:integer, xsd:decimal, xsd:double, ...  ->  Quantity (Decimal, no unit)
    xsd:dateTime, xsd:date, xsd:gYearMonth, xsd:gYear  ->  Time, its precision
                                                           from the datatype
    rdf:langString (a language tag)  ->  MonolingualText
    geo:wktLiteral "Point(lon lat)"  ->  Coordinate
    xsd:anyURI  ->  Url;  xsd:string (or none)  ->  str
    anything else  ->  Literal(text, datatype), nothing lost
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from .values import (
    Coordinate,
    Literal,
    MonolingualText,
    Quantity,
    Resource,
    Time,
    Url,
    Value,
)

XSD = "http://www.w3.org/2001/XMLSchema#"
RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
WKT = "http://www.opengis.net/ont/geosparql#wktLiteral"

NUMBERS = frozenset(
    XSD + name
    for name in (
        "integer",
        "decimal",
        "double",
        "float",
        "int",
        "long",
        "short",
        "byte",
        "nonNegativeInteger",
        "positiveInteger",
        "nonPositiveInteger",
        "negativeInteger",
        "unsignedInt",
        "unsignedLong",
        "unsignedShort",
        "unsignedByte",
    )
)
TIMES = {
    XSD + "dateTime": "second",
    XSD + "dateTimeStamp": "second",
    XSD + "date": "day",
    XSD + "gYearMonth": "month",
    XSD + "gYear": "year",
}
_POINT = re.compile(r"^\s*(?:<[^>]*>\s*)?POINT\s*\(\s*(\S+)\s+(\S+)\s*\)\s*$", re.I)


def term_value(term: Mapping[str, Any]) -> Value:
    """A SPARQL JSON result term as a typed value."""
    kind, text = term.get("type"), term.get("value", "")
    if kind == "uri":
        return Resource(text)
    if kind == "bnode":
        return Literal(text, "bnode")
    language = term.get("xml:lang")
    if language:
        return MonolingualText(text, language)
    return literal_value(text, term.get("datatype"))


def literal_value(text: str, datatype: str | None) -> Value:
    """A literal's text, typed by its datatype's IRI."""
    if datatype in (None, XSD + "string"):
        return text
    if datatype in NUMBERS:
        try:
            return Quantity(Decimal(text))
        except InvalidOperation:
            return Literal(text, datatype)
    if datatype in TIMES:
        return Time(text, precision=TIMES[datatype])
    if datatype == XSD + "anyURI":
        return Url(text)
    if datatype == WKT:
        point = _POINT.match(text)
        if point:
            longitude, latitude = point.groups()  # WKT is longitude first
            try:
                return Coordinate(float(latitude), float(longitude))
            except ValueError:
                pass
    return Literal(text, datatype)


def bindings(reply: Mapping[str, Any]) -> list[dict[str, Value]]:
    """A SPARQL JSON reply's rows, each {variable: typed value}; variables a
    row leaves unbound are absent from it."""
    return [
        {name: term_value(term) for name, term in row.items()}
        for row in reply.get("results", {}).get("bindings", [])
    ]
