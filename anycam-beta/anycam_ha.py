"""D10 and D11 (4.4.0): AnyCam's cameras as Home Assistant entities.

CrystalHeeler, 2026-12-06: no setup and no second login. The entities match
AnyCam's cards as they are; a camera with no login shows AnyCam's login
prompt on the dashboard; a rename in either place renames both; Home
Assistant is never restarted without the user's press.

How it fits together:

- AnyCam copies its integration (ha_integration/anycam) into Home
  Assistant's custom_components folder (map homeassistant_config) and posts a
  Supervisor discovery message ("anycam"). After Home Assistant's next
  restart the integration takes the message and makes its config entry with
  no form.
- The integration talks to AnyCam on 127.0.0.1 (Home Assistant and the add-on
  both run on the host network), with a token that AnyCam keeps in /data.
  B101 lets only loopback and the ingress proxy in; the /api/ha routes also
  need the token.
- Video: the integration's camera entity gives Home Assistant AnyCam's go2rtc
  RTSP relay on 127.0.0.1, so each camera keeps one connection.
- State and events go to the integration over one WebSocket.

This file imports anycam_motion, anycam_go2rtc and anycam_backup, so they
must not import it back: anycam_motion takes ha_event through NEEDS.
"""
import asyncio
import hmac
import io
import json
import logging
import os
import secrets
import shutil
import time
from pathlib import Path

from aiohttp import web, WSMsgType

import anycam_backup
import anycam_go2rtc
import anycam_motion
import anycam_zones
from anycam_host import write_store                          # 5.0.0-rc2

log = logging.getLogger("anycam")

# Taken from camera_discovery.py at start-up (anycam_host.bind).
NEEDS = (
    'CAMERAS', 'DATA_DIR', 'INGRESS_PATH', 'PORT', '_SNAP', '_cards_in_order', 'save_cameras',
    'build_authenticated_url',
)

DOMAIN = "anycam"
INTEGRATION_SRC = Path(os.environ.get("ANYCAM_HA_INTEGRATION", "/ha_integration/anycam"))
HA_CONFIG = Path(os.environ.get("ANYCAM_HA_CONFIG", "/homeassistant"))
TOKEN_NAME = "ha-token"
INTEGRATION_HEADER = "X-AnyCam-Integration"
PUSH_S = 1.0                 # the state is compared and sent this often
ONLINE_WINDOW_S = 120.0      # a picture this recent means the camera is online
SNAP_FRESH_S = 10.0          # a card picture this recent is good for Home Assistant
MOTION_SHOW_S = 5.0          # the motion sensor stays on this long after the last motion
PICTURE_KEEP_S = 5.0         # a picture made for Home Assistant is reused this long
PICTURE_TIMEOUT_S = 15.0     # ffmpeg's limit for one picture
NOTICE_AFTER_S = 120.0       # no integration by then: ask for a restart
NOTICE_ID = "anycam_restart"
NOTICE_TEXT = ("Restart Home Assistant to add AnyCam's cameras to Home Assistant. "
               "Open AnyCam and press **Restart Home Assistant**, or use "
               "Settings › System › Restart.")

_HA: dict = {"token": "", "installed": "none", "bundled": "", "loaded": None,
             "restart_needed": False, "noticed": False, "started": 0.0,
             "clients": set(), "last": None, "online": {}}
_PICTURES: dict = {}         # (text lines) -> placeholder JPEG
_MADE: dict = {}             # camera id -> (monotonic time, JPEG) made for Home Assistant
_MAKING: dict = {}           # camera id -> asyncio.Lock


# ── The token and the integration files ──────────────────────────────────────
def load_token() -> str:
    """The integration's token, made once and kept in /data. Blocking."""
    path = Path(DATA_DIR) / TOKEN_NAME
    try:
        tok = path.read_text(encoding="utf-8").strip()
        if len(tok) >= 32:
            return tok
    except OSError:
        pass
    tok = secrets.token_urlsafe(32)
    write_store(path, tok, mode=0o600, keep=False)
    return tok


def manifest_version(folder: Path) -> str:
    try:
        return str(json.loads((folder / "manifest.json").read_text(encoding="utf-8")).get("version") or "")
    except (OSError, ValueError):
        return ""


def install_integration(src: Path = INTEGRATION_SRC, ha_config: Path = HA_CONFIG) -> str:
    """Copy the integration into Home Assistant's custom_components. Blocking.

    "new", "updated", "current", or "none" when Home Assistant's folder or
    the integration is not there. Only custom_components/anycam is touched.
    """
    want = manifest_version(src)
    if not want or not ha_config.is_dir():
        return "none"
    target = ha_config / "custom_components" / DOMAIN
    have = manifest_version(target)
    if have == want:
        return "current"
    staging = target.with_name(f".{DOMAIN}-new")
    shutil.rmtree(staging, ignore_errors=True)
    shutil.copytree(src, staging, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    if target.exists():
        shutil.rmtree(target)
    staging.rename(target)
    log.info(f"Home Assistant: AnyCam's integration {want} copied to custom_components "
             f"({'was ' + have if have else 'new'})")
    return "updated" if have else "new"


# ── What Home Assistant sees ─────────────────────────────────────────────────
def ha_key(cam: dict) -> str:
    """The entity key: MAC and channel, else AnyCam's id. Never the name.

    The MAC keeps the entity when the camera gets a new address; AnyCam's
    own id holds the address (anycam_backup matches the same way).
    """
    mac = anycam_backup.normal_mac(cam.get("mac_addr")).replace(":", "")
    ch = str(cam.get("channel") or "")
    if mac:
        return mac + (f"-ch{ch}" if ch else "")
    return "id-" + "".join(c if c.isalnum() else "-" for c in str(cam.get("id") or "")).strip("-")


def camera_online(camera_id: str, now: float | None = None) -> bool | None:
    """True with recent video, False while AnyCam watches and gets none, else unknown."""
    now = time.monotonic() if now is None else now
    ms = anycam_motion._MOTION.get(camera_id) or {}
    if ms.get("detector_live") or ms.get("buffer_live"):
        return True
    snap = _SNAP.get(camera_id) or {}
    if snap.get("frame_time") and now - snap["frame_time"] < ONLINE_WINDOW_S:
        return True
    if ms.get("enabled"):
        return False
    return None


def _has_stream(camera_id: str, cam: dict) -> bool:
    src = anycam_motion._motion_record_source(cam) if cam.get("status") == "ready" else None
    return bool(src) and anycam_go2rtc._go2rtc_will_relay(camera_id, src)


def camera_view(cam: dict, now: float | None = None) -> dict:
    cid = cam.get("id") or ""
    now = time.monotonic() if now is None else now
    ms = anycam_motion._MOTION.get(cid) or {}
    # 5.0.0 (C48): not while the AI has not recognized anything in it
    recording = bool(ms.get("recording")) and not ms.get("ai_pending")
    motion = recording or (bool(ms.get("enabled")) and not ms.get("ai_pending")
                           and now - (ms.get("last_motion") or 0.0) <= MOTION_SHOW_S)
    return {
        "id": cid,
        "key": ha_key(cam),
        "name": cam.get("name") or cid,
        "brand": cam.get("brand") or cam.get("manufacturer") or "",
        "model": cam.get("model") or "",
        "status": cam.get("status") or "",
        "logged_in": cam.get("status") == "ready",
        "has_stream": _has_stream(cid, cam),
        "armed": bool(ms.get("enabled")),
        "recording": recording,
        "motion": motion,
        "zones": [str(z.get("name")) for z in anycam_zones.zone_cfg(cid)["zones"] if z.get("name")],
        "zones_active": list(ms.get("rec_zone_list") or []) if recording else [],
        "online": camera_online(cid, now),
    }


def build_state() -> dict:
    cams = _cards_in_order(list(CAMERAS.values()))
    return {"integration": _HA["bundled"], "ingress_path": INGRESS_PATH,
            "cameras": [camera_view(c) for c in cams]}


# ── Events and the WebSocket ─────────────────────────────────────────────────
def media_content_id(path: Path | str) -> str | None:
    """Home Assistant's media address of a file under /media (its local media)."""
    try:
        rel = Path(path).relative_to("/media")
    except ValueError:
        return None
    return "media-source://media_source/local/" + rel.as_posix()


def _broadcast(msg: dict) -> None:
    for ws in list(_HA["clients"]):
        if ws.closed:
            _HA["clients"].discard(ws)
            continue
        asyncio.get_running_loop().create_task(_send(ws, msg))


async def _send(ws: web.WebSocketResponse, msg: dict) -> None:
    try:
        await ws.send_json(msg)
    except (ConnectionError, RuntimeError):
        _HA["clients"].discard(ws)


def ha_event(camera_id: str, kind: str, data: dict | None = None) -> None:
    """D11: an event for Home Assistant (motion_started, recording_saved, camera_offline)."""
    if not _HA["clients"]:
        return
    cam = CAMERAS.get(camera_id) or {"id": camera_id}
    if kind == "recording_saved":
        data = recording_event_data((data or {}).get("files") or [], (data or {}).get("labels") or [])
    try:
        _broadcast({"type": "event", "camera": camera_id, "key": ha_key(cam),
                    "event": kind, "data": dict(data or {})})
    except RuntimeError:        # no running loop (a test calling the motion code directly)
        pass


def recording_event_data(parts: list, labels: list) -> dict:
    files = [str(p) for p in parts]
    first = files[0] if files else ""
    return {"file": first, "files": files, "labels": list(labels),
            "media_content_id": media_content_id(first) if first else None}


def _offline_events(state: dict) -> None:
    for cam in state["cameras"]:
        was = _HA["online"].get(cam["id"])
        if was is True and cam["online"] is False:
            ha_event(cam["id"], "camera_offline")
        _HA["online"][cam["id"]] = cam["online"]


async def push_loop() -> None:
    """Send the state when it changes; fire camera_offline on a drop."""
    while True:
        await asyncio.sleep(PUSH_S)
        try:
            state = build_state()
            _offline_events(state)
            if _HA["clients"] and state != _HA["last"]:
                _HA["last"] = state
                _broadcast({"type": "state", **state})
        except Exception as ex:          # keep the loop alive; a bad card must not end it
            log.warning(f"Home Assistant: state push failed: {ex!r}")


# ── Restart notice and discovery ─────────────────────────────────────────────
def _integration_seen(version: str | None) -> None:
    _HA["loaded"] = version
    if version and version == _HA["bundled"]:
        if _HA["restart_needed"] or _HA["noticed"]:
            log.info(f"Home Assistant: AnyCam's integration {version} is running")
            asyncio.get_running_loop().create_task(_dismiss_notice())
        _HA["restart_needed"] = False
    elif _HA["installed"] != "none":
        _HA["restart_needed"] = True


async def _ha_call(path: str, payload: dict) -> bool:
    """POST to Home Assistant's API; False when it does not answer.

    4.4.1: Home Assistant drops the connection while it restarts; the error went
    unhandled and turned AnyCam's icon red after every Restart press.
    """
    import aiohttp
    try:
        await anycam_motion._ha_api("POST", path, payload)
        return True
    except (aiohttp.ClientError, asyncio.TimeoutError) as ex:
        log.info(f"Home Assistant: {path} gave no answer ({type(ex).__name__})")
        return False


async def _dismiss_notice() -> None:
    _HA["noticed"] = False
    await _ha_call("services/persistent_notification/dismiss", {"notification_id": NOTICE_ID})


async def _notice_later() -> None:
    """Ask for a restart when the integration has not connected in time."""
    await asyncio.sleep(NOTICE_AFTER_S)
    if _HA["installed"] == "none" or _HA["loaded"] == _HA["bundled"]:
        return
    _HA["restart_needed"] = True
    _HA["noticed"] = True
    log.info("Home Assistant: AnyCam's integration is not running yet — "
             "a restart of Home Assistant adds the cameras")
    await _ha_call("services/persistent_notification/create",
                   {"notification_id": NOTICE_ID, "title": "AnyCam", "message": NOTICE_TEXT})


async def _discovery() -> None:
    """Tell Home Assistant where AnyCam is (Supervisor discovery, service "anycam")."""
    import aiohttp
    token = os.environ.get("SUPERVISOR_TOKEN", "")
    if not token:
        return
    body = {"service": DOMAIN,
            "config": {"host": "127.0.0.1", "port": PORT, "token": _HA["token"]}}
    for attempt in range(5):
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
                async with s.post("http://supervisor/discovery", json=body,
                                  headers={"Authorization": f"Bearer {token}"}) as r:
                    if r.status == 200:
                        log.info("Home Assistant: discovery message sent")
                        return
                    log.warning(f"Home Assistant: discovery answered HTTP {r.status}")
        except (aiohttp.ClientError, asyncio.TimeoutError) as ex:
            log.warning(f"Home Assistant: discovery failed: {ex}")
        await asyncio.sleep(10 * (attempt + 1))


async def ha_start() -> None:
    """Start-up: the token, the integration files, discovery, the state push."""
    _HA["started"] = time.monotonic()
    _HA["bundled"] = await asyncio.to_thread(manifest_version, INTEGRATION_SRC)
    try:
        _HA["token"] = await asyncio.to_thread(load_token)
        _HA["installed"] = await asyncio.to_thread(install_integration)
    except OSError as ex:
        log.warning(f"Home Assistant: could not set up the integration: {ex}")
        _HA["installed"] = "none"
    if _HA["installed"] == "none":
        log.info("Home Assistant: no Home Assistant folder or integration; no entities")
        return
    if _HA["installed"] in ("new", "updated"):
        _HA["restart_needed"] = True
    loop = asyncio.get_running_loop()
    loop.create_task(_discovery())
    loop.create_task(_notice_later())
    loop.create_task(push_loop())


# ── Pictures ─────────────────────────────────────────────────────────────────
def placeholder_jpeg(lines: tuple[str, ...]) -> bytes:
    """A 640x360 picture with text, for a camera with no login or no picture."""
    if lines in _PICTURES:
        return _PICTURES[lines]
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGB", (640, 360), (28, 31, 38))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=26)
    except TypeError:            # Pillow before 10.1
        font = ImageFont.load_default()
    y = 180 - 20 * len(lines)
    for text in lines:
        w = draw.textlength(text, font=font)
        draw.text(((640 - w) / 2, y), text, fill=(225, 228, 234), font=font)
        y += 40
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    _PICTURES[lines] = buf.getvalue()
    return _PICTURES[lines]


def picture_source(cam: dict) -> str | None:
    """The stream a Home Assistant picture is made from: the smallest, else the main.

    4.4.1: go2rtc's frame.jpeg gave no picture from the DVR's 4K H.265 main
    streams (test system B, 2026-12-08: "No picture right now" on every card).
    A frame of the sub-stream costs the Pi little (B98 does the same for cards).
    """
    sub = anycam_go2rtc._card_snap_stream(cam)
    if sub and sub.get("url"):
        return build_authenticated_url(cam, url=sub["url"]) or None
    return anycam_motion._motion_record_source(cam)


async def _one_frame(url: str) -> bytes | None:
    """One JPEG, 640 wide, from an RTSP address (AnyCam's go2rtc relay)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-loglevel", "error", "-rtsp_transport", "tcp",
            "-timeout", "8000000", "-i", url, "-frames:v", "1", "-vf", "scale=640:-2",
            "-f", "image2", "-c:v", "mjpeg", "-q:v", "5", "pipe:1",
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
    except OSError as ex:
        log.debug(f"Home Assistant: picture ffmpeg did not start: {ex}")
        return None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), PICTURE_TIMEOUT_S)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return None
    return out if out[:2] == b"\xff\xd8" else None


async def made_picture(camera_id: str, cam: dict) -> bytes | None:
    """A picture from AnyCam's relay, one ffmpeg at a time per camera, kept 5 s."""
    hit = _MADE.get(camera_id)
    if hit and time.monotonic() - hit[0] < PICTURE_KEEP_S:
        return hit[1]
    lock = _MAKING.setdefault(camera_id, asyncio.Lock())
    async with lock:
        hit = _MADE.get(camera_id)
        if hit and time.monotonic() - hit[0] < PICTURE_KEEP_S:
            return hit[1]
        src = picture_source(cam)
        relay = await anycam_go2rtc._go2rtc_relay(camera_id, src) if src else None
        if not (relay and anycam_go2rtc._go2rtc_relayed(relay)):
            return None
        jpeg = await _one_frame(relay)
        if jpeg:
            _MADE[camera_id] = (time.monotonic(), jpeg)
        else:
            log.debug(f"Home Assistant: no picture from {camera_id}'s relay")
        return jpeg


async def camera_jpeg(camera_id: str) -> bytes:
    cam = CAMERAS.get(camera_id) or {}
    name = (cam.get("name") or camera_id)[:40]
    if cam.get("status") != "ready":
        return placeholder_jpeg((name, "Log in to this camera", "in AnyCam"))
    snap = _SNAP.get(camera_id) or {}
    if snap.get("frame") and time.monotonic() - (snap.get("frame_time") or 0) < SNAP_FRESH_S:
        return snap["frame"]
    if frame := await made_picture(camera_id, cam):
        return frame
    return placeholder_jpeg((name, "No picture right now"))


async def stream_url(camera_id: str) -> str | None:
    """AnyCam's go2rtc relay of the camera's main stream, or None. Never the camera itself."""
    cam = CAMERAS.get(camera_id)
    if not cam or cam.get("status") != "ready":
        return None
    src = anycam_motion._motion_record_source(cam)
    if not src:
        return None
    relay = await anycam_go2rtc._go2rtc_relay(camera_id, src)
    return relay if anycam_go2rtc._go2rtc_relayed(relay) else None


# ── Routes ───────────────────────────────────────────────────────────────────
def authorized(request: web.Request) -> bool:
    tok = _HA["token"]
    got = request.headers.get("Authorization", "")
    return bool(tok) and hmac.compare_digest(got.encode(), f"Bearer {tok}".encode())


def _need_auth(handler):
    async def wrapped(request: web.Request):
        if not authorized(request):
            return web.json_response({"error": "token"}, status=401)
        return await handler(request)
    wrapped.__name__ = handler.__name__
    return wrapped


@_need_auth
async def api_ha_state(request: web.Request) -> web.Response:
    _integration_seen(request.headers.get(INTEGRATION_HEADER))
    return web.json_response(build_state())


@_need_auth
async def api_ha_ws(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(heartbeat=30.0)
    await ws.prepare(request)
    _integration_seen(request.headers.get(INTEGRATION_HEADER))
    _HA["clients"].add(ws)
    log.info("Home Assistant: the integration connected")
    try:
        state = build_state()
        _HA["last"] = state
        await ws.send_json({"type": "state", **state})
        async for msg in ws:
            if msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                break
    finally:
        _HA["clients"].discard(ws)
    return ws


@_need_auth
async def api_ha_stream(request: web.Request) -> web.Response:
    return web.json_response({"url": await stream_url(request.match_info["camera_id"])})


@_need_auth
async def api_ha_snapshot(request: web.Request) -> web.Response:
    cid = request.match_info["camera_id"]
    if cid not in CAMERAS:
        return web.Response(status=404)
    return web.Response(body=await camera_jpeg(cid), content_type="image/jpeg")


@_need_auth
async def api_ha_rename(request: web.Request) -> web.Response:
    """A rename made in Home Assistant renames the card (CrystalHeeler, 2026-12-06)."""
    cid = request.match_info["camera_id"]
    try:
        name = str((await request.json()).get("name") or "").strip()[:80]
    except (ValueError, AttributeError):
        return web.json_response({"error": "Invalid JSON"}, status=400)
    if cid not in CAMERAS or not name:
        return web.json_response({"error": "Not found"}, status=404)
    if CAMERAS[cid].get("name") != name:
        CAMERAS[cid]["name"] = name
        CAMERAS[cid]["user_saved"] = True
        save_cameras()
        log.info(f"Home Assistant: {cid} renamed to {name!r} in Home Assistant")
    return web.json_response({"ok": True})


@_need_auth
async def api_ha_arm(request: web.Request) -> web.Response:
    cid = request.match_info["camera_id"]
    try:
        want = bool((await request.json()).get("enabled"))
    except (ValueError, AttributeError):
        return web.json_response({"error": "Invalid JSON"}, status=400)
    if cid not in CAMERAS:
        return web.json_response({"error": "Not found"}, status=404)
    return web.json_response({"armed": await anycam_motion.set_armed(cid, want)})


async def api_ha_status(request: web.Request) -> web.Response:
    """For AnyCam's page (through ingress): does Home Assistant need a restart?"""
    return web.json_response({"restart_needed": _HA["restart_needed"],
                              "installed": _HA["installed"], "integration": _HA["loaded"]})


async def api_ha_restart(request: web.Request) -> web.Response:
    """The page's Restart button: restart Home Assistant, only on the user's press."""
    if not _HA["restart_needed"]:
        return web.json_response({"ok": False, "reason": "no restart is needed"}, status=409)
    log.info("Home Assistant: restart requested from AnyCam's page")
    # No answer is normal here: Home Assistant closes the connection as it restarts
    await _ha_call("services/homeassistant/restart", {})
    return web.json_response({"ok": True})


def add_routes(app: web.Application) -> None:
    app.router.add_get("/api/ha/state", api_ha_state)
    app.router.add_get("/api/ha/ws", api_ha_ws)
    app.router.add_get("/api/ha/stream/{camera_id}", api_ha_stream)
    app.router.add_get("/api/ha/snapshot/{camera_id}", api_ha_snapshot)
    app.router.add_post("/api/ha/rename/{camera_id}", api_ha_rename)
    app.router.add_post("/api/ha/arm/{camera_id}", api_ha_arm)
    app.router.add_get("/api/ha-status", api_ha_status)
    app.router.add_post("/api/ha-restart", api_ha_restart)
