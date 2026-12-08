"""GcatSource against a fake GCAT: vague dates, tables indexed from their
TSV, objects and organizations as entities, payload details, search, the
once-a-day download, and refusing to cache an error page."""

from decimal import Decimal

import pytest

from remmi import ResponseCache, ServiceError
from remmi.knowledge import ExternalId, Quantity, Resource, SomeValue, Time
from remmi.orgs import field as org_field
from remmi.orgs import org_type
from remmi.space import GcatSource, vague_date
from remmi.space.common import KILOMETRE, SPACE
from remmi.space.gcat import ATTRIBUTION, GCAT, KILOGRAM, gcat_org

BASE = "https://planet4589.org/space/gcat"


def space(name):
    return Resource(SPACE + name)


def tsv(columns, *rows):
    """A GCAT table: the header line, a comment, then the rows ("-" for
    missing values)."""
    lines = ["#" + "\t".join(columns), "# Updated 2026 Jul 17"]
    lines += ["\t".join(row) for row in rows]
    return "\n".join(lines) + "\n"


SATCAT_COLUMNS = (
    "JCAT Satcat Launch_Tag Piece Type Name PLName LDate Parent SDate Primary "
    "DDate Status Dest Owner State Manufacturer Bus Motor Mass MassFlag DryMass "
    "DryFlag TotMass TotFlag Length LFlag Diameter DFlag Span SpanFlag Shape "
    "ODate Perigee PF Apogee AF Inc IF OpOrbit OQUAL AltNames"
).split()


def satcat_row(jcat, number, name, kind, **values):
    row = dict.fromkeys(SATCAT_COLUMNS, "-")
    row.update(JCAT=jcat, Satcat=number, Name=name, Type=kind, **values)
    return [row[column] for column in SATCAT_COLUMNS]


SATCAT = tsv(
    SATCAT_COLUMNS,
    satcat_row(
        "S25544",
        "25544",
        "ISS (Zarya)",
        "P",
        Launch_Tag="1998-067",
        Piece="1998-067A",
        PLName="FGB",
        LDate="1998 Nov 20 0640:07",
        Parent="S25543",
        SDate="1998 Nov 20 0650",
        Primary="Earth",
        Status="O",
        Owner="RSA/NASA",
        State="RU",
        Manufacturer="KHRUN",
        Mass="19323",
        TotMass="0",
        Perigee="415",
        Apogee="422",
        Inc="51.64",
        IF="?",
        OpOrbit="LEO/I",
        AltNames="Zarya,ISS",
    ),
    satcat_row(
        "S25543",
        "25543",
        "Proton-K third stage",
        "R2",
        LDate="1998 Nov 20",
        Parent="Earth",
        DDate="1998 Nov 22?",
        Owner="RVSN",
        Mass="4000",
        MassFlag="?",
    ),
    satcat_row("S00005", "5", "Vanguard 1", "P", LDate="1958 Mar 17", Owner="NRL"),
    satcat_row("S99999", "99999", "Old Zarya mockup", "C", PLName="Zarya mockup"),
)
PSATCAT = tsv(
    (
        "JCAT Piece Name LDate TLast TOp TDate TF Program Plane Att Mvr Class "
        "Category Result Control Discipline UNState UNReg UNPeriod UNPerigee "
        "UNApogee UNInc DispEpoch DispPeri DispApo DispInc Comment"
    ).split(),
    [
        "S25544",
        "1998-067A",
        "Zarya",
        "1998 Nov 20",
        "*",
        "*",
        "*",
        "-",
        "ISS",
        "-",
        "-",
        "M",
        "C",
        "SS",
        "S",
        "-",
        "-",
        "RU*",
        "ST/SG/SER.E/346",
        "92",
        "350",
        "360",
        "51.6",
        "-",
        "-",
        "-",
        "-",
        "Space station core module",
    ],
)
ORGS = tsv(
    (
        "Code UCode StateCode Type Class TStart TStop ShortName Name Location "
        "Longitude Latitude Error Parent ShortEName EName UName"
    ).split(),
    [
        "NASA",
        "NASA",
        "US",
        "LA/O",
        "C",
        "1958 Oct 1",
        "*",
        "NASA",
        "National Aeronautics and Space Administration",
        "Washington, DC",
        "-77.0164",
        "38.8830",
        "0.01",
        "-",
        "NASA",
        "National Aeronautics and Space Administration",
        "-",
    ],
    [
        "RSA",
        "RSA",
        "RU",
        "O",
        "C",
        "1992 Feb 25",
        "*",
        "Roskosmos",
        "Gosudarstvennaya korporatsiya Roskosmos",
        "Moskva",
        "37.6",
        "55.75",
        "0.1",
        "-",
        "Roscosmos",
        "State Corporation Roscosmos",
        "Госкорпорация «Роскосмос»",
    ],
    ["US", "US", "US", "CY", "C", "1776 Jul 4", "*", "USA", "United States", "-"]
    + ["-"] * 4
    + ["USA", "United States", "-"],
    ["KHRUN", "KHRUN", "RU", "PL/LV", "C", "1993", "*", "GKNPTs"]
    + ["Khrunichev State Research and Production Space Center", "Moskva"]
    + ["-", "-", "-", "RSA", "Khrunichev", "Khrunichev Center", "-"],
)
TABLES = {
    "/tsv/cat/satcat.tsv": SATCAT,
    "/tsv/cat/psatcat.tsv": PSATCAT,
    "/tsv/tables/orgs.tsv": ORGS,
}


class FakeResponse:
    def __init__(self, text, status=200):
        self.status_code, self.text, self.headers = status, text, {}
        self.content = text.encode()

    def json(self):
        raise ValueError("not JSON")


class FakeGcat:
    """Serves the tables above, counting downloads; `script` holds replies
    to give first."""

    def __init__(self):
        self.sent = []
        self.script = []

    def get(self, url, params=None, headers=None, **options):
        path = url[len(BASE) :]
        self.sent.append(path)
        if self.script:
            return self.script.pop(0)
        if path in TABLES:
            return FakeResponse(TABLES[path])
        return FakeResponse("<html>Not Found</html>", status=404)


def source_with(cache=None, **options):
    source = GcatSource(
        user_agent="remmi-tests/1.0 (tests@example.org)",
        cache=cache,
        **options,
    )
    fake = FakeGcat()
    clock = {"now": 1000.0}

    def sleep(seconds):
        clock["now"] += seconds

    source._client._session = lambda: fake
    source._client._sleep = sleep
    source._client._clock = lambda: clock["now"]
    source._client._random = lambda: 0.0
    source.clock = lambda: clock["now"]
    source._replies.clock = lambda: clock["now"]
    return source, fake, clock


def test_vague_dates_at_their_precision():
    assert vague_date("1957 Oct  4 1928:34") == (
        Time("1957-10-04T19:28:34Z", precision="second"),
        "",
    )
    assert vague_date("2016 Jun 8 2355:57.345") == (
        Time("2016-06-08T23:55:57Z", precision="second"),
        "",
    )
    assert vague_date("2016 Jun 8 23h")[0].precision == "hour"
    assert vague_date("2016 Jun 8.5")[0] == Time(
        "2016-06-08T12:00:00Z",
        precision="hour",
    )
    assert vague_date("1958 Mar 17") == (Time("1958-03-17", precision="day"), "")
    assert vague_date("1957 Oct") == (Time("1957-10", precision="month"), "")
    assert vague_date("2016") == (Time("2016", precision="year"), "")
    assert vague_date("2016 Q3") == (Time("2016", precision="year"), "")
    assert vague_date("21C") == (Time("2001", precision="century"), "")
    assert vague_date("BC 200") == (Time("-0200", precision="year"), "")
    assert vague_date("2016 Jun 8?") == (
        Time("2016-06-08", precision="day"),
        "uncertain",
    )
    assert vague_date("2027 Jan 3s") == (
        Time("2027-01-03", precision="day"),
        "scheduled",
    )
    assert isinstance(vague_date("?")[0], SomeValue)
    assert vague_date("*") == (None, "")
    assert vague_date("-") == (None, "")
    assert vague_date("sometime soon") == (None, "")


def test_an_object_with_its_payload_details_and_owners():
    source, fake, _ = source_with()
    pulled = source.pull([25544])
    iss = pulled.entity("norad:25544")
    assert iss.label() == "ISS (Zarya)"
    assert iss.aliases == {"": ["FGB", "Zarya", "ISS"]}
    assert iss.description() == (
        "payload launched in 1998, owned by Roscosmos and NASA"
    )
    assert iss.types == [Resource(SPACE + "type:payload")]
    assert iss.value(space("object_type")) == "PAYLOAD"
    assert iss.value(space("gcat_id")) == ExternalId("S25544")
    assert iss.value(space("cospar_id")) == ExternalId("1998-067A")
    assert iss.value(space("launch_date")) == Time(
        "1998-11-20T06:40:07Z",
        precision="second",
    )
    assert iss.value(space("parent")) == Resource("urn:norad:25543")
    assert iss.values(space("owner")) == [gcat_org("RSA"), gcat_org("NASA")]
    assert iss.value(space("state")) == gcat_org("RU")
    assert iss.value(space("manufacturer")) == gcat_org("KHRUN")
    assert iss.value(space("mass")) == Quantity(Decimal("19323"), unit=KILOGRAM)
    assert iss.values(space("total_mass")) == []  # 0: attached, not weightless
    assert iss.value(space("perigee")) == Quantity(Decimal("415"), unit=KILOMETRE)
    inclination = iss.statements(space("inclination"))[0]
    assert inclination.qualifier(space("value_quality")) == "estimate"
    assert iss.value(space("orbit_category")) == "LEO/I"
    # From the payload catalog:
    assert iss.value(space("program")) == "ISS"
    assert iss.value(space("mission_class")) == "civil government"
    assert iss.value(space("un_state")) == gcat_org("RU")
    assert iss.value(space("un_registration")) == ExternalId("ST/SG/SER.E/346")
    assert iss.values(space("end_of_operations")) == []  # "*": still operating
    assert iss.value(space("comment")) == "Space station core module"
    assert sorted(fake.sent) == sorted(TABLES)  # each table once


def test_stubs_name_organizations_parents_and_kinds():
    source, _, _ = source_with()
    pulled = source.pull(["S25544"])
    assert pulled.stubs[gcat_org("NASA")].label("en") == (
        "National Aeronautics and Space Administration"
    )
    roscosmos = pulled.stubs[gcat_org("RSA")]
    assert roscosmos.label() == "State Corporation Roscosmos"  # English first
    assert roscosmos.label("ru") == "State Corporation Roscosmos"  # none in ru
    assert pulled.stubs[Resource("urn:norad:25543")].label() == ("Proton-K third stage")
    assert pulled.stubs[Resource(SPACE + "type:payload")].label() == "payload"
    assert pulled.properties[space("manufacturer")].label() == "manufacturer"
    assert pulled.properties[space("mass")].label() == "launch mass"


def test_uncertain_dates_and_departures():
    source, _, _ = source_with()
    stage = source.pull(["norad:25543"]).entity("norad:25543")
    assert stage.types == [Resource(SPACE + "type:rocket-stage")]
    assert stage.value(space("departed_from")) == "Earth"
    end = stage.statements(space("phase_end_date"))[0]
    assert end.value == Time("1998-11-22", precision="day")
    assert end.qualifier(space("date_quality")) == "uncertain"
    mass = stage.statements(space("mass"))[0]
    assert mass.qualifier(space("value_quality")) == "estimate"


def test_organizations_as_entities_in_remmi_orgs_terms():
    source, _, _ = source_with()
    pulled = source.pull(["gcat:org:KHRUN"])
    khrunichev = pulled.entity("gcat:org:KHRUN")
    assert khrunichev.labels == {
        "": "Khrunichev State Research and Production Space Center",
        "en": "Khrunichev Center",
    }
    assert khrunichev.types == [
        org_type("spacecraft manufacturer"),
        org_type("launch vehicle manufacturer"),
    ]
    assert khrunichev.description() == "spacecraft manufacturer in Moskva"
    assert khrunichev.value(org_field("country")) == gcat_org("RU")
    assert khrunichev.value(org_field("parent")) == gcat_org("RSA")
    assert khrunichev.value(org_field("established")) == Time("1993", precision="year")
    assert khrunichev.values(org_field("dissolved")) == []
    assert khrunichev.value(org_field("sector")) == "civil government"
    nasa = source.pull(["gcat:org:NASA"]).entity("gcat:org:NASA")
    assert nasa.value(org_field("coordinates")).latitude == pytest.approx(38.883)
    assert pulled.stubs[gcat_org("RSA")].label("en") == "State Corporation Roscosmos"


def test_search_ranks_exact_names_first():
    source, fake, _ = source_with()
    assert [entity.label() for entity in source.search("third")] == [
        "Proton-K third stage",
    ]
    # An exact name (ISS's alias "Zarya") before a name starting with the
    # text (the mockup's pre-launch name, "Zarya mockup").
    found = source.search("zarya")
    assert [entity.label() for entity in found] == [
        "ISS (Zarya)",
        "Old Zarya mockup",
    ]
    assert [entity.label() for entity in source.search("mock")] == [
        "Old Zarya mockup",
    ]
    assert source.search("  ") == []
    assert [entity.resource for entity in source.search_orgs("roscosmos")] == [
        gcat_org("RSA"),
    ]
    downloads = len(fake.sent)
    source.search("Vanguard 1")
    assert len(fake.sent) == downloads  # the index answers


def test_ids_in_every_form():
    source, _, _ = source_with()
    assert source.resource(25544) == Resource("urn:norad:25544")
    assert source.resource("S25544") == Resource("urn:norad:25544")
    assert source.resource("A00123") == Resource(GCAT + "A00123")
    assert source.resource("gcat:A00123") == Resource(GCAT + "A00123")
    assert source.resource("gcat:org:NASA") == gcat_org("NASA")
    assert Resource(GCAT + "A00123").id == "gcat:A00123"
    with pytest.raises(ValueError):
        GcatSource(catalogs=("psatcat",))


def test_tables_are_downloaded_at_most_once_a_day(tmp_path):
    cache = ResponseCache(tmp_path / "cache.sqlite")
    source, fake, clock = source_with(cache=cache)
    source.table("satcat")
    source.table("satcat")
    assert fake.sent == ["/tsv/cat/satcat.tsv"]
    other, other_fake, other_clock = source_with(cache=cache)
    other_clock["now"] = clock["now"]
    other.table("satcat")  # from the cache: another process, same day
    assert other_fake.sent == []
    clock["now"] += 86401
    source.table("satcat")
    assert fake.sent == ["/tsv/cat/satcat.tsv"] * 2


def test_an_error_page_is_refused_and_not_cached(tmp_path):
    cache = ResponseCache(tmp_path / "cache.sqlite")
    source, fake, _ = source_with(cache=cache)
    fake.script.append(FakeResponse("<html>Down for maintenance</html>"))
    with pytest.raises(ServiceError):
        source.table("satcat")
    assert source.table("satcat").row("S00005")["Name"] == "Vanguard 1"


def test_a_missing_payload_catalog_is_empty_not_an_error():
    source, _, _ = source_with(catalogs=("satcat", "auxcat"))
    TABLES["/tsv/cat/auxcat.tsv"] = tsv(
        SATCAT_COLUMNS,
        satcat_row("A00123", "NNA", "Lost cubesat", "P", LDate="2020 Jan"),
    )
    try:
        lost = source.pull(["A00123"]).entity("gcat:A00123")
    finally:
        del TABLES["/tsv/cat/auxcat.tsv"]
    assert lost.label() == "Lost cubesat"
    assert lost.value(space("launch_date")) == Time("2020-01", precision="month")
    assert lost.values(space("norad_number")) == []


def test_frames_and_attribution():
    pytest.importorskip("pandas")
    source, _, _ = source_with()
    table = source.frame("satcat")
    assert list(table["Satcat"]) == [25544, 25543, 5, 99999]
    assert table.loc[0, "LDate"] == "1998 Nov 20 0640:07"
    assert source.attribution() == ATTRIBUTION
    assert "McDowell" in ATTRIBUTION and "CC-BY" in ATTRIBUTION
