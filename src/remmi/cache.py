"""A cache of service replies, kept in the project, that limits itself.

    from remmi.cache import ResponseCache

    cache = ResponseCache()  # <project>/.cache/remmi/responses.sqlite
    llm = ChatClient(host, model, cache=cache)
    embedder = MbdrEmbedder(url, cache=cache)

Identical requests (the same method, address, and body, written canonically)
are answered from the cache; anything that changes the answer (model, prompt,
temperature, seed) changes the key. Credentials are never part of a key or an
entry, and only successful replies are kept.

Caches grow and go stale, so this one limits itself and says how it's doing:

* Entries unused for max_age_days are dropped, and past max_size the least
  recently used go first.
* The first time a process uses a cache, it logs the cache's size, entries,
  and ages (a warning when it's near its size limit).
* version= is part of every key: changing it (after a model update, say)
  makes every older entry unreachable at once; they then age out.
* Entries record which model and address produced them, so clear(model=...)
  removes just those; `python -m remmi.cache info` and `clear` do the same
  from a shell.

One SQLite file, safe for several threads and processes at once.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
import zlib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .processes import PerProcess

logger = logging.getLogger("remmi")

DEFAULT_MAX_SIZE = 2_000_000_000  # bytes, of stored replies
DEFAULT_MAX_AGE_DAYS = 30.0
WARN_AT = 0.8  # of max_size: the first-use note becomes a warning
PRUNE_EVERY = 500  # stores between checks of the limits
_CHUNK = 500  # keys per query, under SQLite's limit on parameters

_announced: set[str] = set()  # caches this process has reported on
_announcing = threading.Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    key TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    value BLOB NOT NULL,
    size INTEGER NOT NULL,
    model TEXT,
    endpoint TEXT,
    created REAL NOT NULL,
    used REAL NOT NULL,
    purpose TEXT,
    owner TEXT
);
CREATE INDEX IF NOT EXISTS entries_used ON entries (used);
CREATE INDEX IF NOT EXISTS entries_model ON entries (model);
"""
# Columns added since the table's first version: added to older files when
# they're opened (their entries read as untagged).
_ADDED_COLUMNS = (("purpose", "TEXT"), ("owner", "TEXT"))
_LATER_INDEXES = """
CREATE INDEX IF NOT EXISTS entries_purpose ON entries (purpose);
CREATE INDEX IF NOT EXISTS entries_owner ON entries (owner);
"""


def project_root(start: str | Path | None = None) -> Path:
    """The project a program runs in: the nearest folder, from `start` (the
    working folder) upward, holding pyproject.toml or .git; else `start`."""
    here = Path(start or Path.cwd()).resolve()
    for folder in (here, *here.parents):
        if (folder / "pyproject.toml").exists() or (folder / ".git").exists():
            return folder
    return here


def default_path() -> Path:
    """Where a cache lives unless told otherwise: in the project's own
    .cache folder, never in a user's home."""
    return project_root() / ".cache" / "remmi" / "responses.sqlite"


@dataclass(frozen=True)
class CacheStats:
    """What a cache holds: its file's size on disk, the replies' total size,
    the entry count, and how long since its least and most recently used
    entries were used (seconds; None when empty), and entries per model, per
    purpose (with their size), and per owner."""

    path: Path
    file_size: int
    stored_size: int
    entries: int
    oldest_use: float | None
    newest_use: float | None
    models: dict[str, int]
    purposes: dict[str, tuple[int, int]] = field(default_factory=dict)  # count, size
    owners: dict[str, int] = field(default_factory=dict)

    def describe(self, cache: ResponseCache | None = None) -> str:
        """One line, for logs and the command line."""
        if not self.entries:
            text = f"remmi cache {self.path}: empty"
        else:
            text = (
                f"remmi cache {self.path}: {_size(self.file_size)} in "
                f"{self.entries:,} entries, least recently used "
                f"{_age(self.oldest_use)} ago"
            )
        if cache is not None:
            text += (
                f" (limits: {_size(cache.max_size)}, "
                f"{cache.max_age_days:g} days unused)"
            )
        return text


class ResponseCache(PerProcess):
    """Replies by request, in one SQLite file (see the module's notes).

    path: the file (default: <project>/.cache/remmi/responses.sqlite).
    version: part of every key; change it to retire every older entry.
    max_size: the replies' total size kept, in bytes (least recently used
    dropped first). max_age_days: entries unused this long are dropped.
    owner: who this cache's entries are recorded as written by (None:
    nobody), for clearing and accounting in a cache shared between people.
    Entries also record their purpose ("chunking", "claims", ...), as the
    clients writing them say. Neither is part of a key: the same request
    gets the same reply, whoever asks and why.
    """

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        version: str = "",
        max_size: int = DEFAULT_MAX_SIZE,
        max_age_days: float = DEFAULT_MAX_AGE_DAYS,
        owner: str | None = None,
    ) -> None:
        self.path = Path(path) if path is not None else default_path()
        self.owner = owner
        self.version = version
        self.max_size = max_size
        self.max_age_days = max_age_days
        self.hits = 0
        self.misses = 0
        self._stores = 0
        self._start_process()
        self._clock = time.time  # injectable, for tests

    # This process's own: a connection per thread, and the lock for counts.
    _per_process = ("_local", "_lock")

    def _start_process(self) -> None:
        self._local = threading.local()  # a connection per thread
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return f"ResponseCache({str(self.path)!r}, version={self.version!r})"

    # ---------------------------------------------------------------- keys

    def key(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        data: bytes | str | None = None,
        expect: str = "json",
    ) -> str:
        """A request's key: a digest of everything that shapes its reply
        (and this cache's version), never its headers or credentials."""
        if isinstance(data, str):
            data = data.encode("utf-8")
        described = [
            self.version,
            method.upper(),
            url,
            sorted((params or {}).items()),
            json,
            hashlib.sha256(data).hexdigest() if data is not None else None,
            expect,
        ]
        return digest(described)

    # ------------------------------------------------------- read and write

    def get(self, key: str) -> Any | None:
        """The reply stored under key, or None."""
        return self.get_many([key]).get(key)

    def get_many(self, keys: Iterable[str]) -> dict[str, Any]:
        """The replies stored under any of the keys, by key."""
        self._announce()
        wanted = list(dict.fromkeys(keys))
        found: dict[str, Any] = {}
        connection = self._connection()
        for start in range(0, len(wanted), _CHUNK):
            chunk = wanted[start : start + _CHUNK]
            marks = ",".join("?" * len(chunk))
            rows = connection.execute(
                f"SELECT key, kind, value FROM entries WHERE key IN ({marks})",
                chunk,
            ).fetchall()
            for key, kind, value in rows:
                found[key] = _decoded(kind, value)
            if rows:
                used = ",".join("?" * len(rows))  # only the keys found
                with connection:
                    connection.execute(
                        f"UPDATE entries SET used = ? WHERE key IN ({used})",
                        [self._clock(), *[row[0] for row in rows]],
                    )
        self.hits += len(found)
        self.misses += len(wanted) - len(found)
        return found

    def put(
        self,
        key: str,
        value: Any,
        *,
        model: str | None = None,
        endpoint: str | None = None,
        purpose: str | None = None,
    ) -> None:
        """Store a reply: JSON-ready data, text, or bytes; purpose: what the
        request was for ("embedding", "claims", ...)."""
        self.put_many({key: value}, model=model, endpoint=endpoint, purpose=purpose)

    def put_many(
        self,
        entries: Mapping[str, Any],
        *,
        model: str | None = None,
        endpoint: str | None = None,
        purpose: str | None = None,
    ) -> None:
        """Store several replies at once, all from one model and address, for
        one purpose."""
        self._announce()
        now = self._clock()
        rows = []
        for key, value in entries.items():
            kind, blob = _encoded(value)
            rows.append(
                (
                    key,
                    kind,
                    blob,
                    len(blob),
                    model,
                    endpoint,
                    now,
                    now,
                    purpose,
                    self.owner,
                ),
            )
        connection = self._connection()
        with connection:
            connection.executemany(
                "INSERT OR REPLACE INTO entries (key, kind, value, size, model, "
                "endpoint, created, used, purpose, owner) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
        with self._lock:
            self._stores += len(rows)
            due = self._stores >= PRUNE_EVERY
            if due:
                self._stores = 0
        if due:
            self.prune()

    # ---------------------------------------------------------- upkeep

    def prune(self) -> int:
        """Apply the limits now: drop entries unused for max_age_days, then
        the least recently used until the total is within max_size (to 90%
        of it, so pruning isn't needed again right away). Returns how many
        were dropped."""
        connection = self._connection()
        cutoff = self._clock() - self.max_age_days * 86400
        with connection:
            dropped = connection.execute(
                "DELETE FROM entries WHERE used < ?",
                (cutoff,),
            ).rowcount
            total = connection.execute(
                "SELECT COALESCE(SUM(size), 0) FROM entries",
            ).fetchone()[0]
            if total > self.max_size:
                target = int(self.max_size * 0.9)
                for key, size in connection.execute(
                    "SELECT key, size FROM entries ORDER BY used",
                ).fetchall():
                    if total <= target:
                        break
                    connection.execute("DELETE FROM entries WHERE key = ?", (key,))
                    total -= size
                    dropped += 1
        if dropped:
            connection.execute("PRAGMA incremental_vacuum")  # give space back
            logger.info("remmi cache %s: %d entries dropped", self.path, dropped)
        return dropped

    def clear(
        self,
        *,
        model: str | None = None,
        endpoint: str | None = None,
        purpose: str | None = None,
        owner: str | None = None,
    ) -> int:
        """Remove entries: those matching every selection given (a model, an
        address, a purpose, an owner), or with none, all; then shrink the
        file. Returns how many were removed."""
        connection = self._connection()
        conditions, values = [], []
        for column, value in (
            ("model", model),
            ("endpoint", endpoint),
            ("purpose", purpose),
            ("owner", owner),
        ):
            if value is not None:
                conditions.append(f"{column} = ?")
                values.append(value)
        where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        with connection:
            removed = connection.execute(
                f"DELETE FROM entries{where}",
                values,
            ).rowcount
        connection.execute("VACUUM")
        logger.info("remmi cache %s: %d entries cleared", self.path, removed)
        return removed

    def stats(self) -> CacheStats:
        """What the cache holds now."""
        connection = self._connection()
        entries, stored, oldest, newest = connection.execute(
            "SELECT COUNT(*), COALESCE(SUM(size), 0), MIN(used), MAX(used) "
            "FROM entries",
        ).fetchone()
        models = dict(
            connection.execute(
                "SELECT COALESCE(model, '(none)'), COUNT(*) FROM entries "
                "GROUP BY model ORDER BY COUNT(*) DESC",
            ).fetchall(),
        )
        purposes = {
            purpose: (count, size)
            for purpose, count, size in connection.execute(
                "SELECT COALESCE(purpose, '(untagged)'), COUNT(*), SUM(size) "
                "FROM entries GROUP BY purpose ORDER BY SUM(size) DESC",
            ).fetchall()
        }
        owners = dict(
            connection.execute(
                "SELECT COALESCE(owner, '(none)'), COUNT(*) FROM entries "
                "GROUP BY owner ORDER BY COUNT(*) DESC",
            ).fetchall(),
        )
        now = self._clock()
        on_disk = sum(
            file.stat().st_size
            for file in self.path.parent.glob(self.path.name + "*")
            if file.is_file()
        )
        return CacheStats(
            path=self.path,
            file_size=on_disk,
            stored_size=stored,
            entries=entries,
            oldest_use=None if oldest is None else now - oldest,
            newest_use=None if newest is None else now - newest,
            models=models,
            purposes=purposes,
            owners=owners,
        )

    # ---------------------------------------------------------- inside

    def _connection(self) -> sqlite3.Connection:
        """This thread's connection (SQLite's aren't shared between threads),
        reopened in a forked process (nor between processes)."""
        connection = getattr(self._local, "connection", None)
        if connection is None or self._local.pid != os.getpid():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self.path, timeout=30.0)
            connection.execute("PRAGMA auto_vacuum = INCREMENTAL")  # new files
            connection.execute("PRAGMA journal_mode = WAL")  # readers don't wait
            connection.executescript(_SCHEMA)
            described = connection.execute("PRAGMA table_info(entries)")
            columns = {row[1] for row in described}
            with connection:
                for name, kind in _ADDED_COLUMNS:
                    if name not in columns:  # a file from an earlier remmi
                        added = f"ALTER TABLE entries ADD COLUMN {name} {kind}"
                        connection.execute(added)
            connection.executescript(_LATER_INDEXES)
            self._local.connection, self._local.pid = connection, os.getpid()
        return connection

    def _announce(self) -> None:
        """Once per process and file: what the cache holds, and its limits."""
        name = str(self.path.resolve())  # the same name before and after creation
        with _announcing:
            if name in _announced:
                return
            _announced.add(name)
        stats = self.stats()
        near = stats.stored_size >= WARN_AT * self.max_size
        (logger.warning if near else logger.info)(
            "%s%s; `python -m remmi.cache info` for more, `clear` to empty it",
            stats.describe(self),
            " (near its size limit)" if near else "",
        )


class TimedReplies:
    """Replies kept in a ResponseCache for as long as their data stays
    current (each request its own max_age), so a service is asked again only
    once its answer may have changed. ResponseCache alone keeps a reply until
    it goes unused; this also retires it by age, as catalogs and registries
    that update on a schedule (CelesTrak, Space-Track, ROR) call for.

    name: the service, recorded with each entry (its endpoint). kind: part of
    every key, so two services' replies to one address never mix. purpose:
    recorded with each entry, for accounting."""

    def __init__(
        self,
        cache: Any,
        name: str,
        *,
        kind: str = "catalog",
        purpose: str = "space catalog",
    ) -> None:
        self.cache = cache
        self.name = name
        self.kind = kind
        self.purpose = purpose
        self.clock: Callable[[], float] = time.time  # injectable, for tests

    def get(self, address: str, max_age: float, fetch: Callable[[], str]) -> str:
        """The reply to address: cached if stored within max_age seconds,
        else fetch()'s, stored. Without a cache (or max_age <= 0), fetch()'s."""
        if self.cache is None or max_age <= 0:
            return fetch()
        key = self.cache.key("GET", address, expect=self.kind)
        entry = self.cache.get(key)
        if entry is not None and entry.get("stored", 0) >= self.clock() - max_age:
            return entry["text"]
        text = fetch()
        self.cache.put(
            key,
            {"stored": self.clock(), "text": text},
            endpoint=self.name,
            purpose=self.purpose,
        )
        return text


# ------------------------------------------------------------ encoding


def digest(value: Any) -> str:
    """A SHA-256 digest of JSON-ready data, written canonically (sorted
    keys, no spacing), so equal data always gives the same digest."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _encoded(value: Any) -> tuple[str, bytes]:
    if isinstance(value, bytes):
        return "bytes", zlib.compress(value)
    if isinstance(value, str):
        return "text", zlib.compress(value.encode("utf-8"))
    return "json", zlib.compress(json.dumps(value, separators=(",", ":")).encode())


def _decoded(kind: str, blob: bytes) -> Any:
    raw = zlib.decompress(blob)
    if kind == "bytes":
        return raw
    if kind == "text":
        return raw.decode("utf-8")
    return json.loads(raw)


def _size(size: float) -> str:
    for unit, scale in (("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if size >= scale:
            return f"{size / scale:.1f} {unit}"
    return f"{int(size)} B"


def _age(seconds: float | None) -> str:
    if seconds is None:
        return "never"
    for unit, scale in (("days", 86400), ("hours", 3600), ("minutes", 60)):
        if seconds >= scale:
            return f"{seconds / scale:.0f} {unit}"
    return f"{seconds:.0f} seconds"


# --------------------------------------------------------- command line


def main(arguments: list[str] | None = None) -> int:
    """python -m remmi.cache info | clear | prune [--path P] [--model M]."""
    parser = argparse.ArgumentParser(
        prog="python -m remmi.cache",
        description="Inspect, prune, or clear a remmi response cache.",
    )
    parser.add_argument("action", choices=("info", "clear", "prune"))
    parser.add_argument("--path", help="the cache file (default: this project's)")
    parser.add_argument("--model", help="clear: only this model's entries")
    parser.add_argument("--endpoint", help="clear: only this address's entries")
    parser.add_argument("--purpose", help="clear: only entries for this purpose")
    parser.add_argument("--owner", help="clear: only this owner's entries")
    parser.add_argument("--max-age-days", type=float, default=DEFAULT_MAX_AGE_DAYS)
    parser.add_argument("--max-size", type=int, default=DEFAULT_MAX_SIZE)
    options = parser.parse_args(arguments)
    cache = ResponseCache(
        options.path,
        max_size=options.max_size,
        max_age_days=options.max_age_days,
    )
    if not cache.path.exists():
        print(f"no cache at {cache.path}")
        return 0
    if options.action == "clear":
        removed = cache.clear(
            model=options.model,
            endpoint=options.endpoint,
            purpose=options.purpose,
            owner=options.owner,
        )
        print(f"removed {removed:,} entries from {cache.path}")
    elif options.action == "prune":
        print(f"dropped {cache.prune():,} entries from {cache.path}")
    stats = cache.stats()
    print(stats.describe(cache))
    if stats.entries:
        print(f"  replies stored: {_size(stats.stored_size)}")
        print(f"  most recently used: {_age(stats.newest_use)} ago")
        print("  by purpose:")
        for purpose, (count, size) in stats.purposes.items():
            print(f"    {purpose}: {count:,} entries, {_size(size)}")
        print("  by model:")
        for model, count in stats.models.items():
            print(f"    {model}: {count:,} entries")
        if set(stats.owners) != {"(none)"}:
            print("  by owner:")
            for owner, count in stats.owners.items():
                print(f"    {owner}: {count:,} entries")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
