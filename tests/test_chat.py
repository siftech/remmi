"""The chat client, against a fake server that streams like a real one."""

import json
import logging

import pytest

requests = pytest.importorskip("requests")

from remmi import chat as chat_module
from remmi.chat import ChatClient, ServiceError, parse_stream_line

MESSAGES = [{"role": "user", "content": "Summarize."}]


def chunk(content=None, finish_reason=None, **extra):
    """One server-sent event line, as an OpenAI-compatible server writes it."""
    delta = {"content": content} if content is not None else {}
    body = {"choices": [{"delta": delta, "finish_reason": finish_reason}], **extra}
    return f"data: {json.dumps(body)}"


class FakeResponse:
    def __init__(self, status_code=200, lines=(), body=None, broken_after=None):
        self.status_code = status_code
        self._lines = list(lines)
        self._body = body
        self._broken_after = broken_after
        self.closed = False

    def iter_lines(self, decode_unicode=False):
        for index, line in enumerate(self._lines):
            if self._broken_after is not None and index == self._broken_after:
                raise requests.exceptions.ChunkedEncodingError("connection lost")
            yield line

    def json(self):
        if self._body is None:
            raise ValueError("no JSON")
        return self._body

    @property
    def text(self):
        return "" if self._body is None else json.dumps(self._body)

    def close(self):
        self.closed = True


class FakeSession:
    """Answers each post with the next prepared response, recording requests."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def post(self, url, json, headers, stream, timeout):
        self.requests.append({"url": url, "json": json, "headers": headers})
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def client_with(*responses, **options):
    client = ChatClient("https://llm.example/", "model-x", api_key="secret", **options)
    session = FakeSession(*responses)
    client._session = lambda: session
    return client, session


def streamed(*pieces, finish_reason="stop"):
    lines = [chunk(piece) for piece in pieces]
    lines += [chunk(finish_reason=finish_reason), "data: [DONE]"]
    return FakeResponse(lines=lines)


class Recorder(logging.Handler):
    """Collects the chat client's log messages (remmi's, now) for a test."""

    def __init__(self):
        super().__init__()
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


def recording_logs():
    recorder = Recorder()
    logging.getLogger("remmi").addHandler(recorder)
    return recorder


def stop_recording(recorder):
    logging.getLogger("remmi").removeHandler(recorder)


def no_waiting():
    """Skip retry waits in tests; returns a function restoring them."""
    original = chat_module.time.sleep
    chat_module.time.sleep = lambda seconds: None
    return lambda: setattr(chat_module.time, "sleep", original)


def test_a_streamed_completion_comes_back_whole_with_its_settings():
    client, session = client_with(streamed("Russia ", "and ", "NATO."))
    result = client.complete(MESSAGES, seed=7, temperature=0)
    assert str(result) == result.text == "Russia and NATO."
    assert result.finish_reason == "stop" and not result.truncated
    assert result.options["seed"] == 7 and result.model == "model-x"
    (sent,) = session.requests
    assert sent["url"] == "https://llm.example/v1/chat/completions"  # one slash
    assert sent["json"]["stream"] is True and sent["json"]["seed"] == 7
    assert sent["headers"]["Authorization"] == "Bearer secret"


def test_the_key_header_is_configurable_and_never_shown():
    client, session = client_with(streamed("ok"), auth_header="x-api-key")
    client.complete(MESSAGES)
    assert session.requests[0]["headers"]["x-api-key"] == "secret"
    assert "secret" not in repr(client)


def test_progress_is_throttled_and_always_ends_with_the_full_text():
    every_piece = []
    client, _ = client_with(streamed("a", "b", "c"))
    client.complete(MESSAGES, on_text=every_piece.append, every=0)
    assert every_piece[-1] == "abc" and every_piece[:3] == ["a", "ab", "abc"]
    rarely = []
    client, _ = client_with(streamed("a", "b", "c"))
    client.complete(MESSAGES, on_text=rarely.append, every=3600)
    assert rarely == ["a", "abc"]  # the first piece, then the end


def test_truncated_output_is_reported_not_passed_off_as_complete():
    recorder = recording_logs()
    try:
        client, _ = client_with(streamed('{"claims": [', finish_reason="length"))
        result = client.complete(MESSAGES, max_tokens=5)
    finally:
        stop_recording(recorder)
    assert result.truncated
    assert any("incomplete" in message for message in recorder.messages)


def test_http_errors_raise_with_the_servers_message():
    refused = FakeResponse(status_code=401, body={"error": {"message": "bad key"}})
    client, session = client_with(refused)
    with pytest.raises(ServiceError, match="HTTP 401: bad key") as raised:
        client.complete(MESSAGES)
    assert raised.value.status == 401 and len(session.requests) == 1  # no retry


def test_overload_is_retried_before_the_stream_starts():
    restore = no_waiting()
    try:
        busy = FakeResponse(status_code=503, body={"error": "busy"})
        client, session = client_with(busy, streamed("fine"))
        assert client.complete(MESSAGES).text == "fine"
        assert len(session.requests) == 2
        lost = requests.exceptions.ConnectionError("down")
        client, session = client_with(lost, lost, lost, retries=2)
        with pytest.raises(ServiceError, match="ConnectionError"):
            client.complete(MESSAGES)
        assert len(session.requests) == 3  # the first try plus two retries
    finally:
        restore()


def test_errors_inside_a_stream_and_lost_connections_raise():
    failing = FakeResponse(lines=[chunk("partial"), 'data: {"error": "overloaded"}'])
    client, _ = client_with(failing)
    with pytest.raises(ServiceError, match="overloaded"):
        client.complete(MESSAGES)
    cut = FakeResponse(lines=[chunk("partial"), chunk("more")], broken_after=1)
    client, _ = client_with(cut)
    with pytest.raises(ServiceError, match="stream interrupted"):
        client.complete(MESSAGES)
    assert cut.closed  # the connection is released either way


def test_malformed_lines_are_skipped_and_logged():
    recorder = recording_logs()
    try:
        lines = [chunk("ok"), "data: {not json", chunk(finish_reason="stop")]
        client, _ = client_with(FakeResponse(lines=[*lines, "data: [DONE]"]))
        assert client.complete(MESSAGES).text == "ok"
    finally:
        stop_recording(recorder)
    assert any("malformed" in message for message in recorder.messages)


def test_usage_is_requested_and_reported_when_asked_for():
    usage = {"prompt_tokens": 12, "completion_tokens": 3}
    # Servers report usage in a last chunk with no choices.
    usage_line = "data: " + json.dumps({"choices": [], "usage": usage})
    lines = [chunk("hi"), chunk(finish_reason="stop"), usage_line, "data: [DONE]"]
    client, session = client_with(FakeResponse(lines=lines), include_usage=True)
    result = client.complete(MESSAGES)
    assert result.usage == usage
    assert session.requests[0]["json"]["stream_options"] == {"include_usage": True}


def test_batches_keep_order_and_record_failures_per_item():
    refused = FakeResponse(status_code=400, body={"error": {"message": "too long"}})
    client, _ = client_with(streamed("one"), refused, streamed("three"))
    progress = []
    results = client.complete_many(
        [MESSAGES] * 3,
        concurrency=1,  # in order, so the prepared responses line up
        on_progress=lambda done, total: progress.append((done, total)),
    )
    assert [result.text for result in results] == ["one", "", "three"]
    assert "too long" in results[1].error and results[0].error is None
    assert progress == [(1, 3), (2, 3), (3, 3)]


def test_stream_lines_parse_to_payloads_done_or_nothing():
    assert parse_stream_line('data: {"a": 1}') == {"a": 1}
    assert parse_stream_line('data:{"a": 1}') == {"a": 1}  # no space is fine too
    assert parse_stream_line("data: [DONE]") == "[DONE]"
    assert parse_stream_line(": keep-alive") is None
    assert parse_stream_line("event: message") is None
    with pytest.raises(ValueError):
        parse_stream_line("data: {broken")


# ---------------------------------------------------------------- tool calls

WEATHER = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "The weather in a city.",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
    },
}


def tool_chunk(*fragments, finish_reason=None):
    """A stream line carrying tool-call fragments, as servers send them."""
    body = {
        "choices": [
            {"delta": {"tool_calls": list(fragments)}, "finish_reason": finish_reason},
        ],
    }
    return f"data: {json.dumps(body)}"


def fragment(index, arguments="", call_id=None, name=None):
    piece = {"index": index, "function": {"arguments": arguments}}
    if call_id:
        piece.update(id=call_id, type="function")
        piece["function"]["name"] = name
    return piece


def two_calls():
    """Text, then two calls whose fragments interleave, arguments split
    mid-string, ending with finish_reason "tool_calls"."""
    return FakeResponse(
        lines=[
            chunk("Let me check."),
            tool_chunk(fragment(0, '{"city": ', "call_a", "get_weather")),
            tool_chunk(fragment(1, "", "call_b", "get_time")),
            tool_chunk(fragment(0, '"Paris"}')),
            tool_chunk(fragment(1, '{"zone": "CET"}')),
            chunk(finish_reason="tool_calls"),
            "data: [DONE]",
        ],
    )


def test_streamed_tool_calls_arrive_whole_and_in_order():
    client, session = client_with(two_calls())
    events = list(client.stream([{"role": "user", "content": "Weather?"}]))
    kinds = [kind for kind, _ in events]
    assert kinds == ["text", "tool_call", "tool_call", "done"]  # each call once
    first, second = events[1][1], events[2][1]
    assert (first.id, first.name, first.index) == ("call_a", "get_weather", 0)
    assert first.arguments == {"city": "Paris"}
    assert first.arguments_text == '{"city": "Paris"}'  # exactly as written
    assert (second.name, second.index) == ("get_time", 1)
    assert second.arguments == {"zone": "CET"}
    assert first.raw == {
        "id": "call_a",
        "type": "function",
        "function": {"name": "get_weather", "arguments": '{"city": "Paris"}'},
    }  # the provider's format, assembled
    assert events[-1][1]["finish_reason"] == "tool_calls"
    assert "tools" not in session.requests[0]["json"]  # none given, none sent


def test_completions_carry_tools_out_and_calls_back_for_the_next_turn():
    from remmi.chat import tool_message

    client, session = client_with(two_calls())
    result = client.complete(
        [{"role": "user", "content": "Weather?"}],
        tools=[WEATHER],
        tool_choice="auto",
    )
    sent = session.requests[0]["json"]
    assert sent["tools"] == [WEATHER] and sent["tool_choice"] == "auto"
    assert result.options["tools"] == ["get_weather"]  # names, for the record
    assert [call.name for call in result.tool_calls] == ["get_weather", "get_time"]
    assert result.text == "Let me check."
    turn = result.message  # this turn, as the next request needs it
    assert turn["role"] == "assistant" and turn["content"] == "Let me check."
    assert [call["id"] for call in turn["tool_calls"]] == ["call_a", "call_b"]
    reply = tool_message(result.tool_calls[0], {"sky": "clear"})
    assert reply == {
        "role": "tool",
        "tool_call_id": "call_a",
        "content": '{"sky": "clear"}',
    }
    assert tool_message("call_b", "12:00")["content"] == "12:00"
    no_calls = client_with(streamed("Hello"))[0].complete([])
    assert no_calls.tool_calls == () and "tool_calls" not in no_calls.message


def test_malformed_arguments_are_data_not_exceptions():
    from remmi.chat import tool_call

    def call(arguments, call_id="call_x"):
        raw = {"type": "function", "function": {"name": "f", "arguments": arguments}}
        if call_id:
            raw["id"] = call_id
        return tool_call(raw, index=2)

    broken = call('{"city": "Par')
    assert broken.arguments is None and "valid JSON" in broken.error
    assert broken.arguments_text == '{"city": "Par'  # kept, to show the model
    listed = call("[1, 2]")
    assert listed.arguments is None and "JSON object" in listed.error
    empty = call("")
    assert empty.arguments == {} and empty.error is None  # no arguments at all
    unnamed = call("{}", call_id=None)
    assert unnamed.id == "call_2" and unnamed.raw["id"] == "call_2"  # answerable


def test_names_sent_in_pieces_are_joined():
    response = FakeResponse(
        lines=[
            tool_chunk(fragment(0, "", "call_a", "get_")),
            tool_chunk(
                {"index": 0, "function": {"name": "weather", "arguments": "{}"}},
            ),
            "data: [DONE]",
        ],
    )
    client, _ = client_with(response)
    (call,) = client.complete([]).tool_calls
    assert call.name == "get_weather" and call.arguments == {}


def test_thinking_comes_apart_from_the_text():
    """A thinking model's reasoning, from a server's field or inline tags (a
    tag cut between pieces too), is result.thinking, never the text."""
    fielded = "data: " + json.dumps(
        {"choices": [{"delta": {"reasoning_content": "Hmm, rebates."}}]}
    )
    client, _ = client_with(
        FakeResponse(lines=[fielded, chunk("The answer."), chunk(finish_reason="stop")])
    )
    seen = []
    result = client.complete(MESSAGES, on_event=lambda kind, value: seen.append(kind))
    assert result.text == "The answer." and result.thinking == "Hmm, rebates."
    assert seen == ["thinking", "text"]
    inline, _ = client_with(streamed("<thi", "nk>Weigh it</th", "ink>Yes.", ""))
    split = inline.complete(MESSAGES)
    assert split.text == "Yes." and split.thinking == "Weigh it"


def test_the_splitter_passes_plain_text_through_and_flushes_what_it_held():
    from remmi.chat import ThinkingSplitter

    splitter = ThinkingSplitter()
    out = splitter.feed("a <b> and <th") + splitter.flush()
    assert "".join(text for kind, text in out if kind == "text") == "a <b> and <th"


def test_on_event_can_stop_a_completion_early():
    """A caller watching the stream ends it (a model repeating itself): the
    stream closes at once, and the result keeps what arrived."""
    from remmi.chat import StopStream

    response = streamed("one ", "two ", "three ", "four")
    client, _ = client_with(response)
    seen = []

    def watch(kind, value):
        seen.append(value)
        if value == "two ":
            raise StopStream

    result = client.complete(MESSAGES, on_event=watch)
    assert result.text == "one two " and result.finish_reason == "stopped"
    assert not result.truncated and response.closed
    assert seen == ["one ", "two "], "nothing after the stop"
