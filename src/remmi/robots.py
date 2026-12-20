"""robots.txt, read once per host and obeyed, for remmi's crawling clients
(linked data, news articles)."""

from __future__ import annotations

import threading
import urllib.robotparser
from typing import Any
from urllib.parse import urlsplit

from .client import ServiceError
from .processes import PerProcess


class RobotsRules(PerProcess):
    """Whether a site's robots.txt lets a User-Agent fetch a URL. Each host's
    robots.txt is read once, through the given ServiceClient (so it's paced
    like every other request to that host); a host without one, or whose
    robots.txt can't be read, allows everything."""

    def __init__(self, client: Any, user_agent: str) -> None:
        self.client = client
        self.user_agent = user_agent
        self._rules: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._start_process()

    _per_process = ("_lock",)  # this process's own

    def _start_process(self) -> None:
        self._lock = threading.Lock()

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        host = f"{parts.scheme}://{parts.netloc}"
        with self._lock:
            if host not in self._rules:
                rules: urllib.robotparser.RobotFileParser | None
                rules = urllib.robotparser.RobotFileParser()
                try:
                    text = self.client.request(
                        "GET",
                        f"{host}/robots.txt",
                        expect="text",
                        headers={"Accept": "text/plain"},
                        retries=0,
                    )
                    rules.parse(text.splitlines())
                except ServiceError:
                    rules = None  # none, or unreadable: everything allowed
                self._rules[host] = rules
            rules = self._rules[host]
        return rules is None or rules.can_fetch(self.user_agent, url)
