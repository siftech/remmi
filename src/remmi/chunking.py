"""Semantic chunking through mbdr's /chunk: spans of texts, cached per text.

    embedder = MbdrEmbedder(url, cache=ResponseCache())
    chunked, info = embedder.chunk(texts, max_size=400, languages=["en", "de"])
    for text, result in zip(texts, chunked):
        for chunk, words in zip(result.chunks, result.texts(text)):
            ...  # chunk.start, chunk.end, chunk.size; words: the chunk's text

mbdr splits each text into sentences, embeds them, and breaks only as
needed to fit max_size, where consecutive sentences are least similar, never
inside a quotation if it can help it (see its /chunk specification). The
reply gives spans (character offsets into each text, as Python counts them),
so a chunk's text is always a slice of the original.

With a cache, each text's chunks are kept, keyed by the text, its language,
the options, and the chunker's version, model, and compute precision (read
from mbdr's /info), so texts chunked before aren't sent again, through
rebuilds too, and chunks from different chunker versions never mix. Batches
are split to mbdr's published limits; a text over its per-text limit is
refused before anything is sent.
"""

from __future__ import annotations

import base64
import logging
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import numpy as np

from .client import Progress, ServiceClient

if TYPE_CHECKING:
    from .embeddings import MbdrEmbedder

logger = logging.getLogger("remmi")

INFO_SECONDS = 60.0  # how long /info's chunker version is trusted


@dataclass(frozen=True)
class Chunk:
    """One chunk of a text: `text[start:end]`, its size in the request's
    unit, and whether a quotation had to be cut at its start (only a
    quotation longer than max_size ever is)."""

    start: int
    end: int
    size: int
    broken_quote: bool = False


@dataclass(frozen=True)
class ChunkedText:
    """One text's chunks, with the language given for it, the script mbdr
    detected (ISO 15924: "Latn", "Hani", ...), whether it was unsegmented (a
    script without sentence segmentation, split as a last resort), and, when
    asked for, its sentence spans and its chunks' vectors (one row each)."""

    chunks: tuple[Chunk, ...]
    language: str | None
    script: str | None
    unsegmented: bool = False
    sentences: tuple[tuple[int, int], ...] | None = None
    vectors: np.ndarray | None = field(default=None, compare=False)

    def texts(self, text: str) -> list[str]:
        """The chunks' texts: slices of `text`, the text that was chunked."""
        return [text[chunk.start : chunk.end] for chunk in self.chunks]


@dataclass(frozen=True)
class ChunkingInfo:
    """What produced the chunks: the chunker (its name, version, and every
    option as applied), the embedding model, and, when vectors were asked
    for, how they were made and encoded."""

    chunker: Mapping[str, Any]
    model: str
    vectors: Mapping[str, Any] | None = None

    @property
    def version(self) -> str:
        """The chunker's version: an opaque string, compared, never parsed."""
        return str(self.chunker.get("version"))


def chunk_texts(
    embedder: MbdrEmbedder,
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
) -> tuple[list[ChunkedText], ChunkingInfo]:
    """Chunk texts through mbdr (see MbdrEmbedder.chunk)."""
    texts = list(texts)
    if not texts:
        raise ValueError("no texts to chunk")
    languages = list(languages) if languages is not None else [None] * len(texts)
    if len(languages) != len(texts):
        raise ValueError(f"{len(languages)} languages for {len(texts)} texts")
    limits = _limits(embedder)
    for index, text in enumerate(texts):
        if len(text) > limits["max_text_chars"]:
            raise ValueError(
                f"text {index} has {len(text):,} characters; mbdr accepts at "
                f"most {limits['max_text_chars']:,} (chunk.max_text_chars)",
            )
    options: dict[str, Any] = {
        "max_size": max_size,
        "size_unit": size_unit,
        "atomic_single_quotes": atomic_single_quotes,
        "extra_abbreviations": sorted(set(extra_abbreviations)),
    }
    if min_size is not None:
        options["min_size"] = min_size
    if fill_margin is not None:
        options["fill_margin"] = fill_margin
    include = [
        name
        for name, wanted in (("sentences", sentences), ("chunk_vectors", vectors))
        if wanted
    ]
    if include:
        options["include"] = include
    if vectors:
        options.update(_vector_options(embedder, kind))

    def key(index: int, identity: Mapping[str, Any]) -> str:
        return embedder.cache.key(
            "CHUNK",
            embedder.url,
            json={
                "text": texts[index],
                "language": languages[index],
                **options,
                **identity,
            },
        )

    found: dict[int, dict[str, Any]] = {}
    identity = _identity(limits)
    if embedder.cache is not None:
        keys = [key(index, identity) for index in range(len(texts))]
        stored = embedder.cache.get_many(keys)
        found = {i: stored[k] for i, k in enumerate(keys) if k in stored}
    missing = [index for index in range(len(texts)) if index not in found]
    done = len(found)
    if progress is not None and done:
        progress(done, len(texts))
    batches = _batches(missing, texts, limits)
    logger.info(
        "chunking %s texts: %s from the cache, %s to send in %s requests "
        "(each at most %s texts, %s characters)",
        f"{len(texts):,}",
        f"{len(found):,}",
        f"{len(missing):,}",
        f"{len(batches):,}",
        f"{limits['max_texts']:,}",
        f"{limits['max_total_chars']:,}",
    )
    for batch in batches:
        reply = _service(embedder).request(
            "POST",
            "chunk",
            json={
                "texts": [texts[i] for i in batch],
                "languages": [languages[i] for i in batch],
                **options,
            },
            use_cache=False,  # cached per text, here, not per request
        )
        entries = _entries(reply, len(batch))
        if embedder.cache is not None:
            replied = _reply_identity(reply)
            if replied != identity:  # mbdr changed since /info was read
                logger.info("mbdr's chunker is now %s", replied["chunker_version"])
                _forget_limits(embedder)
            fresh = zip(batch, entries, strict=True)
            embedder.cache.put_many(
                {key(index, replied): entry for index, entry in fresh},
                model=reply.get("model"),
                endpoint=f"{embedder.url}/chunk",
                purpose="chunking",
            )
        found.update(zip(batch, entries, strict=True))
        done += len(batch)
        if progress is not None:
            progress(done, len(texts))
    results = [_chunked(found[index]) for index in range(len(texts))]
    info = found[0]["info"]
    return results, ChunkingInfo(info["chunker"], info["model"], info.get("vectors"))


# ------------------------------------------------------------- the service


def _service(embedder: MbdrEmbedder) -> ServiceClient:
    """The embedder's client for mbdr's JSON endpoints (/chunk, /info),
    made once: retries, timeouts, and mbdr's messages on failure."""
    with _creating:
        service = embedder.__dict__.get("_json_service")
        if service is None:
            service = ServiceClient(
                embedder.url,
                timeout=(10.0, embedder.timeout),
                label="mbdr",
            )
            embedder.__dict__["_json_service"] = service
    return service


_creating = threading.Lock()


def _limits(embedder: MbdrEmbedder) -> dict[str, Any]:
    """mbdr's /info for chunking (its version, limits, model, and compute
    precision), read once and trusted for INFO_SECONDS."""
    held = embedder.__dict__.get("_chunk_info")
    if held is not None and time.monotonic() - held[0] < INFO_SECONDS:
        return held[1]
    info = _service(embedder).request("GET", "info", use_cache=False)
    chunk = info["chunk"]
    limits = {
        "version": chunk["version"],
        "max_texts": chunk["max_texts"],
        "max_text_chars": chunk["max_text_chars"],
        "max_total_chars": chunk["max_total_chars"],
        "model": info.get("model"),
        "compute_dtype": info.get("compute_dtype"),
    }
    embedder.__dict__["_chunk_info"] = (time.monotonic(), limits)
    return limits


def _forget_limits(embedder: MbdrEmbedder) -> None:
    embedder.__dict__.pop("_chunk_info", None)


def _identity(limits: Mapping[str, Any]) -> dict[str, Any]:
    """What, beyond the request, decides chunks: from /info."""
    return {
        "chunker_version": limits["version"],
        "model": limits["model"],
        "compute_dtype": limits["compute_dtype"],
    }


def _reply_identity(reply: Mapping[str, Any]) -> dict[str, Any]:
    """The same, as a reply reports it."""
    return {
        "chunker_version": reply["chunker"]["version"],
        "model": reply.get("model"),
        "compute_dtype": reply["chunker"].get("compute_dtype"),
    }


def _vector_options(embedder: MbdrEmbedder, kind: str) -> dict[str, Any]:
    """Chunk vectors as the embedder makes vectors: its dtype, dim, task."""
    options: dict[str, Any] = {"kind": kind, "dtype": embedder.dtype}
    if embedder.dim is not None:
        options["dim"] = embedder.dim
    if embedder.task is not None:
        options["task"] = embedder.task
    return options


def _batches(
    indexes: Sequence[int],
    texts: Sequence[str],
    limits: Mapping[str, Any],
) -> list[list[int]]:
    """Texts grouped into requests within mbdr's limits: so many texts,
    so many characters in all."""
    batches: list[list[int]] = []
    batch: list[int] = []
    characters = 0
    for index in indexes:
        size = len(texts[index])
        full = len(batch) >= limits["max_texts"]
        heavy = characters + size > limits["max_total_chars"]
        if batch and (full or heavy):
            batches.append(batch)
            batch, characters = [], 0
        batch.append(index)
        characters += size
    if batch:
        batches.append(batch)
    return batches


# ---------------------------------------------------------------- replies


def _entries(reply: Mapping[str, Any], count: int) -> list[dict[str, Any]]:
    """Each text's part of a reply, in a form to cache: its chunks, sentences,
    and vectors (still encoded), with what produced them."""
    texts = reply.get("texts", [])
    if len(texts) != count:
        raise ValueError(f"mbdr sent {count} texts, got {len(texts)} back")
    info = {
        "chunker": reply["chunker"],
        "model": reply.get("model"),
        "vectors": reply.get("vectors"),
    }
    return [
        {
            "chunks": [
                [
                    item["start"],
                    item["end"],
                    item["size"],
                    bool(item.get("broken_quote")),
                ]
                for item in entry.get("chunks", [])
            ],
            "language": entry.get("language"),
            "script": entry.get("script"),
            "unsegmented": bool(entry.get("unsegmented")),
            "sentences": entry.get("sentences"),
            "vectors": entry.get("chunk_vectors"),
            "info": info,
        }
        for entry in texts
    ]


def _chunked(entry: Mapping[str, Any]) -> ChunkedText:
    sentences = entry.get("sentences")
    return ChunkedText(
        chunks=tuple(Chunk(*item) for item in entry["chunks"]),
        language=entry.get("language"),
        script=entry.get("script"),
        unsegmented=entry.get("unsegmented", False),
        sentences=tuple(tuple(span) for span in sentences) if sentences else None,
        vectors=_vectors(entry.get("vectors"), entry["info"].get("vectors")),
    )


def _vectors(encoded: str | None, described: Mapping[str, Any] | None) -> Any:
    """A text's chunk vectors, from base64 of a little-endian buffer (rows in
    chunk order), typed and sized as the reply's `vectors` says."""
    if encoded is None or described is None:
        return None
    dtype = np.dtype(described["dtype"]).newbyteorder("<")
    raw = base64.b64decode(encoded)
    matrix = np.frombuffer(raw, dtype=dtype).reshape(-1, described["dim"])
    return matrix.astype(matrix.dtype.newbyteorder("="))  # native order, writable
