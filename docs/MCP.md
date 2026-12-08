# MCP client (`remmi.mcp`)

A client for tools on Model Context Protocol servers: listing them, calling
them, and following calls that need input or run as tasks. It speaks the
**2026-07-28** specification over **Streamable HTTP**, built on remmi's
`ServiceClient` (sessions per thread, `ServiceError`s with the server's message,
keys never logged).

```python
from remmi.mcp import InputRequired, McpClient, Task, ToolResult

server = McpClient("https://tools.example/mcp", api_key=key, client_name="my-app")
tools = server.list_tools()

outcome = server.call_tool("get_weather", {"city": "Paris"}, meta={"my-app/run": run_id})
if isinstance(outcome, InputRequired):      # the server needs input first
    answers = ask_the_user(outcome.input_requests)
    outcome = server.call_tool(
        "get_weather",
        {"city": "Paris"},
        input_responses=answers,
        request_state=outcome.request_state,  # echoed exactly
    )
if isinstance(outcome, Task):               # the server runs it as a task
    outcome = server.wait(outcome, on_status=record, on_input=ask_the_user).result
print(outcome.text)
```

## What the protocol version means here

2026-07-28 is **stateless**: there's no `initialize` handshake and no session.
Every request carries, in its `params._meta`, the protocol version
(`io.modelcontextprotocol/protocolVersion`), the client's identity
(`io.modelcontextprotocol/clientInfo`), and its capabilities
(`io.modelcontextprotocol/clientCapabilities`), and over HTTP, these headers:

| Header | Value |
|---|---|
| `MCP-Protocol-Version` | the version (`2026-07-28`) |
| `Mcp-Method` | the method (`tools/call`, `tasks/get`, ...) |
| `Mcp-Name` | the tool's name for `tools/call`; the task id for `tasks/*` |
| `Mcp-Param-{Name}` | arguments a tool's schema marks with `x-mcp-header` |

The client adds all of these itself. Servers on the older 2025-11-25 version
(handshake, sessions, legacy tasks) aren't supported yet; a server rejecting
the version raises an `McpError` whose `data` usually lists the versions it
supports.

## Reference

```python
McpClient(
    url,                          # the server's MCP endpoint
    *,
    client_name="remmi",          # clientInfo, sent with every request
    client_version=remmi.__version__,
    protocol_version="2026-07-28",
    tasks=True,                   # declare the tasks extension (calls may become tasks)
    api_key=None,                 # sent as "Bearer <key>" (or as is, with auth_header)
    auth_header="Authorization",
    headers=None,                 # sent with every request
    user_agent=None,
    timeout=(10.0, 300.0),        # (connect, read) seconds
    retries=2,                    # for reads only: tool calls are never retried
    label=None,                   # how errors name the server (default "<url> (MCP)")
    on_notification=None,         # called with each notification a response stream carries
)
```

| Method | Returns |
|---|---|
| `discover()` | the server's `server/discover` result: supported versions, capabilities, instructions, serverInfo |
| `list_tools()` | `list[Tool]`, every page (following `nextCursor`) |
| `call_tool(name, arguments=None, *, meta=None, input_responses=None, request_state=None)` | `ToolResult`, `InputRequired`, or `Task` |
| `get_task(task_id)` | `Task`, its current state (`tasks/get`) |
| `update_task(task_id, input_responses)` | nothing: answers a task's input requests (`tasks/update`) |
| `cancel_task(task_id)` | nothing: asks the server to cancel (`tasks/cancel`; cooperative) |
| `wait(task, *, timeout=None, on_status=None, on_input=None, poll_interval=1.0)` | the `Task` once done, or as is when it needs input and there's no `on_input` |

**`Tool`**: `name`, `description`, `input_schema`, `raw` (the definition as
sent), and `headers` (`{header name: path to the argument}`, from
`x-mcp-header`).

**`ToolResult`**: `content` (the content blocks), `structured` (the
`structuredContent`), `is_error`, `meta` (the result's `_meta`), `raw` (the
result as sent), and `.text` (the text blocks, joined).

**`InputRequired`**: `input_requests` (keyed; elicitation or sampling requests),
`request_state` (opaque), and `raw`.

**`Task`**: `task_id`, `status` (`working`, `input_required`, `completed`,
`failed`, `cancelled`), `status_message`, `created_at`, `last_updated_at`,
`ttl_ms`, `poll_interval_ms`, `input_requests`, `result` (a `ToolResult`, once
completed), `error` (the JSON-RPC error, once failed), `raw`, and `.terminal`.

**`McpError`** (a `ServiceError`): a JSON-RPC error, with `code`, `data`, and
the HTTP `status`.

## Behavior worth knowing

- **Tool calls are never retried automatically,** and neither are task updates
  or cancellations. A tool may have side effects (sending a message, starting
  a job), and a retry after a lost connection could repeat them. If a call
  fails midway, whether to call again is the caller's decision. Reads
  (`list_tools`, `get_task`, `discover`) are retried as usual.
- **A tool's error is a result, not an exception:** a `ToolResult` with
  `is_error=True` is the tool's answer, for the model to see. Only protocol
  failures raise (`McpError` for JSON-RPC errors, `ServiceError` for HTTP).
- **Two ways a call can need input,** and they're answered differently:
  - **Before the call completes** (`InputRequired`, from Multi Round-Trip
    Requests): answer, then call the tool *again*, with the same name and
    arguments, plus `input_responses` and the `request_state` exactly as given.
  - **During a task** (`status == "input_required"`): answer with
    `update_task`, and the task carries on. `wait(on_input=...)` does this,
    answering each request once, even when polls show it again before the
    server has caught up.
- **Tasks are the server's choice:** with `tasks=True`, any `call_tool` may
  return a `Task` instead of a result, whatever the tool. `wait` polls at the
  server's suggested interval (`pollIntervalMs`). Keep a task's id somewhere
  durable if polling should survive a restart: `get_task(task_id)` resumes.
- **Cancellation is cooperative:** `cancel_task` is acknowledged, but the task
  may still finish, or fail, rather than become `cancelled`.
- **`x-mcp-header` arguments are mirrored into headers** once the client has
  listed the server's tools (it needs their schemas); before that, calls go
  without them, as the specification allows. Tool definitions whose
  annotations break the rules are left out of `list_tools()`, with a warning.
- **Provenance:** `meta` passes through to the request's `_meta` untouched (the
  protocol's own keys are added beside it), and every result keeps the
  server's raw JSON (`raw`), so what was sent and received can be recorded
  exactly.
- **Streams:** a server may answer over server-sent events; notifications on
  the stream (progress, log messages) go to `on_notification`, and the reply
  is returned as usual. A stream ending without a reply raises `McpError`,
  since the specification asks clients to re-issue as a *new* request, which
  for a tool call is the caller's decision.

## Not supported yet

- Servers on the 2025-11-25 version (the `initialize` handshake, sessions,
  and the experimental tasks of that version).
- Transports other than HTTP: local servers over stdio.
- OAuth flows: a bearer token (`api_key`) works; obtaining one is up to the
  caller.
- Task status notifications (`subscriptions/listen`): tasks are polled.
- Resources and prompts: tools only, for now.
