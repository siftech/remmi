"""WikidataSource against a fake Wikidata: entities parsed into typed values,
stubs with types from the query service, properties, same_as, maxlag,
batching, caching, and SPARQL terms typed."""

import datetime
from decimal import Decimal

import pytest

from remmi import ResponseCache, ServiceError
from remmi.knowledge import (
    CommonsMedia,
    Coordinate,
    ExternalId,
    Literal,
    MonolingualText,
    NoValue,
    Quantity,
    Resource,
    SomeValue,
    Statement,
    Time,
    Url,
)
from remmi.knowledge.rdf import bindings
from remmi.knowledge.wikidata import WikidataSource

WD = "http://www.wikidata.org/entity/"


def wd(local):
    return Resource(WD + local)


def snak(prop, datatype, kind, value, snaktype="value"):
    found = {"snaktype": snaktype, "property": prop, "datatype": datatype}
    if snaktype == "value":
        found["datavalue"] = {"type": kind, "value": value}
    return found


def item(local):
    return {"entity-type": "item", "numeric-id": int(local[1:]), "id": local}


def claim(main, rank="normal", qualifiers=None, references=None, number=1):
    found = {"mainsnak": main, "type": "statement", "rank": rank, "id": f"Q42${number}"}
    if qualifiers:
        found["qualifiers"] = {}
        for qualifier in qualifiers:
            found["qualifiers"].setdefault(qualifier["property"], []).append(qualifier)
        found["qualifiers-order"] = list(found["qualifiers"])
    if references:
        found["references"] = [
            {
                "hash": "h",
                "snaks": {ref["property"]: [ref]},
                "snaks-order": [ref["property"]],
            }
            for ref in references
        ]
    return found


GREGORIAN = "http://www.wikidata.org/entity/Q1985727"
ADAMS = {
    "type": "item",
    "id": "Q42",
    "lastrevid": 2_200_000_000,
    "modified": "2026-11-30T12:00:00Z",
    "labels": {"en": {"language": "en", "value": "Douglas Adams"}},
    "descriptions": {"en": {"language": "en", "value": "English writer"}},
    "aliases": {"en": [{"language": "en", "value": "Douglas Noel Adams"}]},
    "sitelinks": {"enwiki": {"site": "enwiki", "title": "Douglas Adams", "badges": []}},
    "claims": {
        "P31": [claim(snak("P31", "wikibase-item", "wikibase-entityid", item("Q5")))],
        "P69": [
            claim(
                snak("P69", "wikibase-item", "wikibase-entityid", item("Q691283")),
                qualifiers=[
                    snak(
                        "P580",
                        "time",
                        "time",
                        {
                            "time": "+1971-00-00T00:00:00Z",
                            "precision": 9,
                            "timezone": 0,
                            "calendarmodel": GREGORIAN,
                        },
                    ),
                ],
                references=[
                    snak("P248", "wikibase-item", "wikibase-entityid", item("Q5375741"))
                ],
                number=2,
            ),
        ],
        "P569": [
            claim(
                snak(
                    "P569",
                    "time",
                    "time",
                    {
                        "time": "+1952-03-11T00:00:00Z",
                        "precision": 11,
                        "timezone": 0,
                        "calendarmodel": GREGORIAN,
                    },
                ),
                number=3,
            ),
        ],
        "P2048": [
            claim(
                snak(
                    "P2048",
                    "quantity",
                    "quantity",
                    {"amount": "+1.96", "unit": WD + "Q11573", "upperBound": "+1.97"},
                ),
                number=4,
            ),
            claim(
                snak("P2048", "quantity", "quantity", {"amount": "+2.5", "unit": "1"}),
                rank="deprecated",
                number=5,
            ),
        ],
        "P625": [
            claim(
                snak(
                    "P625",
                    "globe-coordinate",
                    "globecoordinate",
                    {
                        "latitude": 51.5,
                        "longitude": -0.12,
                        "precision": 0.01,
                        "globe": WD + "Q2",
                    },
                ),
                number=6,
            ),
        ],
        "P26": [
            claim(
                snak("P26", "wikibase-item", None, None, snaktype="novalue"), number=7
            )
        ],
        "P22": [
            claim(
                snak("P22", "wikibase-item", None, None, snaktype="somevalue"), number=8
            )
        ],
        "P1559": [
            claim(
                snak(
                    "P1559",
                    "monolingualtext",
                    "monolingualtext",
                    {"text": "Douglas Adams", "language": "en"},
                ),
                number=9,
            ),
        ],
        "P214": [claim(snak("P214", "external-id", "string", "113230702"), number=10)],
        "P856": [
            claim(snak("P856", "url", "string", "https://douglasadams.com"), number=11)
        ],
        "P18": [
            claim(snak("P18", "commonsMedia", "string", "Douglas adams.jpg"), number=12)
        ],
        "P2534": [claim(snak("P2534", "math", "string", "42"), number=13)],
        "P2888": [
            claim(
                snak("P2888", "url", "string", "http://example.org/adams"), number=14
            ),
        ],
    },
}
STUBS = {
    "Q5": "human",
    "Q691283": "St John's College",
    "Q5375741": "Encyclopædia Britannica",
    "Q11573": "metre",
}
TYPES = {
    "Q691283": ["Q2385804"],
    "Q5": ["Q154954"],
    "Q5375741": ["Q5292"],
    "Q28421831": ["Q5"],  # a search's second result
}
PROPERTIES = {
    "P31": "wikibase-item",
    "P69": "wikibase-item",
    "P580": "time",
    "P248": "wikibase-item",
}


# wbsearchentities' results, as its documentation shows them: by type,
# best first. The second item's description is shown in the fallback
# language Wikidata chose (en-gb), the property's only plainly.
SEARCH_RESULTS = {
    "item": [
        {
            "id": "Q42",
            "concepturi": WD + "Q42",
            "label": "Douglas Adams",
            "description": "English writer",
            "display": {
                "label": {"value": "Douglas Adams", "language": "en"},
                "description": {"value": "English writer", "language": "en"},
            },
            "match": {"type": "label", "language": "en", "text": "Douglas Adams"},
        },
        {
            "id": "Q28421831",
            "concepturi": WD + "Q28421831",
            "label": "Douglas Adams",
            "display": {
                "label": {"value": "Douglas Adams", "language": "en"},
                "description": {
                    "value": "American environmental engineer",
                    "language": "en-gb",
                },
            },
            "match": {"type": "label", "language": "en", "text": "Douglas Adams"},
        },
    ],
    "property": [
        {
            "id": "P569",
            "concepturi": WD + "P569",
            "label": "date of birth",
            "description": "date on which the subject was born",
            "match": {"type": "label", "language": "en", "text": "date of birth"},
        }
    ],
}


def search_reply(params):
    """wbsearchentities' reply to a search: its type's results, up to the
    limit asked."""
    results = SEARCH_RESULTS.get(params["type"], [])[: int(params["limit"])]
    return {"searchinfo": {"search": params["search"]}, "search": results, "success": 1}


class FakeResponse:
    def __init__(self, body, status=200, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}
        self.text = str(body)

    def json(self):
        return self._body


class FakeWikidata:
    """Answers the entity API and the query service from the tables above,
    recording each request; `script` holds replies to give first."""

    def __init__(self):
        self.sent = []
        self.script = []

    def get(self, url, params=None, headers=None, **options):
        self.sent.append(("GET", url, dict(params or {}), headers))
        if self.script:
            return self.script.pop(0)
        if params.get("action") == "wbsearchentities":
            return FakeResponse(search_reply(params))
        ids = params["ids"].split("|")
        props = params["props"]
        entities = {}
        for local in ids:
            if local == "Q42" and "claims" in props:
                entities[local] = ADAMS
            elif local in STUBS or local == "Q42":
                label = STUBS.get(local, "Douglas Adams")
                entities[local] = {
                    "id": local,
                    "labels": {"en": {"language": "en", "value": label}},
                }
            elif local in PROPERTIES or local.startswith("P"):
                entities[local] = {
                    "id": local,
                    "labels": {"en": {"language": "en", "value": f"label {local}"}},
                    "datatype": PROPERTIES.get(local, "string"),
                }
            else:
                entities[local] = {"id": local, "missing": ""}
        return FakeResponse({"entities": entities, "success": 1})

    def post(self, url, data=None, headers=None, **options):
        self.sent.append(("POST", url, dict(data or {}), headers))
        query = data["query"]
        rows = []
        for local, kinds in TYPES.items():
            if f"wd:{local} " in query + " ":
                rows += [
                    {
                        "item": {"type": "uri", "value": WD + local},
                        "type": {"type": "uri", "value": WD + kind},
                    }
                    for kind in kinds
                ]
        return FakeResponse(
            {"head": {"vars": ["item", "type"]}, "results": {"bindings": rows}}
        )


def source_with(cache=None):
    """A WikidataSource answered by FakeWikidata, on a fake clock."""
    source = WikidataSource(
        user_agent="remmi-tests/1.0 (tests@example.org)", cache=cache
    )
    fake = FakeWikidata()
    clock = {"now": 1000.0, "waits": []}

    def sleep(seconds):
        clock["waits"].append(seconds)
        clock["now"] += seconds

    for client in (source._api, source._query):
        client._session = lambda: fake
        client._sleep = sleep
        client._clock = lambda: clock["now"]
        client._random = lambda: 0.0
    return source, fake, clock


def test_a_user_agent_is_required():
    with pytest.raises(ValueError, match="User-Agent"):
        WikidataSource(user_agent=" ")


def test_ids_and_iris():
    source, _, _ = source_with()
    assert source.resource("Q42") == source.resource("wd:Q42") == wd("Q42")
    assert source.resource("https://www.wikidata.org/entity/Q42") == wd("Q42")
    assert source.resource("L7-F1") == wd("L7-F1")
    with pytest.raises(ValueError, match="not a Wikidata id"):
        source.resource("Douglas Adams")


def test_a_full_pull_types_every_value():
    source, fake, _ = source_with()
    pulled = source.pull(["Q42"])
    adams = pulled.entity("Q42")
    assert adams.label() == "Douglas Adams" and adams.aliases["en"] == [
        "Douglas Noel Adams"
    ]
    assert adams.types == [wd("Q5")] and adams.revision == "2200000000"
    born = adams.value("P569")
    assert born.date() == datetime.date(1952, 3, 11) and born.precision == "day"
    assert adams.value("P2048") == Quantity(
        Decimal("1.96"),
        unit=wd("Q11573"),
        upper=Decimal("1.97"),
    )  # the deprecated 2.5 isn't best rank
    assert len(adams.statements("P2048", ranks="all")) == 2
    assert adams.value("P625") == Coordinate(
        51.5, -0.12, precision=0.01, globe=wd("Q2")
    )
    assert adams.value("P26") == NoValue() and adams.value("P22") == SomeValue()
    assert adams.value("P1559") == MonolingualText("Douglas Adams", "en")
    assert adams.value("P214") == ExternalId("113230702")
    assert adams.value("P856") == Url("https://douglasadams.com")
    assert adams.value("P18") == CommonsMedia("Douglas adams.jpg")
    assert adams.value("P2534") == Literal("42", "wikidata:math")
    studied = adams.statements("P69")[0]
    assert studied.id == "Q42$2" and str(studied.qualifier("P580")) == "1971"
    assert studied.references[0].value("P248") == wd("Q5375741")


def test_neighbors_get_labels_and_types_and_properties_their_datatypes():
    source, fake, _ = source_with()
    pulled = source.pull(["Q42"])
    college = pulled.stub("Q691283")
    assert college.label() == "St John's College" and college.types == (wd("Q2385804"),)
    assert pulled.stub("Q5375741").label() == "Encyclopædia Britannica"  # a reference's
    assert pulled.label(Quantity(Decimal(1), unit=wd("Q11573"))) is None
    assert pulled.stub("Q11573").label() == "metre"  # a unit is a neighbor too
    assert (
        pulled.stub("Q2") is None and wd("Q2") not in pulled.unresolved
    )  # never fetched
    assert pulled.property("P69").datatype == "wikibase-item"
    assert pulled.label("P580") == "label P580"
    assert pulled.same_as("Q42") == {
        Resource("http://dbpedia.org/resource/Douglas_Adams"),
        Resource("http://example.org/adams"),
    }
    frame = pulled.statements_frame()
    row = frame[frame["property"] == "P69"].iloc[0]
    assert (row["property_label"], row["value_label"]) == (
        "label P69",
        "St John's College",
    )
    # Etiquette: the User-Agent on every request, maxlag on every API request.
    for method, _url, params, headers in fake.sent:
        assert headers["User-Agent"].startswith("remmi-tests/1.0")
        if method == "GET":
            assert params["maxlag"] == "5" and params["action"] == "wbgetentities"


def test_plain_text_values_are_values_and_satellites_link_by_norad_number():
    source, _, _ = source_with()
    entity = source.pull(["Q42"]).entity("Q42")
    entity.claims[wd("P1476")] = [
        Statement(
            wd("Q42"),
            wd("P1476"),
            "Douglas Adams",  # plain text that isn't an id
        ),
    ]
    entity.claims[wd("P377")] = [
        Statement(
            wd("Q42"),
            wd("P377"),
            ExternalId("25544"),
        ),
    ]
    entity.claims[wd("P6782")] = [
        Statement(wd("Q42"), wd("P6782"), ExternalId("03AD39J10")),
    ]
    entity.claims[wd("P1278")] = [
        Statement(wd("Q42"), wd("P1278"), ExternalId("5493001kjtiigc8y1r12")),
        Statement(wd("Q42"), wd("P1278"), ExternalId("not an LEI")),
    ]
    entity.claims[wd("P402")] = [
        Statement(wd("Q42"), wd("P402"), ExternalId("146656")),
    ]
    pulled = source.pull(["Q42"])
    pulled.entities[wd("Q42")] = entity
    frame = pulled.statements_frame()
    assert frame[frame["property"] == "P1476"]["value_label"].isna().all()
    assert pulled.label("Douglas Adams") is None  # not an id: no error
    assert Resource("urn:norad:25544") in pulled.same_as("Q42")
    assert Resource("https://ror.org/03ad39j10") in pulled.same_as("Q42")
    assert Resource("urn:lei:5493001KJTIIGC8Y1R12") in pulled.same_as("Q42")
    assert not any("not an LEI" in resource.iri for resource in pulled.same_as("Q42"))
    osm = Resource("https://www.openstreetmap.org/relation/146656")
    assert osm in pulled.same_as("Q42")


def test_maxlag_pauses_the_api_as_it_asks_then_retries():
    source, fake, clock = source_with()
    lagged = FakeResponse(
        {
            "error": {
                "code": "maxlag",
                "info": "Waiting for a database server: 7 seconds lagged",
            }
        },
        headers={"Retry-After": "7"},
    )
    fake.script.append(lagged)
    pulled = source.pull(["Q42"], depth="shallow")
    assert pulled.stub("Q42").label() == "Douglas Adams"
    assert clock["waits"] == [7.0]
    fake.script.append(
        FakeResponse({"error": {"code": "no-such-entity", "info": "Q0"}})
    )
    with pytest.raises(ServiceError, match="no-such-entity"):
        source.pull(["Q1"], depth="shallow")


def test_missing_entities_are_left_out_and_batches_are_50():
    source, fake, _ = source_with()
    ids = ["Q42"] + [f"Q{number}" for number in range(1000, 1119)]  # 120
    pulled = source.pull(ids, depth="shallow")
    assert set(pulled.stubs) == {wd("Q42")}  # the rest are missing
    api_calls = [params for method, _, params, _ in fake.sent if method == "GET"]
    assert [len(params["ids"].split("|")) for params in api_calls] == [50, 50, 20]
    assert (
        sum(1 for method, *_ in fake.sent if method == "POST") == 1
    )  # one types query


def test_entities_are_cached_as_the_apis_own_json(tmp_path):
    cache = ResponseCache(tmp_path / "cache.sqlite")
    source, fake, _ = source_with(cache=cache)
    first = source.pull(["Q42"])
    sent = len(fake.sent)
    again = source.pull(["Q42"])
    assert len(fake.sent) == sent  # nothing asked again
    assert again.entity("Q42").value("P569") == first.entity("Q42").value("P569")
    assert again.stub("Q691283").types == (wd("Q2385804"),)


def test_sparql_terms_come_back_typed():
    xsd = "http://www.w3.org/2001/XMLSchema#"
    reply = {
        "results": {
            "bindings": [
                {
                    "uri": {"type": "uri", "value": WD + "Q42"},
                    "count": {
                        "type": "literal",
                        "datatype": xsd + "integer",
                        "value": "42",
                    },
                    "day": {
                        "type": "literal",
                        "datatype": xsd + "date",
                        "value": "1952-03-11",
                    },
                    "year": {
                        "type": "literal",
                        "datatype": xsd + "gYear",
                        "value": "1952",
                    },
                    "name": {"type": "literal", "xml:lang": "en", "value": "Douglas"},
                    "plain": {"type": "literal", "value": "text"},
                    "point": {
                        "type": "literal",
                        "datatype": "http://www.opengis.net/ont/geosparql#wktLiteral",
                        "value": "Point(-0.12 51.5)",
                    },
                    "page": {
                        "type": "literal",
                        "datatype": xsd + "anyURI",
                        "value": "https://x.org",
                    },
                    "flag": {
                        "type": "literal",
                        "datatype": xsd + "boolean",
                        "value": "true",
                    },
                    "blank": {"type": "bnode", "value": "b0"},
                },
                {"uri": {"type": "uri", "value": WD + "Q1"}},
            ],
        },
    }
    row, sparse = bindings(reply)
    assert row["uri"] == wd("Q42") and row["count"] == Quantity(Decimal(42))
    assert row["day"] == Time("1952-03-11", precision="day")
    assert row["day"].date() == datetime.date(1952, 3, 11)
    assert row["year"].year == 1952 and row["year"].month is None
    assert row["name"] == MonolingualText("Douglas", "en") and row["plain"] == "text"
    assert row["point"] == Coordinate(51.5, -0.12)  # WKT gives longitude first
    assert row["page"] == Url("https://x.org")
    assert row["flag"] == Literal("true", xsd + "boolean")
    assert row["blank"] == Literal("b0", "bnode")
    assert set(sparse) == {"uri"}  # unbound variables are absent


def test_sparql_queries_go_by_post_to_the_query_service():
    source, fake, _ = source_with()
    rows = source.sparql("SELECT ?item ?type WHERE { VALUES ?item { wd:Q5 } }")
    assert rows == [{"item": wd("Q5"), "type": wd("Q154954")}]
    method, url, data, headers = fake.sent[-1]
    assert (method, url) == ("POST", "https://query.wikidata.org/sparql")
    assert headers["Accept"] == "application/sparql-results+json"
    assert "wd:Q5" in data["query"]


def searches(fake):
    return [params for method, _, params, _ in fake.sent if method == "GET"]


def test_a_search_gives_stubs_best_first_from_one_request():
    source, fake, _ = source_with()
    found = source.search("Douglas Adams")
    assert [stub.id for stub in found] == ["Q42", "Q28421831"]
    assert found[0].label() == "Douglas Adams"
    assert found[0].description() == "English writer"
    # A description in the fallback language Wikidata chose is still found.
    assert found[1].description() == "American environmental engineer"
    assert found[1].types == ()  # not asked for
    (params,) = searches(fake)
    assert params["action"] == "wbsearchentities"
    assert params["search"] == "Douglas Adams"
    assert (params["language"], params["uselang"]) == ("en", "en")
    assert (params["type"], params["limit"]) == ("item", "10")
    assert params["maxlag"] == "5"  # the API's etiquette, as for every request


def test_a_search_finds_properties_too():
    source, _, _ = source_with()
    (found,) = source.search("date of birth", type="property")
    assert (found.id, found.label()) == ("P569", "date of birth")


def test_a_search_asks_for_at_most_50_and_nothing_for_no_text():
    source, fake, _ = source_with()
    assert source.search("   ") == []
    assert fake.sent == []
    assert [stub.id for stub in source.search("Douglas Adams", limit=1)] == ["Q42"]
    source.search("Douglas Adams", limit=500)
    assert [params["limit"] for params in searches(fake)] == ["1", "50"]


def test_a_search_gives_types_from_one_query_when_asked():
    source, fake, _ = source_with()
    found = source.search("Douglas Adams", types=True)
    assert found[1].types == (wd("Q5"),)
    assert sum(1 for method, *_ in fake.sent if method == "POST") == 1


def test_a_search_is_kept_a_day_and_its_key_has_no_user_agent(tmp_path):
    """Kept for max_age, so a search asked again within a day asks nothing;
    and keyed by what's asked, never by who asks (a recorded search replays
    for anyone)."""
    cache = ResponseCache(tmp_path / "cache.sqlite")
    source, fake, clock = source_with(cache=cache)
    source._clock = lambda: clock["now"]
    source.search("Douglas Adams")
    source.search("Douglas Adams")
    assert len(searches(fake)) == 1
    other = WikidataSource(
        user_agent="another-app/2.0 (someone@example.org)", cache=cache
    )
    other._clock = lambda: clock["now"]
    other._api._session = lambda: pytest.fail("asked again")
    assert [stub.id for stub in other.search("Douglas Adams")] == ["Q42", "Q28421831"]
    clock["now"] += 86400 + 1  # a day on: asked again
    source.search("Douglas Adams")
    assert len(searches(fake)) == 2


def test_stubs_without_types_never_ask_the_query_service(tmp_path):
    """stub_types=False: a pull's neighbors come from the entity API alone,
    labeled and untyped, and are cached apart from typed stubs."""
    cache = ResponseCache(tmp_path / "cache.sqlite")
    source, fake, _ = source_with(cache=cache)
    source.stub_types = False
    pulled = source.pull(["Q42"])
    assert not [method for method, *_ in fake.sent if method == "POST"]
    stubs = list(pulled.stubs.values())
    assert stubs and all(stub.types == () for stub in stubs)
    assert any(stub.label() for stub in stubs)
    typed, typed_fake, _ = source_with(cache=cache)
    typed.pull(["Q42"])
    assert any(
        method == "POST" for method, *_ in typed_fake.sent
    ), "a typed source doesn't take untyped stubs from the cache"
