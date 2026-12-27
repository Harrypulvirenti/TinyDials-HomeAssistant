"""The repair of a topic that another Home Assistant uses."""

import probatio

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .const import CONF_WORD


class TopicTakenFlow(RepairsFlow):
    """The user confirms that the other Home Assistant is gone."""

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Go straight to the question."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Ask, then check the topic again."""
        entry = self.hass.config_entries.async_get_entry(str(self.data["entry_id"]))
        if user_input is None:
            return self.async_show_form(
                step_id="confirm",
                data_schema=probatio.Schema({}),
                description_placeholders={
                    "word": entry.options[CONF_WORD] if entry else ""
                },
            )
        if entry and entry.state is ConfigEntryState.LOADED:
            entry.runtime_data.repaired()
        return self.async_create_entry(data={})


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """There is only one kind of repair."""
    return TopicTakenFlow()
