"""The MCP client against a stand-in server: the 2026-07-28 request
envelope and headers, tools, Multi Round-Trip Requests, and tasks."""

import json

import pytest

requests = pytest.importorskip("requests")

from remmi import mcp
from remmi.client import ServiceError
from remmi.mcp import InputRequired, McpClient, McpError, Task, ToolResult


class FakeResponse:
    def __init__(self, status=200, body=None, events=None):
        self.status_code = status
        self._body = body
        self._events = events
        kind = "text/event-stream" if events is not None else "application/json"
        self.headers = {"Content-Type": kind}
        self.text = json.dumps(body) if body is not None else ""

    def json(self):
        if self._body is None:
            raise ValueError("not JSON")
        return self._body

    def iter_lines(self, decode_unicode=True):
        for message in self._events:
            yield f"data: {json.dumps(message)}"
            yield ""

    def close(self):
        pass


class FakeServer:
    """Answers each POST with the next scripted reply: a function of the
    request's body (so replies can echo its id), or a response as is."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    def post(self, url, timeout, json=None, headers=None, stream=False):
        self.requests.append({"url": url, "body": json, "headers": headers})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply(json) if callable(reply) else reply


def result(value):
    """A reply answering the request's id with this result."""
    return lambda body: FakeResponse(
        body={"jsonrpc": "2.0", "id": body["id"], "result": value},
    )


def client_with(*replies, **options):
    server = FakeServer(*replies)
    client = McpClient("https://tools.example/mcp", **options)
    client._service._session = lambda: server
    return client, server


WEATHER = {
    "name": "get_weather",
    "description": "The weather in a city.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "city": {"type": "string"},
            "region": {"type": "string", "x-mcp-header": "Region"},
        },
    },
}


def test_every_request_carries_the_stateless_envelope():
    client, server = client_with(result({"tools": [WEATHER]}))
    client.list_tools()
    sent = server.requests[0]
    assert sent["headers"]["MCP-Protocol-Version"] == "2026-07-28"
    assert sent["headers"]["Mcp-Method"] == "tools/list"
    assert "Mcp-Name" not in sent["headers"]
    meta = sent["body"]["params"]["_meta"]
    assert meta["io.modelcontextprotocol/protocolVersion"] == "2026-07-28"
    assert meta["io.modelcontextprotocol/clientInfo"]["name"] == "remmi"
    capabilities = meta["io.modelcontextprotocol/clientCapabilities"]
    assert capabilities == {"extensions": {"io.modelcontextprotocol/tasks": {}}}
    quiet, server = client_with(result({"tools": []}), tasks=False)
    quiet.list_tools()
    meta = server.requests[0]["body"]["params"]["_meta"]
    assert meta["io.modelcontextprotocol/clientCapabilities"] == {}


def test_tools_are_listed_across_pages_and_bad_definitions_left_out():
    broken = {
        "name": "broken",
        "inputSchema": {
            "properties": {"x": {"type": "string", "x-mcp-header": "My Region"}},
        },
    }
    client, server = client_with(
        result({"tools": [WEATHER], "nextCursor": "page-2"}),
        result({"tools": [broken]}),
    )
    tools = client.list_tools()
    assert [tool.name for tool in tools] == ["get_weather"]  # "broken" left out
    assert tools[0].headers == {"Region": ("region",)}
    assert server.requests[1]["body"]["params"]["cursor"] == "page-2"


def test_tool_calls_route_mirror_arguments_and_pass_meta_through():
    client, server = client_with(
        result({"tools": [WEATHER]}),
        result(
            {
                "resultType": "complete",
                "content": [{"type": "text", "text": "Sunny"}],
                "structuredContent": {"sky": "clear"},
                "isError": False,
                "_meta": {"trace": "abc"},
            },
        ),
    )
    client.list_tools()  # learns which arguments to mirror into headers
    answer = client.call_tool(
        "get_weather",
        {"city": "Paris", "region": "eu-west1"},
        meta={"my-app/step": 7},
    )
    sent = server.requests[1]
    assert sent["headers"]["Mcp-Method"] == "tools/call"
    assert sent["headers"]["Mcp-Name"] == "get_weather"
    assert sent["headers"]["Mcp-Param-Region"] == "eu-west1"
    meta = sent["body"]["params"]["_meta"]
    assert meta["my-app/step"] == 7  # the caller's, untouched
    assert "io.modelcontextprotocol/protocolVersion" in meta  # plus the protocol's
    assert isinstance(answer, ToolResult) and answer.text == "Sunny"
    assert answer.structured == {"sky": "clear"} and answer.meta == {"trace": "abc"}
    assert answer.raw["isError"] is False


def test_header_values_are_encoded_as_the_specification_shows():
    encoded = mcp.header_value
    # The specification's own table of cases.
    assert encoded("us-west1") == "us-west1"
    assert encoded("us west 1") == "us west 1"
    assert encoded(" us-west1") == "=?base64?IHVzLXdlc3Qx?="
    assert encoded("us-west1 ") == "=?base64?dXMtd2VzdDEg?="
    assert encoded("日本語") == "=?base64?5pel5pys6Kqe?="
    assert encoded("line1\nline2") == "=?base64?bGluZTEKbGluZTI=?="
    assert encoded("\tindented") == "=?base64?CWluZGVudGVk?="
    assert encoded("=?base64?literal?=") == "=?base64?PT9iYXNlNjQ/bGl0ZXJhbD89?="
    assert encoded(True) == "true" and encoded(42) == "42" and encoded("") == ""


def test_header_annotations_follow_the_rules():
    def schema(*properties):
        return {"properties": dict(properties)}

    zone = {"type": "string", "x-mcp-header": "Zone"}
    nested = schema(("place", {"type": "object", "properties": {"zone": zone}}))
    assert mcp.header_parameters(nested) == {"Zone": ("place", "zone")}
    for bad, reason in [
        (schema(("a", {"type": "string", "x-mcp-header": ""})), "HTTP token"),
        (schema(("a", {"type": "string", "x-mcp-header": "Région"})), "HTTP token"),
        (schema(("a", {"type": "number", "x-mcp-header": "A"})), "only string"),
        (
            schema(
                ("a", {"type": "string", "x-mcp-header": "Region"}),
                ("b", {"type": "string", "x-mcp-header": "REGION"}),
            ),
            "repeated",
        ),
    ]:
        with pytest.raises(ValueError, match=reason):
            mcp.header_parameters(bad)


def test_calls_needing_input_are_retried_with_the_answers():
    asked = {
        "resultType": "input_required",
        "inputRequests": {"login": {"method": "elicitation/create", "params": {}}},
        "requestState": "opaque-state",
    }
    done = {"resultType": "complete", "content": [], "isError": False}
    client, server = client_with(result(asked), result(done))
    first = client.call_tool("update_item", {"id": 4522})
    assert isinstance(first, InputRequired)
    assert first.request_state == "opaque-state" and "login" in first.input_requests
    final = client.call_tool(
        "update_item",
        {"id": 4522},
        input_responses={"login": {"action": "accept", "content": {"name": "octocat"}}},
        request_state=first.request_state,
    )
    retried = server.requests[1]["body"]
    assert retried["params"]["requestState"] == "opaque-state"  # echoed exactly
    assert retried["params"]["inputResponses"]["login"]["action"] == "accept"
    assert retried["id"] != server.requests[0]["body"]["id"]  # a new request
    assert isinstance(final, ToolResult)


def task_state(status, **extra):
    return {
        "resultType": "complete",
        "taskId": "task-1",
        "status": status,
        "createdAt": "2026-11-03T10:00:00Z",
        "lastUpdatedAt": "2026-11-03T10:00:05Z",
        "ttlMs": 60000,
        "pollIntervalMs": 2000,
        **extra,
    }


def test_tasks_are_polled_at_the_servers_pace_until_done():
    import time

    created = {**task_state("working"), "resultType": "task"}
    finished = task_state(
        "completed",
        result={
            "content": [{"type": "text", "text": "Hello, Luca!"}],
            "isError": False,
        },
    )
    client, server = client_with(
        result(created),
        result(task_state("working")),
        result(finished),
    )
    task = client.call_tool("hello_world")
    assert isinstance(task, Task) and task.status == "working"
    slept, statuses = [], []
    original = time.sleep
    time.sleep = slept.append
    try:
        done = client.wait(task, on_status=lambda each: statuses.append(each.status))
    finally:
        time.sleep = original
    assert done.status == "completed" and done.result.text == "Hello, Luca!"
    assert slept == [2.0, 2.0]  # the server's pollIntervalMs
    assert statuses == ["working", "completed"]  # each change, once
    poll = server.requests[1]
    assert poll["headers"]["Mcp-Method"] == "tasks/get"
    assert poll["headers"]["Mcp-Name"] == "task-1"  # routed to the task's server


def test_tasks_needing_input_get_answers_once():
    import time

    needs = task_state(
        "input_required",
        inputRequests={"name": {"method": "elicitation/create", "params": {}}},
    )
    client, server = client_with(
        result(needs),  # the first poll: input needed
        result({"resultType": "complete"}),  # tasks/update's acknowledgement
        result(needs),  # polled again before the server caught up: same request
        result(task_state("completed", result={"content": [], "isError": False})),
    )
    asked = []

    def answer(task):
        asked.append(sorted(task.input_requests))
        return {"name": {"action": "accept", "content": {"input": "Luca"}}}

    start = Task("task-1", "working", None, None, None, None, 0, {}, None, None, {})
    original = time.sleep
    time.sleep = lambda seconds: None
    try:
        done = client.wait(start, on_input=answer, poll_interval=0)
    finally:
        time.sleep = original
    assert done.status == "completed"
    updates = [
        sent
        for sent in server.requests
        if sent["headers"]["Mcp-Method"] == "tasks/update"
    ]
    assert len(updates) == 1 and asked == [["name"]]  # answered once, not twice
    assert updates[0]["body"]["params"]["inputResponses"]["name"]["content"] == {
        "input": "Luca",
    }
    # Without on_input, a task needing input comes back as it is.
    client, _ = client_with(result(needs))
    waiting = client.wait(start, poll_interval=0)
    assert waiting.status == "input_required"


def test_tasks_can_be_cancelled_and_failures_carry_the_error():
    failed = {
        **task_state("failed", error={"code": -32603, "message": "rate limited"}),
        "resultType": "task",
    }
    client, server = client_with(result({"resultType": "complete"}), result(failed))
    client.cancel_task("task-1")
    assert server.requests[0]["headers"]["Mcp-Name"] == "task-1"
    outcome = client.call_tool("busy")
    assert outcome.status == "failed" and outcome.error["message"] == "rate limited"


def test_protocol_errors_raise_with_their_code_and_data():
    unsupported = lambda body: FakeResponse(  # noqa: E731
        status=400,
        body={
            "jsonrpc": "2.0",
            "id": body["id"],
            "error": {
                "code": -32022,
                "message": "Unsupported protocol version",
                "data": {"supported": ["2025-11-25"]},
            },
        },
    )
    client, _ = client_with(unsupported)
    with pytest.raises(McpError, match="Unsupported protocol version") as raised:
        client.list_tools()
    assert raised.value.code == -32022 and raised.value.status == 400
    assert raised.value.data == {"supported": ["2025-11-25"]}
    client, _ = client_with(result({"resultType": "mystery"}))
    with pytest.raises(McpError, match="unrecognized resultType"):
        client.call_tool("anything")


def test_tool_calls_are_never_retried_but_reads_are():
    import time

    busy = FakeResponse(status=503, body={"error": "busy"})
    client, server = client_with(busy, result({"content": []}))
    with pytest.raises(ServiceError, match="503"):
        client.call_tool("send_email", {"to": "ops@example.org"})
    assert len(server.requests) == 1  # sent once: a retry could send it twice
    client, server = client_with(busy, result({"tools": []}))
    original = time.sleep
    time.sleep = lambda seconds: None
    try:
        client.list_tools()  # a read: retried
    finally:
        time.sleep = original
    assert len(server.requests) == 2


def test_streamed_responses_deliver_notifications_then_the_reply():
    heard = []
    stream = lambda body: FakeResponse(  # noqa: E731
        events=[
            {
                "jsonrpc": "2.0",
                "method": "notifications/progress",
                "params": {"progress": 1},
            },
            {
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {"content": [], "isError": False},
            },
        ],
    )
    client, _ = client_with(stream, on_notification=heard.append)
    assert isinstance(client.call_tool("slow"), ToolResult)
    assert heard[0]["method"] == "notifications/progress"
    broken = lambda body: FakeResponse(events=[])  # noqa: E731
    client, _ = client_with(broken)
    with pytest.raises(McpError, match="ended without a reply"):
        client.call_tool("slow")
