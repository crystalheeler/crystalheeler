"""C48 (5.0.0): the AI in motion detection.

CrystalHeeler, 2026-12-28 and 29: the motion engine is the sensitive catch-all
that wakes the AI and tells it where; the AI follows the object while it is
there, alone decides whether that is worth a recording, names the file after it,
and sleeps again. The motion engine of that camera rests meanwhile.

    motion          anycam_motion's own engine at the camera's sensitivity, and
                    small_motion(): something much smaller that keeps moving on
    looks           while nothing is awake, one whole frame a second of every camera:
                    an object of a chosen kind that moved wakes the AI too
    wake            the AI looks first at a frame from just before the movement,
                    then at the newest ones, close up where the movement is
    anycam_tracker  follows each object from frame to frame
    moved           the picture changed where the object is; no distance, no size, no
                    second look (5.0.0-rc12). Then it is followed until it is gone
    judge           a followed object of a kind the user chose and where detection is
                    set is what a recording is made and named for
    sleep           the object is gone or has stood still for a minute, or there was nothing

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
import copy
import io
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

from aiohttp import web
from PIL import Image, ImageChops, ImageStat

import anycam_ai_alerts
import anycam_ai_setup as setup
import anycam_boxes
import anycam_ignore
import anycam_motion
import anycam_ptz
import anycam_upload
import anycam_zones
from anycam_host import read_store, write_store
from anycam_zones import RAW_FOLDER
from anycam_tracker import LOST_S, REMEMBER_S, Scene, Track, Tracker, _mid, iou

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
BUSY_S = 10.0             # not even NOTHING_LOOKS looks in this time: the AI is too busy to judge
STILL_S = 60.0            # stands still this long: the recording ends, and moving starts the next one
BEGIN_AGAIN_S = 5.0       # a recording that could not start is not tried at every frame
SHOW_MIN = 0.33           # the close-up's smallest side, as a share of the picture
# where the close-up goes: place and size of what moves are measured again for every look
NOW_GRID = (160, 96)      # this frame is compared with ...
NOW_BACK_S = 0.4          # ... the one about this long before
NOW_COARSE = 4            # changed cells are put together in blocks of this many each way
NOW_NEAR = 2              # blocks this close belong to one object (the front and the back of a car)
NOW_HALF = 0.8            # a part that only got brighter, or only darker, by this share is one end of something
NOW_MOST = 0.6            # more of the picture than this: a change of light, not an object
NOW_ROOM = 1.6            # the close-up is this many times as large as what moved
FIRST_ROOM = 2.2          # ... and the first look, when the size is least certain, this many
NOW_SECOND = 0.25         # a second moving thing at least this large gets every other look
IN_AREA_SHARE = 0.25      # this much of a box inside the detection area counts, or its feet
BOXES_LATE_S = 0.2        # the player: a live frame reaches the AI this long after the recording has it
                          # (three cameras of a Lorex DVR on a Pi 4: 0.5 to 0.75 s)
DRAWN_S = 2.0             # the player: the finds this long before it was known to move count as well
LEAD_S = 4.0              # an object belongs to a file that ended this long before it was sure

# the once-a-second looks (CrystalHeeler, 2026-12-30): the whole picture, and only movement wakes
ROUND_S = 1.0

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
FILE_GAP_S = 0.98         # one frame a second of the file is looked at; decoding needs them all
FILE_CELLS = (96, 54)
FILE_MIN = 0.25

_CAMS: dict[str, dict] = {}
_FILES: collections.deque = collections.deque()      # {"camera_id", "files", "at"}: one recording
_FILE_JOB: dict = {"now": None}
_LATE: collections.deque = collections.deque()       # (time, age of the frame looked at)
_LOAD: dict = {"allowed": 9, "full": 0, "easy": 0, "last": None, "over": False, "over_at": 0.0}
_WAKEUP: asyncio.Event | None = None


def _cam(camera_id: str) -> dict:
    if camera_id not in _CAMS:
        _CAMS[camera_id] = {"ring": collections.deque(maxlen=RING), "awake": None, "looked": 0.0, "number": 0,
                            "times": collections.deque(), "small": None, "muted": [], "round": None, "known": [],
                            "snap": None}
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
    groups = _changed_groups(old, thumb, SMALL_MIN)
    if groups is None:                       # a light went on, or the camera switched to infrared
        refs.clear()
        st["tracks"], st["rest"] = [], now + 2.0
        return None
    if now < st["rest"]:
        return None
    if groups and anycam_ptz.is_on(camera_id):            # 5.0.0-rc17: on-screen text is not movement
        rest = [(g, anycam_ptz.without_text(camera_id, set(g[3]))) for g in groups]
        groups = [g if len(left) == len(g[3]) else
                  (len(left), sum(i % w for i in left) / len(left), sum(i // w for i in left) / len(left), sorted(left))
                  for g, left in rest if len(left) >= SMALL_MIN]
    cells = watched_cells(camera_id) if groups else None
    gw, gh = anycam_zones.ZONE_GRID
    boost, levels = anycam_motion._motion_boost(camera_id), {}
    for z, inside in anycam_zones.masks(camera_id, anycam_zones.ZONE_GRID) if groups else ():
        if z["level"] > 0:
            levels.update({i: max(z["level"], levels.get(i, 0)) for i in inside})
    overall = anycam_motion._motion_area_now(camera_id)
    cam["muted"] = [m for m in cam["muted"] if now < m["until"] + SMALL_MUTE_S[1]]
    tracks = []
    for count, x, y, where in groups:
        cell = int((y + .5) / h * gh) * gw + int((x + .5) / w * gw)
        if cells is not None and cell not in cells:
            continue
        # 5.0.0-rc9: inside a zone its own sensitivity counts, elsewhere the camera's
        area = anycam_motion._motion_area_pct(levels[cell] + boost) if cell in levels else overall
        if count < round(area / 100 * SMALL_SHARE * w * h):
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
    """Nothing was there (a branch in the wind): small movement in this place rests, longer each time.

    The place stays as large as it was the first time (CrystalHeeler, 2026-12-30).
    """
    room = [box[0] - .03, box[1] - .05, box[2] + .03, box[3] + .05]
    before = next((m for m in cam["muted"] if iou(m["box"], room) > 0.2), None)
    if before:
        cam["muted"].remove(before)
        room = before["box"]
    rest = min(SMALL_MUTE_S[1], before["rest"] * 2) if before else SMALL_MUTE_S[0]
    cam["muted"].append({"box": room, "rest": rest, "until": now + rest})


# ── asleep and awake ─────────────────────────────────────────────────────────
def ai_live(camera_id: str) -> bool:
    """Does the AI watch this camera live? Then its detector also keeps frames for it."""
    return setup.on() or anycam_ptz.is_on(camera_id)      # 5.0.0-rc16: a turn shows in them too


def ai_ready() -> bool:
    """Is the AI on, and does it run?"""
    return setup.on() and any(s.running for s in _SCANNERS)


def ai_awake(camera_id: str) -> bool:
    return (_CAMS.get(camera_id) or {}).get("awake") is not None


def _remembered(cam: dict, now: float) -> list[Track]:
    """What moved here a moment ago: found again, it need not move again."""
    out = []
    for k in cam["known"]:
        if k.moved_at is not None and now - k.seen <= REMEMBER_S:
            k = copy.copy(k)                  # its boxes so far belong to the recording before
            k.votes, k.log = dict(k.votes), []
            out.append(k)
    return out


def _scene_before(cam: dict, t: float) -> Scene:
    """The pictures from before the first look: those of the once-a-second looks, and the oldest frame kept."""
    scene = Scene()
    if cam["round"] is not None:
        scene.pics = [p for p in cam["round"]["scene"].pics if p[0] < t]
    taken, frame, _number = cam["ring"][0]
    if taken < t and len(frame) == FRAME_BYTES and not any(p[0] >= taken for p in scene.pics):
        scene.add(taken, _grey(frame, FRAME))
    return scene


def ai_motion(camera_id: str, ms: dict, now: float, there: tuple | None = None, by: str = "motion") -> bool:
    """Something moved: wake the AI. False: it cannot, the motion engine decides.

    by: "motion" (the motion engine), "small movement" or "once-a-second look";
    the last two say where it is, as (box, places).
    """
    if not ai_ready():
        return False
    cam = _cam(camera_id)
    if cam["awake"] is not None:
        return True
    if not cam["ring"] or now - cam["ring"][-1][0] > FRAME_OLD_S:
        return False
    box, places = there or _moving(camera_id, ms)
    # the frame from just before: what crossed the picture quickly is still in it
    first = min(cam["ring"], key=lambda f: abs(now - BEFORE_S - f[0]))
    cam["awake"] = {"t": now, "wall": time.time(), "box": box, "places": places, "by": by,
                    "tracker": Tracker(setup.start_scores(), _remembered(cam, now)), "looks": 0, "sent": 0, "last": now, "seen": False, "queue": [],
                    "misses": 0, "done": 0, "first": first, "times": collections.deque(maxlen=8),
                    "zone": ms.get("judge_zone") if by == "motion" else None,
                    "scene": _scene_before(cam, first[0]), "drawn": {}}
    for other in _CAMS.values():
        other["round"] = None                 # the once-a-second looks stop everywhere, and begin afresh later
    if setup.SETTINGS["save_raw"]:
        if anycam_ptz.is_on(camera_id):         # 5.0.0-rc16: it may be a turn that shows a moment later
            cam["awake"]["raw_at"] = now + anycam_ptz.WAIT_S
        else:
            _record_raw(camera_id, ms, now, 0.0)
    if _WAKEUP is not None:
        _WAKEUP.set()
    return True


def _record_raw(camera_id: str, ms: dict, now: float, held: float) -> None:
    """Record it now; whether it is a recording or a raw detection is known when it ends."""
    ms["last_motion"] = now
    if ms["recording"]:
        _event_of(ms)
    else:
        _begin(camera_id, ms, held, pending=True)


def _turned(camera_id: str, cam: dict, now: float) -> bool:
    """5.0.0-rc16: does the camera turn right now? At a turn all that was seen before it is forgotten."""
    turns = anycam_ptz.turning(camera_id, now), anycam_ptz.turns(camera_id)
    if turns[1] != cam.get("turns", 0):
        cam["turns"] = turns[1]
        _sleep(camera_id, "the camera turns")
        cam["ring"].clear()
        cam["small"], cam["round"], cam["known"], cam["muted"] = None, None, [], []
    return turns[0]


def _sleep(camera_id: str, why: str) -> None:
    """Back to the motion engine."""
    cam = _cam(camera_id)
    a, cam["awake"] = cam["awake"], None
    if a is None:
        return
    now = time.monotonic()
    cam["known"] = a["tracker"].tracks
    if cam["small"] is not None:
        cam["small"]["refs"].clear()
        cam["small"]["tracks"] = []
    if why == "nothing" and a["by"] == "small movement" and a["box"]:
        _mute(cam, a["box"], now)
    anycam_motion._motion_reset_prev(camera_id)
    log.debug(f"AI [{camera_id}]: asleep, {why}, after {a['looks']} looks in {now - a['t']:.1f} s"
              f"{'' if a['by'] == 'motion' else ' (' + a['by'] + ')'}")


def _unjudged(camera_id: str, a: dict, why: str) -> None:
    """The AI could not say. It must not cost a recording: record, and look at the file later."""
    ms = anycam_motion._motion_state(camera_id)
    now = time.monotonic()
    if not a["seen"] and (a["by"] != "small movement" or ms["recording"]):
        ms["last_motion"] = now
        if not ms["recording"]:
            _begin(camera_id, ms, min(now - a["t"], 10.0), pending=False)
        _event_of(ms)["unjudged"].append((a["wall"], time.time()))
    _sleep(camera_id, why)


# ── the recording ────────────────────────────────────────────────────────────
def _event() -> dict:
    """What the AI knows about a recording: when it saw what, and when it could not say."""
    return {"seen": [], "told": [], "unjudged": [], "alerted": [], "drawn": []}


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
    return track.moved_at is not None and t - track.moved_at <= STILL_S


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


def _grey(frame: bytes, size: tuple) -> Image.Image:
    """The brightness of a yuv420p frame."""
    return Image.frombuffer("L", size, frame[:size[0] * size[1]], "raw", "L", 0, 1)


def _draw(ms: dict, a: dict, tracks: list[Track], here: list[Track], t: float) -> None:
    """Note this look's finds for the player: here = those that count."""
    for k in tracks:
        if k.shown == t:
            k.log.append([t, k.score, k.box, False])
        a["drawn"][k.id] = k
    for k in here:
        for find in reversed(k.log):
            if find[3] or t - find[0] > DRAWN_S:
                break
            find[3] = True
    begun = ms["recording"] or time.monotonic() - ms.get("ai_begun", float("-inf")) < BEGIN_AGAIN_S
    event = ms.get("ai_event") if begun else None
    if event is None:
        # nothing records yet: only the last seconds can still get into a file
        a["drawn"] = {n: k for n, k in a["drawn"].items() if t - k.seen <= 30.0}
    elif not any(d is a["drawn"] for d in event["drawn"]):
        event["drawn"].append(a["drawn"])


def judged(camera_id: str, a: dict, t: float, found: list, view: list, frame: bytes | None = None) -> None:
    """One look's finds: follow them, and start, continue or end by what they mean."""
    ms, now = anycam_motion._motion_state(camera_id), time.monotonic()
    a["looks"] += 1
    a["times"].append(now)
    tracker = a["tracker"]
    if len(a["times"]) > 2:
        tracker.pace((a["times"][-1] - a["times"][0]) / (len(a["times"]) - 1))
    finds = anycam_ignore.left(camera_id, _in_picture(found, view))
    a["misses"] += 1
    if frame is not None:
        a["scene"].add(t, _grey(frame, FRAME))
    tracks = tracker.update(t, finds, a["scene"] if frame is not None else None)
    cells, wanted = watched_cells(camera_id), setup.SETTINGS["objects"]
    here = [k for k in tracker.tracks if _active(k, t) and t - k.seen <= max(GONE_S, 3 * tracker.gap)
            and k.kind in wanted and counts_here(k.box, cells)]
    if here:
        a["last"] = now
    held = a.get("held")
    if anycam_ptz.is_on(camera_id) and not a["seen"]:
        # 5.0.0-rc16: what is recognized first waits a moment; a turn may show a little late
        if here and held is None:
            a["held"] = now, here, t
        if (held := a.get("held")) and now - held[0] >= anycam_ptz.WAIT_S:
            a["seen"] = True
            _recognized(camera_id, ms, a, here or held[1], now - (t if here else held[2]))
    elif here:
        a["seen"] = True
        _recognized(camera_id, ms, a, here, now - t)
    _draw(ms, a, tracks, here, t)
    if here:
        return
    if a["seen"]:
        if now - a["last"] >= GONE_S + tracker.gap:
            _sleep(camera_id, "the object is gone")
    elif a["looks"] >= NOTHING_LOOKS and now - a["t"] >= NOTHING_S:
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
    kinds = [k for k in event["told"] if k in setup.alert_kinds()]
    if len(kinds) > len(event["alerted"]):
        anycam_ai_alerts.alert(camera_id, kinds, silent=bool(event["alerted"]))
        event["alerted"] = kinds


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
        anycam_boxes.follow(path, new)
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
            anycam_boxes.follow(path, folder / path.name)
        else:
            path.unlink()
            anycam_boxes.remove(path)
        log.debug(f"AI [{camera_id}]: {path.name}: nothing of interest, "
                  f"{'moved to ' + RAW_FOLDER if setup.SETTINGS['save_raw'] else 'deleted'}")
    except OSError as ex:
        log.warning(f"AI [{camera_id}]: could not put {path.name} aside: {ex}")


def _finished(camera_id: str, files: list[Path], labels: list[str]) -> None:
    """Good recordings: upload them, and tell Home Assistant."""
    if files:
        anycam_upload.enqueue(camera_id, files)
        ha_event(camera_id, "recording_saved", {"files": files, "labels": sorted(labels)})


def _by_file(event: dict, spans: list[tuple]) -> list[list[str]]:
    """The labels of each file, given its (start, end)."""
    out = []
    for n, (start, end) in enumerate(spans):
        labels = {kind for t, kind in event["seen"] if start - 0.5 <= t <= end + LEAD_S}
        # what was seen after the last file's end still belongs to it
        if n == len(spans) - 1:
            labels |= {kind for t, kind in event["seen"] if t > end}
        out.append(sorted(labels))
    return out


def _save_boxes(camera_id: str, event: dict, parts: list[Path], start: float) -> None:
    """The box file of each part. start: when the first one begins."""
    wanted, cells = setup.SETTINGS["objects"], watched_cells(camera_id)
    wall = time.time() - time.monotonic() - BOXES_LATE_S
    tracks = [(k.kind, [[wall + t, *rest] for t, *rest in k.log]) for drawn in event["drawn"] for k in drawn.values()
              if any(find[3] for find in k.log) or (k.kind in wanted and counts_here(k.box, cells))]
    for path in parts:
        end = start + (anycam_boxes.video_seconds(path) or 0.0)
        anycam_boxes.write(path, anycam_boxes.objects_in(tracks, start, end))
        start = end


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
    if event["seen"] or not event["unjudged"]:
        _save_boxes(camera_id, event, parts, ms.get("rec_from") or time.time())
    ends = []
    for p in parts:
        try:
            ends.append(p.stat().st_mtime)
        except OSError:
            ends.append(time.time())
    # 5.0.0-rc9 (CrystalHeeler, 2026-12-30): one event stays together. Something of interest
    # in any of its files keeps them all, each named after what is seen in it.
    if event["seen"]:
        spans = list(zip([0.0, *ends[:-1]], ends))
        good = [_rename(path, labels) for path, labels in zip(parts, _by_file(event, spans))]
        names = sorted({kind for _t, kind in event["seen"]})
        log.info(f"AI [{camera_id}]: {', '.join(names)} → {', '.join(p.name for p in good)}")
        _finished(camera_id, good, names)
    elif event["unjudged"]:
        _file_later(camera_id, parts)
    else:
        for path in parts:
            _reject(camera_id, path)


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
    if anycam_ptz.is_on(camera_id):               # 5.0.0-rc16
        anycam_ptz.picture(camera_id, now, _grey(data, FRAME))
        if _turned(camera_id, cam, now):
            return
        a = cam["awake"]
        if a is not None and now >= a.get("raw_at", float("inf")):
            del a["raw_at"]
            _record_raw(camera_id, anycam_motion._motion_state(camera_id), now, now - a["t"])
        if not setup.on():
            return
    cam["number"] += 1
    cam["ring"].append((now, data, cam["number"]))
    if cam["awake"] is None:
        ms = anycam_motion._motion_state(camera_id)
        # not while a passing light sweeps the picture
        if setup.SETTINGS["small_motion"] and ai_ready() and not ms.get("lp"):
            small = small_motion(camera_id, now, data)
            if small:
                ai_motion(camera_id, ms, now, small, "small movement")
    if _WAKEUP is not None and (cam["awake"] is not None or _round_due(cam, now)):
        _WAKEUP.set()


def ai_snapshot(camera_id: str, jpeg: bytes) -> None:
    """A picture of a camera without a small stream, for the once-a-second looks."""
    cam, now = _cam(camera_id), time.monotonic()
    if cam["snap"] is not None and cam["snap"] == hash(jpeg):
        return                                # the camera sends a whole picture only every few seconds
    if anycam_ptz.is_on(camera_id) and _turned(camera_id, cam, now):       # 5.0.0-rc16
        return
    cam["snap"], cam["number"] = hash(jpeg), cam["number"] + 1
    cam["ring"].clear()
    cam["ring"].append((now, jpeg, cam["number"]))
    if _WAKEUP is not None and _round_due(cam, now):
        _WAKEUP.set()


def ai_stream_ended(camera_id: str) -> None:
    """The detector's stream stopped."""
    anycam_ptz.stream_ended(camera_id)
    cam = _CAMS.get(camera_id)
    if cam:
        if cam["awake"] is not None:
            _unjudged(camera_id, cam["awake"], "the stream stopped")
        cam["ring"].clear()
        cam["small"] = None


def _moving_now(camera_id: str, frame: tuple) -> list[list]:
    """The boxes of what is moving in this frame, the largest first: what differs from a moment before."""
    taken, data, _number = frame
    before = [f for f in _cam(camera_id)["ring"] if 0.2 <= taken - f[0] <= 1.0 and len(f[1]) == FRAME_BYTES]
    if not before or len(data) != FRAME_BYTES:
        return []
    old = min(before, key=lambda f: abs(taken - NOW_BACK_S - f[0]))[1]
    old, new = (_grey(d, FRAME).resize(NOW_GRID, Image.Resampling.BOX) for d in (old, data))
    change = ImageChops.subtract(new, old, 1, 128)
    usual = ImageStat.Stat(change).median[0]  # the whole picture got this much brighter or darker
    up, down = (change.point([255 * (sign * (v - usual) > SMALL_DELTA) for v in range(256)]) for sign in (1, -1))
    marks = ImageChops.add(up, down)
    w, h = NOW_GRID[0] // NOW_COARSE, NOW_GRID[1] // NOW_COARSE
    # a block counts when 3 of its 16 cells changed
    left = {i for i, v in enumerate(marks.reduce(NOW_COARSE).tobytes()) if v >= 45}
    if len(left) > NOW_MOST * w * h:
        return []
    ups, downs = up.reduce(NOW_COARSE).tobytes(), down.reduce(NOW_COARSE).tobytes()
    cells, (gw, gh) = watched_cells(camera_id), anycam_zones.ZONE_GRID
    near = range(-NOW_NEAR, NOW_NEAR + 1)
    parts = []
    while left:
        todo, group = [left.pop()], []
        while todo:
            i = todo.pop()
            group.append((i % w, i // w))
            for j in [(i // w + dy) * w + i % w + dx for dy in near for dx in near if 0 <= i % w + dx < w]:
                if j in left:
                    left.discard(j)
                    todo.append(j)
        watched = cells is None or any(int((y + .5) / h * gh) * gw + int((x + .5) / w * gw) in cells
                                       for x, y in group)
        brighter, darker = (sum(c[y * w + x] for x, y in group) for c in (ups, downs))
        xs, ys = [x for x, _y in group], [y for _x, y in group]
        x, y = min(xs) * NOW_COARSE, min(ys) * NOW_COARSE
        exact = marks.crop((x, y, (max(xs) + 1) * NOW_COARSE, (max(ys) + 1) * NOW_COARSE)).getbbox()
        parts.append((len(group), [(x + exact[0]) / NOW_GRID[0], (y + exact[1]) / NOW_GRID[1],
                                   (x + exact[2]) / NOW_GRID[0], (y + exact[3]) / NOW_GRID[1]],
                      max(brighter, darker) >= NOW_HALF * (brighter + darker), watched))
    parts.sort(key=lambda p: -p[0])
    # between its ends, a large vehicle with a plain side does not change: its front and its back
    # come out as two parts. Each only got brighter or only darker, while something seen whole did
    # both (where it is, and where it was). Two such ends at the same height are one thing; one of
    # them may cross from a light to a dark ground, then the heights have to agree better.
    def same(a: tuple, b: tuple) -> bool:
        both = min(a[1][3], b[1][3]) - max(a[1][1], b[1][1])
        high = sorted((a[1][3] - a[1][1], b[1][3] - b[1][1]))
        return (a[2] and b[2] and both >= .5 * high[0]) or ((a[2] or b[2]) and both >= .8 * high[1])
    out = []
    while parts:
        part = parts.pop(0)
        size, box, _end, watched = part
        other = next((p for p in parts if p[0] >= NOW_SECOND * size and same(part, p)), None)
        if other is not None:
            parts.remove(other)
            size, watched, b = size + other[0], watched or other[3], other[1]
            box = [min(box[0], b[0]), min(box[1], b[1]), max(box[2], b[2]), max(box[3], b[3])]
        if watched:
            out.append((size, box))
    out.sort(reverse=True)
    return [box for size, box in out[:2] if size >= NOW_SECOND * out[0][0]]


def _around(box: list, room: float) -> list:
    """A view around the box, as high as it is wide in shares, inside the picture."""
    side = max(SHOW_MIN, min(1.0, max(box[2] - box[0], box[3] - box[1]) * room))
    if side > 0.8:
        return WHOLE
    x = min(max(0.0, (box[0] + box[2] - side) / 2), 1 - side)
    y = min(max(0.0, (box[1] + box[3] - side) / 2), 1 - side)
    return [x, y, x + side, y + side]


def view_for(a: dict, t: float, moving: list) -> list:
    """Where the next look goes: close up on what is followed or moves now; every 4th sees everything."""
    if a["sent"] % 4 == 3:
        return WHOLE
    follow = [k.expected(t) for k in a["tracker"].tracks
              if k.moved_at is not None and t - k.shown <= LOST_S]
    if follow:
        return _around([min(b[0] for b in follow), min(b[1] for b in follow),
                        max(b[2] for b in follow), max(b[3] for b in follow)], 2.0)
    room = NOW_ROOM if a["sent"] else FIRST_ROOM
    if moving:
        a["box"] = moving[a["sent"] % len(moving)]
        return _around(a["box"], room)
    if a["box"]:                              # nothing moves right now: around the last place, wider each time
        return _around(a["box"], room * 1.35 ** min(a["misses"], 6))
    return WHOLE


def _next_live(now: float) -> tuple[str, dict, tuple] | None:
    """The triggered camera that waited longest for a look, and its frame: they share evenly."""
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
    view = view_for(a, taken, _moving_now(camera_id, frame))
    a["sent"] += 1
    job = {"taken": taken, "view": view, "found": None, "over": False, "frame": data}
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
            judged(camera_id, a, done["taken"], done["found"], done["view"], done["frame"])


# ── the once-a-second looks ──────────────────────────────────────────────────
def _round_due(cam: dict, now: float) -> bool:
    """Is it time to look at this camera, with a frame that was not looked at yet?"""
    r = cam["round"]
    if not cam["ring"] or now - cam["ring"][-1][0] > FRAME_OLD_S:
        return False
    return r is None or (not r["busy"] and now - r["at"] >= ROUND_S - 0.05 and cam["ring"][-1][2] > r["number"])


def _next_round(now: float) -> tuple[str, dict, tuple] | None:
    """The camera whose once-a-second look waited longest. None while anything is triggered anywhere."""
    if any(cam["awake"] is not None for cam in _CAMS.values()):
        return None
    if any(ms.get("recording") and not ms.get("detector_live") for ms in anycam_motion._MOTION.values()):
        # a camera without a small stream records: its motion counts too, though the AI sees it later
        for cam in _CAMS.values():
            cam["round"] = None
        return None
    due = [(cam["round"]["at"] if cam["round"] else 0.0, camera_id) for camera_id, cam in _CAMS.items()
           if anycam_motion._motion_armed(camera_id) and _round_due(cam, now)]
    if not due:
        return None
    camera_id = min(due)[1]
    cam = _CAMS[camera_id]
    if cam["round"] is None:
        cam["round"] = {"tracker": Tracker(setup.start_scores()), "at": 0.0, "busy": False, "number": 0, "seen": None,
                        "scene": Scene()}
    return camera_id, cam["round"], cam["ring"][-1]


def _whole_frame(jpeg: bytes) -> bytes:
    """A JPEG as a frame for the AI. Blocking."""
    with Image.open(io.BytesIO(jpeg)) as img:
        img.draft("YCbCr", FRAME)
        y, cb, cr = img.convert("YCbCr").resize(FRAME, Image.Resampling.BOX).split()
    half = (FRAME[0] // 2, FRAME[1] // 2)
    # a JPEG uses the full range, a video frame 16 to 235
    y = y.point([16 + round(v * 219 / 255) for v in range(256)])
    parts = [c.point([128 + round((v - 128) * 224 / 255) for v in range(256)]).resize(half, Image.Resampling.BOX)
             for c in (cb, cr)]
    return b"".join(p.tobytes() for p in (y, *parts))


async def _look_round(scanner: Scanner, camera_id: str, r: dict, frame: tuple) -> None:
    taken, data, number = frame
    r["busy"], r["at"], r["number"] = True, time.monotonic(), number
    try:
        if len(data) != FRAME_BYTES:
            data = await asyncio.to_thread(_whole_frame, data)
        found = await scanner.look(data, FRAME, WHOLE)
    except OSError as ex:                     # not a picture
        log.debug(f"AI [{camera_id}]: could not read a snapshot: {ex}")
        found = None
    finally:
        r["busy"] = False
    cam = _cam(camera_id)
    cam["times"].append(time.monotonic())
    if found is not None and cam["round"] is r:
        round_judged(camera_id, r, taken, found, data)


def round_judged(camera_id: str, r: dict, t: float, found: list, frame: bytes | None = None) -> None:
    """One once-a-second look's finds: an object that moved wakes the AI."""
    tracker, sure, wanted = r["tracker"], setup.start_scores(), setup.SETTINGS["objects"]
    if r["seen"] is not None:
        tracker.pace(max(ROUND_S, t - r["seen"]))
    r["seen"] = t
    if frame is not None:
        r["scene"].add(t, _grey(frame, FRAME))
    cells = watched_cells(camera_id)
    # only finds as sure as their kind needs: a fainter one starts nothing
    found = [f for f in found if f[1] >= sure[f[0]]]
    moved = [k for k in tracker.update(t, anycam_ignore.left(camera_id, _in_picture(found, WHOLE)), r["scene"])
             if k.moved_at == t and k.kind in wanted and counts_here(k.box, cells)]
    if not moved:
        return
    k, now, ms = max(moved, key=lambda k: k.score), time.monotonic(), anycam_motion._motion_state(camera_id)
    log.debug(f"AI [{camera_id}]: a {k.kind} ({k.score:.0%}) moved, seen in a once-a-second look")
    if ms.get("detector_live"):
        ai_motion(camera_id, ms, now, (k.box, [_mid(k.box)]), "once-a-second look")
        return
    # no small stream: record, and the AI looks through the file afterward
    ms["last_motion"] = now
    ms["judge_zone"] = _zone_of(camera_id, k.box)
    if not ms["recording"] and now - ms.get("ai_begun", float("-inf")) >= BEGIN_AGAIN_S:
        ms["ai_begun"] = now
        anycam_motion._motion_begin(camera_id)


async def scan_step(scanner: Scanner) -> bool:
    """One look: a camera where the AI is awake, else a once-a-second look, else a file that waits."""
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
    elif (job := _next_round(began)) is not None:
        await _look_round(scanner, *job)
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
    _FILES.append({"camera_id": camera_id, "files": [str(p) for p in parts], "at": time.time()})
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
    """Where two frames of a file differ, as a view; None: nowhere, or nearly everywhere."""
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


def recognized(pictures: list[list], cells: set[int] | None, wanted: list[str], sure: dict[str, float],
               scene: Scene | None = None, drawn: list | None = None) -> list[str]:
    """What moved in a file's frames, each a list of finds [kind, score, x1, y1, x2, y2].

    The same rule as live. scene has a picture for each entry of pictures; drawn is filled for the player.
    """
    tracker, tracks, out = Tracker(sure), {}, set()
    tracker.pace(FILE_GAP_S)
    for n, finds in enumerate(pictures):
        if scene is not None:
            scene.at = n
        for k in tracker.update(float(n), [f for f in finds if f[0] in wanted], scene):
            here = _active(k, n) and counts_here(k.box, cells)
            tracks[k.id] = k
            if k.shown == n:
                k.log.append([float(n), k.score, k.box, here])
            if here:
                out.add(k.kind)
    if drawn is not None:
        drawn += [(k.kind, k.log) for k in tracks.values()]
    return sorted(out)


async def _scan_file(camera_id: str, path: Path, job: FileLook) -> list[str]:
    """Look through one file, a frame for each second of it; what is in it. Saves its boxes."""
    w, h = FILE_FRAME
    count, last, scene = w * h * 3 // 2, None, Scene(keep=float("inf"))
    # 5.0.0-rc16: a camera that turns begins a new part after each turn: (its first second, pictures, scene)
    parts, second, before = [(0, [], scene)], 0, None
    proc = await asyncio.create_subprocess_exec(
        "nice", "-n", "19", "ffmpeg", "-nostdin", "-v", "error", "-threads", "2",
        "-i", str(path), "-an",
        "-vf", f"select='isnan(prev_selected_t)+gte(t-prev_selected_t,{FILE_GAP_S})',scale={w}:{h}:flags=area,format=yuv420p", "-fps_mode", "passthrough",
        "-f", "rawvideo", "pipe:1", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, limit=2 * count)
    try:
        while True:
            try:
                frame = await asyncio.wait_for(proc.stdout.readexactly(count), 120)
            except asyncio.IncompleteReadError:
                break
            grey = _grey(frame, FILE_FRAME)
            small = grey.resize(FILE_CELLS, Image.Resampling.BOX)
            second += 1
            if anycam_ptz.is_on(camera_id):
                turned, before = before is not None and anycam_ptz.jumped(before, grey), grey
                if turned:
                    last, scene = None, None
                    continue
                if scene is None:
                    scene = Scene(keep=float("inf"))
                    parts.append((second - 1, [], scene))
            pictures = parts[-1][1]
            scene.add(float(len(pictures)), grey)
            near = _file_moving(last, small) if last is not None else None
            last, finds = small, []
            for view in [WHOLE] + ([near] if near else []):
                x, y, right, low = view
                finds += [[f[0], f[1], x + f[2] * (right - x), y + f[3] * (low - y),
                           x + f[4] * (right - x), y + f[5] * (low - y)] for f in await job.ask(frame, view)]
            pictures.append(anycam_ignore.left(camera_id, finds))
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
    if not second:
        raise RuntimeError("no picture in it")
    names, drawn = set(), []
    for start, pictures, scene in parts:
        found = []
        names.update(await asyncio.to_thread(recognized, pictures, watched_cells(camera_id), setup.SETTINGS["objects"],
                                             setup.start_scores(), scene, found))
        drawn += [(kind, [[t + start, *rest] for t, *rest in finds]) for kind, finds in found]
    anycam_boxes.write(path, anycam_boxes.objects_in(drawn, 0.0, float(second)))
    return sorted(names)


async def file_step() -> bool:
    """Look through the recording that waited longest. True when there was one.

    Its files stay together: something of interest in one keeps them all. A file the
    AI cannot read or look at stays a normal recording: a failure never costs one.
    """
    if not _FILES:
        return False
    if setup.on() and not ai_ready() and any(s.problem is None for s in _SCANNERS):
        return False                      # it is still starting
    item = _FILES[0]
    camera_id, stopped = item["camera_id"], False
    try:
        found, problem, began = {}, None, time.monotonic()
        for path in map(Path, item["files"]):
            if not path.exists():
                continue                  # deleted or moved meanwhile
            found[path] = []
            if ai_ready():
                _FILE_JOB["now"] = FileLook()
                try:
                    found[path] = await _scan_file(camera_id, path, _FILE_JOB["now"])
                except (OSError, RuntimeError, asyncio.TimeoutError) as ex:
                    problem = f"{type(ex).__name__} {ex}"
            else:
                problem = "the AI is off or does not run"
            if problem:
                log.warning(f"File AI [{camera_id}]: {path.name} not looked at: {problem}. It is kept")
        here = [p for p in found if p.exists()]
        names = sorted({kind for labels in found.values() for kind in labels})
        if names or problem:
            if names:
                log.info(f"File AI [{camera_id}]: {', '.join(names)} in {', '.join(p.name for p in here)}, "
                         f"{time.monotonic() - began:.0f} s, after waiting {time.time() - item['at']:.0f} s")
            named = [_rename(p, found[p]) for p in here]
            _finished(camera_id, named, names)
            kinds = [k for k in names if k in setup.alert_kinds()]
            if kinds and here:
                anycam_ai_alerts.alert(camera_id, kinds, recorded=here[0].name)
        else:
            for path in here:
                _reject(camera_id, path)
        return True
    except asyncio.CancelledError:        # AnyCam stops: the files are looked at after the restart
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
        # 5.0.0-rc8 kept one "file" per entry
        _FILES.extend({**w, "files": w.get("files") or [w["file"]]} for w in waiting
                      if isinstance(w, dict) and w.get("camera_id") and (w.get("files") or w.get("file")))
    s = setup.SETTINGS
    if s["enabled"] and not setup.installed(s["model"]):
        # 5.0.0-rc9: a restored backup or a newer program lacks the files. The page says so and asks
        log.warning("AI: on, but its files are missing. Motion detection records by itself until they are "
                    "downloaded again: AnyCam's page has a button for that")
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
                             "mb": setup.download_mb(k)} for k, m in setup.MODELS.items() if setup.offered(k)],
            "own_missing": bool(s["enabled"]) and setup.own_missing(s["model"]),
            "missing": setup.missing(), "missing_mb": setup.download_mb(s["model"]) if s["enabled"] else 0,
            "download": dict(setup.DOWNLOAD), "cameras": cameras, "problem": problem,
            "overloaded": bool(s["enabled"] and _LOAD["over"]), "files_waiting": sum(len(w["files"]) for w in _FILES)}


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
        asked = data.get("download") is True or "enabled" in change or "model" in change
        if asked and want["enabled"] and setup.own_missing(want["model"]):
            name = setup.MODELS[want["model"]]["name"]
            return web.json_response({"error": f"the files of {name} are not in the add-on's ai-models folder"}, status=400)
        if asked and want["enabled"] and not setup.installed(want["model"]):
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
         "active": _active(k, now)} for k in (a["tracker"].tracks if a else []) if now - k.shown <= GONE_S]})


def add_ai_routes(app: web.Application) -> None:
    app.router.add_get("/api/ai", api_ai)
    app.router.add_post("/api/ai", api_ai)
    app.router.add_get("/api/cameras/{camera_id}/ai", api_ai_camera)
