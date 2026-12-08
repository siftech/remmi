"""What each cached reply was for, and whose: recorded, cleared, counted."""

import sqlite3

from remmi import ResponseCache
from remmi import cache as cache_module
from test_chat import client_with, streamed


def fresh(path, **options):
    cache_module._announced.clear()
    return ResponseCache(path, **options)


def labels(cache):
    connection = sqlite3.connect(cache.path)
    return sorted(connection.execute("SELECT key, purpose, owner FROM entries"))


def test_entries_record_their_purpose_and_owner(tmp_path):
    cache = fresh(tmp_path / "c.sqlite", owner="analyst")
    cache.put("k1", {"a": 1}, purpose="claims")
    cache.put_many({"k2": [1], "k3": [2]}, purpose="embedding")
    cache.put("k4", "text")  # no purpose given
    assert labels(cache) == [
        ("k1", "claims", "analyst"),
        ("k2", "embedding", "analyst"),
        ("k3", "embedding", "analyst"),
        ("k4", None, "analyst"),
    ]
    stats = cache.stats()
    assert stats.purposes["embedding"][0] == 2 and stats.purposes["(untagged)"][0] == 1
    assert stats.owners == {"analyst": 4}
    assert fresh(tmp_path / "d.sqlite").owner is None  # nobody, by default


def test_clearing_takes_exactly_what_is_selected(tmp_path):
    mine = fresh(tmp_path / "c.sqlite", owner="me")
    theirs = ResponseCache(tmp_path / "c.sqlite", owner="them")
    mine.put("a", 1, purpose="claims")
    mine.put("b", 2, purpose="translation")
    theirs.put("c", 3, purpose="claims")
    assert mine.clear(purpose="claims", owner="me") == 1
    assert [key for key, *_ in labels(mine)] == ["b", "c"]
    assert mine.clear(purpose="claims") == 1  # anyone's
    assert [key for key, *_ in labels(mine)] == ["b"]


def test_a_file_from_an_earlier_remmi_is_upgraded_in_place(tmp_path):
    path = tmp_path / "old.sqlite"
    connection = sqlite3.connect(path)
    connection.executescript(
        "CREATE TABLE entries (key TEXT PRIMARY KEY, kind TEXT NOT NULL, "
        "value BLOB NOT NULL, size INTEGER NOT NULL, model TEXT, endpoint TEXT, "
        "created REAL NOT NULL, used REAL NOT NULL);",
    )
    connection.close()
    cache = fresh(path)
    cache.put("new", 1, purpose="chat")
    assert labels(cache) == [("new", "chat", None)]
    assert cache.get("new") == 1


def test_a_chat_reply_records_its_purpose_without_sending_it(tmp_path):
    cache = fresh(tmp_path / "c.sqlite")
    client, session = client_with(streamed("Bonjour."), cache=cache)
    client.complete([{"role": "user", "content": "Hello."}], purpose="translation")
    assert "purpose" not in session.requests[0]["json"]  # never sent
    assert [purpose for _, purpose, _ in labels(cache)] == ["translation"]
    client.complete([{"role": "user", "content": "Hello."}], purpose="claims")
    assert len(session.requests) == 1  # the same request: cached, whatever it's for
