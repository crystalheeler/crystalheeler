"""The Enhanced View engine: one camera in focus, through go2rtc or the snapshot path.

Moved out of camera_discovery.py in 3.0.0-rc1.5 (build plan E1); the function
bodies are unchanged.

This file cannot import camera_discovery.py (see anycam_host.py). The names in
NEEDS are set on this module at start-up; H reads a camera_discovery.py
value at the moment of use.
"""
import asyncio
import logging
import time
from aiohttp import web

from anycam_host import H
from anycam_go2rtc import (
    _go2rtc_profile_source, _go2rtc_register, _go2rtc_shared_name,
)
import anycam_go2rtc

log = logging.getLogger("anycam")

# Taken from camera_discovery.py at start-up (anycam_host.bind).
NEEDS = (
    'CAMERAS', '_MOTION', '_SNAP',
    '_snap_last_access', '_snap_state', 'build_authenticated_url',
    'snap_loop',
)

# Currently focused camera for full-screen enhanced view. Its own card gets
# no new still pictures; other cameras are not affected (5.0.0-rc2).
_FOCUSED_CAMERA: str | None = None
# 2.6.3 — which engine serves the current focus session. Since 4.6.0
# (C21) only "go2rtc" (passthrough, no snap_loop for the focused camera);
# None when no camera is focused.
_FOCUS_ENGINE: str | None = None


async def api_go2rtc_focus(request: web.Request) -> web.Response:
    """GET /api/go2rtc/focus/{camera_id}?profile=N — prepare live view.

    Registers the profile's stream with go2rtc and returns its name, or
    {"ok": false, "reason": ...} with the reason for the browser's message.
    Never dials the camera: go2rtc connects only when the player's
    WebSocket arrives through handle_go2rtc_ws.
    """
    camera_id = request.match_info["camera_id"]
    if not anycam_go2rtc._GO2RTC_READY:
        # retry (4.7.2, B117): a later try can work, so Enhanced View keeps trying
        return web.json_response({"ok": False, "reason": "go2rtc is not running", "retry": True})
    camera = CAMERAS.get(camera_id)
    if not camera:
        return web.json_response({"ok": False, "reason": "camera not found"},
                                 status=404)
    try:
        prof_idx = int(request.query.get("profile", "0"))
    except ValueError:
        return web.json_response({"ok": False, "reason": "bad profile index"},
                                 status=400)
    if anycam_go2rtc._rtsp_stuck(camera_id):    # 3.7.4 (B6, B32): no RTSP to it
        return web.json_response({"ok": False, "reason": anycam_go2rtc.RTSP_STUCK_REASON,
                                  "retry": True})
    src, codec, reason = _go2rtc_profile_source(camera, prof_idx)
    if not src:
        return web.json_response({"ok": False, "reason": reason, "codec": codec})
    name = _go2rtc_shared_name(camera_id, src)     # 3.3.0 (C4): shared with the other users
    if not await _go2rtc_register(name, src, camera_id):
        return web.json_response({"ok": False,
                                  "reason": "go2rtc rejected the stream", "retry": True})
    return web.json_response({"ok": True, "stream": name,
                              "profile": prof_idx, "codec": codec,
                              # 4.5.0 (C37): the levels for the Quality menu
                              "levels": anycam_go2rtc._go2rtc_quality_levels(camera)})


FOCUS_LOST_S = 20.0             # 5.0.0-rc2: no word from the page for this long
_FOCUS_SEEN: dict[str, float] = {"t": 0.0}


def focused_camera() -> str | None:
    """The camera in Enhanced View now.

    5.0.0-rc2: only while a page says so (every 5 s). A browser that was
    closed never sent the end, and the camera stayed "in Enhanced View".
    """
    global _FOCUSED_CAMERA, _FOCUS_ENGINE
    if _FOCUSED_CAMERA and time.monotonic() - _FOCUS_SEEN["t"] > FOCUS_LOST_S:
        log.info(f"Focus: no word from the page for {FOCUS_LOST_S:.0f} s; "
                 f"{_FOCUSED_CAMERA} is no longer in enhanced view")
        state = _SNAP.get(_FOCUSED_CAMERA)
        if state:
            state.pop("focus_leave_kill", None)
        _FOCUSED_CAMERA = _FOCUS_ENGINE = None
    return _FOCUSED_CAMERA


def _focus_keep(camera_id: str) -> web.Response:
    """The page still shows this camera; another device's newer choice stays."""
    global _FOCUSED_CAMERA, _FOCUS_ENGINE
    if focused_camera() in (None, camera_id):
        _FOCUSED_CAMERA, _FOCUS_ENGINE = camera_id, "go2rtc"
        _FOCUS_SEEN["t"] = time.monotonic()
    return web.json_response({"status": "ok", "focused": _FOCUSED_CAMERA})


async def _focus_set_go2rtc(camera_id: str) -> web.Response:
    """Enter Enhanced View on the go2rtc engine.

    Records focus, so the card's polls for this camera stop spawning work and
    other cameras throttle as usual. Starts no native-res snap_loop: go2rtc
    serves the video, decoded by the viewing device.

    The thumbnail snap_loop is the one thing that must be decided here,
    because motion detection runs inside it (it compares consecutive JPEG
    frames). Since 2.6.5 an armed camera's loop never idles out, and
    _motion_keeper restarts it:
      * Motion armed: keep it running, and start it if it is not. Motion
        recording keeps working, at the cost of a second RTSP session and
        the thumbnail decode the grid view runs anyway.
      * Motion off: stop it, so go2rtc holds the only RTSP session and the
        Pi decodes nothing for this camera.
    """
    global _FOCUSED_CAMERA, _FOCUS_ENGINE
    _FOCUSED_CAMERA = camera_id
    _FOCUS_ENGINE = "go2rtc"
    _FOCUS_SEEN["t"] = time.monotonic()
    camera = CAMERAS[camera_id]
    state = _SNAP.get(camera_id)
    ms = _MOTION.get(camera_id)
    # 2.6.6: only while the snapshot path is this camera's detector; with
    # live detection running, motion does not need the thumbnail loop.
    if ms and ms.get("enabled") and not ms.get("detector_live"):
        running = bool(state and state.get("task") and not state["task"].done())
        if not running:
            url = build_authenticated_url(camera)
            if url:
                _snap_last_access[camera_id] = time.monotonic()
                _snap_state(camera_id)["task"] = asyncio.create_task(
                    snap_loop(camera_id, url, camera))
        log.info(f"Focus: entering enhanced view for {camera_id} (engine: "
                 f"go2rtc) — motion detection is armed, so the thumbnail "
                 f"loop keeps running beside go2rtc")
    else:
        log.info(f"Focus: entering enhanced view for {camera_id} "
                 f"(engine: go2rtc)")
        task = state.get("task") if state else None
        if task and not task.done():
            proc = state.get("proc")
            if proc is not None and proc.returncode is None:
                # The documented clean exit: snap_loop's EOF branch sees the
                # flag, pops it, and returns without restarting.
                state["focus_leave_kill"] = True
                try:
                    proc.kill()
                    log.info(f"Focus: stopped thumbnail ffmpeg for "
                             f"{camera_id} — go2rtc holds the stream")
                except ProcessLookupError:
                    state.pop("focus_leave_kill", None)
            else:
                # No live ffmpeg to consume the flag (between restarts, or on
                # the HTTP snapshot path), so cancel and set no flag. An
                # unconsumed flag makes the NEXT thumbnail loop skip its first
                # restart: the 2.4.0-rc3.3 Bug A shape.
                task.cancel()
    return web.json_response({"status": "ok", "focused": camera_id,
                              "engine": "go2rtc"})


async def handle_focus_set(request: web.Request) -> web.Response:
    """POST /snap/focus/{camera_id} — enter full-screen focus mode.

    4.6.0 (C21): always the go2rtc engine (_focus_set_go2rtc). The classic
    engine, which decoded the camera on the Pi at full size, is gone.
    """
    camera_id = request.match_info["camera_id"]
    if camera_id not in CAMERAS:
        return web.json_response({"error": "Camera not found"}, status=404)
    if request.rel_url.query.get("keep"):
        return _focus_keep(camera_id)
    return await _focus_set_go2rtc(camera_id)


async def handle_focus_clear(request: web.Request) -> web.Response:
    """DELETE /snap/focus — exit full-screen focus mode."""
    global _FOCUSED_CAMERA, _FOCUS_ENGINE
    prev = _FOCUSED_CAMERA
    engine = _FOCUS_ENGINE
    _FOCUS_ENGINE = None
    log.info(f"Focus: leaving enhanced view (was: {prev}, engine: {engine})")
    _FOCUSED_CAMERA = None
    # Nothing to kill: this engine started no native-res loop, and the
    # browser has already closed its WebSocket. Drop any focus_leave_kill
    # flag the stopped thumbnail loop has not consumed yet, so the next
    # thumbnail loop restarts normally instead of hitting the
    # 2.4.0-rc3.3 Bug A shape.
    state = _SNAP.get(prev) if prev else None
    if state:
        state.pop("focus_leave_kill", None)
    return web.json_response({"status": "ok"})
