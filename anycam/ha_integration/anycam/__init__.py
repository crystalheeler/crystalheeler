"""AnyCam's cameras in Home Assistant (AnyCam 4.4.0, D10 and D11).

The AnyCam add-on installs this integration and announces itself; there is
nothing to set up. Each AnyCam card becomes one device with a camera entity,
sensors, a switch and an event entity. A card renamed in AnyCam renames the
device; a device or camera renamed in Home Assistant renames the card.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from . import cleanup
from .const import CARD_URL, DOMAIN, VERSION, signal_state
from .hub import AnyCamHub

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.CAMERA, Platform.BINARY_SENSOR, Platform.SWITCH, Platform.EVENT]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hub = AnyCamHub(hass, entry)
    try:
        await hub.async_fetch_state()
    except (aiohttp.ClientError, asyncio.TimeoutError) as ex:
        # 4.4.4: an uninstalled AnyCam raises a Repairs issue that removes the integration
        if await cleanup.async_check(hass) is False:
            raise ConfigEntryNotReady("AnyCam is not installed; see Settings > Repairs") from ex
        raise ConfigEntryNotReady(f"AnyCam does not answer: {ex}") from ex
    cleanup.clear_issue(hass)             # AnyCam answers, so it is installed
    entry.runtime_data = hub
    await _register_card(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    @callback
    def state_changed() -> None:
        sync_devices(hass, entry, hub)

    @callback
    def device_updated(event: Event) -> None:
        _device_renamed(hass, entry, hub, event)

    @callback
    def entity_updated(event: Event) -> None:
        _entity_renamed(hass, entry, hub, event)

    entry.async_on_unload(async_dispatcher_connect(hass, signal_state(entry.entry_id), state_changed))
    entry.async_on_unload(hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, device_updated))
    entry.async_on_unload(hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, entity_updated))
    sync_devices(hass, entry, hub)
    hub.start()
    cleanup.start_watch(hass, entry, lambda: hub.connected)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _register_card(hass: HomeAssistant) -> None:
    """The AnyCam dashboard card: loaded by the frontend by itself, no resource to add."""
    if hass.data.get(f"{DOMAIN}_card") or getattr(hass, "http", None) is None:
        return
    hass.data[f"{DOMAIN}_card"] = True
    from homeassistant.components.http import StaticPathConfig
    path = str(Path(__file__).parent / "frontend" / "anycam-card.js")
    await hass.http.async_register_static_paths([StaticPathConfig(CARD_URL, path, False)])
    try:
        from homeassistant.components.frontend import add_extra_js_url
        add_extra_js_url(hass, f"{CARD_URL}?v={VERSION}")
    except (ImportError, KeyError):
        _LOGGER.debug("No frontend: the AnyCam card is not loaded")


@callback
def sync_devices(hass: HomeAssistant, entry: ConfigEntry, hub: AnyCamHub) -> None:
    """AnyCam's names onto the devices; a card that is gone takes its device with it."""
    if not hub.connected:
        return
    reg = dr.async_get(hass)
    cams = hub.cameras()
    for device in dr.async_entries_for_config_entry(reg, entry.entry_id):
        key = next((k for d, k in device.identifiers if d == DOMAIN), None)
        cam = cams.get(key) if key else None
        if cam is None:
            reg.async_update_device(device.id, remove_config_entry_id=entry.entry_id)
        elif device.name != cam["name"] and device.name_by_user is None:
            reg.async_update_device(device.id, name=cam["name"])


def _entry_ids(device: dr.DeviceEntry) -> set[str]:
    """The device's config entries: config_entry_id from 2026.10, config_entries before."""
    one = getattr(device, "config_entry_id", None)
    return {one} if one else set(device.config_entries)


@callback
def _device_renamed(hass: HomeAssistant, entry: ConfigEntry, hub: AnyCamHub, event: Event) -> None:
    """A device renamed in Home Assistant renames the AnyCam card (both ways)."""
    data = event.data
    if data.get("action") != "update" or "name_by_user" not in (data.get("changes") or {}):
        return
    reg = dr.async_get(hass)
    device = reg.async_get(data["device_id"])
    if device is None or entry.entry_id not in _entry_ids(device) or not device.name_by_user:
        return
    key = next((k for d, k in device.identifiers if d == DOMAIN), None)
    cam = hub.camera(key) if key else None
    if cam is None:
        return
    name = device.name_by_user
    # The card's name becomes the device's own name again, so a later rename in AnyCam shows
    reg.async_update_device(device.id, name=name, name_by_user=None)
    cam["name"] = name
    hass.async_create_task(hub.rename(cam["id"], name))


@callback
def _entity_renamed(hass: HomeAssistant, entry: ConfigEntry, hub: AnyCamHub, event: Event) -> None:
    """The camera entity renamed in Home Assistant renames the AnyCam card."""
    data = event.data
    if data.get("action") != "update" or "name" not in (data.get("changes") or {}):
        return
    reg = er.async_get(hass)
    ent = reg.async_get(data["entity_id"])
    if (ent is None or ent.config_entry_id != entry.entry_id or not ent.name
            or not (ent.unique_id or "").endswith("-camera")):
        return
    cam = hub.camera(ent.unique_id[: -len("-camera")])
    if cam is None:
        return
    name = ent.name
    reg.async_update_entity(ent.entity_id, name=None)
    cam["name"] = name
    device = dr.async_get(hass).async_get(ent.device_id) if ent.device_id else None
    if device is not None:
        dr.async_get(hass).async_update_device(device.id, name=name)
    hass.async_create_task(hub.rename(cam["id"], name))
