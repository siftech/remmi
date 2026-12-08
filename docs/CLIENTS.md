# remmi clients

Clients for models and other remote services, used both inside Dash callbacks
(a person waiting) and in batch runs (thousands of requests). Everything here
is general: domain libraries build their own clients on the same
machinery, and follow the same conventions.

## Conventions

- **One client per endpoint, created once and shared.** Build clients at import
  (e.g. in your app's `services.py`) and reuse them for every request: they
  keep connections open, and they hold no per-request state, so concurrent
  users can't see each other's output. Per-request things (messages, progress
  callbacks) are passed to each call.
- **Failures raise `ServiceError`,** never an empty or partial result posing as
  a real one: HTTP errors (with the server's message), errors inside a stream,
  lost connections. In batch calls, a failed item records its error and the
  rest carry on.
- **Incomplete output is reported.** A result that hit its token limit says so
  (`result.truncated`) and is logged as a warning.
- **Retries honor the server:** refusals that mean "busy" (408, 429, gateway
  errors) and lost connections are retried, waiting as `Retry-After` asks (else
  1, 2, 4, ... seconds, with jitter, up to `max_wait`). Streams retry only
  before they start: retrying mid-stream would duplicate text.
- **Servers are obeyed, so nobody gets banned.** A wait the server asks for is
  never cut short: if it's longer than `max_wait`, the request fails at once
  with `ServiceError(..., retry_after=seconds)` instead of retrying early. A
  refusal pauses every request to that host, from every client and thread in
  the process. `RateLimit-*` and `X-RateLimit-*` headers saying nothing is left
  pause requests until the reset.
- **No secrets or texts in logs.** Logs (`remmi`; domains' clients log under
  their own names, like `myapp.services`) carry endpoints,
  models, statuses, and timings only; `repr` never shows a key.
- **Results carry what produced them:** model, settings (seed, temperature, ...),
  duration, and finish time.

## The machinery (`ServiceClient`)

Every client sends through a `ServiceClient`: sessions per thread, the retries
above, `ServiceError` with the server's own message (from a JSON error body
when it holds one, else the body's text), and failed responses returned to the
connection pool. A domain's client creates one and hands it its requests:

```python
from remmi import ServiceClient

class RegardClient:
    def __init__(self, url, *, retries=2):
        self.url = url
        self._service = ServiceClient(retries=retries, label=f"{url} (regard)")

    def parse(self, texts):
        return self._service.post_json(self.url, {"texts": texts})
```

`cache=` (a `ResponseCache`) keeps successful plain replies and answers the
same request from it; `request(..., use_cache=False)` asks the server anyway.
`ChatClient` and `MbdrEmbedder` take `cache=` too. See
[CACHE.md](CACHE.md).

Per request, `retries=0` turns retries off for requests that mustn't repeat
(calls with side effects), and `accept_statuses=(400,)` returns those error
replies instead of raising, for protocols that put structured errors in them
(MCP's JSON-RPC errors).

For public endpoints and scraping, `user_agent=` names your app and how to
reach you, `"my-app/1.0 (you@example.org)"` in these docs. Use your own:
Wikimedia's policy asks for contact details, and an operator who sees
trouble from your requests can then write to you rather than block everyone
sending that name. Politeness is per host, shared by every client and
thread in the process, the strictest client winning:

- `min_interval=2.0`: at least 2 seconds between requests;
- `rate_limits={60: 25, 3600: 250}`: at most 25 requests a minute and 250 an
  hour, for services that set a budget (a turn further off than `max_wait`
  fails with `retry_after`, rather than holding the caller);
- `max_concurrent=5`: at most 5 requests out at once.

Budgets are per process: processes sharing one account each keep their own.
`request(method, path, json=, params=, data=, headers=, expect=)` covers GET
and POST, JSON, query, and form bodies, with replies as parsed JSON, text,
bytes, or the response itself (for streams).

## Chat completions (`ChatClient`)

OpenAI-compatible `/v1/chat/completions`, streamed.

```python
from remmi.chat import ChatClient

llm = ChatClient(host, model, api_key=key, auth_header="x-api-key")

# In a Dash background callback: live text, a few updates a second.
result = llm.complete(messages, on_text=set_progress, every=0.3)

# In a batch build: concurrent, in order, failures recorded per item.
results = llm.complete_many(conversations, concurrency=8)
```

`str(result)` is the text, so code that expected a string keeps working;
`result.finish_reason`, `result.truncated`, and `result.usage` (with
`include_usage=True`) add the rest. `llm.stream(messages)` yields the raw
events for anything custom.

### Tool calls

The model can ask for tools to be called (OpenAI-style function calling).
remmi carries definitions out and calls back; it never runs anything, so
which tools exist, which are allowed, and how they run stay with the caller.

```python
ChatClient.complete(messages, *, tools=None, tool_choice=None, ...) -> ChatResult
ChatClient.stream(messages, *, tools=None, tool_choice=None, ...)
    # events: ("text", piece), ("tool_call", ToolCall), ("done", {...})

ToolCall(id, name, arguments, arguments_text, index=0, raw={}, error=None)
ChatResult: ..., tool_calls (tuple of ToolCall), message (this turn, to append)
tool_message(call_or_id, content) -> {"role": "tool", "tool_call_id": ..., "content": ...}
```

- **`tools`** are function definitions (`{"type": "function", "function":
  {"name", "description", "parameters"}}`); **`tool_choice`** is `"auto"`,
  `"none"`, `"required"`, or one function.
- **Each call is emitted once, whole:** a streamed call arrives in fragments
  (the id and name first, then slices of the arguments' JSON, several calls'
  fragments possibly interleaved), so calls are emitted when the stream ends,
  in order, each with its `index`. `ChatResult.tool_calls` holds the same
  objects.
- **Malformed arguments are data, not exceptions:** when the model's JSON
  doesn't parse, or isn't an object, `arguments` is `None`, `error` says why,
  and `arguments_text` holds exactly what the model wrote, to show it.
- **`raw`** is the call in the provider's format, as received (assembled, when
  streamed), for provenance. A call that came without an id gets
  `call_<index>`, so it can still be answered.

A tool-using conversation, one turn after another:

```python
from remmi.chat import tool_message

messages = [{"role": "user", "content": "What's the weather in Paris?"}]
while True:
    result = llm.complete(messages, tools=functions)
    messages.append(result.message)  # the turn, with its calls: ids must match
    if not result.tool_calls:
        break  # the model answered in text
    for call in result.tool_calls:
        if call.arguments is None:  # malformed: say so, and let it try again
            messages.append(tool_message(call, f"Invalid arguments: {call.error}"))
            continue
        answer = run_tool(call.name, call.arguments)  # yours: MCP, local, ...
        messages.append(tool_message(call, answer))
```

Every call in a turn needs its reply before the next request: servers reject
a conversation where an assistant turn's calls and the `tool` messages
answering them don't line up.

**Server support:** the endpoint has to support function calling. vLLM, for
one, needs it switched on (`--enable-auto-tool-choice` and a
`--tool-call-parser` for the model); without it, a model may write its calls
as plain text, which arrives in `text` rather than `tool_calls`.

### Images, files, and other parts

A message's content can be a list of parts: text, images, and files (PDFs,
say). remmi builds them and carries them; which model takes what is the
caller's knowledge, so an app can send the same attachment as an image to one
model, as a file to another, and as extracted text to a third.

```python
from remmi.parts import file_part, image_part, text_part

text_part(text) -> dict
image_part(data, media_type=None, *, max_bytes=20_000_000) -> dict
    # data: bytes (media_type then required) or a path; PNG, JPEG, WebP, GIF
file_part(data, media_type=None, name=None, *, max_bytes=50_000_000) -> dict
    # for servers that take files; name from the path unless given
message_parts(messages) -> list[dict]   # each part described, with its digest

ChatClient(..., accepts=None)           # the media types this endpoint takes
ChatResult.parts                        # what was sent, part by part
```

```python
messages = [{"role": "user", "content": [
    text_part("What does this report conclude?"),
    file_part(pdf_bytes, "application/pdf", "report.pdf"),
]}]
llm = ChatClient(host, model, accepts=("image/*", "application/pdf"))
result = llm.complete(messages)
result.parts[1]["digest"]  # "ni:///sha-256;...": exactly which bytes were sent
```

- **Formats:** OpenAI-compatible: images as base64 data URLs in `image_url`
  parts; files in `file` parts (`filename`, `file_data`). Servers differ in
  which they take: local servers usually take images only with vision models,
  and few take files.
- **Checks when building:** images must be PNG, JPEG, WebP, or GIF; bytes need
  their media type; anything over `max_bytes` raises `PartError`. The limits
  are guards against accidents, adjustable: remmi can't know a server's own.
- **`accepts`** lists the media types an endpoint takes, exact
  (`"application/pdf"`) or by family (`"image/*"`). A part outside them raises
  `PartError` *before* sending, naming the message and part ("message 1, part
  2: this endpoint doesn't take image/png"), rather than leaving a server error
  to decode. Text is always accepted; an image linked by URL counts as
  `image/*`. Without `accepts`, nothing is checked.
- **Provenance:** each part's description (message, position, kind, media
  type, size, and the SHA-256 of its bytes as `ni:///sha-256;...`, RFC 6920's
  form) is in the `("done", ...)` event's `"parts"` and on `ChatResult.parts`,
  so the exact bytes a model saw can be recorded without hashing them again.
  Images linked by URL have no digest, since their bytes weren't sent.
- **Tool replies** can carry parts too: `tool_message(call, [text_part(...),
  image_part(...)])`, for tools whose results include images. Many servers
  take only text in tool replies, so `accepts` is worth setting.
- **Logs** record parts' kinds, types, and sizes, never their content.

## Embeddings (`Embedder`, `MbdrEmbedder`)

`pip install 'remmi[embeddings]'`. An `Embedder` turns texts into vectors, and
says what produced them: an `EmbeddingInfo` with the model, prompt, kind, task,
dimension, and normalization. Embed corpus texts as `kind="document"` and
searches as `kind="query"`: asymmetric prompts, designed to be compared with
each other. `info.check_comparable(other)` raises an error for vectors from a
different model, dimension, task, or normalization, rather than letting
meaningless similarities through.

```python
from remmi.embeddings import MbdrEmbedder

embedder = MbdrEmbedder(url, task="fact_checking")  # once, shared
matrix, info = embedder.embed(["Who shelled the dam?"], kind="query")
```

`MbdrEmbedder` speaks [mbdr](https://github.com/siftech/mbdr)'s HTTP
protocol itself, so nothing of mbdr's is installed: vectors stream back as
mbdr's framed binary, read straight into one matrix as each batch arrives
(no JSON, one allocation), and large requests go as several, into the same
matrix. Requests get `ServiceClient`'s retries and pacing, and mbdr's
errors, mid-stream ones included, arrive as `ServiceError`.
Another host subclasses `Embedder`, providing `embed`. Domains add their
conveniences on top (embedding a whole corpus straight from its text
store, say).

## Chunking (`MbdrEmbedder.chunk`)

mbdr also splits texts into chunks, semantically: it splits each text into
sentences, embeds them, and breaks only as needed to fit `max_size`, where
consecutive sentences are least similar, never inside a quotation if it can
help it. The same client asks, since it's the same server:

```python
embedder = MbdrEmbedder(url, cache=ResponseCache())
chunked, info = embedder.chunk(
    texts,
    max_size=400,              # in size_unit: "tokens" (the default) or "characters"
    languages=["en", "de"],    # one per text, or None: adds that language's rules
)
for text, result in zip(texts, chunked):
    for chunk, passage in zip(result.chunks, result.texts(text)):
        ...  # chunk.start, chunk.end, chunk.size; passage == text[chunk.start:chunk.end]
info.version                   # the chunker's version: opaque, compared, never parsed
```

```python
embedder.chunk(
    texts,
    *,
    max_size,                  # required
    languages=None,            # a stated language adds its rules (German ordinals);
                               # never guessed
    min_size=None,             # mbdr's default: a quarter of max_size
    size_unit="tokens",
    fill_margin=None,          # mbdr's default: near ties go to fuller chunks
    sentences=False,           # also each text's sentence spans
    vectors=False,             # also each chunk's embedding, made as this embedder
                               # makes vectors (its dtype, dim, task)
    kind="document",           # for the vectors
    atomic_single_quotes=False,
    extra_abbreviations=(),    # words whose final mark doesn't end a sentence:
                               # "approx", "Yahoo!", "Mamma Mia!"
    progress=None,
) -> tuple[list[ChunkedText], ChunkingInfo]
```

- **Results are spans:** character offsets as Python counts them, so a
  chunk's text is always a slice of the original. A `ChunkedText` holds
  `chunks` (each `Chunk`: `start`, `end`, `size`, `broken_quote`), the
  `language` given, the `script` mbdr detected, `unsegmented` (a script
  without sentence segmentation yet, like Thai), and, as asked, `sentences`
  and `vectors` (one row per chunk). `ChunkingInfo` holds the chunker's name,
  version, and every option as applied, and the model: what a corpus records
  as provenance.
- **Cached per text,** with a cache: keyed by the text, its language, the
  options, and the chunker's version, model, and compute precision (read from
  mbdr's `/info`), so texts chunked before aren't sent again, through
  rebuilds too, and chunks from different chunker versions never mix.
- **Batches fit mbdr's limits,** read from its `/info` (texts per request,
  characters per request); a text longer than mbdr accepts (500,000
  characters by default) is refused before anything is sent, never truncated.
- **mbdr's refusals** (an `extra_abbreviations` entry that can never match,
  say) come back as `ServiceError`, with mbdr's message.

The full contract is mbdr's `/chunk` specification,
[docs/chunk-spec.md](https://github.com/siftech/mbdr/blob/main/docs/chunk-spec.md).

## Next, as the work calls for them

- A shared, content-addressed cache, so the same call never reaches a model
  twice and batch results serve later callbacks.
- Resumable batch runs.
- Clients for knowledge graphs (Wikidata, DBpedia, other SPARQL endpoints) and
  web pages.
- Cancellation of in-flight requests.
