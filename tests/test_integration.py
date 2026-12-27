"""What happens over time: restarts, renames, removals, lost messages and taps."""

import asyncio
import json
import uuid

from homeassistant.components import mqtt
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState
from homeassistant.helpers import entity_registry as er, issue_registry as ir
import pytest

from custom_components.tinydials import choices
from custom_components.tinydials.command import judge
from custom_components.tinydials.owner import Owner
from custom_components.tinydials.reading import clean

from .conftest import COMMANDS, HOME, LARGER, SMALLER, START_TIME, TOPIC, message_of

LAMP = "a1" * 16


def tap(number: int = 1, entity: str = LAMP, power: str = "on", at: float = 0) -> bytes:
    return json.dumps(
        {
            "entity": entity,
            "power": power,
            "at": START_TIME + at,
            "request": f"6F9619FF-8B86-4D01-B42D-{number:012X}",
        }
    ).encode()


@pytest.fixture
def switched(world):
    """Every call of a light service."""
    calls = []
    for service in ("turn_on", "turn_off"):
        world.hass.services.async_register("light", service, calls.append)
    return calls


# One entity that cannot be read

ODD = "b2" * 16
ODD_ATTRIBUTES = [
    {"friendly_name": 5},
    {"friendly_name": ["a"]},
    {"friendly_name": {"a": 1}},
    {"device_class": 5},
    {"device_class": ["a"]},
    {"device_class": {"a": 1}},
    {"unit_of_measurement": 5},
    {"unit_of_measurement": ["a"]},
]


async def lamp_and_odd(world, **attributes):
    """A normal lamp next to a sensor with attributes no integration would give it."""
    world.registry({"light.desk": LAMP, "sensor.odd": ODD})
    world.set("light.desk", "off", "Desk lamp")
    world.hass.states.async_set("sensor.odd", "5", {"friendly_name": "Odd", **attributes})
    await world.install(
        [
            {"id": LAMP, "entity_id": "light.desk", "control": True},
            {"id": ODD, "entity_id": "sensor.odd"},
        ]
    )
    await world.until(2)


def rows(world) -> dict[str, dict]:
    """The rows of the last home message, by ID."""
    return {row["id"]: row for row in world.broker.homes[-1].body["entities"]}


@pytest.fixture
def unreadable(monkeypatch):
    """Reading the odd sensor fails while this is true, in a way nobody foresaw."""
    failing = {"now": True}
    real = choices.read

    def read(hass, state):
        if failing["now"] and state.entity_id == "sensor.odd":
            raise RuntimeError("private content")
        return real(hass, state)

    monkeypatch.setattr(choices, "read", read)
    return failing


@pytest.mark.parametrize("attributes", ODD_ATTRIBUTES, ids=str)
async def test_odd_attributes_while_running(world, attributes):
    await lamp_and_odd(world)
    world.hass.states.async_set("sensor.odd", "6", attributes)
    world.set("light.desk", "on")
    await world.settle()
    assert rows(world)[LAMP]["state"] == "on"
    await world.until(100)
    assert [message.t for message in world.broker.homes] == [2, 2, 32, 62, 92]
    odd = rows(world)[ODD]
    assert (odd["name"], odd["state"]) == ("Odd", "6")


@pytest.mark.parametrize("attributes", ODD_ATTRIBUTES, ids=str)
async def test_odd_attributes_at_the_start(world, attributes):
    await lamp_and_odd(world, **attributes)
    assert COMMANDS in world.broker.subscribed
    assert rows(world)[LAMP]["state"] == "off"
    await world.until(40)
    assert [message.t for message in world.broker.homes] == [2, 32]


async def test_unreadable_entity_is_sent_without_a_state(world, unreadable, caplog):
    unreadable["now"] = False
    await lamp_and_odd(world, device_class="temperature", unit_of_measurement="°C")
    good = rows(world)[ODD]
    assert good["state"] == "5"
    unreadable["now"] = True
    world.set("light.desk", "on")
    await world.settle()
    assert rows(world)[LAMP]["state"] == "on"
    del good["state"]
    assert rows(world)[ODD] == good

    world.set("sensor.odd", "7")
    await world.until(100)
    assert [message.t for message in world.broker.homes] == [2, 2, 32, 62, 92]
    ours = [r.getMessage() for r in caplog.records if "tinydials" in r.name]
    assert len([text for text in ours if "sensor.odd" in text]) == 1
    assert "private content" not in caplog.text

    unreadable["now"] = False
    await world.until(130)
    assert rows(world)[ODD]["state"] == "7"


async def test_unreadable_entity_at_the_start(world, unreadable, switched):
    await lamp_and_odd(world)
    assert rows(world)[LAMP]["state"] == "off"
    assert "state" not in rows(world)[ODD]
    world.broker.another_sends(COMMANDS, tap(at=2), retain=False)
    await world.settle()
    assert len(switched) == 1
    await world.until(40)
    assert [message.t for message in world.broker.homes] == [2, 32]


# Restarts


async def test_waits_until_home_assistant_has_started(world):
    world.hass.set_state(CoreState.starting)
    world.broker.kept[TOPIC] = message_of(HOME)
    await world.lamp()
    assert TOPIC not in world.broker.subscribed
    await world.until(100)
    assert not world.broker.homes
    world.set("light.desk", "on")
    world.hass.set_state(CoreState.running)
    world.hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await world.settle()
    [message] = world.broker.homes
    assert message.t == 100
    assert world.broker.last["Desk lamp"]["state"] == "on"


async def test_unloaded_before_home_assistant_has_started(world):
    world.hass.set_state(CoreState.starting)
    entry = await world.lamp()
    await world.hass.config_entries.async_unload(entry.entry_id)
    world.hass.set_state(CoreState.running)
    world.hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await world.settle()
    await world.until(100)
    assert not world.broker.homes


async def test_broker_away_at_the_start(world):
    world.broker.disconnect()
    await world.settle()
    await world.lamp()
    await world.until(300)
    assert not world.broker.homes
    world.broker.connect()
    await world.settle()
    await world.until(302)
    assert [m.t for m in world.broker.homes] == [302]


async def test_broker_restarts_without_its_messages(world):
    await world.lamp()
    await world.until(2)
    world.broker.disconnect()
    world.broker.kept.clear()
    await world.settle()
    await world.until(60)
    world.set("light.desk", "on")
    await world.settle()
    assert len(world.broker.homes) == 1
    world.broker.connect()
    await world.settle()
    await world.until(62)
    assert [m.t for m in world.broker.homes] == [2, 62]
    assert world.broker.last["Desk lamp"]["state"] == "on"


async def test_who_stopped_it_survives_a_restart(world):
    entry = await world.lamp()
    world.broker.another_sends(TOPIC, message_of(LARGER))
    await world.settle()
    assert world.owner.state == "blocked"
    await world.hass.config_entries.async_reload(entry.entry_id)
    await world.settle()
    assert entry.data["stopped_by"] == [LARGER]
    world.broker.kept.clear()
    await world.until(300)
    assert world.owner.state == "blocked"
    assert not world.broker.homes


async def test_subscription_never_confirmed(world):
    world.broker.confirms_subscriptions = False
    await world.lamp()
    await world.until(300)
    assert not world.broker.homes


async def test_somebody_else_listens_with_the_highest_quality(world):
    """Home Assistant then confirms the topic with that quality, not with ours."""
    await mqtt.async_subscribe(world.hass, TOPIC, lambda _: None, 2)
    await world.lamp()
    await world.until(2)
    await world.reconnect()
    assert [m.t for m in world.broker.homes] == [2, 2]


async def test_somebody_starts_listening_later(world):
    """A second confirmation of the topic does not start or end anything."""
    await world.lamp()
    world.broker.another_sends(TOPIC, message_of(LARGER))
    await world.settle()
    await mqtt.async_subscribe(world.hass, TOPIC, lambda _: None, 1)
    await world.settle()
    await world.until(300)
    assert world.owner.state == "blocked"


# The order in which the broker's answers arrive


def test_kept_message_before_the_confirmation():
    for kept, ends in ((HOME, 5), (SMALLER, 95)):
        owner = Owner(HOME)
        owner.connected()
        owner.kept(4, kept)
        assert owner.state == "checking"
        owner.confirmed(5)
        owner.pass_time(ends - 0.1)
        assert owner.state == ("sending" if kept == HOME else "checking")
        owner.pass_time(ends)
        assert owner.state == "sending"


def test_second_confirmation_does_not_begin_the_wait_again():
    owner = Owner(HOME)
    owner.confirmed(0)
    owner.kept(0, SMALLER)
    owner.confirmed(50)
    owner.pass_time(90)
    assert owner.state == "sending"


def test_topic_cleared_before_the_confirmation():
    owner = Owner(HOME)
    owner.kept(4, SMALLER)
    owner.live(4.5, None)
    assert owner.state == "checking"
    owner.confirmed(5)
    assert owner.state == "sending"


def test_repair_while_the_broker_is_away():
    owner = Owner(HOME, [SMALLER])
    owner.repaired(10)
    owner.pass_time(1000)
    assert owner.state == "checking"
    owner.confirmed(1000)
    owner.pass_time(1002)
    assert owner.state == "sending"


# One message at a time


async def test_one_message_at_a_time(world):
    await world.lamp()
    world.broker.confirms_messages = False
    await world.until(2)
    for t, state in ((3, "on"), (4, "off"), (5, "on")):
        await world.until(t)
        world.set("light.desk", state)
        await world.settle()
    assert len(world.broker.homes) == 1
    world.broker.confirm_message(world.broker.unconfirmed.pop())
    await world.settle()
    assert len(world.broker.homes) == 2
    assert world.broker.last["Desk lamp"]["state"] == "on"


async def test_message_never_confirmed_is_not_repeated(world, monkeypatch):
    monkeypatch.setattr("homeassistant.components.mqtt.client.TIMEOUT_ACK", 0.05)
    await world.lamp()
    world.broker.confirms_messages = False
    await world.until(2)
    await asyncio.sleep(0.1)
    await world.settle()
    world.broker.unconfirmed.clear()
    await world.until(31)
    assert [m.t for m in world.broker.homes] == [2]
    world.broker.confirms_messages = True
    await world.until(32)
    assert [m.t for m in world.broker.homes] == [2, 32]


# Entities that change


@pytest.mark.parametrize(
    "error", [ValueError("private content"), asyncio.CancelledError()], ids=repr
)
async def test_unexpected_error_does_not_end_the_repeat(world, monkeypatch, caplog, error):
    await world.lamp()
    await world.until(2)
    real, failing = mqtt.async_publish, True

    async def publish(*args, **more):
        if failing:
            raise error
        await real(*args, **more)

    monkeypatch.setattr(mqtt, "async_publish", publish)
    await world.until(100)
    assert [message.t for message in world.broker.homes] == [2]
    ours = [r.getMessage() for r in caplog.records if "tinydials" in r.name]
    expected = 1 if isinstance(error, Exception) else 0
    assert len([text for text in ours if "not sent" in text]) == expected
    assert "private content" not in caplog.text
    failing = False
    await world.until(160)
    assert [message.t for message in world.broker.homes] == [2, 122, 152]


async def test_unload_during_a_send_ends_the_repeat(world):
    world.broker.confirms_messages = False
    entry = await world.lamp()
    await world.until(2)
    assert await world.hass.config_entries.async_unload(entry.entry_id)
    await world.settle()
    assert not world.clock.timers
    await world.until(100)
    assert len(world.broker.homes) == 1


async def test_new_name_and_new_entity_id(world):
    entry = await world.lamp()
    await world.until(2)
    world.set("light.desk", "off", "Office lamp")
    await world.until(7)
    assert world.broker.last["Office lamp"]["id"] == LAMP

    er.async_get(world.hass).async_update_entity("light.desk", new_entity_id="light.office")
    world.hass.states.async_remove("light.desk")
    world.set("light.office", "on", "Office lamp")
    await world.settle()
    assert world.broker.last["Office lamp"] == {
        "id": LAMP, "name": "Office lamp", "type": "light", "state": "on", "control": True,
    }
    assert entry.options["entities"][0]["entity_id"] == "light.office"
    world.set("light.office", "off")
    await world.settle()
    assert world.broker.last["Office lamp"]["state"] == "off"


async def test_deleted_and_back_under_another_name(world, switched):
    await world.lamp()
    await world.until(2)
    registry = er.async_get(world.hass)
    registry.async_remove("light.desk")
    world.hass.states.async_remove("light.desk")
    await world.settle()
    gone = {"id": LAMP, "name": "Desk lamp", "type": "light"}
    assert world.broker.last["Desk lamp"] == gone
    world.broker.another_sends(COMMANDS, tap(), retain=False)
    await world.settle()
    assert not switched

    # Another light takes the name, then the old one returns under a new one.
    registry.async_get_or_create("light", "other", "x", suggested_object_id="desk")
    world.set("light.desk", "on", "Intruder")
    await world.settle()
    world.broker.another_sends(COMMANDS, tap(2), retain=False)
    await world.settle()
    assert not switched
    assert world.broker.last["Desk lamp"] == gone
    back = registry.async_get_or_create("light", "demo", LAMP, suggested_object_id="back")
    assert back.id == LAMP
    world.set(back.entity_id, "on", "Desk lamp")
    await world.settle()
    assert world.broker.last["Desk lamp"]["state"] == "on"
    assert world.broker.last["Desk lamp"]["control"] is True


async def test_deleted_measurement_keeps_its_type_and_unit(world):
    """Also after a restart. Without a unit the app would draw another design."""
    world.registry({"sensor.power": LAMP})
    world.set("sensor.power", "2346", "Washer", device_class="power", unit_of_measurement="W")
    entry = await world.install([{"id": LAMP, "entity_id": "sensor.power"}])
    await world.until(2)
    assert world.broker.last["Washer"]["unit"] == "kW"
    # As Home Assistant shows an entity whose integration has not come back.
    world.hass.states.async_set("sensor.power", "unavailable", {"restored": True})
    await world.until(7)
    row = {"id": LAMP, "name": "Washer", "type": "power", "unit": "W"}
    assert world.broker.last["Washer"] == row
    er.async_get(world.hass).async_remove("sensor.power")
    world.hass.states.async_remove("sensor.power")
    await world.hass.config_entries.async_reload(entry.entry_id)
    await world.settle()
    assert world.broker.last["Washer"] == row


async def test_entity_outside_the_registry(world):
    ids = {name: uuid.uuid5(uuid.UUID(hex=HOME), name).hex for name in ("sensor.a", "sensor.b")}
    world.set("sensor.a", "Idle", "Robot")
    await world.install([{"id": ids["sensor.a"], "entity_id": "sensor.a"}])
    await world.until(2)
    assert world.broker.last["Robot"]["state"] == "Idle"
    world.hass.states.async_remove("sensor.a")
    world.set("sensor.b", "Idle", "Robot")
    await world.until(7)
    assert "state" not in world.broker.last["Robot"]


async def test_brightness_sends_nothing(world):
    await world.lamp()
    await world.until(2)
    for brightness in range(20):
        world.set("light.desk", "off", brightness=brightness)
    await world.until(31)
    assert len(world.broker.homes) == 1


async def test_chosen_sensor_that_becomes_a_clock(world):
    world.registry({"sensor.x": LAMP})
    world.set("sensor.x", "5", "X")
    await world.install([{"id": LAMP, "entity_id": "sensor.x"}])
    await world.until(2)
    world.set("sensor.x", "2026-12-26T14:30:00+00:00", device_class="timestamp")
    await world.until(7)
    assert world.broker.last["X"] == {"id": LAMP, "name": "X", "type": "sensor"}


async def test_nothing_else_is_sent(world):
    """Not the entities nobody chose, no attributes, no entity ID."""
    world.registry({"light.desk": LAMP, "light.secret": "99" * 16})
    world.set("light.secret", "on", "Hidden safe", colour="hidden")
    world.set("light.desk", "off", "Desk lamp", brightness=211, note="hidden")
    await world.install([{"id": LAMP, "entity_id": "light.desk"}])
    await world.until(2)
    world.set("light.secret", "off")
    world.set("light.desk", "on")
    await world.settle()
    await world.until(100)
    assert len(world.broker.sent) == 5
    for message in world.broker.sent:
        assert message.topic == TOPIC
        assert set(json.loads(message.payload)) == {"home", "at", "entities"}
        for word in (b"idden", b"99999", b"light.", b"211", b"\\u"):
            assert word not in message.payload


async def test_largest_message_fits(world):
    ids = {f"sensor.s{n}": f"{n:032x}" for n in range(64)}
    world.registry(ids)
    for entity_id in ids:
        world.set(entity_id, "😀" * 200, "😀" * 80, unit_of_measurement="😀" * 16)
    await world.install([{"id": i, "entity_id": e} for e, i in ids.items()])
    await world.until(2)
    assert 40_000 < len(world.broker.homes[0].payload) <= 65_536


def test_half_a_character_does_not_stop_the_message():
    assert clean("Lamp \ud83d") == "Lamp \ufffd"


# Changed choices, and the end


async def test_tick_removed_and_entity_taken_off(world, switched):
    entry = await world.lamp()
    await world.until(2)
    world.broker.another_sends(COMMANDS, tap(), retain=False)
    await world.settle()
    assert len(switched) == 1

    async def choose(choices):
        world.hass.config_entries.async_update_entry(
            entry, options={**entry.options, "entities": choices}
        )
        await world.hass.config_entries.async_reload(entry.entry_id)
        await world.settle()

    await choose([{"id": LAMP, "entity_id": "light.desk"}])
    assert "control" not in world.broker.last["Desk lamp"]
    world.broker.another_sends(COMMANDS, tap(2), retain=False)
    await world.settle()
    assert len(switched) == 1
    await choose([])
    assert world.broker.last == {}
    await choose([{"id": LAMP, "entity_id": "light.desk"}])
    assert world.broker.last["Desk lamp"]["id"] == LAMP


async def test_new_choices_are_not_overwritten_before_the_reload(world):
    entry = await world.lamp()
    await world.until(2)
    world.hass.config_entries.async_update_entry(
        entry, options={**entry.options, "entities": []}
    )
    world.set("light.desk", "on", "Another name")
    await world.settle()
    assert entry.options["entities"] == []


async def test_disabling_clears_nothing(world):
    entry = await world.lamp()
    await world.until(2)
    kept = world.broker.kept[TOPIC]
    await world.hass.config_entries.async_set_disabled_by(
        entry.entry_id, ConfigEntryDisabler.USER
    )
    await world.settle()
    world.set("light.desk", "on")
    await world.until(200)
    assert world.broker.kept[TOPIC] == kept
    assert len(world.broker.homes) == 1
    assert TOPIC not in world.broker.subscribed


async def test_removing_a_blocked_one_takes_its_repair_away(world):
    entry = await world.lamp()
    world.broker.another_sends(TOPIC, message_of(LARGER))
    await world.settle()
    issues = ir.async_get(world.hass)
    assert issues.async_get_issue("tinydials", "topic_taken")
    await world.hass.config_entries.async_remove(entry.entry_id)
    await world.settle()
    assert issues.async_get_issue("tinydials", "topic_taken") is None


async def test_new_first_word_forgets_who_stopped_it(world):
    entry = await world.lamp(stopped_by=[SMALLER])
    await world.until(2)
    assert world.owner.state == "blocked"
    world.hass.config_entries.async_update_entry(
        entry, options={**entry.options, "word": "tinydials-cabin"}
    )
    await world.hass.config_entries.async_reload(entry.entry_id)
    await world.settle()
    await world.until(4)
    assert world.owner.state == "sending"
    assert world.broker.homes[-1].topic == "tinydials-cabin/1/home"
    assert entry.data["stopped_by"] == []
    assert ir.async_get(world.hass).async_get_issue("tinydials", "topic_taken") is None


# Taps


async def test_same_request_is_refused_after_a_reload(world, switched):
    entry = await world.lamp()
    await world.until(2)
    world.broker.another_sends(COMMANDS, tap(), retain=False)
    await world.settle()
    await world.hass.config_entries.async_reload(entry.entry_id)
    await world.settle()
    assert world.owner.state == "sending"
    world.broker.another_sends(COMMANDS, tap(), retain=False)
    await world.settle()
    assert len(switched) == 1


async def test_failing_light_does_no_harm(world, caplog):
    async def fail(_call):
        raise mqtt.client.HomeAssistantError("no radio")

    world.hass.services.async_register("light", "turn_on", fail)
    await world.lamp()
    await world.until(2)
    world.broker.another_sends(COMMANDS, tap(), retain=False)
    await world.settle()
    assert "Could not switch light.desk: HomeAssistantError" in caplog.text
    assert "no radio" not in caplog.text
    await world.until(32)
    assert len(world.broker.homes) == 2


async def test_refusal_is_logged_without_its_content(world, switched, caplog):
    await world.lamp()
    await world.until(2)
    world.broker.another_sends(COMMANDS, b'{"note": "private"}', retain=False)
    await world.settle()
    assert "Refused a message from TinyDials: malformed" in caplog.text
    ours = [r.getMessage() for r in caplog.records if "tinydials" in r.name]
    assert not [text for text in ours if "private" in text]
    assert not switched


@pytest.mark.parametrize(
    "payload",
    [
        b"\xff\xfe",
        b"[" * 512,
        b"null",
        tap()[:-1] + b', "power": "off"}',
        tap().replace(b'"on"', b"[]"),
        tap().replace(b'"' + LAMP.encode() + b'"', b"{}"),
    ],
)
def test_strange_taps_are_malformed(payload):
    now = {"retained": False, "sending": True, "now": START_TIME}
    assert judge(payload, allowed={LAMP}, seen=(), **now).result == "malformed"


@pytest.mark.parametrize("at", [b"9" * 350, b"-" + b"9" * 350, b"1e999", b"NaN"])
def test_impossible_times_are_expired(at):
    payload = tap().replace(str(START_TIME).encode(), at)
    now = {"retained": False, "sending": True, "now": START_TIME}
    assert judge(payload, allowed={LAMP}, seen=(), **now).result == "expired"


async def test_shutter_rechecks_live_target(world):
    calls = []
    for service in ("turn_on", "turn_off"):
        world.hass.services.async_register("switch", service, calls.append)
    world.registry({"switch.plug": LAMP})
    world.set("switch.plug", "off", "Office")
    entry = await world.install([
        {"id": LAMP, "entity_id": "switch.plug", "control": True}
    ])
    await world.until(2)
    choice = dict(entry.options["entities"][0], show_as="shutter_up")
    world.hass.config_entries.async_update_entry(
        entry, options={**entry.options, "entities": [choice]}
    )
    # Explicit off remains safe even when the reading already says off.
    world.broker.another_sends(COMMANDS, tap(power="off"), retain=False)
    await world.settle()
    assert [call.service for call in calls] == ["turn_off"]
    calls.clear()
    await world.hass.config_entries.async_reload(entry.entry_id)
    await world.settle()
    world.set("switch.plug", "unavailable")
    world.broker.another_sends(COMMANDS, tap(2), retain=False)
    await world.settle()
    assert not calls
    assert rows(world)[LAMP]["state"] == "unavailable"
    for number, (state, power) in enumerate([
        ("off", "off"), ("off", "on"), ("on", "on"), ("on", "off"),
    ], start=3):
        world.set("switch.plug", state)
        await world.settle()
        assert rows(world)[LAMP]["state"] == "ready"
        assert rows(world)[LAMP]["switch_state"] == state
        world.broker.another_sends(COMMANDS, tap(number, power=power), retain=False)
        await world.settle()
        assert [call.service for call in calls] == ["turn_" + power]
        calls.clear()


@pytest.mark.parametrize("permitted", [True, False])
async def test_shutter_stop_permission(world, permitted):
    calls = []
    world.hass.services.async_register("switch", "turn_off", calls.append)
    world.registry({"switch.plug": LAMP})
    world.set("switch.plug", "on", "Office")
    await world.install([{"id": LAMP, "entity_id": "switch.plug", "show_as": "shutter_down",
                          "control": permitted}])
    await world.until(2)
    world.broker.another_sends(COMMANDS, tap(power="off"), retain=False)
    await world.settle()
    assert [call.data["entity_id"] for call in calls] == (["switch.plug"] if permitted else [])


@pytest.mark.parametrize("power", ["on", "off"])
async def test_plug_shown_as_light(world, power):
    calls = []
    world.hass.services.async_register("switch", f"turn_{power}", calls.append)
    world.registry({"switch.plug": LAMP})
    world.set("switch.plug", "off" if power == "on" else "on", "Lamp")
    await world.install([
        {"id": LAMP, "entity_id": "switch.plug", "control": True, "show_as": "light"}
    ])
    await world.until(2)
    assert rows(world)[LAMP]["type"] == "light"
    world.broker.another_sends(COMMANDS, tap(power=power), retain=False)
    await world.settle()
    [call] = calls
    assert (call.domain, call.service, call.data["entity_id"]) == (
        "switch", f"turn_{power}", "switch.plug"
    )


@pytest.mark.parametrize("kind", ["door", "window", "motion", "sensor", "other"])
async def test_conflicting_saved_control(world, switched, kind):
    entry = await world.lamp()
    await world.until(2)
    choice = dict(entry.options["entities"][0], show_as=kind)
    world.hass.config_entries.async_update_entry(
        entry, options={**entry.options, "entities": [choice]}
    )
    world.broker.another_sends(COMMANDS, tap(), retain=False)
    await world.settle()
    assert not switched
    await world.hass.config_entries.async_reload(entry.entry_id)
    await world.settle()
    assert "control" not in world.broker.last["Desk lamp"]
    world.broker.another_sends(COMMANDS, tap(2), retain=False)
    await world.settle()
    assert not switched


@pytest.mark.parametrize("recover", [False, True])
async def test_no_tap_for_published_fallback(world, switched, recover):
    await world.lamp()
    world.set("light.desk", "off", device_class="timestamp")
    await world.until(2)
    assert rows(world)[LAMP]["type"] == "sensor"
    assert "control" not in rows(world)[LAMP]
    if recover:
        # A light drawing again, but no new state to trigger an immediate send.
        world.set("light.desk", "unknown", device_class=None)
        await world.settle()
        assert rows(world)[LAMP]["type"] == "sensor"
    world.broker.another_sends(COMMANDS, tap(), retain=False)
    await world.settle()
    assert not switched


async def test_failed_publish_cannot_enable_control(world, switched, monkeypatch):
    await world.lamp()
    world.set("light.desk", "off", device_class="timestamp")
    await world.until(2)
    assert rows(world)[LAMP]["type"] == "sensor"

    async def fail(*args, **kwargs):
        raise ValueError("not sent")

    with monkeypatch.context() as patch:
        patch.setattr(mqtt, "async_publish", fail)
        world.set("light.desk", "off", device_class=None)
        await world.settle()
        world.broker.another_sends(COMMANDS, tap(), retain=False)
        await world.settle()
        assert rows(world)[LAMP]["type"] == "sensor"
        assert not switched
    await world.until(32)
    assert rows(world)[LAMP]["control"] is True
    world.broker.another_sends(COMMANDS, tap(2, at=32), retain=False)
    await world.settle()
    assert len(switched) == 1
