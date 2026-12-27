"""Who owns the home topic. One installation: checking, sending or blocked.

Knows nothing about MQTT. Times are seconds of any steady clock.
"""

from collections.abc import Iterable
from itertools import islice
import json
import math

from .const import HOME_ID, LOOK, MAX_CONFLICTS, MAX_HOME_BYTES, WAIT_FOR_LIVE

CHECKING = "checking"
SENDING = "sending"
BLOCKED = "blocked"

UNREADABLE = "unreadable"


def home_of(payload: bytes) -> str | None:
    """Whose message this is. None for a cleared topic."""
    if len(payload) > MAX_HOME_BYTES:
        return UNREADABLE
    if not payload:
        return None
    try:
        message = json.loads(payload)
    except (ValueError, RecursionError):
        return UNREADABLE
    home = message.get("home") if isinstance(message, dict) else None
    return home if isinstance(home, str) and HOME_ID.fullmatch(home) else UNREADABLE


class Owner:
    """Decides whether this installation may send."""

    def __init__(self, home: str, stopped_by: Iterable[str] = ()) -> None:
        """Start without a connection."""
        self.home = home
        self.stopped_by = set(islice(stopped_by, MAX_CONFLICTS))
        self.disconnected()

    def disconnected(self) -> None:
        """Nothing is known until the next connection is confirmed."""
        self.state = CHECKING
        self.ends = math.inf  # when the check ends if nothing else happens
        self._confirmed = False
        self._looking = True  # a kept message can still come
        self._last: str | None = None  # home of the last message, None: empty topic
        self._cleared = False

    connected = disconnected

    def confirmed(self, t: float) -> None:
        """The broker has confirmed the subscription. Later reports mean nothing new."""
        if self._confirmed:
            return
        self._confirmed = True
        if self.state != CHECKING:
            return
        if self._cleared:
            self._settle(SENDING)
        elif self._last == self.home:
            self._own_message_is_kept()
        else:
            self.ends = t + (LOOK if self._last is None else WAIT_FOR_LIVE)

    def kept(self, t: float, home: str | None) -> None:
        """A retained message. It can arrive shortly before the confirmation."""
        if self.state != CHECKING or not self._looking:
            return
        self._looking = False
        self._last = home
        if not self._confirmed:
            return
        if home == self.home:
            self._own_message_is_kept()
        else:
            self.ends = t + WAIT_FOR_LIVE

    def live(self, t: float, home: str | None) -> None:
        """A message sent just now, or the topic cleared just now."""
        if home == self.home:
            return
        if self.state != SENDING:
            self._last = home
            self._looking = False
            self._cleared = home is None
            if home is not None:
                if len(self.stopped_by) < MAX_CONFLICTS:
                    self.stopped_by.add(home)
                self._settle(BLOCKED)
            elif self._confirmed:
                self._settle(SENDING)
        elif home not in (None, UNREADABLE) and home < self.home:
            self.stopped_by.add(home)
            self._last = home
            self._looking = False
            self.state, self.ends = CHECKING, t + WAIT_FOR_LIVE

    def repaired(self, t: float) -> None:
        """The user says that the other Home Assistant is gone."""
        if self.state == SENDING:
            return
        self.stopped_by.clear()
        self.state = CHECKING
        if self._confirmed:
            self.ends = t + (LOOK if self._last is None else WAIT_FOR_LIVE)

    def pass_time(self, t: float) -> None:
        """End the check if its time is over."""
        if self.ends > t:
            return
        # A full set may have omitted this home. Never infer permission from silence.
        stopped = len(self.stopped_by) == MAX_CONFLICTS or (
            bool(self.stopped_by)
            if self._last is None
            else self._last in self.stopped_by
        )
        self._settle(BLOCKED if stopped else SENDING)

    def _own_message_is_kept(self) -> None:
        self._last = None
        self._settle(BLOCKED if self.stopped_by else SENDING)

    def _settle(self, state: str) -> None:
        self.state, self.ends = state, math.inf
        if state == SENDING:
            self.stopped_by.clear()
