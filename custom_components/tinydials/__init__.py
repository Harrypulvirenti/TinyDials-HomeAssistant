"""TinyDials: shows chosen entities on the desktop of a Mac."""

import asyncio

from homeassistant.components import mqtt
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.start import async_at_started

from .const import (
    CONF_WORD,
    DATA_CLEAR,
    DATA_HOME,
    DATA_STOPPED_BY,
    DATA_WORD,
    DOMAIN,
)
from .publisher import Publisher, TinyDialsEntry
from .topic import async_clear


async def async_setup_entry(hass: HomeAssistant, entry: TinyDialsEntry) -> bool:
    """Start publishing as soon as Home Assistant has started."""
    if not await mqtt.async_wait_for_mqtt_client(hass):
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="mqtt_not_ready"
        )
    _note_first_word(hass, entry)
    publisher = entry.runtime_data = Publisher(hass, entry)
    entry.async_on_unload(publisher.stop)
    entry.async_on_unload(async_at_started(hass, publisher.async_start))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: TinyDialsEntry) -> bool:
    """Stop. What the setup registered ends by itself, and nothing is cleared."""
    return True


async def async_remove_entry(hass: HomeAssistant, entry: TinyDialsEntry) -> None:
    """Clear the topics that hold our own message, if the broker is there."""
    words = {entry.options[CONF_WORD], *entry.data.get(DATA_CLEAR, ())}
    await asyncio.gather(
        *(async_clear(hass, word, entry.data[DATA_HOME]) for word in words)
    )


def _note_first_word(hass: HomeAssistant, entry: TinyDialsEntry) -> None:
    """After a change: clear the old topic later, and forget who had it."""
    new, old = entry.options[CONF_WORD], entry.data.get(DATA_WORD)
    if new == old:
        return
    clear = [word for word in entry.data.get(DATA_CLEAR, ()) if word != new]
    if old is not None and old not in clear:
        clear.append(old)
    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            DATA_WORD: new,
            DATA_CLEAR: clear,
            DATA_STOPPED_BY: [],
        },
    )
