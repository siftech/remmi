"""remmi.cache: keys, values, limits, the first-use note, the per-project
location, the command line, and caching in each client."""

import contextlib
import io
import logging
import os

import numpy as np
import pytest

requests = pytest.importorskip("requests")

from remmi import cache as cache_module
from remmi.cache import ResponseCache, main, project_root


def fresh(tmp_path, **options):
    cache_module._announced.clear()  # each test: a first use
    return ResponseCache(tmp_path / "responses.sqlite", **options)


# --------------------------------------------------------------- the cache


def test_keys_follow_what_shapes_the_reply_and_nothing_else(tmp_path):
    cache = fresh(tmp_path)
    key = cache.key("post", "https://x/v1", json={"b": 2, "a": 1})
    assert key == cache.key("POST", "https://x/v1", json={"a": 1, "b": 2})
    assert key != cache.key("POST", "https://x/v1", json={"a": 1, "b": 3})
    assert key != cache.key("POST", "https://x/v2", json={"a": 1, "b": 2})
    assert key != fresh(tmp_path, version="2026-11").key(
        "POST",
        "https://x/v1",
        json={"a": 1, "b": 2},
    )  # a new version label: every key changes
    assert cache.key("POST", "u", data="x") == cache.key("POST", "u", data=b"x")


def test_replies_of_every_kind_round_trip(tmp_path):
    cache = fresh(tmp_path)
    cache.put("json", {"answer": [1, 2]}, model="m1", endpoint="https://x")
    cache.put("text", "plain text")
    cache.put("bytes", b"\x00\x01binary")
    assert cache.get("json") == {"answer": [1, 2]}
    assert cache.get("text") == "plain text"
    assert cache.get("bytes") == b"\x00\x01binary"
    assert cache.get("absent") is None
    assert set(cache.get_many(["json", "text", "absent"])) == {"json", "text"}
    assert (cache.hits, cache.misses) == (5, 2)
    stats = cache.stats()
    assert stats.entries == 3 and stats.models == {"(none)": 2, "m1": 1}


def test_entries_unused_too_long_are_dropped(tmp_path):
    cache = fresh(tmp_path, max_age_days=30)
    now = [1_000_000.0]
    cache._clock = lambda: now[0]
    cache.put("old", "a")
    now[0] += 20 * 86400
    cache.put("recent", "b")
    assert cache.get("old") == "a"  # a use: its age starts over
    now[0] += 31 * 86400
    cache.put("new", "c")
    assert cache.prune() == 2  # old and recent: each unused for 31 days
    assert cache.get("new") == "c" and cache.get("old") is None


def test_past_the_size_limit_the_least_recently_used_go_first(tmp_path):
    cache = fresh(tmp_path, max_size=3000)
    now = [0.0]
    cache._clock = lambda: now[0]
    noise = np.random.default_rng(0)
    for index in range(5):
        now[0] += 1
        cache.put(f"k{index}", noise.bytes(1000))  # incompressible: ~1 KB each
    now[0] += 1
    cache.get("k0")  # used again: now the most recent
    dropped = cache.prune()
    assert dropped >= 2 and cache.stats().stored_size <= 3000
    assert cache.get("k0") is not None and cache.get("k1") is None


def test_clearing_removes_one_models_entries_or_all(tmp_path):
    cache = fresh(tmp_path)
    cache.put("a", "1", model="old-model")
    cache.put("b", "2", model="new-model")
    assert cache.clear(model="old-model") == 1
    assert cache.get("a") is None and cache.get("b") == "2"
    assert cache.clear() == 1 and cache.stats().entries == 0


def test_the_first_use_in_a_process_says_how_the_cache_is_doing(tmp_path, caplog):
    cache = fresh(tmp_path, max_size=10_000)
    with caplog.at_level(logging.INFO, logger="remmi"):
        cache.put("a", "x")
        cache.get("a")
        ResponseCache(cache.path).get("a")  # another object, the same file
    notes = [r for r in caplog.records if "remmi cache" in r.getMessage()]
    assert len(notes) == 1  # once per process and file
    assert "limits: 10.0 KB, 30 days unused" in notes[0].getMessage()
    assert notes[0].levelno == logging.INFO
    cache_module._announced.clear()
    caplog.records.clear()
    full = ResponseCache(cache.path, max_size=10)  # well past 80% of 10 bytes
    with caplog.at_level(logging.INFO, logger="remmi"):
        full.get("a")
    (warning,) = [r for r in caplog.records if "remmi cache" in r.getMessage()]
    assert warning.levelno == logging.WARNING
    assert "near its size limit" in warning.getMessage()


def test_caches_live_in_the_project_never_in_a_home_folder(tmp_path):
    project = tmp_path / "project"
    (project / "src" / "deep").mkdir(parents=True)
    (project / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    before = os.getcwd()
    try:
        os.chdir(project / "src" / "deep")  # run from deep inside it
        assert project_root() == project.resolve()
        cache = ResponseCache()
        expected = project.resolve() / ".cache" / "remmi" / "responses.sqlite"
        assert cache.path == expected
    finally:
        os.chdir(before)
    bare = tmp_path / "bare"
    bare.mkdir()
    assert project_root(bare) == bare.resolve()  # no project: where it runs


def test_the_command_line_shows_and_clears(tmp_path):
    cache = fresh(tmp_path)
    cache.put("a", "1", model="m1")
    shown = io.StringIO()
    with contextlib.redirect_stdout(shown):
        main(["info", "--path", str(cache.path)])
    assert "1 entries" in shown.getvalue() and "m1: 1 entries" in shown.getvalue()
    cleared = io.StringIO()
    with contextlib.redirect_stdout(cleared):
        main(["clear", "--path", str(cache.path), "--model", "m1"])
    assert "removed 1 entries" in cleared.getvalue()
    missing = io.StringIO()
    with contextlib.redirect_stdout(missing):
        main(["info", "--path", str(tmp_path / "none.sqlite")])
    assert "no cache at" in missing.getvalue()


# ---------------------------------------------------------- in the clients


def test_service_replies_are_reused_unless_asked_not_to(tmp_path):
    from test_client import FakeResponse, client_with

    cache = fresh(tmp_path)
    client, session, _ = client_with(
        FakeResponse(body={"n": 1}),
        FakeResponse(body={"n": 2}),
        cache=cache,
    )
    body = {"model": "m1", "x": 1}
    assert client.request("POST", "score", json=body) == {"n": 1}
    assert client.request("POST", "score", json=body) == {"n": 1}  # from the cache
    assert len(session.sent) == 1
    assert client.request("POST", "score", json=body, use_cache=False) == {"n": 2}
    assert cache.stats().models == {"m1": 1}


def test_failures_are_never_cached(tmp_path):
    from remmi import ServiceError
    from test_client import FakeResponse, client_with

    cache = fresh(tmp_path)
    client, session, _ = client_with(
        FakeResponse(status=400, body={"error": "bad"}),
        FakeResponse(body={"ok": True}),
        cache=cache,
    )
    with pytest.raises(ServiceError):
        client.request("POST", "x", json={"a": 1})
    assert client.request("POST", "x", json={"a": 1}) == {"ok": True}  # asked again
    assert len(session.sent) == 2


def test_chat_completions_are_replayed_from_the_cache(tmp_path):
    from test_chat import FakeResponse, chunk, client_with

    lines = [
        chunk("<think>weighing it</think>The answer"),
        chunk(" is 4.", finish_reason="stop"),
        "data: [DONE]",
    ]
    cache = fresh(tmp_path)
    client, session = client_with(FakeResponse(lines=lines), cache=cache)
    messages = [{"role": "user", "content": "2 + 2?"}]
    live = client.complete(messages)
    again = client.complete(messages)  # no reply scripted: must come from the cache
    assert len(session.requests) == 1
    assert (again.text, again.thinking) == (live.text, live.thinking)
    assert again.text == "The answer is 4." and again.thinking == "weighing it"
    events = list(client.stream(messages))
    assert events[-1][1]["cached"] is True
    different = [{"role": "user", "content": "3 + 3?"}]
    client2, session2 = client_with(FakeResponse(lines=lines), cache=cache)
    client2.complete(different)  # a different question: asked
    assert len(session2.requests) == 1


def test_stopped_or_failed_streams_are_never_stored(tmp_path):
    from remmi.chat import StopStream
    from test_chat import FakeResponse, chunk, client_with

    lines = [chunk("one "), chunk("two "), chunk("three", finish_reason="stop")]
    cache = fresh(tmp_path)
    client, _ = client_with(FakeResponse(lines=[*lines, "data: [DONE]"]), cache=cache)

    def stop_at_two(kind, value):
        if kind == "text" and "two" in value:
            raise StopStream

    question = [{"role": "user", "content": "count"}]
    stopped = client.complete(question, on_event=stop_at_two)
    assert stopped.finish_reason == "stopped"
    assert cache.stats().entries == 0  # an incomplete answer isn't kept


def test_embeddings_are_cached_per_text(tmp_path, caplog):
    from remmi.embeddings import EmbeddingInfo, MbdrEmbedder

    asked = []

    def fake(texts, kind, task, progress, *, model="bge"):
        asked.append(list(texts))
        rows = np.array([[len(text), 1.0] for text in texts], dtype=np.float32)
        info = EmbeddingInfo(
            model=model,
            prompt="",
            kind=kind,
            task=task,
            dim=2,
            dtype="float32",
            normalized=False,
        )
        return rows, info

    embedder = MbdrEmbedder("https://embed.example", cache=fresh(tmp_path))
    embedder._embed_uncached = fake
    first, _ = embedder.embed(["a", "bb"])
    second, info = embedder.embed(["bb", "ccc", "a"])  # batched differently
    assert asked == [["a", "bb"], ["ccc"]]  # only the new text went out
    assert second.tolist() == [[2, 1], [3, 1], [1, 1]] and info.model == "bge"
    progress = []
    embedder.embed(["a", "bb"], progress=lambda *counts: progress.append(counts))
    assert asked[-1] == ["ccc"] and progress == [(2, 2)]  # all cached: nothing sent
    embedder._embed_uncached = lambda *args: fake(*args, model="other")
    with caplog.at_level(logging.WARNING, logger="remmi"):
        embedder.embed(["a", "dddd"])  # the server now runs another model
    assert asked[-2:] == [["dddd"], ["a", "dddd"]]  # everything again
    assert "unlike the cached vectors" in caplog.text
