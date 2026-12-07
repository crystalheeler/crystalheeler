"""The shared base of AnyCam's entities, and adding and removing them as cards change."""
from __future__ import annotations

from collections.abc import Callable, Iterable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, signal_state
from .hub import AnyCamHub


class AnyCamEntity(Entity):
    """One entity of one AnyCam card. The device carries the card's name."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub: AnyCamHub, cam: dict, suffix: str) -> None:
        self.hub = hub
        self.key = cam["key"]
        self._attr_unique_id = f"{cam['key']}-{suffix}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, cam["key"])},
            name=cam["name"],
            manufacturer=cam.get("brand") or "AnyCam",
            model=cam.get("model") or None,
        )

    @property
    def cam(self) -> dict:
        return self.hub.camera(self.key) or {}

    @property
    def available(self) -> bool:
        return self.hub.connected and bool(self.cam)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(
            self.hass, signal_state(self.hub.entry.entry_id), self._state_changed))

    @callback
    def _state_changed(self) -> None:
        self.async_write_ha_state()


def setup_entities(hass: HomeAssistant, entry: ConfigEntry, add: Callable,
                   factory: Callable[[AnyCamHub, dict], Iterable[AnyCamEntity]]) -> None:
    """Add an entity for each new card or zone; remove those whose card or zone is gone."""
    hub: AnyCamHub = entry.runtime_data
    live: dict[str, AnyCamEntity] = {}

    @callback
    def sync() -> None:
        if not hub.connected:
            return
        wanted: dict[str, AnyCamEntity] = {}
        for cam in hub.state.get("cameras", []):
            for ent in factory(hub, cam):
                wanted[ent.unique_id] = ent
        new = [ent for uid, ent in wanted.items() if uid not in live]
        for uid in [u for u in live if u not in wanted]:
            ent = live.pop(uid)
            reg = er.async_get(hass)
            if ent.entity_id and reg.async_get(ent.entity_id):
                reg.async_remove(ent.entity_id)
            elif ent.hass:
                hass.async_create_task(ent.async_remove())
        for ent in new:
            live[ent.unique_id] = ent
        if new:
            add(new)

    sync()
    entry.async_on_unload(async_dispatcher_connect(hass, signal_state(entry.entry_id), sync))
