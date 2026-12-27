"""Subscriptions through Home Assistant's own MQTT connection."""

import asyncio
from collections.abc import Callable
import contextlib

from homeassistant.components import mqtt
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .const import LOOK, home_topic
from .owner import home_of

ANSWER_WITHIN = 12.0  # Home Assistant's MQTT client gives up after 10 seconds


async def async_watch(
    hass: HomeAssistant,
    topic: str,
    received: Callable[[mqtt.ReceiveMessage], None],
    confirmed: CALLBACK_TYPE,
) -> CALLBACK_TYPE:
    """Subscribe, and report every confirmation of the subscription from now on.

    Payloads are bytes: Home Assistant drops a text that is not UTF-8, and then a
    broken message would look like an empty topic.
    """
    remove = [await mqtt.async_subscribe(hass, topic, received, qos=1, encoding=None)]
    # Asked for right after subscribing, never when the connection comes back: then
    # Home Assistant would report the old subscription as done. It reports the highest
    # QoS of all subscribers to a topic, and somebody may be listening with 2.
    remove.extend(
        mqtt.async_on_subscribe_done(hass, topic, qos, confirmed) for qos in (1, 2)
    )

    @callback
    def stop() -> None:
        while remove:
            remove.pop()()

    return stop


async def async_clear(hass: HomeAssistant, word: str, home: str) -> bool:
    """Empty a home topic if its last message is ours. False: the broker is away."""
    if not mqtt.mqtt_config_entry_enabled(hass) or not mqtt.is_connected(hass):
        return False
    topic = home_topic(word)
    holds: str | None = None
    decided = asyncio.Event()
    confirmed = asyncio.Event()
    lost = False

    @callback
    def received(message: mqtt.ReceiveMessage) -> None:
        nonlocal holds
        holds = home_of(message.payload)
        decided.set()

    @callback
    def connection(connected: bool) -> None:
        nonlocal lost
        if not connected:
            lost = True
            decided.set()
            confirmed.set()

    stop_connection = mqtt.async_subscribe_connection_status(hass, connection)
    stop_watching = await async_watch(hass, topic, received, confirmed.set)
    try:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(ANSWER_WITHIN):
                await confirmed.wait()
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(LOOK):
                await decided.wait()
        if lost or not confirmed.is_set():
            return False
        if holds == home:
            await mqtt.async_publish(hass, topic, "", qos=1, retain=True)
        return not lost
    except HomeAssistantError:
        return False
    finally:
        stop_watching()
        stop_connection()
