"""RorSource against a fake ROR: records as entities (names, types,
places, relationships, external ids), stubs, same_as, search with filters
and pages, affiliation matching, lookups by external id, ROR's budget, and
caching."""

import pytest

from remmi import ResponseCache, ServiceError
from remmi.knowledge import Coordinate, ExternalId, Resource, Time, Url
from remmi.knowledge.places import COUNTRY, GEONAMES, place_name
from remmi.orgs import RorSource, field, org_type, ror_resource

PISA = "https://ror.org/03ad39j10"
SANT_ANNA = "https://ror.org/025602r80"
INFN = "https://ror.org/005ta0471"

PISA_RECORD = {
    "id": PISA,
    "names": [
        {
            "value": "Università di Pisa",
            "types": ["ror_display", "label"],
            "lang": "it",
        },
        {"value": "University of Pisa", "types": ["label"], "lang": "en"},
        {"value": "UNIPI", "types": ["acronym"], "lang": None},
        {"value": "Pisa University", "types": ["alias"], "lang": "en"},
    ],
    "types": ["education", "funder"],
    "status": "active",
    "established": 1343,
    "locations": [
        {
            "geonames_id": 3170647,
            "geonames_details": {
                "name": "Pisa",
                "lat": 43.70853,
                "lng": 10.4036,
                "country_code": "IT",
                "country_name": "Italy",
            },
        },
    ],
    "relationships": [
        {"type": "related", "label": "Sant'Anna School", "id": SANT_ANNA},
        {
            "type": "child",
            "label": "Pisa Physics Lab",
            "id": "https://ror.org/0abcdef12",
        },
        {"type": "unheard-of", "label": "Mystery", "id": INFN},
    ],
    "external_ids": [
        {"type": "wikidata", "all": ["Q645663"], "preferred": None},
        {
            "type": "isni",
            "all": ["0000 0004 1757 3729", "0000 0001 0000 0001"],
            "preferred": "0000 0004 1757 3729",
        },
        {"type": "fundref", "all": ["501100004463"], "preferred": "501100004463"},
        {"type": "orgref", "all": ["12345"], "preferred": None},
    ],
    "links": [
        {"type": "website", "value": "https://www.unipi.it"},
        {
            "type": "wikipedia",
            "value": "https://en.wikipedia.org/wiki/University_of_Pisa",
        },
    ],
    "domains": ["unipi.it"],
    "admin": {"last_modified": {"date": "2026-11-01", "schema_version": "2.1"}},
}
SANT_ANNA_RECORD = {
    "id": SANT_ANNA,
    "names": [
        {
            "value": "Sant'Anna School of Advanced Studies",
            "types": ["ror_display", "label"],
            "lang": None,
        },
    ],
    "types": ["education"],
    "status": "inactive",
    "locations": [],
    "relationships": [{"type": "related", "label": "Pisa", "id": PISA}],
    "external_ids": [],
    "links": [],
}
RECORDS = {"03ad39j10": PISA_RECORD, "025602r80": SANT_ANNA_RECORD}


class FakeResponse:
    def __init__(self, body, status=200, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}
        self.text = str(body)

    def json(self):
        return self._body


class FakeRor:
    """Answers single records, searches, and affiliation matches from the
    tables above, recording each request; `script` holds replies to give
    first."""

    def __init__(self):
        self.sent = []
        self.script = []
        self.search_total = 2

    def get(self, url, params=None, headers=None, **options):
        self.sent.append((url, dict(params or {}), dict(headers or {})))
        if self.script:
            return self.script.pop(0)
        if "/organizations/" in url:
            local = url.rsplit("/", 1)[-1]
            if local in RECORDS:
                return FakeResponse(RECORDS[local])
            return FakeResponse({"errors": ["not found"]}, status=404)
        params = params or {}
        if "affiliation" in params:
            return FakeResponse(
                {
                    "number_of_results": 2,
                    "items": [
                        {
                            "substring": params["affiliation"],
                            "score": 1.0,
                            "matching_type": "EXACT",
                            "chosen": True,
                            "organization": PISA_RECORD,
                        },
                        {
                            "substring": params["affiliation"],
                            "score": 0.6,
                            "matching_type": "FUZZY",
                            "chosen": False,
                            "organization": SANT_ANNA_RECORD,
                        },
                    ],
                },
            )
        page = int(params.get("page", "1"))
        items = [PISA_RECORD, SANT_ANNA_RECORD] if page == 1 else [SANT_ANNA_RECORD]
        return FakeResponse({"number_of_results": self.search_total, "items": items})


def source_with(cache=None, **options):
    """A RorSource answered by FakeRor, on a fake clock."""
    source = RorSource(
        user_agent="remmi-tests/1.0 (tests@example.org)", cache=cache, **options
    )
    fake = FakeRor()
    clock = {"now": 1000.0, "waits": []}

    def sleep(seconds):
        clock["waits"].append(seconds)
        clock["now"] += seconds

    source._client._session = lambda: fake
    source._client._sleep = sleep
    source._client._clock = lambda: clock["now"]
    source._client._random = lambda: 0.0
    return source, fake, clock


def test_ids_short_forms_and_iris():
    assert ror_resource("03ad39j10") == Resource(PISA)
    assert ror_resource("ror:03ad39j10") == Resource(PISA)
    assert ror_resource("http://ror.org/03AD39J10/") == Resource(PISA)
    assert Resource(PISA).id == "ror:03ad39j10"
    with pytest.raises(ValueError):
        ror_resource("University of Pisa")
    source, _, _ = source_with()
    assert source.resource(COUNTRY + "IT") == Resource(COUNTRY + "IT")


def test_a_full_pull_types_every_value():
    source, _, _ = source_with()
    pulled = source.pull(["ror:03ad39j10"])
    pisa = pulled.entities[Resource(PISA)]
    assert pisa.labels == {
        "": "Università di Pisa",
        "it": "Università di Pisa",
        "en": "University of Pisa",
    }
    assert pisa.label("en") == "University of Pisa"
    assert pisa.label("de") == "University of Pisa"  # English, as everywhere
    assert pisa.label("") == "Università di Pisa"  # the display name
    assert pisa.aliases == {"": ["UNIPI"], "en": ["Pisa University"]}
    assert pisa.description() == "education, funder organization in Pisa, Italy"
    assert pisa.types == [org_type("education"), org_type("funder")]
    assert pisa.values(field("acronym")) == ["UNIPI"]
    assert pisa.value(field("established")) == Time("1343", precision="year")
    assert pisa.value(field("location")) == Resource(GEONAMES + "3170647/")
    assert pisa.value(field("coordinates")) == Coordinate(43.70853, 10.4036)
    assert pisa.value(field("country")) == Resource(COUNTRY + "IT")
    assert pisa.value(field("related")) == Resource(SANT_ANNA)
    assert pisa.value(field("child")) == Resource("https://ror.org/0abcdef12")
    assert Resource(INFN) not in pisa.values(field("related"))  # unknown kind
    assert pisa.value(field("website")) == Url("https://www.unipi.it")
    assert pisa.values(field("domain")) == ["unipi.it"]
    assert pisa.value(field("ror_id")) == ExternalId("03ad39j10")
    assert pisa.modified == "2026-11-01"
    # ISNIs: the preferred one is the best rank; the other stays, normal.
    assert pisa.values(field("isni")) == [ExternalId("0000 0004 1757 3729")]
    assert len(pisa.statements(field("isni"), ranks="all")) == 2
    assert pisa.values(field("orgref")) == [ExternalId("12345")]  # a newer type


def test_neighbors_get_stubs_from_relationships_and_places_their_names():
    source, fake, _ = source_with()
    pulled = source.pull(["03ad39j10"])
    assert len(fake.sent) == 1  # the record; neighbors named by relationships
    assert pulled.stubs[Resource(SANT_ANNA)].label() == "Sant'Anna School"
    assert pulled.stubs[Resource(GEONAMES + "3170647/")].label() == "Pisa"
    assert pulled.stubs[Resource(COUNTRY + "IT")].label() == "Italy"
    assert place_name(Resource(COUNTRY + "IT")) == "Italy"
    assert pulled.stubs[org_type("funder")].label() == "funder"
    assert pulled.properties[field("isni")].label() == "ISNI"
    assert pulled.properties[field("orgref")].label() == "orgref"


def test_neighbor_records_fetches_each_neighbor_for_types():
    source, fake, _ = source_with(neighbor_records=True)
    pulled = source.pull(["03ad39j10"])
    sant_anna = pulled.stubs[Resource(SANT_ANNA)]
    assert sant_anna.label() == "Sant'Anna School of Advanced Studies"
    assert sant_anna.types == (org_type("education"),)
    assert sant_anna.description() == "education organization (inactive)"
    asked = [url.rsplit("/", 1)[-1] for url, _, _ in fake.sent]
    assert asked == ["03ad39j10", "025602r80", "0abcdef12"]
    assert Resource("https://ror.org/0abcdef12") not in pulled.stubs  # a 404


def test_same_as_wikidata_and_dbpedia():
    source, _, _ = source_with()
    pulled = source.pull(["03ad39j10"])
    assert source.same_as_of(pulled.entities[Resource(PISA)]) == {
        Resource("http://www.wikidata.org/entity/Q645663"),
        Resource("http://dbpedia.org/resource/University_of_Pisa"),
    }


def test_unknown_organizations_are_left_out():
    source, _, _ = source_with()
    pulled = source.pull(["0zzzzzz99"])
    assert pulled.entities == {}


def test_search_filters_and_pages():
    source, fake, _ = source_with()
    fake.search_total = 25  # two pages
    found = source.search(
        "Pisa",
        types="education",
        country="it",
        status="active",
        limit=21,
    )
    assert [entity.resource.iri for entity in found] == [PISA, SANT_ANNA, SANT_ANNA]
    first = fake.sent[0][1]
    assert first["query"] == "Pisa"
    assert first["filter"] == (
        "types:education,locations.geonames_details.country_code:IT,status:active"
    )
    assert [params["page"] for _, params, _ in fake.sent] == ["1", "2"]


def test_search_stops_at_the_limit_and_found_records_need_no_request():
    source, fake, _ = source_with()
    fake.search_total = 25
    assert len(source.search("Pisa", limit=1)) == 1
    assert len(fake.sent) == 1
    source.pull(["03ad39j10"])  # seen in the search
    assert len(fake.sent) == 1


def test_affiliation_matching_and_the_chosen_one():
    source, fake, _ = source_with()
    text = "Dept. of Physics, Univ. of Pisa, Italy"
    matches = source.affiliation(text)
    assert [match.chosen for match in matches] == [True, False]
    assert matches[0].entity.resource == Resource(PISA)
    assert matches[0].score == 1.0
    assert matches[0].matching_type == "EXACT"
    assert matches[1].substring == text
    assert source.match(text).resource == Resource(PISA)
    assert fake.sent[0][1] == {"affiliation": text}


def test_lookup_keeps_only_records_listing_the_id():
    source, fake, _ = source_with()
    found = source.lookup("0000000417573729")  # ISNIs compare without spaces
    assert [entity.resource.iri for entity in found] == [PISA]
    assert fake.sent[0][1]["query"] == '"0000000417573729"'
    assert source.lookup("  ") == []


def test_the_budget_depends_on_a_client_id_which_is_sent_but_never_shown():
    plain, _, _ = source_with()
    assert plain._client.rate_limits == {300.0: 50}
    keyed = RorSource(client_id="SECRET-ID")
    assert keyed._client.rate_limits == {300.0: 2000}
    assert "SECRET" not in repr(keyed)
    fake = FakeRor()
    keyed._client._session = lambda: fake
    keyed.search("Pisa", limit=1)
    assert fake.sent[0][2]["Client-Id"] == "SECRET-ID"
    assert "Client-Id" not in plain._client._headers


def test_a_too_long_retry_after_is_an_error_not_a_wait():
    source, fake, _ = source_with()
    fake.script.append(FakeResponse({}, status=429, headers={"Retry-After": "3600"}))
    with pytest.raises(ServiceError) as raised:
        source.search("Pisa")
    assert raised.value.retry_after == 3600


def test_records_and_searches_are_cached_without_the_client_id(tmp_path):
    cache = ResponseCache(tmp_path / "cache.sqlite")
    first, fake, _ = source_with(cache=cache)
    first.pull(["03ad39j10"])
    first.search("Pisa", limit=1)
    assert len(fake.sent) == 2
    second, fake, _ = source_with(cache=cache)
    pulled = second.pull(["03ad39j10"])
    assert pulled.entities[Resource(PISA)].label("en") == "University of Pisa"
    second.search("Pisa", limit=1)
    assert fake.sent == []
    stored = repr(cache.stats().purposes)
    assert "organization registry" in stored
