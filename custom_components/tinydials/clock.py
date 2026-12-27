"""The clocks, in one place so that tests can move them."""

import asyncio
from collections.abc import Callable
import time

from homeassistant.core import HomeAssistant


class Clock:
    """A steady clock for waiting, and the time of day for messages."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Use the clock of the event loop."""
        self._loop = hass.loop

    def now(self) -> float:
        """Seconds of a clock that is never set."""
        return self._loop.time()

    def time(self) -> float:
        """Unix seconds."""
        return time.time()

    def call_at(self, when: float, action: Callable[[], None]) -> asyncio.TimerHandle:
        """Run something at a time of `now`."""
        return self._loop.call_at(when, action)
