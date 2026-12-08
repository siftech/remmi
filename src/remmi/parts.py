"""Message parts for chat requests: text, images, and files.

    from remmi.parts import file_part, image_part, text_part

    messages = [{"role": "user", "content": [
        text_part("What does this report conclude?"),
        file_part(pdf_bytes, "application/pdf", "report.pdf"),
        image_part(Path("chart.png")),
    ]}]

Parts are built in the OpenAI-compatible format (images as base64 data URLs
in "image_url" parts; files in "file" parts, for servers that take them),
carrying content without interpreting it: which model takes what is the
caller's knowledge (ChatClient's accepts= checks it before sending).
message_parts describes a conversation's parts, with each one's SHA-256 in
RFC 6920's form (ni:///sha-256;...), for provenance.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import mimetypes
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")
DIGEST_PREFIX = "ni:///sha-256;"


class PartError(ValueError):
    """Content that can't be sent as a part: an unsupported media type, too
    many bytes, or a part an endpoint doesn't accept."""


def text_part(text: str) -> dict[str, Any]:
    """A text part."""
    return {"type": "text", "text": str(text)}


def image_part(
    data: bytes | str | Path,
    media_type: str | None = None,
    *,
    max_bytes: int = 20_000_000,
) -> dict[str, Any]:
    """An image part: PNG, JPEG, WebP, or GIF, as a base64 data URL. data is
    bytes (media_type then required) or a path (its type guessed from the
    name unless given). Raises PartError for another type, or more than
    max_bytes."""
    raw, kind = _content(data, media_type, "image")
    if kind not in IMAGE_TYPES:
        raise PartError(
            f"images are sent as {', '.join(IMAGE_TYPES)}; got {kind}",
        )
    _check_size(raw, max_bytes, kind)
    return {"type": "image_url", "image_url": {"url": _data_url(raw, kind)}}


def file_part(
    data: bytes | str | Path,
    media_type: str | None = None,
    name: str | None = None,
    *,
    max_bytes: int = 50_000_000,
) -> dict[str, Any]:
    """A file part (a PDF, say), for servers that accept files: its name and
    contents, as a base64 data URL. data is bytes (media_type then required)
    or a path (type and name from it, unless given). Raises PartError for
    more than max_bytes."""
    raw, kind = _content(data, media_type, "file")
    _check_size(raw, max_bytes, kind)
    filename = name or (Path(data).name if isinstance(data, (str, Path)) else "file")
    return {
        "type": "file",
        "file": {"filename": filename, "file_data": _data_url(raw, kind)},
    }


def message_parts(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Every part of every message, described: its message and position,
    kind (text, image, file), media type, size in bytes, and digest of its
    bytes (ni:///sha-256;..., for content sent inline). Plain-text messages
    count as one text part."""
    found: list[dict[str, Any]] = []
    for message_index, message in enumerate(messages):
        content = message.get("content")
        parts = [content] if isinstance(content, str) else content
        for part_index, part in enumerate(parts or []):
            found.append(_described(message_index, part_index, part))
    return found


def check_accepted(parts: Iterable[Mapping[str, Any]], accepts: Sequence[str]) -> None:
    """Raise PartError for a part whose media type isn't among `accepts`
    (exact types, or families like "image/*"). Text is always accepted; an
    image linked by URL, with no known type, counts as "image/*"."""
    for part in parts:
        if part["kind"] == "text":
            continue
        kind = part.get("media_type") or f"{part['kind']}/*"
        if not any(_matches(kind, pattern) for pattern in accepts):
            raise PartError(
                f"message {part['message']}, part {part['part']}: this endpoint "
                f"doesn't take {kind} (it accepts {', '.join(accepts)})",
            )


def digest(data: bytes) -> str:
    """Bytes' identifier: their SHA-256 in RFC 6920's form."""
    raw = hashlib.sha256(data).digest()
    return DIGEST_PREFIX + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def is_part(value: Any) -> bool:
    """Whether a value is a message part (a mapping with a part's type)."""
    return isinstance(value, Mapping) and value.get("type") in {
        "text",
        "image_url",
        "file",
    }


# ---------------------------------------------------------------- inside


def _content(
    data: bytes | str | Path,
    media_type: str | None,
    what: str,
) -> tuple[bytes, str]:
    if isinstance(data, (bytes, bytearray)):
        if not media_type:
            raise PartError(f"a {what} given as bytes needs its media_type")
        return bytes(data), media_type
    path = Path(data)
    kind = media_type or mimetypes.guess_type(path.name)[0]
    if not kind:
        raise PartError(f"no media type for {path.name}: give media_type")
    return path.read_bytes(), kind


def _check_size(raw: bytes, max_bytes: int, kind: str) -> None:
    if len(raw) > max_bytes:
        raise PartError(
            f"{kind} of {len(raw):,} bytes is over the limit of {max_bytes:,}",
        )


def _data_url(raw: bytes, kind: str) -> str:
    return f"data:{kind};base64," + base64.b64encode(raw).decode("ascii")


def _from_data_url(url: str) -> tuple[bytes, str] | None:
    if not url.startswith("data:"):
        return None
    header, _, encoded = url.partition(",")
    kind = header[5:].split(";")[0]
    try:
        return base64.b64decode(encoded), kind
    except (binascii.Error, ValueError):
        return None


def _described(message: int, position: int, part: Any) -> dict[str, Any]:
    """One part's description: where it is, what it is, and its bytes' size
    and digest (None for content linked rather than sent)."""

    def described(
        kind: str,
        media_type: str | None,
        raw: bytes | None,
        **extra: Any,
    ) -> dict[str, Any]:
        return {
            "message": message,
            "part": position,
            "kind": kind,
            "media_type": media_type,
            "size": None if raw is None else len(raw),
            "digest": None if raw is None else digest(raw),
            **extra,
        }

    if isinstance(part, str):
        part = text_part(part)
    kind = part.get("type") if isinstance(part, Mapping) else None
    if kind == "text":
        return described("text", "text/plain", str(part.get("text", "")).encode())
    if kind == "image_url":
        url = str((part.get("image_url") or {}).get("url", ""))
        inline = _from_data_url(url)
        if inline is None:  # linked, not sent: no bytes to describe
            return described("image", None, None, url=url)
        raw, media = inline
        return described("image", media, raw)
    if kind == "file":
        file = part.get("file") or {}
        inline = _from_data_url(str(file.get("file_data", "")))
        raw, media = inline if inline else (None, None)
        return described("file", media, raw, name=file.get("filename"))
    return described(str(kind), None, None)


def _matches(kind: str, pattern: str) -> bool:
    if pattern.endswith("/*"):
        return kind.split("/")[0] == pattern[:-2]
    return kind == pattern
