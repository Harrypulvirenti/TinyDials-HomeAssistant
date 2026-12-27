"""Setup and options: choose entities and edit one at a time."""

from collections.abc import Iterable, Mapping
import re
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
    BooleanSelector,
    EntityFilterSelectorConfig,
    EntitySelector,
    EntitySelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)
from homeassistant.helpers.translation import async_get_translations

from .choices import Choice, find, id_of, look_up, permits_control
from .const import (
    CHOICE_CONTROL,
    CHOICE_ENTITY_ID,
    CHOICE_ID,
    CHOICE_LAST_NAME,
    CHOICE_NAME,
    CHOICE_SHOW_AS,
    CHOICE_TYPE,
    CHOICE_UNIT,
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
FIELD_ENTITY = "entity"
# Reserve the ID suffix for the actual entity. Strip ID-like words even inside
# a longer label, after normalising full-width punctuation and bidi controls.
_ID_IN_NAME = re.compile(r"[a-z_]\w*(?:\.\w+)+", re.IGNORECASE)


class ControlSelector(BooleanSelector):
    """Keep the native switch without coercing strings or objects to True."""

    def __call__(self, data: Any) -> bool:
        if not isinstance(data, bool):
            raise probatio.Invalid("Expected a boolean")
        return data


class ChoiceForms(ConfigEntryBaseFlow):
    """Keep edits in this flow until the user finishes."""

    _home: str
    _word: str = DEFAULT_WORD
    _choices: list[Choice]
    _first_page: str
    _selected: Choice
    _listed: dict[str, str | None]
    _missing: frozenset[str] = frozenset()
    _missing_label: str

    def _identity_changed(self, choice: Choice) -> bool:
        expected = None if choice[CHOICE_ID] in self._missing else choice[CHOICE_ENTITY_ID]
        return find(self.hass, self._home, choice) != expected

    def _finish(self, options: dict[str, Any]) -> ConfigFlowResult:
        raise NotImplementedError

    async def _pick(self, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        """Page one: which entities, in which order."""
        errors: dict[str, str] = {}
        names = ""
        shown = list(self._shown_choices())
        picked = [entity_id for entity_id, _ in shown]
        visible = {choice[CHOICE_ID] for _, choice in shown}
        removed = [self._label(c) for c in self._choices if c[CHOICE_ID] not in visible]
        word = self._word
        if user_input is None:
            # The selector submits entity IDs. Pin their registry owners while
            # the picker is open, including previously selected missing rows.
            self._listed = {
                key: id_of(self.hass, self._home, key)
                for key in (*self.hass.states.async_entity_ids(DOMAINS), *picked)
            }
        else:
            registry = er.async_get(self.hass)
            picked = list(
                dict.fromkeys(
                    er.async_resolve_entity_id(registry, entity_id) or entity_id
                    for entity_id in user_input[CONF_ENTITIES]
                )
            )
            if any(
                self._listed.get(key) != id_of(self.hass, self._home, key)
                for key in picked
            ):
                return self.async_abort(reason="entity_changed")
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
                if self._first_page == "choose":
                    return await self.async_step_save()
                return await self.async_step_ready()
        return self.async_show_form(
            step_id="choose_removed" if removed else self._first_page,
            last_step=self._first_page == "choose",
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
            description_placeholders={
                "names": names, "limit": str(MAX_ENTITIES), "removed": ", ".join(removed)
            },
        )

    async def async_step_edit(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Names are display text only. Bind edits to the stable ID."""
        if len(self._choices) == 1:
            self._selected = self._choices[0]
        elif user_input is not None:
            self._selected = next(
                c for c in self._choices if c[CHOICE_ID] == user_input[FIELD_ENTITY]
            )
        else:
            options = [
                SelectOptionDict(value=c[CHOICE_ID], label=self._picker_label(c))
                for c in self._choices
            ]
            return self.async_show_form(
                step_id="edit",
                last_step=False,
                data_schema=probatio.Schema({
                    probatio.Required(FIELD_ENTITY): SelectSelector(
                        SelectSelectorConfig(options=options, mode=SelectSelectorMode.DROPDOWN)
                    )
                }),
            )
        return await self.async_step_details()

    async def async_step_details(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Reject conflicts without losing any of the user's edits."""
        choice = self._selected
        if self._identity_changed(choice):
            return self.async_abort(reason="entity_changed")
        missing = choice[CHOICE_ID] in self._missing
        domain = split_entity_id(choice[CHOICE_ENTITY_ID])[0]
        types = display_types(domain)
        name = choice.get(CHOICE_NAME, "")
        kind = choice.get(CHOICE_SHOW_AS)
        control = permits_control(choice)
        errors = {}
        if user_input is not None:
            name = user_input.get(CHOICE_NAME, "")
            kind = user_input.get(CHOICE_SHOW_AS, AUTOMATIC)
            if missing:
                # A name edit keeps the permission for a returning device.
                # Choosing a read-only drawing revokes it even while absent.
                control = control and kind in (AUTOMATIC, *SWITCHABLE)
            else:
                control = user_input.get(CHOICE_CONTROL, False)
            if control and (domain not in SWITCHABLE or kind not in (AUTOMATIC, *SWITCHABLE)):
                errors[CHOICE_CONTROL] = "conflict"
            else:
                for key in (CHOICE_NAME, CHOICE_SHOW_AS, CHOICE_CONTROL):
                    choice.pop(key, None)
                if short := clean(name):
                    choice[CHOICE_NAME] = short
                if kind in types:
                    choice[CHOICE_SHOW_AS] = kind
                if control:
                    choice[CHOICE_CONTROL] = True
                return await self.async_step_again()

        fields: dict[Any, Any] = {
            probatio.Optional(CHOICE_NAME, description={"suggested_value": name}): TextSelector()
        }
        if types:
            fields[probatio.Required(
                CHOICE_SHOW_AS, default=kind if kind in types else AUTOMATIC
            )] = SelectSelector(
                SelectSelectorConfig(
                    options=[AUTOMATIC, *types],
                    translation_key=CHOICE_SHOW_AS,
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )
        if domain in SWITCHABLE and not missing:
            fields[probatio.Required(CHOICE_CONTROL, default=control)] = ControlSelector()
        step_id = "binary" if domain == "binary_sensor" else "details"
        return self.async_show_form(
            step_id="missing" if missing else step_id,
            data_schema=probatio.Schema(fields),
            description_placeholders={"entity": self._label(choice)},
            errors=errors,
            last_step=False,
        )

    # Home Assistant looks up field help by step ID. The binary form uses the
    # same validation, with its own localised explanation for read-only devices.
    async_step_binary = async_step_details
    async_step_missing = async_step_details

    async def async_step_again(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer another edit or finish the flow."""
        return self.async_show_menu(
            step_id="again",
            menu_options=["edit", "save"],
            description_placeholders={"entity": self._picker_label(self._selected)},
        )

    async def async_step_save(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Commit all edits together."""
        if any(self._identity_changed(choice) for choice in self._choices):
            return self.async_abort(reason="entity_changed")
        return self._finish({CONF_WORD: self._word, CONF_ENTITIES: self._choices})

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

    def _picker_label(self, choice: Choice) -> str:
        label = self._label(choice)
        if choice[CHOICE_ID] in self._missing:
            return f"{self._missing_label} — {label}"
        return label

    @staticmethod
    def _label(choice: Choice) -> str:
        """Keep the real ID intact and bind only the stable ID to a selection."""
        entity_id = choice[CHOICE_ENTITY_ID]
        name = unicodedata.normalize("NFKC", choice[CHOICE_LAST_NAME])
        name = "".join(c for c in name if unicodedata.category(c) != "Cf")
        # The confirmation description puts the label in a Markdown code span.
        name = _ID_IN_NAME.sub("", name).replace("`", "’")
        name = re.sub(r"\(\s*\)|\[\s*\]", "", name)
        short = clean(name, 32) or clean(split_entity_id(entity_id)[1].replace("_", " "), 32)
        return f"{short} ({entity_id})"


class TinyDialsConfigFlow(ChoiceForms, ConfigFlow, domain=DOMAIN):
    """The setup."""

    VERSION = 1
    _first_page = "user"

    def __init__(self) -> None:
        """Make the ID of this home."""
        self._home = uuid.uuid4().hex
        self._choices = []

    async def async_step_ready(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer another edit or finish the flow."""
        return self.async_show_menu(step_id="ready", menu_options=["edit", "save"])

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

    _first_page = "choose"
    _opened_options: Mapping[str, Any]

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Start with a private copy, including the latest names and IDs."""
        self._home = self.config_entry.data[DATA_HOME]
        self._opened_options = self.config_entry.options
        self._word = self._opened_options[CONF_WORD]
        self._choices = [
            look_up(self.hass, self._home, choice)[1]
            for choice in self._opened_options[CONF_ENTITIES]
        ]
        self._missing = frozenset(
            c[CHOICE_ID] for c in self._choices if find(self.hass, self._home, c) is None
        )
        if self._missing:
            labels = await async_get_translations(
                self.hass, self.hass.config.language, "options", [DOMAIN]
            )
            self._missing_label = labels[f"component.{DOMAIN}.options.step.missing.description"]
        return self.async_show_menu(
            step_id="init", menu_options=["choose", "edit"] if self._choices else ["choose"]
        )

    async def async_step_choose(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._pick(user_input)

    async_step_choose_removed = async_step_choose

    @staticmethod
    def _settings(options: Mapping[str, Any]) -> tuple:
        """Only user choices, in widget order. The publisher updates the rest."""
        return options[CONF_WORD], [
            (c[CHOICE_ID], c.get(CHOICE_NAME), c.get(CHOICE_SHOW_AS), c.get(CHOICE_CONTROL) is True)
            for c in options[CONF_ENTITIES]
        ]

    def _finish(self, options: dict[str, Any]) -> ConfigFlowResult:
        current = self.config_entry.options
        if self._settings(current) != self._settings(self._opened_options):
            return self.async_abort(reason="options_changed")
        if current is not self._opened_options:
            latest = {c[CHOICE_ID]: c for c in current[CONF_ENTITIES]}
            for choice in self._choices:
                if saved := latest.get(choice[CHOICE_ID]):
                    for key in (CHOICE_LAST_NAME, CHOICE_TYPE, CHOICE_UNIT):
                        if key in saved:
                            choice[key] = saved[key]
                        else:
                            choice.pop(key, None)
        return self.async_create_entry(data=options)
