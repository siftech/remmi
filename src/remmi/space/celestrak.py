"""CelesTrak: current orbital elements (GP, as OMM) and the satellite
catalog, without an account.

    celestrak = CelesTrakClient(cache=ResponseCache())
    celestrak.gp(norad_ids=[25544])        # the ISS's current elements
    celestrak.gp(group="stations")         # a group's
    celestrak.satcat(intdes="1998-067")    # a launch's objects
    pulled = celestrak.pull([25544])       # catalog records as entities

CelesTrak's usage policy, followed:
* GP data changes every 2 hours, the catalog once or twice a day: replies are
  kept that long (with cache=), and CelesTrak refuses repeats within an
  update with a 403 anyway.
* Anything but 200 stops the request, without retrying (repeating a 403 or
  404 changes nothing, and many errors get an address blocked); a 500 or 503
  also pauses every request to CelesTrak for 15 minutes, as it asks.
* CSV, which is a third the size of JSON.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from urllib.parse import urlencode

from ..client import ServiceClient, ServiceError
from .common import SatcatSource, TimedReplies, as_list, csv_records, frame, selector

BASE = "https://celestrak.org"
GP_MAX_AGE = 2 * 3600  # GP data updates every 2 hours
SATCAT_MAX_AGE = 12 * 3600  # the catalog, once or twice a day
SERVER_ERROR_PAUSE = 15 * 60  # "stop all queries for at least 15 minutes"


class CelesTrakClient(SatcatSource):
    """CelesTrak's GP data and catalog (see the module's notes).

    user_agent: your tool and how to reach you (optional, but kind). cache:
    a remmi ResponseCache: replies are kept for as long as CelesTrak's data
    stays current. timeout, max_wait: as for remmi's ServiceClient."""

    name = "celestrak"

    def __init__(
        self,
        *,
        user_agent: str | None = None,
        cache: Any = None,
        max_age: float = SATCAT_MAX_AGE,
        timeout: tuple[float, float] = (10.0, 120.0),
        max_wait: float = 120.0,
        base: str = BASE,
    ) -> None:
        super().__init__(cache=cache, max_age=max_age)
        self._client = ServiceClient(
            base,
            user_agent=user_agent,
            retries=0,  # CelesTrak: stop on anything but 200, never repeat
            timeout=timeout,
            max_wait=max_wait,
            max_concurrent=1,
            label="CelesTrak",
        )
        self._replies = TimedReplies(cache, self.name)

    def __repr__(self) -> str:
        return f"CelesTrakClient({self._client.base_url!r})"

    def gp(
        self,
        norad_ids: Any = None,
        *,
        group: str | None = None,
        name: str | None = None,
        intdes: str | None = None,
        special: str | None = None,
    ) -> Any:
        """Current GP elements (OMM fields: EPOCH, MEAN_MOTION, ...) as a
        DataFrame, for one selector: NORAD numbers (a request each), a group
        ("stations", "active"), part of a name, a launch ("1998-067"), or a
        special set ("GPZ", "DECAYING")."""
        return frame(
            self._records(
                "/NORAD/elements/gp.php",
                GP_MAX_AGE,
                norad_ids=norad_ids,
                group=group,
                name=name,
                intdes=intdes,
                special=special,
            ),
        )

    def satcat(
        self,
        norad_ids: Any = None,
        *,
        group: str | None = None,
        name: str | None = None,
        intdes: str | None = None,
        special: str | None = None,
    ) -> Any:
        """Catalog records (OBJECT_NAME, OBJECT_ID, OWNER, LAUNCH_DATE, ...)
        as a DataFrame, for one selector (as gp's)."""
        return frame(
            self._records(
                "/satcat/records.php",
                SATCAT_MAX_AGE,
                norad_ids=norad_ids,
                group=group,
                name=name,
                intdes=intdes,
                special=special,
            ),
        )

    def satcat_records(self, numbers: Sequence[int]) -> list[dict[str, str]]:
        return self._records("/satcat/records.php", SATCAT_MAX_AGE, norad_ids=numbers)

    def _records(
        self, path: str, max_age: float, **selectors: Any
    ) -> list[dict[str, str]]:
        """Rows for one selector: NORAD numbers one request each (CelesTrak
        takes one per request), anything else one request."""
        kind, value = selector(**selectors)
        if kind == "norad_ids":
            rows: list[dict[str, str]] = []
            for number in as_list(value):
                rows += csv_records(
                    self._get(path, {"CATNR": str(int(number))}, max_age)
                )
            return rows
        query = {
            "group": "GROUP",
            "name": "NAME",
            "intdes": "INTDES",
            "special": "SPECIAL",
        }
        return csv_records(self._get(path, {query[kind]: value}, max_age))

    def _get(self, path: str, params: dict[str, str], max_age: float) -> str:
        params = {**params, "FORMAT": "csv"}
        address = f"{self._client.url(path)}?{urlencode(params)}"

        def fetch() -> str:
            try:
                reply = self._client.request(
                    "GET",
                    path,
                    params=params,
                    expect="text",
                    use_cache=False,
                )
            except ServiceError as error:
                if error.status is not None and error.status >= 500:
                    # CelesTrak asks for 15 minutes' rest after a server error.
                    self._client.pause(SERVER_ERROR_PAUSE)
                raise
            first = reply.strip().splitlines()[0] if reply.strip() else ""
            if first and "," not in first:  # a message, not CSV
                if first.lower().startswith("no ") and "found" in first.lower():
                    return ""  # nothing matches: an answer, cached as one
                raise ServiceError(f"CelesTrak: {first[:200]}")  # not cached
            return reply

        return self._replies.get(address, max_age, fetch)
