"""5.0.0-rc16 (C53): the connection from the device you look at AnyCam on to each camera.

CrystalHeeler, 2026-12-30: the light shows the speed and stability of the full
connection, from the phone or computer to the camera, and nothing about video. A
browser cannot ping a camera, so it is measured in two parts, and the page adds them
(page_script.py, "the connection light"):

  device to AnyCam   every 2 s the page sends a number over a WebSocket of its own and
                     this file sends it straight back. That goes the whole way the page
                     itself takes, through Home Assistant and a VPN included, and never
                     waits behind pictures in the browser's queue.
  AnyCam to camera   a ping every 2 s: one ICMP socket for all cameras, no program;
                     cameras with the same address (a DVR's channels) share it. The
                     kernel notes when an answer came in, so a busy AnyCam does not make
                     a camera look slow. A camera that has never answered a ping gets a
                     timed connection to its stream port instead, every 30 s, inside its
                     brand's cooldown (small boards don't handle many connections well).
"""
import asyncio
import collections
import logging
import os
import re
import socket
import statistics
import struct
import time
import weakref

from aiohttp import WSCloseCode, WSMsgType, web

import anycam_motion

log = logging.getLogger("anycam")

# Taken from camera_discovery.py at start-up (anycam_host.bind).
NEEDS = ('CAMERAS',)

PING_S = 2.0             # between two pings
WINDOW_S = 10.0          # the pings of this long count
SILENT_S = 5.0           # no answer this long: the connection is down
LOST_S = 2.0             # an answer that takes longer counts as lost until it comes
NO_PING_S = 10.0         # never an answer in this time: timed connections instead
CONNECT_S = 30.0         # between two timed connections (and pings, to see if it answers one now)
CONNECT_KEEP = 3         # judged by this many

SO_TIMESTAMP = getattr(socket, "SO_TIMESTAMP", 29)
_HOSTS: dict[str, dict] = {}         # ip -> what is known about its answers
_SENT: dict[int, tuple[str, list]] = {}     # ping number -> (ip, its [sent at, ms or None])
_ID = os.getpid() & 0xFFFF
_SEQ = {"n": 0}


def _host() -> dict:
    return {"pings": collections.deque(), "since": None, "answered": None, "sent": 0.0,
            "tries": collections.deque(maxlen=CONNECT_KEEP), "tried": 0.0, "task": None}


def _checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\0"
    s = sum(struct.unpack(f"!{len(data) // 2}H", data))
    s = (s >> 16) + (s & 0xFFFF)
    return ~(s + (s >> 16)) & 0xFFFF


def echo_request(ident: int, seq: int) -> bytes:
    body = b"AnyCam connection"
    head = struct.pack("!BBHHH", 8, 0, 0, ident, seq)
    return struct.pack("!BBHHH", 8, 0, _checksum(head + body), ident, seq) + body


def echo_reply(packet: bytes) -> tuple[int, int] | None:
    """(id, number) of an echo reply, IP header included, or None."""
    if len(packet) < 28 or packet[0] >> 4 != 4:
        return None
    icmp = packet[(packet[0] & 0x0F) * 4:]
    if len(icmp) < 8 or icmp[0] != 0:
        return None
    return struct.unpack("!HH", icmp[4:8])


def addresses() -> dict[str, dict]:
    """The IPv4 address of every camera that is set up -> one of its cameras."""
    out = {}
    for camera in list(CAMERAS.values()):
        ip = camera.get("ip") or ""
        if camera.get("status") == "ready" and re.fullmatch(r"\d+(\.\d+){3}", ip):
            out.setdefault(ip, camera)
    return out


def ping_sent(ip: str, now: float) -> int:
    """Note a ping that goes out; return its number."""
    h = _HOSTS.setdefault(ip, _host())
    _SEQ["n"] = seq = (_SEQ["n"] + 1) & 0xFFFF
    entry = [now, None]
    h["pings"].append(entry)
    h["sent"] = now
    if h["since"] is None:
        h["since"] = now
    while h["pings"] and now - h["pings"][0][0] > WINDOW_S:
        h["pings"].popleft()
    _SENT[seq] = (ip, entry)
    for old in [k for k, (_ip, e) in _SENT.items() if now - e[0] > WINDOW_S]:
        del _SENT[old]
    return seq


def ping_answered(ip: str, seq: int, at: float) -> None:
    sent = _SENT.get(seq)
    if sent is None or sent[0] != ip or sent[1][1] is not None:
        return
    sent[1][1] = max(0.0, (at - sent[1][0]) * 1000)
    h = _HOSTS.get(ip)
    if h is not None:
        if h["answered"] is None and h["tries"]:
            log.info(f"LINK [{ip}]: answers pings now")
            h["tries"].clear()
        h["answered"] = at


def link(ip: str, now: float | None = None) -> dict:
    """AnyCam to one address: {"ms": the typical time or None, "lost", "of", "silent": seconds
    without any answer, 5 or more, else 0}. Empty while it is not measured yet."""
    now = time.time() if now is None else now
    h = _HOSTS.get(ip)
    if h is None or h["since"] is None:
        return {}
    if h["answered"] is None:                       # it has never answered a ping
        if not h["tries"]:
            return {}
        times, silent = list(h["tries"]), 0
        if times[-1] is None:
            silent = max(SILENT_S, now - h["tried"])
        lost = sum(t is None for t in times)
    else:
        pings = [p for p in h["pings"] if now - p[0] <= WINDOW_S]
        times = [p[1] for p in pings if p[1] is not None or now - p[0] > LOST_S]
        lost = sum(t is None or t > LOST_S * 1000 for t in times)
        silent = now - h["answered"]
    good = [t for t in times if t is not None]
    return {"ms": round(statistics.median(good), 2) if good else None, "lost": lost, "of": len(times),
            "silent": round(silent) if silent >= SILENT_S else 0}


# ── Measuring ────────────────────────────────────────────────────────────────
def _open() -> socket.socket | None:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)
    except OSError as ex:
        log.warning(f"LINK: no ping possible ({ex}); AnyCam times a connection to each camera instead")
        return None
    s.setblocking(False)
    try:
        s.setsockopt(socket.SOL_SOCKET, SO_TIMESTAMP, 1)
    except OSError:
        pass
    return s


def _receive(s: socket.socket) -> None:
    """Every answer that has come in."""
    while True:
        try:
            packet, extra, _flags, addr = s.recvmsg(2048, 128)
        except OSError:                             # nothing more (BlockingIOError is one)
            return
        reply = echo_reply(packet)
        if reply is None or reply[0] != _ID:
            continue
        at = time.time()
        for level, kind, data in extra:
            if level == socket.SOL_SOCKET and kind == SO_TIMESTAMP and len(data) == 16:
                sec, usec = struct.unpack("qq", data)
                at = sec + usec / 1e6
        ping_answered(addr[0], reply[1], at)


def _port(camera: dict) -> int:
    m = re.match(r"(\w+)://(?:[^/@]*@)?[^/:]+(?::(\d+))?", camera.get("stream_url") or "")
    if m:
        return int(m[2] or {"rtsp": 554, "rtsps": 322, "https": 443}.get(m[1].lower(), 80))
    return int(camera.get("port") or 80)


async def _connect(ip: str, camera: dict) -> None:
    """Time one connection to the camera."""
    await anycam_motion._motion_throttle(camera)
    started, took = time.monotonic(), None
    try:
        _r, w = await asyncio.wait_for(asyncio.open_connection(ip, _port(camera)), SILENT_S)
        took = (time.monotonic() - started) * 1000
        w.close()
    except (OSError, asyncio.TimeoutError):
        pass
    h = _HOSTS.get(ip)
    if h is not None and h["answered"] is None:
        if not h["tries"]:
            log.info(f"LINK [{ip}]: no answer to pings; AnyCam times a connection every {CONNECT_S:.0f} s")
        h["tries"].append(took)


def _pass(s: socket.socket | None, now: float) -> None:
    """One round: a ping or a timed connection for every address that is due."""
    due = addresses()
    for ip in [ip for ip in _HOSTS if ip not in due]:
        del _HOSTS[ip]
    for ip, camera in due.items():
        h = _HOSTS.setdefault(ip, _host())
        never = h["answered"] is None and h["since"] is not None and now - h["since"] >= NO_PING_S
        if s is not None and (not never or now - h["sent"] >= CONNECT_S):
            packet = echo_request(_ID, ping_sent(ip, time.time()))
            try:
                s.sendto(packet, (ip, 0))
            except OSError:
                pass                                # no way there: the ping counts as lost
        elif s is None and h["since"] is None:
            h["since"], never = now, True
        if never and now - h["tried"] >= CONNECT_S and (h["task"] is None or h["task"].done()):
            h["tried"] = now
            h["task"] = asyncio.create_task(_connect(ip, camera))


async def link_loop() -> None:
    """Measure every camera's connection, for the life of the add-on."""
    s = _open()
    if s is not None:
        asyncio.get_running_loop().add_reader(s.fileno(), _receive, s)
    while True:
        try:
            _pass(s, time.time())
        except (OSError, ValueError, RuntimeError) as ex:
            log.warning(f"LINK: {ex!r}")
        await asyncio.sleep(PING_S)


# ── The page's part ─────────────────────────────────────────────────────────
LONGEST = 16             # characters of a number; anything longer is not from the page
_OPEN: "weakref.WeakSet[web.WebSocketResponse]" = weakref.WeakSet()


async def api_link(request: web.Request) -> web.WebSocketResponse:
    """GET /api/link: send every number straight back."""
    ws = web.WebSocketResponse(heartbeat=30.0, max_msg_size=1024)
    await ws.prepare(request)
    _OPEN.add(ws)
    async for msg in ws:
        if msg.type != WSMsgType.TEXT or len(msg.data) > LONGEST:
            await ws.close(code=WSCloseCode.POLICY_VIOLATION)
            break
        try:
            await ws.send_str(msg.data)
        except ConnectionError:                 # the page went away
            break
    return ws


async def _close(_app: web.Application) -> None:
    """AnyCam stops: an open page must not hold that up."""
    for ws in list(_OPEN):
        await ws.close(code=WSCloseCode.GOING_AWAY)


def add_link_routes(app: web.Application) -> None:
    app.router.add_get("/api/link", api_link)
    app.on_shutdown.append(_close)
