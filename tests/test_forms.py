"""The setup, the options, the repair and their texts."""

import json
import re
import uuid
from pathlib import Path

import pytest
from homeassistant.components import mqtt
from homeassistant.components.repairs import DOMAIN as REPAIRS
from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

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
        "sensor.living",
        "21",
        "Living room",
        device_class="temperature",
        unit_of_measurement="°C",
    )
    return world


async def begin(world):
    flows = world.hass.config_entries.flow
    return await flows.async_init("tinydials", context={"source": SOURCE_USER})


def make_row(entity, **changes):
    return {"entity_id": entity, "show_as": "Automatic", "control": False, **changes}


def page_one(entities, word="tinydials"):
    rows = [make_row(e) if isinstance(e, str) else e for e in entities]
    return {"entities": rows, "advanced": {"word": word}}


async def step(flows, form, data):
    return await flows.async_configure(form["flow_id"], data)


async def set_up(world, entities, edits):
    flows = world.hass.config_entries.flow
    rows = []
    for entity in entities:
        registered = er.async_get(world.hass).async_get(entity)
        item = make_row(entity, **edits.get(registered.id if registered else None, {}))
        item["show_as"] = TEXTS["en"]["selector"]["show_as"]["options"].get(
            item["show_as"], item["show_as"]
        )
        rows.append(item)
    result = await step(flows, await begin(world), page_one(rows))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    world.entry = result["result"]
    await world.settle()
    return world.entry


async def choose(world):
    form = await world.hass.config_entries.options.async_init(world.entry.entry_id)
    assert form["type"] == "form" and form["last_step"]
    return form


def suggested(form) -> dict:
    """What a page shows before the user changes anything."""
    return {
        str(key): (key.description or {}).get(
            "suggested_value", key.default() if callable(key.default) else None
        )
        for key in form["data_schema"].schema
    }


def assert_retry(form, expected):
    """Only newly issued row references may differ after validation."""
    rows = suggested(form)["entities"]
    assert len(rows) == len(expected)
    assert len({item["_row"] for item in rows}) == len(rows)
    for item, before in zip(rows, expected, strict=True):
        assert item == {"_row": item["_row"], **before}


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


async def test_thirty_entities_in_one_form(house):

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
    "entities,word,culprit",
    [
        ([], "tinydials", "at least"),
        (["sensor.none"], "tinydials", "sensor.none"),
        (["light.desk", "sensor.alarm", "sensor.boot"], "tinydials", "sensor.alarm, sensor.boot"),
        (["switch.fan", "switch.fan"], "tinydials", "switch.fan"),
        ([f"sensor.s{n}" for n in range(65)], "tinydials", "sensor.s64"),
        (["light.desk"], "Tiny/dials", "word"),
        (["light.desk"], "x-command", "word"),
    ],
)
async def test_refused_choices(house, entities, word, culprit):
    for name, kind in (("alarm", "timestamp"), ("boot", "uptime")):
        house.set(f"sensor.{name}", "0", "Same", device_class=kind)
    for number in range(65):
        house.set(f"sensor.s{number}", "1")
    flows = house.hass.config_entries.flow
    data = page_one(entities, word)
    form = await step(flows, await begin(house), data)
    assert culprit in form["errors"]["base"]
    assert_retry(form, data["entities"])
    assert (await step(flows, form, page_one(["light.desk"])))["type"] == "create_entry"


async def test_options(house):
    entry = await set_up(
        house,
        ["light.desk", "switch.fan"],
        {LAMP: {"control": True, "name": "Desk"}, FAN: {"control": True}},
    )
    await house.until(2)
    form = await choose(house)
    lamp, fan = suggested(form)["entities"]
    assert lamp["name"] == "Desk" and fan["control"]
    fan["control"] = False
    lamp["name"] = ""
    assert entry.options["entities"][0]["name"] == "Desk"
    await step(house.hass.config_entries.options, form, page_one([fan, lamp, "sensor.living"]))
    await house.settle()
    assert [
        (c["entity_id"], c.get("name"), c.get("control")) for c in entry.options["entities"]
    ] == [("switch.fan", None, None), ("light.desk", None, True), ("sensor.living", None, None)]
    assert [r["name"] for r in house.broker.homes[-1].body["entities"]] == [
        "Fan",
        "Desk lamp",
        "Living room",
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
    form = await options.async_configure(form["flow_id"], page_one(["light.desk", "sensor.living"]))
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
    assert "sensor.living" in form["errors"]["base"]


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


@pytest.mark.parametrize("name", ["Desk lamp", "light.desk", "Fan (light．desk)", "W" * 64])
async def test_names_never_bind_rows(house, name):
    house.set("switch.fan", "off", name)
    entry = await set_up(house, ["light.desk", "switch.fan"], {})
    form = await choose(house)
    lamp, fan = suggested(form)["entities"]
    assert fan["entity_id"] == "switch.fan" and not fan["name"]
    fan["control"] = True
    await step(house.hass.config_entries.options, form, page_one([fan, lamp]))
    assert [(c["id"], c.get("control")) for c in entry.options["entities"]] == [
        (FAN, True),
        (LAMP, None),
    ]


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
    [lamp] = suggested(form)["entities"]
    assert lamp["entity_id"] == "light.office"
    form = await house.hass.config_entries.options.async_configure(
        form["flow_id"], page_one([lamp, "light.desk"])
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
    rows = suggested(form)["entities"]
    assert rows[0]["entity_id"] == "light.desk"
    flows = house.hass.config_entries.options
    assert (await step(flows, form, page_one(rows)))["type"] == "create_entry"
    await house.settle()
    assert entry.options["entities"][0]["control"]
    registry.async_get_or_create("light", "x", "x", suggested_object_id="desk")
    house.set("light.desk", "on", "Intruder")
    form = await choose(house)
    rows = suggested(form)["entities"]
    rows[0]["name"] = "Old"
    await step(flows, form, page_one(rows))
    assert entry.options["entities"][0]["id"] == LAMP
    assert entry.options["entities"][0]["name"] == "Old"
    assert (
        "control"
        not in choices.look_up(house.hass, entry.data["home"], entry.options["entities"][0])[0]
    )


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
    response = await client.post(url, json={"handler": "tinydials", "issue_id": "topic_taken"})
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


DRAWINGS = ["shutter_up", "shutter_down", "light", "switch", "door", "window", "motion", "sensor"]


@pytest.mark.parametrize("domain", ["light", "switch", "binary_sensor", "sensor"])
@pytest.mark.parametrize("kind", ["automatic", *DRAWINGS])
@pytest.mark.parametrize("control", [False, True])
async def test_show_as_matrix(world, domain, kind, control):
    entity = f"{domain}.example"
    world.registry({entity: LAMP})
    world.set(entity, "on", "Example")
    flows = world.hass.config_entries.flow
    switchable = domain in ("light", "switch")
    data = page_one(
        [
            make_row(
                entity, show_as=TEXTS["en"]["selector"]["show_as"]["options"][kind], control=control
            )
        ]
    )
    result = await step(flows, await begin(world), data)
    shutter = kind in ("shutter_up", "shutter_down")
    if (shutter and domain != "switch") or (
        control and (not switchable or kind not in ("automatic", "light", "switch") and not shutter)
    ) or (
        domain == "sensor" and kind != "automatic"
    ):
        assert entity in result["errors"]["base"]
        assert_retry(result, data["entities"])
        return
    entry = result["result"]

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
        if shutter:
            assert row["state"] == ("ready" if value in ("on", "off") else "unavailable")
            assert row.get("switch_state") == (value if value in ("on", "off") else None)
        elif value in ("unknown", "unavailable"):
            assert "state" not in row
        else:
            assert row["state"].lower() == value


async def test_conflict_retry_and_cancel(house):
    entry = await set_up(house, ["light.desk"], {LAMP: {"control": True}})
    options = house.hass.config_entries.options
    form = await choose(house)
    rows = suggested(form)["entities"]
    rows[0].update(name="Desk", show_as="Window")
    form = await step(options, form, page_one(rows + ["switch.fan"], "other"))
    assert_retry(form, rows + [make_row("switch.fan")])
    assert "light.desk" in form["errors"]["base"]
    options.async_abort(form["flow_id"])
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
    form = await choose(world)
    rows = suggested(form)["entities"]
    assert rows[0]["show_as"] == "Light"
    rows[0]["show_as"] = "Automatic"
    await step(options, form, page_one(rows))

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

    assert set(texts["selector"]["show_as"]["options"]) == {
        "automatic",
        "shutter_up",
        "shutter_down",
        "light",
        "switch",
        "door",
        "window",
        "motion",
        "sensor",
    }


@pytest.mark.parametrize(
    "device_class,opened,closed",
    [
        ("door", "Open", "Closed"),
        ("garage_door", "Open", "Closed"),
        ("window", "Open", "Closed"),
        ("motion", "Detected", "Clear"),
    ],
)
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


async def test_switch_tick_survives_shutter_selection(house):
    entry = await set_up(house, ["switch.fan"], {FAN: {"control": True}})
    await house.until(2)
    for label, key in [("Shutter up", "shutter_up"), ("Shutter down", "shutter_down")]:
        form = await choose(house)
        rows = suggested(form)["entities"]
        assert rows[0]["control"] is True
        rows[0]["show_as"] = label
        await step(house.hass.config_entries.options, form, page_one(rows))
        await house.settle()
        saved = entry.options["entities"][0]
        assert (saved["id"], saved["show_as"], saved["control"]) == (FAN, key, True)


@pytest.mark.parametrize("drawing", [None, "light", "door"])
async def test_saved_settings_survive_options(house, drawing):
    # The first two versions stored no drawing. The third allowed a plug as a light.
    choice = {"entity_id": "switch.fan", "id": FAN, "name": "Office", "control": True}
    if drawing:
        choice["show_as"] = drawing
    entry = await house.install([choice], word="home-office")
    await house.until(2)
    options = house.hass.config_entries.options
    form = await choose(house)
    rows = suggested(form)["entities"]
    assert rows[0]["name"] == "Office" and rows[0]["control"] is (drawing != "door")
    await step(options, form, page_one(rows, "home-office"))

    await house.settle()
    assert entry.options["word"] == "home-office"
    saved = entry.options["entities"][0]
    assert (saved["id"], saved["name"], saved.get("show_as")) == (FAN, "Office", drawing)
    assert saved.get("control", False) is (drawing != "door")


@pytest.mark.parametrize("change", ["name", "add", "remove", "order", "word"])
async def test_old_window_cannot_restore_permission(house, change):
    entry = await set_up(house, ["light.desk", "switch.fan"], {LAMP: {"control": True}})
    options = house.hass.config_entries.options
    old, current = await choose(house), await choose(house)
    rows = suggested(current)["entities"]
    rows[0]["control"] = False
    await step(options, current, page_one(rows))
    await house.settle()
    draft = suggested(old)["entities"]
    if change == "name":
        draft[0]["name"] = "Old"
    if change == "add":
        draft.append(make_row("sensor.living"))
    if change == "remove":
        draft.pop()
    if change == "order":
        draft.reverse()
    result = await step(options, old, page_one(draft, "other" if change == "word" else "tinydials"))
    assert result["reason"] == "options_changed"
    assert "control" not in entry.options["entities"][0]


@pytest.mark.parametrize("bad", ["false", "0", "true", {"on": True}, [], 1, 0, None])
async def test_control_requires_boolean(house, bad):
    flows = house.hass.config_entries.flow
    result = await step(flows, await begin(house), page_one([make_row("light.desk", control=bad)]))
    assert "light.desk" in result["errors"]["base"]


@pytest.mark.parametrize("stage", ["setup", "options"])
async def test_replacement_during_flow(house, stage):
    if stage == "setup":
        flows, form = house.hass.config_entries.flow, await begin(house)
        rows = [make_row("light.desk")]
    else:
        await set_up(house, ["light.desk"], {LAMP: {"control": True}})
        flows, form = house.hass.config_entries.options, await choose(house)
        rows = suggested(form)["entities"]
    rows[0]["name"] = "Edited"

    registry = er.async_get(house.hass)
    registry.async_remove("light.desk")
    other = registry.async_get_or_create("light", "other", "x", suggested_object_id="desk")
    house.set("light.desk", "off", "Replacement")
    assert other.id != LAMP
    result = await step(flows, form, page_one(rows))
    assert "light.desk" in result["errors"]["base"]
    assert_retry(result, rows)
    if stage == "options":
        assert house.entry.options["entities"][0]["id"] == LAMP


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
    form = await choose(house)
    old, live = suggested(form)["entities"]
    assert old["entity_id"] == live["entity_id"] == "light.desk"
    old["name"] = "Old lamp"
    await step(flows, form, page_one([old, live]))

    await house.settle()
    saved, renamed = entry.options["entities"]
    assert saved["id"] == LAMP and saved["name"] == "Old lamp" and renamed["id"] == other
    assert saved["control"] is True and "control" not in renamed


@pytest.mark.parametrize("route", ["edit", "choose"])
@pytest.mark.parametrize("change", ["name", "measurement"])
async def test_save_after_publisher_refresh(house, route, change):
    entry = await set_up(house, ["sensor.living", "light.desk"], {})
    flows = house.hass.config_entries.options
    form = await choose(house)
    rows = suggested(form)["entities"]
    if route == "edit":
        rows[0]["name"] = "Mine"
    else:
        rows.reverse()
    save = page_one(rows)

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


async def test_row_binding(house):
    entry = await set_up(house, ["light.desk"], {LAMP: {"control": True}})
    flows = house.hass.config_entries.options
    for case in ("unknown", "duplicate", "injected"):
        form = await choose(house)
        [lamp] = suggested(form)["entities"]
        bad = {
            "unknown": [dict(lamp, _row="invalid")],
            "duplicate": [lamp, lamp],
            "injected": [dict(lamp, id=FAN)],
        }[case]
        result = await step(flows, form, page_one(bad))
        assert "light.desk" in result["errors"]["base"]
        if case in ("unknown", "duplicate"):
            assert suggested(result)["entities"][-1]["control"] is False
        flows.async_abort(form["flow_id"])
    form = await choose(house)
    [lamp] = suggested(form)["entities"]
    form = await step(flows, form, page_one([dict(lamp, entity_id="switch.fan")]))
    assert "switch.fan" in form["errors"]["base"]
    [draft] = suggested(form)["entities"]
    assert draft["control"] is False and entry.options["entities"][0]["id"] == LAMP
    await step(flows, form, page_one([draft]))
    [saved] = entry.options["entities"]
    assert saved["id"] == FAN and "control" not in saved


async def test_form_language_is_pinned(house):
    house.hass.config.language = "es"
    flows = house.hass.config_entries.flow
    form = await begin(house)
    house.hass.config.language = "en"
    for bad in ("light", "Light", "Luce", " Luz", ""):
        form = await step(flows, form, page_one([make_row("light.desk", show_as=bad)]))
        assert "light.desk" in form["errors"]["base"]
    result = await step(flows, form, page_one([make_row("light.desk", show_as="Luz")]))
    assert result["result"].options["entities"][0]["show_as"] == "light"


@pytest.mark.parametrize("language", TEXTS)
async def test_one_list(house, language):
    house.hass.config.language = language
    setup = await begin(house)
    assert setup["last_step"] is True and setup["step_id"] == "user"
    house.hass.config_entries.flow.async_abort(setup["flow_id"])
    entry = await house.install(
        [
            {
                "id": FAN,
                "entity_id": "switch.fan",
                "name": "Office",
                "show_as": "light",
                "control": True,
            },
            {"id": LAMP, "entity_id": "light.desk", "show_as": "door"},
        ],
        word="other",
    )
    original = json.loads(json.dumps(entry.options["entities"]))
    form = await house.hass.config_entries.options.async_init(entry.entry_id)
    for page in (setup, form):
        spec = page["data_schema"].schema["entities"].serialize()["selector"]["object"]
        assert spec["multiple"] and spec["label_field"] == "entity_id"
        assert spec["description_field"] == "show_as"
        fields = spec["fields"]
        assert list(fields) == ["entity_id", "name", "show_as", "control"]
        texts = TEXTS[language]["selector"]
        assert [f["label"] for f in fields.values()] == [
            texts["row"]["fields"][k]["name"] for k in fields
        ]
        assert fields["name"]["description"]
        assert fields["control"]["default"] is False
        assert fields["show_as"]["selector"]["select"]["options"] == list(
            texts["show_as"]["options"].values()
        )
    rows = suggested(form)["entities"]
    assert rows[0]["show_as"] == texts["show_as"]["options"]["light"]
    assert not rows[1]["name"]
    assert entry.options["entities"] == original
    result = await step(house.hass.config_entries.options, form, page_one(rows, "other"))
    assert result["type"] == "create_entry"
    assert entry.options == {"word": "other", "entities": original}


async def test_missing_permission(house):
    entry = await set_up(house, ["light.desk", "switch.fan"], {LAMP: {"control": True}})
    for entity in ("light.desk", "switch.fan"):
        er.async_get(house.hass).async_remove(entity)
        house.hass.states.async_remove(entity)
    await house.settle()
    flows = house.hass.config_entries.options
    form = await choose(house)
    lamp, fan = suggested(form)["entities"]
    assert "light.desk" in form["description_placeholders"]["missing"]
    lamp["show_as"] = "Door"
    fan["control"] = True
    result = await step(flows, form, page_one([fan, lamp]))
    assert "switch.fan" in result["errors"]["base"]
    assert_retry(result, [fan, lamp])
    fan["control"] = False
    await step(flows, result, page_one([fan, lamp]))
    assert [c["id"] for c in entry.options["entities"]] == [FAN, LAMP]
    assert all("control" not in c for c in entry.options["entities"])


async def test_new_owner_after_retry(house):
    flows = house.hass.config_entries.flow
    form = await begin(house)
    rows = [make_row("light.desk", control=True)]
    form = await step(flows, form, page_one(rows, "bad word"))
    rows = suggested(form)["entities"]
    house.registry({"light.desk": FAN})
    result = await step(flows, form, page_one(rows))
    assert "light.desk" in result["errors"]["base"]
    assert_retry(result, rows)


async def test_remove_and_add_same_entity_with_control(house):
    entry = await set_up(house, ["light.desk"], {LAMP: {"name": "Old"}})
    form = await choose(house)
    result = await step(
        house.hass.config_entries.options, form, page_one([make_row("light.desk", control=True)])
    )
    assert result["type"] == "create_entry"
    [saved] = entry.options["entities"]
    assert saved["id"] == LAMP and saved["control"] is True and "name" not in saved


@pytest.mark.parametrize("error", ["topic", "conflict", "duplicate", "limit"])
async def test_new_row_changed_after_error(house, error):
    flows = house.hass.config_entries.flow
    items = [make_row("light.desk", control=True, name="Desk")]
    if error == "conflict":
        items.append(make_row("sensor.living", control=True))
    if error == "duplicate":
        items.append(make_row("light.desk"))
    if error == "limit":
        for i in range(64):
            house.set(f"sensor.s{i}", "1")
            items.append(make_row(f"sensor.s{i}"))
    form = await step(
        flows, await begin(house), page_one(items, "bad word" if error == "topic" else "tinydials")
    )
    rows = suggested(form)["entities"]
    assert len({r["_row"] for r in rows}) == len(items)
    rows[0]["entity_id"] = "switch.fan"
    form = await step(flows, form, page_one([rows[0]]))
    assert "switch.fan" in form["errors"]["base"]
    [draft] = suggested(form)["entities"]
    assert draft["control"] is False and draft["name"] == "Desk"
    draft["control"] = True
    result = await step(flows, form, page_one([draft]))
    [saved] = result["result"].options["entities"]
    assert saved["id"] == FAN and saved["control"] is True


@pytest.mark.parametrize("language", TEXTS)
def test_unique_drawing_words(language):
    words = TEXTS[language]["selector"]["show_as"]["options"].values()
    assert len(set(words)) == len(words)


async def test_equal_words_preserve_saved_drawings(house, monkeypatch):
    from custom_components.tinydials import config_flow

    translate = config_flow.async_get_translations

    async def collision(*args):
        labels = dict(await translate(*args))
        if args[2] == "selector":
            for key in ("automatic", "light", "switch"):
                labels["component.tinydials.selector.show_as.options." + key] = "Same"
        return labels

    entry = await set_up(house, ["light.desk", "switch.fan"], {FAN: {"show_as": "light"}})
    monkeypatch.setattr(config_flow, "async_get_translations", collision)
    form = await choose(house)
    rows = suggested(form)["entities"]
    assert [r["show_as"] for r in rows] == ["Same", "Same"]
    rows[0]["name"] = "Edited"
    result = await step(house.hass.config_entries.options, form, page_one(rows[::-1]))
    assert result["type"] == "create_entry"
    assert [c.get("show_as") for c in entry.options["entities"]] == ["light", None]


@pytest.mark.parametrize("language", TEXTS)
async def test_cached_labels_on_wire(house, hass_client, language):
    """The enclosing labels use the same lookup paths available in 0.1.3."""
    house.hass.config.language = language
    await house.lamp()
    assert await async_setup_component(house.hass, "config", {})
    client = await hass_client()
    url = "/api/config/config_entries/options/flow"
    response = await client.post(url, json={"handler": house.entry.entry_id})
    form = await response.json()
    assert form["step_id"] == "choose"
    items, advanced = form["data_schema"]
    assert (items["name"], advanced["name"], advanced["schema"][0]["name"]) == (
        "entities",
        "advanced",
        "word",
    )
    # Frozen outer labels from b3b5c9b. The stale tab has no row translations.
    cached = {
        "en": ("Choose entities", "Entities", "Advanced", "First word of the topic"),
        "es": ("Elegir entidades", "Entidades", "Avanzado", "Primera palabra del tema"),
        "it": ("Scegli entità", "Entità", "Avanzate", "Prima parola del topic"),
    }[language]
    for category, key in (("config", "user"), ("options", form["step_id"])):
        page = TEXTS[language][category]["step"][key]
        section = page["sections"][advanced["name"]]
        assert (
            page["title"],
            page["data"][items["name"]],
            section["name"],
            section["data"][advanced["schema"][0]["name"]],
        ) == cached
    assert advanced["expanded"] is False
    fields = items["selector"]["object"]["fields"]
    for key, field in fields.items():
        assert field["label"].strip() and field["label"] != key
    assert fields["name"]["description"] and fields["control"]["description"]
    rows = items["description"]["suggested_value"]
    assert rows[0]["show_as"] == TEXTS[language]["selector"]["show_as"]["options"]["automatic"]
    rows[0]["name"] = "Read"
    response = await client.post(f"{url}/{form['flow_id']}", json=page_one(rows))
    assert (await response.json())["type"] == "create_entry"
    assert house.entry.options["entities"][0]["name"] == "Read"


async def test_registered_without_state_cannot_gain_control(house):
    entry = await set_up(house, ["light.desk"], {})
    house.hass.states.async_remove("light.desk")
    await house.settle()
    form = await choose(house)
    rows = suggested(form)["entities"]
    rows[0]["control"] = True
    result = await step(house.hass.config_entries.options, form, page_one(rows))
    assert "light.desk" in result["errors"]["base"]
    assert "control" not in entry.options["entities"][0]


async def test_blank_override_follows_rename_after_submit(house):
    entry = await set_up(house, ["light.desk"], {})
    form = await choose(house)
    rows = suggested(form)["entities"]
    assert rows[0]["name"] == ""
    await step(house.hass.config_entries.options, form, page_one(rows))
    await house.settle()
    house.set("light.desk", "off", "Renamed")
    await house.settle()
    assert "name" not in entry.options["entities"][0]
    assert entry.options["entities"][0]["last_name"] == "Renamed"


@pytest.mark.parametrize("entity,drawing", [("light.desk", "retired"), ("sensor.living", "door")])
async def test_unusable_saved_drawing_opens_as_automatic(house, entity, drawing):
    entry = await house.install(
        [
            {
                "id": LAMP if entity == "light.desk" else TEMPERATURE,
                "entity_id": entity,
                "show_as": drawing,
                "control": True,
            }
        ]
    )
    form = await choose(house)
    [item] = suggested(form)["entities"]
    assert item["show_as"] == "Automatic" and item["control"] is False
    await step(house.hass.config_entries.options, form, page_one([item]))
    [saved] = entry.options["entities"]
    assert "show_as" not in saved and "control" not in saved
