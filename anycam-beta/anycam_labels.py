"""C45 (5.0.0): the AI in motion detection: person, animal and vehicle, live.

CrystalHeeler, 2026-12-28: recognition is part of the motion event, never a
step that goes back over saved files. Motion starts an event; from then until
it ends, YOLOv9 Small looks at the live picture, and the recording gets its
name from what was recognized, comma-separated:

    Porch-20261228-101500-person.mp4
    Porch-20261228-101500-part02-animal,person.mp4

Each look takes the newest full-quality keyframe from the buffer recordings
start from (anycam_motion._TsBuffer), so a camera gets no extra connection.
The model sees it twice: the area where detection is set, and a close-up of
what is moving. Only what is in that area counts. One separate process
(anycam_label_worker.py) does the looking; cameras with motion at the same
time take turns, always with their newest picture, so nothing waits in line.

This file imports anycam_motion and anycam_upload, so they must not import it
back: anycam_motion takes labels_motion and labels_recording_saved through NEEDS.
"""
import asyncio
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import anycam_motion
import anycam_upload
import anycam_zones

log = logging.getLogger("anycam")

# Taken from camera_discovery.py at start-up (anycam_host.bind).
NEEDS = ('CFG_KEEP_UNRECOGNIZED', 'CFG_LABELS', 'ha_event')

MODEL = Path("/models/yolov9s_448.onnx")
WORKER = Path(__file__).with_name("anycam_label_worker.py")
LOOK_TIMEOUT_S = 60.0     # one look takes a few seconds on a Pi 4
START_TIMEOUT_S = 120.0
IDLE_S = 60.0             # the process ends, and gives its memory back, after this long without motion
LEFT_S = 2.0              # an event without a recording for this long is over (a light, a full disk)
RETRY_S = 600.0           # after the process failed, the next try
POLL_S = 0.25             # during motion, how often to check for a new keyframe
HOT_C = 75.0              # a Pi 4 slows itself down at 80
MIN_SCORE = 0.40          # how sure the model must be for a label
SAME_PLACE_IOU = 0.5
PARKED_SHARE = 0.5        # a vehicle in one place in this share of the pictures around it is parked;
NEARBY = 8                # ... so many pictures before it, and after it
IN_AREA_SHARE = 0.25      # this much of a box inside the detection area counts, or its feet
CLOSE_UP_MIN = 0.25       # the close-up's smallest side, as a share of the picture ...
CLOSE_UP_MAX = 0.60       # ... and movement wider than this needs none
CLOSE_UP_ROOM = 1.8       # the close-up is this much larger than the movement
THERMAL = Path("/sys/class/thermal/thermal_zone0/temp")
WHOLE = [0.0, 0.0, 1.0, 1.0]

# camera_id -> the motion event in progress; see labels_motion
_EVENTS: dict[str, dict] = {}
_WORKER: dict = {"proc": None, "used": 0.0, "retry_at": 0.0}
_WAKE: asyncio.Event | None = None


# ── boxes: [x1, y1, x2, y2] in shares of the camera's picture ────────────────
def _area(b: list) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _cut(a: list, b: list) -> list:
    """The part of a inside b."""
    return [max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])]


def _iou(a: list, b: list) -> float:
    inter = _area(_cut(a, b))
    return inter / (_area(a) + _area(b) - inter) if inter else 0.0


def _bounds(cells: list[int], grid: tuple) -> list:
    xs, ys = [i % grid[0] for i in cells], [i // grid[0] for i in cells]
    return [min(xs) / grid[0], min(ys) / grid[1], (max(xs) + 1) / grid[0], (max(ys) + 1) / grid[1]]


def _roomy(box: list, factor: float, least: float) -> list:
    """The box made larger around its centre, at least `least` wide and high, inside the picture."""
    out = [0.0] * 4
    for i in (0, 1):
        size = min(1.0, max(least, (box[i + 2] - box[i]) * factor))
        start = min(max(0.0, (box[i] + box[i + 2] - size) / 2), 1.0 - size)
        out[i], out[i + 2] = round(start, 4), round(start + size, 4)
    return out


# ── where to look, and what counts ───────────────────────────────────────────
def _in_zone_event(camera_id: str, ms: dict) -> bool:
    """True when a zone started this event or has seen it since."""
    hold = ms.get("hold") or {}
    return anycam_zones.has_zones(camera_id) and bool(
        ms.get("rec_zone_list") if ms.get("recording") else hold.get("zone"))


def watched_cells(camera_id: str, zone_event: bool) -> set[int] | None:
    """The cells of ZONE_GRID where a find counts; None for the whole picture.

    An event in a zone: only the zones that are on. Outside them: everything
    but the zones that are off, where the camera detects outside its zones.
    """
    if not anycam_zones.has_zones(camera_id):
        return None
    masks = anycam_zones.masks(camera_id, anycam_zones.ZONE_GRID)
    cells = {i for z, inside in masks if z["level"] > 0 for i in inside}
    if not zone_event and not anycam_zones.zones_only(camera_id):
        cells.update(anycam_zones.outside_cells(camera_id, anycam_zones.ZONE_GRID))
    return cells


def counts_here(box: list, cells: set[int] | None) -> bool:
    """Is this find where detection is set: its feet, or IN_AREA_SHARE of it?"""
    if cells is None:
        return True
    gw, gh = anycam_zones.ZONE_GRID
    x1, x2 = int(box[0] * gw), min(gw - 1, int(box[2] * gw))
    y1, y2 = int(box[1] * gh), min(gh - 1, int(box[3] * gh))
    if y2 * gw + min(gw - 1, int((box[0] + box[2]) / 2 * gw)) in cells:
        return True
    inside = sum(y * gw + x in cells for y in range(y1, y2 + 1) for x in range(x1, x2 + 1))
    return inside >= IN_AREA_SHARE * max(1, (x2 - x1 + 1) * (y2 - y1 + 1))


def close_up(flags: bytes | None, cells: set[int] | None) -> list | None:
    """The view around what is moving, or None: nothing moves, or nearly everything."""
    if not flags:
        return None
    grid = gw, gh = anycam_motion._grid_of(len(flags))
    use = cells if grid == anycam_zones.ZONE_GRID else None
    # a single changed cell is noise: count those with a changed neighbour
    moving = [i for i, f in enumerate(flags) if f and (use is None or i in use)
              and any(0 <= i + d < len(flags) and flags[i + d] for d in (-1, 1, -gw, gw))]
    if not moving:
        return None
    box = _bounds(moving, grid)
    if max(box[2] - box[0], box[3] - box[1]) > CLOSE_UP_MAX:
        return None
    return _roomy(box, CLOSE_UP_ROOM, CLOSE_UP_MIN)


def views_for(camera_id: str, ms: dict) -> list[list]:
    """The parts of the picture the model looks at, each at its full size."""
    cells = watched_cells(camera_id, _in_zone_event(camera_id, ms))
    if cells is not None and not cells:
        return []
    first = _roomy(_bounds(list(cells), anycam_zones.ZONE_GRID), 1.2, CLOSE_UP_MIN) if cells else WHOLE
    near = close_up(ms.get("moving"), cells)
    return [first] + ([near] if near and _area(near) < 0.8 * _area(first) else [])


def _still(pictures: list[dict], box: list, view: list) -> bool | None:
    """Is a vehicle in this place in most of these pictures? None: none of them shows the place."""
    shown = same = 0
    for pic in pictures:
        if not any(_area(_cut(box, v)) >= 0.5 * _area(box) for v in pic["views"]):
            continue
        shown += 1
        # a view can cut a car off at its edge: compare the part both views show
        same += any(o[0] == "vehicle" and _iou(_cut(o[2:6], view), _cut(box, o[6])) > SAME_PLACE_IOU
                    for o in pic["found"])
    return same >= PARKED_SHARE * shown if shown else None


def recognized(pictures: list[dict]) -> list[dict[str, float]]:
    """For each picture: the kinds that count, each with its best score.

    A find is [kind, score, x1, y1, x2, y2, view, inside]; inside: it is where
    detection is set. A vehicle counts when it was not in the same place just
    before, or no longer is just after: a parked one does not. Faint finds only
    help to see that, because the model is less sure of a car in some pictures.
    """
    out = []
    for n, pic in enumerate(pictures):
        kinds: dict[str, float] = {}
        for kind, score, *box, view, inside in pic["found"]:
            if score < MIN_SCORE or not inside:
                continue
            if kind == "vehicle" and False not in (
                    _still(pictures[max(0, n - NEARBY):n], box, view),
                    _still(pictures[n + 1:n + 1 + NEARBY], box, view)):
                continue
            kinds[kind] = max(score, kinds.get(kind, 0.0))
        out.append(kinds)
    return out


# ── the event ────────────────────────────────────────────────────────────────
def available() -> bool:
    return CFG_LABELS and MODEL.exists() and time.monotonic() >= _WORKER["retry_at"]


def labels_motion(camera_id: str, new: bool = False) -> None:
    """Motion: look at this camera from now on (called by the recorder)."""
    if not CFG_LABELS:
        return
    if new or camera_id not in _EVENTS:
        _EVENTS[camera_id] = {"began": time.monotonic(), "looked": 0.0, "keyframe": 0.0,
                              "quiet": None, "pictures": [], "told": [], "problem": None, "slowest": 0.0}
        anycam_motion._motion_state(camera_id)["labels"] = []
    if _WAKE is not None:
        _WAKE.set()


def _tell(camera_id: str, event: dict, ms: dict) -> None:
    """Show what has been recognized so far, and tell Home Assistant once for each kind."""
    best: dict[str, float] = {}
    for kinds in recognized(event["pictures"]):
        for kind, score in kinds.items():
            best[kind] = max(score, best.get(kind, 0.0))
    ms["labels"] = sorted(best)
    if not ms.get("recording"):
        return                    # the start can still be cancelled (a light)
    for kind in sorted(set(best) - set(event["told"])):
        event["told"].append(kind)
        log.info(f"AI [{camera_id}]: {kind} ({best[kind]:.0%}), "
                 f"{time.monotonic() - event['began']:.1f} s after the motion started")
        ha_event(camera_id, "object_detected",
                 {"label": kind, "labels": ms["labels"], "zone": ms.get("rec_zone")})


def _rename(path: Path, labels: list[str]) -> Path:
    """Add the labels to the file name; the old path when that is not possible."""
    if not labels:
        return path
    new = path.with_name(f"{path.stem}-{','.join(labels)}{path.suffix}")
    try:
        if new.exists():
            raise FileExistsError(new.name)
        path.rename(new)
    except OSError as ex:
        log.warning(f"AI: could not name {path.name} after what it shows: {ex}")
        return path
    return new


def _delete(camera_id: str, parts: list[Path]) -> None:
    for p in parts:
        try:
            p.unlink()
            log.info(f"AI [{camera_id}]: {p.name} deleted, nothing recognized (Keep Recordings Without "
                     f"a Recognized Object is off)")
        except OSError as ex:
            log.warning(f"AI [{camera_id}]: could not delete {p.name}: {ex}")


def _by_part(event: dict, parts: list[Path]) -> list[list[str]]:
    """What was recognized while each file was being recorded."""
    ends = []
    for p in parts:
        try:
            ends.append(p.stat().st_mtime)
        except OSError:
            ends.append(0.0)
    out: list[set] = [set() for _ in parts]
    for pic, kinds in zip(event["pictures"], recognized(event["pictures"])):
        out[next((i for i, end in enumerate(ends) if pic["time"] <= end), len(parts) - 1)].update(kinds)
    return [sorted(s) for s in out]


def labels_recording_saved(camera_id: str, parts: list[Path]) -> None:
    """A recording has ended: name its files, upload them, tell Home Assistant.

    With keep_unrecognized off, a recording in which nothing was recognized is
    deleted, but only when every look worked: a failure never costs a recording.
    """
    event = _EVENTS.pop(camera_id, None)
    anycam_motion._motion_state(camera_id)["labels"] = []
    if not parts:
        return
    labels: list[list[str]] = [[] for _ in parts]
    if event:
        labels = _by_part(event, parts)
        looks = len(event["pictures"])
        found = ", ".join(sorted({x for part in labels for x in part})) or "nothing recognized"
        if looks:
            log.info(f"AI [{camera_id}]: {found}, in {looks} live picture(s), "
                     f"slowest look {event['slowest']:.1f} s")
        else:
            log.warning(f"AI [{camera_id}]: no live picture was looked at"
                        f" ({event['problem'] or 'the event ended before the first look'})")
        if looks and not event["problem"] and not any(labels) and not CFG_KEEP_UNRECOGNIZED:
            _delete(camera_id, parts)
            return
    files = [_rename(p, found) for p, found in zip(parts, labels)]
    anycam_upload.enqueue(camera_id, files)
    ha_event(camera_id, "recording_saved",
             {"files": files, "labels": sorted({x for part in labels for x in part})})


# ── the recognition process ──────────────────────────────────────────────────
async def _start() -> asyncio.subprocess.Process:
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(WORKER), str(MODEL), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    _WORKER["proc"] = proc
    began = time.monotonic()
    line = await asyncio.wait_for(proc.stdout.readline(), START_TIMEOUT_S)
    if not json.loads(line or b"{}").get("ready"):
        raise RuntimeError("the recognition process did not start; see the lines above")
    log.info(f"AI: recognition started in {time.monotonic() - began:.1f} s (pid {proc.pid})")
    return proc


async def _stop() -> None:
    """End the process, whatever it is doing."""
    proc, _WORKER["proc"] = _WORKER["proc"], None
    if proc is None:
        return
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    await proc.wait()


async def _ask(picture: bytes, views: list[list]) -> dict:
    """What the model sees in one keyframe; {"error": ...} when it could not look."""
    try:
        proc = _WORKER["proc"]
        if proc is None or proc.returncode is not None:
            proc = await _start()
        proc.stdin.write(json.dumps({"bytes": len(picture), "views": views}).encode() + b"\n" + picture)
        await proc.stdin.drain()
        answer = json.loads(await asyncio.wait_for(proc.stdout.readline(), LOOK_TIMEOUT_S))
        _WORKER["used"] = time.monotonic()
        return answer
    except (OSError, ValueError, RuntimeError, asyncio.TimeoutError) as ex:
        await _stop()
        _WORKER["retry_at"] = time.monotonic() + RETRY_S
        log.warning(f"AI: recognition failed: {type(ex).__name__} {ex}; off for "
                    f"{RETRY_S / 60:.0f} minutes, then it tries again. Recording goes on")
        return {"error": "recognition failed"}


def _too_hot() -> float | None:
    try:
        temp = int(THERMAL.read_text().strip()) / 1000
    except (OSError, ValueError):
        return None
    return temp if temp >= HOT_C else None


def _problem(camera_id: str, event: dict, why: str) -> None:
    """Log why a camera is not looked at, once for each event."""
    if event["problem"] is None:
        log.warning(f"AI [{camera_id}]: {why}")
    event["problem"] = why


def _next() -> tuple[str, dict, dict, float, bytes] | None:
    """The camera whose turn it is and its newest keyframe: the one that waited longest."""
    for camera_id, event in sorted(_EVENTS.items(), key=lambda e: e[1]["looked"]):
        ms = anycam_motion._MOTION.get(camera_id) or {}
        if not (ms.get("recording") or ms.get("hold")):
            continue
        buf = ms.get("tsbuf")
        key = buf.keyframe() if buf is not None else None
        if key and key[0] > event["keyframe"]:
            return camera_id, event, ms, *key
    return None


def _drop_left() -> None:
    """Forget the events that did not become a recording."""
    now = time.monotonic()
    for camera_id, event in list(_EVENTS.items()):
        ms = anycam_motion._motion_state(camera_id)
        if ms["recording"] or ms.get("hold"):
            event["quiet"] = None
        elif event["quiet"] is None:
            event["quiet"] = now
        elif now - event["quiet"] > LEFT_S:
            del _EVENTS[camera_id]
            ms["labels"] = []


async def look_step() -> bool:
    """Look at one live picture. True when it did."""
    _drop_left()
    job = _next() if available() else None
    if job is None:
        return False
    camera_id, event, ms, taken, picture = job
    event["looked"], event["keyframe"] = time.monotonic(), taken
    if (hot := _too_hot()) is not None:
        _problem(camera_id, event, f"not looking, the processor is at {hot:.0f} °C")
        return False
    views = views_for(camera_id, ms)
    if not views:
        _problem(camera_id, event, "no zone is on")
        return False
    cells = watched_cells(camera_id, _in_zone_event(camera_id, ms))
    pic = {"time": time.time() - (time.monotonic() - taken), "views": views}
    began = time.monotonic()
    answer = await _ask(picture, views)
    took = time.monotonic() - began
    if "found" not in answer:
        _problem(camera_id, event, f"could not look at a picture: {answer.get('error')}")
        return True
    pic["found"] = [[*f[:6], views[f[6]], counts_here(f[2:6], cells)] for f in answer["found"]]
    event["pictures"].append(pic)
    event["slowest"] = max(event["slowest"], took)
    seen = ", ".join(f"{f[0]} {f[1]:.0%}{'' if f[7] else ' outside the area'}"
                     for f in pic["found"]) or "nothing"
    log.debug(f"AI [{camera_id}]: {seen} ({len(views)} view(s), {took:.1f} s, "
              f"picture {began - taken:.1f} s old)")
    if _EVENTS.get(camera_id) is event:       # it can have ended during the look
        _tell(camera_id, event, ms)
    return True


async def label_loop() -> None:
    """Look at the cameras with motion, one picture at a time, for as long as AnyCam runs."""
    global _WAKE
    _WAKE = asyncio.Event()
    if not CFG_LABELS:
        log.info("AI: off (Recognize Objects in the Configuration tab)")
    elif not MODEL.exists():
        log.warning(f"AI: {MODEL} is missing, so nothing is recognized")
    else:
        log.info(f"AI: on, YOLOv9 Small, {os.path.getsize(MODEL) / 1e6:.0f} MB")
    while True:
        _WAKE.clear()
        busy = False
        try:
            if await look_step():
                continue
            busy = any(ms.get("recording") or ms.get("hold") for ms in anycam_motion._MOTION.values())
            if not busy and _WORKER["proc"] is not None and time.monotonic() - _WORKER["used"] > IDLE_S:
                await _stop()
                log.info("AI: no motion, recognition stopped")
        except asyncio.CancelledError:
            await _stop()
            raise
        except Exception as ex:       # keep the loop alive: the next event needs it
            log.warning(f"AI: {type(ex).__name__}: {ex}")
        try:
            await asyncio.wait_for(_WAKE.wait(), timeout=POLL_S if busy else IDLE_S / 4)
        except asyncio.TimeoutError:
            pass
