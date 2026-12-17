"""AnyCam adds itself: the add-on's discovery message makes the entry, with no form."""
from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.service_info.hassio import HassioServiceInfo

from .const import DOMAIN


class AnyCamConfigFlow(ConfigFlow, domain=DOMAIN):
    """Only the AnyCam add-on starts this flow (CrystalHeeler: no setup, no second login)."""

    VERSION = 1

    async def async_step_hassio(self, discovery_info: HassioServiceInfo) -> ConfigFlowResult:
        cfg = discovery_info.config
        data = {"host": cfg["host"], "port": int(cfg["port"]), "token": cfg["token"]}
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured(updates=data)
        return self.async_create_entry(title="AnyCam", data=data)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_abort(reason="discovery_only")
