"""The setup, the options, the repair and their texts."""

import json
from pathlib import Path
import re
import uuid

from homeassistant.components import mqtt
from homeassistant.components.repairs import DOMAIN as REPAIRS
from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component
import probatio
import pytest

import custom_components.tinydials as integration
from custom_components.tinydials import choices

from .conftest import LARGER, TOPIC, message_of

LAMP, FAN, TEMPERATURE = "a1" * 16, "b2" * 16, "d4" * 16
TEXTS = {
    path.stem: json.loads(path.read_text(encoding="utf-8"))
    for path in (Path(integration.__file__).parent / "translations").glob("*.json")
}


@pytest.fixture
def house(world):
    world.registry({"light.desk": LAMP, "switch.fan": FAN, "sensor.living": TEMPERATURE})
    world.set("light.desk", "on", "Desk lamp")
    world.set("switch.fan", "off", "Fan")
    world.set(
        "sensor.living", "21", "Living room",
        device_class="temperature", unit_of_measurement="°C",
    )
    return world


async def begin(world):
    flows = world.hass.config_entries.flow
    return await flows.async_init("tinydials", context={"source": SOURCE_USER})


def page_one(entities, word="tinydials"):
    return {"entities": entities, "advanced": {"word": word}}


async def set_up(world, entities, page_two):
    """Both pages of the setup."""
    flows = world.hass.config_entries.flow
    form = await begin(world)
    form = await flows.async_configure(form["flow_id"], page_one(entities))
    assert form["step_id"] == "names"
    result = await flows.async_configure(form["flow_id"], page_two)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    world.entry = result["result"]
    await world.settle()
    return world.entry


async def open_options(world):
    form = await world.hass.config_entries.options.async_init(world.entry.entry_id)
    assert form["step_id"] == "init"
    return form


def suggested(form) -> dict:
    """What a page shows before the user changes anything."""
    return {
        str(key): (key.description or {}).get(
            "suggested_value", key.default() if callable(key.default) else None
        )
        for key in form["data_schema"].schema
    }


async def test_setup(house):
    entry = await set_up(
        house,
        ["sensor.living", "light.desk", "switch.fan"],
        {"control": [LAMP], "sensor.living": "  Lounge ", "switch.fan": " "},
    )
    assert re.fullmatch("[0-9a-f]{32}", entry.data["home"])
    assert uuid.UUID(hex=entry.data["home"]).version == 4
    await house.until(2)
    assert house.broker.homes[0].body["entities"] == [
        {"id": TEMPERATURE, "name": "Lounge", "type": "temperature", "unit": "°C", "state": "21"},
        {"id": LAMP, "name": "Desk lamp", "type": "light", "state": "on", "control": True},
        {"id": FAN, "name": "Fan", "type": "switch", "state": "off"},
    ]


async def test_nothing_is_ticked_at_first(house):
    form = await begin(house)
    form = await house.hass.config_entries.flow.async_configure(
        form["flow_id"], page_one(["light.desk", "switch.fan"])
    )
    assert suggested(form) == {"control": [], "show_as": None, "light.desk": "", "switch.fan": ""}


async def test_thirty_entities_take_two_pages(house):
    names = [f"sensor.s{number}" for number in range(30)]
    for name in names:
        house.set(name, "1", name)
    entry = await set_up(house, names, {})
    assert [choice["entity_id"] for choice in entry.options["entities"]] == names


async def test_only_one_installation(house):
    await set_up(house, ["light.desk"], {})
    result = await begin(house)
    assert (result["type"], result["reason"]) == ("abort", "single_instance_allowed")


async def test_without_mqtt(house):
    [broker] = house.hass.config_entries.async_entries(mqtt.DOMAIN)
    await house.hass.config_entries.async_remove(broker.entry_id)
    result = await begin(house)
    assert (result["type"], result["reason"]) == ("abort", "mqtt_missing")


@pytest.mark.parametrize(
    ("entities", "word", "errors", "names"),
    [
        ([], "tinydials", {"entities": "none"}, ""),
        (["sensor.none"], "tinydials", {"entities": "not_found"}, "sensor.none"),
        (["light.desk", "sensor.alarm"], "tinydials", {"entities": "clock"}, "sensor.alarm"),
        (["sensor.boot"], "tinydials", {"entities": "clock"}, "sensor.boot"),
        ([f"sensor.s{n}" for n in range(65)], "tinydials", {"entities": "too_many"}, ""),
        (["light.desk"], "Tiny/dials", {"base": "word"}, ""),
        (["light.desk"], "x-command", {"base": "word"}, ""),
    ],
)
async def test_refused_choices(house, entities, word, errors, names):
    house.set("sensor.alarm", "2026-12-26T14:30:00+00:00", "Alarm", device_class="timestamp")
    house.set("sensor.boot", "2026-12-26T14:30:00+00:00", "Boot", device_class="uptime")
    for number in range(65):
        house.set(f"sensor.s{number}", "1")
    form = await begin(house)
    form = await house.hass.config_entries.flow.async_configure(
        form["flow_id"], page_one(entities, word)
    )
    assert (form["step_id"], form["errors"]) == ("user", errors)
    assert form["description_placeholders"]["names"] == names
    # What the user picked is still there, and can be put right.
    assert suggested(form)["entities"] == entities
    form = await house.hass.config_entries.flow.async_configure(
        form["flow_id"], page_one(["light.desk"])
    )
    assert form["step_id"] == "names"


async def test_options(house):
    entry = await set_up(
        house, ["light.desk", "switch.fan"], {"control": [LAMP, FAN], "light.desk": "Desk"}
    )
    await house.until(2)
    form = await open_options(house)
    assert suggested(form)["entities"] == ["light.desk", "switch.fan"]
    options = house.hass.config_entries.options
    form = await options.async_configure(
        form["flow_id"], page_one(["switch.fan", "light.desk", "sensor.living"])
    )
    assert suggested(form) == {
        "control": [FAN, LAMP], "show_as": None, "switch.fan": "", "light.desk": "Desk", "sensor.living": "",
    }
    # Clearing a name and a tick.
    result = await options.async_configure(form["flow_id"], {"control": [LAMP]})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await house.settle()
    assert [
        (choice["entity_id"], choice.get("name"), choice.get("control"))
        for choice in entry.options["entities"]
    ] == [("switch.fan", None, None), ("light.desk", None, True), ("sensor.living", None, None)]
    # Reloaded by itself, and sent at once.
    assert [row["name"] for row in house.broker.homes[-1].body["entities"]] == [
        "Fan", "Desk lamp", "Living room",
    ]


@pytest.mark.parametrize(
    "attributes",
    [{"friendly_name": 5}, {"friendly_name": ["a"]}, {"device_class": ["a"]}],
    ids=str,
)
async def test_odd_attributes_in_both_forms(house, attributes):
    house.hass.states.async_set("sensor.living", "21", attributes)
    entry = await set_up(house, ["sensor.living", "light.desk"], {})
    form = await open_options(house)
    options = house.hass.config_entries.options
    form = await options.async_configure(
        form["flow_id"], page_one(["light.desk", "sensor.living"])
    )
    assert list(suggested(form)) == ["control", "show_as", "light.desk", "sensor.living"]
    await options.async_configure(form["flow_id"], {})
    assert [c["entity_id"] for c in entry.options["entities"]] == [
        "light.desk",
        "sensor.living",
    ]


async def test_clock_with_an_odd_name_is_refused(house):
    house.hass.states.async_set(
        "sensor.living", "21", {"friendly_name": 5, "device_class": "timestamp"}
    )
    form = await begin(house)
    form = await house.hass.config_entries.flow.async_configure(
        form["flow_id"], page_one(["sensor.living"])
    )
    assert form["errors"] == {"entities": "clock"}
    assert form["description_placeholders"]["names"] == "sensor.living"


async def test_unreadable_entity_in_the_form(house, monkeypatch):
    real = choices.read

    def read(hass, state):
        if state.entity_id == "sensor.living":
            raise RuntimeError("private content")
        return real(hass, state)

    monkeypatch.setattr(choices, "read", read)
    entry = await set_up(house, ["sensor.living", "light.desk"], {})
    assert [c["last_name"] for c in entry.options["entities"]] == [
        "Living room",
        "Desk lamp",
    ]


async def test_same_names_can_be_told_apart(house):
    house.set("switch.fan", "off", "Desk lamp")
    form = await begin(house)
    form = await house.hass.config_entries.flow.async_configure(
        form["flow_id"], page_one(["light.desk", "switch.fan"])
    )
    assert set(suggested(form)) == {
        "control", "show_as", "light.desk", "switch.fan",
    }


async def test_renamed_entity_keeps_its_name_and_tick_in_the_options(house):
    entry = await set_up(house, ["light.desk"], {"control": [LAMP], "light.desk": "Desk"})
    registry = er.async_get(house.hass)
    registry.async_update_entity("light.desk", new_entity_id="light.office")
    house.hass.states.async_remove("light.desk")
    house.set("light.office", "on", "Desk lamp")
    # Another light takes the old name.
    other = registry.async_get_or_create("light", "x", "x", suggested_object_id="desk")
    house.set("light.desk", "on", "Intruder")
    form = await open_options(house)
    assert suggested(form)["entities"] == ["light.office"]
    form = await house.hass.config_entries.options.async_configure(
        form["flow_id"], page_one(["light.office", "light.desk"])
    )
    assert suggested(form) == {"control": [LAMP], "show_as": None, "light.office": "Desk", "light.desk": ""}
    await house.hass.config_entries.options.async_configure(
        form["flow_id"], {"control": [LAMP], "light.office": "Desk"}
    )
    await house.settle()
    ticks = {c["id"]: c.get("control") for c in entry.options["entities"]}
    assert ticks == {LAMP: True, other.id: None}


async def test_deleted_entity_in_the_options(house):
    entry = await set_up(house, ["light.desk", "switch.fan"], {"control": [LAMP]})
    registry = er.async_get(house.hass)
    registry.async_remove("light.desk")
    house.hass.states.async_remove("light.desk")
    await house.settle()
    form = await open_options(house)
    assert suggested(form)["entities"] == ["light.desk", "switch.fan"]
    options = house.hass.config_entries.options
    form = await options.async_configure(
        form["flow_id"], page_one(["light.desk", "switch.fan"])
    )
    await options.async_configure(form["flow_id"], {"control": [LAMP]})
    await house.settle()
    assert [choice["id"] for choice in entry.options["entities"]] == [LAMP, FAN]

    # Its name now belongs to a light nobody chose: saving must not choose that one.
    registry.async_get_or_create("light", "x", "x", suggested_object_id="desk")
    house.set("light.desk", "on", "Intruder")
    form = await open_options(house)
    assert suggested(form)["entities"] == ["switch.fan"]


async def test_repair(house, hass_client):
    await set_up(house, ["light.desk"], {})
    house.broker.another_sends(TOPIC, message_of(LARGER))
    await house.settle()
    issue = ir.async_get(house.hass).async_get_issue("tinydials", "topic_taken")
    assert issue.is_fixable
    assert issue.translation_placeholders == {"word": "tinydials"}

    assert await async_setup_component(house.hass, REPAIRS, {})
    await house.settle()
    client = await hass_client()
    url = "/api/repairs/issues/fix"
    response = await client.post(
        url, json={"handler": "tinydials", "issue_id": "topic_taken"}
    )
    form = await response.json()
    assert (form["type"], form["step_id"]) == ("form", "confirm")
    assert house.owner.state == "blocked"
    response = await client.post(f"{url}/{form['flow_id']}", json={})
    assert (await response.json())["type"] == "create_entry"
    await house.settle()
    assert house.owner.state == "checking"
    await house.until(90)
    assert [message.t for message in house.broker.homes] == [90]
    assert ir.async_get(house.hass).async_get_issue("tinydials", "topic_taken") is None


# The texts


def flat(value, path="") -> dict[str, str]:
    if isinstance(value, str):
        return {path: value}
    return {k: v for key, part in value.items() for k, v in flat(part, f"{path}/{key}").items()}


def test_languages():
    assert set(TEXTS) == {"en", "es", "it"}
    english = flat(TEXTS["en"])
    for language, texts in TEXTS.items():
        translated = flat(texts)
        assert list(translated) == list(english), language
        for key, text in translated.items():
            assert text.strip(), f"{language}{key}"
            fields = re.findall(r"{\w+}", text)
            assert fields == re.findall(r"{\w+}", english[key]), f"{language}{key}"
            if language != "en" and "abort" not in key:
                assert text != english[key], f"{language}{key}"


@pytest.mark.parametrize("language", TEXTS)
def test_every_page_and_error_has_a_text(language):
    texts = TEXTS[language]
    for flow, first in (("config", "user"), ("options", "init")):
        assert set(texts[flow]["error"]) == {"none", "too_many", "clock", "not_found", "word"}
        assert set(texts[flow]["step"]) == {first, "names"}
        page = texts[flow]["step"][first]
        assert set(page["data"]) == {"entities"}
        assert set(page["sections"]["advanced"]["data"]) == {"word"}
    assert set(texts["config"]["abort"]) == {"mqtt_missing"}


async def test_misleading_names(house):
    house.set("switch.fan", "off", "Desk lamp")
    house.set("sensor.living", "21", "Desk lamp (light.desk)")
    house.set("light.other", "on", "control\u202elight.desk\u2066")
    entities = ["light.desk", "switch.fan", "sensor.living", "light.other"]
    flows = house.hass.config_entries.flow
    form = await begin(house)
    form = await flows.async_configure(form["flow_id"], page_one(entities))
    assert set(suggested(form)) == {"control", "show_as", *entities}
    control = form["data_schema"].schema["control"]
    labels = [option["label"] for option in control.config["options"]]
    assert labels == ["light.desk — Desk lamp", "switch.fan — Desk lamp", "light.other — controllight.desk"]
    result = await flows.async_configure(
        form["flow_id"], {"control": [FAN], "light.desk": "Desk", "sensor.living": "Room"}
    )
    house.entry = result["result"]
    await house.settle()
    assert [(c.get("name"), c.get("control")) for c in house.entry.options["entities"]] == [
        ("Desk", None), (None, True), ("Room", None), (None, None)
    ]


async def test_clock_error_identifies_each_entity(house):
    entities = ["sensor.alarm", "sensor.boot"]
    for entity in entities:
        house.set(entity, "0", "Same\u202e", device_class="timestamp")
    form = await begin(house)
    form = await house.hass.config_entries.flow.async_configure(
        form["flow_id"], page_one(entities)
    )
    assert form["description_placeholders"]["names"] == "sensor.alarm, sensor.boot"


async def test_first_page_has_next(house):
    setup = await begin(house)
    assert setup["last_step"] is False
    house.hass.config_entries.flow.async_abort(setup["flow_id"])
    await house.lamp()
    assert (await open_options(house))["last_step"] is False


@pytest.mark.parametrize("language, hint", [
    ("en", "On the next page, tick the lights and switches you want to control"),
    ("es", "En la siguiente página, marca las luces y los interruptores que quieras controlar"),
    ("it", "Nella pagina successiva, seleziona le luci e gli interruttori che vuoi controllare"),
])
def test_control_hint_on_both_first_pages(language, hint):
    for flow, page in (("config", "user"), ("options", "init")):
        assert hint in TEXTS[language][flow]["step"][page]["description"]


DISPLAY_CASES = [
    ("light", "light", ["light", "switch"]),
    ("switch", "switch", ["light", "switch"]),
    ("binary_sensor", "window", ["door", "window", "motion", "sensor"]),
    ("sensor", "temperature", []),
]


@pytest.mark.parametrize("domain,automatic,allowed", DISPLAY_CASES)
async def test_show_as_matrix(world, domain, automatic, allowed):
    entity = f"{domain}.example"
    world.registry({entity: LAMP})
    if domain == "sensor":
        world.set(entity, "21", device_class="temperature", unit_of_measurement="°C")
    else:
        world.set(entity, "on", device_class="window")
    form = await begin(world)
    form = await world.hass.config_entries.flow.async_configure(
        form["flow_id"], page_one([entity])
    )
    schema = form["data_schema"]
    if allowed:
        group = schema.schema["show_as"]
        assert not group.options["collapsed"]
        assert group({}) == {entity: "automatic"}
        assert group.schema.schema[entity].config["options"] == ["automatic", *allowed]
    else:
        assert "show_as" not in schema.schema

    choice = {"entity_id": entity, "id": LAMP}
    home = "ff" * 16
    base, _ = choices.look_up(world.hass, home, choice)
    assert base["type"] == automatic
    for kind in ("automatic", "light", "switch", "door", "window", "motion", "sensor",
                 "temperature", "humidity", "power", "energy", "battery", "air_quality", "other"):
        data = {"show_as": {entity: kind}}
        if kind in allowed or (allowed and kind == "automatic"):
            assert schema(data)["show_as"] == data["show_as"]
        else:
            with pytest.raises(probatio.Invalid):
                schema(data)
        row, known = choices.look_up(world.hass, home, {**choice, "show_as": kind})
        expected = {**base, "type": kind if kind in allowed else automatic}
        if domain == "binary_sensor" and kind == "sensor":
            expected["state"] = "Open"
        assert row == expected
        assert known["type"] == automatic


async def test_show_as_round_trip(world):
    entity = "switch.plug"
    world.registry({entity: FAN})
    world.set(entity, "on", "Lamp")
    entry = await set_up(world, [entity], {"show_as": {entity: "light"}})
    await world.until(2)
    assert world.broker.last["Lamp"] == {"id": FAN, "name": "Lamp", "state": "on", "type": "light"}
    registry = er.async_get(world.hass)
    registry.async_update_entity(entity, new_entity_id="switch.new")
    world.hass.states.async_remove(entity)
    world.set("switch.new", "unavailable", "Lamp")
    await world.settle()
    assert world.broker.last["Lamp"] == {"id": FAN, "name": "Lamp", "type": "light"}
    registry.async_remove("switch.new")
    world.hass.states.async_remove("switch.new")
    await world.settle()
    await world.hass.config_entries.async_reload(entry.entry_id)
    await world.settle()
    assert world.broker.last["Lamp"]["type"] == "light"
    options = world.hass.config_entries.options
    form = await open_options(world)
    form = await options.async_configure(form["flow_id"], page_one(["switch.new"]))
    assert form["data_schema"].schema["show_as"]({}) == {"switch.new": "light"}
    await options.async_configure(form["flow_id"], {"show_as": {"switch.new": "automatic"}})
    await world.settle()
    assert "show_as" not in entry.options["entities"][0]
    assert world.broker.last["Lamp"]["type"] == "switch"


async def test_show_as_full_page(world):
    entities = [f"binary_sensor.s{i}" for i in range(64)]
    for entity in entities:
        world.set(entity, "on", device_class="moisture")
    entry = await set_up(world, entities, {"show_as": {entities[-1]: "motion"}})
    await world.until(2)
    rows = world.broker.homes[-1].body["entities"]
    assert len(rows) == 64
    assert rows[0]["type"] == "sensor"
    assert rows[-1]["type"] == "motion"
    assert rows[-1]["state"] == "on"
    assert entry.options["entities"][-1]["show_as"] == "motion"


@pytest.mark.parametrize("language", TEXTS)
def test_show_as_texts(language):
    texts = TEXTS[language]
    for flow, first in (("config", "user"), ("options", "init")):
        pages = texts[flow]["step"]
        label = pages["names"]["sections"]["show_as"]["name"]
        assert label in pages[first]["description"].split(". ")[-1]
        assert label in pages["names"]["description"]
    assert set(texts["selector"]["show_as"]["options"]) == {
        "automatic", "light", "switch", "door", "window", "motion", "sensor"
    }


@pytest.mark.parametrize("count,collapsed", [(4, False), (5, True)])
async def test_show_as_section_counts_only_eligible_entities(house, count, collapsed):
    entities = [f"binary_sensor.s{i}" for i in range(count)]
    for entity in entities:
        house.set(entity, "on")
    form = await begin(house)
    form = await house.hass.config_entries.flow.async_configure(
        form["flow_id"], page_one(["sensor.living", *entities])
    )
    group = form["data_schema"].schema["show_as"]
    assert group.options["collapsed"] is collapsed
    assert list(group.schema.schema) == entities


@pytest.mark.parametrize("device_class,opened,closed", [
    ("door", "Open", "Closed"),
    ("garage_door", "Open", "Closed"),
    ("window", "Open", "Closed"),
    ("motion", "Detected", "Clear"),
])
async def test_show_as_binary_states(world, device_class, opened, closed):
    entities = ["binary_sensor.contact", "binary_sensor.leak"]
    world.set(entities[0], "on", device_class=device_class)
    world.set(entities[1], "on", device_class="moisture")
    drawing = "door" if device_class == "garage_door" else device_class
    await set_up(world, entities, {"show_as": {entities[0]: "sensor", entities[1]: drawing}})
    for t, value, text in [(2, "on", opened), (4, "off", closed), (6, "unavailable", None)]:
        for entity in entities:
            world.set(entity, value)
        await world.settle()
        await world.until(t)
        general, specific = world.broker.homes[-1].body["entities"]
        assert (specific["type"], specific.get("state")) == (drawing, value if text else None)
        assert (general["type"], general.get("state")) == ("sensor", text)
