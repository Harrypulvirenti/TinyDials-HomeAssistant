"""The setup, the options, the repair and their texts."""

import json
from pathlib import Path
import re
import uuid

from homeassistant.components import mqtt
from homeassistant.components.repairs import DOMAIN as REPAIRS
from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType, InvalidData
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


async def step(flows, form, data):
    if isinstance(data, str):
        data = {"next_step_id": data}
    return await flows.async_configure(form["flow_id"], data)


async def editor(flows, menu, key=None):
    form = await step(flows, menu, "edit")
    if key is not None:
        form = await step(flows, form, {"entity": key})
    assert form["step_id"] in ("details", "binary", "missing")
    return form


async def set_up(world, entities, edits):
    flows = world.hass.config_entries.flow
    menu = await step(flows, await begin(world), page_one(entities))
    assert menu["menu_options"] == ["edit", "save"]
    for key, fields in edits.items():
        form = await editor(flows, menu, key if len(entities) > 1 else None)
        menu = await step(flows, form, fields)
    result = await step(flows, menu, "save")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    world.entry = result["result"]
    await world.settle()
    return world.entry


async def open_options(world):
    flows = world.hass.config_entries.options
    menu = await flows.async_init(world.entry.entry_id)
    assert menu["menu_options"] == ["choose", "edit"]
    return menu


async def choose(world):
    return await step(world.hass.config_entries.options, await open_options(world), "choose")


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
        {LAMP: {"control": True}, TEMPERATURE: {"name": "  Lounge "}, FAN: {"name": " "}},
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
    form = await editor(house.hass.config_entries.flow, form, LAMP)
    assert suggested(form) == {"name": "", "show_as": "automatic", "control": False}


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
    assert form["step_id"] == "ready"


async def test_options(house):
    entry = await set_up(
        house, ["light.desk", "switch.fan"],
        {LAMP: {"control": True, "name": "Desk"}, FAN: {"control": True}},
    )
    await house.until(2)
    form = await choose(house)
    assert suggested(form)["entities"] == ["light.desk", "switch.fan"]
    options = house.hass.config_entries.options
    await step(options, form, page_one(["switch.fan", "light.desk", "sensor.living"]))
    await house.settle()
    menu = await open_options(house)
    form = await editor(options, menu, FAN)
    assert suggested(form)["control"] is True
    menu = await step(options, form, {"control": False})
    assert menu["menu_options"] == ["edit", "save"]
    form = await editor(options, menu, LAMP)
    assert suggested(form)["name"] == "Desk"
    menu = await step(options, form, {"name": "", "control": True})
    assert entry.options["entities"][0]["control"]
    assert entry.options["entities"][1]["name"] == "Desk"
    result = await step(options, menu, "save")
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
    form = await choose(house)
    options = house.hass.config_entries.options
    form = await options.async_configure(
        form["flow_id"], page_one(["light.desk", "sensor.living"])
    )
    assert form["type"] is FlowResultType.CREATE_ENTRY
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
    form = await step(house.hass.config_entries.flow, form, "edit")
    labels = form["data_schema"].schema["entity"].config["options"]
    assert labels == [{"value": LAMP, "label": "Desk lamp (light.desk)"},
                      {"value": FAN, "label": "Desk lamp (switch.fan)"}]


async def test_renamed_entity_keeps_its_name_and_tick_in_the_options(house):
    entry = await set_up(house, ["light.desk"], {LAMP: {"control": True, "name": "Desk"}})
    registry = er.async_get(house.hass)
    registry.async_update_entity("light.desk", new_entity_id="light.office")
    house.hass.states.async_remove("light.desk")
    house.set("light.office", "on", "Desk lamp")
    # Another light takes the old name.
    other = registry.async_get_or_create("light", "x", "x", suggested_object_id="desk")
    house.set("light.desk", "on", "Intruder")
    form = await choose(house)
    assert suggested(form)["entities"] == ["light.office"]
    form = await house.hass.config_entries.options.async_configure(
        form["flow_id"], page_one(["light.office", "light.desk"])
    )
    assert form["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["entities"][0]["name"] == "Desk"
    await house.settle()
    ticks = {c["id"]: c.get("control") for c in entry.options["entities"]}
    assert ticks == {LAMP: True, other.id: None}


async def test_deleted_entity_in_the_options(house):
    entry = await set_up(house, ["light.desk", "switch.fan"], {LAMP: {"control": True}})
    registry = er.async_get(house.hass)
    registry.async_remove("light.desk")
    house.hass.states.async_remove("light.desk")
    await house.settle()
    form = await choose(house)
    assert suggested(form)["entities"] == ["light.desk", "switch.fan"]
    options = house.hass.config_entries.options
    form = await options.async_configure(
        form["flow_id"], page_one(["light.desk", "switch.fan"])
    )
    assert form["type"] is FlowResultType.CREATE_ENTRY
    await house.settle()
    assert [choice["id"] for choice in entry.options["entities"]] == [LAMP, FAN]

    # Its name now belongs to a light nobody chose: saving must not choose that one.
    registry.async_get_or_create("light", "x", "x", suggested_object_id="desk")
    house.set("light.desk", "on", "Intruder")
    form = await choose(house)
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
    for flow, first, menu in (("config", "user", "ready"), ("options", "choose", "init")):
        assert set(texts[flow]["error"]) == {"none", "too_many", "clock", "not_found", "word", "conflict"}
        pages = texts[flow]["step"]
        expected = {first, menu, "edit", "details", "binary", "again"}
        if flow == "options":
            expected.update({"missing", "choose_removed"})
            warning = pages["choose_removed"]
            assert "{removed}" in warning["description"]
            assert {**warning, "description": pages[first]["description"]} == pages[first]
        assert set(pages) == expected
        assert set(pages[first]["sections"]["advanced"]["data"]) == {"word"}
        assert set(pages[menu]["menu_options"]) == {"edit", "save" if flow == "config" else "choose"}
        assert set(pages["again"]["menu_options"]) == {"edit", "save"}
        assert set(pages["details"]["data"]) == {"name", "show_as", "control"}
    assert set(texts["config"]["abort"]) == {"mqtt_missing", "entity_changed"}


async def test_misleading_names(house):
    house.set("switch.fan", "off", "Desk lamp")
    house.set("sensor.living", "21", "Desk lamp (light.desk)")
    house.set("light.other", "on", "control\u202elight.desk\u2066")
    entities = ["light.desk", "switch.fan", "sensor.living", "light.other"]
    flows = house.hass.config_entries.flow
    form = await begin(house)
    form = await flows.async_configure(form["flow_id"], page_one(entities))
    picker = await step(flows, form, "edit")
    labels = [o["label"] for o in picker["data_schema"].schema["entity"].config["options"]]
    assert labels == ["Desk lamp (light.desk)", "Desk lamp (switch.fan)",
                      "Desk lamp (sensor.living)", "other (light.other)"]
    with pytest.raises(probatio.Invalid):
        picker["data_schema"]({"entity": "Desk lamp"})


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
    assert (await choose(house))["last_step"] is True


DRAWINGS = ["light", "switch", "door", "window", "motion", "sensor"]


@pytest.mark.parametrize("domain", ["light", "switch", "binary_sensor", "sensor"])
@pytest.mark.parametrize("kind", ["automatic", *DRAWINGS])
@pytest.mark.parametrize("control", [False, True])
async def test_show_as_matrix(world, domain, kind, control):
    entity = f"{domain}.example"
    world.registry({entity: LAMP})
    world.set(entity, "on", "Example")
    flows = world.hass.config_entries.flow
    menu = await step(flows, await begin(world), page_one([entity]))
    form = await editor(flows, menu)
    schema = form["data_schema"]
    switchable = domain in ("light", "switch")
    assert ("control" in schema.schema) == switchable
    assert ("show_as" in schema.schema) == (domain != "sensor")
    data = {}
    if domain != "sensor" or kind != "automatic":
        data["show_as"] = kind
    if switchable or control:
        data["control"] = control
    if (control and not switchable) or (domain == "sensor" and kind != "automatic"):
        with pytest.raises(probatio.Invalid):
            schema(data)
        return
    if domain != "sensor":
        assert schema.schema["show_as"].config["options"] == ["automatic", *DRAWINGS]
        with pytest.raises(probatio.Invalid):
            schema({"show_as": "temperature"})
    result = await step(flows, form, data)
    if control and kind not in ("automatic", "light", "switch"):
        assert result["errors"] == {"control": "conflict"}
        assert suggested(result)["control"] and suggested(result)["show_as"] == kind
        return
    entry = (await step(flows, result, "save"))["result"]
    world.entry = entry
    await world.settle()
    choice = entry.options["entities"][0]
    assert choice.get("show_as") == (None if kind == "automatic" else kind)
    automatic = domain if switchable else "sensor"
    for value in ("on", "off", "unknown", "unavailable"):
        world.set(entity, value)
        row, known = choices.look_up(world.hass, entry.data["home"], choice)
        assert row["type"] == (automatic if kind == "automatic" else kind)
        assert known["type"] == automatic
        assert row.get("control", False) is control
        assert "unit" not in row
        if value in ("unknown", "unavailable"):
            assert "state" not in row
        else:
            assert row["state"].lower() == value


async def test_conflict_retry_and_cancel(house):
    entry = await set_up(house, ["light.desk"], {LAMP: {"control": True}})
    options = house.hass.config_entries.options
    form = await editor(options, await open_options(house))
    form = await step(options, form, {"name": "Desk", "show_as": "window", "control": True})
    assert suggested(form)["name"] == "Desk"
    menu = await step(options, form, {"name": "Desk", "show_as": "window", "control": False})
    options.async_abort(menu["flow_id"])
    assert entry.options["entities"][0]["control"]
    assert "show_as" not in entry.options["entities"][0]


async def test_show_as_round_trip(world):
    entity = "switch.plug"
    world.registry({entity: FAN})
    world.set(entity, "on", "Lamp")
    entry = await set_up(world, [entity], {FAN: {"show_as": "light"}})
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
    form = await editor(options, await open_options(world))
    assert suggested(form)["show_as"] == "light"
    menu = await step(options, form, {"show_as": "automatic"})
    await step(options, menu, "save")
    await world.settle()
    assert "show_as" not in entry.options["entities"][0]
    assert world.broker.last["Lamp"]["type"] == "switch"


async def test_show_as_full_page(world):
    entities = [f"binary_sensor.s{i}" for i in range(64)]
    for entity in entities:
        world.set(entity, "on", device_class="moisture")
    world.registry({entities[-1]: FAN})
    entry = await set_up(world, entities, {FAN: {"show_as": "motion"}})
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
    for flow in ("config", "options"):
        assert texts[flow]["step"]["details"]["data"]["show_as"]
    assert set(texts["selector"]["show_as"]["options"]) == {
        "automatic", "light", "switch", "door", "window", "motion", "sensor"
    }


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
    world.registry(dict(zip(entities, [LAMP, FAN])))
    await set_up(world, entities, {LAMP: {"show_as": "sensor"}, FAN: {"show_as": drawing}})
    for t, value, text in [(2, "on", opened), (4, "off", closed), (6, "unavailable", None)]:
        for entity in entities:
            world.set(entity, value)
        await world.settle()
        await world.until(t)
        general, specific = world.broker.homes[-1].body["entities"]
        assert (specific["type"], specific.get("state")) == (drawing, value if text else None)
        assert (general["type"], general.get("state")) == ("sensor", text)


@pytest.mark.parametrize("drawing", [None, "light", "door"])
async def test_saved_settings_survive_options(house, drawing):
    # The first two versions stored no drawing. The third allowed a plug as a light.
    choice = {"entity_id": "switch.fan", "id": FAN, "name": "Office", "control": True}
    if drawing:
        choice["show_as"] = drawing
    entry = await house.install([choice], word="home-office")
    await house.until(2)
    options = house.hass.config_entries.options
    form = await editor(options, await open_options(house))
    assert suggested(form) == {
        "name": "Office", "control": drawing != "door", "show_as": drawing or "automatic"
    }
    menu = await step(options, form, {"name": "Office", "show_as": drawing or "automatic"})
    await step(options, menu, "save")
    await house.settle()
    assert entry.options["word"] == "home-office"
    saved = entry.options["entities"][0]
    assert (saved["id"], saved["name"], saved.get("show_as")) == (FAN, "Office", drawing)
    assert saved.get("control", False) is (drawing != "door")


@pytest.mark.parametrize("language", TEXTS)
async def test_translated_form_fields(house, language):
    from homeassistant.helpers.translation import async_get_translations

    for flow in ("config", "options"):
        labels = await async_get_translations(house.hass, language, flow, ["tinydials"])
        prefix = f"component.tinydials.{flow}.step."
        for page, data in TEXTS[language][flow]["step"].items():
            for group in ("menu_options", "data", "data_description"):
                for key, text in data.get(group, {}).items():
                    assert labels[f"{prefix}{page}.{group}.{key}"] == text
        assert labels[prefix + "details.data.show_as"] == {
            "en": "Show as", "es": "Mostrar como", "it": "Mostra come",
        }[language]


@pytest.mark.parametrize("entity,name,label", [
    ("light.desk", "Desk lamp", "Desk lamp (light.desk)"),
    ("switch.fan", "Desk lamp (light.desk)", "Desk lamp (switch.fan)"),
    ("switch.fan", "light.desk", "fan (switch.fan)"),
    ("switch.fan", "Fan\u202e\x00\n\u2066(light.desk)", "Fan (switch.fan)"),
    ("switch.fan", "Fan (light．desk)", "Fan (switch.fan)"),
    ("switch.fan", "W" * 64, "W" * 31 + "… (switch.fan)"),
])
async def test_identity_across_pages(house, entity, name, label):
    house.set(entity, "on", name)
    flows = house.hass.config_entries.flow
    menu = await step(flows, await begin(house), page_one([entity, "sensor.living"]))
    picker = await step(flows, menu, "edit")
    option = picker["data_schema"].schema["entity"].config["options"][0]
    assert option["label"] == label
    form = await step(flows, picker, {"entity": option["value"]})
    assert form["description_placeholders"]["entity"] == label
    menu = await step(flows, form, {"control": True})
    assert menu["description_placeholders"]["entity"] == label
    entry = (await step(flows, menu, "save"))["result"]
    house.entry = entry
    await house.settle()
    assert [c["entity_id"] for c in entry.options["entities"] if c.get("control")] == [entity]


@pytest.mark.parametrize("domain", ["light", "switch", "binary_sensor"])
async def test_drawing_help_by_domain(world, domain):
    entity = f"{domain}.example"
    world.set(entity, "on", "Example")
    flows = world.hass.config_entries.flow
    menu = await step(flows, await begin(world), page_one([entity]))
    form = await editor(flows, menu)
    assert form["step_id"] == ("binary" if domain == "binary_sensor" else "details")
    for language, texts in TEXTS.items():
        for flow in ("config", "options"):
            pages = texts[flow]["step"]
            help_text = pages[form["step_id"]]["data_description"]
            assert "{entity}" in pages["again"]["description"]
            if domain == "binary_sensor":
                assert "control" not in help_text
                assert {"en": "read-only", "es": "solo lectura", "it": "sola lettura"}[language] in help_text["show_as"]
            else:
                for kind in ("automatic", "light", "switch"):
                    assert texts["selector"]["show_as"]["options"][kind] in help_text["show_as"]
                assert help_text["control"].startswith({
                    "en": "Lets a click in the widget switch this device.",
                    "es": "Permite encender o apagar este dispositivo",
                    "it": "Permette di accendere o spegnere questo dispositivo",
                }[language])


@pytest.mark.parametrize("route", ["edit", "choose"])
async def test_old_window_cannot_restore_permission(house, route):
    entry = await set_up(house, ["light.desk"], {LAMP: {"control": True}})
    options = house.hass.config_entries.options
    if route == "edit":
        old = await editor(options, await open_options(house))
        old = await step(options, old, {"name": "Old", "control": True})
        save = "save"
    else:
        old = await choose(house)
        save = page_one(["light.desk"])
    current = await editor(options, await open_options(house))
    current = await step(options, current, {"control": False})
    await step(options, current, "save")
    await house.settle()
    assert "control" not in entry.options["entities"][0]
    result = await step(options, old, save)
    assert (result["type"], result.get("reason")) == ("abort", "options_changed")
    assert "control" not in entry.options["entities"][0]


@pytest.mark.parametrize("bad", ["false", "0", "true", {"on": True}, [], 1, 0, None])
async def test_control_requires_boolean(house, bad):
    flows = house.hass.config_entries.flow
    menu = await step(flows, await begin(house), page_one(["light.desk"]))
    form = await editor(flows, menu)
    schema = form["data_schema"]
    assert schema.schema["control"].serialize()["selector"] == {"boolean": {}}
    with pytest.raises(probatio.Invalid):
        schema({"control": bad})
    with pytest.raises(InvalidData):
        await step(flows, form, {"control": bad})


@pytest.mark.parametrize("stage", ["setup", "ready", "choose", "edit"])
async def test_replacement_during_flow(house, stage):
    if stage in ("setup", "ready"):
        flows = house.hass.config_entries.flow
        form = await begin(house)
        if stage == "ready":
            form = await step(flows, form, page_one(["light.desk"]))
    else:
        entry = await set_up(house, ["light.desk"], {LAMP: {"control": True}})
        flows = house.hass.config_entries.options
        if stage == "choose":
            form = await choose(house)
        else:
            form = await editor(flows, await open_options(house))
            form = await step(flows, form, {"name": "Edited"})
    registry = er.async_get(house.hass)
    registry.async_remove("light.desk")
    other = registry.async_get_or_create("light", "other", "x", suggested_object_id="desk")
    house.set("light.desk", "off", "Replacement")
    assert other.id != LAMP
    result = await step(flows, form, "save" if stage in ("ready", "edit") else page_one(["light.desk"]))
    assert (result["type"], result.get("reason")) == ("abort", "entity_changed")
    if stage in ("choose", "edit"):
        assert entry.options["entities"][0]["id"] == LAMP


async def test_missing_and_renamed_choices(house):
    other = "e1" * 16
    house.registry({"light.desk": LAMP, "light.office": other})
    house.set("light.office", "on", "Desk lamp")
    entry = await set_up(house, ["light.desk", "light.office"], {LAMP: {"control": True}})
    registry = er.async_get(house.hass)
    registry.async_remove("light.desk")
    house.hass.states.async_remove("light.desk")
    registry.async_update_entity("light.office", new_entity_id="light.desk")
    house.hass.states.async_remove("light.office")
    house.set("light.desk", "on", "Desk lamp")
    await house.settle()
    flows = house.hass.config_entries.options
    picker = await step(flows, await open_options(house), "edit")
    old, live = picker["data_schema"].schema["entity"].config["options"]
    assert old["value"] == LAMP and live["value"] == other
    assert "No longer in Home Assistant" in old["label"]
    assert live["label"] == "Desk lamp (light.desk)"
    form = await step(flows, picker, {"entity": LAMP})
    assert form["step_id"] == "missing"
    assert "control" not in form["data_schema"].schema
    with pytest.raises(probatio.Invalid):
        form["data_schema"]({"control": True})
    menu = await step(flows, form, {"name": "Old lamp"})
    await step(flows, menu, "save")
    await house.settle()
    saved, renamed = entry.options["entities"]
    assert saved["control"] is True and "control" not in renamed


@pytest.mark.parametrize("language", TEXTS)
def test_changed_options_texts(language):
    texts = TEXTS[language]
    assert texts["options"]["abort"]["options_changed"]
    for flow in ("config", "options"):
        assert texts[flow]["abort"]["entity_changed"]
    assert texts["options"]["step"]["missing"]["description"]


@pytest.mark.parametrize("route", ["edit", "choose"])
@pytest.mark.parametrize("change", ["name", "measurement"])
async def test_save_after_publisher_refresh(house, route, change):
    entry = await set_up(house, ["sensor.living", "light.desk"], {})
    flows = house.hass.config_entries.options
    if route == "edit":
        form = await editor(flows, await open_options(house), TEMPERATURE)
        form = await step(flows, form, {"name": "Mine"})
        save = "save"
    else:
        form = await choose(house)
        save = page_one(["light.desk", "sensor.living"])
    if change == "name":
        house.set("sensor.living", "22", "Office")
    else:
        house.set("sensor.living", "40", device_class="humidity", unit_of_measurement="%")
    await house.settle()
    latest = dict(entry.options["entities"][0])
    if change == "name":
        assert latest["last_name"] == "Office"
    else:
        assert (latest["type"], latest["unit"]) == ("humidity", "%")
    house.hass.states.async_set("sensor.living", "unavailable")
    await house.settle()
    assert (await step(flows, form, save))["type"] is FlowResultType.CREATE_ENTRY
    if route == "edit":
        assert entry.options["entities"][0] == {**latest, "name": "Mine"}
    else:
        assert entry.options["entities"][1] == latest


async def test_choose_warns_before_removing_reused_ids(house):
    entry = await set_up(house, ["light.desk", "switch.fan", "sensor.living"], {})
    assert (await choose(house))["step_id"] == "choose"
    registry = er.async_get(house.hass)
    for domain, key in (("light", "desk"), ("switch", "fan")):
        registry.async_remove(f"{domain}.{key}")
        registry.async_get_or_create(domain, "x", key, suggested_object_id=key)
        house.set(f"{domain}.{key}", "off", "Replacement")
    await house.settle()
    form = await choose(house)
    assert form["step_id"] == "choose_removed"
    assert suggested(form)["entities"] == ["sensor.living"]
    assert form["description_placeholders"]["removed"] == "Desk lamp (light.desk), Fan (switch.fan)"
    assert len(entry.options["entities"]) == 3
    flows = house.hass.config_entries.options
    form = await step(flows, form, page_one(["sensor.living"], "bad word"))
    assert form["step_id"] == "choose_removed"
    assert (await step(flows, form, page_one(["sensor.living"])))["type"] is FlowResultType.CREATE_ENTRY
    assert [c["id"] for c in entry.options["entities"]] == [TEMPERATURE]
