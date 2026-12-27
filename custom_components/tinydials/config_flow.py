"""Setup and options share one ordered list of entities."""

import uuid
from collections.abc import Mapping
from typing import Any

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
    ObjectSelector,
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
    SHUTTERS,
    SWITCHABLE,
    valid_word,
)
from .reading import can_choose, clean, device_class_of, display_types

ADVANCED = "advanced"
AUTOMATIC = "automatic"
ROW = "_row"


class EntityList(ObjectSelector):
    """Render native object fields, validate each complete row in the flow."""

    def __init__(self, labels: dict[str, str], drawings: list[str]) -> None:
        selectors = {
            CHOICE_ENTITY_ID: EntitySelector(
                EntitySelectorConfig(filter=EntityFilterSelectorConfig(domain=list(DOMAINS)))
            ),
            CHOICE_NAME: TextSelector(),
            CHOICE_SHOW_AS: SelectSelector(
                SelectSelectorConfig(options=drawings, mode=SelectSelectorMode.DROPDOWN)
            ),
            CHOICE_CONTROL: BooleanSelector(),
        }
        fields = {
            key: {
                "selector": selector,
                "label": labels[f"{key}.name"],
                "required": key != CHOICE_NAME,
            }
            for key, selector in selectors.items()
        }
        fields[CHOICE_SHOW_AS]["default"] = drawings[0]
        fields[CHOICE_CONTROL]["default"] = False
        super().__init__(
            {
                "multiple": True,
                "fields": fields,
                "label_field": CHOICE_ENTITY_ID,
                "description_field": CHOICE_SHOW_AS,
            }
        )
        self._labels = labels

    def serialize(self) -> dict:
        # The frontend accepts field help, but Core's constructor only takes labels.
        result = super().serialize()
        for key, field in result["selector"]["object"]["fields"].items():
            if help_text := self._labels.get(f"{key}.description"):
                field["description"] = help_text
        return result

    def __call__(self, data: Any) -> list[dict]:
        # Core rejects extra keys (including our row reference) and coerces
        # booleans. Keep the submitted values for strict checks and retries.
        if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
            raise probatio.Invalid("Expected a list of entities")
        return data


class ChoiceForms(ConfigEntryBaseFlow):
    """A single, atomic form for setup and Configure."""

    _home: str
    _step: str
    _opened_options: Mapping[str, Any] | None = None

    @staticmethod
    def _saved_drawing(choice: Choice) -> str:
        domain = split_entity_id(choice[CHOICE_ENTITY_ID])[0]
        drawing = choice.get(CHOICE_SHOW_AS)
        return drawing if drawing in display_types(domain) else AUTOMATIC

    async def _open(self) -> ConfigFlowResult:
        language = self.hass.config.language
        category = "options" if self._opened_options is not None else "config"
        texts = await async_get_translations(self.hass, language, category, [DOMAIN])
        prefix = f"component.{DOMAIN}.{category}.error."
        self._messages = {
            k.removeprefix(prefix): v for k, v in texts.items() if k.startswith(prefix)
        }
        labels = await async_get_translations(self.hass, language, "selector", [DOMAIN])
        prefix = f"component.{DOMAIN}.selector.row.fields."
        self._labels = {
            k.removeprefix(prefix): v for k, v in labels.items() if k.startswith(prefix)
        }
        self._drawings = {
            key: labels[f"component.{DOMAIN}.selector.show_as.options.{key}"]
            for key in (AUTOMATIC, *display_types("switch"))
        }
        # A future translation collision must not pick a drawing by insertion order.
        self._kinds: dict[str, str | None] = {}
        for key, label in self._drawings.items():
            self._kinds[label] = None if label in self._kinds else key

        self._owners = {
            key: id_of(self.hass, self._home, key)
            for key in self.hass.states.async_entity_ids(DOMAINS)
        }
        self._original: dict[str, Choice] = {}
        self._bound: dict[str, str] = {}
        self._missing: set[str] = set()
        self._without_state: set[str] = set()
        rows = []
        options = self._opened_options or {}
        for stored in options.get(CONF_ENTITIES, []):
            choice = look_up(self.hass, self._home, stored)[1]
            entity = choice[CHOICE_ENTITY_ID]
            row_id = uuid.uuid4().hex
            self._original[row_id] = choice
            self._bound[row_id] = entity
            self._owners[entity] = id_of(self.hass, self._home, entity)
            if find(self.hass, self._home, choice) is None:
                self._missing.add(row_id)
            elif self.hass.states.get(entity) is None:
                self._without_state.add(row_id)
            rows.append(
                {
                    ROW: row_id,
                    CHOICE_ENTITY_ID: entity,
                    CHOICE_NAME: choice.get(CHOICE_NAME, ""),
                    CHOICE_SHOW_AS: self._drawings[self._saved_drawing(choice)],
                    CHOICE_CONTROL: permits_control(choice),
                }
            )
        return self._form(rows, options.get(CONF_WORD, DEFAULT_WORD))

    def _form(
        self, rows: list[dict], word: str, error: str = "", *, expand=False
    ) -> ConfigFlowResult:
        # The browser preserves extra item keys through edits and reordering.
        # Bind every row returned on a retry, even after a topic or size error.
        bound = {}
        for item in rows:
            row_id = item.get(ROW)
            if not isinstance(row_id, str) or row_id not in self._bound or row_id in bound:
                if ROW in item:
                    # An unknown or repeated reference cannot carry a grant.
                    item[CHOICE_CONTROL] = False
                row_id = item[ROW] = uuid.uuid4().hex
            bound[row_id] = self._entity(item)
        self._bound = bound
        missing = [
            f"{n}. {self._original[item[ROW]][CHOICE_ENTITY_ID]}"
            for n, item in enumerate(rows, 1)
            if isinstance(item.get(ROW), str)
            and (item[ROW] in self._missing or item[ROW] in self._without_state)
        ]
        warning = ""
        if missing:
            warning = "\n\n" + self._messages["warning"] + " — " + ", ".join(missing)
        return self.async_show_form(
            step_id=self._step,
            last_step=True,
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_ENTITIES, default=list, description={"suggested_value": rows}
                    ): EntityList(self._labels, list(self._kinds)),
                    probatio.Required(ADVANCED): section(
                        probatio.Schema(
                            {probatio.Required(CONF_WORD, default=word): TextSelector()}
                        ),
                        {"collapsed": not expand},
                    ),
                }
            ),
            errors={"base": error} if error else {},
            description_placeholders={"limit": str(MAX_ENTITIES), "missing": warning},
        )

    def _entity(self, item: dict) -> str:
        value = item.get(CHOICE_ENTITY_ID)
        if not isinstance(value, str):
            return ""
        return er.async_resolve_entity_id(er.async_get(self.hass), value) or ""

    def _choice(self, item: dict, seen: set[str]) -> Choice | str:
        """Return a fresh choice or a diagnostic key. Never persist browser metadata."""
        row_id = item.get(ROW, "")
        if not isinstance(row_id, str) or (ROW in item and row_id not in self._bound):
            return "invalid"
        if item.keys() - {ROW, CHOICE_ENTITY_ID, CHOICE_NAME, CHOICE_SHOW_AS, CHOICE_CONTROL}:
            return "invalid"
        entity = self._entity(item)
        if not entity or (domain := split_entity_id(entity)[0]) not in DOMAINS:
            return "invalid"
        original = self._original.get(row_id)
        owner = id_of(self.hass, self._home, entity)
        if owner != self._owners.get(entity):
            return "changed"
        missing = row_id in self._missing
        if original is not None:
            if find(self.hass, self._home, original) != (None if missing else entity):
                return "changed"
            choice = dict(original)
        else:
            if not owner or self.hass.states.get(entity) is None:
                return "not_found"
            choice = {CHOICE_ID: owner, CHOICE_ENTITY_ID: entity}

        if choice[CHOICE_ID] in seen:
            return "duplicate"
        seen.add(choice[CHOICE_ID])
        state = self.hass.states.get(entity)
        if not missing and state is not None and not can_choose(domain, device_class_of(state)):
            return "clock"
        name = item.get(CHOICE_NAME, "")
        drawing = item.get(CHOICE_SHOW_AS)
        control = item.get(CHOICE_CONTROL, False)
        if (
            not isinstance(name, str)
            or not isinstance(drawing, str)
            or drawing not in self._kinds
            or not isinstance(control, bool)
        ):
            return "invalid"
        saved = self._saved_drawing(choice)
        if original is not None and drawing == self._drawings[saved]:
            kind = saved
        elif (kind := self._kinds[drawing]) is None:
            return "invalid"
        if (kind != AUTOMATIC and kind not in display_types(domain)) or (
            control and domain not in SWITCHABLE
        ):
            return "unsupported"
        if control and (missing or row_id in self._without_state or state is None):
            if not permits_control(choice):
                return "missing"
            control = kind in (AUTOMATIC, *SWITCHABLE, *SHUTTERS)
        if control and kind not in (AUTOMATIC, *SWITCHABLE, *SHUTTERS):
            return "conflict"

        for key in (CHOICE_NAME, CHOICE_SHOW_AS, CHOICE_CONTROL):
            choice.pop(key, None)
        if short := clean(name):
            choice[CHOICE_NAME] = short
        if kind != AUTOMATIC:
            choice[CHOICE_SHOW_AS] = kind
        if control:
            choice[CHOICE_CONTROL] = True
        return look_up(self.hass, self._home, choice)[1]

    def _submit(self, data: dict) -> ConfigFlowResult:
        rows = [dict(item) for item in data[CONF_ENTITIES]]
        word = data[ADVANCED][CONF_WORD]
        # Check before other validation. An unrelated error must never rebind
        # an inherited tick to a different device.
        changed = []
        for number, item in enumerate(rows, 1):
            row_id = item.get(ROW)
            if not isinstance(row_id, str) or row_id not in self._bound:
                continue
            entity = self._entity(item)
            if entity != self._bound[row_id]:
                item.pop(ROW)
                item[CHOICE_CONTROL] = False
                changed.append(entity or f"#{number}")
        if changed:
            message = self._messages["reset_control"].format(names=", ".join(changed))
            return self._form(rows, word, message)
        if not valid_word(word.strip()):
            return self._form(rows, word, self._messages["word"], expand=True)
        if not rows:
            return self._form(rows, word, self._messages["none"])
        choices = []
        errors: dict[str, list[str]] = {}
        seen: set[str] = set()
        row_ids: set[str] = set()
        for index, item in enumerate(rows):
            row_id = item.get(ROW)
            if index >= MAX_ENTITIES:
                result = "too_many"
            elif isinstance(row_id, str) and row_id in row_ids:
                result = "duplicate"
            else:
                result = self._choice(item, seen)
            if isinstance(row_id, str):
                row_ids.add(row_id)
            if isinstance(result, str):
                entity = item.get(CHOICE_ENTITY_ID)
                label = entity if isinstance(entity, str) and entity else f"#{index + 1}"
                errors.setdefault(result, []).append(label)
            else:
                choices.append(result)
        if errors:
            # Both flow dialogs display the supplied message when a translation
            # is absent. Send the fully localised text even to a 0.1.3 tab.
            reason, names = next(iter(errors.items()))
            message = self._messages[reason]
            if "{names}" not in message:
                message += " — {names}"
            return self._form(
                rows, word, message.format(names=", ".join(names), limit=MAX_ENTITIES)
            )
        return self._finish({CONF_WORD: word.strip(), CONF_ENTITIES: choices})

    def _finish(self, options: dict) -> ConfigFlowResult:
        raise NotImplementedError


class TinyDialsConfigFlow(ChoiceForms, ConfigFlow, domain=DOMAIN):
    """The setup."""

    VERSION = 1
    _step = "user"

    def __init__(self) -> None:
        """Make the ID of this home."""
        self._home = uuid.uuid4().hex

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Require MQTT before selecting entities."""
        if not mqtt.mqtt_config_entry_enabled(self.hass):
            return self.async_abort(reason="mqtt_missing")
        return await self._open() if user_input is None else self._submit(user_input)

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

    # Keep the 0.1.3 field and section translation paths on cached pages.
    _step = "choose"

    async def async_step_init(self, user_input: dict | None = None) -> ConfigFlowResult:
        self._home = self.config_entry.data[DATA_HOME]
        self._opened_options = self.config_entry.options
        return await self._open()

    async def async_step_choose(self, user_input: dict | None = None) -> ConfigFlowResult:
        if self._settings(self.config_entry.options) != self._settings(self._opened_options):
            return self.async_abort(reason="options_changed")
        return self._submit(user_input)

    @staticmethod
    def _settings(options: Mapping[str, Any]) -> tuple:
        """Only user choices, in widget order. The publisher updates the rest."""
        return options[CONF_WORD], [
            (c[CHOICE_ID], c.get(CHOICE_NAME), c.get(CHOICE_SHOW_AS), c.get(CHOICE_CONTROL) is True)
            for c in options[CONF_ENTITIES]
        ]

    def _finish(self, options: dict[str, Any]) -> ConfigFlowResult:
        current = self.config_entry.options
        if current is not self._opened_options:
            latest = {c[CHOICE_ID]: c for c in current[CONF_ENTITIES]}
            for choice in options[CONF_ENTITIES]:
                if saved := latest.get(choice[CHOICE_ID]):
                    for key in (CHOICE_LAST_NAME, CHOICE_TYPE, CHOICE_UNIT):
                        if key in saved:
                            choice[key] = saved[key]
                        else:
                            choice.pop(key, None)
        return self.async_create_entry(data=options)
