"""Linked data: N-Triples parsed natively, IRIs dereferenced politely
(robots.txt, pacing per host, size limits), entities and neighbors through
a profile, hash vocabularies read once, and rdflib only as a fallback."""

import sys
import types

import pytest

from remmi import ResponseCache, ServiceError
from remmi.knowledge import MonolingualText, Quantity, Resource, Time
from remmi.knowledge.linked import LinkedDataSource
from remmi.knowledge.ntriples import parse_ntriples

LOC = "http://id.loc.gov/authorities/names/"
VOCAB = "http://vocab.example.org/terms#"
SKOS = "http://www.w3.org/2004/02/skos/core#"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
XSD = "http://www.w3.org/2001/XMLSchema#"

ADAMS_NT = f"""# Douglas Adams, as the Library of Congress might say it
<{LOC}n80076765> <{SKOS}prefLabel> "Adams, Douglas, 1952-2001"@en .
<{LOC}n80076765> <{SKOS}prefLabel> "Adams, Douglas (fr)"@fr .
<{LOC}n80076765> <{SKOS}altLabel> "Adams, Douglas Noël"@en .
<{LOC}n80076765> <{RDF_TYPE}> <{VOCAB}Person> .
<{LOC}n80076765> <{VOCAB}born> "1952-03-11"^^<{XSD}date> .
<{LOC}n80076765> <{VOCAB}books> "11"^^<{XSD}integer> .
<{LOC}n80076765> <{VOCAB}knows> <{LOC}n00000001> .
<{LOC}n80076765> <{VOCAB}secret> <https://private.example.org/x> .
<{LOC}n80076765> <{VOCAB}gone> <{LOC}n99999999> .
<{LOC}n80076765> <http://www.w3.org/2002/07/owl#sameAs> <http://www.wikidata.org/entity/Q42> .
<{LOC}n80076765> <{VOCAB}note> _:b0 .
<{LOC}other> <{SKOS}prefLabel> "someone else"@en .
"""
FRIEND_NT = f'<https://id.loc.gov/authorities/names/n00000001> <{SKOS}prefLabel> "A Friend"@en .\n'
VOCAB_NT = "".join(
    f'<{VOCAB}{term}> <{SKOS}prefLabel> "{term} (label)"@en .\n'
    for term in ("Person", "born", "books", "knows", "secret", "gone", "note")
)


class Reply:
    def __init__(self, body, kind="application/n-triples", status=200, url=None):
        self.content = body.encode() if isinstance(body, str) else body
        self.text = self.content.decode()
        self.status_code = status
        self.headers = {"Content-Type": f"{kind}; charset=utf-8"}
        self.encoding = "utf-8"
        self.url = url

    def json(self):
        raise ValueError("not JSON")


class Web:
    """A few hosts' documents, robots.txt files, and what was asked."""

    def __init__(self, pages):
        self.pages = pages
        self.asked = []

    def get(self, url, headers=None, **options):
        self.asked.append(url)
        reply = self.pages.get(url)
        if reply is None:
            return Reply("Not Found", "text/plain", status=404)
        return reply if isinstance(reply, Reply) else Reply(reply)


PAGES = {
    "http://id.loc.gov/robots.txt": Reply("User-agent: *\nDisallow:\n", "text/plain"),
    f"{LOC}n80076765": ADAMS_NT,
    f"{LOC}n00000001": FRIEND_NT,
    "http://vocab.example.org/robots.txt": Reply("", "text/plain"),
    "http://vocab.example.org/terms": VOCAB_NT,
    "https://private.example.org/robots.txt": Reply(
        "User-agent: *\nDisallow: /\n",
        "text/plain",
    ),
}


def source_with(pages=PAGES, **options):
    source = LinkedDataSource(user_agent="remmi-tests/1.0", **options)
    web = Web(dict(pages))
    clock = {"now": 1000.0, "waits": []}

    def sleep(seconds):
        clock["waits"].append(seconds)
        clock["now"] += seconds

    source._client._session = lambda: web
    source._client._sleep = sleep
    source._client._clock = lambda: clock["now"]
    return source, web, clock


def test_ntriples_are_parsed_line_by_line():
    text = (
        '<http://a.org/s> <http://a.org/p> "say \\"hi\\"\\nthen \\u00E9 \\U0001F600"@en-GB .\n'
        "# a comment\n\n"
        "_:b1 <http://a.org/p> <http://a.org/o> .  # trailing comment\n"
        '<http://a.org/s> <http://a.org/n> "4.5"^^<http://www.w3.org/2001/XMLSchema#decimal> .\n'
    )
    first, second, third = parse_ntriples(text)
    assert first[2] == {
        "type": "literal",
        "value": 'say "hi"\nthen é 😀',
        "xml:lang": "en-gb",
    }
    assert second[0] == "_:b1" and second[2] == {
        "type": "uri",
        "value": "http://a.org/o",
    }
    assert third[2]["datatype"].endswith("#decimal")
    with pytest.raises(ValueError, match="line 2 isn't a triple"):
        list(parse_ntriples('<http://a.org/s> <http://a.org/p> "x" .\nnot a triple\n'))


def test_an_iri_dereferenced_is_an_entity_through_the_profile():
    source, web, _ = source_with()
    pulled = source.pull([f"{LOC}n80076765"], languages=["en"])
    adams = pulled.entity(f"{LOC}n80076765")
    assert adams.label() == "Adams, Douglas, 1952-2001" and "fr" not in adams.labels
    assert adams.aliases == {"en": ["Adams, Douglas Noël"]}
    assert adams.types == [Resource(f"{VOCAB}Person")]
    assert adams.value(f"{VOCAB}born") == Time("1952-03-11", precision="day")
    assert adams.value(f"{VOCAB}books") == Quantity(11)
    assert adams.value(f"{SKOS}prefLabel") == MonolingualText(
        "Adams, Douglas, 1952-2001", "en"
    )
    assert pulled.same_as(adams) == {Resource("http://www.wikidata.org/entity/Q42")}
    assert not any(
        "other" in statement.subject.iri for statement in pulled.statements()
    )
    # Asked for N-Triples first, by content negotiation.
    assert web.asked[0] == "http://id.loc.gov/robots.txt"


def test_neighbors_resolve_politely_and_vocabularies_are_read_once():
    source, web, clock = source_with()
    pulled = source.pull([f"{LOC}n80076765"])
    # The friend's document names it with https: still recognized.
    assert pulled.stub(f"{LOC}n00000001").label() == "A Friend"
    # Every term of the hash vocabulary from one fetch of its document.
    assert pulled.label(f"{VOCAB}born") == "born (label)"
    assert pulled.stub(f"{VOCAB}Person").label() == "Person (label)"
    assert web.asked.count("http://vocab.example.org/terms") == 1
    # robots.txt disallows the private host: never fetched, left unresolved.
    assert "https://private.example.org/x" not in web.asked
    assert pulled.stub("https://private.example.org/x") is None
    assert pulled.stub(f"{LOC}n99999999") is None  # 404: unresolved, no error
    # At most one request a second to each host.
    assert clock["waits"] and all(wait <= 1.0 for wait in clock["waits"])


def test_documents_too_large_or_not_rdf_are_skipped():
    pages = {
        **PAGES,
        f"{LOC}n80076765": Reply("<html>a page</html>", "text/html"),
        f"{LOC}n00000001": FRIEND_NT * 100,
    }
    source, _, _ = source_with(pages, max_bytes=1000)
    assert source.pull([f"{LOC}n80076765"]).entities == {}  # HTML: not RDF
    assert source.pull([f"{LOC}n00000001"]).entities == {}  # over max_bytes


def test_other_formats_need_rdflib_and_use_it_when_present(monkeypatch):
    turtle = Reply("@prefix ... (Turtle)", "text/turtle")
    source, _, _ = source_with({**PAGES, f"{LOC}n80076765": turtle})
    monkeypatch.setitem(sys.modules, "rdflib", None)  # not installed
    with pytest.raises(ServiceError, match=r"remmi\[rdf\]"):
        source.pull([f"{LOC}n80076765"])

    # A stand-in rdflib: one document's graph, as rdflib gives it.
    fake = types.ModuleType("rdflib")

    class URIRef(str):
        pass

    class BNode(str):
        pass

    class Literal(str):
        def __new__(cls, value, lang=None, datatype=None):
            made = super().__new__(cls, value)
            made.language, made.datatype = lang, datatype
            return made

    class Graph:
        def parse(self, data, format, publicID):
            assert format == "turtle" and publicID.startswith("http")
            self.triples = [
                (
                    URIRef(f"{LOC}n80076765"),
                    URIRef(f"{SKOS}prefLabel"),
                    Literal("Adams", lang="en"),
                ),
                (URIRef(f"{LOC}n80076765"), URIRef(RDF_TYPE), URIRef(f"{VOCAB}Person")),
            ]

        def __iter__(self):
            return iter(self.triples)

    fake.URIRef, fake.BNode, fake.Literal, fake.Graph = URIRef, BNode, Literal, Graph
    monkeypatch.setitem(sys.modules, "rdflib", fake)
    source, _, _ = source_with({**PAGES, f"{LOC}n80076765": turtle})
    adams = source.pull([f"{LOC}n80076765"], depth="full", max_neighbors=0).entity(
        f"{LOC}n80076765",
    )
    assert adams.label() == "Adams" and adams.types == [Resource(f"{VOCAB}Person")]


def test_documents_and_entities_are_cached(tmp_path):
    source, web, _ = source_with(cache=ResponseCache(tmp_path / "cache.sqlite"))
    source.pull([f"{LOC}n80076765"])
    asked = len(web.asked)
    again = source.pull([f"{LOC}n80076765"])
    assert len(web.asked) == asked  # nothing fetched again
    assert again.stub(f"{LOC}n00000001").label() == "A Friend"


def test_a_user_agent_and_http_iris_are_required():
    with pytest.raises(ValueError, match="User-Agent"):
        LinkedDataSource(user_agent="")
    source, _, _ = source_with()
    with pytest.raises(ValueError, match="http"):
        source.resource("Q42")
