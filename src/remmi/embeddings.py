"""Embeddings: texts in, vectors out, and what produced them.

    from remmi.embeddings import MbdrEmbedder

    embedder = MbdrEmbedder("https://mbdr.example", task="retrieval")
    matrix, info = embedder.embed(["a text", "another"], kind="query")

Needs NumPy (`pip install 'remmi[embeddings]'`), and nothing of mbdr's:
MbdrEmbedder speaks mbdr's HTTP protocol itself, its framed binary
vectors included (see "mbdr's wire protocol" below).
"""

from __future__ import annotations

import json
import logging
import struct
import threading
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np

from .client import Progress, ServiceClient, ServiceError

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
    holds no per-request state. Vectors stream back as mbdr's framed binary,
    read straight into one matrix; more than `request_rows` texts go as
    several requests into the same matrix. Requests go through a
    ServiceClient (retries, pacing), and mbdr's errors, mid-stream ones
    too, come back as ServiceError, like every remmi client's.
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
        """Embed texts by asking the server (see embed): `request_rows` texts
        per request, every block written in place in one matrix, allocated
        once the first reply says its width."""
        service = _service(self)
        matrix, first, done = None, None, 0
        for start in range(0, len(texts), self.request_rows):
            part = texts[start : start + self.request_rows]
            for meta, index, block in _embed_stream(
                service,
                part,
                kind=kind,
                task=task,
                dtype=self.dtype,
                dim=self.dim,
            ):
                if matrix is None:
                    first = meta
                    matrix = np.empty((len(texts), meta.dim), dtype=block.dtype)
                elif (meta.model, meta.dim) != (first.model, first.dim):
                    raise ServiceError(
                        f"{self.url}: the server changed model or width between "
                        f"requests: {first.model}/{first.dim} to "
                        f"{meta.model}/{meta.dim}",
                    )
                row = start + index
                matrix[row : row + len(block)] = block
                done += len(block)
                if progress is not None:
                    progress(done, len(texts))
        if matrix is None or done != len(texts):
            raise ServiceError(
                f"{self.url}: {done:,} vectors came back for {len(texts):,} texts",
            )
        info = EmbeddingInfo(
            model=first.model,
            prompt=first.prompt,
            kind=kind,
            task=task,
            dim=first.dim,
            dtype=first.dtype,
            normalized=first.normalized,
        )
        logger.debug(
            "embedded %s texts with %s (%s)",
            f"{len(texts):,}",
            info.model,
            kind,
        )
        return matrix, info


def _service(embedder: MbdrEmbedder) -> ServiceClient:
    """The embedder's client for mbdr's endpoints (/embed, /chunk, /info),
    made once: retries, pacing, timeouts, and mbdr's messages on failure."""
    with _creating:
        service = embedder.__dict__.get("_service")
        if service is None:
            service = ServiceClient(
                embedder.url,
                timeout=(10.0, embedder.timeout),
                label="mbdr",
            )
            embedder.__dict__["_service"] = service
    return service


_creating = threading.Lock()


# ------------------------------------------------------ mbdr's wire protocol
#
# /embed answers with headers declaring the vectors' width, dtype, and count,
# then a body of frames: <uint32 batch index><uint32 row count>, little-
# endian, followed by count x dim rows (C order). A count of 0 ends the
# stream; 0xFFFFFFFF is an error, followed by <uint32 length> and a UTF-8
# message. Mirrored from mbdr's protocol.py, so remmi needs nothing of mbdr's
# installed; the binary frames, not JSON, are what make large batches fast.

_FRAME_HEADER = struct.Struct("<II")  # batch index, rows
_ERROR_LENGTH = struct.Struct("<I")  # bytes of the error's message
_END_ROWS = 0
_ERROR_ROWS = 0xFFFFFFFF
_READ_SIZE = 1 << 20  # bytes asked of the connection at a time


@dataclass(frozen=True)
class _StreamMeta:
    """What an /embed reply's headers declare."""

    model: str
    prompt: str
    dim: int
    dtype: str
    count: int
    normalized: bool

    @classmethod
    def from_headers(cls, headers: Any, url: str) -> _StreamMeta:
        try:
            return cls(
                model=headers["X-Embed-Model"],
                prompt=headers["X-Embed-Prompt"],
                dim=int(headers["X-Embed-Dim"]),
                dtype=headers["X-Embed-Dtype"],
                count=int(headers["X-Embed-Count"]),
                normalized=headers["X-Embed-Normalized"] == "true",
            )
        except (KeyError, ValueError) as error:
            raise ServiceError(
                f"{url}: not an mbdr /embed reply (missing or bad {error})",
            ) from error


class _Bytes:
    """Exact-length reads over a response's byte pieces, however the network
    happened to split them."""

    def __init__(self, pieces: Iterable[bytes]) -> None:
        self._pieces = iter(pieces)
        self._buffer = bytearray()

    def read(self, size: int) -> bytes | None:
        """`size` bytes, or None if the stream ends before them."""
        while len(self._buffer) < size:
            piece = next(self._pieces, None)
            if piece is None:
                return None
            self._buffer += piece
        taken = bytes(self._buffer[:size])
        del self._buffer[:size]
        return taken


def _embed_stream(
    service: ServiceClient,
    texts: list[str],
    *,
    kind: str,
    task: str | None,
    dtype: str,
    dim: int | None,
) -> Iterator[tuple[_StreamMeta, int, np.ndarray]]:
    """One /embed request: (meta, row index, block) for each batch of vectors
    as it arrives. Raises ServiceError for a server error mid-stream, a stream
    cut short, or a row count unlike the one declared."""
    body: dict[str, Any] = {"texts": texts, "kind": kind, "dtype": dtype}
    if task is not None:
        body["task"] = task
    if dim is not None:
        body["dim"] = dim
    url = service.url("embed")
    # Never from a cache, nor retried once it's begun: the stream is read once.
    response = service.request(
        "POST",
        "embed",
        json=body,
        stream=True,
        expect="response",
        use_cache=False,
    )
    try:
        meta = _StreamMeta.from_headers(response.headers, url)
        row_type = np.dtype(meta.dtype)
        row_bytes = meta.dim * row_type.itemsize
        stream = _Bytes(response.iter_content(chunk_size=_READ_SIZE))
        received = 0
        while True:
            header = stream.read(_FRAME_HEADER.size)
            if header is None:
                raise ServiceError(f"{url}: the stream ended after {received} rows")
            index, rows = _FRAME_HEADER.unpack(header)
            if rows == _ERROR_ROWS:
                raise ServiceError(
                    f"{url}: failed after {received} rows: {_error_message(stream)}",
                )
            if rows == _END_ROWS:
                if received != meta.count:
                    raise ServiceError(
                        f"{url}: the stream ended at {received} rows of "
                        f"{meta.count} declared",
                    )
                return
            payload = stream.read(rows * row_bytes)
            if payload is None:
                raise ServiceError(f"{url}: the stream ended mid-batch")
            block = np.frombuffer(payload, dtype=row_type).reshape(rows, meta.dim)
            received += rows
            yield meta, index, block
    finally:
        response.close()


def _error_message(stream: _Bytes) -> str:
    """An error frame's message: its length, then that many UTF-8 bytes."""
    length = stream.read(_ERROR_LENGTH.size)
    if length is None:
        return "(the stream ended before the server's message)"
    (size,) = _ERROR_LENGTH.unpack(length)
    message = stream.read(size)
    if message is None:
        return "(the stream ended mid-message)"
    return message.decode("utf-8", "replace")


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
