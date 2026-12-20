"""Clients copied into another process (pickled: a background job, a spawned
worker) start with their own sessions, locks, and connections, and work as
the originals do."""

import pickle
import threading

from remmi.cache import ResponseCache
from remmi.chat import ChatClient
from remmi.client import ServiceClient
from remmi.mcp import McpClient
from remmi.processes import PerProcess
from remmi.robots import RobotsRules


def copied(thing):
    """A copy, as another process would get it."""
    return pickle.loads(pickle.dumps(thing))


class Counter(PerProcess):
    """As a client would: a lock of this process's own."""

    _per_process = ("_lock",)

    def __init__(self, start):
        self.count = start
        self._start_process()

    def _start_process(self):
        self._lock = threading.Lock()


def test_a_per_process_class_leaves_its_own_out_and_makes_them_again():
    original = Counter(3)
    assert "_lock" not in original.__getstate__()
    copy = copied(original)
    assert copy.count == 3 and copy._lock is not original._lock
    with copy._lock:  # a lock of its own, ready
        pass


def test_a_response_cache_copy_shares_the_file_not_the_connections(tmp_path):
    cache = ResponseCache(tmp_path / "responses.sqlite")
    key = cache.key("POST", "http://localhost:9000/embed", json={"q": 1})
    cache.put(key, {"answer": 42})
    copy = copied(cache)
    assert copy.path == cache.path
    assert copy._local is not cache._local and copy._lock is not cache._lock
    assert copy.get(key) == {"answer": 42}  # the same file, reopened


def test_a_chat_client_copy_sends_through_its_own_sessions(tmp_path):
    cache = ResponseCache(tmp_path / "responses.sqlite")
    client = ChatClient("http://localhost:8000", "a-model", api_key="k", cache=cache)
    copy = copied(client)
    assert (copy.url, copy.model) == (client.url, client.model)
    assert copy.cache.path == cache.path
    assert copy._service is not client._service
    # Its machinery sends through the copy's own sessions.
    assert copy._service._session() is copy._session()
    assert copy._session() is not client._session()


def test_a_service_client_copy_starts_with_its_own_hosts_and_sessions():
    client = ServiceClient(label="a service", timeout=5)
    client._session()  # this thread's session, made
    copy = copied(client)
    assert copy.timeout == 5 and copy._adopted == {}
    assert copy._session() is not client._session()


def test_an_mcp_client_copy_numbers_its_own_requests():
    client = McpClient("http://localhost:9000/mcp")
    next(client._ids)
    copy = copied(client)
    assert next(copy._ids) == 1
    assert copy.url == client.url


def test_robots_rules_keep_what_they_read_and_lock_afresh():
    rules = RobotsRules(ServiceClient(label="robots"), "remmi-test")
    rules._rules["https://example.org"] = None  # read: no robots.txt
    copy = copied(rules)
    assert copy._rules == {"https://example.org": None}
    assert copy._lock is not rules._lock
