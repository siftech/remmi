"""A client for OpenAI-compatible chat completions (/v1/chat/completions).

Create one per endpoint and model, once (e.g. at import), and share it: it
keeps connections open between requests and holds no per-request state, so
concurrent users can't see each other's output.

    llm = ChatClient(host, model, api_key=key, auth_header="x-api-key")

    result = llm.complete(messages, on_text=set_progress)   # in a callback
    result.text, result.finish_reason, result.usage

    results = llm.complete_many(conversations, concurrency=8)  # in batch
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import requests

from .client import RETRYABLE, ServiceClient, ServiceError, error_message
from .parts import (
    PartError,
    check_accepted,
    file_part,
    image_part,
    is_part,
    message_parts,
    text_part,
)
from .processes import PerProcess

__all__ = [
    "RETRYABLE",
    "ChatClient",
    "ChatResult",
    "PartError",
    "ServiceError",
    "ToolCall",
    "file_part",
    "image_part",
    "message_parts",
    "parse_stream_line",
    "text_part",
    "tool_message",
]

# Never logs keys or message contents: only sizes, timings, and statuses.
logger = logging.getLogger("remmi")


@dataclass(frozen=True)
class ToolCall:
    """A tool call the model asked for (OpenAI-style function calling):
    remmi carries it, the caller decides whether and how to run it.

    arguments: the parsed JSON object, or None when the model's JSON doesn't
    parse (or isn't an object): see error, and tell the model, rather than
    raising, since a model's mistake is data for the caller. arguments_text:
    exactly what the model wrote. index: its position among the reply's
    calls. raw: the call in the provider's format, as received (assembled
    from its fragments, when streamed), for provenance.
    """

    id: str
    name: str
    arguments: Mapping[str, Any] | None
    arguments_text: str
    index: int = 0
    raw: Mapping[str, Any] = field(default_factory=dict)
    error: str | None = None


def tool_message(call: ToolCall | str, content: Any) -> dict[str, Any]:
    """The message answering one tool call, by its id, for the next turn:
    {"role": "tool", "tool_call_id": ..., "content": ...}. Content may be
    text, parts (a list of remmi.parts; many servers take only text in tool
    replies, so check accepts), or anything else, sent as JSON."""
    call_id = call.id if isinstance(call, ToolCall) else call
    if isinstance(content, list) and content and all(map(is_part, content)):
        body: Any = list(content)
    else:
        body = content if isinstance(content, str) else json.dumps(content)
    return {"role": "tool", "tool_call_id": call_id, "content": body}


@dataclass(frozen=True)
class ChatResult:
    """One completion: its text, why it stopped, and what produced it.

    str(result) is the text, so code that used a plain string keeps working.
    `truncated` is True when the output hit max_tokens: it's incomplete.
    In batch (complete_many), a failed item has `error` set and empty text.
    tool_calls: the tools the model asked to call, in order (see ToolCall);
    `message` is this turn as the next request's messages need it.
    parts: what was sent, part by part: kind, media type, size, and digest
    (ni:///sha-256;...), for provenance (see remmi.parts.message_parts).
    """

    text: str
    finish_reason: str | None = None
    usage: Mapping[str, Any] | None = None
    model: str = ""
    options: Mapping[str, Any] = field(default_factory=dict)  # seed, temperature, ...
    seconds: float = 0.0
    finished_at: str = ""
    error: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    parts: tuple[Mapping[str, Any], ...] = ()
    # The model's thinking, apart from its text: from a server's reasoning
    # field, or split out of inline <think> tags. Never part of str(result).
    thinking: str = ""

    def __str__(self) -> str:
        return self.text

    @property
    def message(self) -> dict[str, Any]:
        """This turn as an assistant message, to append before the tool
        replies (tool_message): its text, and its tool calls as the provider
        sent them, so their ids line up with the replies."""
        message: dict[str, Any] = {"role": "assistant", "content": self.text or None}
        if self.tool_calls:
            message["tool_calls"] = [dict(call.raw) for call in self.tool_calls]
        return message

    @property
    def truncated(self) -> bool:
        return self.finish_reason == "length"


def parse_stream_line(line: str) -> dict[str, Any] | str | None:
    """One line of a server-sent event stream: its JSON payload, "[DONE]" at
    the end, or None for anything else (blank lines, comments, event names).
    A data line that isn't valid JSON raises ValueError."""
    if not line.startswith("data:"):
        return None
    payload = line[5:].strip()
    if payload == "[DONE]":
        return "[DONE]"
    return json.loads(payload)


class StopStream(Exception):
    """Raised by an on_event callback to end a completion early: complete()
    closes the stream and returns what arrived, finish_reason "stopped"."""


# Where a server sends a thinking model's reasoning, apart from its content.
THINKING_FIELDS = ("reasoning_content", "reasoning", "thinking")
# Inline thinking, in the text itself: split out, never left in the answer.
THINKING_TAGS = (("<think>", "</think>"), ("<thinking>", "</thinking>"))


class ThinkingSplitter:
    """Splits streamed text into ("text", ...) and ("thinking", ...) pieces at
    inline thinking tags, holding back the end of a piece that could be the
    start of a tag cut between two pieces."""

    def __init__(self, tags: Sequence[tuple[str, str]] = THINKING_TAGS) -> None:
        self.tags = tuple(tags)
        self.closing: str | None = None  # inside thinking: the tag that ends it
        self.held = ""

    def feed(self, piece: str) -> list[tuple[str, str]]:
        text, out = self.held + piece, []
        self.held = ""
        while text:
            if self.closing is None:
                found = [
                    (text.find(opening), opening, closing)
                    for opening, closing in self.tags
                    if opening in text
                ]
                if found:
                    at, opening, closing = min(found)
                    if at:
                        out.append(("text", text[:at]))
                    text, self.closing = text[at + len(opening) :], closing
                    continue
                kept, self.held = self._hold(text, [o for o, _ in self.tags])
                if kept:
                    out.append(("text", kept))
                break
            at = text.find(self.closing)
            if at >= 0:
                if at:
                    out.append(("thinking", text[:at]))
                text, self.closing = text[at + len(self.closing) :], None
                continue
            kept, self.held = self._hold(text, [self.closing])
            if kept:
                out.append(("thinking", kept))
            break
        return out

    def flush(self) -> list[tuple[str, str]]:
        held, self.held = self.held, ""
        kind = "thinking" if self.closing else "text"
        return [(kind, held)] if held else []

    @staticmethod
    def _hold(text: str, tags: list[str]) -> tuple[str, str]:
        """Text to pass on now, and an ending that may be a tag's start."""
        for size in range(min(len(text), max(len(t) for t in tags) - 1), 0, -1):
            if any(tag.startswith(text[-size:]) for tag in tags):
                return text[:-size], text[-size:]
        return text, ""


class ChatClient(PerProcess):
    """Streaming chat completions from one endpoint and model.

    * auth_header: "Authorization" sends `Bearer <key>` (the OpenAI
      convention); any other name, e.g. "x-api-key", sends the key as is.
    * headers: extra headers for every request, e.g. a User-Agent a gateway
      requires.
    * timeout: (connect, read) seconds; read is the longest silence allowed
      between pieces of a stream, so a stalled stream fails instead of hanging.
    * retries: how many times to retry a request the server refused as
      overloaded or unavailable, with growing waits. Only before a stream
      starts: retrying mid-stream would duplicate text.
    * include_usage: ask for token counts at the end of each stream
      (stream_options); off by default, as some servers reject it.
    """

    # This process's own: a session per thread, and the ServiceClient
    # sending through them.
    _per_process = ("_local", "_service")

    def __init__(
        self,
        host: str,
        model: str,
        *,
        api_key: str | None = None,
        auth_header: str = "Authorization",
        headers: Mapping[str, str] | None = None,
        timeout: tuple[float, float] = (10.0, 120.0),
        retries: int = 2,
        include_usage: bool = False,
        accepts: Sequence[str] | None = None,
        cache: Any = None,
    ) -> None:
        self.url = f"{host.rstrip('/')}/v1/chat/completions"
        self.model = model
        self.timeout = timeout
        self.retries = retries
        self.include_usage = include_usage
        # Media types the endpoint takes ("image/*" for a family): parts
        # outside them raise before sending. None: nothing is checked.
        self.accepts = tuple(accepts) if accepts is not None else None
        # A ResponseCache: a finished completion is kept, and the same request
        # (model, messages, options) is answered from it, replayed as events.
        self.cache = cache
        self._headers = {"Content-Type": "application/json", **(headers or {})}
        if api_key:
            self._headers[auth_header] = (
                f"Bearer {api_key}" if auth_header == "Authorization" else api_key
            )
        else:
            logger.warning("ChatClient for %s has no API key", self.url)
        self._start_process()

    def __repr__(self) -> str:  # never shows the key
        return f"ChatClient({self.url!r}, model={self.model!r})"

    def _start_process(self) -> None:
        self._local = threading.local()  # one session per thread (see _session)
        # The shared machinery, sending through this client's own sessions.
        self._service = ServiceClient(label=f"{self.url} ({self.model})")
        self._service._session = lambda: self._session()

    def _session(self) -> Any:
        """This thread's session. Connection pools are thread-safe, but a
        requests Session isn't guaranteed to be, so each thread keeps its own
        and reuses its connections across requests."""
        session = getattr(self._local, "session", None)
        if session is None:
            session = self._local.session = requests.Session()
        return session

    def stream(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        max_tokens: int = 3000,
        temperature: float = 0,
        seed: int | None = 42,
        tools: Sequence[Mapping[str, Any]] | None = None,
        tool_choice: Any = None,
        purpose: str = "chat",
        **extra: Any,
    ) -> Iterator[tuple[str, Any]]:
        """The completion as events: ("text", piece) for each piece of text,
        ("tool_call", ToolCall) for each tool the model asks to call (once
        its fragments are assembled, in order), then ("done",
        {"finish_reason": ..., "usage": ...}). Raises ServiceError for HTTP
        errors and for errors inside the stream.

        tools: function definitions, OpenAI-style ({"type": "function",
        "function": {"name", "description", "parameters"}}); tool_choice:
        "auto", "none", "required", or a specific function. Nothing is run:
        tool calls are returned for the caller to handle.
        Messages' content may be parts (remmi.parts: text, images, files);
        with accepts=, parts the endpoint doesn't take raise PartError before
        sending. The done event's "parts" describes what was sent: each
        part's kind, media type, size, and digest (message_parts).
        `extra` goes into the request as is (e.g. top_p, stop).
        """
        parts = message_parts(messages)
        if self.accepts is not None:
            check_accepted(parts, self.accepts)
        if any(part["kind"] != "text" for part in parts):
            # Kinds and sizes only, never content.
            logger.debug(
                "%s: sending parts %s",
                self.url,
                [(part["kind"], part["media_type"], part["size"]) for part in parts],
            )
        body: dict[str, Any] = {
            "model": self.model,
            "messages": list(messages),
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": True,
            **extra,
        }
        if tools:
            body["tools"] = list(tools)
        if tool_choice is not None:
            body["tool_choice"] = tool_choice
        if seed is not None:
            body["seed"] = seed
        if self.include_usage:
            body["stream_options"] = {"include_usage": True}
        if self.cache is None:
            yield from self._live(body, parts)
            return
        # The request as it shapes the reply (how it's streamed doesn't).
        asked = {k: v for k, v in body.items() if k not in ("stream", "stream_options")}
        key = self.cache.key("POST", self.url, json=asked)
        stored = self.cache.get(key)
        if stored is not None:
            yield from _replayed(stored, parts)
            return
        events: list[tuple[str, Any]] = []
        for kind, value in self._live(body, parts):
            events.append((kind, value))
            yield kind, value
        # Reached only when the stream finished: one stopped early (StopStream,
        # or a caller closing it) or failing is never stored.
        self.cache.put(
            key,
            _recorded(events),
            model=self.model,
            endpoint=self.url,
            purpose=purpose,  # what it was for: recorded, never sent
        )

    def _live(
        self,
        body: dict[str, Any],
        parts: list[dict[str, Any]],
    ) -> Iterator[tuple[str, Any]]:
        """The completion as it arrives from the server (see stream)."""
        response = self._post(body)
        finish_reason, usage = None, None
        calls: dict[int, dict[str, Any]] = {}  # tool calls, assembled by index
        splitter = ThinkingSplitter()
        try:
            lines = _lines(response, self.url)
            for raw in lines:
                if not raw:
                    continue
                try:
                    event = parse_stream_line(raw)
                except ValueError:
                    logger.warning("skipped a malformed stream line from %s", self.url)
                    continue
                if event == "[DONE]":
                    break
                if not isinstance(event, dict):
                    continue
                if "error" in event:
                    raise ServiceError(f"{self.url}: {_error_message(event)}")
                usage = event.get("usage") or usage
                for choice in event.get("choices") or []:
                    delta = choice.get("delta") or {}
                    for field_name in THINKING_FIELDS:  # a server's reasoning
                        thought = delta.get(field_name)
                        if isinstance(thought, str) and thought:
                            yield "thinking", thought
                    piece = delta.get("content")
                    if piece:  # inline thinking split out of the text
                        yield from splitter.feed(piece)
                    for fragment in delta.get("tool_calls") or []:
                        _assemble(calls, fragment)
                    finish_reason = choice.get("finish_reason") or finish_reason
        finally:
            response.close()
        yield from splitter.flush()
        # Each call once whole: fragments of several calls may interleave,
        # so they're complete only when the stream is.
        for index in sorted(calls):
            yield "tool_call", tool_call(calls[index], index)
        yield "done", {
            "finish_reason": finish_reason,
            "usage": usage,
            "parts": parts,
        }

    def complete(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        max_tokens: int = 3000,
        temperature: float = 0,
        seed: int | None = 42,
        tools: Sequence[Mapping[str, Any]] | None = None,
        tool_choice: Any = None,
        on_text: Callable[[str], Any] | None = None,
        every: float = 0.25,
        on_event: Callable[[str, Any], Any] | None = None,
        purpose: str = "chat",
        **extra: Any,
    ) -> ChatResult:
        """Stream a completion and return it whole.

        on_text(text_so_far) reports progress, at most every `every` seconds
        and once more at the end (e.g. a Dash background callback's
        set_progress), rather than on every token. A truncated result (it hit
        max_tokens) is logged as a warning; check result.truncated. With
        tools, the model's tool calls are in result.tool_calls (see stream).
        on_event(kind, value) sees every event as it arrives ("text",
        "thinking", "tool_call"), unthrottled; thinking is collected in
        result.thinking, never in the text. on_event may raise StopStream to
        end the completion there (say, when the model starts repeating): the
        stream is closed at once, and the result holds what arrived, with
        finish_reason "stopped".
        """
        started = time.monotonic()
        pieces: list[str] = []
        thoughts: list[str] = []
        # None until the first report: the first piece shows immediately.
        # (Not 0.0: monotonic time counts from an arbitrary point, often the
        # machine's boot, so "now - 0" would depend on how long it's been up.)
        last_report: float | None = None
        finish: Mapping[str, Any] = {}
        calls: list[ToolCall] = []
        events = self.stream(
            messages,
            max_tokens=max_tokens,
            temperature=temperature,
            seed=seed,
            tools=tools,
            tool_choice=tool_choice,
            purpose=purpose,
            **extra,
        )
        stopped = False
        try:
            for kind, value in events:
                if kind == "tool_call":
                    calls.append(value)
                elif kind == "thinking":
                    thoughts.append(value)
                elif kind == "text":
                    pieces.append(value)
                    now = time.monotonic()
                    due = last_report is None or now - last_report >= every
                    if on_text is not None and due:
                        on_text("".join(pieces))
                        last_report = now
                else:
                    finish = value
                if on_event is not None and kind != "done":
                    on_event(kind, value)  # after it's kept: it stays if stopped
        except StopStream:  # the caller ended it: close the stream now
            stopped = True
            events.close()
        text = "".join(pieces)
        if on_text is not None:
            on_text(text)
        result = ChatResult(
            text=text,
            finish_reason="stopped" if stopped else finish.get("finish_reason"),
            usage=finish.get("usage"),
            model=self.model,
            options={
                "max_tokens": max_tokens,
                "temperature": temperature,
                "seed": seed,
                # The tools' names: the definitions themselves can be long.
                **({"tools": [_tool_name(tool) for tool in tools]} if tools else {}),
                **({"tool_choice": tool_choice} if tool_choice is not None else {}),
                **extra,
            },
            seconds=time.monotonic() - started,
            finished_at=datetime.now(UTC).isoformat(timespec="seconds"),
            tool_calls=tuple(calls),
            parts=tuple(finish.get("parts") or ()),
            thinking="".join(thoughts),
        )
        if result.truncated:
            logger.warning(
                "completion from %s stopped at max_tokens=%s: the text is incomplete",
                self.model,
                max_tokens,
            )
        return result

    def complete_many(
        self,
        conversations: Sequence[Sequence[Mapping[str, Any]]],
        *,
        concurrency: int = 4,
        on_progress: Callable[[int, int], Any] | None = None,
        **options: Any,
    ) -> list[ChatResult]:
        """Complete many conversations, `concurrency` at a time, in order.

        A failed item doesn't stop the rest: its result has `error` set and
        empty text. on_progress(done, total) is called as items finish.
        `options` are complete()'s (max_tokens, temperature, seed, purpose,
        ...).
        """
        total = len(conversations)
        done = 0
        lock = threading.Lock()

        def run(messages: Sequence[Mapping[str, Any]]) -> ChatResult:
            nonlocal done
            try:
                result = self.complete(messages, **options)
            except ServiceError as error:
                result = ChatResult(text="", model=self.model, error=str(error))
            with lock:
                done += 1
                finished = done
            if on_progress is not None:
                on_progress(finished, total)
            return result

        with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
            return list(pool.map(run, conversations))

    def _post(self, body: Mapping[str, Any]) -> Any:
        """POST and return the streaming response (remmi's ServiceClient:
        refusals and lost connections retried before the stream starts, as
        retrying mid-stream would duplicate text). Raises ServiceError."""
        self._service.retries, self._service.timeout = self.retries, self.timeout
        return self._service.request(
            "POST",
            self.url,
            json=body,
            headers=self._headers,
            stream=True,
            expect="response",
        )


def _recorded(events: list[tuple[str, Any]]) -> dict[str, Any]:
    """A finished stream's events, compactly, for the cache: its text and
    thinking whole, its tool calls as received, and its closing details."""
    done = next((value for kind, value in events if kind == "done"), {})
    return {
        "text": "".join(value for kind, value in events if kind == "text"),
        "thinking": "".join(value for kind, value in events if kind == "thinking"),
        "tool_calls": [
            {"raw": dict(value.raw), "index": value.index}
            for kind, value in events
            if kind == "tool_call"
        ],
        "done": {key: value for key, value in done.items() if key != "parts"},
    }


def _replayed(
    stored: Mapping[str, Any],
    parts: list[dict[str, Any]],
) -> Iterator[tuple[str, Any]]:
    """A cached completion as a stream's events: thinking, text, tool calls,
    then the closing details, marked cached."""
    if stored.get("thinking"):
        yield "thinking", stored["thinking"]
    if stored.get("text"):
        yield "text", stored["text"]
    for call in stored.get("tool_calls", []):
        yield "tool_call", tool_call(call["raw"], call["index"])
    yield "done", {**stored.get("done", {}), "parts": parts, "cached": True}


def _assemble(calls: dict[int, dict[str, Any]], fragment: Mapping[str, Any]) -> None:
    """Add one streamed fragment to its call (by index): the first carries
    the id and name, later ones slices of the arguments' JSON text."""
    index = int(fragment.get("index", len(calls)))
    call = calls.setdefault(
        index,
        {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
    )
    if fragment.get("id"):
        call["id"] = fragment["id"]
    if fragment.get("type"):
        call["type"] = fragment["type"]
    function = fragment.get("function") or {}
    name = function.get("name")
    if name and name != call["function"]["name"]:
        # Whole in the first fragment usually; some servers send it in pieces.
        call["function"]["name"] += name
    call["function"]["arguments"] += function.get("arguments") or ""


def tool_call(raw: Mapping[str, Any], index: int = 0) -> ToolCall:
    """A tool call in the provider's format as a ToolCall: its arguments
    parsed, or None with the reason when they aren't a JSON object."""
    function = raw.get("function") or {}
    text = function.get("arguments") or ""
    arguments: Mapping[str, Any] | None
    problem = None
    try:
        parsed = json.loads(text) if text.strip() else {}  # none: no arguments
    except ValueError as error:
        arguments, problem = None, f"the arguments aren't valid JSON: {error}"
    else:
        if isinstance(parsed, dict):
            arguments = parsed
        else:
            arguments, problem = None, "the arguments aren't a JSON object"
    call_id = raw.get("id") or f"call_{index}"  # needed to answer it
    whole = {**raw, "id": call_id}
    return ToolCall(
        id=call_id,
        name=str(function.get("name") or ""),
        arguments=arguments,
        arguments_text=text,
        index=index,
        raw=whole,
        error=problem,
    )


def _tool_name(tool: Mapping[str, Any]) -> str:
    return str((tool.get("function") or {}).get("name") or tool.get("name") or "?")


def _lines(response: Any, url: str) -> Iterator[str]:
    """A stream's lines; a connection lost partway raises ServiceError, like
    every other failure, so batch runs record it per item and carry on."""
    try:
        yield from response.iter_lines(decode_unicode=True)
    except requests.RequestException as error:
        reason = type(error).__name__
        raise ServiceError(f"{url}: stream interrupted ({reason})") from error


# A stream event's error message, read as ServiceClient reads error bodies.
_error_message = error_message
