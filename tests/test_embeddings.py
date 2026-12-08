"""Embeddings, against a fake mbdr.client with the real one's interface."""

import sys
import types

import numpy as np
import pytest

requests = pytest.importorskip("requests")

from remmi.embeddings import (  # noqa: E402
    BedderEmbedder,
    EmbeddingInfo,
    MbdrEmbedder,
    ServiceError,
)


class FakeMeta:
    """Like mbdr's EmbedResponse: what the server reports in its headers."""

    def __init__(self, count, kind, dim=4):
        self.model, self.dim, self.dtype = "mbdr-test", dim, "float32"
        self.prompt = f"{kind}: "
        self.count, self.normalized = count, True


def vector(text):
    """A deterministic unit vector per text, so similarities are predictable."""
    seed = sum(ord(character) for character in text)
    values = np.random.default_rng(seed).normal(size=4).astype(np.float32)
    return values / np.linalg.norm(values)


class FakeClient(types.ModuleType):
    """Stands in for mbdr.client, recording how it's called."""

    class EmbedError(RuntimeError):
        pass

    def __init__(self):
        super().__init__("mbdr.client")
        self.calls = []
        self.fail_with = None

    def embed_stream(self, texts, *, kind="document", task=None, **options):
        self.calls.append(("embed_stream", len(texts), kind, task))
        if self.fail_with is not None:
            raise self.fail_with
        meta = FakeMeta(len(texts), kind)
        half = max(1, len(texts) // 2)  # two blocks, as batches arrive
        for start in range(0, len(texts), half):
            block = np.stack([vector(text) for text in texts[start : start + half]])
            yield meta, start, block

    def embed_corpus(self, texts, *, request_rows, progress=None, **options):
        call = ("embed_corpus", len(texts), options.get("kind"), request_rows)
        self.calls.append(call)
        matrix = np.stack([vector(text) for text in texts])
        if progress is not None:
            progress(len(texts), len(texts))
        return matrix, FakeMeta(len(texts), options.get("kind", "document"))


@pytest.fixture
def fake_mbdr(monkeypatch):
    """A fake mbdr.client for one test, removed after it, so no other test
    finds it installed."""
    client = FakeClient()
    package = types.ModuleType("mbdr")
    package.client = client
    monkeypatch.setitem(sys.modules, "mbdr", package)
    monkeypatch.setitem(sys.modules, "mbdr.client", client)
    return client


def test_small_requests_stream_and_keep_what_produced_them(fake_mbdr):
    client = fake_mbdr
    embedder = MbdrEmbedder("http://embedder", task="fact_checking")
    progress = []
    matrix, info = embedder.embed(
        ["a dam was shelled", "talks resumed", "x"],
        kind="query",
        progress=lambda done, total: progress.append((done, total)),
    )
    assert matrix.shape == (3, 4)
    assert np.allclose(matrix[1], vector("talks resumed"))  # blocks in place
    assert (info.model, info.prompt, info.kind) == ("mbdr-test", "query: ", "query")
    assert info.task == "fact_checking" and info.normalized
    assert progress[-1] == (3, 3)
    assert client.calls == [("embed_stream", 3, "query", "fact_checking")]


def test_large_requests_go_through_embed_corpus(fake_mbdr):
    client = fake_mbdr
    embedder = MbdrEmbedder("http://embedder", request_rows=2)
    _, info = embedder.embed(["one", "two", "three"], kind="document")
    assert client.calls == [("embed_corpus", 3, "document", 2)]
    assert info.kind == "document"


def test_mbdr_and_connection_failures_become_service_errors(fake_mbdr):
    client = fake_mbdr
    embedder = MbdrEmbedder("http://embedder")
    client.fail_with = client.EmbedError("server error after 10 rows: out of memory")
    with pytest.raises(ServiceError, match="out of memory"):
        embedder.embed(["text"])
    client.fail_with = requests.exceptions.ConnectionError("refused")
    with pytest.raises(ServiceError, match="ConnectionError"):
        embedder.embed(["text"])


def test_the_old_name_still_works_and_says_its_new_one(fake_mbdr):
    with pytest.warns(DeprecationWarning, match="now MbdrEmbedder"):
        embedder = BedderEmbedder("http://embedder", task="retrieval")
    assert isinstance(embedder, MbdrEmbedder)
    assert repr(embedder) == "BedderEmbedder('http://embedder', task='retrieval')"
    matrix, _ = embedder.embed(["text"])
    assert matrix.shape == (1, 4)


def test_an_environment_with_the_old_client_keeps_working(monkeypatch):
    # mbdr was called bedder: a machine may still have only the old client.
    client = FakeClient()
    package = types.ModuleType("bedder")
    package.client = client
    monkeypatch.setitem(sys.modules, "mbdr", None)  # None: importing it fails
    monkeypatch.setitem(sys.modules, "mbdr.client", None)
    monkeypatch.setitem(sys.modules, "bedder", package)
    monkeypatch.setitem(sys.modules, "bedder.client", client)
    MbdrEmbedder("http://embedder").embed(["text"])
    assert client.calls == [("embed_stream", 1, "query", None)]


def test_without_mbdr_the_error_says_how_to_install_it(monkeypatch):
    for name in ("mbdr", "mbdr.client", "bedder", "bedder.client"):
        monkeypatch.setitem(sys.modules, name, None)
    with pytest.raises(ImportError, match="pip install mbdr"):
        MbdrEmbedder("http://embedder").embed(["text"])


def info(**changes):
    values = dict(
        model="mbdr-test",
        prompt="document: ",
        kind="document",
        task=None,
        dim=4,
        dtype="float32",
        normalized=True,
    )
    return EmbeddingInfo(**{**values, **changes})
