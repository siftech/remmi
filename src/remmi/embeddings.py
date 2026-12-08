"""Embeddings: texts in, vectors out, and what produced them.

    from remmi.embeddings import MbdrEmbedder

    embedder = MbdrEmbedder("https://mbdr.example", task="retrieval")
    matrix, info = embedder.embed(["a text", "another"], kind="query")

Needs NumPy (`pip install 'remmi[embeddings]'`), and for MbdrEmbedder
mbdr's client (`pip install mbdr`; https://github.com/siftech/mbdr). The
client is imported only when an embedder first sends texts, so remmi
doesn't depend on it.
"""

from __future__ import annotations

import importlib
import json
import logging
import threading
import warnings
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np

from .client import Progress, ServiceError

logger = logging.getLogger("remmi")


@dataclass(frozen=True)
class EmbeddingInfo:
    """What produced a set of embeddings: the model and prompt the server
    reports, the kind and task asked for, and the vectors' shape and scaling."""

    model: str
    prompt: str
    kind: str
    task: str | None
    dim: int
    dtype: str
    normalized: bool

    # Must match for two sets of embeddings to be compared. The kind may
    # differ (query against document is the point), and so may the prompt,
    # which follows the kind.
    MATCHING = ("model", "dim", "task", "normalized")

    def check_comparable(self, other: EmbeddingInfo) -> None:
        """Raise ValueError if `other`'s vectors can't be compared with these."""
        for name in self.MATCHING:
            mine, theirs = getattr(self, name), getattr(other, name)
            if mine != theirs:
                raise ValueError(
                    f"these embeddings can't be compared: different {name} "
                    f"({mine!r} vs. {theirs!r})",
                )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Embedder:
    """Base for embedding hosts: a subclass provides embed() (texts in,
    vectors and what produced them out). Domains add their own conveniences
    on top (embedding a whole corpus from its own text store, say)."""

    def embed(
        self,
        texts: Sequence[str],
        *,
        kind: str,
        task: str | None = None,
        progress: Progress | None = None,
    ) -> tuple[np.ndarray, EmbeddingInfo]:
        """A (len(texts), dim) matrix for these texts, embedded as `kind`
        (and for `task`, where the host has tasks; None: the embedder's own),
        and what produced it."""
        raise NotImplementedError


class MbdrEmbedder(Embedder):
    """An adapter for the mbdr embedding service
    (https://github.com/siftech/mbdr), which also chunks texts (chunk).

    One per endpoint and task, created once and shared, like ChatClient: it
    keeps connections open per thread and holds no per-request state.
    Requests over `request_rows` texts go through mbdr's embed_corpus
    (several requests, one matrix); smaller ones stream in one request.
    mbdr's errors come back as ServiceError, like every remmi client's.
    """

    def __init__(
        self,
        url: str,
        *,
        task: str | None = None,
        dim: int | None = None,
        dtype: str = "float32",
        request_rows: int = 8192,
        timeout: float = 600.0,
        cache: Any = None,
    ) -> None:
        self.url = url
        # A ResponseCache: vectors kept per text, so texts embedded before
        # aren't sent again, however they're batched.
        self.cache = cache
        self.task = task
        self.dim = dim
        self.dtype = dtype
        self.request_rows = request_rows
        self.timeout = timeout
        self._local = threading.local()

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.url!r}, task={self.task!r})"

    def chunk(
        self,
        texts: Sequence[str],
        *,
        max_size: int,
        languages: Sequence[str | None] | None = None,
        min_size: int | None = None,
        size_unit: str = "tokens",
        fill_margin: float | None = None,
        sentences: bool = False,
        vectors: bool = False,
        kind: str = "document",
        atomic_single_quotes: bool = False,
        extra_abbreviations: Sequence[str] = (),
        progress: Progress | None = None,
    ) -> tuple[list[Any], Any]:
        """Split texts into chunks of at most `max_size` (in `size_unit`:
        "tokens" or "characters"), through mbdr's /chunk: semantic breaks,
        quotations kept whole where possible. Returns one ChunkedText per text
        (spans into it, and, as asked, sentence spans and chunk vectors) and a
        ChunkingInfo (the chunker's version and options as applied, the
        model). See remmi.chunking.

        languages: one per text, or None; a stated language adds that
        language's rules (German ordinals, say), never guessed. min_size and
        fill_margin: mbdr's defaults when None. vectors: the chunks'
        embeddings, made as this embedder makes vectors (its dtype, dim, task),
        as `kind`. extra_abbreviations: words whose final mark doesn't end a
        sentence ("approx", "Yahoo!"). With a cache, texts chunked before
        aren't sent again."""
        from .chunking import chunk_texts

        return chunk_texts(
            self,
            texts,
            max_size=max_size,
            languages=languages,
            min_size=min_size,
            size_unit=size_unit,
            fill_margin=fill_margin,
            sentences=sentences,
            vectors=vectors,
            kind=kind,
            atomic_single_quotes=atomic_single_quotes,
            extra_abbreviations=extra_abbreviations,
            progress=progress,
        )

    def embed(
        self,
        texts: Sequence[str],
        *,
        kind: str = "query",
        task: str | None = None,
        progress: Progress | None = None,
    ) -> tuple[np.ndarray, EmbeddingInfo]:
        """Embed texts as `kind` ("query" or "document") for `task` (None:
        this embedder's task): a (len(texts), dim) matrix, and what produced
        it, the task used included, so incomparable vectors can't be mixed.

        With a cache, texts embedded before come from it and only the rest
        are sent; if the server answers with a different model than the
        cached vectors came from, they're discarded and every text is
        embedded afresh (with a warning), so vectors are never mixed."""
        task = self.task if task is None else task
        texts = list(texts)
        if not texts:
            raise ValueError("no texts to embed")
        if self.cache is None:
            return self._embed_uncached(texts, kind, task, progress)
        keys = [
            self.cache.key(
                "EMBED",
                self.url,
                json={
                    "text": text,
                    "kind": kind,
                    "task": task,
                    "dim": self.dim,
                    "dtype": self.dtype,
                },
            )
            for text in texts
        ]
        stored = {
            key: _unpacked(value) for key, value in self.cache.get_many(keys).items()
        }
        missing = [index for index, key in enumerate(keys) if key not in stored]
        if not missing:
            meta, _ = next(iter(stored.values()))
            matrix = np.stack([stored[key][1] for key in keys])
            if progress is not None:
                progress(len(texts), len(texts))
            logger.info("embedded %s texts, all from the cache", f"{len(texts):,}")
            return matrix, _info(meta, kind, task)
        hits = len(texts) - len(missing)
        counted = (
            None
            if progress is None
            else (lambda done, total: progress(hits + done, len(texts)))
        )
        fetched, info = self._embed_uncached(
            [texts[index] for index in missing],
            kind,
            task,
            counted,
        )
        meta = _meta_of(info)
        if any(cached_meta != meta for cached_meta, _ in stored.values()):
            logger.warning(
                "%s: answered with %s, unlike the cached vectors: re-embedding "
                "all %s texts",
                self.url,
                info.model,
                f"{len(texts):,}",
            )
            matrix, info = self._embed_uncached(texts, kind, task, progress)
            self.cache.put_many(
                {
                    key: _packed(meta, row)
                    for key, row in zip(keys, matrix, strict=True)
                },
                model=info.model,
                endpoint=self.url,
                purpose="embedding",
            )
            return matrix, info
        matrix = np.empty((len(texts), fetched.shape[1]), dtype=fetched.dtype)
        for key_index, key in enumerate(keys):
            if key in stored:
                matrix[key_index] = stored[key][1]
        matrix[missing] = fetched
        self.cache.put_many(
            {
                keys[index]: _packed(meta, row)
                for index, row in zip(missing, fetched, strict=True)
            },
            model=info.model,
            endpoint=self.url,
            purpose="embedding",
        )
        logger.info(
            "embedded %s texts, %s from the cache",
            f"{len(texts):,}",
            f"{hits:,}",
        )
        return matrix, info

    def _embed_uncached(
        self,
        texts: list[str],
        kind: str,
        task: str | None,
        progress: Progress | None,
    ) -> tuple[np.ndarray, EmbeddingInfo]:
        """Embed texts by asking the server (see embed)."""
        client = _mbdr()
        requests = importlib.import_module("requests")  # mbdr's own transport
        options = dict(url=self.url, dim=self.dim, dtype=self.dtype, task=task)
        try:
            if len(texts) > self.request_rows:
                matrix, meta = client.embed_corpus(
                    texts,
                    request_rows=self.request_rows,
                    progress=progress,
                    kind=kind,
                    timeout=self.timeout,
                    **options,
                )
            else:
                matrix, meta = self._one_request(client, texts, kind, progress, options)
        except client.EmbedError as error:
            raise ServiceError(f"{self.url}: {error}") from error
        except requests.RequestException as error:  # e.g. no connection
            raise ServiceError(f"{self.url}: {type(error).__name__}") from error
        info = EmbeddingInfo(
            model=meta.model,
            prompt=meta.prompt,
            kind=kind,
            task=task,
            dim=meta.dim,
            dtype=meta.dtype,
            normalized=meta.normalized,
        )
        logger.debug(
            "embedded %s texts with %s (%s)",
            f"{len(texts):,}",
            info.model,
            kind,
        )
        return matrix, info

    def _one_request(
        self,
        client: Any,
        texts: list[str],
        kind: str,
        progress: Progress | None,
        options: dict[str, Any],
    ) -> tuple[np.ndarray, Any]:
        """One streamed request, assembled like mbdr's embed() does, but
        keeping the response's metadata (embed() returns only the matrix)."""
        matrix, meta, done = None, None, 0
        for meta, index, block in client.embed_stream(
            texts,
            kind=kind,
            timeout=self.timeout,
            session=self._session(),
            **options,
        ):
            if matrix is None:
                matrix = np.empty((meta.count, meta.dim), dtype=block.dtype)
            matrix[index : index + len(block)] = block
            done += len(block)
            if progress is not None:
                progress(done, meta.count)
        if matrix is None:
            raise ServiceError(f"{self.url}: the stream ended with no vectors")
        return matrix, meta

    def _session(self) -> Any:
        session = getattr(self._local, "session", None)
        if session is None:
            requests = importlib.import_module("requests")
            session = self._local.session = requests.Session()
        return session


class BedderEmbedder(MbdrEmbedder):
    """MbdrEmbedder's old name, from when mbdr was called bedder. Deprecated:
    it warns, and goes away in remmi 0.21."""

    def __init__(self, url: str, **options: Any) -> None:
        warnings.warn(
            "BedderEmbedder is now MbdrEmbedder (bedder was renamed mbdr); "
            "the old name goes away in remmi 0.21",
            DeprecationWarning,
            stacklevel=2,  # point at the caller, not here
        )
        super().__init__(url, **options)


# Where mbdr's client may be installed: its own name first, then its name
# from before the rename, so an environment that still has the old client
# keeps working until it moves to mbdr. (The old name goes with
# BedderEmbedder.) Both have the same interface.
_CLIENT_MODULES = ("mbdr.client", "bedder.client")


def _mbdr() -> Any:
    for name in _CLIENT_MODULES:
        try:
            return importlib.import_module(name)
        except ImportError:
            continue
    raise ImportError(
        "MbdrEmbedder needs mbdr's client: pip install mbdr "
        "(https://github.com/siftech/mbdr)",
    )


# ------------------------------------------------------------- the cache


def _meta_of(info: EmbeddingInfo) -> dict[str, Any]:
    """What produced vectors, as kept with each cached one: model, prompt,
    size, type, and normalization (kind and task are in its key)."""
    return {
        "model": info.model,
        "prompt": info.prompt,
        "dim": info.dim,
        "dtype": info.dtype,
        "normalized": info.normalized,
    }


def _info(meta: dict[str, Any], kind: str, task: str | None) -> EmbeddingInfo:
    return EmbeddingInfo(kind=kind, task=task, **meta)


def _packed(meta: dict[str, Any], row: np.ndarray) -> bytes:
    """A vector and what produced it, as bytes: a line of JSON, then the
    vector's raw values."""
    header = json.dumps({**meta, "array": str(row.dtype)}, separators=(",", ":"))
    return header.encode("utf-8") + b"\n" + np.ascontiguousarray(row).tobytes()


def _unpacked(value: bytes) -> tuple[dict[str, Any], np.ndarray]:
    header, _, raw = value.partition(b"\n")
    meta = json.loads(header)
    dtype = meta.pop("array")
    return meta, np.frombuffer(raw, dtype=dtype)
