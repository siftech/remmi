"""SparqlSource against a small in-memory endpoint: entities from their
triples through a profile, stubs and properties, sameAs, the row cap (split
batches, then pages), ids, and safe queries."""

import re
from decimal import Decimal

import pytest

from remmi import ResponseCache
from remmi.knowledge import MonolingualText, Quantity, Resource, Time
from remmi.knowledge.sparql import DBPEDIA, SKOS, Profile, SparqlSource, _iri

DBR = "http://dbpedia.org/resource/"
DBO = "http://dbpedia.org/ontology/"
RDFS = "http://www.w3.org/2000/01/rdf-schema#"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
OWL_SAME = "http://www.w3.org/2002/07/owl#sameAs"
XSD = "http://www.w3.org/2001/XMLSchema#"


def uri(iri):
    return {"type": "uri", "value": iri}


def text(value, language=None):
    term = {"type": "literal", "value": value}
    if language:
        term["xml:lang"] = language
    return term


def typed(value, datatype):
    return {"type": "literal", "value": value, "datatype": XSD + datatype}


TRIPLES = [
    (DBR + "Douglas_Adams", RDFS + "label", text("Douglas Adams", "en")),
    (DBR + "Douglas_Adams", RDFS + "label", text("Douglas Adams (de)", "de")),
    (DBR + "Douglas_Adams", RDFS + "comment", text("English author", "en")),
    (DBR + "Douglas_Adams", RDF_TYPE, uri(DBO + "Writer")),
    (DBR + "Douglas_Adams", RDF_TYPE, uri("http://www.w3.org/2002/07/owl#Thing")),
    (DBR + "Douglas_Adams", DBO + "birthDate", typed("1952-03-11", "date")),
    (
        DBR + "Douglas_Adams",
        DBO + "almaMater",
        uri(DBR + "St_John's_College,_Cambridge"),
    ),
    (DBR + "Douglas_Adams", DBO + "height", typed("1.96", "double")),
    (DBR + "Douglas_Adams", OWL_SAME, uri("http://www.wikidata.org/entity/Q42")),
    (DBR + "Douglas_Adams", OWL_SAME, text("not an IRI")),
    (
        DBR + "St_John's_College,_Cambridge",
        RDFS + "label",
        text("St John's College", "en"),
    ),
    (DBR + "St_John's_College,_Cambridge", RDF_TYPE, uri(DBO + "University")),
    (DBO + "Writer", RDFS + "label", text("writer", "en")),
    (DBO + "birthDate", RDFS + "label", text("birth date", "en")),
    (DBO + "almaMater", RDFS + "label", text("alma mater", "en")),
]


class FakeEndpoint:
    """Answers the queries SparqlSource writes, from TRIPLES: VALUES for ?s
    (and ?p), the language filter, LIMIT and OFFSET, and a row cap."""

    def __init__(self, triples=TRIPLES, max_rows=10_000):
        self.triples = triples
        self.max_rows = max_rows
        self.queries = []

    def post(self, url, data=None, headers=None, **options):
        self.queries.append(data["query"])
        return _Reply(self.answer(data["query"]))

    def answer(self, query):
        blocks = dict(re.findall(r"VALUES \?(\w) \{ ([^}]*) \}", query))
        subjects = set(re.findall(r"<([^>]*)>", blocks["s"]))
        predicates = (
            set(re.findall(r"<([^>]*)>", blocks["p"])) if "p" in blocks else None
        )
        languages = re.findall(r'langMatches\(lang\(\?o\), "([^"]+)"\)', query)
        rows = []
        for subject, predicate, term in self.triples:
            if subject not in subjects or (predicates and predicate not in predicates):
                continue
            language = term.get("xml:lang")
            if (
                languages
                and language
                and not any(language.split("-")[0] == wanted for wanted in languages)
            ):
                continue
            rows.append({"s": uri(subject), "p": uri(predicate), "o": term})
        limit = re.search(r"LIMIT (\d+) OFFSET (\d+)", query)
        if limit:
            size, offset = int(limit.group(1)), int(limit.group(2))
            rows = rows[offset : offset + size]
        return {"results": {"bindings": rows[: self.max_rows]}}


class _Reply:
    status_code, headers = 200, {}

    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


def source_with(endpoint=None, **options):
    options.setdefault("user_agent", "remmi-tests/1.0")
    source = SparqlSource.dbpedia(**options)
    endpoint = endpoint or FakeEndpoint()
    source._client._session = lambda: endpoint
    source._client._sleep = lambda seconds: None
    return source, endpoint


def test_dbpedia_names():
    source, _ = source_with()
    adams = Resource(DBR + "Douglas_Adams")
    assert source.resource("Douglas_Adams") == adams
    assert source.resource("Douglas Adams") == adams  # spaces become underscores
    assert source.resource("dbr:Douglas_Adams") == adams
    assert source.resource(DBR + "Douglas_Adams") == adams
    assert source.resource("dbo:Writer") == Resource(DBO + "Writer")
    with pytest.raises(ValueError, match="not an IRI"):
        SparqlSource("https://example.org/sparql").resource("Douglas_Adams")


def test_an_entity_is_its_triples_read_through_the_profile():
    source, _ = source_with()
    pulled = source.pull(["Douglas_Adams"], languages=["en"])
    adams = pulled.entity("Douglas_Adams")
    assert adams.label() == "Douglas Adams" and "de" not in adams.labels  # en only
    assert adams.description() == "English author"
    assert adams.types == [
        Resource(DBO + "Writer"),
        Resource("http://www.w3.org/2002/07/owl#Thing"),
    ]
    assert adams.value(DBO + "birthDate") == Time("1952-03-11", precision="day")
    assert adams.value("dbo:height") == Quantity(Decimal("1.96"))
    assert adams.value(RDFS + "label") == MonolingualText("Douglas Adams", "en")
    assert all(statement.rank == "normal" for statement in pulled.statements())
    assert pulled.same_as(adams) == {Resource("http://www.wikidata.org/entity/Q42")}


def test_neighbors_and_properties_come_through_the_profile():
    source, endpoint = source_with()
    pulled = source.pull(["Douglas_Adams"], languages=["en"])
    college = pulled.stub(DBR + "St_John's_College,_Cambridge")
    assert college.label() == "St John's College"
    assert college.types == (Resource(DBO + "University"),)
    assert pulled.stub(DBO + "Writer").label() == "writer"  # a type is a neighbor
    assert pulled.stub("http://www.w3.org/2002/07/owl#Thing") is None  # never fetched
    assert pulled.label(DBO + "almaMater") == "alma mater"
    frame = pulled.statements_frame()
    row = frame[frame["property"] == "dbo:almaMater"].iloc[0]
    assert (row["property_label"], row["value_label"]) == (
        "alma mater",
        "St John's College",
    )
    # One query for the entity, one for its stubs, one for its properties.
    assert len(endpoint.queries) == 3


def test_a_batch_at_the_row_cap_is_split_and_one_subject_is_paged():
    many = [
        (DBR + "Big", DBO + f"p{number}", text(f"v{number}")) for number in range(25)
    ]
    endpoint = FakeEndpoint(TRIPLES + many, max_rows=10)
    source, _ = source_with(endpoint, max_rows=10)
    pulled = source.pull(["Big", "Douglas_Adams"], depth="full", max_neighbors=0)
    assert len(pulled.entity("Big").statements(ranks="all")) == 25  # nothing cut off
    assert (
        len(pulled.entity("Douglas_Adams").statements(ranks="all")) == 9
    )  # en and none
    paged = [query for query in endpoint.queries if "OFFSET" in query]
    assert [re.search(r"OFFSET (\d+)", query).group(1) for query in paged] == [
        "0",
        "10",
        "20",
    ]


def test_entities_are_cached_as_their_triples(tmp_path):
    source, endpoint = source_with(cache=ResponseCache(tmp_path / "cache.sqlite"))
    first = source.pull(["Douglas_Adams"])
    asked = len(endpoint.queries)
    again = source.pull(["Douglas_Adams"])
    assert len(endpoint.queries) == asked
    assert again.entity("Douglas_Adams").types == first.entity("Douglas_Adams").types


def test_other_profiles_read_their_own_predicates():
    skos = "http://www.w3.org/2004/02/skos/core#"
    concept = "http://vocab.example.org/c/1"
    endpoint = FakeEndpoint(
        [
            (concept, skos + "prefLabel", text("sculpture", "en")),
            (concept, skos + "altLabel", text("sculptures", "en")),
            (concept, skos + "definition", text("three-dimensional art", "en")),
            (
                concept,
                skos + "exactMatch",
                uri("http://www.wikidata.org/entity/Q11634"),
            ),
        ],
    )
    source = SparqlSource(
        "https://vocab.example.org/sparql", profile=SKOS, name="vocab"
    )
    source._client._session = lambda: endpoint
    pulled = source.pull([concept])
    entity = pulled.entity(concept)
    assert (entity.label(), entity.description()) == (
        "sculpture",
        "three-dimensional art",
    )
    assert entity.aliases == {"en": ["sculptures"]}
    assert pulled.same_as(entity) == {Resource("http://www.wikidata.org/entity/Q11634")}
    assert Profile().labels == (RDFS + "label",) and DBPEDIA.space == "_"


def test_queries_stay_safe_whatever_the_names():
    assert _iri('http://x.org/a b>c"d') == "<http://x.org/a%20b%3Ec%22d>"
    source, endpoint = source_with()
    source.pull(
        ["Name } with { braces"], depth="shallow", languages=['en") || true || ("']
    )
    query = endpoint.queries[-1]
    assert "%7D" in query and "%7B" in query  # braces encoded inside the IRI
    assert 'langMatches(lang(?o), "entrue")' in query  # only letters and hyphens kept
    with pytest.raises(ValueError, match="language tag"):
        source.pull(["Douglas_Adams"], depth="shallow", languages=["!!"])


def test_sparql_rows_and_get_endpoints():
    source, _ = source_with(method="GET")

    class GetOnly(FakeEndpoint):
        def get(self, url, params=None, headers=None, **options):
            return self.post(url, data=params)

    endpoint = GetOnly()
    source._client._session = lambda: endpoint
    rows = source.sparql(
        f"SELECT ?s ?p ?o WHERE {{ VALUES ?s {{ <{DBO}Writer> }} ?s ?p ?o }}"
    )
    assert rows == [
        {
            "s": Resource(DBO + "Writer"),
            "p": Resource(RDFS + "label"),
            "o": MonolingualText("writer", "en"),
        },
    ]
