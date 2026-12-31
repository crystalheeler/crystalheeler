"""C52 (5.0.0): what the user chose to ignore, for example a flag the AI takes for a person.

CrystalHeeler, 2026-12-30: click a wrong box in the player and choose Ignore. That
type, at about that size and in that spot, no longer counts on that camera: no
recording, no name, no alert, no box, until it is removed in the camera's settings.
Everything else there still counts. The AI cannot tell a real person of that size in
that spot from the flag, so that person is ignored too, until they step away.

The finds are taken out before the tracker sees them. So an ignored thing never
starts or continues anything, and its box cannot be mixed up with a person beside it.

anycam_motion.py keeps the list in /data/motion.json, and without the pictures in
the copies of the settings. It imports this file, so what is needed from there comes
through camera_discovery.py.
"""
import asyncio
import base64
import io
import logging
import re
import secrets
import time
from pathlib import Path

from aiohttp import web
from PIL import Image

import anycam_zones
from anycam_tracker import iou

log = logging.getLogger("anycam")

# Taken from camera_discovery.py at start-up (anycam_host.bind).
NEEDS = ('CAMERAS', '_cam_folder_name', '_motion_save')

# How much of the place that two boxes take up together both must cover. Measured on
# a flag in the wind, 1,441 boxes in 16 recordings (2026-12-30): at 0.5 only 45 of 100
# boxes one could click cover all the others, at 0.4 91 do. A person walking past or
# out of the picture beside it stays below, but for the last moment.
SHARE = 0.4
MOST = 30                       # for each camera
PIC_MAX = 16_000                # characters of the small picture for the list
PIC_START = "data:image/jpeg;base64,"
KINDS = ("person", "animal", "vehicle", "carried", "sports", "electronics")
IGNORED: dict[str, list[dict]] = {}     # camera id -> [{"id", "kind", "box", "rec", "at", "pic"}]
_REMOVED: dict[str, tuple[str, dict]] = {}   # the last ones removed, for Undo: id -> (camera id, item)
REMOVED_MAX = 50


def left(camera_id: str, finds: list) -> list:
    """The finds, [kind, score, x1, y1, x2, y2], without those the user ignores on this camera."""
    items = IGNORED.get(camera_id)
    if not items or camera_id in anycam_zones.RESTING:       # 5.0.0-rc16: a camera that turns
        return finds
    return [f for f in finds if not any(i["kind"] == f[0] and iou(i["box"], f[2:6]) >= SHARE for i in items)]


def _clean_box(raw: object) -> list[float] | None:
    if not isinstance(raw, list) or len(raw) != 4 or any(
            isinstance(v, bool) or not isinstance(v, (int, float)) for v in raw):
        return None
    box = [round(min(1.0, max(0.0, float(v))), 4) if v == v else 0.0 for v in raw]
    return box if box[2] > box[0] and box[3] > box[1] else None


def _clean_pic(raw: object) -> str | None:
    """The small picture, when it really is one. Without it the list still works."""
    if not isinstance(raw, str) or len(raw) > PIC_MAX or not raw.startswith(PIC_START):
        return None
    try:
        with Image.open(io.BytesIO(base64.b64decode(raw[len(PIC_START):], validate=True)), formats=["JPEG"]) as img:
            return raw if max(img.size) <= 256 else None
    except (ValueError, OSError):
        return None


def clean_ignored(raw: object) -> dict | None:
    """One ignored thing as it is kept; None when it is not one."""
    if not isinstance(raw, dict) or raw.get("kind") not in KINDS:
        return None
    box = _clean_box(raw.get("box"))
    if box is None:
        return None
    number, at = raw.get("id"), raw.get("at")
    return {"id": number if isinstance(number, str) and re.fullmatch(r"[0-9a-f]{12}", number) else secrets.token_hex(6),
            "kind": raw["kind"], "box": box, "rec": str(raw.get("rec") or "")[:200],
            "at": at if isinstance(at, (int, float)) and not isinstance(at, bool) else int(time.time()),
            "pic": _clean_pic(raw.get("pic"))}


def set_items(camera_id: str, raw: object) -> None:
    """Replace a camera's list, from the settings file or a copy. A copy has no pictures: known ones stay."""
    pics = {i["id"]: i["pic"] for i in IGNORED.get(camera_id, [])}
    items = [c for c in map(clean_ignored, raw if isinstance(raw, list) else []) if c][:MOST]
    for i in items:
        i["pic"] = i["pic"] or pics.get(i["id"])
    if items:
        IGNORED[camera_id] = items
    else:
        IGNORED.pop(camera_id, None)


def for_copy(camera_id: str) -> list[dict]:
    """A camera's list for a copy of the settings: without the pictures, which would make the copy too large."""
    return [{k: v for k, v in i.items() if k != "pic"} for i in IGNORED.get(camera_id, [])]


# ── the page ─────────────────────────────────────────────────────────────────
def _camera_of(asked: dict) -> str | None:
    """The camera, by its id or by the folder of one of its recordings."""
    if asked.get("camera"):
        return asked["camera"] if asked["camera"] in CAMERAS else None
    parts = Path(str(asked.get("path") or "")).parts
    if len(parts) < 2:
        return None
    here = [cid for cid, cam in list(CAMERAS.items()) if _cam_folder_name(cam) == parts[0]]
    return here[0] if len(here) == 1 else None      # two cameras with one folder: nobody can say which


def _answer(camera_id: str | None, **more: object) -> web.Response:
    return web.json_response({"camera": camera_id, "share": SHARE, "items": IGNORED.get(camera_id, []), **more})


async def _save(camera_id: str, what: str) -> None:
    log.info(f"AI [{camera_id}]: {what}")
    try:
        await asyncio.to_thread(_motion_save)
    except OSError as ex:
        log.warning(f"AI [{camera_id}]: could not save what is ignored: {ex}")


async def api_ignored(request: web.Request) -> web.Response:
    """What is ignored on a camera, named by ?camera=<id> or ?path=<its recording>.

    POST {"path", "kind", "box", "pic"} adds one; {"camera", "back": id} brings a removed
    one back. DELETE ?camera=<id>&id=<id> removes one.
    """
    if request.method == "POST":
        try:
            asked = await request.json()
        except ValueError:
            asked = None
        if not isinstance(asked, dict):
            return web.json_response({"error": "Invalid request"}, status=400)
    else:
        asked = dict(request.rel_url.query)
    camera_id = _camera_of(asked)
    if request.method == "GET":
        if "path" in asked and camera_id in anycam_zones.RESTING:
            return web.json_response({"camera": camera_id, "share": SHARE, "items": []})    # the player hides nothing
        return _answer(camera_id)
    if camera_id is None:
        return web.json_response({"error": "This recording's camera is not in AnyCam any more."}, status=404)
    items = IGNORED.get(camera_id, [])
    if request.method == "DELETE":
        item = next((i for i in items if i["id"] == asked.get("id")), None)
        if item is not None:
            set_items(camera_id, [i for i in items if i is not item])
            _REMOVED[item["id"]] = camera_id, item
            while len(_REMOVED) > REMOVED_MAX:
                del _REMOVED[next(iter(_REMOVED))]
            await _save(camera_id, f"{item['kind']} at {item['box']} counts again")
        return _answer(camera_id)
    if "back" in asked:
        was = _REMOVED.pop(str(asked["back"]), None)
        item = was[1] if was and was[0] == camera_id else None
    else:
        item = clean_ignored({"kind": asked.get("kind"), "box": asked.get("box"), "pic": asked.get("pic"),
                      "rec": anycam_zones.rec_base(Path(str(asked.get("path") or "")).name)})
    if item is None:
        return web.json_response({"error": "Invalid request"}, status=400)
    if "back" not in asked and camera_id in anycam_zones.RESTING:
        return web.json_response({"error": "Ignore isn't used on a camera that turns."}, status=409)
    if len(items) >= MOST:
        return web.json_response({"error": f"{MOST} things are ignored on this camera already. Remove one first."},
                                 status=409)
    set_items(camera_id, [*items, item])
    await _save(camera_id, f"{item['kind']} at {item['box']} is ignored from now on")
    return _answer(camera_id, added=item["id"])


def add_ignore_routes(app: web.Application) -> None:
    app.router.add_get("/api/ignored", api_ignored)
    app.router.add_post("/api/ignored", api_ignored)
    app.router.add_delete("/api/ignored", api_ignored)
