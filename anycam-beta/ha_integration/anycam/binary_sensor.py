"""D11: motion (each camera and each zone), recording, online and logged-in sensors."""
from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import slugify

from .entity import AnyCamEntity, setup_entities
from .hub import AnyCamHub


def _entities(hub: AnyCamHub, cam: dict) -> list[AnyCamEntity]:
    ents: list[AnyCamEntity] = [
        AnyCamBinary(hub, cam, "motion", "Motion", "motion", BinarySensorDeviceClass.MOTION),
        AnyCamBinary(hub, cam, "recording", "Recording", "recording", None),
        AnyCamBinary(hub, cam, "online", "Online", "online", BinarySensorDeviceClass.CONNECTIVITY,
                     EntityCategory.DIAGNOSTIC),
        AnyCamBinary(hub, cam, "logged-in", "Logged in", "logged_in", None, EntityCategory.DIAGNOSTIC),
    ]
    ents += [AnyCamZone(hub, cam, zone) for zone in cam.get("zones") or []]
    return ents


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry,
                            async_add_entities: AddEntitiesCallback) -> None:
    setup_entities(hass, entry, async_add_entities, _entities)


class AnyCamBinary(AnyCamEntity, BinarySensorEntity):
    def __init__(self, hub: AnyCamHub, cam: dict, suffix: str, name: str, field: str,
                 device_class: BinarySensorDeviceClass | None,
                 category: EntityCategory | None = None) -> None:
        super().__init__(hub, cam, suffix)
        self._field = field
        self._attr_name = name
        self._attr_device_class = device_class
        self._attr_entity_category = category

    @property
    def is_on(self) -> bool | None:
        value = self.cam.get(self._field)
        return None if value is None else bool(value)


class AnyCamZone(AnyCamEntity, BinarySensorEntity):
    """On while a recording that this zone took part in runs."""

    _attr_device_class = BinarySensorDeviceClass.MOTION

    def __init__(self, hub: AnyCamHub, cam: dict, zone: str) -> None:
        super().__init__(hub, cam, f"zone-{slugify(zone)}")
        self._zone = zone
        self._attr_name = f"{zone} motion"

    @property
    def is_on(self) -> bool:
        return self._zone in (self.cam.get("zones_active") or [])
