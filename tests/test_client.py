"""ServiceClient: retries, politeness, replies, and errors, without a network."""

import time

import pytest
import requests

from remmi import ServiceClient, ServiceError, batched


class FakeResponse:
    def __init__(self, status=200, body=None, text="", headers=None):
        self.status_code = status
        self._body = body
        self.text = text if body is None else str(body)
        self.content = self.text.encode()
        self.headers = headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("not JSON")
        return self._body


class FakeSession:
    """Answers with scripted replies (or raises scripted errors), recording
    what was sent."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.sent = []

    def __getattr__(self, verb):  # session.get, session.post, ...
        def send(url, **options):
            self.sent.append((verb.upper(), url, options))
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        return send


class FakeTime:
    """A clock that moves only when waited on (or moved on purpose), so waits
    come out exact."""

    def __init__(self, now=100.0):
        self.now = now
        self.waits = []

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds


def client_with(*replies, clock=None, **options):
    """A client answered by scripted replies, on a fake clock (shared, when
    given, by clients that should see each other's time), without jitter."""
    clock = clock or FakeTime()
    client = ServiceClient("https://service.example/api/", **options)
    session = FakeSession(*replies)
    client._session = lambda: session
    client._sleep = clock.sleep
    client._clock = lambda: clock.now
    client._random = lambda: 0.0
    return client, session, clock.waits


def test_replies_come_back_as_asked():
    client, session, _ = client_with(
        FakeResponse(body={"ok": True}),
        FakeResponse(text="<html>page</html>"),
        FakeResponse(text="raw"),
        FakeResponse(text="streamed"),
    )
    assert client.request("GET", "/items", params={"q": "x"}) == {"ok": True}
    assert client.request("GET", "/page", expect="text") == "<html>page</html>"
    assert client.request("GET", "/file", expect="bytes") == b"raw"
    assert client.request("GET", "/stream", expect="response").text == "streamed"
    method, url, options = session.sent[0]
    assert (method, url) == ("GET", "https://service.example/api/items")
    assert options["params"] == {"q": "x"}
    assert client.url("https://elsewhere.example/x") == "https://elsewhere.example/x"


def test_refusals_are_retried_as_the_server_asks():
    client, _, waits = client_with(
        FakeResponse(503),
        FakeResponse(429, headers={"Retry-After": "7"}),
        FakeResponse(body={"done": 1}),
        retries=2,
    )
    assert client.post_json("/run", {"x": 1}) == {"done": 1}
    assert waits == [1.0, 7.0]  # backoff 2**0; then the server's 7 seconds


def test_a_wait_longer_than_max_wait_is_obeyed_by_not_retrying():
    """A server asking for more than max_wait gets it: no early retry, and
    no request to that host until then, from any client: they fail at once
    instead, saying how long is left."""
    clock = FakeTime()
    client, session, waits = client_with(
        FakeResponse(503, headers={"Retry-After": "3600"}),
        retries=2,
        max_wait=30.0,
        clock=clock,
    )
    with pytest.raises(ServiceError, match="asked to wait 3600s") as raised:
        client.request("GET")
    assert raised.value.retry_after == 3600 and raised.value.status == 503
    assert len(session.sent) == 1 and waits == []  # no retry, no waiting
    other, other_session, _ = client_with(FakeResponse(body={}), clock=clock)
    clock.now += 600
    with pytest.raises(ServiceError, match="3000s more") as raised:
        other.request("GET", "/elsewhere")  # same host: still paused
    assert raised.value.retry_after == 3000 and other_session.sent == []
    clock.now += 3000
    assert other.request("GET") == {}  # the pause is over


def test_retry_after_dates_are_understood():
    client, _, waits = client_with(
        FakeResponse(503, headers={"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}),
        FakeResponse(body=[]),
    )
    assert client.request("GET") == []
    assert waits == []  # a date in the past means now


def test_lost_connections_are_retried_then_reported():
    client, _, waits = client_with(
        requests.ConnectionError("reset"),
        requests.Timeout("slow"),
        requests.ConnectionError("reset"),
        retries=2,
    )
    with pytest.raises(ServiceError, match="ConnectionError"):
        client.request("GET", "/x")
    assert waits == [1.0, 2.0]


def test_errors_carry_the_servers_message_and_status():
    client, _, _ = client_with(
        FakeResponse(400, body={"error": {"message": "bad query"}}),
    )
    with pytest.raises(ServiceError, match="HTTP 400: bad query") as raised:
        client.request("GET", "/sparql")
    assert raised.value.status == 400
    client, _, _ = client_with(FakeResponse(422, body={"detail": "missing texts"}))
    with pytest.raises(ServiceError, match="missing texts"):
        client.request("POST")
    client, _, _ = client_with(FakeResponse(404, text="Not Found"))
    with pytest.raises(ServiceError, match="HTTP 404: Not Found"):
        client.request("GET")
    client, _, _ = client_with(FakeResponse(200, text="<html>"))
    with pytest.raises(ServiceError, match="wasn't JSON"):
        client.request("GET")


def test_headers_keys_and_politeness():
    client, session, _ = client_with(
        FakeResponse(body={}),
        api_key="secret",
        user_agent="sift/1.0 (ops@example.org)",
        headers={"Accept": "application/sparql-results+json"},
    )
    client.request("GET")
    sent = session.sent[0][2]["headers"]
    assert sent["Authorization"] == "Bearer secret"
    assert sent["User-Agent"] == "sift/1.0 (ops@example.org)"
    assert sent["Accept"] == "application/sparql-results+json"
    assert "secret" not in repr(client)
    other, session, _ = client_with(
        FakeResponse(body={}),
        api_key="k",
        auth_header="x-api-key",
    )
    other.request("GET")
    assert session.sent[0][2]["headers"]["x-api-key"] == "k"


def test_min_interval_paces_requests():
    clock = FakeTime()
    client, _, waits = client_with(
        FakeResponse(body={}),
        FakeResponse(body={}),
        FakeResponse(body={}),
        min_interval=2.0,
        clock=clock,
    )
    client.request("GET")
    clock.now += 0.5
    client.request("GET")  # 0.5s after the first: waits 1.5s
    clock.now += 5.0
    client.request("GET")  # late enough
    assert waits == [1.5]


def test_a_refusal_pauses_every_client_of_the_host():
    """One client refused: another client of the same host waits out the
    pause before sending; a client of another host doesn't."""
    clock = FakeTime()
    refused, _, _ = client_with(
        FakeResponse(429, headers={"Retry-After": "5"}),
        retries=0,
        clock=clock,
    )
    with pytest.raises(ServiceError, match="HTTP 429"):
        refused.request("GET")
    other, _, waits = client_with(FakeResponse(body={}), clock=clock)
    other.request("GET")
    assert waits == [5.0]
    elsewhere = ServiceClient("https://other.example")
    elsewhere._session = lambda: FakeSession(FakeResponse(body={}))
    elsewhere._sleep, elsewhere._clock = clock.sleep, lambda: clock.now
    clock.waits.clear()
    elsewhere.request("GET")
    assert clock.waits == []


def test_rate_limits_keep_a_budget_the_strictest_client_setting_it():
    clock = FakeTime()
    client, _, waits = client_with(
        *[FakeResponse(body={}) for _ in range(4)],
        rate_limits={10: 3},
        clock=clock,
    )
    stricter, _, _ = client_with(rate_limits={10: 2}, clock=clock)
    stricter._host(stricter.url())  # the host takes on its budget too
    for _ in range(4):
        client.request("GET")
    # Two at 100.0; the third waits for the first to leave the window (110),
    # the fourth for the second (also 110), as the stricter budget says.
    assert waits == [10.0]
    with pytest.raises(ValueError, match="positive"):
        client_with(rate_limits={10: 0})[0].request("GET")


def test_a_spent_budget_fails_rather_than_waiting_past_max_wait():
    clock = FakeTime()
    client, session, waits = client_with(
        FakeResponse(body={}),
        FakeResponse(body={}),
        rate_limits={3600: 1},
        max_wait=60.0,
        clock=clock,
    )
    client.request("GET")
    with pytest.raises(ServiceError, match="budget .* spent for 3600s") as raised:
        client.request("GET")
    assert raised.value.retry_after == 3600 and len(session.sent) == 1
    clock.now += 3600
    client.request("GET")  # the refused request took no place in the budget
    assert waits == []


def test_rate_limit_headers_pause_until_their_reset():
    clock = FakeTime()
    client, _, waits = client_with(
        FakeResponse(
            body={}, headers={"RateLimit-Remaining": "0", "RateLimit-Reset": "30"}
        ),
        FakeResponse(
            body={}, headers={"RateLimit-Remaining": "5", "RateLimit-Reset": "60"}
        ),
        FakeResponse(
            body={},
            headers={
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(int(time.time()) + 20),  # an epoch moment
            },
        ),
        FakeResponse(body={}),
        clock=clock,
    )
    client.request("GET")
    client.request("GET")  # waits out the 30s; 5 left after it: no pause
    client.request("GET")
    client.request("GET")  # waits until the epoch reset, about 20s away
    assert waits[0] == 30.0
    assert waits[1] == pytest.approx(20.0, abs=1.5)


def test_backoff_has_jitter_within_max_wait():
    client, _, waits = client_with(
        FakeResponse(503),
        FakeResponse(503),
        FakeResponse(body={}),
        retries=2,
        max_wait=1.8,
    )
    client._random = lambda: 1.0  # the most jitter: half again
    client.request("GET")
    assert waits == pytest.approx([1.5, 1.8])  # 1 * 1.5; then 2 * 1.5, capped


def test_max_concurrent_holds_a_slot_while_sending():
    client, session, _ = client_with(FakeResponse(body={}), max_concurrent=2)
    tighter, _, _ = client_with(max_concurrent=1)
    host = tighter._host(tighter.url())
    held = []
    original = session.__getattr__("get")

    def send(url, **options):
        held.append(host.slots._value)  # slots free while this one is out
        return original(url, **options)

    session.get = send
    client.request("GET")
    assert host.max_concurrent == 1 and held == [0]
    assert host.slots._value == 1  # given back


def test_batches():
    assert list(batched([1, 2, 3, 4, 5], 2)) == [[1, 2], [3, 4], [5]]
    assert list(batched([], 3)) == []
    with pytest.raises(ValueError, match="at least 1"):
        list(batched([1], 0))


def test_only_the_options_in_use_are_sent():
    """Sessions get just what a request uses: a stand-in taking (url, json,
    timeout) works, as requests' own sessions do."""

    class Minimal:
        def post(self, url, json, timeout):
            return FakeResponse(body={"echo": json})

    client = ServiceClient("https://service.example")
    client._session = lambda: Minimal()
    assert client.post_json("/run", {"x": 1}) == {"echo": {"x": 1}}


def test_a_patched_time_sleep_is_honored():
    import time

    client, _, _ = client_with(FakeResponse(503), FakeResponse(body={}))
    client._sleep = None  # the default: time.sleep, looked up when waiting
    waited = []
    original = time.sleep
    time.sleep = waited.append
    try:
        client.request("GET")
    finally:
        time.sleep = original
    assert waited == [1.0]


def test_json_bodies_without_a_message_report_their_text():
    """An error body that parses as JSON but holds no message (an error page
    a proxy wraps, or a bare null) is reported by its text instead."""
    client, _, _ = client_with(FakeResponse(400, body={"status": "failed"}))
    client._session().replies[0].text = "upstream unavailable"
    with pytest.raises(ServiceError, match="HTTP 400: upstream unavailable"):
        client.request("GET")
