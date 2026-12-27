"""One warning per kind per interval, shared across configuration reloads."""

import logging

from homeassistant.core import HomeAssistant
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
_INTERVAL = 120.0
_WINDOWS: HassKey[dict[str, tuple[float, int]]] = HassKey(f"{DOMAIN}_warnings")


def warn(hass: HomeAssistant, now: float, template: str, *args: object) -> None:
    """Only fixed format strings are keys. Report skipped lines at the next warning."""
    windows = hass.data.setdefault(_WINDOWS, {})
    until, count = windows.get(template, (now, 0))
    if now < until:
        windows[template] = until, count + 1
        return
    windows[template] = now + _INTERVAL, 0
    if count:
        _LOGGER.warning(template + " (%d suppressed)", *args, count)
    else:
        _LOGGER.warning(template, *args)
