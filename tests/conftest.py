"""Shared test setup."""

import pytest

from remmi.client import forget_hosts
from remmi.knowledge.places import forget_names


@pytest.fixture(autouse=True)
def fresh_hosts():
    """Each test starts with no host paused, paced, or budgeted: hosts are
    shared process-wide, and tests reuse the same example hosts."""
    forget_hosts()
    yield
    forget_hosts()


@pytest.fixture(autouse=True)
def fresh_place_names():
    """Each test starts with no place names learned: names are shared
    process-wide, the first to name a place winning, so Nominatim's tests
    (which name Italy "Italia") would otherwise rename ROR's Italy."""
    forget_names()
    yield
    forget_names()
