"""Whether a tap or a refresh request is accepted. Knows nothing about MQTT."""

from collections.abc import Collection
from dataclasses import dataclass
import json
import re
from typing import Any

from .const import MAX_COMMAND_BYTES, TAP_AHEAD, TAP_LATE

ACCEPTED = "accepted"
REFRESH = "refresh"
BLOCKED = "blocked"
RETAINED = "retained"
MALFORMED = "malformed"
NOT_ALLOWED = "not allowed"
EXPIRED = "expired"
REPEATED = "repeated"

_REQUEST = re.compile(r"[0-9A-F]{8}(-[0-9A-F]{4}){3}-[0-9A-F]{12}")


@dataclass(frozen=True, slots=True)
class Answer:
    """The result. An accepted tap has the other fields."""

    result: str
    entity: str = ""
    power: str = ""
    request: str = ""
    at: float = 0


def current(at: float, now: float) -> bool:
    """Apply the same clock tolerance at receipt and after waiting."""
    return now - TAP_LATE < at <= now + TAP_AHEAD


def _once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """An object, unless it names a field twice."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("field given twice")
    return fields


def judge(
    payload: bytes,
    *,
    retained: bool,
    sending: bool,
    now: float,
    allowed: Collection[str],
    seen: Collection[str],
) -> Answer:
    """Validate an incoming command. `allowed` holds the IDs that may be switched."""
    if not sending:
        return Answer(BLOCKED)
    if retained:
        return Answer(RETAINED)
    if len(payload) > MAX_COMMAND_BYTES:
        return Answer(MALFORMED)
    try:
        body = json.loads(payload, object_pairs_hook=_once)
    except (ValueError, RecursionError):
        return Answer(MALFORMED)
    if not isinstance(body, dict):
        return Answer(MALFORMED)
    if set(body) == {"refresh"} and body["refresh"] is True:
        return Answer(REFRESH)
    if set(body) != {"entity", "power", "at", "request"}:
        return Answer(MALFORMED)
    entity, power, at, request = (
        body[key] for key in ("entity", "power", "at", "request")
    )
    if (
        not isinstance(entity, str)
        or power not in ("on", "off")
        or isinstance(at, bool)
        or not isinstance(at, int | float)
        or not isinstance(request, str)
        or not _REQUEST.fullmatch(request)
    ):
        return Answer(MALFORMED)
    if entity not in allowed:
        return Answer(NOT_ALLOWED)
    # Written without a subtraction, which fails for an endless number.
    if not current(at, now):
        return Answer(EXPIRED)
    if request in seen:
        return Answer(REPEATED)
    return Answer(ACCEPTED, entity, power, request, at)
