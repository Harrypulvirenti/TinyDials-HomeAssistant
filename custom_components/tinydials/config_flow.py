"""Setup and options: one list of entities, then controls, display types and names on one page."""

from collections.abc import Iterable
from typing import Any
import unicodedata
import uuid

import probatio

from homeassistant.components import mqtt
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryBaseFlow,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
    OptionsFlowWithReload,
)
from homeassistant.core import callback, split_entity_id
from homeassistant.data_entry_flow import section
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    EntityFilterSelectorConfig,
    EntitySelector,
    EntitySelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)

from .choices import Choice, find, id_of, look_up
from .const import (
    CHOICE_CONTROL,
    CHOICE_ENTITY_ID,
    CHOICE_ID,
    CHOICE_LAST_NAME,
    CHOICE_NAME,
    CHOICE_SHOW_AS,
    CONF_ENTITIES,
    CONF_WORD,
    DATA_HOME,
    DEFAULT_WORD,
    DOMAIN,
    DOMAINS,
    MAX_ENTITIES,
    SWITCHABLE,
    valid_word,
)
from .reading import can_choose, clean, device_class_of, display_types

SECTION_ADVANCED = "advanced"
AUTOMATIC = "automatic"
FIELD_CONTROL = "control"


class ChoiceForms(ConfigEntryBaseFlow):
    """The two pages, the same for the setup and the options."""

    _home: str
    _word: str = DEFAULT_WORD
    _choices: list[Choice]
    _first_page: str

    def _finish(self, options: dict[str, Any]) -> ConfigFlowResult:
        raise NotImplementedError

    async def _pick(self, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        """Page one: which entities, in which order."""
        errors: dict[str, str] = {}
        names = ""
        picked = [entity_id for entity_id, _ in self._shown_choices()]
        word = self._word
        if user_input is not None:
            registry = er.async_get(self.hass)
            picked = list(
                dict.fromkeys(
                    er.async_resolve_entity_id(registry, entity_id) or entity_id
                    for entity_id in user_input[CONF_ENTITIES]
                )
            )
            word = user_input[SECTION_ADVANCED][CONF_WORD].strip()
            choices = {entity_id: self._choose(entity_id) for entity_id in picked}
            if missing := [key for key, choice in choices.items() if choice is None]:
                errors[CONF_ENTITIES] = "not_found"
                names = ", ".join(missing)
            elif clocks := [key for key in picked if self._is_clock(key)]:
                errors[CONF_ENTITIES] = "clock"
                names = ", ".join(clocks)
            elif not picked:
                errors[CONF_ENTITIES] = "none"
            elif len(picked) > MAX_ENTITIES:
                errors[CONF_ENTITIES] = "too_many"
            if not valid_word(word):
                errors["base"] = "word"
            if not errors:
                self._word = word
                self._choices = [choice for choice in choices.values() if choice]
                return await self.async_step_names()
        return self.async_show_form(
            step_id=self._first_page,
            last_step=False,
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_ENTITIES, description={"suggested_value": picked}
                    ): EntitySelector(
                        EntitySelectorConfig(
                            multiple=True,
                            reorder=True,
                            filter=EntityFilterSelectorConfig(domain=list(DOMAINS)),
                        )
                    ),
                    probatio.Required(SECTION_ADVANCED): section(
                        probatio.Schema(
                            {probatio.Required(CONF_WORD, default=word): TextSelector()}
                        ),
                        {"collapsed": "base" not in errors},
                    ),
                }
            ),
            errors=errors,
            description_placeholders={"names": names, "limit": str(MAX_ENTITIES)},
        )

    async def async_step_names(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Page two: controls, display types and short names."""
        # Page one deduplicates entity IDs. Friendly names cannot shadow a field
        # or the control selector, and are never used to bind submitted values.
        switchable = [
            choice
            for choice in self._choices
            if split_entity_id(choice[CHOICE_ENTITY_ID])[0] in SWITCHABLE
        ]
        if user_input is not None:
            shown = user_input.get(CHOICE_SHOW_AS, {})
            ticked = user_input.get(FIELD_CONTROL, [])
            for choice in self._choices:
                entity_id = choice[CHOICE_ENTITY_ID]
                if entity_id in shown:
                    if shown[entity_id] == AUTOMATIC:
                        choice.pop(CHOICE_SHOW_AS, None)
                    else:
                        choice[CHOICE_SHOW_AS] = shown[entity_id]
                choice.pop(CHOICE_NAME, None)
                choice.pop(CHOICE_CONTROL, None)
                if name := clean(user_input.get(entity_id, "")):
                    choice[CHOICE_NAME] = name
                if choice in switchable and choice[CHOICE_ID] in ticked:
                    choice[CHOICE_CONTROL] = True
            return self._finish({CONF_WORD: self._word, CONF_ENTITIES: self._choices})

        fields: dict[Any, Any] = {}
        if switchable:
            fields[
                probatio.Optional(
                    FIELD_CONTROL,
                    default=[
                        choice[CHOICE_ID]
                        for choice in switchable
                        if choice.get(CHOICE_CONTROL)
                    ],
                )
            ] = SelectSelector(
                SelectSelectorConfig(
                    options=[
                        SelectOptionDict(
                            value=choice[CHOICE_ID], label=self._label(choice)
                        )
                        for choice in switchable
                    ],
                    multiple=True,
                    mode=SelectSelectorMode.LIST,
                )
            )
        displays: dict[Any, Any] = {}
        for choice in self._choices:
            entity_id = choice[CHOICE_ENTITY_ID]
            if types := display_types(split_entity_id(entity_id)[0]):
                saved = choice.get(CHOICE_SHOW_AS)
                displays[
                    probatio.Optional(entity_id, default=saved if saved in types else AUTOMATIC)
                ] = SelectSelector(
                    SelectSelectorConfig(
                        options=[AUTOMATIC, *types],
                        translation_key=CHOICE_SHOW_AS,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                )
        if displays:
            fields[probatio.Optional(CHOICE_SHOW_AS)] = section(
                probatio.Schema(displays), {"collapsed": len(displays) > 4}
            )
        for choice in self._choices:
            fields[
                probatio.Optional(
                    choice[CHOICE_ENTITY_ID],
                    description={"suggested_value": choice.get(CHOICE_NAME, "")},
                )
            ] = TextSelector()
        return self.async_show_form(
            step_id="names", data_schema=probatio.Schema(fields), last_step=True
        )

    @callback
    def _shown_choices(self) -> Iterable[tuple[str, Choice]]:
        """The choices the list can show, by entity ID.

        It cannot show a deleted entity whose entity ID now belongs to another one:
        saving would choose that other one without anybody asking for it.
        """
        for choice in self._choices:
            entity_id = find(self.hass, self._home, choice)
            if entity_id is None:
                entity_id = choice[CHOICE_ENTITY_ID]
                if id_of(self.hass, self._home, entity_id) is not None:
                    continue
            yield entity_id, choice

    @callback
    def _choose(self, entity_id: str) -> Choice | None:
        """The stored choice behind an entity ID, or a new one. None: no such entity."""
        choice_id = id_of(self.hass, self._home, entity_id)
        for shown_id, choice in self._shown_choices():
            if choice[CHOICE_ID] == choice_id or (
                choice_id is None and shown_id == entity_id
            ):
                return look_up(self.hass, self._home, choice)[1]
        if choice_id is None or self.hass.states.get(entity_id) is None:
            return None
        new = {CHOICE_ID: choice_id, CHOICE_ENTITY_ID: entity_id}
        return look_up(self.hass, self._home, new)[1]

    @callback
    def _is_clock(self, entity_id: str) -> bool:
        state = self.hass.states.get(entity_id)
        return state is not None and not can_choose(
            state.domain, device_class_of(state)
        )

    @staticmethod
    def _label(choice: Choice) -> str:
        """Show the real entity ID first, outside the supplied name."""
        name = "".join(
            c for c in choice[CHOICE_LAST_NAME] if unicodedata.category(c) != "Cf"
        )
        return f"{choice[CHOICE_ENTITY_ID]} — {name}"


class TinyDialsConfigFlow(ChoiceForms, ConfigFlow, domain=DOMAIN):
    """The setup."""

    VERSION = 1
    _first_page = "user"

    def __init__(self) -> None:
        """Make the ID of this home."""
        self._home = uuid.uuid4().hex
        self._choices = []

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Page one, unless there is no MQTT to send with."""
        if not mqtt.mqtt_config_entry_enabled(self.hass):
            return self.async_abort(reason="mqtt_missing")
        return await self._pick(user_input)

    def _finish(self, options: dict[str, Any]) -> ConfigFlowResult:
        return self.async_create_entry(
            title="TinyDials", data={DATA_HOME: self._home}, options=options
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Change the choices later."""
        return TinyDialsOptionsFlow()


class TinyDialsOptionsFlow(ChoiceForms, OptionsFlowWithReload):
    """The options."""

    _first_page = "init"
    _choices = []

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Page one, with what is chosen now."""
        self._home = self.config_entry.data[DATA_HOME]
        self._word = self.config_entry.options[CONF_WORD]
        self._choices = [
            dict(choice) for choice in self.config_entry.options[CONF_ENTITIES]
        ]
        return await self._pick(user_input)

    def _finish(self, options: dict[str, Any]) -> ConfigFlowResult:
        return self.async_create_entry(data=options)
