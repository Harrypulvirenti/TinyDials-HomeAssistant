"""A real Home Assistant with its real MQTT client, a fake broker and a clock to turn."""

import asyncio
from collections.abc import Callable
import json
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from homeassistant.components import mqtt
from homeassistant.config_entries import ConfigEntryState
from homeassistant.setup import async_setup_component
from paho.mqtt.client import MQTTMessage
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockMqttReasonCode,
    RegistryEntryWithDefaults,
    mock_registry,
)

from custom_components.tinydials.const import DOMAIN

CONTRACT = Path(__file__).parents[1] / "contracts" / "v1"
HOME = "7c1e4b0a5d2f4e6f9a3b8c7d6e5f4a3b"
SMALLER = "1a" * 16
LARGER = "f0" * 16
TOPIC = "tinydials/1/home"
COMMANDS = "tinydials-command/1/set"
START_TIME = 1766770000.0


def contract(name: str) -> Any:
    """One example file, the same that the app reads."""
    return json.loads((CONTRACT / name).read_text(encoding="utf-8"))


def cases(examples: list[dict]) -> Any:
    """One test per example."""
    return pytest.mark.parametrize("case", [pytest.param(c, id=c["case"]) for c in examples])


def message_of(home: str | None) -> bytes:
    """A message as another installation sends it."""
    if home is None:
        return b""
    if home == "unreadable":
        return b"\xff{ not a message"
    return json.dumps({"home": home, "at": 1, "entities": []}).encode()


class Clock:
    """Stands still until a test turns it."""

    def __init__(self) -> None:
        self.t = 0.0
        self.timers: list[tuple[float, Callable[[], None]]] = []

    def now(self) -> float:
        return self.t

    def time(self) -> float:
        return START_TIME + self.t

    def call_at(self, when: float, action: Callable[[], None]) -> Any:
        timer = (when, action)
        self.timers.append(timer)
        return SimpleNamespace(
            cancel=lambda: self.timers.remove(timer) if timer in self.timers else None
        )


class Broker:
    """Keeps retained messages, and answers Home Assistant's MQTT client."""

    def __init__(self, client: Any, clock: Clock) -> None:
        self.client, self.clock = client, clock
        self.kept: dict[str, bytes] = {}
        self.subscribed: dict[str, int] = {}
        self.sent: list[SimpleNamespace] = []  # by the Home Assistant under test
        self.confirms_subscriptions = True
        self.confirms_messages = True
        self.held: list[Callable[[], None]] = []
        self.unconfirmed: list[int] = []
        self._mid = 0
        loop = asyncio.get_running_loop()
        client.connect.side_effect = lambda **_: loop.call_soon_threadsafe(self.connect) and 0
        client.disconnect.side_effect = self.disconnect
        client.publish.side_effect = self._publish
        client.subscribe.side_effect = self._subscribe
        client.unsubscribe.side_effect = self._unsubscribe

    # Called by Home Assistant's MQTT client

    def _next(self) -> int:
        self._mid += 1
        return self._mid

    def _publish(self, topic, payload, qos, retain, properties=None):
        payload = payload.encode() if isinstance(payload, str) else payload or b""
        mid = self._next()
        self.sent.append(
            SimpleNamespace(
                t=self.clock.t, topic=topic, payload=payload, qos=qos, retain=retain
            )
        )
        loop = asyncio.get_running_loop()
        loop.call_soon(self._store_and_deliver, topic, payload, retain)
        if self.confirms_messages:
            loop.call_soon(self.confirm_message, mid)
        else:
            self.unconfirmed.append(mid)
        return SimpleNamespace(mid=mid, rc=0)

    def confirm_message(self, mid: int) -> None:
        self.client.on_publish(None, None, mid, MockMqttReasonCode(), None)

    def _subscribe(self, topics, qos=0, properties=None):
        mid = self._next()
        topics = dict([(topics, qos)] if isinstance(topics, str) else topics)

        def answer() -> None:
            # As in one read from the network: the kept message comes before Home
            # Assistant has reported the confirmation.
            self.subscribed.update(topics)
            self.client.on_subscribe(None, None, mid, [MockMqttReasonCode()], None)
            for topic in topics:
                if topic in self.kept:
                    self._deliver(topic, self.kept[topic], retain=True)

        if self.confirms_subscriptions:
            asyncio.get_running_loop().call_soon(answer)
        else:
            self.held.append(answer)
        return (0, mid)

    def _unsubscribe(self, topics):
        mid = self._next()
        for topic in [topics] if isinstance(topics, str) else topics:
            self.subscribed.pop(topic, None)
        asyncio.get_running_loop().call_soon(
            lambda: self.client.on_unsubscribe(
                None, None, mid, [MockMqttReasonCode()], None
            )
        )
        return (0, mid)

    def _store_and_deliver(self, topic: str, payload: bytes, retain: bool) -> None:
        if retain:
            self.kept[topic] = payload
            if not payload:
                del self.kept[topic]
        if topic in self.subscribed:
            self._deliver(topic, payload, retain=False)

    def _deliver(self, topic: str, payload: bytes, retain: bool) -> None:
        message = MQTTMessage(topic=topic.encode())
        message.payload, message.qos, message.retain = payload, 1, retain
        self.client.on_message(None, None, message)

    # Called by the tests

    def another_sends(self, topic: str, payload: bytes, retain: bool = True) -> None:
        self._store_and_deliver(topic, payload, retain)

    def confirm_subscriptions(self) -> None:
        self.confirms_subscriptions = True
        while self.held:
            self.held.pop(0)()

    def disconnect(self) -> None:
        self.subscribed.clear()
        self.held.clear()
        self.client.on_disconnect(None, None, None, MockMqttReasonCode(), None)

    def connect(self) -> None:
        self.client.on_connect(None, None, None, MockMqttReasonCode(), None)

    @property
    def homes(self) -> list[SimpleNamespace]:
        """Every message on a home topic, with its content."""
        return [
            SimpleNamespace(**vars(m), body=json.loads(m.payload) if m.payload else None)
            for m in self.sent
            if m.topic.endswith("/1/home")
        ]

    @property
    def last(self) -> dict[str, dict]:
        """The rows of the last home message, by name."""
        return {row["name"]: row for row in self.homes[-1].body["entities"]}


class World:
    """Everything a test needs in one place."""

    def __init__(self, hass, broker: Broker, clock: Clock) -> None:
        self.hass, self.broker, self.clock = hass, broker, clock
        self.entry: MockConfigEntry | None = None
        self.watch: Callable[[], None] = lambda: None

    async def settle(self) -> None:
        """Let everything happen that needs no time."""
        for _ in range(3):
            await self.hass.async_block_till_done()
            for _ in range(10):
                await asyncio.sleep(0)
        self.watch()

    async def until(self, t: float) -> None:
        """Turn the clock, and stop at every timer on the way."""
        while True:
            when, action = min(
                self.clock.timers, key=lambda timer: timer[0], default=(math.inf, None)
            )
            if when > t:
                break
            self.clock.timers.remove((when, action))
            self.clock.t = max(self.clock.t, when)
            action()
            await self.settle()
        self.clock.t = t
        self.watch()

    def registry(self, ids: dict[str, str], **extra: dict[str, Any]) -> Any:
        """Replace the entity registry: registry ID by entity ID."""
        return mock_registry(
            self.hass,
            {
                entity_id: RegistryEntryWithDefaults(
                    entity_id=entity_id,
                    unique_id=registry_id,
                    platform="demo",
                    id=registry_id,
                    **extra.get(entity_id.replace(".", "_"), {}),
                )
                for entity_id, registry_id in ids.items()
            },
        )

    def set(self, entity_id: str, state: str, name: str | None = None, **attributes):
        """Give an entity a state."""
        old = self.hass.states.get(entity_id)
        attributes = {**(old.attributes if old else {}), **attributes}
        if name is not None:
            attributes["friendly_name"] = name
        self.hass.states.async_set(entity_id, state, attributes)

    async def install(self, choices: list[dict], word: str = "tinydials", **data) -> Any:
        """Add the integration as its own setup would."""
        self.entry = MockConfigEntry(
            domain=DOMAIN,
            title="TinyDials",
            data={"home": HOME, "word": word, **data},
            options={"word": word, "entities": choices},
        )
        self.entry.add_to_hass(self.hass)
        await self.hass.config_entries.async_setup(self.entry.entry_id)
        await self.settle()
        return self.entry

    async def lamp(self, **data) -> Any:
        """One ticked light, for tests about something else."""
        self.registry({"light.desk": "a1" * 16})
        self.set("light.desk", "off", "Desk lamp")
        return await self.install(
            [{"id": "a1" * 16, "entity_id": "light.desk", "control": True}], **data
        )

    @property
    def owner(self) -> Any:
        return self.entry.runtime_data._owner

    async def reconnect(self) -> None:
        self.broker.disconnect()
        await self.settle()
        self.broker.connect()
        await self.settle()

    async def reconnect_unconfirmed(self) -> None:
        """Connected again, but the broker does not confirm the subscriptions."""
        self.broker.disconnect()
        await self.settle()
        self.broker.confirms_subscriptions = False
        self.broker.connect()
        await self.settle()


@pytest.fixture
async def world(hass, mqtt_client_mock, monkeypatch):
    """Home Assistant with MQTT set up and connected."""
    clock = Clock()
    broker = Broker(mqtt_client_mock, clock)
    for name in ("INITIAL_SUBSCRIBE", "SUBSCRIBE", "UNSUBSCRIBE"):
        monkeypatch.setattr(f"homeassistant.components.mqtt.client.{name}_COOLDOWN", 0)
    monkeypatch.setattr(f"custom_components.{DOMAIN}.publisher.Clock", lambda _: clock)
    monkeypatch.setattr(f"custom_components.{DOMAIN}.topic.LOOK", 0.05)
    for domain in ("binary_sensor", "sensor"):  # with their translations
        assert await async_setup_component(hass, domain, {})
    broker_entry = MockConfigEntry(
        domain=mqtt.DOMAIN,
        data={mqtt.CONF_BROKER: "fake", mqtt.CONF_PROTOCOL: "5"},
        options={mqtt.CONF_BIRTH_MESSAGE: {}, mqtt.CONF_DISCOVERY: False},
        version=1,
        minor_version=2,
    )
    broker_entry.add_to_hass(hass)
    with patch("homeassistant.config.load_yaml_config_file", return_value={}):
        assert await hass.config_entries.async_setup(broker_entry.entry_id)
        world = World(hass, broker, clock)
        await world.settle()
        assert mqtt.is_connected(hass)
        yield world
        if world.entry and world.entry.state is ConfigEntryState.LOADED:
            await hass.config_entries.async_unload(world.entry.entry_id)
        broker.confirm_subscriptions()
        for mid in broker.unconfirmed:
            broker.confirm_message(mid)
        if hass.config_entries.async_get_entry(broker_entry.entry_id):
            await hass.config_entries.async_unload(broker_entry.entry_id)
        assert not clock.timers, "the integration left a timer behind"
