"""When the next home message goes. Knows nothing about MQTT or Home Assistant."""

from collections.abc import Mapping
import math
from typing import Any

from .const import BINARY_EVERY, NUMBERS_EVERY, REFRESH_EVERY, REPEAT, SWITCHABLE

type Rows = Mapping[str, Mapping[str, Any]]


class Schedule:
    """The rows sent last, and what waits since then."""

    def __init__(self, domains: Mapping[str, str]) -> None:
        """Take the domain of each row, by the ID of the row."""
        self._domains = domains
        self._last: Rows = {}
        self._last_at = -math.inf
        self._begin = True
        self._changed_at: dict[str, float] = {}
        self._asked = False
        self._answered_at = -math.inf

    def begin(self) -> None:
        """Send once now, whatever changed."""
        self._begin = True
        self._asked = False

    def ask(self) -> None:
        """Somebody wants a live message."""
        self._asked = True

    def due(self, rows: Rows) -> float:
        """When the next message goes if nothing else happens. The past means now."""
        if self._begin:
            return -math.inf
        due = self._last_at + REPEAT
        if self._asked:
            due = min(due, self._answered_at + REFRESH_EVERY)
        for key, row in rows.items():
            last = self._last[key]
            if row == last:
                continue
            domain = self._domains[key]
            if domain in SWITCHABLE and (
                row.get("state") != last.get("state") or row.get("switch_state") != last.get("switch_state")
            ):
                return -math.inf
            if row.get("state") != last.get("state") and domain == "binary_sensor":
                at = self._changed_at.get(key, -math.inf) + BINARY_EVERY
            else:
                at = self._last_at + NUMBERS_EVERY
            due = min(due, at)
        return due

    def sent(self, t: float, rows: Rows) -> None:
        """Note a message, confirmed or not. It answers everything that waited."""
        for key, row in rows.items():
            if key in self._last and row.get("state") != self._last[key].get("state"):
                self._changed_at[key] = t
        if self._asked:
            self._answered_at = t
        self._last, self._last_at = rows, t
        self._begin = self._asked = False
