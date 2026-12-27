"""From an entity in Home Assistant to the type, unit and state of its row."""

from dataclasses import dataclass
import math
import re
import unicodedata

from homeassistant.components.sensor import async_rounded_state
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_FRIENDLY_NAME,
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.translation import async_translate_state
from homeassistant.util.unit_conversion import EnergyConverter, PowerConverter

from .const import DOMAINS, MAX_TEXT, MAX_UNIT, SWITCHABLE

CLOCKS = ("timestamp", "uptime")
BINARY = {
    "door": "door",
    "garage_door": "door",
    "window": "window",
    "motion": "motion",
}
# Device class of a sensor: its type, and the units that type accepts.
SENSOR = {
    "temperature": ("temperature", {"°C", "°F", "K"}),
    "humidity": ("humidity", {"%"}),
    "battery": ("battery", {"%"}),
    "pm25": ("air_quality", {"\u03bcg/m³"}),
    "power": ("power", PowerConverter.VALID_UNITS),
    "energy": ("energy", EnergyConverter.VALID_UNITS),
}
_NUMBER = re.compile(r"-?[0-9]{1,9}(\.[0-9]{1,2})?")
_TIME_OF_DAY = re.compile(
    r"(?<!\d)(?<!\d:)(?:(?:[01]?\d|2[0-3]):[0-5]\d|(?:0?[1-9]|1[0-2])\s*[ap]\.?m\b"
    r"|\d{4}-?\d{2}-?\d{2}[T ]+(?:[01]\d|2[0-3])[0-5]\d(?:[0-5]\d)?)(?!\d)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Reading:
    """What a row says besides its ID and name."""

    type: str
    unit: str | None = None
    state: str | None = None


def clean(value: str, limit: int = MAX_TEXT) -> str:
    """Any text as one line that fits. Counted in Unicode code points."""
    line = "".join(
        " " if (kind := unicodedata.category(c)) in ("Cc", "Zl", "Zp")
        # Half a character cannot be written as UTF-8 and would stop the whole message.
        else "\ufffd" if kind == "Cs"
        else c
        for c in value
    )
    line = " ".join(line.split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


def name_of(state: State) -> str:
    """The name in Home Assistant. A script can set one that is no text: no name then."""
    name = state.attributes.get(ATTR_FRIENDLY_NAME)
    if not isinstance(name, str) or not name:
        name = state.object_id.replace("_", " ")
    return clean(name)


def device_class_of(state: State) -> str | None:
    """The device class. One that is no text counts as none."""
    device_class = state.attributes.get(ATTR_DEVICE_CLASS)
    return device_class if isinstance(device_class, str) else None


def display_types(domain: str) -> tuple[str, ...]:
    """Types the user may select for this domain."""
    if domain in SWITCHABLE:
        return SWITCHABLE
    if domain == "binary_sensor":
        return ("door", "window", "motion", "sensor")
    return ()


@callback
def for_display(
    hass: HomeAssistant, reading: Reading, domain: str, kind: str | None, state: State | None
) -> Reading:
    """Apply a compatible drawing without changing the saved automatic reading."""
    if kind is None or kind not in display_types(domain) or kind == reading.type:
        return reading
    if domain == "binary_sensor" and kind == "sensor":
        text = _shown(hass, state) if state and reading.state is not None else None
        return Reading(kind, None, text)
    if domain == "binary_sensor" and reading.type == "sensor":
        # A translated state like "Wet" cannot drive a door, window or motion drawing.
        value = state.state if state and reading.state is not None else None
        return Reading(kind, None, _on_or_off(value))
    return Reading(kind, reading.unit, reading.state)


def can_choose(domain: str, device_class: str | None) -> bool:
    """Whether the user can choose such an entity. Clocks cannot be chosen."""
    return domain in DOMAINS and device_class not in CLOCKS


@callback
def read(hass: HomeAssistant, state: State) -> Reading | None:
    """The reading of an entity, or None if it cannot be chosen."""
    domain = state.domain
    device_class = device_class_of(state)
    if not can_choose(domain, device_class):
        return None
    value = None if state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE) else state.state
    if domain in SWITCHABLE:
        return Reading(domain, None, _on_or_off(value))
    if domain == "binary_sensor" and device_class in BINARY:
        return Reading(BINARY[device_class], None, _on_or_off(value))
    unit = _unit(state.attributes.get(ATTR_UNIT_OF_MEASUREMENT))
    if domain == "sensor" and device_class in SENSOR:
        kind, units = SENSOR[device_class]
        if unit in units:
            return _measured(kind, unit, _finite(value))
    if unit is not None and len(unit) > MAX_UNIT:
        unit = None
    return Reading("sensor", unit, None if value is None else _shown(hass, state))


def _on_or_off(value: str | None) -> str | None:
    return value if value in ("on", "off") else None


def _unit(unit: object) -> str | None:
    """The unit on one line, always with the micro sign Home Assistant uses."""
    if unit is None:
        return None
    return clean(str(unit), 1000).replace("\u00b5", "\u03bc") or None


def _finite(value: str | None) -> float | None:
    try:
        number = float(value) if value is not None else math.nan
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _rounded(value: float, decimals: int) -> str:
    """Without closing zeros and without a minus zero."""
    shown = f"{value:z.{decimals}f}"
    return shown.rstrip("0").rstrip(".") if "." in shown else shown


def _measured(kind: str, unit: str, value: float | None) -> Reading:
    """A type with numbers, in the units of the contract."""
    decimals = 1
    if kind == "temperature" and unit == "K":
        unit, value = "°C", None if value is None else value - 273.15
    elif kind in ("humidity", "battery"):
        decimals = 0
    elif kind == "power":
        value = None if value is None else PowerConverter.convert(value, unit, "W")
        unit, decimals = "W", 0
        if value is not None and abs(float(_rounded(value, 0))) >= 1000:
            unit, value, decimals = "kW", value / 1000, 2
    elif kind == "energy":
        value = None if value is None else EnergyConverter.convert(value, unit, "kWh")
        unit = "kWh"
        if value is not None and abs(float(_rounded(value, 1))) >= 1000:
            decimals = 0
    if value is None:
        return Reading(kind, unit)
    state = _rounded(value, decimals)
    return Reading(kind, unit, state if _NUMBER.fullmatch(state) else None)


@callback
def _shown(hass: HomeAssistant, state: State) -> str | None:
    """The state as Home Assistant shows it. Without one if it holds a time of day."""
    shown = state.state
    if state.domain == "sensor":
        shown = async_rounded_state(hass, state.entity_id, state)
    if shown == state.state:
        entry = er.async_get(hass).async_get(state.entity_id)
        shown = async_translate_state(
            hass,
            state.state,
            state.domain,
            entry.platform if entry else None,
            entry.translation_key if entry else None,
            device_class_of(state),
        )
    shown = clean(shown)
    return None if not shown or _TIME_OF_DAY.search(shown) else shown
