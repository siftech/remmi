"""Chunking through mbdr's /chunk: results, caching, batching, vectors."""

import base64

import numpy as np
import pytest

requests = pytest.importorskip("requests")

from remmi import ResponseCache, ServiceError
from remmi import cache as cache_module
from remmi.chunking import Chunk
from remmi.embeddings import MbdrEmbedder
from test_client import FakeResponse, client_with

VERSION = "1.4.0+abbr.f978e1dd"


def info(version=VERSION, max_texts=3, max_text_chars=100, max_total_chars=60):
    return FakeResponse(
        body={
            "chunk": {
                "version": version,
                "max_texts": max_texts,
                "max_text_chars": max_text_chars,
                "max_total_chars": max_total_chars,
            },
            "model": "bge-m3",
            "compute_dtype": "bfloat16",
        },
    )


def reply(texts, version=VERSION, vectors=None, **extra):
    """/chunk's reply: each text one chunk, words for its size."""
    body = {
        "chunker": {
            "name": "cosine",
            "version": version,
            "compute_dtype": "bfloat16",
        },
        "model": "bge-m3",
        "texts": [
            {
                "language": None,
                "script": "Latn",
                "chunks": [{"start": 0, "end": len(text), "size": len(text.split())}],
                **extra,
            }
            for text in texts
        ],
    }
    if vectors is not None:
        body["vectors"] = vectors
    return FakeResponse(body=body)


def embedder_with(*replies, cache=None):
    embedder = MbdrEmbedder("https://mbdr.example", cache=cache)
    service, session, _ = client_with(*replies)
    embedder.__dict__["_json_service"] = service
    return embedder, session


def sent_texts(session):
    posts = [options for verb, _, options in session.sent if verb == "POST"]
    return [options["json"]["texts"] for options in posts]


def fresh_cache(tmp_path):
    cache_module._announced.clear()
    return ResponseCache(tmp_path / "responses.sqlite")


def test_chunks_come_back_as_spans_with_what_made_them():
    texts = ["Sanctions bite.", "Der 2. Weltkrieg endete."]
    embedder, session = embedder_with(info(), reply(texts))
    chunked, made_by = embedder.chunk(texts, max_size=400, languages=["en", "de"])
    assert chunked[1].chunks == (Chunk(0, len(texts[1]), 4),)  # four words
    assert chunked[1].texts(texts[1]) == ["Der 2. Weltkrieg endete."]
    assert chunked[0].script == "Latn" and chunked[0].vectors is None
    assert made_by.version == VERSION and made_by.model == "bge-m3"
    ((_, url, options),) = [sent for sent in session.sent if sent[0] == "POST"]
    assert url.endswith("chunk")
    assert options["json"]["languages"] == ["en", "de"]
    assert options["json"]["max_size"] == 400 and "include" not in options["json"]


def test_texts_chunked_before_come_from_the_cache(tmp_path):
    cache = fresh_cache(tmp_path)
    first = ["One text.", "Two text."]
    embedder, session = embedder_with(
        info(),
        reply(first),
        reply(["Three text."]),
        reply(["One text."]),
        cache=cache,
    )
    embedder.chunk(first, max_size=400)
    counts = []
    again, _ = embedder.chunk(
        ["Two text.", "Three text.", "One text."],
        max_size=400,
        progress=lambda done, total: counts.append((done, total)),
    )
    assert sent_texts(session) == [first, ["Three text."]]  # only the new one
    asked = ["Two text.", "Three text.", "One text."]
    shown = [result.texts(text)[0] for result, text in zip(again, asked, strict=True)]
    assert shown == asked  # in the order asked, cached or not
    assert counts == [(2, 3), (3, 3)]  # cached texts count as done
    embedder.chunk(["One text."], max_size=400, languages=["de"])  # new language
    assert sent_texts(session)[-1] == ["One text."]  # a different key: asked


def test_batches_fit_mbdrs_limits_and_long_texts_are_refused():
    texts = ["a" * 25, "b" * 25, "c" * 25, "d", "e"]  # 60 characters per request
    embedder, session = embedder_with(
        info(),
        reply(texts[:2]),
        reply(texts[2:5]),
    )
    embedder.chunk(texts, max_size=400)
    assert sent_texts(session) == [texts[:2], texts[2:5]]
    embedder, session = embedder_with(info())
    refusal = "text 1 has 101 characters; mbdr accepts at most 100"
    with pytest.raises(ValueError, match=refusal):
        embedder.chunk(["short", "x" * 101], max_size=400)
    assert not sent_texts(session)  # refused before sending anything


def test_vectors_are_decoded_as_the_reply_describes():
    rows = np.array([[1.0, 2.0], [3.0, 4.0]], dtype="<f4")
    described = {"dtype": "float32", "dim": 2, "normalized": False, "kind": "document"}
    encoded = base64.b64encode(rows.tobytes()).decode()
    embedder, session = embedder_with(
        info(),
        reply(["x"], vectors=described, chunk_vectors=encoded),
    )
    (chunked,), made_by = embedder.chunk(["x"], max_size=400, vectors=True)
    assert np.array_equal(chunked.vectors, rows) and chunked.vectors.flags.writeable
    assert made_by.vectors["dim"] == 2
    posts = [options["json"] for verb, _, options in session.sent if verb == "POST"]
    sent = posts[0]
    assert sent["include"] == ["chunk_vectors"] and sent["dtype"] == "float32"
    embedder, _ = embedder_with(
        info(), reply([""], vectors=described, chunk_vectors="")
    )
    (empty,), _ = embedder.chunk([""], max_size=400, vectors=True)
    assert empty.vectors.shape == (0, 2)  # no chunks, no rows


def test_a_new_chunker_version_is_kept_apart(tmp_path):
    cache = fresh_cache(tmp_path)
    embedder, session = embedder_with(
        info(),
        reply(["A text."], version="1.5.0"),  # mbdr upgraded since /info
        info(version="1.5.0"),
        cache=cache,
    )
    embedder.chunk(["A text."], max_size=400)
    again, made_by = embedder.chunk(["A text."], max_size=400)  # rereads /info
    assert made_by.version == "1.5.0"
    assert len(sent_texts(session)) == 1  # found under the new version's key


def test_mbdrs_refusals_say_why():
    embedder, _ = embedder_with(
        info(),
        FakeResponse(
            status=400,
            body={"detail": "extra_abbreviations: 'Yahoo!!' can never match"},
        ),
    )
    with pytest.raises(ServiceError, match="can never match"):
        embedder.chunk(["x"], max_size=400, extra_abbreviations=["Yahoo!!"])


def test_sentences_quotes_and_unsegmented_texts_carry_through():
    embedder, _ = embedder_with(
        info(),
        FakeResponse(
            body={
                "chunker": {"version": VERSION},
                "model": "bge-m3",
                "texts": [
                    {
                        "language": "th",
                        "script": "Thai",
                        "unsegmented": True,
                        "sentences": [[0, 3], [3, 6]],
                        "chunks": [
                            {"start": 0, "end": 3, "size": 3},
                            {"start": 3, "end": 6, "size": 3, "broken_quote": True},
                        ],
                    },
                ],
            },
        ),
    )
    (chunked,), _ = embedder.chunk(
        ["ภาษาไท"],
        max_size=3,
        sentences=True,
        languages=["th"],
    )
    assert chunked.unsegmented and chunked.sentences == ((0, 3), (3, 6))
    assert chunked.chunks[1].broken_quote and not chunked.chunks[0].broken_quote
