"""Place names learned from sources, shared by the whole process."""

from remmi.knowledge.places import country, forget_names, learn_name, place_name


def test_the_first_name_given_for_a_place_wins():
    italy = country("IT")
    learn_name(italy, "Italy")
    learn_name(italy, "Italia")
    assert place_name(italy) == "Italy"


def test_forgetting_names_lets_a_place_be_named_again():
    italy = country("IT")
    learn_name(italy, "Italia")
    forget_names()
    assert place_name(italy) is None
    learn_name(italy, "Italy")
    assert place_name(italy) == "Italy"
