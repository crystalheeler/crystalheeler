"""The Repairs fix that removes AnyCam's integration after AnyCam is uninstalled (4.4.4)."""
from __future__ import annotations

from typing import Any

from homeassistant import data_entry_flow
from homeassistant.components import persistent_notification
from homeassistant.components.repairs import RepairsFlow
from homeassistant.core import HomeAssistant

from . import cleanup

NOTICE_ID = "anycam_removed"
NOTICE_TEXT = ("AnyCam's integration is removed. Restart Home Assistant to finish. "
               "Dashboard cards that showed AnyCam cameras stay; delete them yourself.")


class RemoveAnyCamFlow(RepairsFlow):
    """One confirm step: remove the entries and custom_components/anycam."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None
                              ) -> data_entry_flow.FlowResult:
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None
                                 ) -> data_entry_flow.FlowResult:
        if user_input is None:
            return self.async_show_form(step_id="confirm")
        # Ask again: the add-on may be back since the issue was raised
        if await cleanup.addon_installed(self.hass) is True:
            return self.async_abort(reason="addon_back")
        await cleanup.async_remove_integration(self.hass)
        persistent_notification.async_create(self.hass, NOTICE_TEXT, title="AnyCam",
                                             notification_id=NOTICE_ID)
        return self.async_create_entry(data={})


async def async_create_fix_flow(hass: HomeAssistant, issue_id: str,
                                data: dict[str, str | int | float | None] | None) -> RepairsFlow:
    return RemoveAnyCamFlow()
