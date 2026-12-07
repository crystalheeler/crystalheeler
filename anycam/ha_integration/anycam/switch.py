"""D11: the card's Record button as a switch (AnyCam records when it sees motion)."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import AnyCamEntity, setup_entities
from .hub import AnyCamHub


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry,
                            async_add_entities: AddEntitiesCallback) -> None:
    setup_entities(hass, entry, async_add_entities, lambda hub, cam: [AnyCamRecordSwitch(hub, cam)])


class AnyCamRecordSwitch(AnyCamEntity, SwitchEntity):
    _attr_name = "Record on motion"
    _attr_icon = "mdi:record-rec"

    def __init__(self, hub: AnyCamHub, cam: dict) -> None:
        super().__init__(hub, cam, "record")

    @property
    def is_on(self) -> bool:
        return bool(self.cam.get("armed"))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.hub.arm(self.cam.get("id", ""), True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.hub.arm(self.cam.get("id", ""), False)
