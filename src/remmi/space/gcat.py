"""GCAT, Jonathan McDowell's General Catalog of Artificial Space Objects:
every object launched, with who owns, operates, and built it, as a remmi
knowledge source over GCAT's published tables.

    gcat = GcatSource(user_agent="my-app/1.0 (you@example.org)", cache=cache)
    pulled = gcat.pull([25544])               # or "norad:25544", or "S25544"
    pulled.entity("norad:25544").value(field("owner"))   # a GCAT organization
    gcat.search("Starlink-1007")              # objects by name, from the index
    gcat.pull(["gcat:org:NASA"])              # organizations are entities too
    gcat.frame("satcat")                      # a whole catalog, as a DataFrame

GCAT isn't an API: it's a set of tab-separated tables (the object catalog,
its payload catalog, the organizations table), republished as the catalog
is revised. remmi downloads each table it needs at most once per max_age (a
day by default), keeps it in remmi's ResponseCache, and indexes it in
memory, so lookups and searches cost no requests at all.

Naming, shared with remmi's other space catalogs and with Wikidata:
* an object with a US catalog number is urn:norad:N, so GCAT's entity for
  25544 joins CelesTrak's, Space-Track's, and Wikidata's;
* an object without one (GCAT's auxiliary and other catalogs) is
  urn:remmi:space:gcat:<JCAT> (shown gcat:A00123);
* a GCAT organization (owners, manufacturers, states) is
  urn:remmi:space:gcat:org:<OrgCode> (shown gcat:org:NASA). GCAT's state
  codes aren't ISO's, so they aren't remmi.knowledge.places' countries.

Objects' fields are urn:remmi:space:<field>, the same names CelesTrak's and
Space-Track's entities use where they mean the same (cospar_id, owner,
launch_date, perigee, apogee, inclination); organizations' fields are
remmi.orgs' (org:parent, org:country, org:established), so a GCAT
manufacturer reads like a ROR or GLEIF organization.

Dates are GCAT's "vague dates" ("1998 Nov 20 0640:07", "1957 Oct", "2016
Jun 8?"), read as Times at the precision they're given; an uncertain ("?")
or scheduled ("s") date carries a qualifier saying so (space:date_quality).

GCAT is published under Creative Commons CC-BY: credit "Jonathan C.
McDowell, General Catalog of Artificial Space Objects,
https://planet4589.org/space/gcat" wherever its data is shown (ATTRIBUTION).

Politeness: GCAT is one person's site. remmi asks for a table at most once a
day (per process with no cache; per cache with one), one request at a time,
and never retries a failure sooner than the server allows.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from decimal import Decimal, InvalidOperation
from typing import Any

from ..cache import TimedReplies
from ..client import ServiceClient, ServiceError
from ..knowledge.model import Entity, PropertyInfo, Snak, Statement, Stub
from ..knowledge.source import KnowledgeSource
from ..knowledge.values import (
    Coordinate,
    ExternalId,
    Quantity,
    Resource,
    SomeValue,
    Time,
    Value,
    register_prefix,
)
from ..orgs.common import field as org_field
from ..orgs.common import field_label as org_field_label
from ..orgs.common import org_type, type_label
from .common import (
    DEGREE,
    FIELD_LABELS,
    KILOMETRE,
    NORAD,
    SPACE,
    WIKIDATA,
    norad,
    norad_number,
)

BASE = "https://planet4589.org/space/gcat"
GCAT = SPACE + "gcat:"
GCAT_ORG = GCAT + "org:"
OBJECT_TYPE = SPACE + "type:"
MAX_AGE = 86400.0  # a table is asked for at most once a day
KILOGRAM = Resource(WIKIDATA + "Q11570")
METRE = Resource(WIKIDATA + "Q11573")
ATTRIBUTION = (
    "Jonathan C. McDowell, General Catalog of Artificial Space Objects, "
    "https://planet4589.org/space/gcat (CC-BY)"
)

register_prefix(GCAT, "gcat:")
register_prefix(OBJECT_TYPE, "space:type:")

# Where each table is, under BASE. Payload catalogs are "p" + their object
# catalog's name.
TABLES = {
    "satcat": "/tsv/cat/satcat.tsv",
    "psatcat": "/tsv/cat/psatcat.tsv",
    "auxcat": "/tsv/cat/auxcat.tsv",
    "pauxcat": "/tsv/cat/pauxcat.tsv",
    "ftocat": "/tsv/cat/ftocat.tsv",
    "pftocat": "/tsv/cat/pftocat.tsv",
    "orgs": "/tsv/tables/orgs.tsv",
}

_JCAT = re.compile(r"^[A-Z]{1,2}\d{3,}$")

# The first letter of GCAT's object type, as a kind of object (and in the
# words Space-Track and CelesTrak use for object_type).
OBJECT_KINDS = {
    "P": ("payload", "PAYLOAD"),
    "R": ("rocket stage", "ROCKET BODY"),
    "C": ("component", "DEBRIS"),
    "D": ("debris", "DEBRIS"),
}

# GCAT's organization roles, as kinds of organization (remmi.orgs' org:type).
ORG_ROLES = {
    "CY": "country",
    "CYP": "province",
    "IGO": "intergovernmental organization",
    "AP": "astronomical polity",
    "E": "engine manufacturer",
    "LV": "launch vehicle manufacturer",
    "W": "sounding rocket manufacturer",
    "PL": "spacecraft manufacturer",
    "LA": "launch agency",
    "S": "suborbital payload operator",
    "O": "spacecraft owner",
    "P": "parent organization",
    "LS": "launch site",
    "LP": "launch position",
    "LC": "launch cruise",
    "LZ": "launch zone",
    "TGT": "suborbital target area",
}
# GCAT's classes (organizations, and payloads' missions).
CLASSES = {
    "A": "academic, amateur, or non-profit",
    "B": "commercial",
    "C": "civil government",
    "D": "defense",
}

# Object fields beyond those CelesTrak and Space-Track share.
GCAT_FIELD_LABELS = {
    SPACE + name: label
    for name, label in (
        ("gcat_id", "GCAT catalog id (JCAT)"),
        ("norad_number", "NORAD catalog number"),
        ("launch_tag", "launch designation"),
        ("gcat_type", "GCAT object type"),
        ("alternative_name", "alternative name"),
        ("parent", "parent object"),
        ("departed_from", "departed from"),
        ("separation_date", "separation date"),
        ("phase_end_date", "phase end date"),
        ("gcat_status", "GCAT status"),
        ("destination", "destination"),
        ("state", "responsible state"),
        ("manufacturer", "manufacturer"),
        ("bus", "spacecraft bus"),
        ("motor", "main engine"),
        ("mass", "launch mass"),
        ("dry_mass", "dry mass"),
        ("total_mass", "total mass"),
        ("length", "length"),
        ("diameter", "diameter"),
        ("span", "span"),
        ("shape", "shape"),
        ("orbit_epoch", "orbit epoch"),
        ("orbit_category", "orbit category"),
        ("program", "program"),
        ("mission_class", "mission class"),
        ("mission_category", "mission category"),
        ("discipline", "scientific discipline"),
        ("result", "early mission result"),
        ("un_state", "UN registering state"),
        ("un_registration", "UN registration document"),
        ("last_contact", "last known active"),
        ("end_of_operations", "end of operations"),
        ("end_of_transmissions", "end of transmissions"),
        ("comment", "comment"),
        ("date_quality", "date quality"),
        ("value_quality", "value quality"),
    )
}

_MONTHS = {
    name: number
    for number, name in enumerate(
        (
            "Jan",
            "Feb",
            "Mar",
            "Apr",
            "May",
            "Jun",
            "Jul",
            "Aug",
            "Sep",
            "Oct",
            "Nov",
            "Dec",
        ),
        start=1,
    )
}


# ------------------------------------------------------------ vague dates


def vague_date(text: str | None) -> tuple[Value | None, str]:
    """A GCAT vague date as (value, quality): a Time at the precision given
    ("1957 Oct 4 1928:34" to the minute, "1957 Oct" to the month), SomeValue
    for "?" (a date, unknown), None for "", "-", or "*" (still current);
    quality "uncertain" for a trailing "?", "scheduled" for a trailing "s",
    else "". Text it can't read is None."""
    text = str(text or "").strip()
    if text in ("", "-", "*"):
        return None, ""
    if text == "?":
        return SomeValue(), ""
    quality = ""
    if text.endswith("?"):
        quality, text = "uncertain", text[:-1].rstrip()
    elif text.endswith("s") and text[-2:-1].isdigit():
        quality, text = "scheduled", text[:-1].rstrip()
    try:
        return _vague_time(text.split()), quality
    except (ValueError, IndexError):
        return None, ""


def _vague_time(tokens: list[str]) -> Time | None:
    sign = ""
    if tokens and tokens[0] in ("AD", "BC"):
        sign = "-" if tokens.pop(0) == "BC" else ""
    year_text = tokens.pop(0)
    if year_text.endswith("C") or year_text.endswith("M"):  # "21C", "3M"
        size = 100 if year_text.endswith("C") else 1000
        year = (int(year_text[:-1]) - 1) * size + 1
        precision = "century" if size == 100 else "millennium"
        return Time(f"{sign}{year:04d}", precision=precision)
    year = int(year_text)
    if not tokens:
        return Time(f"{sign}{year:04d}", precision="year")
    month_text = tokens.pop(0)
    if re.fullmatch(r"Q[1-4]", month_text):  # a quarter: no finer precision
        return Time(f"{sign}{year:04d}", precision="year")
    month = _MONTHS[month_text]
    if not tokens:
        return Time(f"{sign}{year:04d}-{month:02d}", precision="month")
    day_text = tokens.pop(0)
    hour = minute = second = 0
    if "." in day_text:  # a centiday: "8.98"
        day = int(day_text.split(".")[0])
        hours = float("0." + day_text.split(".")[1]) * 24
        hour, minute = int(hours), int((hours % 1) * 60)
        precision = "hour"
    else:
        day = int(day_text)
        precision = "day"
    if tokens:
        clock = tokens.pop(0)
        if clock.endswith("h"):  # "23h"
            hour, precision = int(clock[:-1]), "hour"
        else:  # "2355", "2355:57", "2355:57.345"
            hour, minute = int(clock[:2]), int(clock[2:4])
            precision = "minute"
            if ":" in clock:
                second = int(clock.split(":")[1].split(".")[0])
                precision = "second"
    if precision == "day":
        return Time(f"{sign}{year:04d}-{month:02d}-{day:02d}", precision="day")
    return Time(
        f"{sign}{year:04d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}Z",
        precision=precision,
    )


# ------------------------------------------------------------ tables


@dataclass
class Table:
    """A GCAT table, indexed: its columns, and each row's place in the text
    by the row's first column (and, for object catalogs, by US catalog
    number), so a row is split only when asked for."""

    name: str
    text: str
    columns: list[str]
    rows: dict[str, tuple[int, int]] = dataclass_field(default_factory=dict)
    by_number: dict[int, str] = dataclass_field(default_factory=dict)

    @classmethod
    def parse(cls, name: str, text: str) -> Table:
        """A table from its TSV: the first line starting "#" names the
        columns; later "#" lines are comments."""
        columns: list[str] = []
        table = cls(name, text, columns)
        position = 0
        while position < len(text):
            end = text.find("\n", position)
            end = len(text) if end < 0 else end
            line = text[position:end].rstrip("\r")
            if line.startswith("#"):
                if not columns and "\t" in line:
                    columns.extend(part.strip() for part in line[1:].split("\t"))
            elif line.strip() and columns:
                parts = line.split("\t", 2)
                key = parts[0].strip()
                if key and key not in table.rows:
                    table.rows[key] = (position, end)
                    number = parts[1].strip() if len(parts) > 1 else ""
                    if columns[1:2] == ["Satcat"] and number.isdigit():
                        table.by_number.setdefault(int(number), key)
            position = end + 1
        if not columns:
            raise ValueError(f"GCAT's {name} has no header line")
        return table

    def row(self, key: str) -> dict[str, str] | None:
        """A row by its first column, each value stripped ("" for "-")."""
        span = self.rows.get(key)
        if span is None:
            return None
        return self._split(self.text[span[0] : span[1]])

    def records(self) -> Iterable[dict[str, str]]:
        for start, end in self.rows.values():
            yield self._split(self.text[start:end])

    def _split(self, line: str) -> dict[str, str]:
        values = line.rstrip("\r").split("\t")
        return {
            column: _cell(values[index]) if index < len(values) else ""
            for index, column in enumerate(self.columns)
        }


def _cell(value: str) -> str:
    text = value.strip()
    return "" if text == "-" else text


# ------------------------------------------------------------ entities


def gcat_object(jcat: str, number: str | int | None = None) -> Resource:
    """An object's Resource: urn:norad:N with a US catalog number, else
    GCAT's own name for it (gcat:A00123)."""
    text = str(number if number is not None else "").strip()
    return norad(text) if text.isdigit() else Resource(GCAT + jcat)


def gcat_org(code: str) -> Resource:
    """A GCAT organization's Resource (gcat:org:NASA)."""
    return Resource(GCAT_ORG + code.strip())


def _org_codes(text: str) -> list[str]:
    """OrgCodes in a field, which may hold several ("NASA/JPL"), with the
    marks payload catalogs add ("US*", "[CN]") left off."""
    codes = []
    for part in re.split(r"[/,]", text or ""):
        code = part.strip().strip("[]*?").strip()
        if code and code not in codes:
            codes.append(code)
    return codes


class _Claims:
    """Statements for one subject, added as they're read."""

    def __init__(self, subject: Resource) -> None:
        self.subject = subject
        self.claims: dict[Resource, list[Statement]] = {}

    def add(
        self,
        prop: Resource,
        value: Value | None,
        qualifiers: tuple[Snak, ...] = (),
    ) -> None:
        if value is None or value == "":
            return
        self.claims.setdefault(prop, []).append(
            Statement(self.subject, prop, value, qualifiers=qualifiers),
        )

    def date(self, prop: Resource, text: str) -> None:
        value, quality = vague_date(text)
        qualifiers = ((Resource(SPACE + "date_quality"), quality),) if quality else ()
        self.add(prop, value, qualifiers)

    def amount(self, prop: Resource, text: str, unit: Resource, flag: str = "") -> None:
        try:
            amount = Decimal(text)
        except (InvalidOperation, TypeError):
            return
        qualifiers = (
            ((Resource(SPACE + "value_quality"), "estimate"),) if "?" in flag else ()
        )
        self.add(prop, Quantity(amount, unit=unit), qualifiers)


def object_entity(
    record: Mapping[str, str],
    payload: Mapping[str, str] | None = None,
    org_names: Mapping[str, str] | None = None,
) -> Entity:
    """An object catalog row (with its payload catalog row, if any) as an
    Entity. org_names: organizations' names by OrgCode, for the
    description."""
    jcat = record.get("JCAT", "")
    subject = gcat_object(jcat, record.get("Satcat"))
    found = _Claims(subject)

    def space(name: str) -> Resource:
        return Resource(SPACE + name)

    found.add(space("gcat_id"), ExternalId(jcat) if jcat else None)
    if subject.iri.startswith(NORAD):
        found.add(space("norad_number"), ExternalId(str(norad_number(subject))))
    found.add(
        space("cospar_id"), ExternalId(record["Piece"]) if record.get("Piece") else None
    )
    found.add(
        space("launch_tag"),
        ExternalId(record["Launch_Tag"]) if record.get("Launch_Tag") else None,
    )
    gcat_type = record.get("Type", "")
    kind = OBJECT_KINDS.get(gcat_type[:1])
    found.add(space("object_type"), kind[1] if kind else None)
    found.add(space("gcat_type"), gcat_type)
    found.date(space("launch_date"), record.get("LDate", ""))
    parent = record.get("Parent", "")
    if _JCAT.match(parent):
        found.add(space("parent"), _jcat_resource(parent))
    else:
        found.add(space("departed_from"), parent)
    found.date(space("separation_date"), record.get("SDate", ""))
    found.add(space("orbit_center"), record.get("Primary", ""))
    found.date(space("phase_end_date"), record.get("DDate", ""))
    found.add(space("gcat_status"), record.get("Status", ""))
    found.add(space("destination"), record.get("Dest", ""))
    for column, name in (
        ("Owner", "owner"),
        ("State", "state"),
        ("Manufacturer", "manufacturer"),
    ):
        for code in _org_codes(record.get(column, "")):
            found.add(space(name), gcat_org(code))
    found.add(space("bus"), record.get("Bus", ""))
    found.add(space("motor"), record.get("Motor", ""))
    for column, flag, name, unit in (
        ("Mass", "MassFlag", "mass", KILOGRAM),
        ("DryMass", "DryFlag", "dry_mass", KILOGRAM),
        ("TotMass", "TotFlag", "total_mass", KILOGRAM),
        ("Length", "LFlag", "length", METRE),
        ("Diameter", "DFlag", "diameter", METRE),
        ("Span", "SpanFlag", "span", METRE),
        ("Perigee", "PF", "perigee", KILOMETRE),
        ("Apogee", "AF", "apogee", KILOMETRE),
        ("Inc", "IF", "inclination", DEGREE),
    ):
        text = record.get(column, "")
        # A total mass of 0 means "attached to another object", not weightless.
        if text and not (name == "total_mass" and text in ("0", "0.0")):
            found.amount(space(name), text, unit, record.get(flag, ""))
    found.add(space("shape"), record.get("Shape", ""))
    found.date(space("orbit_epoch"), record.get("ODate", ""))
    found.add(space("orbit_category"), record.get("OpOrbit", ""))
    names = [record.get("PLName", "")] + [
        name.strip() for name in record.get("AltNames", "").split(",")
    ]
    aliases = [
        name for name in dict.fromkeys(names) if name and name != record.get("Name")
    ]
    for name in aliases:
        found.add(space("alternative_name"), name)

    if payload:
        found.add(space("program"), payload.get("Program", ""))
        found.add(
            space("mission_class"),
            CLASSES.get(payload.get("Class", ""), payload.get("Class", "")),
        )
        found.add(space("mission_category"), payload.get("Category", ""))
        found.add(space("discipline"), payload.get("Discipline", ""))
        found.add(space("result"), payload.get("Result", ""))
        for code in _org_codes(payload.get("UNState", "")):
            found.add(space("un_state"), gcat_org(code))
        un_registration = payload.get("UNReg", "").strip("*").strip()
        found.add(
            space("un_registration"),
            ExternalId(un_registration) if un_registration else None,
        )
        found.date(space("last_contact"), payload.get("TLast", ""))
        found.date(space("end_of_operations"), payload.get("TOp", ""))
        found.date(space("end_of_transmissions"), payload.get("TDate", ""))
        found.add(space("comment"), payload.get("Comment", ""))

    name = record.get("Name", "")
    return Entity(
        subject,
        labels={"": name} if name else {},
        descriptions=_object_description(record, kind, org_names or {}),
        aliases={"": aliases} if aliases else {},
        types=[Resource(OBJECT_TYPE + kind[0].replace(" ", "-"))] if kind else [],
        claims=found.claims,
        raw={"record": dict(record), "payload": dict(payload or {})},
    )


def _jcat_resource(jcat: str) -> Resource:
    """A JCAT as a Resource: an S-catalog JCAT is its US catalog number
    (S00001 is NORAD 1), any other GCAT's own name."""
    if jcat.startswith("S") and jcat[1:].isdigit():
        return norad(int(jcat[1:]))
    return Resource(GCAT + jcat)


def _object_description(
    record: Mapping[str, str],
    kind: tuple[str, str] | None,
    org_names: Mapping[str, str],
) -> dict[str, str]:
    """remmi's description: kind, launch year, and owner ("payload launched
    in 1998, owned by NASA")."""
    text = kind[0] if kind else "space object"
    launched, _ = vague_date(record.get("LDate", ""))
    if isinstance(launched, Time) and launched.year is not None:
        text += f" launched in {launched.year}"
    owners = [org_names.get(code, code) for code in _org_codes(record.get("Owner", ""))]
    if owners:
        text += ", owned by " + " and ".join(owners)
    return {"en": text}


def org_entity(record: Mapping[str, str]) -> Entity:
    """An organizations-table row as an Entity, in remmi.orgs' terms."""
    code = record.get("Code", "")
    subject = gcat_org(code)
    found = _Claims(subject)
    labels = {}
    local = record.get("UName") or record.get("Name") or record.get("EName", "")
    if local:
        labels[""] = local
    if record.get("EName"):
        labels["en"] = record["EName"]
    short = [record.get("ShortName", ""), record.get("ShortEName", "")]
    aliases = [
        name for name in dict.fromkeys(short) if name and name not in labels.values()
    ]
    roles = [role for role in record.get("Type", "").split("/") if role]
    kinds = [org_type(ORG_ROLES.get(role, role)) for role in roles]
    state = record.get("StateCode", "")
    if state and state != code:
        found.add(org_field("country"), gcat_org(state))
    if record.get("Parent") and record["Parent"] != code:
        found.add(org_field("parent"), gcat_org(record["Parent"]))
    found.add(
        org_field("sector"),
        CLASSES.get(record.get("Class", ""), record.get("Class", "")),
    )
    found.date(org_field("established"), record.get("TStart", ""))
    found.date(org_field("dissolved"), record.get("TStop", ""))
    found.add(org_field("city"), record.get("Location", ""))
    try:
        found.add(
            org_field("coordinates"),
            Coordinate(float(record["Latitude"]), float(record["Longitude"])),
        )
    except (KeyError, ValueError):
        pass
    found.add(org_field("gcat_code"), ExternalId(code) if code else None)
    if record.get("UCode") and record["UCode"] != code:
        found.add(org_field("gcat_unified_code"), ExternalId(record["UCode"]))
    described = ORG_ROLES.get(roles[0], "organization") if roles else "organization"
    if record.get("Location"):
        described += f" in {record['Location']}"
    return Entity(
        subject,
        labels=labels,
        descriptions={"en": described},
        aliases={"": aliases} if aliases else {},
        types=kinds,
        claims=found.claims,
        raw={"record": dict(record)},
    )


# ------------------------------------------------------------ the source


class GcatSource(KnowledgeSource):
    """GCAT's tables as a knowledge source (see the module's notes).

    catalogs: the object catalogs to index: "satcat" (objects in the US
    catalog; the default), and also "auxcat" (orbital objects the US
    catalog omits) or "ftocat" (objects that failed to reach orbit). Each
    brings its payload catalog. user_agent: your tool and how to reach you
    (optional, but kind). cache: a remmi ResponseCache, holding each table
    for max_age seconds (a day by default); without one, a process
    downloads each table it uses once."""

    name = "gcat"

    def __init__(
        self,
        *,
        catalogs: Sequence[str] = ("satcat",),
        user_agent: str | None = None,
        cache: Any = None,
        max_age: float = MAX_AGE,
        timeout: tuple[float, float] = (10.0, 300.0),
        max_wait: float = 120.0,
        base: str = BASE,
    ) -> None:
        super().__init__(cache=cache, max_age=max_age)
        unknown = [
            name for name in catalogs if name not in TABLES or name.startswith("p")
        ]
        if unknown or not catalogs:
            raise ValueError(
                f"unknown GCAT catalogs: {unknown}; use satcat, auxcat, ftocat"
            )
        self.catalogs = tuple(catalogs)
        self._client = ServiceClient(
            base,
            user_agent=user_agent,
            timeout=timeout,
            retries=1,
            max_wait=max_wait,
            max_concurrent=1,
            min_interval=1.0,
            label="GCAT",
        )
        self._replies = TimedReplies(
            cache, self.name, kind="gcat", purpose="space catalog"
        )
        self.clock = time.time  # injectable, for tests
        # Tables in memory: name -> (when loaded, the table).
        self._tables: dict[str, tuple[float, Table]] = {}

    def __repr__(self) -> str:
        return f"GcatSource({self._client.base_url!r}, catalogs={self.catalogs!r})"

    # ----------------------------------------------------------- lookups

    def resource(self, id: Resource | str | int) -> Resource:
        """An object by US catalog number (25544, "25544", "norad:25544"),
        by JCAT ("S25544", "A00123", "gcat:A00123"), or an organization
        ("gcat:org:NASA"); any other Resource or IRI as it is."""
        if isinstance(id, Resource):
            return id
        if isinstance(id, int):
            return norad(id)
        text = str(id).strip()
        if text.startswith(("urn:", "http://", "https://")):
            return norad(text) if text.startswith(NORAD) else Resource(text)
        if text.startswith("gcat:"):
            text = text[len("gcat:") :]
            if text.startswith("org:"):
                return gcat_org(text[len("org:") :])
        if _JCAT.match(text):
            return _jcat_resource(text)
        return norad(text)

    def attribution(self) -> str:
        """The credit GCAT's license asks for, wherever its data is shown."""
        return ATTRIBUTION

    def search(self, text: str, *, limit: int = 20) -> list[Entity]:
        """Objects whose name, pre-launch name, or alternative names contain
        text (case ignored), from the indexed catalogs: exact names first,
        then names starting with text, then the rest; no requests once the
        tables are in hand."""
        wanted = text.strip().lower()
        if not wanted:
            return []
        ranked: list[tuple[int, str, str]] = []
        for catalog in self.catalogs:
            for record in self.table(catalog).records():
                names = [record.get("Name", ""), record.get("PLName", "")] + record.get(
                    "AltNames",
                    "",
                ).split(",")
                lowered = [name.strip().lower() for name in names if name.strip()]
                if any(name == wanted for name in lowered):
                    rank = 0
                elif any(name.startswith(wanted) for name in lowered):
                    rank = 1
                elif any(wanted in name for name in lowered):
                    rank = 2
                else:
                    continue
                ranked.append((rank, catalog, record["JCAT"]))
        ranked.sort(key=lambda found: found[0])
        return [self._object(catalog, jcat) for _, catalog, jcat in ranked[:limit]]

    def search_orgs(self, text: str, *, limit: int = 20) -> list[Entity]:
        """Organizations whose code or names contain text (case ignored):
        exact codes and names first."""
        wanted = text.strip().lower()
        if not wanted:
            return []
        ranked = []
        for record in self.table("orgs").records():
            names = [
                record.get(column, "").lower()
                for column in (
                    "Code",
                    "ShortName",
                    "Name",
                    "ShortEName",
                    "EName",
                    "UName",
                )
            ]
            if wanted in names:
                ranked.append((0, record))
            elif any(wanted in name for name in names if name):
                ranked.append((1, record))
        ranked.sort(key=lambda found: found[0])
        return [org_entity(record) for _, record in ranked[:limit]]

    def records(self, catalog: str = "satcat") -> list[dict[str, str]]:
        """A table's rows as dicts ("" for missing values): any of TABLES,
        indexed or not ("orgs", "psatcat", ...)."""
        return list(self.table(catalog).records())

    def frame(self, catalog: str = "satcat") -> Any:
        """A table as a DataFrame (pandas): numbers as numbers where a
        column holds only numbers; vague dates stay text (see vague_date)."""
        try:
            import pandas
        except ImportError as error:
            raise ImportError(
                "GcatSource.frame needs pandas: pip install 'remmi[frames]'"
            ) from error
        table = pandas.DataFrame(self.records(catalog))
        for column in table.columns:
            values = table[column].replace("", None)
            numbers = pandas.to_numeric(values, errors="coerce")
            table[column] = (
                numbers if numbers.notna().sum() == values.notna().sum() else values
            )
        return table

    # ----------------------------------------------------------- for pulls

    def fetch_entities(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[Entity]:
        found = []
        for resource in resources:
            if resource.iri.startswith(GCAT_ORG):
                record = self.table("orgs").row(resource.iri[len(GCAT_ORG) :])
                if record is not None:
                    found.append(org_entity(record))
                continue
            located = self._locate(resource)
            if located is not None:
                found.append(self._object(*located))
        return found

    def fetch_stubs(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[Stub]:
        stubs = [entity.stub() for entity in self.fetch_entities(resources, languages)]
        for resource in resources:
            if resource.iri.startswith(OBJECT_TYPE):
                label = resource.iri[len(OBJECT_TYPE) :].replace("-", " ")
                stubs.append(Stub(resource, labels={"en": label}))
            elif type_label(resource) is not None:
                stubs.append(Stub(resource, labels={"en": type_label(resource)}))
        return stubs

    def fetch_properties(
        self,
        resources: Sequence[Resource],
        languages: Sequence[str],
    ) -> list[PropertyInfo]:
        labels = {**FIELD_LABELS, **GCAT_FIELD_LABELS}
        found = []
        for resource in resources:
            label = labels.get(resource.iri) or org_field_label(resource)
            if label is not None:
                found.append(PropertyInfo(resource, labels={"en": label}))
        return found

    def entity_to_cache(self, entity: Entity) -> Any:
        return entity.raw

    def entity_from_cache(self, data: Any) -> Entity:
        if "payload" in data:
            org_names = self._org_names(data["record"])
            return object_entity(data["record"], data["payload"] or None, org_names)
        return org_entity(data["record"])

    def same_as_of(self, entity: Entity) -> set[Resource]:
        return set()  # objects' own IRIs (urn:norad:N) are what other sources use

    # ----------------------------------------------------------- tables

    def table(self, name: str) -> Table:
        """A table, indexed: from memory while younger than max_age, else
        from the cache or GCAT."""
        if name not in TABLES:
            raise ValueError(f"unknown GCAT table {name!r}; known: {sorted(TABLES)}")
        loaded = self._tables.get(name)
        now = self.clock()
        if loaded is not None and now - loaded[0] < self.max_age:
            return loaded[1]
        path = TABLES[name]

        def fetch() -> str:
            text = self._client.request("GET", path, expect="text", use_cache=False)
            # A table starts with its header line; anything else (an error
            # page) is refused here, so it's never cached.
            if not text.lstrip("﻿").startswith("#"):
                raise ServiceError(f"GCAT's {name} isn't a table: {text[:80]!r}")
            return text

        try:
            text = self._replies.get(self._client.url(path), self.max_age, fetch)
        except ServiceError as error:
            if error.status == 404 and name.startswith("p"):
                text = "#JCAT\tPiece\n"  # a catalog without a payload catalog
            else:
                raise
        table = Table.parse(name, text.lstrip("﻿"))
        self._tables[name] = (now, table)
        return table

    def _locate(self, resource: Resource) -> tuple[str, str] | None:
        """(catalog, JCAT) for an object Resource, in the indexed catalogs."""
        number = norad_number(resource)
        for catalog in self.catalogs:
            table = self.table(catalog)
            if number is not None and number in table.by_number:
                return catalog, table.by_number[number]
            if resource.iri.startswith(GCAT):
                jcat = resource.iri[len(GCAT) :]
                if jcat in table.rows:
                    return catalog, jcat
        return None

    def _object(self, catalog: str, jcat: str) -> Entity:
        record = self.table(catalog).row(jcat) or {}
        payload = None
        if record.get("Type", "").startswith("P"):
            payload = self.table("p" + catalog).row(jcat)
        return object_entity(record, payload, self._org_names(record))

    def _org_names(self, record: Mapping[str, str]) -> dict[str, str]:
        """The names of a record's owners, for its description."""
        names = {}
        for code in _org_codes(record.get("Owner", "")):
            row = self.table("orgs").row(code)
            if row is not None:
                names[code] = (
                    row.get("ShortEName") or row.get("EName") or row.get("Name") or code
                )
        return names
