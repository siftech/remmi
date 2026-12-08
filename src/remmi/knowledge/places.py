"""Places as every remmi source names them, so ROR, GLEIF, and Nominatim
agree on a country without asking one another:

    urn:remmi:country:US          a country, by ISO 3166-1 alpha-2 code
    urn:remmi:subdivision:US-CA   a state or province, by ISO 3166-2 code
    https://sws.geonames.org/N/   a GeoNames place, by its GeoNames id

Sources learn places' names from their own data (ROR's records name their
countries, for one), so a country's stub has a name once any source has
named it in this process, and its code until then.

(The space catalogs name owners by SPADOC codes, which aren't ISO's, so
they keep their own urn:remmi:space:country: names.)
"""

from __future__ import annotations

import re
import threading

from .values import Resource, register_prefix

COUNTRY = "urn:remmi:country:"
SUBDIVISION = "urn:remmi:subdivision:"
GEONAMES = "https://sws.geonames.org/"

register_prefix(COUNTRY, "country:")
register_prefix(SUBDIVISION, "subdivision:")
register_prefix(GEONAMES, "geonames:")

_COUNTRY_CODE = re.compile(r"^[A-Z]{2}$")
_SUBDIVISION_CODE = re.compile(r"^[A-Z]{2}-[A-Z0-9]{1,3}$")

# Names sources have given places, by IRI: shared, so whichever source named
# a place first lets the others' stubs use it too.
_names: dict[str, str] = {}
_names_lock = threading.Lock()


def country(code: str | None) -> Resource | None:
    """A country's Resource from its ISO 3166-1 alpha-2 code ("us" or
    "US"); None for anything else (including "XX"-style placeholders a
    source may send, which pass through as their codes)."""
    text = (code or "").strip().upper()
    return Resource(COUNTRY + text) if _COUNTRY_CODE.match(text) else None


def subdivision(code: str | None) -> Resource | None:
    """A state's or province's Resource from its ISO 3166-2 code ("US-CA");
    None for anything else."""
    text = (code or "").strip().upper()
    return Resource(SUBDIVISION + text) if _SUBDIVISION_CODE.match(text) else None


def geonames(number: int | str | None) -> Resource | None:
    """A GeoNames place's Resource from its id (5368361); None without one."""
    text = str(number if number is not None else "").strip()
    return Resource(f"{GEONAMES}{int(text)}/") if text.isdigit() else None


def learn_name(resource: Resource | None, name: str | None) -> None:
    """Remember a place's name (the first one given wins)."""
    if resource is None or not name or not name.strip():
        return
    with _names_lock:
        _names.setdefault(resource.iri, name.strip())


def forget_names() -> None:
    """Forget every place name learned (for tests): names are shared by the
    whole process, so one test's sources would otherwise name another's
    places, the first to name a place winning."""
    with _names_lock:
        _names.clear()


def place_name(resource: Resource) -> str | None:
    """A place's name, if any source has given one."""
    return _names.get(resource.iri)


def is_place(resource: Resource) -> bool:
    """Whether a Resource names a place in one of the schemes above."""
    return resource.iri.startswith((COUNTRY, SUBDIVISION, GEONAMES))


def place_code(resource: Resource) -> str:
    """A place's code or id, for labeling it when no name is known: "US",
    "US-CA", "5368361"."""
    for namespace in (COUNTRY, SUBDIVISION, GEONAMES):
        if resource.iri.startswith(namespace):
            return resource.iri[len(namespace) :].strip("/")
    return resource.iri
