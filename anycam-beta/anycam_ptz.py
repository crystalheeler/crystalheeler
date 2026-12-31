"""5.0.0-rc16: motion detection on a camera that turns (PTZ).

CrystalHeeler, 2026-12-30: when a camera turns, everything in its picture shifts, so
even parked cars look as if they moved. A camera with "This camera turns" switched on
in its settings is asked about three times a second whether it moves, and its picture
is watched as well. During a turn detection pauses; about a second after it, detection
starts afresh from the new view. A recording of something that counts goes on through
the turn. Zones and Ignore belong to a place in the picture, so they rest there.

How a turn shows, each enough by itself:
    position  the camera reports another direction or zoom than before
    status    the camera says that it moves. Some never take that back, so it stops
              counting when neither the position nor the picture agrees for a while
    picture   most of the picture shifted the same way, or half of it changed at once

The camera is asked over ONVIF, and a Hikvision that refuses that login over its own
protocol (ISAPI). A refused login is not tried again until the login or the switch
changes or AnyCam starts again: cameras lock out who keeps trying. A camera that
allows few connections (the Hipcam family) is not asked; its picture is watched.

5.0.0-rc17: such a camera writes the name of the view into its picture after a turn, and
a clock. Letters that come, go or change are not movement (without_text below).

Every turn is in the log: when it was noticed, by what, and when detection went on.

anycam_motion.py and anycam_ai.py import this file, so it must not import them.
"""
import asyncio
import base64
import collections
import datetime
import hashlib
import io
import logging
import os
import time
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web
from PIL import Image, ImageChops, ImageFilter, ImageStat

import anycam_zones
from anycam_probe import _onvif_envelope, _onvif_media_url

log = logging.getLogger("anycam")

# Taken from camera_discovery.py at start-up (anycam_host.bind).
NEEDS = ('CAMERAS', 'CURRENT_VERSION', '_MOTION', '_brand_throttle_seconds', '_motion_restart_detector', '_motion_save',
         '_throttle_wait_if_needed', 'decrypt_creds', 'save_cameras')

ASK_S = 1 / 3             # the camera is asked this often, one question at a time
ASK_TIMEOUT_S = 2.0
ASK_FAILS = 5             # so many unanswered in a row: ...
ASK_REST_S = (10.0, 60.0)     # ... wait before the next try, at first and at most
SETTLE_S = 1.0            # still for this long: the turn is over
WAIT_S = 0.5              # something recognized waits this long: a turn may show a little late
KEEP_S = 60.0             # a recording goes on through a turn for at most this long
DOUBT_S = 5.0             # "I am moving" without any other sign for this long is not believed any more
# a smaller change than this is the camera's own rounding: ONVIF goes from -1 to 1, ISAPI in tenths of a degree
POSITION_STEP = {"ONVIF": 0.001, "ISAPI": 1.5}

# the picture check, tried on imitated turns of real recordings (2026-12-30)
CELLS = (160, 90)
LOOK_S = 0.14             # at most about 7 pictures a second are compared: with the one before ...
BACK_S = 1.0              # ... and with the one this long before, for a slow turn
BACK_TURNING_S = 0.5      # ... during a turn a nearer one, or its end would show late
DELTA = 14                # of 255: a cell this much brighter or darker has changed
STILL_SHARE = 0.02        # less of the picture changed: it did not turn
CHANGED_SHARE = 0.5       # this much changed: a fast turn, or a sudden change of light
REACH = (60, 25)          # the largest shift looked for between two pictures, in cells
PARTS = (16, 10)          # the picture in parts: ...
PART_DIFF = 3             # ... those with something to see in them ...
PARTS_MIN = 8             # ... at least so many ...
PARTS_SHARE = 0.6         # ... and this share of them fits clearly better shifted ...
PARTS_BETTER = 0.8        # ... to under this much of the difference

# on-screen text (5.0.0-rc17), in the pixels of the live frames
FULL = (960, 480)
TEXT_KEEP_S = 1.6         # the frames kept: movement is judged against a picture about a second old
TEXT_CELL = 14            # of 255: a cell changed between two frames
TEXT_WHITE = 200          # letters are at least this bright
TEXT_JUMP = 60            # a pixel of a letter changes by more than this ...
TEXT_SHARE = 0.85         # ... and this share of what changed is letters and their edges
TEXT_HIGH = 48            # a line of text is at most this high
TEXT_STROKE = 14          # a stroke is at most this wide, ...
TEXT_GAP = 24             # ... the next one at most this far away, ...
TEXT_STROKES = 4          # ... at least so many stand side by side ...
TEXT_ROWS = 4             # ... in at least so many rows of pixels
TEXT_TIMES = 3            # what changes more often within those frames is no text
TEXT_SIDE = 48            # one figure of a clock changes: its neighbours are looked at as well

LEARN_AGAIN_S = 3600.0    # a camera that did not answer what it can report is asked again after this
SAYS = {"position": "its reported position changed", "status": "the camera says it is moving",
        "picture": "the picture shifted"}

TURNS: set[str] = set()                 # the cameras with the switch on
_STATE: dict[str, dict] = {}
_ASKING: dict[str, asyncio.Task] = {}
_LEARN_AT: dict[str, float] = {}


class Refused(Exception):
    """The camera refused the login, or cannot report its movement. Trying again would not help."""


def is_on(camera_id: str) -> bool:
    return camera_id in TURNS


def set_on(camera_id: str, turns: bool) -> None:
    """Switch it for one camera; its zones and Ignore rest while it is on."""
    (TURNS.add if turns else TURNS.discard)(camera_id)
    anycam_zones.set_resting(camera_id, turns)
    _STATE.pop(camera_id, None)
    task = _ASKING.pop(camera_id, None)
    if task is not None:
        task.cancel()


def _state(camera_id: str) -> dict:
    if camera_id not in _STATE:
        _STATE[camera_id] = {"turn": None, "count": 0, "pics": collections.deque(), "looked": 0.0,
                             "full": collections.deque(), "how": None, "problem": None, "position": None, "said": None, "doubt": False}
    return _STATE[camera_id]


# ── a turn ───────────────────────────────────────────────────────────────────
def _clock_text(ago: float = 0.0) -> str:
    return (datetime.datetime.now() - datetime.timedelta(seconds=ago)).strftime("%H:%M:%S.%f")[:-5]


def moves(camera_id: str, now: float, by: str) -> None:
    """A sign that the camera turns right now."""
    st = _state(camera_id)
    turning(camera_id, now)                    # the turn before may be over
    turn = st["turn"]
    if turn is None:
        st["turn"] = {"from": now, "last": now, "signs": {by: now}, "seen": {by: now}, "ends_by": by}
        st["count"] += 1
        log.info(f"PTZ [{camera_id}]: the camera turns, noticed at {_clock_text()}: {SAYS[by]}. Detection pauses")
        return
    turn["signs"].setdefault(by, now)
    turn["last"], turn["ends_by"], turn["seen"][by] = now, by, now


def turning(camera_id: str, now: float | None = None) -> bool:
    """Does the camera turn, or did it a moment ago? Then nothing is detected."""
    st = _STATE.get(camera_id)
    turn = st["turn"] if st else None
    if turn is None:
        return False
    now = time.monotonic() if now is None else now
    if now - turn["last"] < SETTLE_S:
        return True
    st["turn"] = None
    st["pics"].clear()                         # the next comparison is with the new view
    st["full"].clear()
    signs = ", ".join(f"{by} +{at - turn['from']:.1f} s" for by, at in turn["signs"].items())
    log.info(f"PTZ [{camera_id}]: still again, detection starts at {_clock_text()}. It turned for "
             f"{turn['last'] - turn['from']:.1f} s; signs: {signs}; last one: {turn['ends_by']}, "
             f"{now - turn['last']:.1f} s ago")
    return False


def turns(camera_id: str) -> int:
    """How many turns so far: another number means that what was seen before is another view."""
    st = _STATE.get(camera_id)
    return st["count"] if st else 0


def keeps_recording(camera_id: str, now: float) -> bool:
    """Is a recording to go on because the camera turns?"""
    return turning(camera_id, now) and now - _STATE[camera_id]["turn"]["from"] <= KEEP_S


# ── the picture ──────────────────────────────────────────────────────────────
def _prepared(grey: Image.Image) -> tuple:
    """A picture made small, with the brightness of each column and row, and its middle brightness."""
    box = Image.Resampling.BOX
    small = grey.resize(CELLS, box)
    return (small, small.resize((CELLS[0], 1), box).tobytes(), small.resize((1, CELLS[1]), box).tobytes(),
            ImageStat.Stat(small).median[0])


def _shift(a: bytes, b: bytes, most: int) -> int:
    """How far the second row of brightnesses is moved against the first."""
    n, step = len(a), 2 if len(a) > 100 else 1
    mid_a, mid_b = sum(a) / n, sum(b) / n

    def differs(d: int) -> float:
        cells = range(max(0, d), min(n, n + d), step)
        return sum(abs((a[i] - mid_a) - (b[i - d] - mid_b)) for i in cells) / len(cells)
    return min(range(-most, most + 1), key=differs)


def shifted(old: tuple, new: tuple) -> bool:
    """Did the whole picture shift, or half of it change at once?"""
    w, h = CELLS
    marks = ImageChops.subtract(new[0], old[0], 1, 128 + int(old[3] - new[3])).histogram()
    share = 1 - sum(marks[128 - DELTA:128 + DELTA + 1]) / (w * h)
    if share < STILL_SHARE:
        return False
    x, y = _shift(old[1], new[1], REACH[0]), _shift(old[2], new[2], REACH[1])
    if x or y:
        place = (max(0, x), max(0, y), min(w, w + x), min(h, h + y))
        before = old[0].crop(place)
        there = new[0].crop((place[0] - x, place[1] - y, place[2] - x, place[3] - y))
        cols, rows = before.width // PARTS[0], before.height // PARTS[1]

        def parts(other: Image.Image) -> bytes:
            return ImageChops.difference(before, other).crop((0, 0, cols * PARTS[0], rows * PARTS[1])).reduce(
                PARTS).tobytes()
        seen = [(p, q) for p, q in zip(parts(there), parts(new[0].crop(place))) if q >= PART_DIFF]
        if len(seen) >= PARTS_MIN and sum(p < PARTS_BETTER * q for p, q in seen) >= PARTS_SHARE * len(seen):
            return True
    return share >= CHANGED_SHARE


def picture(camera_id: str, now: float, grey: Image.Image) -> None:
    """A newer picture of the camera, in grey: does it show a turn?"""
    st = _state(camera_id)
    if grey.size == FULL:                      # 5.0.0-rc17: for without_text
        while st["full"] and now - st["full"][0][0] > TEXT_KEEP_S:
            st["full"].popleft()
        st["full"].append((now, grey, grey.resize(CELLS, Image.Resampling.BOX)))
    if now - st["looked"] < LOOK_S - 0.01:
        return
    st["looked"], pics = now, st["pics"]
    back = BACK_TURNING_S if turning(camera_id, now) else BACK_S
    pic = _prepared(grey)
    while len(pics) > 1 and now - pics[1][0] >= back:
        pics.popleft()
    # the one before, and the one about "back" ago; none from before a gap in the stream
    others = {id(p): p for p in (list(pics)[-1:] + list(pics)[:1]) if now - p[0] <= 2 * BACK_S}
    pics.append((now, pic))
    if any(shifted(p[1], pic) for p in others.values()):
        moves(camera_id, now, "picture")


def jumped(old: Image.Image, new: Image.Image) -> bool:
    """Did the camera turn between these two pictures of a file?"""
    return shifted(_prepared(old), _prepared(new))


def snapshot(camera_id: str, now: float, jpeg: bytes) -> None:
    """The same for a camera that gives still pictures, about one a second."""
    try:
        with Image.open(io.BytesIO(jpeg)) as img:
            img.draft("L", (CELLS[0] * 2, CELLS[1] * 2))
            grey = img.convert("L")
    except (OSError, ValueError, Image.DecompressionBombError):
        return
    picture(camera_id, now, grey)


def stream_ended(camera_id: str) -> None:
    st = _STATE.get(camera_id)
    if st:
        st["pics"].clear()
        st["full"].clear()


# ── on-screen text ───────────────────────────────────────────────────────────
def _changed(old: Image.Image, new: Image.Image) -> set[int]:
    """The cells that differ between two small pictures."""
    marks = ImageChops.difference(old, new).point([int(v > TEXT_CELL) for v in range(256)]).tobytes()
    return {i for i, m in enumerate(marks) if m}


def _lines(cells: set[int]) -> list[set[int]]:
    """Changed cells in groups; the letters of a line stay together."""
    w, left, out = CELLS[0], set(cells), []
    while left:
        todo, group = [left.pop()], set()
        while todo:
            i = todo.pop()
            group.add(i)
            for dy in (-1, 0, 1):
                for dx in range(-3, 4):
                    n = i + dy * w + dx
                    if n in left and 0 <= i % w + dx < w:
                        left.discard(n)
                        todo.append(n)
        out.append(group)
    return out


def _strokes(row: bytes) -> int:
    """The most bright strokes that stand close side by side in a row of pixels."""
    best = count = 0
    start, end = None, None                    # of the current stroke; the end of the one before
    for x, v in enumerate(row + b"\0"):
        if v:
            start = x if start is None else start
        elif start is not None:
            if x - start > TEXT_STROKE:
                count, end = 0, None
            else:
                count = count + 1 if end is not None and start - end <= TEXT_GAP else 1
                end, best = x, max(best, count)
            start = None
    return best


def _is_text(old: Image.Image, new: Image.Image, cells: set[int]) -> bool:
    """Did letters come, go or change in these cells, and nothing else?"""
    w, sx, sy = CELLS[0], FULL[0] / CELLS[0], FULL[1] / CELLS[1]
    xs, ys = [i % w for i in cells], [i // w for i in cells]
    x1, x2 = int(min(xs) * sx), int((max(xs) + 1) * sx)
    y1, y2 = int(min(ys) * sy), int((max(ys) + 1) * sy + .99)
    if y2 - y1 > TEXT_HIGH:
        return False
    place = (max(0, x1 - TEXT_SIDE), y1, min(FULL[0], x2 + TEXT_SIDE), min(FULL[1], y2))
    a, b = old.crop(place), new.crop(place)
    inner = (x1 - place[0], 0, x2 - place[0], a.height)
    white = [255 * (v >= TEXT_WHITE) for v in range(256)]
    white_a, white_b = a.point(white), b.point(white)
    jumped_here = ImageChops.difference(a, b).point([255 * (v > TEXT_JUMP) for v in range(256)]).crop(inner)
    many = jumped_here.histogram()[255]
    if not many:
        return False
    letters = ImageChops.difference(white_a, white_b).filter(ImageFilter.MaxFilter(5)).crop(inner)
    if ImageChops.darker(jumped_here, letters).histogram()[255] < TEXT_SHARE * many:
        return False
    for pic in (white_a, white_b):
        data, width = pic.tobytes(), pic.width
        if sum(_strokes(data[k:k + width]) >= TEXT_STROKES for k in range(0, len(data), width)) >= TEXT_ROWS:
            return True
    return False


def without_text(camera_id: str, cells: set[int]) -> set[int]:
    """5.0.0-rc17: of these cells that changed within about a second, those where more than on-screen text did.

    Letters change all at once and stand still before and after. A cell where anything else
    changed as well stays, so somebody behind or beside the text is found as before.
    """
    full = list((_STATE.get(camera_id) or {}).get("full") or ())
    text, other = collections.Counter(), set()
    for (_t, old, old_small), (_u, new, new_small) in zip(full, full[1:]):
        for group in _lines(_changed(old_small, new_small) & cells):
            if _is_text(old, new, group):
                text.update(group)
            else:
                other |= group
    return cells - ({i for i, n in text.items() if n <= TEXT_TIMES} - other)


def only_text(camera_id: str) -> bool:
    """5.0.0-rc17: is on-screen text all that changed within the last second?"""
    full = (_STATE.get(camera_id) or {}).get("full")
    if not full:
        return False
    now = full[-1][0]
    old = next((f for f in reversed(full) if now - f[0] >= 0.98), full[0])
    cells = _changed(old[2], full[-1][2])
    if not cells or len(cells) > 0.25 * CELLS[0] * CELLS[1]:
        return False
    left = without_text(camera_id, cells)
    return len(left) < len(cells) and not any(len(g) > 1 for g in _lines(left))


# ── what the camera says ─────────────────────────────────────────────────────
def said(camera_id: str, now: float, position: tuple | None, status: str | None, how: str) -> None:
    """One answer of the camera: where it points, and whether it says that it moves."""
    st = _state(camera_id)
    if position is not None:
        was = st["position"]
        if was is None or len(was) != len(position):
            st["position"] = position
        elif max(abs(a - b) for a, b in zip(was, position)) > POSITION_STEP[how]:
            st["position"] = position
            moves(camera_id, now, "position")
    if status != "MOVING":
        st["said"] = None
        return
    if st["doubt"]:
        return
    if st["said"] is None:
        st["said"] = now
    turn = st["turn"]
    others = [at for by, at in (turn["seen"] if turn else {}).items() if by != "status"]
    if now - max([st["said"], *others]) > DOUBT_S:
        st["doubt"] = True
        log.warning(f"PTZ [{camera_id}]: the camera says it is moving, but nothing else has shown that for "
                    f"{DOUBT_S:.0f} s. What it says about that no longer counts; its position and the picture do")
        return
    moves(camera_id, now, "status")


def _find(node: ET.Element | None, name: str) -> ET.Element | None:
    """The first element of that name, whatever its namespace."""
    return next((e for e in node.iter() if e.tag.rsplit("}", 1)[-1] == name), None) if node is not None else None


def _numbers(node: ET.Element | None, *names: str) -> list[float]:
    """The numbers in these attributes, or in the elements of these names."""
    out = []
    for name in names:
        raw = node.get(name) if node is not None and node.get(name) is not None else getattr(
            _find(node, name), "text", None)
        try:
            out.append(float(raw))
        except (TypeError, ValueError):
            pass
    return out


def read_onvif_status(xml: str) -> tuple[tuple | None, str | None]:
    """(position, IDLE / MOVING / None) of a GetStatus answer."""
    root = ET.fromstring(xml)
    place, move = _find(root, "Position"), _find(root, "MoveStatus")
    position = _numbers(_find(place, "PanTilt"), "x", "y") + _numbers(_find(place, "Zoom"), "x")
    states = {(e.text or "").strip().upper() for e in move.iter()} if move is not None else set()
    status = "MOVING" if "MOVING" in states else "IDLE" if "IDLE" in states else None
    return tuple(position) or None, status


def read_isapi_status(xml: str) -> tuple[tuple | None, str | None]:
    return tuple(_numbers(ET.fromstring(xml), "azimuth", "elevation", "absoluteZoom")) or None, None


def read_services(xml: str) -> dict:
    """What a GetServices answer says about turning: {"path", "move", "position"}, empty without it."""
    for service in ET.fromstring(xml).iter():
        if not service.tag.endswith("}Service"):
            continue
        if "/ptz/wsdl" not in (getattr(_find(service, "Namespace"), "text", None) or ""):
            continue
        can = [e for e in service.iter() if e.get("MoveStatus") is not None or e.get("StatusPosition") is not None]
        yes = {name for e in can for name in ("MoveStatus", "StatusPosition") if (e.get(name) or "").lower() in ("true", "1")}
        return {"path": urlsplit((getattr(_find(service, "XAddr"), "text", None) or "").strip()).path or "/onvif/PTZ",
                "move": "MoveStatus" in yes, "position": "StatusPosition" in yes}
    return {}


def _login(camera: dict) -> tuple[str, str]:
    if not camera.get("credentials"):
        return "", ""
    try:
        return decrypt_creds(camera["credentials"])
    except Exception:                          # noqa: BLE001 - a bad token is no login
        return "", ""


class Camera:
    """Asks one camera. Everything goes to the address AnyCam knows; of an address in an answer only the path counts."""

    def __init__(self, camera: dict, login: tuple[str, str]):
        media = urlsplit(_onvif_media_url(camera.get("ip", ""), camera.get("port") or 80, camera.get("xaddrs", "")))
        self.base, self.media = f"{media.scheme}://{media.netloc}", media.path
        self.ip, self.login = camera.get("ip", ""), login
        self.hikvision = "hikvision" in (camera.get("manufacturer") or "").lower()
        self.http = self._session()
        self.token: str | None = None          # the ONVIF profile that is asked about
        self.path = "/onvif/PTZ"
        self.signed = False                    # the login goes into the message: no HTTP challenge came
        self.ahead = 0.0                       # the camera's clock against this one, in seconds
        self.isapi: str | None = None

    def _session(self) -> aiohttp.ClientSession:
        """The password itself is never sent: only answers to the camera's challenge."""
        digest = (aiohttp.DigestAuthMiddleware(*self.login),) if self.login[0] else ()
        return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=ASK_TIMEOUT_S), middlewares=digest,
                                     headers={"User-Agent": f"AnyCam/{CURRENT_VERSION}"})

    async def close(self) -> None:
        await self.http.close()

    def _signature(self) -> str:
        """The login as ONVIF wants it inside a message, by the camera's own clock."""
        nonce = os.urandom(16)
        made = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=self.ahead)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        digest = base64.b64encode(hashlib.sha1(nonce + made.encode() + self.login[1].encode()).digest()).decode()
        wss = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-"
        user = self.login[0].replace("&", "&amp;").replace("<", "&lt;")
        return (f'<s:Header><Security xmlns="{wss}wssecurity-secext-1.0.xsd"><UsernameToken><Username>{user}</Username>'
                f'<Password Type="{wss}username-token-profile-1.0#PasswordDigest">{digest}</Password>'
                f'<Nonce EncodingType="{wss}soap-message-security-1.0#Base64Binary">{base64.b64encode(nonce).decode()}'
                f'</Nonce><Created xmlns="{wss}wssecurity-utility-1.0.xsd">{made}</Created></UsernameToken></Security></s:Header>')

    async def onvif(self, path: str, body: str) -> tuple[int, str]:
        """(HTTP status, answer) of one ONVIF question."""
        data = _onvif_envelope(body, self._signature() if self.signed else "").encode()
        async with self.http.post(self.base + path, data=data, allow_redirects=False, headers={
                "Content-Type": "application/soap+xml; charset=utf-8"}) as r:
            return r.status, (await r.content.read(300_000)).decode("utf-8", "replace")

    async def can(self) -> dict | None:
        """What it can report, asked without a login; None: no answer."""
        status, xml = await self.onvif("/onvif/device_service", '<GetServices xmlns="http://www.onvif.org/ver10/device/'
                                       'wsdl"><IncludeCapability>true</IncludeCapability></GetServices>')
        return read_services(xml) if status == 200 else None

    async def _connect_onvif(self) -> None:
        """Find the profile to ask about. Raises Refused."""
        can = await self.can()
        if can == {}:
            raise Refused("it has no ONVIF service for turning")
        self.path = (can or {}).get("path") or self.path
        ask = "<trt:GetProfiles/>"
        status, xml = await self.onvif(self.media, ask)
        if status != 200 and status != 401 and self.login[0]:
            # no HTTP challenge: sign the message, by the camera's clock. One that is minutes off refuses it otherwise
            code, answer = await self.onvif("/onvif/device_service", '<GetSystemDateAndTime xmlns="http://www.onvif.org/'
                                            'ver10/device/wsdl"/>')
            if code == 200:
                n = [int(v) for v in _numbers(_find(ET.fromstring(answer), "UTCDateTime"),
                                              "Year", "Month", "Day", "Hour", "Minute", "Second")]
                if len(n) == 6:
                    self.ahead = datetime.datetime(*n, tzinfo=datetime.timezone.utc).timestamp() - time.time()
            self.signed = True
            status, xml = await self.onvif(self.media, ask)
        if status != 200:
            raise Refused(f"ONVIF refused AnyCam's login (HTTP {status})")
        profiles = [e for e in ET.fromstring(xml).iter() if e.tag.endswith("}Profiles") and e.get("token")]
        best = next((p for p in profiles if _find(p, "PTZConfiguration") is not None), next(iter(profiles), None))
        if best is None:
            raise Refused("ONVIF names no profile")
        self.token = best.get("token").replace("&", "&amp;").replace("<", "&lt;")

    @staticmethod
    def _encrypted(url: str) -> str:
        return "https" + url[4:]

    async def _isapi(self) -> tuple:
        async with self.http.get(self.isapi, allow_redirects=False, ssl=False) as r:
            if r.status in (301, 302, 307, 308) and self.isapi.startswith("http:"):
                self.isapi = self._encrypted(self.isapi)     # the same address
                # 5.0.0-rc17: aiohttp gives the login only to the first address a session asked,
                # and http and https count as two. The old session got HTTP 401 without ever using it.
                await self.http.close()
                self.http = self._session()
                return await self._isapi()
            if r.status != 200:
                raise Refused(f"ISAPI refused it (HTTP {r.status})")
            found = read_isapi_status((await r.content.read(300_000)).decode("utf-8", "replace"))
        if found[0] is None:
            raise Refused("ISAPI does not say where it points")
        return found

    async def connect(self) -> str:
        """Find the way this camera answers: "ONVIF" or "ISAPI". Raises Refused when there is none."""
        try:
            await self._connect_onvif()
            position, status = await self.where()
            if position is None and status is None:
                raise Refused("its ONVIF answer says neither where it points nor whether it moves")
            return "ONVIF"
        except (Refused, ET.ParseError) as ex:
            if not self.hikvision or not self.login[0]:
                raise Refused(str(ex)) from None
            why = ex
        self.isapi = f"http://{self.ip}/ISAPI/PTZCtrl/channels/1/status"
        try:
            await self._isapi()
        except (Refused, ET.ParseError) as ex:
            raise Refused(f"{why}; {ex}") from None
        return "ISAPI"

    async def where(self) -> tuple[tuple | None, str | None]:
        """(position, status) now."""
        if self.isapi:
            return await self._isapi()
        status, xml = await self.onvif(self.path, '<GetStatus xmlns="http://www.onvif.org/ver20/ptz/wsdl"><ProfileToken>'
                                       f'{self.token}</ProfileToken></GetStatus>')
        if status != 200:
            raise Refused(f"ONVIF GetStatus: HTTP {status}")
        return read_onvif_status(xml)


async def _ask(camera_id: str) -> None:
    """Ask one camera for as long as its switch is on and detection is."""
    st, rest = _state(camera_id), ASK_REST_S[0]
    while True:
        camera = CAMERAS.get(camera_id) or {}
        asker, fails, how = Camera(camera, _login(camera)), 0, None
        try:
            how = await asker.connect()
            st.update(how=how, problem=None, position=None, said=None)
            log.info(f"PTZ [{camera_id}]: the camera answers over {how}; it is asked about {1 / ASK_S:.0f} times a "
                     f"second whether it moves")
            while fails < ASK_FAILS:
                began = time.monotonic()
                try:
                    position, status = await asker.where()
                    fails, rest = 0, ASK_REST_S[0]
                    said(camera_id, time.monotonic(), position, status, how)
                except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ET.ParseError):
                    fails += 1
                await asyncio.sleep(max(0.05, ASK_S - (time.monotonic() - began)))
            raise asyncio.TimeoutError
        except Refused as ex:
            st.update(how=None, problem=str(ex))
            log.warning(f"PTZ [{camera_id}]: the camera cannot be asked whether it moves: {ex}. Turns are seen in the "
                        f"picture only. AnyCam does not try that login again until it or the switch changes")
            return
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as ex:
            st.update(how=None, problem="it does not answer")
            log.warning(f"PTZ [{camera_id}]: no answer whether it moves ({type(ex).__name__}); turns are seen in the "
                        f"picture meanwhile, next try in {rest:.0f} s")
        finally:
            await asker.close()
        await asyncio.sleep(rest)
        rest = min(rest * 2, ASK_REST_S[1])


async def _learn(camera_id: str, camera: dict) -> None:
    """Remember what a camera that calls itself a PTZ can report. Asked once, without a login."""
    await _throttle_wait_if_needed(camera.get("ip", ""), _brand_throttle_seconds(camera), "PTZ: what it can report")
    asker = Camera(camera, ("", ""))
    try:
        can = await asker.can()
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ET.ParseError) as ex:
        log.debug(f"PTZ [{camera_id}]: did not say what it can report: {type(ex).__name__}")
        return
    finally:
        await asker.close()
    if can is None or CAMERAS.get(camera_id) is not camera:
        return
    camera["ptz"] = {"move": bool(can.get("move")), "position": bool(can.get("position"))}
    try:
        await asyncio.to_thread(save_cameras)
    except OSError as ex:
        log.warning(f"PTZ [{camera_id}]: could not save what it can report: {ex}")
    log.info(f"PTZ [{camera_id}]: the camera says it {'can' if any(camera['ptz'].values()) else 'cannot'} report when "
             f"it moves (movement: {camera['ptz']['move']}, position: {camera['ptz']['position']})")


def _announced(camera: dict) -> bool:
    """Does the camera call itself one that turns? The scan keeps what it announces."""
    return "/type/ptz" in (camera.get("onvif_scopes") or "").lower()


async def ptz_step() -> None:
    """Learn about cameras the scan found, and keep the ones with the switch on asked."""
    for camera_id, camera in list(CAMERAS.items()):
        now = time.monotonic()
        if ("ptz" not in camera and camera.get("ip") and (_announced(camera) or (is_on(camera_id) and camera.get("onvif")))
                and now - _LEARN_AT.get(camera_id, float("-inf")) >= LEARN_AGAIN_S):
            _LEARN_AT[camera_id] = now
            await _learn(camera_id, camera)
    for camera_id in sorted(TURNS | set(_ASKING)):
        camera, task = CAMERAS.get(camera_id), _ASKING.get(camera_id)
        want = bool(camera and is_on(camera_id) and (_MOTION.get(camera_id) or {}).get("enabled"))
        if task is not None and (not want or _state(camera_id).get("login") != camera.get("credentials")):
            task.cancel()                      # switched off, or the login changed
            del _ASKING[camera_id]
            task = None
        if not want or task is not None:
            continue
        if _brand_throttle_seconds(camera) > 0:
            _state(camera_id)["problem"] = "it allows too few connections"
            continue
        _state(camera_id)["login"] = camera.get("credentials")
        _ASKING[camera_id] = asyncio.create_task(_ask(camera_id))


async def ptz_loop() -> None:
    while True:
        await asyncio.sleep(2.0)
        try:
            await ptz_step()
        except Exception as ex:                # keep the loop alive: every such camera needs it
            log.warning(f"PTZ: {type(ex).__name__}: {ex}")


# ── the page ─────────────────────────────────────────────────────────────────
def _note(camera_id: str) -> str:
    """One line under the switch."""
    camera, st = CAMERAS.get(camera_id) or {}, _STATE.get(camera_id) or {}
    can = camera.get("ptz") or {}
    if not is_on(camera_id):
        if any(can.values()):
            return "This camera says it can report when it moves."
        if _announced(camera):
            return "This camera says it can turn. AnyCam would see a turn in the picture."
        return ""
    if turning(camera_id):
        return "The camera is turning. Detection is paused."
    if not (_MOTION.get(camera_id) or {}).get("enabled"):
        return "Works once detection is on for this camera."
    if st.get("how"):
        return "Watching what the camera reports, and the picture."
    if st.get("problem"):
        return f"Watching the picture only. The camera can't be asked: {st['problem']}."
    return "Watching the picture. Asking the camera whether it can report when it moves."


async def api_ptz(request: web.Request) -> web.Response:
    """GET /api/cameras/{camera_id}/ptz: the switch and how it does. POST {"on": bool}: switch it, at once."""
    camera_id = request.match_info["camera_id"]
    if camera_id not in CAMERAS:
        return web.json_response({"error": "Camera not found"}, status=404)
    if request.method == "POST":
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict) or not isinstance(data.get("on"), bool):
            return web.json_response({"error": "Invalid request"}, status=400)
        set_on(camera_id, data["on"])
        log.info(f"PTZ [{camera_id}]: \"This camera turns\" is {'on' if data['on'] else 'off'}")
        try:
            await asyncio.to_thread(_motion_save)
        except OSError as ex:
            log.warning(f"PTZ [{camera_id}]: could not save it: {ex}")
        await _motion_restart_detector(camera_id)      # its grid follows the zones, which rest or count again
    return web.json_response({"on": is_on(camera_id), "note": _note(camera_id), "turning": turning(camera_id),
                              "can": (CAMERAS[camera_id].get("ptz") or None)})


def add_ptz_routes(app: web.Application) -> None:
    app.router.add_get("/api/cameras/{camera_id}/ptz", api_ptz)
    app.router.add_post("/api/cameras/{camera_id}/ptz", api_ptz)
