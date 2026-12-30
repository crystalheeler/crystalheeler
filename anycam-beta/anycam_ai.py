"""C48 (5.0.0): the AI in motion detection.

CrystalHeeler, 2026-12-28 and 29: the motion engine is the sensitive catch-all
that wakes the AI and tells it where; the AI follows the object while it is
there, alone decides whether that is worth a recording, names the file after it,
and sleeps again. The motion engine of that camera rests meanwhile.

    motion          anycam_motion's own engine at the camera's sensitivity, and
                    small_motion(): something much smaller that keeps moving on
    wake            the AI looks first at a frame from just before the movement,
                    then at the newest ones, close up where the movement is
    anycam_tracker  follows each object from frame to frame
    judge           a followed object that moves, of a kind the user chose and where
                    detection is set, is what a recording is made and named for
    sleep           the object is gone, or there was nothing

A recording with nothing of interest is a "raw detection": it goes to the camera's
"Raw detections" folder, or is not made when that setting is off.

A camera without a small stream (4K only) cannot be watched live on a Pi 4. The
motion engine records it as before and the AI looks through the file afterward
(File AI). The same happens to a recording the AI was too busy to judge live.

Recording and live view come first: the AI runs at the lowest priority, with fewer
processes when the processor is full, and it rests when it is hot. If it fails, the
motion engine decides by itself, as without AI.

This file imports anycam_motion and anycam_upload, so they must not import it
back: anycam_motion takes the ai_ functions it calls through NEEDS.
"""
import asyncio
import collections
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

from aiohttp import web
from PIL import Image, ImageChops, ImageStat

import anycam_ai_setup as setup
import anycam_motion
import anycam_upload
import anycam_zones
from anycam_host import read_store, write_store
from anycam_zones import RAW_FOLDER
from anycam_tracker import KEEP_SCORE, NEW_SCORE, SURE, Track, Tracker, iou

log = logging.getLogger("anycam")

# Taken from camera_discovery.py at start-up (anycam_host.bind).
NEEDS = ('CAMERAS', 'DATA_DIR', 'ha_event')

WORKER = Path(__file__).with_name("anycam_ai_worker.py")
FRAME = (960, 480)        # the live frames kept for the AI
FRAME_BYTES = FRAME[0] * FRAME[1] * 3 // 2
FRAME_GAP_S = 0.095       # at most about 10 frames a second are kept
RING = 16                 # ... for this many frames, about 2 seconds
WHOLE = [0.0, 0.0, 1.0, 1.0]

IN_FLIGHT = 2             # frames of one camera being looked at, at most
FRAME_OLD_S = 3.0         # an older frame is not looked at: the stream stalled
BEFORE_S = 1.0            # the first look: the frame this long before the movement was noticed
NOTHING_S = 4.0           # nothing found for this long, in at least ...
NOTHING_LOOKS = 3         # ... so many looks: nothing is there
GONE_S = 1.5              # an object not seen for this long is gone
UNSURE_S = 20.0           # something, but never sure what: the AI gives up
BUSY_S = 10.0             # not even NOTHING_LOOKS looks in this time: the AI is too busy to judge
STILL_S = {"person": 60.0, "animal": 60.0}   # stopped this long: over ...
LABEL_SCORE = 0.48        # an object is named only when the model was this sure of it once
STILL_THING_S = 10.0      # ... and a vehicle or thing
POINTED_S = 2.5           # a find this soon, where the movement is, is what moved
BEGIN_AGAIN_S = 5.0       # a recording that could not start is not tried at every frame
SHOW_MIN = 0.33           # the close-up's smallest side, as a share of the picture
IN_AREA_SHARE = 0.25      # this much of a box inside the detection area counts, or its feet
LEAD_S = 4.0              # an object belongs to a file that ended this long before it was sure

START_TIMEOUT_S = 180.0
LOOK_TIMEOUT_S = 60.0
RETRY_S = 60.0            # after a process failed
WARM_C, HOT_C = 74.0, 79.0      # rests as long as it looks; waits. A Pi 4 slows down at 80
CPU_FULL, CPU_EASY = 0.94, 0.80  # above: one process fewer; below: one more
CPU_FOR_S = 4             # ... for this many seconds
LATE_S = 2.5              # overloaded: half of the looks are at frames older than this ...
LATE_LOOKS = 12           # ... of at least so many ...
LATE_WINDOW_S = 60.0      # ... in this time
RATE_S = 10.0
THERMAL = Path("/sys/class/thermal/thermal_zone0/temp")

# small_motion: a finer look for something small that keeps moving (a person far away
# changes 0.2% of the picture; an insect at the lens 1.5%, but only for a moment)
SMALL = (160, 90)
SMALL_GAP_S = 0.24        # about 4 comparisons a second ...
SMALL_REF_S = 1.0         # ... with the frame this long before
SMALL_DELTA = 14          # of 255
SMALL_SHARE = 1 / 30      # of what the sensitivity needs from the whole picture ...
SMALL_MIN = 5             # ... and at least so many cells
SMALL_STEPS = 4           # seen in this many comparisons in a row
SMALL_STEP = 8            # ... each at most this many cells from the last
SMALL_MUTE_S = (20.0, 600.0)     # a place where the AI found nothing: first and longest rest

FILE_FRAME = (1920, 1080)
FILE_CELLS = (96, 54)
FILE_MIN = 0.25

_CAMS: dict[str, dict] = {}
_FILES: collections.deque = collections.deque()      # {"camera_id", "file", "at"}
_FILE_JOB: dict = {"now": None}
_LATE: collections.deque = collections.deque()       # (time, age of the frame looked at)
_LOAD: dict = {"allowed": 9, "full": 0, "easy": 0, "last": None, "over": False, "over_at": 0.0}
_WAKEUP: asyncio.Event | None = None


def _cam(camera_id: str) -> dict:
    if camera_id not in _CAMS:
        _CAMS[camera_id] = {"ring": collections.deque(maxlen=RING), "awake": None, "looked": 0.0, "number": 0,
                            "times": collections.deque(), "small": None, "muted": []}
    return _CAMS[camera_id]


# ── where to look, and what counts ───────────────────────────────────────────
def watched_cells(camera_id: str) -> set[int] | None:
    """The cells of ZONE_GRID where a find counts; None for the whole picture.

    The zones that are on, and outside the zones unless the camera detects in
    zones only.
    """
    if not anycam_zones.has_zones(camera_id):
        return None
    masks = anycam_zones.masks(camera_id, anycam_zones.ZONE_GRID)
    cells = {i for z, inside in masks if z["level"] > 0 for i in inside}
    if not anycam_zones.zones_only(camera_id):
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


def _zone_of(camera_id: str, box: list) -> str | None:
    """The zone an object is in, for the file name."""
    if not anycam_zones.has_zones(camera_id):
        return None
    zones = [(z, set(inside)) for z, inside in anycam_zones.masks(camera_id, anycam_zones.ZONE_GRID)
             if z["level"] > 0]
    gw, gh = anycam_zones.ZONE_GRID
    feet = min(gh - 1, int(box[3] * gh)) * gw + min(gw - 1, int((box[0] + box[2]) / 2 * gw))
    return next((z["name"] for z, inside in zones if feet in inside),
                next((z["name"] for z, inside in zones if counts_here(box, inside)), None))


def _moving(camera_id: str, ms: dict) -> tuple[list | None, list]:
    """(box, places) of what the motion engine just saw change, in shares of the picture."""
    flags = ms.get("moving")
    if not flags:
        return None, []
    gw, gh = anycam_motion._grid_of(len(flags))
    cells = watched_cells(camera_id) if (gw, gh) == anycam_zones.ZONE_GRID else None
    changed = [i for i, f in enumerate(flags) if f and (cells is None or i in cells)]
    # a single changed cell is noise: count those with a changed neighbour
    moving = [i for i in changed if any(0 <= i + d < len(flags) and flags[i + d] for d in (-1, 1, -gw, gw))] or changed
    if not moving:
        return None, []
    xs, ys = [i % gw for i in moving], [i // gw for i in moving]
    return ([min(xs) / gw, min(ys) / gh, (max(xs) + 1) / gw, (max(ys) + 1) / gh],
            [((x + .5) / gw, (y + .5) / gh) for x, y in zip(xs, ys)])


# ── something small that keeps moving ────────────────────────────────────────
def _changed_groups(old: Image.Image, new: Image.Image, least: int) -> list[tuple] | None:
    """Groups of changed cells as (count, x, y, [cells]); None when nearly everything changed (light)."""
    w, h = SMALL
    shift = 128 + round(ImageStat.Stat(old).mean[0] - ImageStat.Stat(new).mean[0])
    table = [int(abs(v - 128) > SMALL_DELTA) for v in range(256)]
    marks = ImageChops.subtract(new, old, 1, shift).point(table).tobytes()
    left = {i for i, m in enumerate(marks) if m}
    if len(left) > 0.25 * w * h:
        return None
    groups = []
    while left:
        todo, cells = [left.pop()], []
        while todo:
            i = todo.pop()
            cells.append(i)
            for d in (-w - 1, -w, -w + 1, -1, 1, w - 1, w, w + 1):
                if i + d in left and abs((i + d) % w - i % w) <= 1:
                    left.discard(i + d)
                    todo.append(i + d)
        if len(cells) >= least:
            groups.append((len(cells), sum(i % w for i in cells) / len(cells),
                           sum(i // w for i in cells) / len(cells), cells))
    return groups


def small_motion(camera_id: str, now: float, frame: bytes) -> tuple[list, list] | None:
    """(box, places) when something small has kept moving; None otherwise."""
    cam = _cam(camera_id)
    st = cam["small"]
    if st is None:
        st = cam["small"] = {"at": 0.0, "refs": collections.deque(), "tracks": [], "rest": 0.0}
    if now - st["at"] < SMALL_GAP_S:
        return None
    st["at"] = now
    thumb = Image.frombuffer("L", FRAME, frame[:FRAME[0] * FRAME[1]], "raw", "L", 0, 1).resize(
        SMALL, Image.Resampling.BOX)
    refs = st["refs"]
    while len(refs) > 1 and now - refs[1][0] >= SMALL_REF_S - 0.02:
        refs.popleft()
    old = refs[0][1] if refs and SMALL_REF_S - 0.02 <= now - refs[0][0] <= 2 * SMALL_REF_S else None
    refs.append((now, thumb))
    if old is None:
        return None
    w, h = SMALL
    need = anycam_motion._motion_area_now(camera_id) / 100 * SMALL_SHARE * w * h
    groups = _changed_groups(old, thumb, max(SMALL_MIN, round(need)))
    if groups is None:                       # a light went on, or the camera switched to infrared
        refs.clear()
        st["tracks"], st["rest"] = [], now + 2.0
        return None
    if now < st["rest"]:
        return None
    cells = watched_cells(camera_id)
    gw, gh = anycam_zones.ZONE_GRID
    cam["muted"] = [m for m in cam["muted"] if now < m["until"] + SMALL_MUTE_S[1]]
    tracks = []
    for count, x, y, where in groups:
        if cells is not None and int((y + .5) / h * gh) * gw + int((x + .5) / w * gw) not in cells:
            continue
        if any(now < m["until"] and _inside_box(x / w, y / h, m["box"]) for m in cam["muted"]):
            continue
        near = [t for t in st["tracks"] if max(abs(t["x"] - x), abs(t["y"] - y)) <= SMALL_STEP * (t["missed"] + 1)
                and 1 / 3 < count / t["count"] < 3]
        best = min(near, key=lambda t: max(abs(t["x"] - x), abs(t["y"] - y)), default=None)
        tracks.append({"x": x, "y": y, "count": count, "steps": best["steps"] + 1 if best else 1, "missed": 0,
                       "where": where})
    kept = [{**t, "missed": 1} for t in st["tracks"] if not t["missed"]
            and not any(max(abs(t["x"] - n["x"]), abs(t["y"] - n["y"])) <= SMALL_STEP for n in tracks)]
    st["tracks"] = tracks + kept
    going = max((t for t in tracks if t["steps"] >= SMALL_STEPS), key=lambda t: t["count"], default=None)
    if going is None:
        return None
    xs, ys = [i % w for i in going["where"]], [i // w for i in going["where"]]
    st["tracks"] = []
    return ([min(xs) / w, min(ys) / h, (max(xs) + 1) / w, (max(ys) + 1) / h],
            [((x + .5) / w, (y + .5) / h) for x, y in zip(xs, ys)])


def _inside_box(x: float, y: float, b: list) -> bool:
    return b[0] <= x <= b[2] and b[1] <= y <= b[3]


def _mute(cam: dict, box: list, now: float) -> None:
    """Nothing was there (a branch in the wind): small movement in this place rests, longer each time."""
    room = [box[0] - .03, box[1] - .05, box[2] + .03, box[3] + .05]
    before = next((m for m in cam["muted"] if iou(m["box"], room) > 0.2), None)
    if before:
        cam["muted"].remove(before)
        room = [min(room[0], before["box"][0]), min(room[1], before["box"][1]),
                max(room[2], before["box"][2]), max(room[3], before["box"][3])]
    rest = min(SMALL_MUTE_S[1], before["rest"] * 2) if before else SMALL_MUTE_S[0]
    cam["muted"].append({"box": room, "rest": rest, "until": now + rest})


# ── asleep and awake ─────────────────────────────────────────────────────────
def ai_live(camera_id: str) -> bool:
    """Does the AI watch this camera live? Then its detector also keeps frames for it."""
    return setup.on()


def ai_ready() -> bool:
    """Is the AI on, and does it run?"""
    return setup.on() and any(s.running for s in _SCANNERS)


def ai_awake(camera_id: str) -> bool:
    return (_CAMS.get(camera_id) or {}).get("awake") is not None


def ai_motion(camera_id: str, ms: dict, now: float, small: tuple | None = None) -> bool:
    """The motion engine saw something: wake the AI. False: it cannot, the motion engine decides."""
    if not ai_ready():
        return False
    cam = _cam(camera_id)
    if cam["awake"] is not None:
        return True
    if not cam["ring"] or now - cam["ring"][-1][0] > FRAME_OLD_S:
        return False
    box, places = small or _moving(camera_id, ms)
    # the frame from just before: what crossed the picture quickly is still in it
    first = min(cam["ring"], key=lambda f: abs(now - BEFORE_S - f[0]))
    cam["awake"] = {"t": now, "wall": time.time(), "box": box, "places": places, "small": small is not None,
                    "tracker": Tracker(), "looks": 0, "sent": 0, "last": now, "seen": False, "queue": [],
                    "misses": 0, "done": 0, "first": first, "times": collections.deque(maxlen=8),
                    "zone": ms.get("judge_zone") if small is None else None, "parked": []}
    if small is None and setup.SETTINGS["save_raw"]:
        # record it now; whether it is a recording or a raw detection is known when it ends
        ms["last_motion"] = now
        if ms["recording"]:
            _event_of(ms)
        else:
            _begin(camera_id, ms, 0.0, pending=True)
    if _WAKEUP is not None:
        _WAKEUP.set()
    return True


def _sleep(camera_id: str, why: str) -> None:
    """Back to the motion engine."""
    cam = _cam(camera_id)
    a, cam["awake"] = cam["awake"], None
    if a is None:
        return
    now = time.monotonic()
    if cam["small"] is not None:
        cam["small"]["refs"].clear()
        cam["small"]["tracks"] = []
    if why == "nothing" and a["small"] and a["box"]:
        _mute(cam, a["box"], now)
    anycam_motion._motion_reset_prev(camera_id)
    log.debug(f"AI [{camera_id}]: asleep, {why}, after {a['looks']} looks in {now - a['t']:.1f} s"
              f"{' (small movement)' if a['small'] else ''}")


def _unjudged(camera_id: str, a: dict, why: str) -> None:
    """The AI could not say. It must not cost a recording: record, and look at the file later."""
    ms = anycam_motion._motion_state(camera_id)
    now = time.monotonic()
    if not a["small"] and not a["seen"]:
        ms["last_motion"] = now
        if not ms["recording"]:
            _begin(camera_id, ms, min(now - a["t"], 10.0), pending=False)
        _event_of(ms)["unjudged"].append((a["wall"], time.time()))
    _sleep(camera_id, why)


# ── the recording ────────────────────────────────────────────────────────────
def _event() -> dict:
    """What the AI knows about a recording: when it saw what, and when it could not say."""
    return {"seen": [], "told": [], "unjudged": []}


def _event_of(ms: dict) -> dict:
    """The running recording's event. One the motion engine began was not judged until now."""
    if not ms.get("ai_event"):
        ms["ai_event"] = _event()
        ms["ai_event"]["unjudged"].append((0.0, time.time()))
    return ms["ai_event"]


def _begin(camera_id: str, ms: dict, held: float, pending: bool) -> bool:
    """Start a recording. pending: nothing is recognized yet, so Home Assistant is not told."""
    now = time.monotonic()
    if now - ms.get("ai_begun", float("-inf")) < BEGIN_AGAIN_S:
        return False                          # it could not start (a full disk)
    ms["ai_begun"], ms["ai_event"], ms["ai_pending"] = now, _event(), pending
    ms["labels"], ms["held_s"] = [], max(0.0, held)
    anycam_motion._motion_begin(camera_id, by_ai=True)
    return True


def _active(track: Track, t: float) -> bool:
    """An object that moved, or stopped only a while ago. What never moved is part of the scene."""
    return track.counts and track.moved_at is not None and t - track.moved_at <= STILL_S.get(track.kind, STILL_THING_S)


def _pointed(a: dict, box: list) -> bool:
    """Is this where the movement was?"""
    inside = sum(_inside_box(x, y, [box[0] - .02, box[1] - .02, box[2] + .02, box[3] + .02]) for x, y in a["places"])
    return inside >= max(1, 0.25 * len(a["places"]))


def _in_picture(found: list, view: list) -> list[list]:
    """The finds of a view, in shares of the whole picture.

    One the close-up cuts off is left out: its box would seem to move with the view.
    """
    x, y, right, low = view
    out = []
    for kind, score, x1, y1, x2, y2 in found:
        cut = ((x1 < .015 and x > .01) or (y1 < .015 and y > .01)
               or (x2 > .985 and right < .99) or (y2 > .985 and low < .99))
        if cut and (x2 - x1) * (y2 - y1) <= 0.5:
            continue
        out.append([kind, score, x + x1 * (right - x), y + y1 * (low - y),
                    x + x2 * (right - x), y + y2 * (low - y)])
    return out


def _left(a: dict, finds: list, view: list, t: float) -> list[Track]:
    """Vehicles from the frame before the movement whose place is empty now: they drove."""
    gone = []
    for k in list(a["parked"]):
        if t <= k.first:
            continue
        seen_place = all(view[i] <= k.box[i] + .01 and view[i + 2] >= k.box[i + 2] - .01 for i in (0, 1))
        if not seen_place:
            continue
        a["parked"].remove(k)
        if not any(f[0] == "vehicle" and iou(f[2:6], k.box) > 0.3 for f in finds):
            k.need, k.moved_at = 1, k.first
            gone.append(k)
    return gone


def judged(camera_id: str, a: dict, t: float, found: list, view: list) -> None:
    """One look's finds: follow them, and start, continue or end by what they mean."""
    ms, now = anycam_motion._motion_state(camera_id), time.monotonic()
    a["looks"] += 1
    a["times"].append(now)
    tracker = a["tracker"]
    if len(a["times"]) > 2:
        tracker.pace((a["times"][-1] - a["times"][0]) / (len(a["times"]) - 1))
    finds = _in_picture(found, view)
    if t < a["t"] - 0.5 * BEFORE_S:           # from before the movement: only what is where it was
        finds = [f for f in finds if _pointed(a, f[2:6])]
    a["misses"] = 0 if any(f[1] >= NEW_SCORE for f in finds) else a["misses"] + 1
    tracks = tracker.update(t, finds)
    for k in tracks:
        if k.hits == 1 and t - a["t"] < POINTED_S and _pointed(a, k.box):
            k.pointed = True
            if k.score >= SURE and t < a["t"]:
                if k.kind == "vehicle":
                    a["parked"].append(k)     # a parked car looks the same: see _left
                else:
                    k.need = 1
        if k.pointed and k.moved_at is None and k.counts and (k.kind != "vehicle" or k.grew):
            k.moved_at = t
    left = _left(a, finds, view, t)
    cells, wanted = watched_cells(camera_id), setup.SETTINGS["objects"]
    here = [k for k in tracker.tracks if (_active(k, t) and t - k.seen <= max(GONE_S, 3 * tracker.gap) or k in left)
            and k.best >= LABEL_SCORE and k.kind in wanted and counts_here(k.box, cells)]
    if here:
        a["seen"], a["last"] = True, now
        _recognized(camera_id, ms, a, here, now - t)
        return
    unsure = any(not k.counts and t - k.seen < GONE_S for k in tracker.tracks)
    awake = now - a["t"]
    if a["seen"]:
        if now - a["last"] >= GONE_S + tracker.gap:
            _sleep(camera_id, "the object is gone")
    elif a["looks"] >= NOTHING_LOOKS and (awake >= UNSURE_S or (awake >= NOTHING_S and not unsure)):
        _sleep(camera_id, "nothing")


def _recognized(camera_id: str, ms: dict, a: dict, here: list[Track], age: float) -> None:
    """Objects that count are there: this is a recording, and they go into its name."""
    now = time.monotonic()
    ms["last_motion"] = now
    zones = sorted({z for z in (_zone_of(camera_id, k.box) for k in here) if z is not None})
    if not ms["recording"]:
        ms["judge_zone"] = a["zone"] or (zones[0] if zones else None)
        # just begun, it says "recording" only a moment later
        if not _begin(camera_id, ms, min(now - a["t"], 10.0), pending=False) and not ms.get("ai_event"):
            return
    elif zones:
        anycam_motion._motion_note_rec_zones(ms, zones)
    if ms.pop("ai_pending", False):
        ha_event(camera_id, "motion_started", {"zone": ms.get("rec_zone")})
    event = _event_of(ms)
    for kind in sorted({k.kind for k in here}):
        event["seen"].append((time.time() - age, kind))
        if kind not in event["told"]:
            event["told"].append(kind)
            ms["labels"] = sorted(event["told"])
            best = max(k.best for k in here if k.kind == kind)
            log.info(f"AI [{camera_id}]: {kind} ({best:.0%}), {now - a['t']:.1f} s after the movement, "
                     f"look {a['looks']}")
            ha_event(camera_id, "object_detected",
                     {"label": kind, "labels": ms["labels"], "zone": ms.get("judge_zone")})


# ── finished files ───────────────────────────────────────────────────────────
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


def _reject(camera_id: str, path: Path) -> None:
    """Nothing of interest: to the camera's raw folder, or away when that setting is off."""
    try:
        if setup.SETTINGS["save_raw"]:
            folder = path.parent / RAW_FOLDER
            folder.mkdir(exist_ok=True)
            if (folder / path.name).exists():
                raise FileExistsError(path.name)
            path.rename(folder / path.name)
        else:
            path.unlink()
        log.debug(f"AI [{camera_id}]: {path.name}: nothing of interest, "
                  f"{'moved to ' + RAW_FOLDER if setup.SETTINGS['save_raw'] else 'deleted'}")
    except OSError as ex:
        log.warning(f"AI [{camera_id}]: could not put {path.name} aside: {ex}")


def _finished(camera_id: str, files: list[Path], labels: list[str]) -> None:
    """Good recordings: upload them, and tell Home Assistant."""
    if files:
        anycam_upload.enqueue(camera_id, files)
        ha_event(camera_id, "recording_saved", {"files": files, "labels": sorted(labels)})


def _by_file(event: dict, spans: list[tuple], after: float) -> list[tuple[list, bool, bool]]:
    """For each file's (start, end): (its labels, does it belong to an event, was the AI unable to say)."""
    out = []
    for n, (start, end) in enumerate(spans):
        labels = sorted({kind for t, kind in event["seen"] if start - 0.5 <= t <= end + LEAD_S})
        # what was seen after the last file's end still belongs to it
        if n == len(spans) - 1:
            labels = sorted({*labels, *(kind for t, kind in event["seen"] if t > end)})
        keep = bool(labels) or any(t <= end and start <= t + after for t, _k in event["seen"])
        out.append((labels, keep, any(a <= end and start <= b + after for a, b in event["unjudged"])))
    return out


def ai_recording_saved(camera_id: str, parts: list[Path]) -> None:
    """A recording has ended: name its files, or put them aside (called by the recorder)."""
    ms = anycam_motion._motion_state(camera_id)
    event = ms.pop("ai_event", None)
    ms["labels"], ms["ai_pending"] = [], False
    if not parts:
        return
    if event is None:
        # the motion engine made it: no live AI on this camera (File AI), or no AI at all
        if setup.on():
            _file_later(camera_id, parts)
        else:
            _finished(camera_id, parts, [])
        return
    ends = []
    for p in parts:
        try:
            ends.append(p.stat().st_mtime)
        except OSError:
            ends.append(time.time())
    cfg = anycam_motion._motion_cfg(camera_id)
    spans = list(zip([0.0, *ends[:-1]], ends))
    good, later, names = [], [], set()
    for path, (labels, keep, unjudged) in zip(parts, _by_file(event, spans, cfg["cooldown"] + cfg["tail"] + 1.0)):
        if keep:
            good.append(_rename(path, labels))
            names.update(labels)
        elif unjudged:
            later.append(path)
        else:
            _reject(camera_id, path)
    if good:
        log.info(f"AI [{camera_id}]: {', '.join(sorted(names))} → {', '.join(p.name for p in good)}")
    _finished(camera_id, good, sorted(names))
    if later:
        _file_later(camera_id, later)


# ── the processes ────────────────────────────────────────────────────────────
class Scanner:
    """One recognition process; it looks at one picture at a time."""

    def __init__(self, number: int):
        self.number, self.proc, self.retry_at = number, None, 0.0
        self.problem: str | None = None
        self.model: str | None = None

    @property
    def running(self) -> bool:
        return self.model is not None and self.proc is not None and self.proc.returncode is None

    async def start(self, model: str) -> bool:
        """True when the process runs with this model, started now if it did not."""
        if self.running and self.model == model:
            return True
        if time.monotonic() < self.retry_at:
            return False
        await self.stop()
        m = setup.MODELS[model]
        try:
            began = time.monotonic()
            env = {**os.environ, "PYTHONPATH": str(setup.lib_dir())}
            self.proc = await asyncio.create_subprocess_exec(
                sys.executable, str(WORKER), m["kind"], str(setup.model_path(model)),
                *map(str, m["size"]), str(m["threads"]),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
            line = await asyncio.wait_for(self.proc.stdout.readline(), START_TIMEOUT_S)
            if not json.loads(line or b"{}").get("ready"):
                raise RuntimeError("the process did not start; see the lines above")
            self.problem, self.model = None, model
            log.info(f"AI: process {self.number} ready with {m['name']} in "
                     f"{time.monotonic() - began:.1f} s (pid {self.proc.pid})")
            return True
        except (OSError, ValueError, RuntimeError, asyncio.TimeoutError) as ex:
            await self.failed(f"{type(ex).__name__} {ex}")
            return False

    async def stop(self) -> None:
        proc, self.proc, self.model = self.proc, None, None
        if proc is not None:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            await proc.wait()

    async def failed(self, why: str) -> None:
        await self.stop()
        self.retry_at, self.problem = time.monotonic() + RETRY_S, why
        log.warning(f"AI: process {self.number}: {why}; next try in {RETRY_S:.0f} s")
        if not any(s.running for s in _SCANNERS):
            log.warning("AI: not running. Motion detection records by itself meanwhile")
            for camera_id, cam in list(_CAMS.items()):
                if cam["awake"] is not None:
                    _unjudged(camera_id, cam["awake"], "the AI failed")

    async def look(self, frame: bytes, size: tuple, view: list) -> list | None:
        """What is in this view of a frame; None when it could not look."""
        try:
            job = json.dumps({"w": size[0], "h": size[1], "view": view}).encode()
            self.proc.stdin.write(job + b"\n" + frame)
            await self.proc.stdin.drain()
            answer = json.loads(await asyncio.wait_for(self.proc.stdout.readline(), LOOK_TIMEOUT_S))
            if "found" in answer:
                return answer["found"]
            await self.failed(str(answer.get("error")))
        except (OSError, ValueError, AttributeError, asyncio.TimeoutError) as ex:
            await self.failed(f"{type(ex).__name__} {ex}")
        return None


_SCANNERS = [Scanner(n + 1) for n in range(3)]


def temperature() -> float | None:
    try:
        return int(THERMAL.read_text().strip()) / 1000
    except (OSError, ValueError):
        return None


# ── the load ─────────────────────────────────────────────────────────────────
def _cpu_times() -> tuple[int, int] | None:
    """(busy, all) ticks of every core since the start."""
    try:
        with open("/proc/stat", encoding="ascii") as fh:
            v = [int(x) for x in fh.readline().split()[1:9]]
    except (OSError, ValueError):
        return None
    return sum(v) - v[3] - v[4], sum(v)


def load_step(busy: float, most: int) -> None:
    """Once a second: fewer processes look while the processor is full, so the cameras keep their share."""
    if busy >= CPU_FULL:
        _LOAD["full"], _LOAD["easy"] = _LOAD["full"] + 1, 0
    elif busy <= CPU_EASY:
        _LOAD["easy"], _LOAD["full"] = _LOAD["easy"] + 1, 0
    else:
        _LOAD["full"] = _LOAD["easy"] = 0
    allowed = min(_LOAD["allowed"], most)
    if _LOAD["full"] >= CPU_FOR_S:
        allowed, _LOAD["full"] = max(1, allowed - 1), 0
    elif _LOAD["easy"] >= CPU_FOR_S:
        allowed, _LOAD["easy"] = min(most, allowed + 1), 0
    _LOAD["allowed"] = allowed


def overload_step(now: float) -> None:
    """Is the AI behind? Said once when it starts, and it ends after a minute without."""
    while _LATE and now - _LATE[0][0] > LATE_WINDOW_S:
        _LATE.popleft()
    late = len(_LATE) >= LATE_LOOKS and sum(age > LATE_S for _t, age in _LATE) * 2 >= len(_LATE)
    waiting = any(c["awake"] and now - c["awake"]["t"] > BUSY_S and c["awake"]["looks"] < NOTHING_LOOKS
                  for c in _CAMS.values())
    if late or waiting:
        if not _LOAD["over"]:
            log.warning("AI: this device is overloaded, the AI is seconds behind. Recording and live view go first")
        _LOAD["over"], _LOAD["over_at"] = True, now
    elif _LOAD["over"] and now - _LOAD["over_at"] > LATE_WINDOW_S:
        _LOAD["over"] = False
        log.info("AI: keeping up again")


async def _watch_load() -> None:
    while True:
        await asyncio.sleep(1.0)
        now, ticks, last = time.monotonic(), _cpu_times(), _LOAD["last"]
        _LOAD["last"] = ticks
        if ticks and last and ticks[1] > last[1]:
            load_step((ticks[0] - last[0]) / (ticks[1] - last[1]), setup.MODELS[setup.SETTINGS["model"]]["processes"])
        overload_step(now)
        for camera_id, cam in list(_CAMS.items()):
            a = cam["awake"]
            if a is None:
                continue
            if not setup.on() or not anycam_motion._motion_armed(camera_id):
                _sleep(camera_id, "switched off")
            elif now - a["t"] > BUSY_S and a["looks"] < NOTHING_LOOKS:
                _unjudged(camera_id, a, "too busy to look")
            elif now - (a["times"][-1] if a["times"] else a["t"]) > BUSY_S:
                _unjudged(camera_id, a, "no new frames")


# ── looking ──────────────────────────────────────────────────────────────────
def ai_frame(camera_id: str, data: bytes) -> None:
    """The detector's newest live frame (yuv420p, FRAME)."""
    cam, now = _cam(camera_id), time.monotonic()
    cam["number"] += 1
    cam["ring"].append((now, data, cam["number"]))
    if cam["awake"] is None:
        ms = anycam_motion._motion_state(camera_id)
        if ai_ready() and not ms.get("lp"):          # not while a passing light sweeps the picture
            small = small_motion(camera_id, now, data)
            if small:
                ai_motion(camera_id, ms, now, small)
    elif _WAKEUP is not None:
        _WAKEUP.set()


def ai_stream_ended(camera_id: str) -> None:
    """The detector's stream stopped."""
    cam = _CAMS.get(camera_id)
    if cam:
        if cam["awake"] is not None:
            _unjudged(camera_id, cam["awake"], "the stream stopped")
        cam["ring"].clear()
        cam["small"] = None


def _around(box: list, room: float) -> list:
    """A view around the box, as high as it is wide in shares, inside the picture."""
    side = max(SHOW_MIN, min(1.0, max(box[2] - box[0], box[3] - box[1]) * room))
    if side > 0.8:
        return WHOLE
    x = min(max(0.0, (box[0] + box[2] - side) / 2), 1 - side)
    y = min(max(0.0, (box[1] + box[3] - side) / 2), 1 - side)
    return [x, y, x + side, y + side]


def view_for(a: dict, t: float) -> list:
    """Where the next look goes: close up on what is followed or moved; every 4th sees everything."""
    if a["sent"] % 4 == 3:
        return WHOLE
    follow = [k.expected(t) for k in a["tracker"].tracks
              if k.score >= KEEP_SCORE and (k.moved_at is not None or k.pointed or not k.counts)]
    if follow:
        return _around([min(b[0] for b in follow), min(b[1] for b in follow),
                        max(b[2] for b in follow), max(b[3] for b in follow)], 2.0)
    if a["box"]:
        return _around(a["box"], 1.5 * 1.35 ** min(a["misses"], 6))
    return WHOLE


def _next_live(now: float) -> tuple[str, dict, tuple] | None:
    """The awake camera that waited longest for a look, and its frame."""
    ready = []
    for camera_id, cam in _CAMS.items():
        a = cam["awake"]
        if a is None or len(a["queue"]) >= IN_FLIGHT:
            continue
        frame = a["first"] or (cam["ring"][-1] if cam["ring"] else None)
        if frame and (a["first"] or (frame[2] > a["done"] and now - frame[0] < FRAME_OLD_S)):
            ready.append((cam["looked"], camera_id, a, frame))
    return min(ready, key=lambda r: r[:2])[1:] if ready else None


async def _look_live(scanner: Scanner, camera_id: str, a: dict, frame: tuple) -> None:
    cam = _cam(camera_id)
    taken, data, number = frame
    a["first"], a["done"], cam["looked"] = None, max(number, a["done"]), time.monotonic()
    view = view_for(a, taken)
    a["sent"] += 1
    job = {"taken": taken, "view": view, "found": None, "over": False}
    a["queue"].append(job)
    job["found"] = await scanner.look(data, FRAME, view)
    job["over"], now = True, time.monotonic()
    cam["times"].append(now)
    if taken >= a["t"]:
        _LATE.append((now, now - taken))
    # two processes can look at one camera: its frames are judged in order
    while a["queue"] and a["queue"][0]["over"]:
        done = a["queue"].pop(0)
        if cam["awake"] is a and done["found"] is not None:
            judged(camera_id, a, done["taken"], done["found"], done["view"])


async def scan_step(scanner: Scanner) -> bool:
    """One look: a live camera first, else a file that waits. True when it did something."""
    if not setup.on():
        if scanner.proc is not None:
            await scanner.stop()
        return False
    model = setup.SETTINGS["model"]
    if scanner.number > setup.MODELS[model]["processes"]:
        await scanner.stop()
        return False
    if not await scanner.start(model):
        return False
    if scanner.number > _LOAD["allowed"]:
        return False
    began = time.monotonic()
    job = _next_live(began)
    if job is not None:
        await _look_live(scanner, *job)
    elif scanner.number == 1 and _FILE_JOB["now"] is not None and _FILE_JOB["now"].want is not None:
        await _FILE_JOB["now"].look(scanner)
    else:
        return False
    temp = temperature()
    if temp is not None and temp >= WARM_C:
        await asyncio.sleep(max(time.monotonic() - began, 1.0 if temp >= HOT_C else 0.0))
    return True


async def _scan_loop(scanner: Scanner) -> None:
    while True:
        try:
            if await scan_step(scanner):
                continue
        except Exception as ex:       # keep the loop alive: every camera needs it
            log.warning(f"AI: {type(ex).__name__}: {ex}")
            await asyncio.sleep(1.0)
        _WAKEUP.clear()
        try:
            await asyncio.wait_for(_WAKEUP.wait(), 0.5)
        except asyncio.TimeoutError:
            pass


# ── File AI ──────────────────────────────────────────────────────────────────
def _files_file() -> Path:
    return DATA_DIR / "ai_files.json"


def _save_files() -> None:
    try:
        write_store(_files_file(), json.dumps(list(_FILES)))
    except OSError as ex:
        log.warning(f"AI: could not save {_files_file()}: {ex}")


def _file_later(camera_id: str, parts: list[Path]) -> None:
    """The AI looks through these finished files when no live camera needs it."""
    for p in parts:
        _FILES.append({"camera_id": camera_id, "file": str(p), "at": time.time()})
    _save_files()


class FileLook:
    """One picture of a file waits here until a process has time for it."""

    def __init__(self):
        self.want: tuple | None = None
        self.done = asyncio.Event()
        self.found: list | None = None

    async def ask(self, frame: bytes, view: list) -> list:
        self.done.clear()
        self.want = (frame, view)
        _WAKEUP.set()
        while not self.done.is_set():
            try:
                await asyncio.wait_for(self.done.wait(), 5)
            except asyncio.TimeoutError:
                if not ai_ready():
                    raise RuntimeError("the AI does not run") from None
        if self.found is None:
            raise RuntimeError("the AI could not look")
        return self.found

    async def look(self, scanner: Scanner) -> None:
        (frame, view), self.want = self.want, None
        self.found = await scanner.look(frame, FILE_FRAME, view)
        self.done.set()


def _file_moving(last: Image.Image, new: Image.Image) -> list | None:
    """Where two keyframes of a file differ, as a view; None: nowhere, or nearly everywhere."""
    shift = 128 + round(ImageStat.Stat(last).median[0] - ImageStat.Stat(new).median[0])
    marks = ImageChops.subtract(new, last, 1, shift).point([255 * (abs(v - 128) > 14) for v in range(256)])
    box = marks.getbbox()
    if box is None:
        return None
    w, h = FILE_CELLS
    b = [box[0] / w, box[1] / h, box[2] / w, box[3] / h]
    side = max(FILE_MIN, max(b[2] - b[0], b[3] - b[1]) * 1.5)
    if side >= 0.8:
        return None
    x, y = min(max(0.0, (b[0] + b[2] - side) / 2), 1 - side), min(max(0.0, (b[1] + b[3] - side) / 2), 1 - side)
    return [x, y, x + side, y + side]


def recognized(pictures: list[list], cells: set[int] | None, wanted: list[str]) -> list[str]:
    """What counts in a file's keyframes, each a list of finds [kind, score, x1, y1, x2, y2].

    An object counts when a find is sure, or in 2 keyframes. A vehicle or thing that is
    in the same place in most of the file is parked, or lies there.
    """
    out = set()
    good = [[f for f in pic if f[1] >= NEW_SCORE and f[0] in wanted and counts_here(f[2:6], cells)] for pic in pictures]
    for kind in wanted:
        hits = 0
        for n, finds in enumerate(good):
            best = 0.0
            for f in finds:
                if f[0] != kind:
                    continue
                others = [p for m, p in enumerate(pictures) if m != n]
                same = sum(any(o[0] == kind and iou(o[2:6], f[2:6]) > 0.5 for o in p) for p in others)
                if kind not in STILL_S and others and same >= 0.5 * len(others):
                    continue
                best = max(best, f[1])
            hits += (best >= NEW_SCORE) + (best >= SURE)
        if hits >= 2:
            out.add(kind)
    return sorted(out)


async def _scan_file(camera_id: str, path: Path, job: FileLook) -> list[str]:
    """Look through one file's keyframes; what is in it."""
    w, h = FILE_FRAME
    count, pictures, last = w * h * 3 // 2, [], None
    proc = await asyncio.create_subprocess_exec(
        "nice", "-n", "19", "ffmpeg", "-nostdin", "-v", "error", "-threads", "2", "-skip_frame", "nokey",
        "-i", str(path), "-an", "-vf", f"scale={w}:{h}:flags=area,format=yuv420p", "-fps_mode", "passthrough",
        "-f", "rawvideo", "pipe:1", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, limit=2 * count)
    try:
        while True:
            try:
                frame = await asyncio.wait_for(proc.stdout.readexactly(count), 120)
            except asyncio.IncompleteReadError:
                break
            small = Image.frombuffer("L", FILE_FRAME, frame[:w * h], "raw", "L", 0, 1).resize(
                FILE_CELLS, Image.Resampling.BOX)
            near = _file_moving(last, small) if last is not None else None
            last, finds = small, []
            for view in [WHOLE] + ([near] if near else []):
                x, y, right, low = view
                finds += [[f[0], f[1], x + f[2] * (right - x), y + f[3] * (low - y),
                           x + f[4] * (right - x), y + f[5] * (low - y)] for f in await job.ask(frame, view)]
            pictures.append(finds)
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
    if not pictures:
        raise RuntimeError("no picture in it")
    return recognized(pictures, watched_cells(camera_id), setup.SETTINGS["objects"])


async def file_step() -> bool:
    """Look through the file that waited longest. True when there was one.

    A file the AI cannot read or look at stays a normal recording: a failure never
    costs one.
    """
    if not _FILES:
        return False
    if setup.on() and not ai_ready() and any(s.problem is None for s in _SCANNERS):
        return False                      # it is still starting
    item = _FILES[0]
    camera_id, path, stopped = item["camera_id"], Path(item["file"]), False
    try:
        if not path.exists():
            return True                   # deleted or moved meanwhile
        labels, problem, began = [], None, time.monotonic()
        if ai_ready():
            _FILE_JOB["now"] = FileLook()
            try:
                labels = await _scan_file(camera_id, path, _FILE_JOB["now"])
            except (OSError, RuntimeError, asyncio.TimeoutError) as ex:
                problem = f"{type(ex).__name__} {ex}"
        else:
            problem = "the AI is off or does not run"
        if problem is None and not labels:
            _reject(camera_id, path)
        else:
            if problem:
                log.warning(f"File AI [{camera_id}]: {path.name} not looked at: {problem}. It is kept")
            else:
                log.info(f"File AI [{camera_id}]: {', '.join(labels)} in {path.name}, "
                         f"{time.monotonic() - began:.0f} s, after waiting {time.time() - item['at']:.0f} s")
            _finished(camera_id, [_rename(path, labels)], labels)
        return True
    except asyncio.CancelledError:        # AnyCam stops: the file is looked at after the restart
        stopped = True
        raise
    finally:
        _FILE_JOB["now"] = None
        if _FILES and _FILES[0] is item and not stopped:
            _FILES.popleft()
            _save_files()


async def _file_loop() -> None:
    while True:
        try:
            if await file_step():
                continue
        except Exception as ex:
            log.warning(f"File AI: {type(ex).__name__}: {ex}")
        await asyncio.sleep(2.0)


async def ai_loop() -> None:
    """The AI, for as long as AnyCam runs."""
    global _WAKEUP
    _WAKEUP = asyncio.Event()
    await asyncio.to_thread(setup.cleanup_old)
    waiting = read_store(_files_file())
    if isinstance(waiting, list):
        _FILES.extend(w for w in waiting if isinstance(w, dict) and w.get("file") and w.get("camera_id"))
    s = setup.SETTINGS
    if s["enabled"] and not setup.installed(s["model"]):
        # turned on, so its download was agreed to; a restored backup or a newer program lacks the files
        log.info("AI: on, but its files are not here; downloading them again")
        setup.start_install({"enabled": True, "model": s["model"]})
    else:
        log.info(f"AI: {'on, ' + setup.MODELS[s['model']]['name'] if s['enabled'] else 'off'}")
    try:
        await asyncio.gather(_watch_load(), _file_loop(), *(_scan_loop(x) for x in _SCANNERS))
    finally:
        for x in _SCANNERS:
            await x.stop()


# ── the page ─────────────────────────────────────────────────────────────────
def _rate(cam: dict, now: float) -> float:
    """Frames a second looked at, over the last RATE_S."""
    times = cam["times"]
    while times and now - times[0] > RATE_S:
        times.popleft()
    return round((len(times) - 1) / max(times[-1] - times[0], 0.1), 1) if len(times) > 1 else 0.0


def ai_state() -> dict:
    """The AI window: settings, models, the download and how it does."""
    now, s = time.monotonic(), setup.SETTINGS
    cameras = []
    for camera_id, ms in list(anycam_motion._MOTION.items()):
        if not ms["enabled"] or camera_id not in CAMERAS:
            continue
        cam = _CAMS.get(camera_id)
        live = anycam_motion._motion_detect_source(CAMERAS[camera_id]) is not None
        cameras.append({"id": camera_id, "mode": "live" if live else "file",
                        "awake": bool(cam and cam["awake"]), "fps": _rate(cam, now) if cam else 0.0})
    problem = None
    if setup.on() and not ai_ready():
        problem = next((x.problem for x in _SCANNERS if x.problem), "starting")
    return {**s, "models": [{"id": k, "name": m["name"], "note": m["note"], "installed": setup.installed(k),
                             "mb": setup.download_mb(k)} for k, m in setup.MODELS.items()],
            "download": dict(setup.DOWNLOAD), "cameras": cameras, "problem": problem,
            "overloaded": bool(s["enabled"] and _LOAD["over"]), "files_waiting": len(_FILES)}


async def api_ai(request: web.Request) -> web.Response:
    """GET /api/ai: the state. POST: change settings; {"download": true} agrees to a download."""
    if request.method == "POST":
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return web.json_response({"error": "Invalid request"}, status=400)
        change = setup.clean(data)
        want = {**setup.SETTINGS, **change}
        if want["enabled"] and not setup.installed(want["model"]):
            if data.get("download") is not True:
                return web.json_response({"error": "download needed", "need_download": True,
                                          "mb": setup.download_mb(want["model"])}, status=409)
            # the model and the switch change when it is here
            rest = {k: v for k, v in change.items() if k not in ("enabled", "model")}
            setup.start_install({"enabled": True, "model": want["model"]})
            change = rest
        await asyncio.to_thread(setup.save, change)
        if change:
            log.info(f"AI: settings changed: {change}")
    return web.json_response(ai_state())


async def api_ai_camera(request: web.Request) -> web.Response:
    """GET /api/cameras/{camera_id}/ai: the follow-boxes now."""
    cam, now = _CAMS.get(request.match_info["camera_id"]), time.monotonic()
    if not (setup.on() and setup.SETTINGS["boxes"] and cam):
        return web.json_response({"off": True})
    a = cam["awake"]
    return web.json_response({"fps": _rate(cam, now), "boxes": [
        {"id": k.id, "kind": k.kind, "score": round(k.score, 2), "box": [round(v, 4) for v in k.box],
         "active": _active(k, now)} for k in (a["tracker"].tracks if a else []) if k.counts and now - k.seen <= GONE_S]})


def add_ai_routes(app: web.Application) -> None:
    app.router.add_get("/api/ai", api_ai)
    app.router.add_post("/api/ai", api_ai)
    app.router.add_get("/api/cameras/{camera_id}/ai", api_ai_camera)
