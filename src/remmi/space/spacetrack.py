"""Space-Track: the US Space Force's public catalog of tracked objects, with
an account: catalog records (SATCAT), current and historical orbital
elements (GP, GP_History), decay and reentry predictions (Decay, TIP), and
any other class through query().

    space_track = SpaceTrackClient(
        identity=settings.spacetrack_identity,
        password=settings.spacetrack_password,
        cache=ResponseCache(),
    )
    space_track.gp([25544])                                # latest elements
    space_track.gp_history(25544, "2026-01-01", "2026-02-01")
    space_track.query("launch_site")                       # any class
    pulled = space_track.pull([25544])                     # records as entities

Credentials are passed in, as for remmi's ChatClient (an app reads them from
its settings); the password is never logged, shown in repr, or part of a cache
key. The client logs in on first use and again when its session expires.

Space-Track's limits, kept: fewer than 30 requests a minute and 300 an hour
(an account going over is suspended), so remmi allows 25 and 250, waiting
within a minute and refusing past max_wait (ServiceError with retry_after)
rather than hold a caller for an hour. Requests go one at a time, on one
session. Replies are kept as long as their data stays current: latest
elements an hour, the catalog a day, history for periods already over for good.
"""

from __future__ import annotations

import datetime
import threading
from collections.abc import Sequence
from typing import Any
from urllib.parse import quote

import requests

from ..client import ServiceClient, ServiceError
from ..processes import PerProcess
from .common import (
    COUNTRY,
    SITE,
    SatcatSource,
    TimedReplies,
    as_list,
    csv_records,
    frame,
)

BASE = "https://www.space-track.org"
RATE_LIMITS = {60: 25, 3600: 250}  # under Space-Track's 30 a minute and 300 an hour
BATCH = 100  # NORAD numbers per query

HOUR, DAY = 3600.0, 86400.0
FOREVER = 3650 * DAY  # history for a period already over never changes
MAX_AGES = {
    "gp": HOUR,
    "satcat": DAY,
    "decay": HOUR,
    "tip": HOUR,
    "boxscore": 30 * DAY,
    "launch_site": 30 * DAY,
}


class SpaceTrackClient(SatcatSource, PerProcess):
    """Space-Track's API (see the module's notes).

    identity, password: the account's. user_agent: your tool and how to
    reach you. cache: a remmi ResponseCache, keeping replies as long as their
    data stays current. max_wait: the longest to wait for a turn within the
    budget (past it, requests fail with retry_after). timeout: as for remmi's
    ServiceClient."""

    name = "spacetrack"

    def __init__(
        self,
        *,
        identity: str,
        password: str,
        user_agent: str | None = None,
        cache: Any = None,
        max_age: float = DAY,
        timeout: tuple[float, float] = (10.0, 180.0),
        max_wait: float = 120.0,
        base: str = BASE,
    ) -> None:
        if not identity or not password:
            raise ValueError("Space-Track needs an account: identity and password")
        super().__init__(cache=cache, max_age=max_age)
        self._identity = identity
        self._password = password  # never logged, shown, or cached
        self._client = ServiceClient(
            base,
            user_agent=user_agent,
            retries=2,
            timeout=timeout,
            max_wait=max_wait,
            rate_limits=RATE_LIMITS,
            max_concurrent=1,
            label="Space-Track",
        )
        self._start_process()
        self._replies = TimedReplies(cache, self.name)

    # This process's own: its session (its cookie is the login: a copy in
    # another process logs in again), and the lock around logging in.
    _per_process = ("_session", "_login_lock", "_logged_in")

    def _start_process(self) -> None:
        # One session (its cookie is the login) for every thread.
        self._session = requests.Session()
        self._client._session = lambda: self._session
        self._login_lock = threading.Lock()
        self._logged_in = False

    def __repr__(self) -> str:  # never the password
        return (
            f"SpaceTrackClient({self._client.base_url!r}, identity={self._identity!r})"
        )

    def __enter__(self) -> SpaceTrackClient:
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    def close(self) -> None:
        """Log out (if logged in)."""
        if self._logged_in:
            try:
                self._client.request(
                    "GET", "/ajaxauth/logout", expect="text", use_cache=False
                )
            except ServiceError:
                pass  # logging out is a courtesy
            self._logged_in = False

    # ----------------------------------------------------------- classes

    def query(
        self,
        class_: str,
        *,
        orderby: str | None = None,
        limit: int | None = None,
        controller: str = "basicspacedata",
        max_age: float | None = None,
        **predicates: Any,
    ) -> Any:
        """Any class's rows as a DataFrame. predicates: field=value, written
        as Space-Track writes them ("NORAD_CAT_ID", or lowercase), values as
        strings in its syntax (">now-30", "1--100", "~~ISS", "<>null-val") or
        Python values: a list for several (25544, 25545), None for null,
        dates as dates. orderby: "EPOCH desc". max_age: how long the reply
        stays current (default by class: an hour for elements, a day for the
        catalog)."""
        return frame(
            self._rows(
                class_,
                orderby=orderby,
                limit=limit,
                controller=controller,
                max_age=max_age,
                **predicates,
            ),
        )

    def satcat(self, norad_ids: Any = None, **predicates: Any) -> Any:
        """Catalog records (SATNAME, INTLDES, COUNTRY, LAUNCH, SITE, ...)."""
        return frame(self._by_number("satcat", norad_ids, predicates))

    def gp(self, norad_ids: Any = None, **predicates: Any) -> Any:
        """The latest GP elements (OMM fields) of each object asked for, or
        matching the predicates (DECAY_DATE=None, EPOCH=">now-30": objects
        still in orbit, with elements from the last 30 days)."""
        return frame(self._by_number("gp", norad_ids, predicates))

    def gp_history(
        self,
        norad_ids: Any,
        start: datetime.date | str,
        end: datetime.date | str,
        **predicates: Any,
    ) -> Any:
        """Every GP element set of the objects with an epoch from start to
        end, oldest first. A period already over is kept for good; one
        reaching today, for an hour."""
        over = _as_date(end) < datetime.datetime.now(datetime.UTC).date()
        return frame(
            self._by_number(
                "gp_history",
                norad_ids,
                {**predicates, "EPOCH": f"{_text(start)}--{_text(end)}"},
                orderby="EPOCH asc",
                max_age=FOREVER if over else HOUR,
            ),
        )

    def decay(self, norad_ids: Any = None, **predicates: Any) -> Any:
        """Decay predictions and records (DECAY_EPOCH, SOURCE, ...)."""
        return frame(self._by_number("decay", norad_ids, predicates))

    def tip(self, norad_ids: Any = None, **predicates: Any) -> Any:
        """Tracking and impact predictions for reentering objects."""
        return frame(self._by_number("tip", norad_ids, predicates))

    # ----------------------------------------------------------- as a source

    def satcat_records(self, numbers: Sequence[int]) -> list[dict[str, str]]:
        return self._by_number("satcat", list(numbers), {})

    def place_names(self) -> dict[str, str]:
        """Owners' names (from the boxscore class) and launch sites' (from
        launch_site), by their IRIs; each table fetched at most monthly."""
        names = {}
        for row in self._rows("boxscore"):
            if row.get("SPADOC_CD") and row.get("COUNTRY"):
                names[COUNTRY + row["SPADOC_CD"]] = row["COUNTRY"]
        for row in self._rows("launch_site"):
            if row.get("SITE_CODE") and row.get("LAUNCH_SITE"):
                names[SITE + row["SITE_CODE"]] = row["LAUNCH_SITE"]
        return names

    # ----------------------------------------------------------- requests

    def _by_number(
        self,
        class_: str,
        norad_ids: Any,
        predicates: dict[str, Any],
        **options: Any,
    ) -> list[dict[str, str]]:
        """Rows for NORAD numbers (100 per query) and predicates."""
        numbers = [int(number) for number in as_list(norad_ids)]
        if not numbers:
            return self._rows(class_, **options, **predicates)
        rows: list[dict[str, str]] = []
        for start in range(0, len(numbers), BATCH):
            rows += self._rows(
                class_,
                **options,
                **{**predicates, "NORAD_CAT_ID": numbers[start : start + BATCH]},
            )
        return rows

    def _rows(
        self,
        class_: str,
        *,
        orderby: str | None = None,
        limit: int | None = None,
        controller: str = "basicspacedata",
        max_age: float | None = None,
        **predicates: Any,
    ) -> list[dict[str, str]]:
        path = query_path(
            class_,
            predicates,
            orderby=orderby,
            limit=limit,
            controller=controller,
        )
        age = MAX_AGES.get(class_.lower(), HOUR) if max_age is None else max_age
        return csv_records(
            self._replies.get(self._client.url(path), age, lambda: self._get(path)),
        )

    def _get(self, path: str) -> str:
        """A query's reply, logging in first if needed, and once more if the
        session has expired."""
        self._login()
        try:
            reply = self._client.request("GET", path, expect="text", use_cache=False)
        except ServiceError as error:
            if error.status != 401:
                raise
            self._logged_in = False  # the session expired: once more
            self._login()
            reply = self._client.request("GET", path, expect="text", use_cache=False)
        if reply.lstrip().startswith("{") and '"error"' in reply[:200].lower():
            raise ServiceError(f"Space-Track: {reply.strip()[:300]}")  # not cached
        return reply

    def _login(self) -> None:
        with self._login_lock:
            if self._logged_in:
                return
            reply = self._client.request(
                "POST",
                "/ajaxauth/login",
                data={"identity": self._identity, "password": self._password},
                expect="text",
                use_cache=False,
            )
            if "failed" in reply.lower():
                raise ServiceError(
                    "Space-Track: login failed (check the identity and password)",
                )
            self._logged_in = True


def query_path(
    class_: str,
    predicates: dict[str, Any],
    *,
    orderby: str | None = None,
    limit: int | None = None,
    controller: str = "basicspacedata",
) -> str:
    """A query's path: /basicspacedata/query/class/gp/NORAD_CAT_ID/25544,
    25545/orderby/EPOCH desc/limit/1/format/csv/emptyresult/show, each part
    percent-encoded."""
    parts = [controller, "query", "class", class_.lower()]
    for field, value in predicates.items():
        parts += [field.upper(), _predicate(value)]
    if orderby:
        parts += ["orderby", orderby]
    if limit is not None:
        parts += ["limit", str(int(limit))]
    parts += ["format", "csv", "emptyresult", "show"]
    return "/" + "/".join(quote(str(part), safe=",-.~^:") for part in parts)


def _predicate(value: Any) -> str:
    """A predicate's value in Space-Track's syntax."""
    if value is None:
        return "null-val"
    if isinstance(value, (list, tuple, set)):
        return ",".join(_predicate(item) for item in value)
    return _text(value)


def _text(value: Any) -> str:
    if isinstance(value, datetime.datetime):
        return value.strftime("%Y-%m-%dT%H:%M:%S")
    if isinstance(value, datetime.date):
        return value.isoformat()
    return str(value)


def _as_date(value: datetime.date | str) -> datetime.date:
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    return datetime.date.fromisoformat(str(value)[:10])
