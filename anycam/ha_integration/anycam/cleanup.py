"""AnyCam's integration removes itself after AnyCam is uninstalled (AnyCam 4.4.4).

Home Assistant gives an add-on no uninstall hook, so the AnyCam add-on cannot
delete the integration it copied into custom_components. The integration
watches instead: while it has no connection to AnyCam, it asks the Supervisor
every few minutes whether the add-on is still installed. When it is gone, a
Repairs issue offers one fix that removes the integration's entries (devices
and entities with them) and its folder, custom_components/anycam. Nothing is
removed without the user's press, and nothing at all while the Supervisor
cannot answer or the add-on is merely stopped.
"""
from __future__ import annotations

import asyncio
import logging
import shutil
from pathlib import Path

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

ISSUE_ID = "addon_removed"
CHECK_EVERY_S = 300
# The add-on's slug is "<repository hash>_camera_discovery" from the store,
# "local_camera_discovery" as a local add-on. Either one counts as installed.
# 4.7.0: and AnyCam (Beta), "<repository hash>_camera_discovery_beta".
ADDON_SLUG = "camera_discovery"
ADDON_SLUGS = ("camera_discovery", "camera_discovery_beta")
FOLDER = Path(__file__).parent


def _is_hassio(hass: HomeAssistant) -> bool:
    try:
        from homeassistant.helpers.hassio import is_hassio
    except ImportError:
        from homeassistant.components.hassio import is_hassio
    return bool(is_hassio(hass))


def is_anycam_slug(slug: str) -> bool:
    return any(slug == s or slug.endswith("_" + s) for s in ADDON_SLUGS)


async def addon_installed(hass: HomeAssistant) -> bool | None:
    """True or False from the Supervisor; None when it cannot tell (no Supervisor, no answer)."""
    if not _is_hassio(hass):
        return None
    try:
        from homeassistant.components.hassio import get_supervisor_client
        addons = await get_supervisor_client(hass).addons.list()
    except Exception as ex:     # noqa: BLE001 - any failure means "cannot tell", never "removed"
        _LOGGER.debug("AnyCam: the Supervisor did not list the add-ons: %r", ex)
        return None
    return any(is_anycam_slug(str(getattr(a, "slug", "") or "")) for a in addons)


async def async_check(hass: HomeAssistant) -> bool | None:
    """Raise the Repairs issue when the add-on is gone; clear it when it is back."""
    installed = await addon_installed(hass)
    if installed is False:
        if ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is None:
            _LOGGER.warning("AnyCam is no longer installed; Settings > Repairs offers to "
                            "remove its integration")
        ir.async_create_issue(hass, DOMAIN, ISSUE_ID, is_fixable=True, is_persistent=False,
                              severity=ir.IssueSeverity.WARNING, translation_key=ISSUE_ID)
    elif installed is True:
        clear_issue(hass)
    return installed


def clear_issue(hass: HomeAssistant) -> None:
    ir.async_delete_issue(hass, DOMAIN, ISSUE_ID)


def _remove_folder(folder: Path) -> bool:
    """Delete custom_components/anycam. Blocking. Only that folder, never anything else."""
    if folder.name != DOMAIN or folder.parent.name != "custom_components" or not folder.is_dir():
        _LOGGER.warning("AnyCam: %s is not custom_components/anycam; left in place", folder)
        return False
    shutil.rmtree(folder)
    shutil.rmtree(folder.with_name(f".{DOMAIN}-new"), ignore_errors=True)   # an unfinished copy
    return True


async def async_remove_integration(hass: HomeAssistant, folder: Path | None = None) -> bool:
    """The fix: remove every AnyCam entry, then the integration's files."""
    folder = folder or FOLDER
    for entry in list(hass.config_entries.async_entries(DOMAIN)):
        await hass.config_entries.async_remove(entry.entry_id)
    try:
        removed = await hass.async_add_executor_job(_remove_folder, folder)
    except OSError as ex:
        _LOGGER.error("AnyCam: could not delete %s: %s", folder, ex)
        removed = False
    _LOGGER.info("AnyCam's integration removed (entries%s)", " and files" if removed else "")
    return removed


def start_watch(hass: HomeAssistant, entry, is_connected) -> None:
    """While AnyCam does not answer, check every few minutes whether it was uninstalled."""
    async def watch() -> None:
        while True:
            await asyncio.sleep(CHECK_EVERY_S)
            if not is_connected():
                await async_check(hass)
            else:                       # AnyCam answers, so it is installed
                clear_issue(hass)

    entry.async_create_background_task(hass, watch(), "anycam-uninstall-watch")
