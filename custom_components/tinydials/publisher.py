"""Sends the home message and carries out taps. Joins the rules with Home Assistant."""

import json
import logging
import math
from typing import Any

from homeassistant.components import mqtt
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import SERVICE_TURN_OFF, SERVICE_TURN_ON
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
    split_entity_id,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util.hass_dict import HassKey

from . import command
from .choices import Choice, Row, find, look_up
from .clock import Clock
from .const import (
    CHOICE_CONTROL,
    CHOICE_ENTITY_ID,
    CHOICE_ID,
    CONF_ENTITIES,
    CONF_WORD,
    DATA_CLEAR,
    DATA_HOME,
    DATA_STOPPED_BY,
    DOMAIN,
    ISSUE_TAKEN,
    REMEMBER_REQUESTS,
    SWITCHABLE,
    command_topic,
    home_topic,
)
from .owner import BLOCKED, SENDING, Owner, home_of
from .schedule import Schedule
from .topic import async_clear, async_watch

_LOGGER = logging.getLogger(__name__)

# Requests seen, with the time to forget them. Outlives a reload.
SEEN: HassKey[dict[str, float]] = HassKey(f"{DOMAIN}_seen")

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
        self._send_failed = False  # and the log says so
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
        happens(self._clock.now(), home_of(message.payload))
        self._go_on(before)

    @callback
    def _command_received(self, message: mqtt.ReceiveMessage) -> None:
        now = self._clock.now()
        seen = self._hass.data.setdefault(SEEN, {})
        for request in [key for key, until in seen.items() if until <= now]:
            del seen[request]
        answer = command.judge(
            message.payload,
            retained=message.retain,
            sending=self._owner.state == SENDING,
            now=self._clock.time(),
            allowed=self._may_be_switched(),
            seen=seen,
        )
        if answer.result == command.REFRESH:
            self._schedule.ask()
            self._tick()
        elif answer.result == command.ACCEPTED:
            seen[answer.request] = now + REMEMBER_REQUESTS
            self._switch(self._may_be_switched()[answer.entity], answer.power)
        else:
            _LOGGER.warning("Refused a message from TinyDials: %s", answer.result)

    def _may_be_switched(self) -> dict[str, str]:
        """The entity ID now of every ticked light and switch, by its ID."""
        return {
            key: entity_id
            for key, choice in self._choices.items()
            if choice.get(CHOICE_CONTROL)
            and (entity_id := find(self._hass, self._home, choice))
            and split_entity_id(entity_id)[0] in SWITCHABLE
        }

    @callback
    def _switch(self, entity_id: str, power: str) -> None:
        async def switch() -> None:
            try:
                await self._hass.services.async_call(
                    split_entity_id(entity_id)[0],
                    SERVICE_TURN_ON if power == "on" else SERVICE_TURN_OFF,
                    {"entity_id": entity_id},
                    blocking=True,
                )
            except HomeAssistantError as error:
                _LOGGER.warning("Could not switch %s: %s", entity_id, error)

        self._hass.async_create_task(switch(), f"{DOMAIN} switch")

    # What comes from Home Assistant

    @callback
    def _state_changed(self, event: Event[EventStateChangedData]) -> None:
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
                self._schedule.begin()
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
        self._schedule.sent(now, self._rows)
        self._sending_now = True
        self._entry.async_create_background_task(
            self._hass,
            self._async_send(message),
            f"{DOMAIN} home message",
        )

    async def _async_send(self, message: dict[str, Any]) -> None:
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
            self._send_failed = False
        except HomeAssistantError as error:
            _LOGGER.debug("Home message not sent: %s", error)
        except Exception as error:  # noqa: BLE001
            # Once until a message goes out again, not every 30 seconds.
            if not self._send_failed:
                self._send_failed = True
                _LOGGER.warning(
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
