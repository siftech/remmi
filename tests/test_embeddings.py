"""Embeddings through mbdr's /embed, against a fake server speaking its wire
protocol: headers declaring the vectors, then framed binary batches."""

import struct
import sys

import numpy as np
import pytest

requests = pytest.importorskip("requests")

from remmi.embeddings import MbdrEmbedder, ServiceError  # noqa: E402
from test_client import client_with  # noqa: E402

DIM = 4
FRAME = struct.Struct("<II")  # batch index, rows: as mbdr's protocol.py
ERROR_ROWS = 0xFFFFFFFF


def vector(text):
    """A deterministic unit vector per text, so placement can be checked."""
    seed = sum(ord(character) for character in text)
    values = np.random.default_rng(seed).normal(size=DIM).astype(np.float32)
    return values / np.linalg.norm(values)


def frames(texts, *, batch=2, error=None, end=True):
    """An /embed body, as mbdr writes one: each batch's frame header and its
    rows; then an error frame (with `error`), or the end frame (end=True)."""
    body = b""
    for number, start in enumerate(range(0, len(texts), batch)):
        rows = [vector(text) for text in texts[start : start + batch]]
        body += FRAME.pack(start, len(rows)) + np.stack(rows).tobytes()
        if error is not None and number == 0:
            message = error.encode()
            return (
                body
                + FRAME.pack(0, ERROR_ROWS)
                + struct.pack("<I", len(message))
                + message
            )
    return body + (FRAME.pack(0, 0) if end else b"")


class StreamedReply:
    """An /embed response: its headers, and its body in pieces of
    `piece` bytes, however the network might split it."""

    def __init__(self, body, *, count, model="mbdr-test", kind="query", piece=7):
        self.status_code = 200
        self.headers = {
            "X-Embed-Model": model,
            "X-Embed-Prompt": f"{kind}: ",
            "X-Embed-Dim": str(DIM),
            "X-Embed-Dtype": "float32",
            "X-Embed-Count": str(count),
            "X-Embed-Normalized": "true",
        }
        self._body = body
        self._piece = piece
        self.closed = False

    def iter_content(self, chunk_size=1):
        for start in range(0, len(self._body), self._piece):
            yield self._body[start : start + self._piece]

    def close(self):
        self.closed = True


def embedder_with(*replies, **options):
    """An embedder whose requests are answered by scripted replies."""
    embedder = MbdrEmbedder("https://mbdr.example", **options)
    service, session, _ = client_with(*replies)
    embedder.__dict__["_service"] = service
    return embedder, session


def reply_for(texts, **options):
    kind = options.pop("kind", "query")
    return StreamedReply(frames(texts, **options), count=len(texts), kind=kind)


def test_vectors_stream_into_place_with_what_produced_them():
    texts = ["a dam was shelled", "talks resumed", "x"]
    embedder, session = embedder_with(reply_for(texts), task="fact_checking")
    progress = []
    matrix, info = embedder.embed(
        texts,
        kind="query",
        progress=lambda done, total: progress.append((done, total)),
    )
    assert matrix.shape == (3, DIM) and matrix.flags.c_contiguous
    for row, text in zip(matrix, texts, strict=True):
        assert np.allclose(row, vector(text))  # each block in its place
    assert (info.model, info.prompt, info.kind) == ("mbdr-test", "query: ", "query")
    assert info.task == "fact_checking" and info.normalized
    assert progress == [(2, 3), (3, 3)]  # as each batch arrives
    ((verb, url, options),) = session.sent
    assert verb == "POST" and url.endswith("/embed")  # mbdr's endpoint
    assert options["stream"] is True
    assert options["json"] == {
        "texts": texts,
        "kind": "query",
        "dtype": "float32",
        "task": "fact_checking",
    }


def test_many_texts_go_as_several_requests_into_one_matrix():
    texts = ["one", "two", "three", "four", "five"]
    embedder, session = embedder_with(
        reply_for(texts[:2], kind="document"),
        reply_for(texts[2:4], kind="document"),
        reply_for(texts[4:], kind="document"),
        request_rows=2,
    )
    matrix, info = embedder.embed(texts, kind="document")
    assert [len(options["json"]["texts"]) for _, _, options in session.sent] == [
        2,
        2,
        1,
    ]
    for row, text in zip(matrix, texts, strict=True):
        assert np.allclose(row, vector(text))
    assert info.kind == "document"


def test_embedding_needs_nothing_of_mbdr_installed(monkeypatch):
    monkeypatch.setitem(sys.modules, "mbdr", None)  # None: importing it fails
    monkeypatch.setitem(sys.modules, "mbdr.client", None)
    embedder, _ = embedder_with(reply_for(["text"]))
    matrix, _ = embedder.embed(["text"])
    assert matrix.shape == (1, DIM)


@pytest.mark.parametrize(
    "body, message",
    [
        (frames(["a", "b", "c"], error="out of memory"), "after 2 rows: out of memory"),
        (frames(["a", "b", "c"], end=False), "the stream ended after 3 rows"),
        (frames(["a", "b", "c"])[:-12], "ended"),  # cut short, mid-batch
    ],
)
def test_failures_mid_stream_become_service_errors(body, message):
    reply = StreamedReply(body, count=3)
    embedder, _ = embedder_with(reply)
    with pytest.raises(ServiceError, match=message):
        embedder.embed(["a", "b", "c"])
    assert reply.closed  # the connection goes back, whatever happened


def test_a_stream_ending_short_of_its_declared_rows_is_an_error():
    reply = StreamedReply(frames(["a", "b"]), count=3)
    embedder, _ = embedder_with(reply)
    with pytest.raises(ServiceError, match="2 rows of 3 declared"):
        embedder.embed(["a", "b", "c"])


def test_a_reply_that_isnt_mbdrs_says_so():
    reply = StreamedReply(frames(["a"]), count=1)
    del reply.headers["X-Embed-Dim"]
    embedder, _ = embedder_with(reply)
    with pytest.raises(ServiceError, match="not an mbdr /embed reply"):
        embedder.embed(["a"])


def test_a_model_changing_between_requests_is_an_error():
    embedder, _ = embedder_with(
        reply_for(["one", "two"]),
        StreamedReply(frames(["three"]), count=1, model="another-model"),
        request_rows=2,
    )
    with pytest.raises(ServiceError, match="changed model"):
        embedder.embed(["one", "two", "three"])


def test_connection_failures_become_service_errors():
    error = requests.exceptions.ConnectionError("refused")
    embedder, _ = embedder_with(*[error] * 10)  # every retry refused too
    with pytest.raises(ServiceError, match="ConnectionError"):
        embedder.embed(["text"])
