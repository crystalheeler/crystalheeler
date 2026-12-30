"""5.0.0-rc9 (C50): alerts by object type.

CrystalHeeler, 2026-12-30: each kind of object can alert when the AI recognizes
one, on every camera with motion detection. One Home Assistant notification for
each camera, replaced by its next one, and with "Also send alerts to phones" one
on every phone and tablet with the Home Assistant app. Once per event: another
kind in the same event changes the text and makes no new sound. A tap on the
phone opens Home Assistant's notifications, the buttons that camera in AnyCam or
(5.0.0-rc10) the recording in AnyCam's player (page_script.py reads the address).

This file imports anycam_feed and anycam_motion, so they must not import it back.
"""
import asyncio
import logging
import re
import time
from urllib.parse import quote

import aiohttp

import anycam_ai_setup as setup
import anycam_feed
import anycam_motion
import anycam_zones

log = logging.getLogger("anycam")

# Taken from camera_discovery.py at start-up (anycam_host.bind).
NEEDS = ('self_slug', 'MEDIA_DIR')

NAMES = {"person": "Person", "animal": "Animal", "vehicle": "Vehicle", "carried": "Carried object",
         "sports": "Sports item", "electronics": "Electronics"}
TAG = "anycam_object_"
CHANNEL = "AnyCam objects"              # Android's notification channels: one with sound, one without
CHANNEL_SILENT = "AnyCam object updates"
_ORDER: dict[str, asyncio.Lock] = {}    # camera id -> its alerts are sent one after the other
_TASKS: set = set()


def _recorded_at(name: str) -> str | None:
    """The time a recording began, from its file name."""
    m = re.search(r"-(\d{8}-\d{6})(?=[-.])", name)
    try:
        at = time.strptime(m[1], "%Y%m%d-%H%M%S") if m else None
    except ValueError:
        at = None
    return time.strftime("%I:%M %p", at).lstrip("0") if at else None


async def _recording(camera_id: str, recorded: str | None) -> str | None:
    """The recording's name for the link; None when the Storage tab won't have it."""
    if recorded is not None:
        return anycam_zones.rec_base(recorded)
    ms = anycam_motion._motion_state(camera_id)
    for _try in range(20):                  # it is only just starting
        if ms["recording"] and ms.get("clip_base"):
            break
        await asyncio.sleep(0.25)
    else:
        return None
    return ms["clip_base"] if MEDIA_DIR in ms["clip_path"].parents else None


def text(camera_id: str, kinds: list[str], recorded: str | None = None) -> tuple[str, str]:
    """(title, message). recorded: the file's name when it was found in a finished recording."""
    names = [NAMES[k] for k in kinds]
    names = [names[0], *(n.lower() for n in names[1:])]
    what = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    at = _recorded_at(recorded) if recorded else None
    return (f"AnyCam: {what} on {anycam_motion.display_name(camera_id)}",
            "AnyCam is recording." if recorded is None
            else f"Found in the recording from {at}." if at else "Found in a recording.")


async def send(camera_id: str, kinds: list[str], silent: bool, recorded: str | None) -> None:
    """The Home Assistant notification, and the phones."""
    async with _ORDER.setdefault(camera_id, asyncio.Lock()):
        title, message = text(camera_id, kinds, recorded)
        tag = TAG + re.sub(r"\W", "_", camera_id)
        panel = "/app/" + await self_slug()
        camera = f"{panel}/camera/{quote(camera_id, safe='')}"
        name = await _recording(camera_id, recorded)
        watch = f"{panel}/recording/{quote(name, safe='')}" if name else None
        links = f"[Open camera]({camera})" + (f" | [Watch recording]({watch})" if watch else "")
        await anycam_motion._ha_notify(title, f"{message}\n\n{links}", tag)
        services = await anycam_feed.phones() if setup.SETTINGS["alert_push"] else []
        log.info(f"AI [{camera_id}]: alert \"{title}\"{' (no new sound)' if silent else ''}, "
                 f"phones: {', '.join(services) or 'none'}")
        tap = panel + "/notifications"
        data = {"tag": tag, "channel": CHANNEL, "url": tap, "clickAction": tap,
                "actions": [{"action": "URI", "title": "Open camera", "uri": camera},
                            *([{"action": "URI", "title": "Watch recording", "uri": watch}] if watch else [])]}
        if silent:
            data.update(alert_once=True, channel=CHANNEL_SILENT, importance="low",
                        push={"interruption-level": "passive"})
        for svc in services:
            try:
                await anycam_motion._ha_api("POST", f"services/notify/{svc}",
                                            {"title": title, "message": message, "data": data})
            except (aiohttp.ClientError, asyncio.TimeoutError) as ex:
                log.warning(f"AI [{camera_id}]: notify.{svc} failed: {ex}")


async def _alert_object(camera_id: str, kinds: list[str], silent: bool, recorded: str | None) -> None:
    try:
        await send(camera_id, kinds, silent, recorded)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, RuntimeError, ValueError) as ex:
        log.warning(f"AI [{camera_id}]: the alert failed: {type(ex).__name__}: {ex}")


def alert(camera_id: str, kinds: list[str], silent: bool = False, recorded: str | None = None) -> None:
    """Send an alert in the background: it never holds up the AI or a recording."""
    task = asyncio.get_running_loop().create_task(_alert_object(camera_id, list(kinds), silent, recorded))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
