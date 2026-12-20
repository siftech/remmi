"""ServiceClient: the machinery every remote client shares.

    client = ServiceClient("https://query.wikidata.org", user_agent="my-app/1.0 (you@example.org)")
    rows = client.request("GET", "/sparql", params={"query": query, "format": "json"})

* One requests session per thread: connection pools are thread-safe, but a
  Session isn't guaranteed to be, so each thread keeps its own.
* Retries on lost connections, timeouts, and refusals worth retrying (408,
  429, and 5xx gateway errors): waiting as the server's Retry-After says when it
  says, else 1, 2, 4, ... seconds (with jitter, so threads don't retry in
  step), never longer than max_wait.
* Obeying servers, so a client is never the one that gets banned:
  - a wait the server asks for is never cut short: if it's longer than
    max_wait, the request fails at once (ServiceError, with retry_after)
    rather than retrying early or hanging;
  - a refusal pauses every request to that host, from every client and thread
    in this process, not just the one refused;
  - RateLimit-* and X-RateLimit-* headers reporting nothing left pause
    requests until the reset.
* Politeness for public endpoints and scraping, per host (shared, as above):
  a User-Agent; min_interval, the least time between requests; rate_limits,
  a budget of requests per window ({60: 25, 3600: 250}: at most 25 a minute
  and 250 an hour), for services that set one; and max_concurrent requests.
  The strictest of the clients using a host wins. Shared within a process:
  processes sharing one account's budget each keep their own.
* Errors as ServiceError, with the server's own message and status.
"""

from __future__ import annotations

import contextlib
import logging
import random
import threading
import time
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from email.utils import parsedate_to_datetime
from typing import Any, Literal, TypeVar
from urllib.parse import urlsplit

import requests

from .processes import PerProcess

logger = logging.getLogger("remmi")

# Refusals worth retrying: a timeout, too many requests, and gateway trouble.
RETRYABLE = frozenset({408, 429, 500, 502, 503, 504})

Progress = Callable[[int, int], None]  # progress(done, total), after each batch
Expect = Literal["json", "text", "bytes", "response"]
Item = TypeVar("Item")


# Epoch seconds above this in a rate-limit reset header are a moment, not a
# number of seconds to wait (GitHub's X-RateLimit-Reset is a moment).
_EPOCH_SECONDS = 1e9


class ServiceError(RuntimeError):
    """A remote service failed: the request, the server's message, and its
    HTTP status when there was one. retry_after: the seconds the server asked
    to wait before trying again, when it asked for longer than the client will
    wait (so a caller can schedule a retry, not hammer)."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class _Host:
    """What every client in this process knows about one host: its pacing,
    its budget, how many requests are out, and how long it asked us to wait.
    Times are reservations: a request takes the next free moment, then waits
    for it, so threads queue rather than race."""

    def __init__(self, name: str) -> None:
        self.name = name  # scheme://host[:port]
        self.lock = threading.Lock()
        self.min_interval = 0.0
        self.limits: dict[float, int] = {}  # window seconds -> most requests
        self.sent: list[float] = []  # reserved send times, oldest first
        self.last_sent = float("-inf")
        self.paused_until = float("-inf")  # the server's (or our) pause
        self.slots: threading.BoundedSemaphore | None = None
        self.max_concurrent: int | None = None

    def adopt(
        self,
        min_interval: float | None,
        limits: Mapping[float, int] | None,
        max_concurrent: int | None,
    ) -> None:
        """Take on a client's politeness: the strictest of all wins."""
        with self.lock:
            self.min_interval = max(self.min_interval, min_interval or 0.0)
            for window, most in (limits or {}).items():
                if most < 1 or window <= 0:
                    raise ValueError("rate_limits: windows and counts must be positive")
                known = self.limits.get(float(window))
                self.limits[float(window)] = most if known is None else min(known, most)
            if max_concurrent is not None and (
                self.max_concurrent is None or max_concurrent < self.max_concurrent
            ):
                self.max_concurrent = max_concurrent
                self.slots = threading.BoundedSemaphore(max_concurrent)

    def reserve(self, now: float, most_wait: float) -> float:
        """The earliest moment a request may be sent (at least now): after any
        pause, min_interval after the last, and within every budget's window.
        Taken only when it's at most most_wait away; a later one is returned
        without being taken, for the caller to refuse."""
        with self.lock:
            moment = max(now, self.paused_until, self.last_sent + self.min_interval)
            longest = max(self.limits, default=0.0)
            self.sent = [sent for sent in self.sent if sent > now - longest]
            settled = False
            while not settled:  # each window may push the moment later
                settled = True
                for window, most in self.limits.items():
                    inside = [sent for sent in self.sent if sent > moment - window]
                    if len(inside) >= most:
                        # Wait until the oldest that still counts leaves.
                        moment = inside[-most] + window
                        settled = False
            if moment - now > most_wait:
                return moment  # not taken
            self.last_sent = moment
            if self.limits:
                self.sent.append(moment)
                self.sent.sort()
            return moment

    def pause(self, until: float) -> None:
        with self.lock:
            self.paused_until = max(self.paused_until, until)


_hosts: dict[str, _Host] = {}
_hosts_lock = threading.Lock()


def _host_of(url: str) -> _Host:
    """The shared state of a URL's host (scheme, name, and port)."""
    parts = urlsplit(url)
    name = f"{parts.scheme}://{parts.netloc.lower()}"
    with _hosts_lock:
        if name not in _hosts:
            _hosts[name] = _Host(name)
        return _hosts[name]


def forget_hosts() -> None:
    """Forget every host's pacing, budget, and pauses (for tests)."""
    with _hosts_lock:
        _hosts.clear()


class ServiceClient(PerProcess):
    """Requests to one service, with the machinery above.

    * base_url: requests' URLs are relative to it (a full URL also works).
    * api_key, auth_header: "Authorization" sends `Bearer <key>`; any other
      header name sends the key as is ("x-api-key").
    * headers: sent with every request. user_agent: a User-Agent (public
      endpoints like Wikidata's ask for a descriptive one).
    * timeout: (connect, read) seconds. retries: how many times to retry.
      max_wait: the longest this client waits before a retry, or for a pause
      a server asked for. A server asking for longer gets it: the request
      fails (ServiceError with retry_after) instead of retrying sooner.
    * min_interval: the least seconds between requests to a host;
      rate_limits: at most so many requests per window of seconds
      ({60: 25, 3600: 250}); max_concurrent: requests out at once. Each is
      per host, shared by every client and thread in this process, the
      strictest of them winning (politeness for public endpoints, scraping,
      and services with budgets).
    * label: how errors name the service (default: the request's URL), e.g.
      "https://gateway/v1/chat/completions (llama-3)".
    """

    # This process's own: a session per thread, the hosts it has given its
    # politeness (another process has its own hosts), and any session-maker
    # its owner put in place of _session (the owner puts it back).
    _per_process = ("_local", "_adopted", "_session")

    def __init__(
        self,
        base_url: str = "",
        *,
        api_key: str | None = None,
        auth_header: str = "Authorization",
        headers: Mapping[str, str] | None = None,
        user_agent: str | None = None,
        timeout: tuple[float, float] = (10.0, 120.0),
        retries: int = 2,
        max_wait: float = 60.0,
        min_interval: float | None = None,
        rate_limits: Mapping[float, int] | None = None,
        max_concurrent: int | None = None,
        label: str | None = None,
        cache: Any = None,
        purpose: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.label = label
        # A ResponseCache: plain replies (not streams) are kept and reused.
        self.cache = cache
        self.purpose = purpose  # recorded with cached replies (see ResponseCache)
        self.timeout = timeout
        self.retries = retries
        self.max_wait = max_wait
        self.min_interval = min_interval
        self.rate_limits = dict(rate_limits or {})
        self.max_concurrent = max_concurrent
        self._headers = dict(headers or {})
        if user_agent:
            self._headers["User-Agent"] = user_agent
        if api_key:
            self._headers[auth_header] = (
                f"Bearer {api_key}" if auth_header == "Authorization" else api_key
            )
        self._start_process()
        # Injectable for tests: how to wait (None: time.sleep, looked up when
        # waiting, so a test patching time.sleep is honored), the time, and
        # the jitter's randomness.
        self._sleep: Callable[[float], None] | None = None
        self._clock: Callable[[], float] = time.monotonic
        self._random: Callable[[], float] = random.random

    def __repr__(self) -> str:  # never shows a key
        return f"{type(self).__name__}({self.base_url!r})"

    def url(self, path: str = "") -> str:
        """A path's full URL (full URLs pass through)."""
        if path.startswith(("http://", "https://")):
            return path
        if not path:
            return self.base_url
        return f"{self.base_url}/{path.lstrip('/')}"

    def request(
        self,
        method: str,
        path: str = "",
        *,
        json: Any = None,
        params: Mapping[str, Any] | None = None,
        data: Any = None,
        headers: Mapping[str, str] | None = None,
        expect: Expect = "json",
        stream: bool = False,
        accept_statuses: Collection[int] = (),
        retries: int | None = None,
        use_cache: bool = True,
        purpose: str | None = None,
    ) -> Any:
        """One request, retried as described above. Returns the reply as
        parsed JSON, text, bytes, or (expect="response", for streams) the
        response itself; raises ServiceError with the server's message.

        accept_statuses: error statuses whose replies are returned like
        successes, for protocols that put structured errors in them (MCP's
        JSON-RPC errors arrive with 400).
        retries: this request's retries (None: the client's); 0 for requests
        that mustn't repeat, like calls with side effects.
        use_cache: with a cache, whether this request may be answered from it
        and stored in it (streams never are, nor replies to accept_statuses).
        """
        attempts = self.retries if retries is None else retries
        url = self.url(path)
        key = None
        if self.cache is not None and use_cache and not stream and expect != "response":
            key = self.cache.key(
                method,
                url,
                params=params,
                json=json,
                data=data,
                expect=expect,
            )
            cached = self.cache.get(key)
            if cached is not None:
                return cached
        named = self.label or url  # how errors name the service
        sent_headers = {**self._headers, **(headers or {})}
        host = self._host(url)
        for attempt in range(attempts + 1):
            self._wait_turn(host, named)
            # Only the options in use, by the session's method for the verb
            # (session.post, ...): requests' sessions take them all, and so do
            # stand-ins that take only those a client uses.
            options = {
                key: value
                for key, value in (
                    ("json", json),
                    ("params", params),
                    ("data", data),
                    ("headers", sent_headers),
                    ("stream", stream),
                )
                if value not in (None, {}, False)
            }
            try:
                with host.slots or contextlib.nullcontext():
                    send = getattr(self._session(), method.lower())
                    response = send(url, timeout=self.timeout, **options)
            except (requests.ConnectionError, requests.Timeout) as error:
                if attempt < attempts:
                    self._wait(self._backoff(attempt, None))
                    continue
                raise ServiceError(f"{named}: {type(error).__name__}") from error
            self._heed_rate_headers(host, response)
            if response.status_code < 400 or response.status_code in accept_statuses:
                reply = _read(response, expect, named)
                if key is not None and response.status_code < 400:
                    model = json.get("model") if isinstance(json, Mapping) else None
                    self.cache.put(
                        key,
                        reply,
                        model=model,
                        endpoint=url,
                        purpose=purpose or self.purpose,
                    )
                return reply
            message = response_error(response)
            # Done with it: back to the pool (a stream would otherwise linger).
            close = getattr(response, "close", None)
            if close is not None:
                close()
            if response.status_code in RETRYABLE:
                asked = _retry_after(response)
                # Every request to this host pauses, not just this one: as
                # long as the server asked, else our backoff.
                wait = asked if asked is not None else self._backoff(attempt, None)
                host.pause(self._clock() + wait)
                if asked is not None and asked > self.max_wait:
                    raise ServiceError(
                        f"{named}: HTTP {response.status_code}: the server asked "
                        f"to wait {asked:.0f}s, longer than max_wait "
                        f"({self.max_wait:.0f}s); not retrying sooner",
                        status=response.status_code,
                        retry_after=asked,
                    )
                if attempt < attempts:
                    logger.info(
                        "%s refused (%s); retrying in %.1fs",
                        url,
                        response.status_code,
                        wait,
                    )
                    continue  # _wait_turn waits out the pause
            raise ServiceError(
                f"{named}: HTTP {response.status_code}: {message}",
                status=response.status_code,
            )
        raise AssertionError("unreachable")  # the loop returns or raises

    def pause(self, seconds: float, path: str = "") -> None:
        """Pause every request to this client's host (or a full URL's) for
        `seconds`, from every client and thread in the process: for servers
        that ask in a reply's body rather than its status (Wikimedia's
        maxlag errors come with status 200)."""
        self._host(self.url(path)).pause(self._clock() + seconds)

    def post_json(self, path: str = "", body: Any = None, **options: Any) -> Any:
        """POST a JSON body; the JSON reply (the common case for models)."""
        return self.request("POST", path, json=body, **options)

    # ----------------------------------------------------------- internals

    def _start_process(self) -> None:
        self._local = threading.local()  # one session per thread
        self._adopted: dict[str, _Host] = {}  # hosts given this client's politeness

    def _session(self) -> Any:
        session = getattr(self._local, "session", None)
        if session is None:
            session = self._local.session = requests.Session()
        return session

    def _wait(self, seconds: float) -> None:
        (self._sleep or time.sleep)(seconds)

    def _host(self, url: str) -> _Host:
        """The URL's host, given this client's politeness (once per host)."""
        host = _host_of(url)
        if self._adopted.get(host.name) is not host:  # new, or forgotten since
            host.adopt(self.min_interval, self.rate_limits, self.max_concurrent)
            self._adopted[host.name] = host
        return host

    def _wait_turn(self, host: _Host, named: str) -> None:
        """Wait for this request's turn at its host: any pause the server
        asked for, min_interval, and the budget. A turn further off than
        max_wait fails now (ServiceError with retry_after), rather than
        holding the caller for it or going early."""
        now = self._clock()
        with host.lock:
            paused = host.paused_until - now
        if paused > self.max_wait:
            raise ServiceError(
                f"{named}: the server asked to wait {paused:.0f}s more, longer "
                f"than max_wait ({self.max_wait:.0f}s); not sending sooner",
                retry_after=paused,
            )
        moment = host.reserve(now, self.max_wait)
        if moment - now > self.max_wait:
            raise ServiceError(
                f"{named}: the request budget for {host.name} is spent for "
                f"{moment - now:.0f}s more, longer than max_wait "
                f"({self.max_wait:.0f}s); not sending sooner",
                retry_after=moment - now,
            )
        if moment > now:
            self._wait(moment - now)

    def _heed_rate_headers(self, host: _Host, response: Any) -> None:
        """Pause the host until its reset when its rate-limit headers say no
        requests are left (RateLimit-* or X-RateLimit-*)."""
        until = _rate_reset(response, self._clock())
        if until is not None:
            logger.info(
                "%s: rate limit reached; pausing %.0fs until its reset",
                host.name,
                until - self._clock(),
            )
            host.pause(until)

    def _backoff(self, attempt: int, response: Any) -> float:
        """The wait before retry `attempt`: the server's Retry-After when it
        gives one (seconds, or a date), else 1, 2, 4, ... with up to half
        again as jitter; never over max_wait."""
        asked = _retry_after(response) if response is not None else None
        if asked is None:
            asked = 2.0**attempt * (1.0 + 0.5 * self._random())
        return min(asked, self.max_wait)


def batched(items: Sequence[Item], size: int) -> Iterator[list[Item]]:
    """Items in consecutive batches of at most `size`."""
    if size < 1:
        raise ValueError(f"batch size is at least 1; got {size}")
    for start in range(0, len(items), size):
        yield list(items[start : start + size])


def response_error(response: Any) -> str:
    """The server's error message: from a JSON error body when it holds one
    ({"error": {"message": ...}}, {"error": ...}, {"detail": ...}), else the
    body's text, shortened (an error page, or JSON with no message in it)."""
    try:
        found = _json_message(response.json())
    except ValueError:
        found = None
    return found or (response.text or "").strip()[:300] or "no details"


def error_message(payload: Any) -> str:
    """A JSON error body's message (or the body itself, shortened)."""
    return _json_message(payload) or str(payload)[:300]


def _json_message(payload: Any) -> str | None:
    if isinstance(payload, Mapping):
        error = payload.get("error", payload.get("detail"))
        if isinstance(error, Mapping):
            return str(error.get("message") or error)
        if error:
            return str(error)
    return None


def _read(response: Any, expect: Expect, url: str) -> Any:
    if expect == "response":
        return response
    if expect == "text":
        return response.text
    if expect == "bytes":
        return response.content
    try:
        return response.json()
    except ValueError as error:
        raise ServiceError(f"{url}: the reply wasn't JSON") from error


def _rate_reset(response: Any, now: float) -> float | None:
    """When (on the clock `now` is from) a host's rate limit resets, if its
    headers say no requests are left: RateLimit-Remaining / RateLimit-Reset
    (seconds) or X-RateLimit-Remaining / X-RateLimit-Reset (seconds, or an
    epoch moment). None while requests remain, or without such headers."""
    headers = getattr(response, "headers", None) or {}
    for prefix in ("RateLimit", "X-RateLimit"):
        remaining = headers.get(f"{prefix}-Remaining")
        reset = headers.get(f"{prefix}-Reset")
        if remaining is None or reset is None:
            continue
        try:
            left, seconds = float(remaining), float(reset)
        except ValueError:
            continue
        if left > 0:
            return None
        if seconds > _EPOCH_SECONDS:  # a moment, not a wait
            seconds = seconds - time.time()
        return now + max(0.0, seconds)
    return None


def _retry_after(response: Any) -> float | None:
    """Seconds the server asks to wait (Retry-After: seconds, or an HTTP
    date), or None."""
    value = (getattr(response, "headers", None) or {}).get("Retry-After")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, moment.timestamp() - time.time())
