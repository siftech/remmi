"""Objects that can be copied into another process (pickled: a background
job, a worker a server spawns), each copy starting with its own threads'
things.

A client keeps some things for this process alone: a session per thread, a
lock, a database connection. They can't be pickled, and a copy in another
process shouldn't share them anyway. A class listing them in _per_process
leaves them out of its pickle and makes them afresh, in _start_process, when
a copy is unpickled (and in __init__, so there's one place that makes them):

    class Client(PerProcess):
        _per_process = ("_local", "_lock")

        def __init__(self, url):
            self.url = url
            self._start_process()

        def _start_process(self):
            self._local = threading.local()
            self._lock = threading.Lock()

Everything else (addresses, settings, the cache it shares, which reopens its
own connection) is pickled as usual, so the copy works the same.
"""

from __future__ import annotations

from typing import Any, ClassVar


class PerProcess:
    """A base for objects whose _per_process attributes are this process's
    own: left out of a pickle, and made afresh by _start_process() when a
    copy is unpickled."""

    _per_process: ClassVar[tuple[str, ...]] = ()

    def __getstate__(self) -> dict[str, Any]:
        state = dict(self.__dict__)
        for name in self._per_process:
            state.pop(name, None)
        return state

    def __setstate__(self, state: dict[str, Any]) -> None:
        self.__dict__.update(state)
        self._start_process()

    def _start_process(self) -> None:
        """Make this process's own attributes (those in _per_process)."""
