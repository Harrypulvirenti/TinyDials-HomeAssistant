"""Sends the home message and carries out taps. Joins the rules with Home Assistant."""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import json
import logging
import math
from typing import Any

from homeassistant.components import mqtt
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import SERVICE_TURN_OFF, SERVICE_TURN_ON
from homeassistant.core import (
    CALLBACK_TYPE,
    CoreState,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
    split_entity_id,
)
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util.hass_dict import HassKey

from . import command
from .choices import Choice, Row, look_up
from .clock import Clock
from .const import (
    CALL_TIMEOUT,
    CHOICE_ENTITY_ID,
    CHOICE_ID,
    CONF_ENTITIES,
    CONF_WORD,
    DATA_CLEAR,
    DATA_HOME,
    DATA_STOPPED_BY,
    DOMAIN,
    ISSUE_TAKEN,
    MAX_CALLS,
    MAX_REQUESTS,
    REMEMBER_REQUESTS,
    SHUTTERS,
    command_topic,
    home_topic,
)
from .log_limit import warn
from .owner import BLOCKED, SENDING, Owner, home_of
from .schedule import Schedule
from .topic import async_clear, async_watch

_LOGGER = logging.getLogger(__name__)

# Requests seen, with the time to forget them. Outlives a reload.
SEEN: HassKey[OrderedDict[str, float]] = HassKey(f"{DOMAIN}_seen")


@dataclass(eq=False, slots=True)
class SwitchCall:
    """Each call owns its own reservation, even across a reload or a later tap."""

    answer: command.Answer
    entity_id: str
    shutter: str | None
    publisher: "Publisher"
    following: command.Answer | None = None
    waiting: bool = True


ACTIVE: HassKey[set[SwitchCall]] = HassKey(f"{DOMAIN}_active")

type TinyDialsEntry = ConfigEntry[Publisher]


class Publisher:
    """One installation, from its start until it is unloaded."""

    def __init__(self, hass: HomeAssistant, entry: TinyDialsEntry) -> None:
        """Read what the user chose. Nothing happens before `async_start`."""
        self._hass = hass
        self._entry = entry
        self._clock = Clock(hass)
        self._home: str = entry.data[DATA_HOME]
        self._word: str = entry.options[CONF_WORD]
        self._choices: dict[str, Choice] = {
            choice[CHOICE_ID]: dict(choice) for choice in entry.options[CONF_ENTITIES]
        }
        self._saved: list[Choice] = entry.options[CONF_ENTITIES]
        self._allowed: set[str] = set()
        self._seen = hass.data.setdefault(SEEN, OrderedDict())
        self._active = hass.data.setdefault(ACTIVE, set())
        self._rows: dict[str, Row] = {}
        self._owner = Owner(self._home, entry.data.get(DATA_STOPPED_BY, ()))
        self._schedule = Schedule(
            {
                key: split_entity_id(choice[CHOICE_ENTITY_ID])[0]
                for key, choice in self._choices.items()
            }
        )
        self._online = False
        self._sending_now = False  # a message waits for the broker's confirmation
        self._clearing = False
        self._stopped = False
        self._timer: CALLBACK_TYPE | None = None
        self._stop_tracking: CALLBACK_TYPE | None = None
        self._tracked: set[str] = set()
        self._remove: list[CALLBACK_TYPE] = []

    async def async_start(self, _hass: HomeAssistant) -> None:
        """Begin once Home Assistant has started: before, entities are still missing."""
        hass = self._hass
        self._look_up_all()
        self._remove.append(
            hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED, self._registry_changed
            )
        )
        self._online = mqtt.is_connected(hass)
        self._remove.append(
            mqtt.async_subscribe_connection_status(hass, self._connection_changed)
        )
        self._remove.append(
            await async_watch(
                hass, home_topic(self._word), self._home_received, self._confirmed
            )
        )
        self._remove.append(
            await mqtt.async_subscribe(
                hass, command_topic(self._word), self._command_received, 0, None
            )
        )
        self._clear_old_topics()

    @callback
    def stop(self) -> None:
        """End everything. The kept message stays: clearing it is not decided here."""
        self._stopped = True
        self._discard_waiters()
        while self._remove:
            self._remove.pop()()
        if self._stop_tracking:
            self._stop_tracking()
        self._cancel_timer()
        ir.async_delete_issue(self._hass, DOMAIN, ISSUE_TAKEN)

    @callback
    def repaired(self) -> None:
        """The user says that the other Home Assistant is gone."""
        before = self._owner.state
        self._owner.repaired(self._clock.now())
        self._go_on(before)

    # What comes from the broker

    @callback
    def _connection_changed(self, connected: bool) -> None:
        before = self._owner.state
        self._online = connected
        if connected:
            self._owner.connected()
            self._clear_old_topics()
        else:
            self._owner.disconnected()
        self._go_on(before)

    @callback
    def _confirmed(self) -> None:
        before = self._owner.state
        self._owner.confirmed(self._clock.now())
        self._go_on(before)

    @callback
    def _home_received(self, message: mqtt.ReceiveMessage) -> None:
        before = self._owner.state
        happens = self._owner.kept if message.retain else self._owner.live
        count = len(self._owner.stopped_by)
        ends = self._owner.ends
        happens(self._clock.now(), home_of(message.payload))
        if (before, count, ends) != (
            self._owner.state, len(self._owner.stopped_by), self._owner.ends
        ):
            self._go_on(before)

    @callback
    def _command_received(self, message: mqtt.ReceiveMessage) -> None:
        now = self._clock.now()
        # All entries live equally long. Only the oldest can expire first.
        seen = self._seen
        while seen and next(iter(seen.values())) <= now:
            seen.popitem(last=False)
        answer = command.judge(
            message.payload,
            retained=message.retain,
            sending=not self._stopped and self._owner.state == SENDING,
            now=self._clock.time(),
            allowed=self._allowed,
            seen=seen,
        )
        if answer.result == command.REFRESH:
            self._schedule.ask()
            self._tick()
            return
        if answer.result != command.ACCEPTED:
            self._refuse(answer.result)
            return
        if len(seen) >= MAX_REQUESTS:
            self._refuse("busy")
            return
        target = self._target(answer)
        if target is None:
            self._refuse(command.NOT_ALLOWED)
            return
        entity_id, shutter = target
        for previous in self._active:
            if not previous.waiting or (
                previous.answer.entity != answer.entity and previous.entity_id != entity_id
            ):
                continue
            if (
                shutter and previous.shutter == shutter and previous.publisher is self
                and previous.entity_id == entity_id and previous.answer.entity == answer.entity
            ):
                # Keep even a third tap matching the first. The first can fail.
                seen[answer.request] = now + REMEMBER_REQUESTS
                previous.following = answer
            else:
                self._refuse("busy")
            return
        if len(self._active) >= MAX_CALLS:
            self._refuse("busy")
            return
        seen[answer.request] = now + REMEMBER_REQUESTS
        self._start_call(SwitchCall(answer, entity_id, shutter, self))

    def _discard_waiters(self) -> None:
        for call in self._active:
            if call.publisher is self:
                call.following = None

    def _advance(self, call: SwitchCall) -> None:
        """Release once, including when a timed-out service returns late."""
        call.waiting = False
        answer, call.following = call.following, None
        if answer is None:
            return
        if len(self._active) >= MAX_CALLS:
            self._refuse("busy")
            return
        self._start_call(SwitchCall(answer, call.entity_id, call.shutter, self))

    def _start_call(self, call: SwitchCall) -> None:
        self._active.add(call)
        self._hass.async_create_task(self._switch(call), f"{DOMAIN} switch")

    def _refuse(self, reason: str) -> None:
        warn(self._hass, self._clock.now(), "Refused a message from TinyDials: %s", reason)

    def _target(self, answer: command.Answer) -> tuple[str, str | None] | None:
        """Resolve the stable ID against current options, even before a pending reload."""
        options = self._entry.options
        # Shutdown can begin before the entry unloads, even between taps.
        if self._hass.state is not CoreState.running:
            return None
        if self._stopped or self._owner.state != SENDING or options[CONF_WORD] != self._word:
            return None
        for choice in options[CONF_ENTITIES]:
            if choice[CHOICE_ID] == answer.entity:
                # Recompute the very same row used for publication. The device
                # or its effective drawing may have changed since the last send.
                row, known = look_up(self._hass, self._home, choice)
                shutter = row["type"] in SHUTTERS
                if not row.get("control") or (shutter and row.get("state") != "ready"):
                    return None
                return known[CHOICE_ENTITY_ID], row["type"] if shutter else None
        return None

    async def _switch(self, call: SwitchCall) -> None:
        answer, entity_id = call.answer, call.entity_id
        task = asyncio.current_task()
        assert task is not None

        def expire() -> None:
            # Release the entity even if the service swallows cancellation. Its
            # task still occupies a global place until it actually finishes.
            task.cancel()
            if call.shutter:
                # Give cancellation a turn to free the global slot. If ignored,
                # release the shutter anyway, still counting the old task.
                self._hass.loop.call_soon(self._advance, call)
            else:
                call.waiting = False
            warn(self._hass, self._clock.now(), "Switch call timed out for %s", entity_id)

        deadline = self._clock.call_at(self._clock.now() + CALL_TIMEOUT, expire)
        try:
            if call.shutter and not command.current(answer.at, self._clock.time()):
                self._refuse(command.EXPIRED)
                return
            if answer.entity not in self._allowed or self._target(answer) != (entity_id, call.shutter):
                self._refuse(command.NOT_ALLOWED)
                return
            await self._hass.services.async_call(
                split_entity_id(entity_id)[0],
                SERVICE_TURN_ON if answer.power == "on" else SERVICE_TURN_OFF,
                {"entity_id": entity_id},
                blocking=True,
            )
        except Exception as error:  # noqa: BLE001
            warn(
                self._hass, self._clock.now(),
                "Could not switch %s: %s", entity_id, type(error).__name__,
            )
        finally:
            deadline.cancel()
            self._active.remove(call)
            self._advance(call)

    # What comes from Home Assistant

    def _check_report(self, call: SwitchCall, state: State | None) -> None:
        """A device may confirm a change while the service is still running."""
        if (
            not call.shutter
            and call.waiting
            and state is not None
            and call.entity_id == state.entity_id
            and call.answer.power == state.state
            and self._target(call.answer) == (state.entity_id, call.shutter)
        ):
            call.waiting = False

    @callback
    def _state_changed(self, event: Event[EventStateChangedData]) -> None:
        for call in self._active:
            self._check_report(call, event.data["new_state"])
        self._look_up_all()
        self._tick()

    @callback
    def _registry_changed(
        self, _event: Event[er.EventEntityRegistryUpdatedData]
    ) -> None:
        # Not by entity ID: a deleted entity can come back under another one.
        self._look_up_all()
        self._tick()

    @callback
    def _look_up_all(self) -> None:
        """Bring the rows up to date, and what is remembered about each entity."""
        rows = {}
        for key, choice in self._choices.items():
            rows[key], self._choices[key] = look_up(self._hass, self._home, choice)
        self._rows = rows
        self._track({choice[CHOICE_ENTITY_ID] for choice in self._choices.values()})
        choices = list(self._choices.values())
        # Not after the user saved other choices, just before the reload they cause.
        if choices != self._saved and self._saved == self._entry.options[CONF_ENTITIES]:
            self._saved = choices
            self._hass.config_entries.async_update_entry(
                self._entry, options={**self._entry.options, CONF_ENTITIES: choices}
            )

    @callback
    def _track(self, entity_ids: set[str]) -> None:
        if entity_ids == self._tracked:
            return
        if self._stop_tracking:
            self._stop_tracking()
        self._tracked = entity_ids
        self._stop_tracking = async_track_state_change_event(
            self._hass, entity_ids, self._state_changed
        )

    # What goes to the broker

    @callback
    def _go_on(self, before: str) -> None:
        """After anything that can change who owns the topic."""
        if self._stopped:
            return
        owner = self._owner
        stopped_by = sorted(owner.stopped_by)
        if stopped_by != self._entry.data.get(DATA_STOPPED_BY, []):
            self._hass.config_entries.async_update_entry(
                self._entry,
                data={**self._entry.data, DATA_STOPPED_BY: stopped_by},
            )
        if owner.state != before:
            _LOGGER.debug("The topic of %s: %s", self._word, owner.state)
            if owner.state == SENDING:
                # A report may have arrived during a reload or disconnection.
                for call in self._active:
                    self._check_report(call, self._hass.states.get(call.entity_id))
                self._schedule.begin()
            else:
                self._discard_waiters()
            if owner.state == BLOCKED:
                ir.async_create_issue(
                    self._hass,
                    DOMAIN,
                    ISSUE_TAKEN,
                    is_fixable=True,
                    severity=ir.IssueSeverity.ERROR,
                    translation_key=ISSUE_TAKEN,
                    translation_placeholders={"word": self._word},
                    data={"entry_id": self._entry.entry_id},
                )
            else:
                ir.async_delete_issue(self._hass, DOMAIN, ISSUE_TAKEN)
        self._tick()

    @callback
    def _tick(self) -> None:
        """Do what is due, and come back when the next thing is."""
        self._cancel_timer()
        if self._stopped:
            return
        now = self._clock.now()
        if self._owner.ends <= now:
            before = self._owner.state
            self._owner.pass_time(now)
            self._go_on(before)
            return
        next_at = self._owner.ends
        if self._owner.state == SENDING and not self._sending_now:
            next_at = min(next_at, self._schedule.due(self._rows))
            if next_at <= now:
                self._send(now)
                return
        if next_at < math.inf:
            self._timer = self._clock.call_at(next_at, self._tick).cancel

    @callback
    def _cancel_timer(self) -> None:
        if self._timer:
            self._timer()
            self._timer = None

    @callback
    def _send(self, now: float) -> None:
        self._look_up_all()
        message = {
            "home": self._home,
            "at": round(self._clock.time(), 3),
            "entities": list(self._rows.values()),
        }
        # Revoke immediately. Newly controllable drawings wait until the
        # corresponding message has passed through the MQTT client.
        allowed = {key for key, row in self._rows.items() if row.get("control")}
        self._allowed.intersection_update(allowed)
        self._schedule.sent(now, self._rows)
        self._sending_now = True
        self._entry.async_create_background_task(
            self._hass,
            self._async_send(message, allowed),
            f"{DOMAIN} home message",
        )

    async def _async_send(self, message: dict[str, Any], allowed: set[str]) -> None:
        """Wait for the confirmation, 10 seconds at most. Never sent a second time.

        Whatever happens here, the next message is planned. Only `stop` ends that.
        """
        try:
            await mqtt.async_publish(
                self._hass,
                home_topic(self._word),
                json.dumps(message, ensure_ascii=False),
                qos=1,
                retain=True,
            )
            self._allowed = allowed
        except Exception as error:  # noqa: BLE001
            warn(
                self._hass, self._clock.now(),
                "Home message not sent (%s). The next one is tried as usual",
                type(error).__name__,
            )
        finally:
            self._sending_now = False
            self._tick()

    @callback
    def _clear_old_topics(self) -> None:
        """After a change of the first word, now or when the broker is back."""
        if self._online and not self._clearing and self._entry.data.get(DATA_CLEAR):
            self._clearing = True
            self._entry.async_create_background_task(
                self._hass, self._async_clear_old_topics(), f"{DOMAIN} clear"
            )

    async def _async_clear_old_topics(self) -> None:
        try:
            for word in list(self._entry.data[DATA_CLEAR]):
                if not await async_clear(self._hass, word, self._home):
                    return
                left = [old for old in self._entry.data[DATA_CLEAR] if old != word]
                self._hass.config_entries.async_update_entry(
                    self._entry, data={**self._entry.data, DATA_CLEAR: left}
                )
        finally:
            self._clearing = False
