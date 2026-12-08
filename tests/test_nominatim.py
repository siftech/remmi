"""NominatimSource against a fake Nominatim: the usage policy (a custom
User-Agent, one request a second, caching, the request cap), places as
entities joined to remmi's place names, search, reverse, and pulls."""

from decimal import Decimal

import pytest

from remmi import ResponseCache
from remmi.geo import ATTRIBUTION, NominatimSource, RequestCapReached, osm_resource
from remmi.geo.nominatim import GEO, osm_tag
from remmi.knowledge import Coordinate, ExternalId, Quantity, Resource, Url
from remmi.knowledge.places import COUNTRY, SUBDIVISION

BASE = "https://nominatim.openstreetmap.org"
AGENT = "remmi-tests/1.0 (tests@example.org)"

PISA = {
    "place_id": 103939612,
    "licence": "Data © OpenStreetMap contributors, ODbL 1.0. http://osm.org/copyright",
    "osm_type": "relation",
    "osm_id": 42527,
    "lat": "43.7159395",
    "lon": "10.4018624",
    "category": "boundary",
    "type": "administrative",
    "place_rank": 16,
    "importance": 0.68,
    "addresstype": "city",
    "name": "Pisa",
    "display_name": "Pisa, Toscana, Italia",
    "address": {
        "city": "Pisa",
        "state": "Toscana",
        "ISO3166-2-lvl4": "IT-52",
        "ISO3166-2-lvl6": "IT-PI",
        "country": "Italia",
        "country_code": "it",
    },
    "extratags": {
        "wikidata": "Q13375",
        "wikipedia": "it:Pisa",
        "population": "90,118",
        "website": "https://www.comune.pisa.it",
        "capital": "6",
    },
    "namedetails": {
        "name": "Pisa",
        "name:en": "Pisa",
        "name:ru": "Пиза",
        "official_name": "Comune di Pisa",
        "name:prefix": "Comune di",
    },
    "boundingbox": ["43.6", "43.8", "10.2", "10.5"],
}
TOWER = {
    "osm_type": "way",
    "osm_id": 25429894,
    "lat": "43.7229",
    "lon": "10.3966",
    "category": "man_made",
    "type": "tower",
    "place_rank": 30,
    "name": "Torre di Pisa",
    "display_name": "Torre di Pisa, Piazza del Duomo, Pisa, Toscana, Italia",
    "address": {"city": "Pisa", "postcode": "56126", "country_code": "it"},
    "extratags": {"wikipedia": "en:Leaning Tower of Pisa", "wikidata": "Q39054"},
    "namedetails": {"name": "Torre di Pisa", "name:en": "Leaning Tower of Pisa"},
}


class FakeResponse:
    def __init__(self, body, status=200):
        self.status_code, self._body, self.headers = status, body, {}
        self.text = str(body)

    def json(self):
        return self._body


class FakeNominatim:
    """Answers /search, /reverse, and /lookup, recording each request with
    its headers and when it was sent (by the fake clock)."""

    def __init__(self, clock):
        self.clock = clock
        self.sent = []

    def get(self, url, params=None, headers=None, **options):
        params = dict(params or {})
        self.sent.append(
            (url[len(BASE) :], params, dict(headers or {}), self.clock["now"])
        )
        path = url[len(BASE) :]
        if path == "/search":
            return FakeResponse([PISA, TOWER][: int(params.get("limit", "10"))])
        if path == "/reverse":
            if params["lat"].startswith("0.0"):
                return FakeResponse({"error": "Unable to geocode"})
            return FakeResponse(TOWER)
        if path == "/lookup":
            known = {"R42527": PISA, "W25429894": TOWER}
            wanted = params["osm_ids"].split(",")
            return FakeResponse([known[osm] for osm in wanted if osm in known])
        return FakeResponse({"error": "not found"}, status=404)


def source_with(cache=None, **options):
    source = NominatimSource(user_agent=AGENT, cache=cache, **options)
    clock = {"now": 1000.0}
    fake = FakeNominatim(clock)

    def sleep(seconds):
        clock["now"] += seconds

    source._client._session = lambda: fake
    source._client._sleep = sleep
    source._client._clock = lambda: clock["now"]
    source._client._random = lambda: 0.0
    source._replies.clock = lambda: clock["now"]
    return source, fake


def test_the_policy_needs_an_application_user_agent():
    with pytest.raises(TypeError):
        NominatimSource()  # no user_agent at all
    for agent in ("", "python-requests/2.32", "curl/8.4"):
        with pytest.raises(ValueError, match="policies/nominatim"):
            NominatimSource(user_agent=agent)
    with pytest.raises(ValueError, match="1 request a second"):
        NominatimSource(user_agent=AGENT, min_interval=0.2)
    own = NominatimSource(
        user_agent=AGENT,
        base="https://nominatim.internal.example",
        min_interval=0.0,
    )
    assert own._client.min_interval == 0.0  # your own instance, your rules


def test_requests_are_a_second_apart_and_identify_the_application():
    source, fake = source_with(email="ops@example.org")
    source.geocode("Pisa")
    source.geocode("Torre di Pisa")
    source.reverse(43.7229, 10.3966)
    times = [sent[3] for sent in fake.sent]
    assert all(
        later - earlier >= 1.0
        for earlier, later in zip(times[:-1], times[1:], strict=True)
    )
    assert all(sent[2]["User-Agent"] == AGENT for sent in fake.sent)
    assert fake.sent[0][1]["email"] == "ops@example.org"
    assert fake.sent[0][1]["format"] == "jsonv2"
    assert "ops@example.org" not in repr(source)


FIELDS = (
    "coordinates",
    "country",
    "subdivision",
    "city",
    "osm_id",
    "population",
    "website",
    "wikipedia",
)


def test_a_place_as_an_entity_joined_to_remmi_place_names():
    source, _ = source_with()
    pisa = source.geocode("Pisa")
    assert pisa.resource == Resource("https://www.openstreetmap.org/relation/42527")
    assert pisa.id == "osm:relation/42527"
    assert pisa.labels == {"": "Pisa", "en": "Pisa", "ru": "Пиза"}
    assert pisa.aliases == {"": ["Comune di Pisa"]}
    assert pisa.description() == "Pisa, Toscana, Italia"
    assert pisa.types == [osm_tag("boundary", "administrative")]
    geo = {name: Resource(GEO + name) for name in FIELDS}
    assert pisa.value(geo["coordinates"]) == Coordinate(43.7159395, 10.4018624)
    assert pisa.value(geo["country"]) == Resource(COUNTRY + "IT")
    assert pisa.values(geo["subdivision"]) == [
        Resource(SUBDIVISION + "IT-52"),
        Resource(SUBDIVISION + "IT-PI"),
    ]
    assert pisa.value(geo["city"]) == "Pisa"
    assert pisa.value(geo["osm_id"]) == ExternalId("R42527")
    assert pisa.value(geo["population"]) == Quantity(Decimal("90118"))
    assert pisa.value(geo["website"]) == Url("https://www.comune.pisa.it")
    assert pisa.value(geo["wikipedia"]) == Url("https://it.wikipedia.org/wiki/Pisa")
    assert pisa.value(Resource(GEO + "tag:capital")) == "6"
    assert source.same_as_of(pisa) == {
        Resource("http://www.wikidata.org/entity/Q13375")
    }


def test_same_as_reaches_dbpedia_through_english_wikipedia():
    source, _ = source_with()
    tower = source.search("Torre di Pisa")[1]
    assert source.same_as_of(tower) == {
        Resource("http://www.wikidata.org/entity/Q39054"),
        Resource("http://dbpedia.org/resource/Leaning_Tower_of_Pisa"),
    }
    assert tower.types == [osm_tag("man_made", "tower")]


def test_structured_search_and_its_limits():
    source, fake = source_with()
    source.search(city="Pisa", country="Italy", countrycodes=["IT"], limit=99)
    params = fake.sent[0][1]
    assert (params["city"], params["country"]) == ("Pisa", "Italy")
    assert "q" not in params
    assert params["countrycodes"] == "it"
    assert params["limit"] == "40"  # Nominatim's most
    with pytest.raises(ValueError):
        source.search("Pisa", city="Pisa")  # one or the other
    with pytest.raises(ValueError):
        source.search()


def test_reverse_finds_the_place_or_nothing():
    source, _ = source_with()
    assert source.reverse(43.7229, 10.3966).label("en") == "Leaning Tower of Pisa"
    assert source.reverse(0.0, 0.0) is None


def test_pulls_look_up_osm_objects_and_name_their_places():
    source, fake = source_with()
    pulled = source.pull(["R42527", "way/25429894", "osm:node/1"])
    assert set(pulled.entities) == {
        osm_resource("R42527"),
        osm_resource("W25429894"),
    }
    assert [sent[0] for sent in fake.sent] == ["/lookup"]  # one batch, no stubs asked
    assert fake.sent[0][1]["osm_ids"] == "R42527,W25429894,N1"
    assert pulled.stubs[Resource(COUNTRY + "IT")].label() == "Italia"
    assert pulled.stubs[Resource(SUBDIVISION + "IT-52")].label() == "Toscana"
    assert pulled.stubs[osm_tag("man_made", "tower")].label() == "tower"
    assert pulled.properties[Resource(GEO + "subdivision")].label() == (
        "state or province"
    )


def test_ids_in_every_form():
    relation = Resource("https://www.openstreetmap.org/relation/42527")
    for given in ("R42527", "r42527", "relation/42527", "osm:relation/42527"):
        assert osm_resource(given) == relation
    assert osm_resource(relation.iri) == relation
    with pytest.raises(ValueError):
        osm_resource("Pisa")


def test_replies_are_cached_and_the_email_is_not_part_of_the_key(tmp_path):
    cache = ResponseCache(tmp_path / "cache.sqlite")
    first, fake = source_with(cache=cache, email="ops@example.org")
    first.geocode("Pisa")
    assert len(fake.sent) == 1
    second, fake = source_with(cache=cache)  # no email: same key
    assert second.geocode("Pisa").label() == "Pisa"
    assert fake.sent == []
    assert second.requests_made == 0  # the cache answered: nothing counted


def test_the_request_cap_stops_a_runaway_loop():
    source, fake = source_with(max_requests=2)
    source.geocode("Pisa")
    source.geocode("Lucca")
    with pytest.raises(RequestCapReached, match="bulk"):
        source.geocode("Livorno")
    assert len(fake.sent) == 2
    assert source.geocode("Pisa").label() == "Pisa"  # kept in memory: no request
    assert len(fake.sent) == 2


def test_attribution():
    source, _ = source_with()
    assert source.attribution() == ATTRIBUTION
    assert "OpenStreetMap contributors" in ATTRIBUTION
