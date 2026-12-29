"""Which pages of the desktop app are open.

A browser puts a tab nobody looks at to sleep after a while: its page then says nothing for hours, and is still open. So silence
does not mean that the page was closed. A page says so itself when it is closed; until then the app stays, and keeps the files
that are open in it, for SILENT_HOURS. The website does not use this: there a silent page counts as closed."""

from __future__ import annotations

import re
import threading
import time

from . import config

_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
MOST = 200
SLEEP_GAP = 30.0         # seconds without a single turn of a loop that runs all the time: the computer was asleep


class Pages:
    def __init__(self) -> None:
        self._heard: dict[str, float] = {}
        self._lock = threading.Lock()

    def heard(self, page: str | None) -> None:
        if page and _ID.match(page):
            with self._lock:
                self._heard.pop(page, None)
                self._heard[page] = time.time()
                while len(self._heard) > MOST:
                    del self._heard[next(iter(self._heard))]

    def closed(self, page: str | None) -> None:
        with self._lock:
            self._heard.pop(page or "", None)

    def open(self) -> bool:
        """Is a page open that has said something in the last SILENT_HOURS?"""
        if config.MODE != "local":
            return False
        since = time.time() - config.SILENT_HOURS * 3600
        with self._lock:
            return any(t > since for t in self._heard.values())

    def slept(self, seconds: float) -> None:
        """The computer was asleep: that time does not count."""
        now = time.time()
        with self._lock:
            for page, t in self._heard.items():
                self._heard[page] = min(now, t + seconds)


pages = Pages()
