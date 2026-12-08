"""The shared knowledge model: value types, entities and statements, pulls
with their caps, and per-entity caching, through a source made here."""

import datetime
import logging
from decimal import Decimal

import pytest

from remmi import ResponseCache
from remmi.knowledge import (
    Entity,
    KnowledgeSource,
    MonolingualText,
    NoValue,
    PropertyInfo,
    Pulled,
    Quantity,
    Reference,
    Resource,
    SomeValue,
    Statement,
    Stub,
    Time,
    best_rank,
)
from remmi.knowledge.source import neighbors, used_properties

WD = "http://www.wikidata.org/entity/"


def wd(local):
    return Resource(WD + local)


# ----------------------------------------------------------- values


def test_resources_show_short_ids_and_compare_by_iri():
    assert wd("Q42").id == "Q42" and str(wd("P31")) == "P31"
    assert (
        Resource("http://dbpedia.org/resource/Douglas_Adams").id == "dbr:Douglas_Adams"
    )
    assert Resource("https://example.org/x").id == "https://example.org/x"
    assert wd("Q5") == wd("Q5") and len({wd("Q5"), wd("Q5")}) == 1


def test_times_keep_their_precision():
    year = Time("+1952-00-00T00:00:00Z", precision="year")
    assert (year.year, year.month, year.day) == (1952, None, None)
    assert str(year) == "1952" and year.date() is None  # never 1 January
    day = Time("+1952-03-11T00:00:00Z", calendar=wd("Q1985727"))
    assert day.date() == datetime.date(1952, 3, 11) and str(day) == "1952-03-11"
    julian = Time("+1452-04-15T00:00:00Z", calendar=wd("Q1985786"))
    assert julian.date() is None  # not the same day in Python's calendar
    assert str(Time("-0500-00-00T00:00:00Z", precision="year")) == "-0500"
    assert str(
        Time("-13798000000-00-00T00:00:00Z", precision="hundred million years")
    ) == ("-13798000000 (hundred million years)")
    with pytest.raises(ValueError, match="precision"):
        Time("+2000", precision="fortnight")


def test_other_values():
    weight = Quantity(Decimal("8.1"), unit=wd("Q11570"))
    assert str(weight) == "8.1 Q11570" and weight == Quantity(
        Decimal("8.1"), wd("Q11570")
    )
    assert str(MonolingualText("Douglas", "en")) == "Douglas"
    assert SomeValue() != NoValue() and SomeValue() == SomeValue()


# ----------------------------------------------------------- entities


def statement(prop, value, rank="normal", **options):
    return Statement(wd("Q42"), wd(prop), value, rank=rank, **options)


def adams():
    claims = {
        wd("P69"): [
            statement(
                "P69",
                wd("Q691283"),
                qualifiers=((wd("P580"), Time("+1971-00-00T00:00:00Z", "year")),),
                references=(Reference(((wd("P248"), wd("Q5375741")),)),),
                id="Q42$1",
            ),
            statement("P69", wd("Q4961791"), id="Q42$2"),
        ],
        wd("P1082"): [
            statement("P1082", Quantity(Decimal(1)), rank="preferred", id="Q42$3"),
            statement("P1082", Quantity(Decimal(2)), id="Q42$4"),
            statement("P1082", Quantity(Decimal(3)), rank="deprecated", id="Q42$5"),
        ],
        wd("P26"): [statement("P26", NoValue(), id="Q42$6")],
    }
    return Entity(
        wd("Q42"),
        labels={"en": "Douglas Adams", "fr": "Douglas Adams (fr)"},
        types=[wd("Q5")],
        claims=claims,
    )


def test_statements_by_rank_and_their_qualifiers_and_references():
    entity = adams()
    assert [s.value for s in entity.statements("P1082")] == [Quantity(Decimal(1))]
    assert len(entity.statements("P1082", ranks="all")) == 3
    assert entity.statements("P1082", ranks="deprecated")[0].id == "Q42$5"
    assert entity.values("P69") == [wd("Q691283"), wd("Q4961791")]  # both normal
    first = entity.statements(wd("P69"))[0]
    assert first.qualifier("P580").year == 1971
    assert first.references[0].value("P248") == wd("Q5375741")
    assert entity.value("P26") == NoValue() and entity.value("P999") is None
    assert entity.label("de") == "Douglas Adams" and entity.label("fr").endswith("(fr)")
    with pytest.raises(ValueError, match="ranks"):
        entity.statements(ranks="some")
    assert best_rank([]) == []


def test_neighbors_come_in_priority_order_within_their_caps():
    entity = adams()
    chosen, over = neighbors(
        [entity],
        max_per_property=None,
        max_neighbors=None,
        skip={wd("Q42")},
    )
    # Statement values (preferred, normal, deprecated), qualifiers, references,
    # then types.
    assert chosen == [wd("Q691283"), wd("Q4961791"), wd("Q5375741"), wd("Q5")]
    chosen, over = neighbors([entity], max_per_property=1, max_neighbors=None)
    assert wd("Q4961791") in [resource for resource, _ in over]  # 2nd through P69
    chosen, over = neighbors([entity], max_per_property=None, max_neighbors=1)
    assert chosen == [wd("Q691283")] and len(over) == 3
    chosen, _ = neighbors(
        [entity], max_per_property=None, max_neighbors=None, references=False
    )
    assert wd("Q5375741") not in chosen
    assert used_properties([entity]) == [
        wd("P69"),
        wd("P580"),
        wd("P248"),
        wd("P1082"),
        wd("P26"),
    ]


# ----------------------------------------------------------- pulling


class Source(KnowledgeSource):
    """A source answering from what it's given, counting what it fetches."""

    name = "test"

    def __init__(self, entities, **options):
        super().__init__(**options)
        self.known = {entity.resource: entity for entity in entities}
        self.fetched = {"entity": [], "stub": [], "property": []}

    def resource(self, id):
        if isinstance(id, Resource):
            return id
        return Resource(id) if id.startswith("http") else wd(id)

    def fetch_entities(self, resources, languages):
        self.fetched["entity"] += resources
        return [
            self.known[resource] for resource in resources if resource in self.known
        ]

    def fetch_stubs(self, resources, languages):
        self.fetched["stub"] += resources
        return [
            Stub(resource, labels={"en": f"label of {resource.id}"})
            for resource in resources
        ]

    def fetch_properties(self, resources, languages):
        self.fetched["property"] += resources
        return [
            PropertyInfo(resource, labels={"en": f"prop {resource.id}"})
            for resource in resources
        ]

    def entity_to_cache(self, entity):
        return entity.resource.iri  # enough to find it again here

    def entity_from_cache(self, data):
        return self.known[Resource(data)]

    def same_as_of(self, entity):
        return {Resource("http://dbpedia.org/resource/Douglas_Adams")}


def test_a_full_pull_resolves_neighbors_shallow_and_labels_everything():
    source = Source([adams()])
    pulled = source.pull(["Q42"])
    assert (
        isinstance(pulled, Pulled) and pulled.entity("Q42").label() == "Douglas Adams"
    )
    assert pulled.stub("Q691283").label() == "label of Q691283"
    assert pulled.stub(wd("Q42")).label() == "Douglas Adams"  # from the full entity
    assert (
        pulled.label("P69") == "prop P69" and pulled.label(Quantity(Decimal(1))) is None
    )
    assert pulled.same_as("Q42") == {
        Resource("http://dbpedia.org/resource/Douglas_Adams")
    }
    assert wd("Q42") not in source.fetched["stub"]  # pulled in full: no stub needed
    with pytest.raises(KeyError, match="wasn't pulled"):
        pulled.entity("Q1")
    frame = pulled.statements_frame()
    assert len(frame) == 6 and set(frame["rank"]) == {
        "normal",
        "preferred",
        "deprecated",
    }
    row = frame[frame["statement_id"] == "Q42$1"].iloc[0]
    assert (row["value_label"], row["value_type"], row["qualifiers"]) == (
        "label of Q691283",
        "Resource",
        1,
    )
    qualifiers = pulled.qualifiers_frame()
    assert (
        list(qualifiers["qualifier"]) == ["P580"]
        and qualifiers["value_text"][0] == "1971"
    )


def test_caps_leave_neighbors_unresolved_and_say_so(caplog):
    source = Source([adams()])
    with caplog.at_level(logging.INFO, logger="remmi.knowledge"):
        pulled = source.pull(["Q42"], max_per_property=1, max_neighbors=2)
    assert pulled.stub("Q4961791") is None
    assert wd("Q4961791") in pulled.unresolved
    assert pulled.unresolved_by_property[wd("P69")] == 1
    assert "left unresolved by the caps" in caplog.text


def test_a_shallow_pull_fetches_stubs_only():
    source = Source([adams()])
    pulled = source.pull(["Q42", "Q5"], depth="shallow")
    assert pulled.entities == {} and set(pulled.stubs) == {wd("Q42"), wd("Q5")}
    assert source.fetched["entity"] == []
    with pytest.raises(ValueError, match="depth"):
        source.pull(["Q42"], depth="deep")


def test_each_entity_is_cached_on_its_own_until_stale(tmp_path):
    cache = ResponseCache(tmp_path / "cache.sqlite")
    source = Source([adams()], cache=cache, max_age=3600)
    now = [1_000_000.0]
    source._clock = lambda: now[0]
    source.pull(["Q42"])
    fetched = {kind: len(items) for kind, items in source.fetched.items()}
    source.pull(["Q42"])  # everything held: nothing fetched
    assert {kind: len(items) for kind, items in source.fetched.items()} == fetched
    source.pull(["Q42", "Q999"], depth="shallow")  # only the new one is fetched
    assert source.fetched["stub"][-1:] == [wd("Q999")]
    stubs_before = len(source.fetched["stub"])
    source.pull(["Q42"], depth="shallow", languages=["fr"])  # other languages: fetched
    assert len(source.fetched["stub"]) == stubs_before + 1
    now[0] += 7200  # stale
    source.pull(["Q42"])
    assert source.fetched["entity"][-1] == wd("Q42")
    source.pull(["Q404"])  # unknown to the source: remembered as such
    source.pull(["Q404"])
    assert source.fetched["entity"].count(wd("Q404")) == 1
