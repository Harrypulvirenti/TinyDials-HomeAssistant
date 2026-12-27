"""Resource bounds with a simulated broker and a clock that stands still."""

import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import patch

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CoreState, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.tinydials import choices, owner, publisher

from .conftest import HOME, TOPIC, message_of
from .test_integration import LAMP, tap


def test_home_size_before_parsing():
    payload = message_of(HOME).ljust(65_536)
    with patch.object(owner.json, "loads", wraps=owner.json.loads) as parse:
        assert owner.home_of(payload) == HOME
        result = owner.home_of(payload + b" ")
        assert parse.call_count == 1
        assert result == owner.UNREADABLE


def test_full_history_after_restart():
    homes = [f"{i:032x}" for i in range(17)]
    for count in (15, 16, 17):
        current = owner.Owner(HOME, homes[:count])
        current.confirmed(0)
        current.kept(0, homes[-1])
        current.pass_time(90)
        assert current.state == (owner.SENDING if count < 16 else owner.BLOCKED)
        assert len(current.stopped_by) <= 16


async def test_home_flood(world):
    await world.lamp()
    for i in range(1024):
        world.broker.another_sends(TOPIC, message_of(f"{i:032x}"))
        if i == 15:
            await world.settle()
            assert len(world.entry.data["stopped_by"]) == 16
    await world.settle()
    assert len(world.owner.stopped_by) == len(world.entry.data["stopped_by"]) == 16
    assert not world.clock.timers
    await world.reconnect()
    await world.until(90)
    assert world.owner.state == owner.BLOCKED
    world.entry.runtime_data.repaired()
    await world.until(180)
    assert world.owner.state == owner.SENDING


def send(world, payload):
    world.entry.runtime_data._command_received(SimpleNamespace(payload=payload, retain=False))


def warnings(caplog):
    return [
        r.getMessage() for r in caplog.records
        if "tinydials" in r.name and r.levelno >= logging.WARNING
    ]


async def test_full_request_history(world):
    calls = []

    async def record(call):
        calls.append(call)

    world.hass.services.async_register("light", "turn_on", record)
    await world.lamp()
    await world.until(2)
    for i in range(256):
        send(world, tap(i, at=2))
        await asyncio.sleep(0)
    await world.settle()
    assert len(calls) == 256
    for i in range(256, 1024):
        send(world, tap(i, at=2))
    send(world, tap(0, at=2))
    await world.settle()
    assert len(world.hass.data[publisher.SEEN]) == len(calls) == 256
    assert {json.loads(tap(i))["request"] for i in range(256)} == set(world.hass.data[publisher.SEEN])
    await world.hass.config_entries.async_reload(world.entry.entry_id)
    await world.settle()
    await world.until(71.99)
    send(world, tap(1025, at=72))
    await world.settle()
    assert len(calls) == 256
    await world.until(72)
    send(world, tap(1026, at=72))
    await world.settle()
    assert len(calls) == 257
    assert len(world.hass.data[publisher.SEEN]) == 1


@pytest.mark.parametrize("entities, limit", [(1, 1), (9, 8)])
async def test_busy_flood(world, caplog, entities, limit):
    lights = {f"light.lamp{i}": f"{i:032x}" for i in range(entities)}
    world.registry(lights)
    for name in lights:
        world.set(name, "off")
    await world.install([
        {"entity_id": name, "id": key, "control": True} for name, key in lights.items()
    ])
    await world.until(2)
    release = asyncio.Event()
    calls = []

    async def hold(call):
        calls.append(call.data["entity_id"])
        await release.wait()

    world.hass.services.async_register("light", "turn_on", hold)
    try:
        for i in range(512):
            send(world, tap(i, entity=f"{i % entities:032x}", at=2))
            send(world, b"bad")
        await asyncio.sleep(0)
        tasks = [task for task in asyncio.all_tasks() if task.get_name() == "tinydials switch"]
        assert len(tasks) == len(calls) == limit
        assert len(set(calls)) == limit
        assert len(warnings(caplog)) == 1
        assert len(world.hass.data[publisher.SEEN]) == limit
        await world.hass.config_entries.async_reload(world.entry.entry_id)
        async with asyncio.timeout(2):
            while world.owner.state != owner.SENDING:
                await asyncio.sleep(0)
        send(world, tap(600, entity="0" * 32, at=2))
        await asyncio.sleep(0)
        assert len(calls) == limit
    finally:
        release.set()
        await world.settle()
    assert len(calls) == limit
    send(world, tap(601, entity="0" * 32, at=2))
    await world.settle()
    assert len(calls) == limit + 1


@pytest.mark.parametrize("change", ["untick", "replace", "stop", "fallback"])
async def test_check_again_before_call(world, monkeypatch, change):
    calls = []
    world.hass.services.async_register("light", "turn_on", calls.append)
    entry = await world.lamp()
    await world.until(2)
    create = type(world.hass).async_create_task

    def defer(hass, coro, name=None, eager_start=True):
        return create(hass, coro, name, False if name == "tinydials switch" else eager_start)

    monkeypatch.setattr(type(world.hass), "async_create_task", defer)
    send(world, tap())
    if change == "untick":
        choice = dict(entry.options["entities"][0], control=False)
        world.hass.config_entries.async_update_entry(entry, options={**entry.options, "entities": [choice]})
    elif change == "fallback":
        world.set("light.desk", "off", device_class="timestamp")
    elif change == "replace":
        registry = er.async_get(world.hass)
        registry.async_remove("light.desk")
        registry.async_get_or_create("light", "demo", "replacement", suggested_object_id="desk")
    else:
        entry.runtime_data.stop()
    await world.settle()
    assert not calls


@pytest.mark.parametrize("failure", [False, True])
async def test_counted_warnings(world, caplog, failure):
    async def fail(call):
        raise HomeAssistantError("private content")

    world.hass.services.async_register("light", "turn_on", fail)
    await world.lamp()
    await world.until(2)
    for i, t in enumerate([2, 2, 121.99, 122]):
        await world.until(t)
        send(world, tap(i, at=t) if failure else b"bad")
        await world.settle()
        assert len(warnings(caplog)) == (1 if t < 122 else 2)
    assert "2 suppressed" in warnings(caplog)[-1]
    assert "private content" not in caplog.text
    if failure:
        assert "HomeAssistantError" in warnings(caplog)[0]


async def test_publish_errors_do_not_log_content(world, monkeypatch, caplog):
    async def fail(*args, **kwargs):
        raise HomeAssistantError("private content")

    caplog.set_level(logging.DEBUG, logger=publisher.__name__)
    monkeypatch.setattr(publisher.mqtt, "async_publish", fail)
    await world.lamp()
    await world.until(122)
    assert "private content" not in caplog.text
    assert len(warnings(caplog)) == 2
    assert "3 suppressed" in warnings(caplog)[-1]


async def test_read_errors_share_a_limit(world, monkeypatch, caplog):
    def fail(*args):
        raise ValueError("private content")

    monkeypatch.setattr(choices, "read", fail)
    lights = {f"light.lamp{i}": f"{i:032x}" for i in range(64)}
    world.registry(lights)
    for name in lights:
        world.set(name, "off")
    await world.install([{"entity_id": name, "id": key} for name, key in lights.items()])
    assert len(warnings(caplog)) == 1
    assert "private content" not in caplog.text


async def advance_busy(world, t):
    """Run due timers without waiting for deliberately blocked service tasks."""
    world.clock.t = t
    for timer in list(world.clock.timers):
        when, action = timer
        if when <= t and timer in world.clock.timers:
            world.clock.timers.remove(timer)
            action()
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.parametrize("count", [1, 8])
async def test_switch_deadline_releases_places(world, caplog, count):
    lights = {f"light.lamp{i}": f"{i:032x}" for i in range(count)}
    world.registry(lights)
    for name in lights:
        world.set(name, "off")
    await world.install([
        {"entity_id": name, "id": key, "control": True} for name, key in lights.items()
    ])
    await world.until(2)
    release = asyncio.Event()
    calls, cancelled = [], []

    async def hold(call):
        calls.append(call.data["entity_id"])
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.append(call.data["entity_id"])
            raise

    world.hass.services.async_register("light", "turn_on", hold)
    try:
        for i, key in enumerate(lights.values()):
            send(world, tap(i, entity=key, at=2))
        if count == 8:
            await world.hass.config_entries.async_reload(world.entry.entry_id)
            async with asyncio.timeout(2):
                while world.owner.state != owner.SENDING:
                    await asyncio.sleep(0)
        await advance_busy(world, 11.99)
        assert calls == list(lights) and not cancelled
        await advance_busy(world, 12)
        assert sorted(cancelled) == sorted(lights)
        assert len(warnings(caplog)) == 1 and "timed out" in warnings(caplog)[0]
        assert len(calls) == count
        for i, key in enumerate(lights.values()):
            send(world, tap(i, entity=key, at=2))  # no replay after cancellation
            send(world, tap(i + 10, entity=key, at=12))
        await advance_busy(world, 12)
        assert calls == list(lights) * 2
    finally:
        release.set()
        await world.settle()


async def test_ignored_cancellation_stays_bounded(world, caplog):
    await world.lamp()
    await world.until(2)
    release = asyncio.Event()
    started, cancelled = [], []

    async def stubborn(call):
        started.append(call)
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.append(call)
            await release.wait()

    world.hass.services.async_register("light", "turn_on", stubborn)
    try:
        for i in range(12):
            send(world, tap(i, at=world.clock.t))
            await advance_busy(world, world.clock.t + 10)
            assert len(cancelled) == min(i + 1, 8)
        assert len([t for t in asyncio.all_tasks() if t.get_name() == "tinydials switch"]) == 8
        assert len([line for line in warnings(caplog) if "timed out" in line]) == 1
    finally:
        release.set()
        await world.settle()
    send(world, tap(20, at=world.clock.t))
    await world.settle()
    assert len(started) == 9


@pytest.mark.parametrize("late_end", ["return", "timeout"])
async def test_report_allows_next_tap_and_late_end_keeps_new_place(world, late_end):
    await world.lamp()
    await world.until(2)
    calls = []
    first, rest = asyncio.Event(), asyncio.Event()

    async def slow(call):
        calls.append(call.service)
        await (first if len(calls) == 1 else rest).wait()

    for service in ("turn_on", "turn_off"):
        world.hass.services.async_register("light", service, slow)
    try:
        send(world, tap(1, at=2))
        world.set("light.desk", "on")
        await advance_busy(world, 3)
        send(world, tap(2, power="off", at=3))
        await advance_busy(world, 3)
        assert calls == ["turn_on", "turn_off"]
        if late_end == "return":
            first.set()
            await advance_busy(world, 3.5)
        else:
            await advance_busy(world, 12)
        send(world, tap(3, at=world.clock.t))
        await advance_busy(world, world.clock.t)
        assert calls == ["turn_on", "turn_off"]
        world.set("light.desk", "off")
        await advance_busy(world, world.clock.t + 0.1)
        send(world, tap(4, at=world.clock.t))
        await advance_busy(world, world.clock.t)
        assert calls == ["turn_on", "turn_off", "turn_on"]
    finally:
        first.set()
        rest.set()
        await world.settle()


async def install_shutter(world, initial="off"):
    world.registry({"switch.up": LAMP})
    world.set("switch.up", initial)
    await world.install([{"entity_id": "switch.up", "id": LAMP, "control": True,
                          "show_as": "shutter_up"}])
    await world.until(2)


@pytest.mark.parametrize("first,last", [("on", "off"), ("off", "on")])
@pytest.mark.parametrize("mode", ["slow", "reported", "failed", "timeout", "stubborn"])
@pytest.mark.parametrize("reverse_again", [False, True])
async def test_shutter_final_power(world, first, last, mode, reverse_again):
    await install_shutter(world, last)
    release = asyncio.Event()
    calls = []

    async def apply(call):
        power = call.service.removeprefix("turn_")
        calls.append(power)
        if len(calls) == 1:
            if mode == "reported":
                world.set("switch.up", power)
            try:
                await release.wait()
            except asyncio.CancelledError:
                if mode != "stubborn":
                    raise
                await release.wait()
                return
            if mode == "failed":
                raise HomeAssistantError("service failed")
        world.set("switch.up", power)

    for service in ("turn_on", "turn_off"):
        world.hass.services.async_register("switch", service, apply)
    try:
        send(world, tap(1, power=first))
        await advance_busy(world, 2.282)
        send(world, tap(2, power=last))
        await advance_busy(world, 2.55 if reverse_again else 2.452)
        if reverse_again:
            send(world, tap(3, power=first))
            await advance_busy(world, 2.6)
        before_release = calls.copy()
        if mode in ("timeout", "stubborn"):
            await advance_busy(world, 12)
            assert len(calls) == 2
    finally:
        release.set()
        await world.settle()
    expected = first if reverse_again else last
    assert world.hass.states.get("switch.up").state == expected
    assert before_release == [first]
    assert calls == [first, expected]


@pytest.mark.parametrize("first,last", [("on", "off"), ("off", "on")])
@pytest.mark.parametrize("waiting", [True, False])
async def test_shutter_shutdown(world, first, last, waiting):
    hass = world.hass
    hass.set_state(CoreState.starting)
    await install_shutter(world, last)
    await hass.async_start()
    await world.settle()
    await world.until(4)
    release = asyncio.Event()
    calls = []

    async def hold(call):
        calls.append((call.service, hass.state))
        await release.wait()

    @callback
    def stopping(event):
        if not waiting:
            send(world, tap(2, power=last))
        release.set()

    for service in ("turn_on", "turn_off"):
        hass.services.async_register("switch", service, hold)
    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stopping)
    if waiting:
        send(world, tap(1, power=first))
        await advance_busy(world, 4.3)
        send(world, tap(2, power=last))
    expected = [(f"turn_{first}", CoreState.running)] if waiting else []
    assert calls == expected
    await hass.async_stop()
    await world.settle()
    assert release.is_set()
    assert not hass.data[publisher.ACTIVE]
    assert calls == expected


@pytest.mark.parametrize("change", [
    "control", "type", "removed", "renamed", "unavailable", "expired", "unload", "stop", "disconnect",
])
async def test_shutter_waiter_invalidated(world, change):
    await install_shutter(world)
    release = asyncio.Event()
    calls = []

    async def hold(call):
        calls.append(call.service)
        await release.wait()

    for service in ("turn_on", "turn_off"):
        world.hass.services.async_register("switch", service, hold)
    entry = world.entry
    try:
        send(world, tap(1))
        await advance_busy(world, 2.3)
        send(world, tap(2, power="off", at=-32))
        await advance_busy(world, 2.4)
        if change == "expired":
            await advance_busy(world, 3)
        elif change == "stop":
            entry.runtime_data.stop()
        elif change == "unload":
            await world.hass.config_entries.async_unload(entry.entry_id)
        elif change == "disconnect":
            world.broker.disconnect()
        elif change == "renamed":
            er.async_get(world.hass).async_update_entity("switch.up", new_entity_id="switch.office")
            world.set("switch.office", "on")
        elif change == "unavailable":
            world.set("switch.up", "unavailable")
        else:
            choice = dict(entry.options["entities"][0])
            if change == "control":
                choice["control"] = False
            if change == "type":
                choice["show_as"] = "shutter_down"
            rows = [] if change == "removed" else [choice]
            world.hass.config_entries.async_update_entry(
                entry, options={**entry.options, "entities": rows}
            )
    finally:
        release.set()
        await world.settle()
    assert calls == ["turn_on"]


async def test_quick_taps_on_a_slow_light(world):
    await world.lamp()
    await world.until(2)
    release = asyncio.Event()
    calls = []

    async def slow(call):
        state = "on" if call.service == "turn_on" else "off"
        calls.append(state)
        world.set("light.desk", state)
        await release.wait()

    for service in ("turn_on", "turn_off"):
        world.hass.services.async_register("light", service, slow)
    try:
        for i, power in enumerate(["on", "off", "on"]):
            send(world, tap(i, power=power, at=world.clock.t))
            await advance_busy(world, world.clock.t + 1)
        assert calls == ["on", "off", "on"]
    finally:
        release.set()
        await world.settle()
    assert world.hass.states.get("light.desk").state == "on"
    assert world.broker.last["Desk lamp"]["state"] == "on"


async def test_reported_calls_still_count_towards_total(world):
    await world.lamp()
    await world.until(2)
    release = asyncio.Event()
    calls = []

    async def slow(call):
        calls.append(call.service)
        world.set("light.desk", "on" if call.service == "turn_on" else "off")
        await release.wait()

    for service in ("turn_on", "turn_off"):
        world.hass.services.async_register("light", service, slow)
    try:
        for i in range(9):
            send(world, tap(i, power="off" if i % 2 else "on", at=2))
            await advance_busy(world, 2)
        assert len(calls) == 8
    finally:
        release.set()
        await world.settle()


@pytest.mark.parametrize("gap", ["reload", "disconnect"])
async def test_report_while_sending_paused(world, gap):
    await world.lamp()
    await world.until(2)
    release = asyncio.Event()
    calls = []

    async def hold(call):
        calls.append(call.service)
        await release.wait()

    for service in ("turn_on", "turn_off"):
        world.hass.services.async_register("light", service, hold)
    try:
        send(world, tap(1, at=2))
        await advance_busy(world, 2.1)
        assert calls == ["turn_on"]
        if gap == "reload":
            await world.hass.config_entries.async_reload(world.entry.entry_id)
        else:
            world.broker.disconnect()
        assert world.owner.state != owner.SENDING
        world.set("light.desk", "on")
        if gap == "disconnect":
            await advance_busy(world, 2.2)
            world.broker.connect()
        async with asyncio.timeout(2):
            while world.owner.state != owner.SENDING:
                await asyncio.sleep(0)
        await advance_busy(world, 3)
        assert world.broker.last["Desk lamp"]["state"] == "on"
        send(world, tap(2, power="off", at=3))
        await advance_busy(world, 3.1)
        assert calls == ["turn_on", "turn_off"]
        assert len(world.hass.data[publisher.ACTIVE]) == 2
    finally:
        release.set()
        await world.settle()
