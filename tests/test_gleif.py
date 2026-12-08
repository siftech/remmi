"""GleifSource against a fake GLEIF: records as entities (names, legal
forms, places, ids), parents, reporting exceptions, and children, stubs
without extra requests, batches, search and fuzzy search, the budget, and
caching."""

import pytest

from remmi import ResponseCache
from remmi.knowledge import ExternalId, NoValue, Resource, SomeValue, Time
from remmi.knowledge.places import COUNTRY, SUBDIVISION
from remmi.orgs import GleifSource, field, legal_form, lei_resource, org_type

BASE = "https://api.gleif.org/api/v1"
SIEMENS = "W38RGI023J3WT1HWRP32"
HOLDING = "529900F4QFR8K1M6JK51"
CHILD = "5299000J2N45DDNE4Y28"
LONER = "5493001KJTIIGC8Y1R12"


def record(lei, name, *, links=None, **entity):
    """A lei-records resource, as GLEIF sends it."""
    return {
        "type": "lei-records",
        "id": lei,
        "attributes": {
            "lei": lei,
            "entity": {
                "legalName": {"name": name, "language": "de"},
                "status": "ACTIVE",
                "category": "GENERAL",
                "legalAddress": {
                    "language": "de",
                    "addressLines": ["Werner-von-Siemens-Straße 1"],
                    "city": "München",
                    "region": "DE-BY",
                    "country": "DE",
                    "postalCode": "80333",
                },
                **entity,
            },
            "registration": {
                "status": "ISSUED",
                "lastUpdateDate": "2026-11-20T08:00:00Z",
            },
            "bic": [],
        },
        "relationships": links or {},
    }


SIEMENS_RECORD = record(
    SIEMENS,
    "Siemens Aktiengesellschaft",
    links={
        "direct-parent": {
            "links": {"lei-record": f"{BASE}/lei-records/{SIEMENS}/direct-parent"},
        },
        "ultimate-parent": {
            "links": {
                "reporting-exception": (
                    f"{BASE}/lei-records/{SIEMENS}/ultimate-parent-reporting-exception"
                ),
            },
        },
        "direct-children": {
            "links": {"related": f"{BASE}/lei-records/{SIEMENS}/direct-children"},
        },
    },
    otherNames=[
        {"name": "Siemens AG", "language": "de", "type": "TRADING_OR_OPERATING_NAME"},
        {
            "name": "Siemens Corporation",
            "language": "en",
            "type": "ALTERNATIVE_LANGUAGE_LEGAL_NAME",
        },
        {"name": "Siemens & Halske", "language": "de", "type": "PREVIOUS_LEGAL_NAME"},
    ],
    legalForm={"id": "SQKS", "other": None},
    jurisdiction="DE",
    registeredAt={"id": "RA000197", "other": None},
    registeredAs="HRB 6684",
    creationDate="1847-10-12T00:00:00+01:00",
    headquartersAddress={
        "addressLines": ["Werner-von-Siemens-Straße 1"],
        "city": "München",
        "country": "DE",
    },
    successorEntities=[{"lei": LONER, "name": "Somebody"}, {"lei": None, "name": "x"}],
)
SIEMENS_RECORD["attributes"]["bic"] = ["SIEMDEMMXXX"]
SIEMENS_RECORD["attributes"]["ocid"] = "de/K1101R_HRB6684"
HOLDING_RECORD = record(
    HOLDING, "Siemens Holding GmbH", legalForm={"id": "8888", "other": "GmbH & Co. KG"}
)
CHILD_RECORD = record(
    CHILD, "Siemens Mobility GmbH", category="BRANCH", status="INACTIVE"
)
LONER_RECORD = record(LONER, "Lone Fund", category="FUND", jurisdiction="US-DE")
RECORDS = {
    lei: value
    for lei, value in (
        (SIEMENS, SIEMENS_RECORD),
        (HOLDING, HOLDING_RECORD),
        (CHILD, CHILD_RECORD),
        (LONER, LONER_RECORD),
    )
}


class FakeResponse:
    def __init__(self, body, status=200, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}
        self.text = str(body)

    def json(self):
        return self._body


class FakeGleif:
    """Answers batches, relationship links, legal forms, searches, and
    fuzzy completions, recording each request."""

    def __init__(self):
        self.sent = []

    def get(self, url, params=None, headers=None, **options):
        params = dict(params or {})
        self.sent.append((url, params, dict(headers or {})))
        path = url[len(BASE) :]
        if path == "/lei-records" and "filter[lei]" in params:
            wanted = params["filter[lei]"].split(",")
            return FakeResponse(
                {"data": [RECORDS[lei] for lei in wanted if lei in RECORDS]}
            )
        if path == "/lei-records":
            page = int(params.get("page[number]", "1"))
            data = [SIEMENS_RECORD, HOLDING_RECORD] if page == 1 else [CHILD_RECORD]
            return FakeResponse(
                {
                    "data": data,
                    "meta": {"pagination": {"currentPage": page, "lastPage": 2}},
                },
            )
        if path.endswith("/direct-parent"):
            return FakeResponse({"data": HOLDING_RECORD})
        if path.endswith("/ultimate-parent-reporting-exception"):
            return FakeResponse(
                {
                    "data": {
                        "type": "reporting-exceptions",
                        "attributes": {
                            "lei": SIEMENS,
                            "category": "ULTIMATE_ACCOUNTING_CONSOLIDATION_PARENT",
                            "reason": "NON_CONSOLIDATING",
                        },
                    },
                },
            )
        if path.endswith("/direct-children"):
            return FakeResponse(
                {
                    "data": [CHILD_RECORD],
                    "meta": {"pagination": {"total": 7, "lastPage": 7}},
                },
            )
        if path == "/entity-legal-forms/SQKS":
            return FakeResponse(
                {
                    "data": {
                        "attributes": {
                            "code": "SQKS",
                            "names": [
                                {
                                    "localName": "Aktiengesellschaft",
                                    "languageCode": "de",
                                },
                            ],
                        },
                    },
                },
            )
        if path == "/fuzzycompletions":
            return FakeResponse(
                {
                    "data": [
                        {
                            "type": "fuzzycompletions",
                            "attributes": {"value": "Siemens Aktiengesellschaft"},
                            "relationships": {
                                "lei-records": {
                                    "data": {"type": "lei-records", "id": SIEMENS}
                                },
                            },
                        },
                        {"type": "fuzzycompletions", "attributes": {"value": "no LEI"}},
                    ],
                },
            )
        return FakeResponse({"errors": [{"title": "Not Found"}]}, status=404)


def source_with(cache=None, **options):
    """A GleifSource answered by FakeGleif, on a fake clock."""
    source = GleifSource(
        user_agent="remmi-tests/1.0 (tests@example.org)", cache=cache, **options
    )
    fake = FakeGleif()
    clock = {"now": 1000.0}

    def sleep(seconds):
        clock["now"] += seconds

    source._client._session = lambda: fake
    source._client._sleep = sleep
    source._client._clock = lambda: clock["now"]
    source._client._random = lambda: 0.0
    return source, fake


def paths(fake):
    return [url[len(BASE) :] for url, _, _ in fake.sent]


def test_leis_in_any_form():
    assert lei_resource(f"lei:{SIEMENS.lower()}") == Resource(f"urn:lei:{SIEMENS}")
    assert lei_resource(f"urn:lei:{SIEMENS}") == lei_resource(SIEMENS)
    assert Resource(f"urn:lei:{SIEMENS}").id == f"lei:{SIEMENS}"
    with pytest.raises(ValueError):
        lei_resource("Siemens")
    source, _ = source_with()
    assert source.resource(COUNTRY + "DE") == Resource(COUNTRY + "DE")


def test_a_record_types_every_value():
    source, _ = source_with()
    siemens = source.pull([SIEMENS]).entity(f"lei:{SIEMENS}")
    assert siemens.labels == {
        "": "Siemens Aktiengesellschaft",
        "de": "Siemens Aktiengesellschaft",
        "en": "Siemens Corporation",
    }
    assert siemens.aliases == {"de": ["Siemens AG", "Siemens & Halske"]}
    assert siemens.description() == "legal entity in München, DE"
    assert siemens.types == [org_type("legal entity")]
    assert siemens.value(field("trading_name")) == "Siemens AG"
    assert siemens.value(field("previous_name")) == "Siemens & Halske"
    assert siemens.value(field("status")) == "active"
    assert siemens.value(field("registration_status")) == "issued"
    assert siemens.value(field("legal_form")) == legal_form("SQKS")
    assert siemens.value(field("jurisdiction")) == Resource(COUNTRY + "DE")
    assert siemens.value(field("country")) == Resource(COUNTRY + "DE")
    assert siemens.value(field("subdivision")) == Resource(SUBDIVISION + "DE-BY")
    assert siemens.value(field("city")) == "München"
    assert siemens.value(field("legal_address")) == (
        "Werner-von-Siemens-Straße 1, München, DE-BY 80333, DE"
    )
    assert siemens.value(field("registration_authority")) == ExternalId("RA000197")
    assert siemens.value(field("registration_number")) == ExternalId("HRB 6684")
    assert siemens.value(field("established")) == Time("1847-10-12", precision="day")
    assert siemens.value(field("bic")) == ExternalId("SIEMDEMMXXX")
    assert siemens.values(field("successor")) == [lei_resource(LONER)]
    assert siemens.value(field("lei")) == ExternalId(SIEMENS)
    assert siemens.modified == "2026-11-20T08:00:00Z"


def test_parents_exceptions_and_children():
    source, fake = source_with()
    pulled = source.pull([SIEMENS])
    siemens = pulled.entity(f"lei:{SIEMENS}")
    assert siemens.value(field("direct_parent")) == lei_resource(HOLDING)
    exception = siemens.statements(field("ultimate_parent"))[0]
    assert isinstance(exception.value, SomeValue)
    assert exception.qualifier(field("exception_reason")) == "NON_CONSOLIDATING"
    assert siemens.values(field("direct_child")) == [lei_resource(CHILD)]
    assert siemens.raw["related"]["direct-children-total"] == 7
    # Parents and children came as records: their stubs needed no requests.
    assert pulled.stubs[lei_resource(HOLDING)].label() == "Siemens Holding GmbH"
    child = pulled.stubs[lei_resource(CHILD)]
    assert child.types == (org_type("branch"),)
    assert child.description() == "branch in München, DE (inactive)"
    assert pulled.stubs[legal_form("SQKS")].label() == "Aktiengesellschaft"
    assert pulled.stubs[Resource(SUBDIVISION + "DE-BY")].label() == "DE-BY"
    assert pulled.properties[field("direct_parent")].label() == (
        "direct parent (accounting consolidation)"
    )
    assert paths(fake) == [
        "/lei-records",
        f"/lei-records/{SIEMENS}/direct-parent",
        f"/lei-records/{SIEMENS}/ultimate-parent-reporting-exception",
        f"/lei-records/{SIEMENS}/direct-children",
        "/lei-records",  # the one neighbor not yet in hand: its successor
        "/entity-legal-forms/SQKS",
    ]
    assert fake.sent[4][1]["filter[lei]"] == LONER
    assert fake.sent[3][1]["page[size]"] == "200"
    assert fake.sent[0][2]["Accept"] == "application/vnd.api+json"


def test_no_known_person_is_no_value():
    source, fake = source_with()
    reason = {"reason": "NO_KNOWN_PERSON"}
    from remmi.orgs.gleif import gleif_entity

    entity = gleif_entity(LONER_RECORD, {"direct-parent": reason})
    assert isinstance(entity.value(field("direct_parent")), NoValue)
    assert entity.value(field("jurisdiction")) == Resource(SUBDIVISION + "US-DE")
    assert entity.types == [org_type("fund")]


def test_without_relationships_a_pull_is_one_batch():
    source, fake = source_with(relationships=False)
    pulled = source.pull([SIEMENS, LONER, HOLDING, "00000000000000000000"])
    assert set(pulled.entities) == {
        lei_resource(lei) for lei in (SIEMENS, LONER, HOLDING)
    }
    assert paths(fake) == ["/lei-records", "/entity-legal-forms/SQKS"]  # + a stub
    assert fake.sent[0][1]["filter[lei]"].count(",") == 3


def test_a_placeholder_legal_form_keeps_its_text():
    source, _ = source_with(relationships=False)
    holding = source.pull([HOLDING]).entity(f"lei:{HOLDING}")
    assert holding.value(field("legal_form")) == "GmbH & Co. KG"


def test_same_as_opencorporates():
    source, _ = source_with(relationships=False)
    siemens = source.pull([SIEMENS]).entity(f"lei:{SIEMENS}")
    assert source.same_as_of(siemens) == {
        Resource("https://opencorporates.com/companies/de/k1101r_hrb6684"),
    }


def test_search_filters_and_pages_then_pulls_from_memory():
    source, fake = source_with()
    found = source.search("Siemens", country="de", status="active", limit=3)
    assert [entity.labels[""] for entity in found] == [
        "Siemens Aktiengesellschaft",
        "Siemens Holding GmbH",
        "Siemens Mobility GmbH",
    ]
    first = fake.sent[0][1]
    assert first["filter[fulltext]"] == "Siemens"
    assert first["filter[entity.legalAddress.country]"] == "DE"
    assert first["filter[entity.status]"] == "ACTIVE"
    assert first["page[size]"] == "3"
    assert len(fake.sent) == 2
    source.pull([HOLDING])  # its record is in hand
    assert len(fake.sent) == 2


def test_legal_names_only():
    source, fake = source_with()
    source.search("Siemens", legal_name_only=True, limit=1)
    assert fake.sent[0][1]["filter[entity.legalName]"] == "Siemens"
    assert "filter[fulltext]" not in fake.sent[0][1]


def test_fuzzy_finds_leis_then_their_records():
    source, fake = source_with()
    found = source.fuzzy("Siemns Aktiengeselschaft")
    assert [entity.resource for entity in found] == [lei_resource(SIEMENS)]
    assert fake.sent[0][1] == {
        "field": "entity.legalName",
        "q": "Siemns Aktiengeselschaft",
    }
    assert paths(fake) == ["/fuzzycompletions", "/lei-records"]


def test_the_budget_is_under_gleifs_sixty_a_minute():
    source, _ = source_with()
    assert source._client.rate_limits == {60.0: 50}


def test_entities_and_searches_are_cached(tmp_path):
    cache = ResponseCache(tmp_path / "cache.sqlite")
    first, fake = source_with(cache=cache)
    first.pull([SIEMENS])
    first.search("Siemens", limit=1)
    assert len(fake.sent) == 7
    second, fake = source_with(cache=cache)
    siemens = second.pull([SIEMENS]).entity(f"lei:{SIEMENS}")
    assert siemens.value(field("direct_parent")) == lei_resource(HOLDING)
    second.search("Siemens", limit=1)
    assert fake.sent == []
