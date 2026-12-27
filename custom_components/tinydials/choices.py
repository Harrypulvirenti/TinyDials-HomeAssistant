"""The chosen entities: which entity a stored choice stands for, and its row."""

from typing import Any
import uuid

from homeassistant.const import ATTR_FRIENDLY_NAME, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, callback, split_entity_id
from homeassistant.helpers import entity_registry as er

from .const import (
    CHOICE_CONTROL,
    CHOICE_ENTITY_ID,
    CHOICE_ID,
    CHOICE_LAST_NAME,
    CHOICE_NAME,
    CHOICE_SHOW_AS,
    CHOICE_TYPE,
    CHOICE_UNIT,
    SHUTTERS,
    SWITCHABLE,
)
from .log_limit import warn
from .reading import Reading, for_display, name_of, read

type Choice = dict[str, Any]
type Row = dict[str, Any]


def permits_control(choice: Choice) -> bool:
    """A saved tick needs both a switchable device and a switchable drawing."""
    domain = split_entity_id(choice[CHOICE_ENTITY_ID])[0]
    drawing = choice.get(CHOICE_SHOW_AS, domain)
    return (
        choice.get(CHOICE_CONTROL) is True
        and domain in SWITCHABLE
        and (drawing in SWITCHABLE or domain == "switch" and drawing in SHUTTERS)
    )


def _id_outside_registry(home: str, entity_id: str) -> str:
    return uuid.uuid5(uuid.UUID(hex=home), entity_id).hex


@callback
def id_of(hass: HomeAssistant, home: str, entity_id: str) -> str | None:
    """The ID of an entity that exists now."""
    if entry := er.async_get(hass).async_get(entity_id):
        return entry.id
    if hass.states.get(entity_id) is None:
        return None
    return _id_outside_registry(home, entity_id)


@callback
def find(hass: HomeAssistant, home: str, choice: Choice) -> str | None:
    """The entity ID a choice stands for now. Never another entity with its old name."""
    registry = er.async_get(hass)
    if entry := registry.entities.get_entry(choice[CHOICE_ID]):
        return entry.entity_id
    entity_id = choice[CHOICE_ENTITY_ID]
    if (
        _id_outside_registry(home, entity_id) == choice[CHOICE_ID]
        and registry.async_get(entity_id) is None
        and hass.states.get(entity_id) is not None
    ):
        return entity_id
    return None


@callback
def look_up(hass: HomeAssistant, home: str, choice: Choice) -> tuple[Row, Choice]:
    """The row to send now, and the choice with what is known last about the entity.

    Never fails because of one entity: that would stop the message for all of them.
    """
    entity_id = find(hass, home, choice)
    state = hass.states.get(entity_id) if entity_id else None
    kept = Reading(choice.get(CHOICE_TYPE, "sensor"), choice.get(CHOICE_UNIT))
    name = choice.get(CHOICE_LAST_NAME)
    reading = kept
    domain = split_entity_id(entity_id or choice[CHOICE_ENTITY_ID])[0]
    kind = choice.get(CHOICE_SHOW_AS)
    try:
        if state is not None:
            if name is None or isinstance(state.attributes.get(ATTR_FRIENDLY_NAME), str):
                name = name_of(state) or name
            # An entity that is not available can have lost its device class and unit.
            if state.state != STATE_UNAVAILABLE or CHOICE_TYPE not in choice:
                reading = read(hass, state) or Reading("sensor")
        # Save the automatic reading separately so the user can reset the drawing offline.
        shown = for_display(hass, reading, domain, kind, state)
    except Exception as error:  # noqa: BLE001
        warn(
            hass, hass.loop.time(),
            "Could not read %s (%s). It is sent without a state",
            entity_id, type(error).__name__,
        )
        shown = for_display(hass, kept, domain, kind, None)
    name = name or "–"

    row: Row = {
        "id": choice[CHOICE_ID],
        "name": choice.get(CHOICE_NAME) or name,
        "type": shown.type,
    }
    if shown.unit is not None:
        row["unit"] = shown.unit
    if shown.state is not None:
        row["state"] = shown.state
    if shown.type in SHUTTERS and shown.state == "ready" and state is not None:
        row["switch_state"] = state.state
    if (
        entity_id is not None
        and domain in SWITCHABLE
        and permits_control(choice)
        and shown.type in (*SWITCHABLE, *SHUTTERS)
        and shown.unit is None
    ):
        row["control"] = True

    known: Choice = {
        **choice,
        CHOICE_ENTITY_ID: entity_id or choice[CHOICE_ENTITY_ID],
        CHOICE_LAST_NAME: name,
        CHOICE_TYPE: reading.type,
    }
    if not permits_control(choice):
        known.pop(CHOICE_CONTROL, None)
    known.pop(CHOICE_UNIT, None)
    # Without a value there is no kilowatt, and it would change with every reading.
    if unit := "W" if reading.type == "power" else reading.unit:
        known[CHOICE_UNIT] = unit
    return row, known
