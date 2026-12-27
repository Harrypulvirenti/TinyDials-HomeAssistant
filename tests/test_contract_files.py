"""Every example of the contract that concerns the integration, against its real code."""

import asyncio
import json

from homeassistant.helpers import issue_registry as ir
import pytest

from custom_components.tinydials import command
from custom_components.tinydials.choices import find
from custom_components.tinydials.const import command_topic, home_topic, valid_word
from custom_components.tinydials.owner import Owner
from custom_components.tinydials.reading import clean, read

from .conftest import COMMANDS, HOME, START_TIME, TOPIC, cases, contract, message_of

HOME_MESSAGE = contract("home.json")
OWNERSHIP = contract("ownership.json")
SENDING = contract("sending.json")

# What Home Assistant has, so that its message is the one in home.json.
IN_HOME_ASSISTANT = {
    "a1": ("light.desk", "on", {}),
    "b2": ("switch.fan", "off", {}),
    "c3": ("light.hall", "off", {}),
    "d4": ("sensor.living", "22.46", {"device_class": "temperature", "unit_of_measurement": "°C"}),
    "e5": ("sensor.bath", "57.8", {"device_class": "humidity", "unit_of_measurement": "%"}),
    "f6": ("sensor.air", "12.44", {"device_class": "pm25", "unit_of_measurement": "µg/m³"}),
    "07": ("sensor.washer", "2346", {"device_class": "power", "unit_of_measurement": "W"}),
    "18": ("sensor.house", "8640", {"device_class": "energy", "unit_of_measurement": "Wh"}),
    "29": ("sensor.lock", "81", {"device_class": "battery", "unit_of_measurement": "%"}),
    "3a": ("binary_sensor.front", "off", {"device_class": "door"}),
    "4b": ("binary_sensor.kitchen", "on", {"device_class": "window"}),
    "5c": ("binary_sensor.hall", "off", {"device_class": "motion"}),
    "6d": ("binary_sensor.laundry", "off", {"device_class": "moisture"}),
    "7e": ("sensor.soil", "unavailable", {"device_class": "humidity", "unit_of_measurement": "%"}),
    "81": ("switch.up", "off", {}),
    "82": ("switch.down", "on", {}),
    None: ("sensor.sun_next_event", "Sunrise", {}),
}


async def install_home(world):
    """The home of home.json, plus an entity nobody chose."""
    world.registry(
        {entity: key * 16 for key, (entity, _, _) in IN_HOME_ASSISTANT.items() if key}
        | {"light.secret": "99" * 16}
    )
    world.set("light.secret", "on", "Secret safe")
    choices = []
    for row, (entity, state, attributes) in zip(
        HOME_MESSAGE["entities"], IN_HOME_ASSISTANT.values(), strict=True
    ):
        world.set(entity, state, row["name"], icon="mdi:secret", **attributes)
        choice = {"id": row["id"], "entity_id": entity}
        if row["type"].startswith("shutter_"):
            choice["show_as"] = row["type"]
        choices.append(choice | ({"control": True} if row.get("control") else {}))
    return await world.install(choices)


async def test_home_message(world):
    """The message is the example, byte for byte, but for the time."""
    await install_home(world)
    await world.until(2)
    [message] = world.broker.homes
    expected = {**HOME_MESSAGE, "at": START_TIME + 2}
    assert message.payload == json.dumps(expected, ensure_ascii=False).encode()
    assert (message.topic, message.qos, message.retain) == (TOPIC, 1, True)


@cases(contract("conversions.json"))
async def test_conversions(world, case):
    ha = case["ha"]
    entity_id = f"{ha['domain']}.example"
    if "display_precision" in ha:
        world.registry(
            {entity_id: "a1" * 16},
            **{
                entity_id.replace(".", "_"): {
                    "options": {"sensor": {"display_precision": ha["display_precision"]}}
                }
            },
        )
    keys = ("device_class", "unit_of_measurement")
    world.set(entity_id, ha["state"], ha.get("name"), **{k: ha[k] for k in keys if k in ha})
    state = world.hass.states.get(entity_id)
    if ha["state"] != state.state:  # Home Assistant shortens nothing here
        pytest.fail("Home Assistant changed the example")
    reading = read(world.hass, state)
    if case["row"] is None:
        assert reading is None
        return
    row = {"name": clean(state.name)} if "name" in ha else {}
    row["type"] = reading.type
    row |= {"unit": reading.unit} if reading.unit is not None else {}
    row |= {"state": reading.state} if reading.state is not None else {}
    assert row == case["row"]


@cases(contract("choices.json"))
async def test_choices(world, case):
    """Whose state is sent, and whom a tap switches."""
    world.registry(case["registry"])
    calls = []
    for domain in ("light", "switch"):
        world.hass.services.async_register(domain, "turn_off", calls.append)
    for entity_id in case["states"]:
        world.set(entity_id, "on", entity_id)
    assert case["home"] == HOME
    assert find(world.hass, HOME, case["choice"]) == case["entity"]
    await world.install([case["choice"]])
    await world.until(2)
    [row] = world.broker.homes[-1].body["entities"]
    assert ("state" in row) is (case["entity"] is not None)
    tap = {
        "entity": case["choice"]["id"],
        "power": "off",
        "at": START_TIME + 2,
        "request": "6F9619FF-8B86-4D01-B42D-00CF4FC964FF",
    }
    world.broker.another_sends(COMMANDS, json.dumps(tap).encode(), retain=False)
    await world.settle()
    switched = [call.data["entity_id"] for call in calls]
    assert switched == ([case["entity"]] if case["controls"] else [])


@cases(SENDING["cases"])
async def test_sending(world, case):
    """Through Home Assistant and the broker, second by second."""
    classes = {"door": "door", "leak": "moisture", "power": "power"}
    raw = {"Dry": "off", "Wet": "on", None: "unavailable"}
    ids, choices, domains = {}, [], {}
    for number, start in enumerate(SENDING["start"]):
        key, row = start["entity"], start["row"]
        domains[key] = f"{start['domain']}.{key}"
        ids[domains[key]] = f"{number:032x}"
        attributes = {"device_class": classes[key]} if key in classes else {}
        if "unit" in row:
            attributes["unit_of_measurement"] = row["unit"]
        world.set(domains[key], raw.get(row["state"], row["state"]), row["name"], **attributes)
        choices.append({"id": f"{number:032x}", "entity_id": domains[key]})
    world.registry(ids)
    world.broker.kept[TOPIC] = message_of(HOME)
    await world.install(choices)

    for event in case["events"]:
        await world.until(event["t"])
        if "broker" in event:
            (world.broker.connect if event["broker"] else world.broker.disconnect)()
        elif "refresh" in event:
            world.broker.another_sends(COMMANDS, b'{"refresh": true}', retain=False)
        else:
            entity_id = domains[event["entity"]]
            state = world.hass.states.get(entity_id).state
            if "state" in event:
                state = raw.get(event["state"], event["state"])
            world.set(entity_id, state, event.get("name"))
        await world.settle()
    await world.until(case["until"])

    first, *later = world.broker.homes
    keys = [start["entity"] for start in SENDING["start"]]
    rows = dict(zip(keys, first.body["entities"], strict=True))
    assert first.t == 0
    assert [{k: v for k, v in row.items() if k != "id"} for row in rows.values()] == [
        start["row"] for start in SENDING["start"]
    ]
    sent = []
    for message in later:
        now = dict(zip(keys, message.body["entities"], strict=True))
        changed = {
            key: {
                field: now[key].get(field)
                for field in now[key] | rows[key]
                if now[key].get(field) != rows[key].get(field)
            }
            for key in keys
            if now[key] != rows[key]
        }
        sent.append({"t": message.t, "changed": changed})
        rows = now
    assert sent == case["sent"]


@cases(OWNERSHIP["topics"])
def test_topics(case):
    word = case["word"]
    assert valid_word(word) is (case["home"] is not None)
    if valid_word(word):
        assert (home_topic(word), command_topic(word)) == (case["home"], case["command"])


@cases(OWNERSHIP["start"])
async def test_ownership_start(world, case):
    """What the check of the topic ends in, and when."""
    if case["kept"] is not None:
        world.broker.kept[TOPIC] = message_of(case["kept"])
    await world.lamp()
    for event in case["later"]:
        await world.until(event["t"])
        assert not world.broker.homes
        world.broker.another_sends(TOPIC, message_of(event["home"]))
        await world.settle()
    await world.until(100)
    blocked = ir.async_get(world.hass).async_get_issue("tinydials", "topic_taken")
    assert (blocked is not None) is (case["result"] == "blocked")
    if case["result"] == "send":
        assert world.broker.homes[0].t == case["after"]
    else:
        assert not world.broker.homes
        assert world.clock.t > case["after"]


@cases(OWNERSHIP["sending"])
def test_ownership_while_sending(case):
    owner = Owner(case["home"])
    owner.confirmed(0)
    owner.pass_time(2)
    assert owner.state == "sending"
    owner.live(3, case["sees"])
    assert owner.state == ("sending" if case["result"] == "go on" else "checking")


@cases(OWNERSHIP["courses"])
async def test_ownership_courses(world, case):
    """One installation over time, with its real subscriptions and messages."""
    begins, broker = case["begins"], world.broker
    # Somebody must have blocked it. Where the example names nobody, it is another home,
    # which the repair in these examples forgets.
    stopped_by = case["stopped_by"] or (["dd" * 16] if begins == "blocked" else [])
    broker.kept[TOPIC] = message_of(HOME)
    if begins == "checking":
        broker.disconnect()
    await world.lamp(stopped_by=stopped_by)
    assert world.owner.state == begins

    states, last = [], begins

    def watch():
        nonlocal last
        if world.owner.state != last:
            last = world.owner.state
            states.append({"t": world.clock.t, "is": last})
        issue = ir.async_get(world.hass).async_get_issue("tinydials", "topic_taken")
        assert (issue is not None) is (last == "blocked")

    world.watch = watch
    events = case["events"]
    for number, event in enumerate(events):
        await world.until(event["t"])
        match event["is"]:
            case "connected":
                broker.confirms_subscriptions = False
                broker.disconnect()
                broker.connect()
            case "confirmed":
                broker.kept.pop(TOPIC, None)
                after = events[number + 1 : number + 2]
                if after and after[0]["is"] == "kept":
                    broker.kept[TOPIC] = message_of(after[0]["home"])
                broker.confirm_subscriptions()
            case "live":
                broker.another_sends(TOPIC, message_of(event["home"]))
            case "repaired":
                world.entry.runtime_data.repaired()
        await world.settle()
    await world.until(case["until"])
    assert states == case["states"]
    assert world.entry.data["stopped_by"] == case["remembers"]
    # Not one message while it was not allowed to send.
    phases = [{"t": -1, "is": begins}, *states]
    for message in broker.homes:
        assert "sending" in [p["is"] for p in phases if p["t"] <= message.t][-2:]
        if message.t not in [p["t"] for p in phases]:
            assert [p["is"] for p in phases if p["t"] <= message.t][-1] == "sending"


@cases(OWNERSHIP["clearing"])
async def test_ownership_clearing(world, case):
    broker = world.broker
    broker.kept[TOPIC] = message_of(HOME)
    entry = await world.lamp()
    assert world.owner.state == "sending"
    if case["holds"] != HOME:
        broker.another_sends(TOPIC, message_of(case["holds"]))
        await world.settle()
        if case["holds"] is None:
            assert TOPIC not in broker.kept
    before = broker.kept.get(TOPIC)
    if not case["connected"]:
        broker.disconnect()
        await world.settle()
    if case["why"] == "removed":
        await world.hass.config_entries.async_remove(entry.entry_id)
    else:
        world.hass.config_entries.async_update_entry(
            entry, options={**entry.options, "word": "tinydials-cabin"}
        )
        await world.hass.config_entries.async_reload(entry.entry_id)
    await world.settle()
    await wait_for_clearing()
    await world.settle()

    if case["result"] == "clear":
        assert TOPIC not in broker.kept
        assert (broker.homes[-1].payload, broker.homes[-1].retain) == (b"", True)
    else:
        assert broker.kept.get(TOPIC) == before
    if not case["connected"]:
        broker.connect()
        await world.settle()
        await wait_for_clearing()
        assert (TOPIC in broker.kept) is (case["result"] == "leave")


async def wait_for_clearing():
    """The old topic is watched for a moment of real time (shortened in conftest)."""
    await asyncio.sleep(0.15)


@cases(contract("commands.json"))
def test_commands(case):
    """The rules. That a tap reaches them is tested in test_integration.py."""
    answer = command.judge(
        case["payload"].encode(),
        retained=case["retained"],
        sending=case.get("sending", True),
        now=case["now"],
        allowed={r["id"] for r in HOME_MESSAGE["entities"] if r.get("control")},
        seen=case.get("seen", ()),
    )
    # The envelope is valid. The live target check below enforces on-only drawings.
    assert answer.result == case.get("envelope", case["result"])
    if answer.result == "accepted":
        tap = json.loads(case["payload"])
        assert (answer.entity, answer.power) == (tap["entity"], tap["power"])


@cases(contract("commands.json"))
async def test_commands_through_the_broker(world, case):
    """The same taps through MQTT. Only an accepted one switches anything."""
    calls = []
    for domain in ("light", "switch", "sensor"):
        for service in ("turn_on", "turn_off", "toggle"):
            world.hass.services.async_register(domain, service, calls.append)
    world.broker.kept[TOPIC] = message_of(HOME)
    await install_home(world)
    if not case.get("sending", True):
        await world.reconnect_unconfirmed()
    world.clock.t = 10
    world.clock.time = lambda: case["now"]
    payload = case["payload"].encode()
    if case.get("seen"):
        world.broker.another_sends(COMMANDS, payload, retain=False)
        await world.settle()
        calls.clear()
    sent = len(world.broker.homes)
    world.broker._deliver(COMMANDS, payload, retain=case["retained"])
    await world.settle()
    if case["result"] == "accepted":
        tap = json.loads(payload)
        [call] = calls
        entity = IN_HOME_ASSISTANT[tap["entity"][:2]][0]
        assert (call.domain, call.service) == (entity.split(".")[0], f"turn_{tap['power']}")
        assert call.data == {"entity_id": entity}
    else:
        assert not calls
    assert len(world.broker.homes) == sent + (case["result"] == "refresh")
