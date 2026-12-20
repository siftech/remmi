"""An MCP client: tools on Model Context Protocol servers, over HTTP.

    from remmi.mcp import McpClient

    server = McpClient("https://tools.example/mcp", api_key=key)
    tools = server.list_tools()
    outcome = server.call_tool("get_weather", {"city": "Paris"})
    if isinstance(outcome, Task):          # the server chose to run it as a task
        outcome = server.wait(outcome).result

Speaks the 2026-07-28 specification over Streamable HTTP: stateless (no
handshake or sessions; every request carries the protocol version, client
identity, and client capabilities in its _meta, and the version in the
MCP-Protocol-Version header), with the standard routing headers (Mcp-Method,
Mcp-Name, and Mcp-Param-* for arguments a tool's schema marks with
x-mcp-header), Multi Round-Trip Requests (a call answered with
resultType "input_required"), and the io.modelcontextprotocol/tasks extension
(a call answered with a task, polled with tasks/get, answered with
tasks/update, cancelled with tasks/cancel).

Tool calls are never retried automatically: a tool may have side effects, and
a retry after a lost connection could repeat them. Reads (listing tools,
polling tasks, discovery) are retried as usual. Every result keeps the
server's raw JSON, and _meta passes through untouched both ways, for
provenance.
"""

from __future__ import annotations

import base64
import itertools
import json
import logging
import re
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from . import __version__
from .client import ServiceClient, ServiceError
from .processes import PerProcess

logger = logging.getLogger("remmi")

PROTOCOL_VERSION = "2026-07-28"
TASKS_EXTENSION = "io.modelcontextprotocol/tasks"
META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
META_CLIENT_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
TERMINAL = frozenset({"completed", "failed", "cancelled"})
# x-mcp-header names: HTTP field-name tokens (RFC 9110).
_TOKEN = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")


class McpError(ServiceError):
    """A JSON-RPC error from an MCP server: its code, message, and data
    (e.g. the versions a server supports, for an unsupported version)."""

    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        data: Any = None,
        status: int | None = None,
    ) -> None:
        super().__init__(message, status=status)
        self.code = code
        self.data = data


@dataclass(frozen=True)
class Tool:
    """A server's tool: its name, description, input schema, and raw
    definition. headers: the arguments mirrored into Mcp-Param-* headers
    ({header name: path to the argument}), from x-mcp-header."""

    name: str
    description: str | None
    input_schema: Mapping[str, Any]
    raw: Mapping[str, Any]
    headers: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolResult:
    """A tool's answer: its content blocks, structured content, and whether
    the tool reports an error (is_error: an answer for the model to see, not
    a protocol failure), with the result's _meta and raw JSON."""

    content: list[Any]
    structured: Any
    is_error: bool
    meta: Mapping[str, Any]
    raw: Mapping[str, Any]

    @property
    def text(self) -> str:
        """The text blocks' text, joined: a convenience for text tools."""
        return "\n".join(
            block.get("text", "")
            for block in self.content
            if isinstance(block, Mapping) and block.get("type") == "text"
        )


@dataclass(frozen=True)
class InputRequired:
    """A call the server can't complete without input (Multi Round-Trip
    Requests): answer input_requests (keyed; elicitation or sampling
    requests), then call the tool again with the same name and arguments,
    passing input_responses and this request_state, exactly as given."""

    input_requests: Mapping[str, Any]
    request_state: str | None
    raw: Mapping[str, Any]


@dataclass(frozen=True)
class Task:
    """A call the server runs as a task (the tasks extension): its id and
    status (working, input_required, completed, failed, cancelled), with the
    final result (completed), the JSON-RPC error (failed), or the requests
    awaiting answers (input_required, answered with update_task)."""

    task_id: str
    status: str
    status_message: str | None
    created_at: str | None
    last_updated_at: str | None
    ttl_ms: int | None
    poll_interval_ms: int | None
    input_requests: Mapping[str, Any]
    result: ToolResult | None
    error: Mapping[str, Any] | None
    raw: Mapping[str, Any]

    @property
    def terminal(self) -> bool:
        """Whether the task is done: completed, failed, or cancelled."""
        return self.status in TERMINAL


Outcome = ToolResult | InputRequired | Task


class McpClient(PerProcess):
    """Requests to one MCP server, over Streamable HTTP.

    url: the server's MCP endpoint. client_name, client_version: how the
    client identifies itself (clientInfo). protocol_version: the version
    spoken. tasks: declare the tasks extension, so the server may answer
    calls with tasks. api_key, auth_header, headers, user_agent, timeout,
    retries, label: as for remmi's ServiceClient (retries apply to reads
    only; tool calls are never retried). on_notification: called with each
    notification a response stream carries (progress, log messages).
    """

    def __init__(
        self,
        url: str,
        *,
        client_name: str = "remmi",
        client_version: str = __version__,
        protocol_version: str = PROTOCOL_VERSION,
        tasks: bool = True,
        api_key: str | None = None,
        auth_header: str = "Authorization",
        headers: Mapping[str, str] | None = None,
        user_agent: str | None = None,
        timeout: tuple[float, float] = (10.0, 300.0),
        retries: int = 2,
        label: str | None = None,
        on_notification: Callable[[Mapping[str, Any]], Any] | None = None,
    ) -> None:
        self.url = url
        self.protocol_version = protocol_version
        self.client_info = {"name": client_name, "version": client_version}
        self.tasks = tasks
        self.retries = retries
        self.on_notification = on_notification
        self._service = ServiceClient(
            api_key=api_key,
            auth_header=auth_header,
            headers=headers,
            user_agent=user_agent,
            timeout=timeout,
            retries=retries,
            label=label or f"{url} (MCP)",
        )
        self._tools: dict[str, Tool] = {}  # by name, for Mcp-Param-* headers
        self._start_process()

    # This process's own: its lock, and its request ids (another process
    # numbers its own requests).
    _per_process = ("_lock", "_ids")

    def _start_process(self) -> None:
        self._ids = itertools.count(1)
        self._lock = threading.Lock()

    def __repr__(self) -> str:  # never shows a key
        return f"McpClient({self.url!r})"

    # ------------------------------------------------------------ methods

    def discover(self) -> Mapping[str, Any]:
        """The server's discovery result (server/discover): its supported
        versions, capabilities, instructions, and serverInfo, as sent."""
        return self._call("server/discover", {}, read=True)

    def list_tools(self) -> list[Tool]:
        """Every tool the server offers (following pagination). Tools whose
        x-mcp-header annotations break the specification's rules are left
        out, with a warning, as the specification requires."""
        tools: list[Tool] = []
        cursor: str | None = None
        while True:
            params = {"cursor": cursor} if cursor else {}
            page = self._call("tools/list", params, read=True)
            for definition in page.get("tools", []):
                tool = _tool(definition)
                if tool is not None:
                    tools.append(tool)
            cursor = page.get("nextCursor")
            if not cursor:
                break
        with self._lock:
            self._tools = {tool.name: tool for tool in tools}
        return tools

    def call_tool(
        self,
        name: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        meta: Mapping[str, Any] | None = None,
        input_responses: Mapping[str, Any] | None = None,
        request_state: str | None = None,
    ) -> Outcome:
        """Call a tool: a ToolResult, an InputRequired (answer it, then call
        again with input_responses and its request_state), or, when the
        server runs the call as a task, a Task (see wait).

        meta: the request's _meta, passed through (the protocol's own keys
        are added). Never retried: a tool may have side effects.
        """
        params: dict[str, Any] = {"name": name, "arguments": dict(arguments or {})}
        if input_responses is not None:
            params["inputResponses"] = dict(input_responses)
        if request_state is not None:
            params["requestState"] = request_state
        with self._lock:
            tool = self._tools.get(name)
        extra = parameter_headers(tool, params["arguments"]) if tool else {}
        result = self._call(
            "tools/call",
            params,
            meta=meta,
            routing_name=name,
            extra_headers=extra,
            read=False,
        )
        return outcome(result)

    def get_task(self, task_id: str) -> Task:
        """A task's current state (tasks/get)."""
        result = self._call(
            "tasks/get",
            {"taskId": task_id},
            routing_name=task_id,
            read=True,
        )
        return _task(result)

    def update_task(self, task_id: str, input_responses: Mapping[str, Any]) -> None:
        """Answer a task's input requests (tasks/update), by their keys."""
        self._call(
            "tasks/update",
            {"taskId": task_id, "inputResponses": dict(input_responses)},
            routing_name=task_id,
            read=False,
        )

    def cancel_task(self, task_id: str) -> None:
        """Ask the server to cancel a task (tasks/cancel). Cooperative: the
        server acknowledges, and may or may not stop the work."""
        self._call(
            "tasks/cancel",
            {"taskId": task_id},
            routing_name=task_id,
            read=False,
        )

    def wait(
        self,
        task: Task,
        *,
        timeout: float | None = None,
        on_status: Callable[[Task], Any] | None = None,
        on_input: Callable[[Task], Mapping[str, Any] | None] | None = None,
        poll_interval: float = 1.0,
    ) -> Task:
        """Poll a task until it's done (completed, failed, or cancelled), at
        the interval the server suggests (else poll_interval seconds).

        on_status(task) is told of each change of status. on_input(task) is
        asked for answers when the task needs input (its input_requests);
        answers it returns are sent with tasks/update, each request once.
        Without on_input, a task needing input is returned as it is.
        Raises TimeoutError after `timeout` seconds without finishing.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        answered: set[str] = set()  # input request keys, each answered once
        current = task
        last_status = None
        while True:
            if current.status != last_status:
                last_status = current.status
                if on_status is not None:
                    on_status(current)
            if current.terminal:
                return current
            if current.status == "input_required":
                waiting = {
                    key: request
                    for key, request in current.input_requests.items()
                    if key not in answered
                }
                if on_input is None:
                    return current
                if waiting:
                    answers = on_input(current) or {}
                    fresh = {
                        key: value for key, value in answers.items() if key in waiting
                    }
                    if fresh:
                        self.update_task(current.task_id, fresh)
                        answered.update(fresh)
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError(f"task {current.task_id} still {current.status}")
            interval = (
                current.poll_interval_ms / 1000
                if current.poll_interval_ms
                else poll_interval
            )
            _sleep(interval)
            current = self.get_task(current.task_id)

    # ---------------------------------------------------------- internals

    def _call(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        meta: Mapping[str, Any] | None = None,
        routing_name: str | None = None,
        extra_headers: Mapping[str, str] | None = None,
        read: bool,
    ) -> Mapping[str, Any]:
        """One JSON-RPC request: the result, or McpError for an error."""
        request_id = next(self._ids)
        body = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": {**params, "_meta": self._meta(meta)},
        }
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": self.protocol_version,
            "Mcp-Method": method,
            **({"Mcp-Name": routing_name} if routing_name is not None else {}),
            **dict(extra_headers or {}),
        }
        # Reads are retried as usual; writes (tool calls, task updates and
        # cancellations) never, since repeating them could repeat effects.
        response = self._service.request(
            "POST",
            self.url,
            json=body,
            headers=headers,
            stream=True,
            expect="response",
            accept_statuses=(400,),
            retries=self.retries if read else 0,
        )
        message = self._response(response, request_id)
        if "error" in message:
            error = message["error"] or {}
            raise McpError(
                f"{self._service.label}: {method}: {error.get('message', 'error')}"
                f" (code {error.get('code')})",
                code=error.get("code"),
                data=error.get("data"),
                status=getattr(response, "status_code", None),
            )
        if getattr(response, "status_code", 200) >= 400:
            raise McpError(
                f"{self._service.label}: {method}: HTTP {response.status_code}",
                status=response.status_code,
            )
        return message.get("result", {})

    def _meta(self, given: Mapping[str, Any] | None) -> dict[str, Any]:
        """A request's _meta: the caller's, plus the protocol's own keys."""
        capabilities: dict[str, Any] = {}
        if self.tasks:
            capabilities["extensions"] = {TASKS_EXTENSION: {}}
        return {
            **dict(given or {}),
            META_VERSION: self.protocol_version,
            META_CLIENT_INFO: self.client_info,
            META_CLIENT_CAPABILITIES: capabilities,
        }

    def _response(self, response: Any, request_id: int) -> Mapping[str, Any]:
        """The JSON-RPC response to request_id, from a JSON body or an SSE
        stream (whose notifications go to on_notification)."""
        kind = (getattr(response, "headers", None) or {}).get("Content-Type", "")
        if "text/event-stream" not in kind:
            try:
                return response.json()
            except ValueError as error:
                raise McpError(
                    f"{self._service.label}: the reply wasn't JSON",
                ) from error
        for message in sse_messages(response.iter_lines(decode_unicode=True)):
            answers = "result" in message or "error" in message
            if message.get("id") == request_id and answers:
                return message
            if "method" in message and "id" not in message and self.on_notification:
                self.on_notification(message)
        # A broken stream loses the request; re-issuing is the caller's call.
        raise McpError(
            f"{self._service.label}: the response stream ended without a reply",
        )


# ------------------------------------------------------- results, testable


def outcome(result: Mapping[str, Any]) -> Outcome:
    """A tools/call result as what it is: a task, a request for input, or
    the tool's answer (resultType "task", "input_required", or "complete")."""
    kind = result.get("resultType", "complete")
    if kind == "task":
        return _task(result)
    if kind == "input_required":
        return InputRequired(
            dict(result.get("inputRequests") or {}),
            result.get("requestState"),
            result,
        )
    if kind != "complete":
        raise McpError(f"an unrecognized resultType: {kind!r}")
    return _tool_result(result)


def _tool_result(result: Mapping[str, Any]) -> ToolResult:
    return ToolResult(
        list(result.get("content") or []),
        result.get("structuredContent"),
        bool(result.get("isError", False)),
        dict(result.get("_meta") or {}),
        result,
    )


def _task(result: Mapping[str, Any]) -> Task:
    final = result.get("result")
    return Task(
        task_id=str(result["taskId"]),
        status=str(result.get("status")),
        status_message=result.get("statusMessage"),
        created_at=result.get("createdAt"),
        last_updated_at=result.get("lastUpdatedAt"),
        ttl_ms=result.get("ttlMs"),
        poll_interval_ms=result.get("pollIntervalMs"),
        input_requests=dict(result.get("inputRequests") or {}),
        result=_tool_result(final) if isinstance(final, Mapping) else None,
        error=result.get("error"),
        raw=result,
    )


def sse_messages(lines: Iterable[str]) -> Iterator[Mapping[str, Any]]:
    """JSON-RPC messages from a server-sent events stream: each event's data
    lines, joined, as JSON (events without data, or not JSON, are skipped)."""
    data: list[str] = []
    for line in itertools.chain(lines, [""]):  # a final blank line ends the last event
        if line == "":
            if data:
                try:
                    yield json.loads("\n".join(data))
                except ValueError:
                    logger.warning("MCP stream: an event that wasn't JSON; skipped")
                data = []
            continue
        if line.startswith(":"):
            continue  # a comment (keep-alive)
        name, _, value = line.partition(":")
        if name == "data":
            data.append(value[1:] if value.startswith(" ") else value)


# ------------------------------------------------- x-mcp-header, testable


def _tool(definition: Mapping[str, Any]) -> Tool | None:
    """A tool definition as a Tool, or None (with a warning) when its
    x-mcp-header annotations break the specification's rules."""
    schema = dict(definition.get("inputSchema") or {})
    try:
        headers = header_parameters(schema)
    except ValueError as problem:
        logger.warning(
            "MCP tool %r left out: %s",
            definition.get("name"),
            problem,
        )
        return None
    return Tool(
        str(definition.get("name")),
        definition.get("description"),
        schema,
        definition,
        headers,
    )


def header_parameters(schema: Mapping[str, Any]) -> dict[str, tuple[str, ...]]:
    """{header name: path to the argument} for every property an input
    schema marks with x-mcp-header (at any depth). Raises ValueError for an
    annotation breaking the rules: empty, not an HTTP token, repeated
    (ignoring case), or on a property that isn't a string, integer, or
    boolean."""
    found: dict[str, tuple[str, ...]] = {}
    seen: set[str] = set()

    def visit(node: Mapping[str, Any], path: tuple[str, ...]) -> None:
        for name, prop in (node.get("properties") or {}).items():
            if not isinstance(prop, Mapping):
                continue
            here = (*path, name)
            if "x-mcp-header" in prop:
                header = prop["x-mcp-header"]
                if not isinstance(header, str) or not _TOKEN.match(header):
                    raise ValueError(f"x-mcp-header {header!r} isn't an HTTP token")
                if header.lower() in seen:
                    raise ValueError(f"x-mcp-header {header!r} is repeated")
                if prop.get("type") not in ("string", "integer", "boolean"):
                    raise ValueError(
                        f"x-mcp-header {header!r} is on a {prop.get('type')!r} "
                        "property (only string, integer, boolean)",
                    )
                seen.add(header.lower())
                found[header] = here
            visit(prop, here)

    visit(schema, ())
    return found


def parameter_headers(tool: Tool, arguments: Mapping[str, Any]) -> dict[str, str]:
    """The Mcp-Param-* headers for a call: each annotated argument present
    (not None), encoded as the specification says."""
    headers: dict[str, str] = {}
    for header, path in tool.headers.items():
        value: Any = arguments
        for step in path:
            value = value.get(step) if isinstance(value, Mapping) else None
        if value is not None:
            headers[f"Mcp-Param-{header}"] = header_value(value)
    return headers


def header_value(value: Any) -> str:
    """A value as an Mcp-Param-* header: as text (booleans lowercase), or
    Base64 in =?base64?...?= when plain text wouldn't survive HTTP (leading
    or trailing whitespace, non-ASCII, control characters) or would look
    like that wrapper itself."""
    if isinstance(value, bool):
        text = "true" if value else "false"
    else:
        text = str(value)
    unsafe = (
        text[:1] in (" ", "\t")
        or text[-1:] in (" ", "\t")
        or any(ord(character) > 0x7E or ord(character) < 0x20 for character in text)
        or (text.startswith("=?base64?") and text.endswith("?="))
    )
    if unsafe:
        encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
        return f"=?base64?{encoded}?="
    return text


def _sleep(seconds: float) -> None:
    time.sleep(seconds)  # looked up when called, so tests can patch time.sleep
