"""N-Triples, parsed natively and streamed: one triple per line, no graph
built, terms written as SPARQL JSON results write them, so linked data types
and caches values as every RDF source does.

    for subject, predicate, term in parse_ntriples(text):
        ...  # subject and predicate: IRIs ("_:b0" for a blank node subject)

Lines that aren't triples (comments, blanks) are skipped; a malformed line
raises ValueError naming its number, rather than being guessed at.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

_IRI = r"<([^>]*)>"
_BLANK = r"(_:[A-Za-z0-9_\-.]+)"
_LITERAL = r'"((?:[^"\\]|\\.)*)"(?:@([A-Za-z]+(?:-[A-Za-z0-9]+)*)|\^\^<([^>]*)>)?'
_TRIPLE = re.compile(
    rf"^\s*(?:{_IRI}|{_BLANK})"  # subject
    rf"\s+{_IRI}"  # predicate
    rf"\s+(?:{_IRI}|{_BLANK}|{_LITERAL})"  # object
    r"\s*\.\s*(?:#.*)?$",
)
_ESCAPE = re.compile(r"\\(?:u([0-9A-Fa-f]{4})|U([0-9A-Fa-f]{8})|(.))")
_SIMPLE = {
    "t": "\t",
    "b": "\b",
    "n": "\n",
    "r": "\r",
    "f": "\f",
    '"': '"',
    "'": "'",
    "\\": "\\",
}


def unescape(text: str) -> str:
    """N-Triples escapes (\\n, \\", \\u00E9, \\U0001F600) as characters."""

    def replace(found: re.Match[str]) -> str:
        short, long, simple = found.groups()
        if short or long:
            return chr(int(short or long, 16))
        if simple in _SIMPLE:
            return _SIMPLE[simple]
        raise ValueError(f"unknown escape \\{simple}")

    return _ESCAPE.sub(replace, text) if "\\" in text else text


def parse_ntriples(text: str) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """(subject, predicate, object term) for each triple in N-Triples text."""
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        found = _TRIPLE.match(stripped)
        if found is None:
            raise ValueError(
                f"N-Triples line {number} isn't a triple: {stripped[:120]}"
            )
        (
            subject_iri,
            subject_blank,
            predicate,
            object_iri,
            object_blank,
            literal,
            language,
            datatype,
        ) = found.groups()
        subject = unescape(subject_iri) if subject_iri is not None else subject_blank
        if object_iri is not None:
            term = {"type": "uri", "value": unescape(object_iri)}
        elif object_blank is not None:
            term = {"type": "bnode", "value": object_blank}
        else:
            term = {"type": "literal", "value": unescape(literal)}
            if language:
                term["xml:lang"] = language.lower()
            elif datatype:
                term["datatype"] = unescape(datatype)
        yield subject, unescape(predicate), term
