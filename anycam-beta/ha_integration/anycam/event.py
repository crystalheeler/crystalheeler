"""D11: motion started, recording saved, camera offline, feed lost and back (4.7.0), as events."""
from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import EVENT_TYPES, signal_event
from .entity import AnyCamEntity, setup_entities
from .hub import AnyCamHub


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry,
                            async_add_entities: AddEntitiesCallback) -> None:
    setup_entities(hass, entry, async_add_entities, lambda hub, cam: [AnyCamEvent(hub, cam)])


class AnyCamEvent(AnyCamEntity, EventEntity):
    _attr_name = "Events"
    _attr_event_types = EVENT_TYPES

    def __init__(self, hub: AnyCamHub, cam: dict) -> None:
        super().__init__(hub, cam, "events")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(
            self.hass, signal_event(self.hub.entry.entry_id), self._event))

    @callback
    def _event(self, msg: dict) -> None:
        if msg.get("key") != self.key or msg.get("event") not in EVENT_TYPES:
            return
        self._trigger_event(msg["event"], dict(msg.get("data") or {}))
        self.async_write_ha_state()
