"""go2rtc: the supervisor, stream registration, the WebSocket proxy and the card stream.

Moved out of camera_discovery.py in 3.0.0-rc1.2 (build plan E1); the function
bodies are unchanged. The focus engine (_focus_set_go2rtc, api_go2rtc_focus)
stays in camera_discovery.py, because it replaces values that file owns.

This file cannot import camera_discovery.py (see anycam_host.py). The names in
NEEDS are set on this module at start-up. camera_discovery.py reads this
module's own run-time values as anycam_go2rtc.NAME, never through an import
of the name: an imported name would keep the value from start-up.
"""
import aiohttp
import asyncio
import hashlib
import json
import logging
import re
import secrets
import sys
import time
from aiohttp import web
from pathlib import Path
from urllib.parse import quote, unquote, urlparse, urlsplit

import anycam_gate                                            # 3.8.1 (C26)
import anycam_net                                             # 4.2.0 (B92, B93)
from anycam_probe import _validate_rtsp_urls_single_socket   # 3.7.4 (B6)

log = logging.getLogger("anycam")

# Taken from camera_discovery.py at start-up (anycam_host.bind).
NEEDS = (
    'CAMERAS', 'CARD_MAX_WIDTH', 'CFG_PREWARM', '_ANSI_ESCAPE_RE', '_THREAD_POOL',
    '_acd_active', '_brand_throttle_seconds', '_dahua_sub_stream', '_identify_camera_brand',
    '_match_stream_db', '_mjpeg_source', 'save_cameras',
    '_streams_refresh',
    '_strip_creds', '_throttle_wait_if_needed', 'build_authenticated_url',
)
# 3.1.0 (B25): a card that cannot play live for one of these reasons may
# have out-of-date saved streams, so AnyCam reads them again.
_REFRESH_REASONS = ("no stream small enough", "no stream that can play live",
                    "cannot play as live video", "no stream URL")
GO2RTC_BIN             = Path("/usr/local/bin/go2rtc")
# 3.8.2 (B65): go2rtc's ffmpeg program; the Dockerfile makes it executable.
GO2RTC_FFMPEG_BIN      = str(Path(anycam_gate.__file__))
GO2RTC_API_HOST        = "127.0.0.1"
# Non-default ports. 1984 and 8555 are go2rtc's defaults, and another add-on
# on a host-networked HAOS box (Frigate, the go2rtc add-on) may hold them.
GO2RTC_API_PORT        = 28984
GO2RTC_WEBRTC_PORT     = 28555
# 3.3.0 (C4): go2rtc's RTSP server, for AnyCam's own ffmpeg jobs. It listens
# on 127.0.0.1 only, with a password that is new at each start (approved by
# CrystalHeeler, 2026-10-04). 3.7.4: go2rtc 1.9.14 does not ask programs on
# 127.0.0.1 for that password (internal/rtsp: the check is skipped for a
# loopback address), and this add-on uses the host's network, so other
# programs on the Pi can read the video through it (build plan B48). The
# ffmpeg copy of B47 relies on that skip to publish into go2rtc.
GO2RTC_RTSP_PORT       = 28554
GO2RTC_RTSP_USER       = "anycam"
_GO2RTC_RTSP_PASS      = secrets.token_urlsafe(24)
# 3.7.4 (B47): go2rtc's API asks every caller for a password that is new at
# each start, programs on 127.0.0.1 included (local_auth). The API can add
# stream sources, and with the ffmpeg module a source runs ffmpeg with its
# own arguments inside this full_access add-on; without the password any
# program on the Pi's network could do that, and read every camera's
# address and password from /api/streams.
GO2RTC_API_USER        = "anycam"
_GO2RTC_API_PASS       = secrets.token_urlsafe(24)
# A camera whose stream fails this many times in a row through go2rtc is
# opened directly by ffmpeg again, as before 3.3.0.
RELAY_FAIL_LIMIT       = 3
_RELAY_FAILS: dict[str, int] = {}
# 3.9.0 (B80): until 3.8.4 that lasted until the add-on restarted, so the card
# kept its own connection to the camera beside go2rtc's (the Microseven,
# 2026-10-23). Now AnyCam tries go2rtc's copy again once go2rtc shows new
# video from the camera (the pre-warm pass checks every 30 s), and waits
# longer each time it fails again.
RELAY_RETRY_S          = (60.0, 120.0, 240.0, 600.0)
_RELAY_DIRECT: dict[str, dict] = {}     # camera_id -> {"round": n, "next": monotonic time}
GO2RTC_PLAYER_JS       = Path("/www/video-rtc.js")
GO2RTC_READY_TIMEOUT_S = 10.0
# 4.2.0 (B93): how often the add-on's addresses are checked for a change.
GO2RTC_ADDR_CHECK_S    = 60.0
_GO2RTC_PROC: asyncio.subprocess.Process | None = None
_GO2RTC_READY = False
# Streams registered in the CURRENT go2rtc process, name -> source URL.
# Cleared whenever go2rtc restarts, because its streams live in memory only.
# Also the proxy allowlist: handle_go2rtc_ws forwards only these names.
_GO2RTC_STREAMS: dict[str, str] = {}
_GO2RTC_STREAM_CAM: dict[str, str] = {}   # stream name -> camera_id
_GO2RTC_PLAYER_BYTES: bytes | None = None
# 4.3.1 (B97): cameras AnyCam still reads after a login (the codec check).
# A card waits for the check to end: a camera that limits how often it is
# opened gave go2rtc no answer in time while the check held it (2026-12-05).
LOGIN_CHECKS: set[str] = set()
LOGIN_CHECK_REASON = "checking the camera after its login"
LOGIN_CHECK_WAIT_MS = 3000


def _go2rtc_webrtc_conf(ips: list[str] | None) -> dict:
    """go2rtc's webrtc section (4.2.0, B92 and B93).

    No STUN server: go2rtc's default asks public servers (Cloudflare,
    Google) for the Pi's public address and offers it, and the video then
    went over the internet (B92). The viewer gets only the Pi's own private
    addresses (B93). With no list, go2rtc picks the addresses.

    4.7.3 (B95): go2rtc listens on every listed address, but it never tells
    the viewer about one in 172.16.0.0/12, which it takes for Docker
    (FilterCandidate, go2rtc 1.11.0). It sends "candidates" without that
    check, so those addresses, a VPN's for example, go there too.
    """
    conf: dict = {"listen": f":{GO2RTC_WEBRTC_PORT}", "ice_servers": []}
    if ips:
        conf["filters"] = {"ips": list(ips)}
        hidden = [ip for ip in ips if anycam_net.is_hidden_by_go2rtc(ip)]
        if hidden:
            conf["candidates"] = [f"{ip}:{GO2RTC_WEBRTC_PORT}" for ip in hidden]
    return conf


def _go2rtc_config(ips: list[str] | None = None) -> str:
    """Return go2rtc's config as inline JSON. JSON is valid YAML.

    The leading "{" makes go2rtc parse this as raw config, not a file path,
    which is what keeps camera passwords off disk. Every key is
    load-bearing; see the security model above.
    """
    return json.dumps({
        # 3.7.4 (B47): ffmpeg, for the copy source of _go2rtc_camera_src.
        # 3.7.5-rc1.0 (B49): and exec, which go2rtc runs every ffmpeg: source
        # through ("unsupported scheme: exec:ffmpeg ..." without it, test
        # system A, 2026-10-07). exec can run any command as a source, so
        # sources come only from AnyCam: the API needs its password from
        # every caller (local_auth), and the browser can name only streams
        # AnyCam registered (handle_go2rtc_ws).
        # 4.6.0 (C21): and mjpeg, which gives the player's "mjpeg" mode: an
        # MJPEG camera's pictures pass to the browser as they are. Without it
        # go2rtc ignored the request and sent nothing (test system B, 2026-12-11).
        "app":    {"modules": ["api", "ws", "rtsp", "webrtc", "mp4", "mjpeg", "ffmpeg", "exec"]},
        # 3.8.2 (B65): go2rtc starts every ffmpeg through the connection gate,
        # which waits a rate-limited camera's turn and then runs the real ffmpeg
        # (anycam_gate.py). A path in config, never through the API.
        "ffmpeg": {"bin": GO2RTC_FFMPEG_BIN},
        "api":    {"listen": f"{GO2RTC_API_HOST}:{GO2RTC_API_PORT}",
                   "username": GO2RTC_API_USER, "password": _GO2RTC_API_PASS,
                   "local_auth": True},
        "rtsp":   {"listen": f"{GO2RTC_API_HOST}:{GO2RTC_RTSP_PORT}",
                   "username": GO2RTC_RTSP_USER, "password": _GO2RTC_RTSP_PASS},
        "webrtc": _go2rtc_webrtc_conf(ips),
        # warn keeps routine per-request lines out of the addon log. Source
        # URLs can still appear in a warning; _go2rtc_log_pump strips creds.
        "log":    {"level": "warn"},
    }, separators=(",", ":"))


def _go2rtc_api_url(path: str) -> str:
    return f"http://{GO2RTC_API_HOST}:{GO2RTC_API_PORT}{path}"


def _go2rtc_session(**kw) -> aiohttp.ClientSession:
    """3.7.4 (B47): a client session that gives go2rtc's API its password."""
    return aiohttp.ClientSession(auth=aiohttp.BasicAuth(GO2RTC_API_USER, _GO2RTC_API_PASS), **kw)


async def _go2rtc_log_pump(proc: asyncio.subprocess.Process) -> None:
    """Forward go2rtc output into the addon log, credentials stripped."""
    if proc.stdout is None:
        return
    while True:
        line = await proc.stdout.readline()
        if not line:
            return
        text = _ANSI_ESCAPE_RE.sub("", line.decode("utf-8", "replace")).strip()
        if text:
            log.warning(f"go2rtc: {_strip_creds(text)}")


async def _go2rtc_wait_ready(proc: asyncio.subprocess.Process) -> bool:
    """Poll go2rtc's API until it answers, the process exits, or time runs out."""
    deadline = time.monotonic() + GO2RTC_READY_TIMEOUT_S
    timeout = aiohttp.ClientTimeout(total=2)
    async with _go2rtc_session(timeout=timeout) as session:
        while time.monotonic() < deadline:
            if proc.returncode is not None:
                return False
            try:
                async with session.get(_go2rtc_api_url("/api")) as resp:
                    if resp.status == 200:
                        return True
            except (aiohttp.ClientError, asyncio.TimeoutError):
                pass
            await asyncio.sleep(0.25)
    return False


async def _go2rtc_terminate(proc: asyncio.subprocess.Process) -> None:
    """SIGTERM go2rtc, then SIGKILL it if it has not exited within 3 s."""
    if proc.returncode is not None:
        return
    try:
        proc.terminate()
        await asyncio.wait_for(proc.wait(), timeout=3)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            return
        await proc.wait()
    except ProcessLookupError:
        pass


async def _go2rtc_addr_watch(proc: asyncio.subprocess.Process, ips: list[str]) -> None:
    """Restart go2rtc when the add-on's private addresses change (4.2.0, B93).

    go2rtc reads its address list only at start. A network that comes up
    after the add-on (a VPN, a second interface) gives a new address. A
    change must show at two checks in a row, so a short drop does not
    restart go2rtc. An empty read (the ip command failed) is ignored.
    """
    loop = asyncio.get_running_loop()
    seen: set[str] | None = None
    while proc.returncode is None:
        await asyncio.sleep(GO2RTC_ADDR_CHECK_S)
        now = await loop.run_in_executor(_THREAD_POOL, anycam_net.own_private_addresses, 0.0)
        if not now or set(now) == set(ips):
            seen = None
            continue
        if seen != set(now):
            seen = set(now)
            continue
        log.warning(f"go2rtc: the add-on's addresses changed ({', '.join(ips) or 'none'} -> "
                    f"{', '.join(now)}) — restarting go2rtc")
        await _go2rtc_terminate(proc)
        return


async def _go2rtc_supervisor() -> None:
    """Run go2rtc for the life of the addon and restart it when it exits.

    Backoff doubles from 2 s to a 60 s ceiling while go2rtc keeps dying
    early, and resets after any run longer than a minute. go2rtc exits at
    once when it cannot bind a port, so a clash with another add-on shows up
    here as a restart loop, with go2rtc's own bind error logged above it.
    """
    global _GO2RTC_PROC, _GO2RTC_READY
    if not GO2RTC_BIN.exists():
        log.warning(f"go2rtc: binary missing at {GO2RTC_BIN} — "
                    f"Enhanced View will use the classic JPEG path")
        return
    backoff = 2.0
    while True:
        _GO2RTC_STREAMS.clear()
        _GO2RTC_STREAM_CAM.clear()
        # 4.2.0 (B93): the addresses go2rtc offers for WebRTC, read before each start.
        ips = await asyncio.get_running_loop().run_in_executor(
            _THREAD_POOL, anycam_net.own_private_addresses, 0.0)
        if ips:
            log.info(f"go2rtc: WebRTC offers {', '.join(ips)}")
        else:
            log.warning("go2rtc: no private address found — go2rtc picks the WebRTC addresses")
        try:
            proc = await asyncio.create_subprocess_exec(
                str(GO2RTC_BIN), "-config", _go2rtc_config(ips),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
        except OSError as ex:
            log.error(f"go2rtc: could not start ({ex}) — "
                      f"Enhanced View will use the classic JPEG path")
            return
        _GO2RTC_PROC = proc
        started = time.monotonic()
        pump = asyncio.create_task(_go2rtc_log_pump(proc))
        prewarm: asyncio.Task | None = None
        watch = asyncio.create_task(_go2rtc_addr_watch(proc, ips))   # 4.2.0 (B93)
        rc: int | None = None
        try:
            if await _go2rtc_wait_ready(proc):
                _GO2RTC_READY = True
                log.info(f"go2rtc: ready — API {GO2RTC_API_HOST}:"
                         f"{GO2RTC_API_PORT}, WebRTC :{GO2RTC_WEBRTC_PORT}")
                if CFG_PREWARM:                         # 3.8.1 (C26)
                    prewarm = asyncio.create_task(_prewarm_loop())
                else:
                    log.info("go2rtc: pre-warm is off (setting prewarm)")
            elif proc.returncode is None:
                log.warning(f"go2rtc: API did not answer within "
                            f"{GO2RTC_READY_TIMEOUT_S:.0f}s")
            rc = await proc.wait()
        except asyncio.CancelledError:
            await _go2rtc_terminate(proc)
            raise
        finally:
            _GO2RTC_READY = False
            _GO2RTC_PROC = None
            _GO2RTC_STREAMS.clear()
            _GO2RTC_STREAM_CAM.clear()
            _PRELOADS.clear()                           # go2rtc's preloads die with it
            _PRELOAD_SEEN.clear()
            pump.cancel()
            watch.cancel()
            tasks = [pump, watch] + ([prewarm] if prewarm else [])
            if prewarm:
                prewarm.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        ran = time.monotonic() - started
        if ran > 60:
            backoff = 2.0
        log.warning(f"go2rtc: exited (rc={rc}) after {ran:.0f}s — "
                    f"restarting in {backoff:.0f}s")
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 60.0)


def _go2rtc_stream_name(camera_id: str, prof_idx: int, kind: str = "p") -> str:
    """Stable, URL-safe go2rtc stream name for one camera profile.

    The hash keeps two camera_ids that differ only in punctuation from
    collapsing onto the same name once the punctuation is replaced.
    kind "p" is an Enhanced View profile; "c" (2.6.6) is a card stream.
    """
    tag = re.sub(r"[^A-Za-z0-9]", "_", camera_id)[:40]
    digest = hashlib.sha1(camera_id.encode("utf-8")).hexdigest()[:8]
    return f"anycam_{tag}_{digest}_{kind}{prof_idx}"


def _go2rtc_shared_name(camera_id: str, src: str) -> str:
    """3.3.0 (C4): one go2rtc stream name for one camera source.

    Every user of the same source (a live card, Enhanced View, the snapshot
    loop, motion detection, the recording buffer) gets the same name, so
    go2rtc holds one connection to the camera for all of them. A name never
    changes its source, so no user's stream is swapped under it. The hash
    is of the address without its password: the name reaches the browser.
    """
    tag = re.sub(r"[^A-Za-z0-9]", "_", camera_id)[:40]
    digest = hashlib.sha1(f"{camera_id}\n{_strip_creds(src)}".encode("utf-8")).hexdigest()[:10]
    return f"anycam_{tag}_{digest}"


async def _go2rtc_relay(camera_id: str, url: str | None) -> str | None:
    """3.3.0 (C4): the address of go2rtc's copy of an RTSP stream, for ffmpeg.

    Returns the camera's own address when go2rtc cannot serve it: go2rtc not
    running, not an RTSP address, the stream not accepted, or the camera
    already failed RELAY_FAIL_LIMIT times through go2rtc.
    """
    if not url or not url.lower().startswith(("rtsp://", "rtsps://")) or not _GO2RTC_READY:
        return url
    if _RELAY_FAILS.get(camera_id, 0) >= RELAY_FAIL_LIMIT:
        if not _relay_retry_due(camera_id):
            return url
        _RELAY_FAILS[camera_id] = RELAY_FAIL_LIMIT - 1      # one try; a failure goes direct again
        log.info(f"go2rtc: {camera_id}: go2rtc has new video from the camera — "
                 f"reading go2rtc's copy again")
    src = _go2rtc_camera_src(CAMERAS.get(camera_id), url)   # 3.7.1 (B31), 3.7.4 (B47)
    name = _go2rtc_shared_name(camera_id, src)
    if not await _go2rtc_register(name, src, camera_id):
        return url
    return (f"rtsp://{GO2RTC_RTSP_USER}:{_GO2RTC_RTSP_PASS}@{GO2RTC_API_HOST}:"
            f"{GO2RTC_RTSP_PORT}/{name}")


def _go2rtc_relayed(url: str | None) -> bool:
    return f"@{GO2RTC_API_HOST}:{GO2RTC_RTSP_PORT}/" in (url or "")


def _go2rtc_will_relay(camera_id: str, url: str | None) -> bool:
    """3.8.1 (B61): whether _go2rtc_relay would hand ffmpeg go2rtc's copy of `url`."""
    return (bool(url) and url.lower().startswith(("rtsp://", "rtsps://")) and _GO2RTC_READY
            and (_RELAY_FAILS.get(camera_id, 0) < RELAY_FAIL_LIMIT or _relay_retry_due(camera_id)))


def _go2rtc_copy_live(camera_id: str) -> bool:
    """3.9.0 (B80): go2rtc received new video for this camera in the last pre-warm pass.

    Without pre-warm there is nothing to read; then only the wait counts.
    """
    names = [n for n, c in _PRELOADS.items() if c == camera_id]
    if not names:
        return True
    return any(_PRELOAD_SEEN.get(n, (0, 1))[0] > 0 and _PRELOAD_SEEN.get(n, (0, 1))[1] == 0
               for n in names)


def _relay_retry_due(camera_id: str) -> bool:
    """3.9.0 (B80): a camera that went direct may read go2rtc's copy again now."""
    d = _RELAY_DIRECT.get(camera_id)
    return bool(d) and time.monotonic() >= d["next"] and _go2rtc_copy_live(camera_id)


def _go2rtc_relay_result(camera_id: str, url: str | None, ok: bool) -> None:
    """Count a run that read through go2rtc; after RELAY_FAIL_LIMIT failures, go direct."""
    if not _go2rtc_relayed(url):
        return
    if ok:
        _RELAY_FAILS.pop(camera_id, None)
        if _RELAY_DIRECT.pop(camera_id, None):
            log.info(f"go2rtc: {camera_id} reads go2rtc's copy again")
        return
    n = _RELAY_FAILS.get(camera_id, 0) + 1
    _RELAY_FAILS[camera_id] = n
    if n == RELAY_FAIL_LIMIT:
        rnd = _RELAY_DIRECT.get(camera_id, {}).get("round", -1) + 1
        wait = RELAY_RETRY_S[min(rnd, len(RELAY_RETRY_S) - 1)]
        _RELAY_DIRECT[camera_id] = {"round": rnd, "next": time.monotonic() + wait}
        log.warning(f"go2rtc: {camera_id} failed {n} times in a row through go2rtc — "
                    f"AnyCam opens the camera directly, and tries go2rtc's copy again in "
                    f"{wait / 60:.0f} min or later, once go2rtc shows new video from the camera")


def _go2rtc_profile_source(camera: dict,
                           prof_idx: int) -> tuple[str | None, str, str]:
    """Resolve one camera profile to an authenticated RTSP URL for go2rtc.

    Returns (url, codec, reason). url is None when go2rtc cannot relay the
    profile, and reason says why, for the browser's toast.

    4.6.0 (C37): the index is a quality level from _go2rtc_focus_profiles.
    """
    if camera.get("display") in ("webrtc", "wsrtsp"):
        if prof_idx != 0:
            return None, "", f"profile {prof_idx} does not exist"
        return _go2rtc_native_source(camera)
    if camera.get("display") in ("info", "appliance"):
        return None, "", "this camera is not an RTSP stream"
    profiles = _go2rtc_focus_profiles(camera)
    if not 0 <= prof_idx < len(profiles):
        return None, "", f"profile {prof_idx} does not exist"
    prof = profiles[prof_idx]
    raw = prof.get("url") or camera.get(prof.get("_url_key", "stream_url"))
    return _go2rtc_relay_url(camera, raw, (prof.get("stream_codec") or "").lower())


def _go2rtc_native_source(camera: dict) -> tuple[str | None, str, str]:
    """3.2.0 (C6): the go2rtc source for a WebRTC or RTSP-over-WebSocket camera.

    Before 3.2.0 these cameras had an information card only. go2rtc
    1.9.14 plays both with the modules already loaded: a WHEP source
    (webrtc:http://..., the POST-an-offer endpoint probe_webrtc finds) and
    RTSP with a WebSocket transport (rtsp://...#transport=ws://...). The
    RTSP path inside the WebSocket is the brand's first stream-table path,
    else "/".
    """
    display = camera.get("display")
    if display == "webrtc":
        sig = camera.get("signaling_url") or camera.get("stream_url") or ""
        if not sig.lower().startswith(("http://", "https://")):
            return None, "", "no WebRTC signalling address"
        return f"webrtc:{build_authenticated_url(camera, url=sig) or sig}", "", "ok"
    if display == "wsrtsp":
        ws = camera.get("ws_url") or camera.get("stream_url") or ""
        if not ws.lower().startswith(("ws://", "wss://")):
            return None, "", "no WebSocket address"
        entry = _match_stream_db(camera) or {}
        path = (entry.get("rtsp") or ["/"])[0]
        rtsp = f"rtsp://{camera.get('ip', '')}:{entry.get('port') or 554}{path}"
        return (_go2rtc_rtsp_src(f"{build_authenticated_url(camera, url=rtsp) or rtsp}#transport={ws}"),
                "", "ok")
    return None, "", "this camera is not a WebRTC or WebSocket stream"


def _go2rtc_profiles(camera: dict) -> list[dict]:
    """The camera's stream profiles, best quality first."""
    profiles = camera.get("stream_profiles") or []
    if not profiles:
        # Cameras discovered before stream_profiles existed, and DVR channel
        # cards, which start with none.
        profiles = [{"url": camera.get("stream_url", ""),
                     "stream_codec": camera.get("stream_codec"),
                     "stream_width": camera.get("stream_width"),
                     "stream_height": camera.get("stream_height")}]
        if camera.get("sub_stream_url"):
            profiles.append({"url": camera.get("sub_stream_url", ""),
                             "stream_codec": camera.get("sub_stream_codec"),
                             "stream_width": camera.get("sub_stream_width"),
                             "stream_height": camera.get("sub_stream_height")})
    return profiles


def _go2rtc_focus_profiles(camera: dict) -> list[dict]:
    """4.6.0 (C37): Enhanced View's streams, best first.

    The camera's own profiles, and for a camera that lists only one, the
    sub-stream _derived_sub_stream finds. That stream is a guess until it
    plays: a level with no picture is skipped by the page.
    """
    profiles = _go2rtc_profiles(camera)
    if len(profiles) == 1:
        sub = _derived_sub_stream(camera)
        if sub and _strip_creds(sub) != _strip_creds(profiles[0].get("url") or ""):
            profiles = profiles + [{"url": sub, "stream_codec": None,
                                    "stream_width": None, "stream_height": None}]
    return profiles


def _go2rtc_quality_levels(camera: dict) -> list[dict]:
    """4.5.0 (C37): the camera's streams as Enhanced View's quality levels.

    Best first, as _go2rtc_profiles orders them; the index is the profile
    index api_go2rtc_focus takes. Size and codec only: no address leaves.
    """
    if camera.get("display") in ("webrtc", "wsrtsp"):
        return [{"profile": 0, "width": None, "height": None, "codec": ""}]

    def num(v: object) -> int | None:
        return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None
    levels = [{"profile": i, "width": num(p.get("stream_width")),
               "height": num(p.get("stream_height")),
               "codec": str(p.get("stream_codec") or "").lower()}
              for i, p in enumerate(_go2rtc_focus_profiles(camera))]
    # 4.6.0 (C21): a profile saved without its details (an ESP32 board's one
    # RTSP stream) takes the camera's measured ones, so the page knows MJPEG.
    if levels and levels[0]["profile"] == 0:
        first = levels[0]
        first["codec"] = first["codec"] or str(camera.get("stream_codec") or "").lower()
        first["width"] = first["width"] or num(camera.get("stream_width"))
        first["height"] = first["height"] or num(camera.get("stream_height"))
    return levels


def _go2rtc_rtsp_src(url: str) -> str:
    """3.7.1 (B31): an RTSP source for go2rtc, without two-way audio.

    go2rtc asks every RTSP camera for its ONVIF backchannel (two-way audio)
    unless the source ends in #backchannel=0; its README calls that option
    "important for some glitchy cameras". Two older Hikvision cameras reset
    go2rtc's connection about once a second (2026-10-06, about 900 resets),
    while AnyCam's own probes and ffprobe worked. AnyCam never sends audio
    to a camera, so every RTSP source carries it.
    """
    if url.lower().startswith(("rtsp://", "rtsps://")) and "#backchannel=" not in url:
        return url + "#backchannel=0"
    return url


# ── 3.7.4 (B47): an ffmpeg copy in front of go2rtc ─────────────────────────
# The Microseven (Hipcam firmware) never played live: go2rtc built the
# browser's video description from the camera's own parameter sets, and
# Chrome refused it ("coded size: [4,0]" with H.265, "Unrecognized video
# codec profile" with H.264), while ffmpeg read the same stream at
# 3840x2160. go2rtc issues 2361 and 2529 describe it; the documented cure is
# an ffmpeg copy source, which rebuilds the parameter sets without decoding.
# Only cameras that need it get it: the brand entry's live_ffmpeg_copy, or
# the camera's own live_ffmpeg_copy, which wins.
def _go2rtc_ffmpeg_copy(camera: dict | None) -> bool:
    """True when this camera's go2rtc stream goes through an ffmpeg copy."""
    if not camera:
        return False
    if "live_ffmpeg_copy" in camera:
        return bool(camera["live_ffmpeg_copy"])
    return bool((_identify_camera_brand(dict(camera)) or {}).get("live_ffmpeg_copy"))


# 3.7.5-rc1.0 (B47, general): a browser that cannot read a camera's stream
# description says so ("Invalid video decoder config", "Unrecognized video
# codec profile", "stream parsing failed"); the page reports it, and AnyCam
# switches that camera to the ffmpeg copy for good, whatever its brand.
DESCRIPTION_ERRORS = ("decoder config", "codec profile", "parsing failed", "append_failed",
                      "could not parse", "demuxer_error")


def _description_error(reason: str) -> bool:
    low = reason.lower()
    return any(w in low for w in DESCRIPTION_ERRORS)


async def api_live_repair(request: web.Request) -> web.Response:
    """POST /api/live_repair  body: {"camera_id", "reason"} — use the ffmpeg copy for this camera."""
    try:
        body = await request.json()
    except (ValueError, aiohttp.ContentTypeError):
        return web.json_response({"error": "JSON body required"}, status=400)
    camera_id = str(body.get("camera_id", ""))
    reason = " ".join(str(body.get("reason", "")).split())[:200]
    camera = CAMERAS.get(camera_id)
    if not camera or not _description_error(reason):
        return web.json_response({"error": "unknown camera or reason"}, status=400)
    if _go2rtc_ffmpeg_copy(camera):
        return web.json_response({"switched": False})
    camera["live_ffmpeg_copy"] = True
    save_cameras()
    log.warning(f"LIVE [{camera_id}]: the browser could not read this camera's stream "
                f"description ({reason}); AnyCam passes its stream through an ffmpeg copy "
                f"from now on, and live view tries again")
    return web.json_response({"switched": True})


# 3.7.5-rc1.0 (B51): the camera's smoother, smaller stream, for the classic
# view's Quality Switch. From the camera's own streams first (any brand),
# then from its brand's stream table when the table's first two paths are a
# main/sub pair by one of these swaps, then the Dahua/Lorex DVR rule.
SUB_STREAM_SWAPS = (("main", "sub"), ("Main", "Sub"), ("subtype=0", "subtype=1"), ("101", "102"),
                    ("/11", "/12"), ("stream1", "stream2"), ("video1", "video2"),
                    ("profile1", "profile2"), ("Primary", "Secondary"), ("track1", "track2"),
                    ("live1s1", "live1s2"), ("av0_0", "av0_1"), ("/ch01/0", "/ch01/1"))


def _derived_sub_stream(camera: dict) -> str | None:
    """The camera's sub-stream address (without password), or None.

    3.7.5-rc1.0 (B51) found it for the classic view's Quality Switch; since
    4.6.0 (C21, C37) it gives Enhanced View a Low level for a camera whose
    own list has one stream: the largest stream below the main one, the
    Dahua/Lorex subtype rule, or the brand table's main/sub pair.
    """
    main = camera.get("stream_url") or ""
    if not main.lower().startswith(("rtsp://", "rtsps://")):
        return None
    plain = _strip_creds(main)
    main_w = camera.get("stream_width") or 0
    best = None
    for prof in camera.get("stream_profiles") or []:
        u = prof.get("url") or ""
        codec = (prof.get("stream_codec") or "").lower()
        if (not u.lower().startswith(("rtsp://", "rtsps://")) or _strip_creds(u) == plain
                or codec in ("mjpeg", "jpeg")):
            continue
        w = prof.get("stream_width") or 0
        if main_w and w and w >= main_w:
            continue
        if best is None or w > best[0]:
            best = (w, u)          # the largest stream below the main one
    if best:
        return best[1]
    sub = _dahua_sub_stream(main)
    if sub:
        return sub
    parts = urlsplit(main)
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    paths = (_match_stream_db(camera) or {}).get("rtsp") or []
    if len(paths) > 1 and path == paths[0]:
        for a, b in SUB_STREAM_SWAPS:
            if a in paths[0] and paths[0].replace(a, b, 1) == paths[1]:
                return f"{parts.scheme}://{parts.netloc}{paths[1]}"
    return None


def _card_snap_stream(camera: dict) -> dict | None:
    """4.3.1 (B98): the stream a card's still pictures read, or None for the main one.

    The smallest measured RTSP stream narrower than the main one, the stream
    a live card plays. A card's pictures are 640 wide at most; before, the Pi
    decoded the main stream, 3840 wide on the Microseven, in software.
    """
    main = camera.get("stream_url") or ""
    main_w = camera.get("stream_width") or 0
    if not main.lower().startswith(("rtsp://", "rtsps://")) or not main_w:
        return None
    plain = _strip_creds(main)
    best = None
    for prof in camera.get("stream_profiles") or []:
        u = prof.get("url") or ""
        w = prof.get("stream_width") or 0
        if (not u.lower().startswith(("rtsp://", "rtsps://")) or _strip_creds(u) == plain
                or (prof.get("stream_codec") or "").lower() in ("mjpeg", "jpeg")
                or not w or w >= main_w):
            continue
        if best is None or w < (best.get("stream_width") or 0):
            best = prof
    return best


# ── 3.8.1 (C26), 3.8.2 (B65): the connection gate for rate-limited cameras ──
# go2rtc redials a dropped source after 1 s, five times (no setting in
# 1.9.14), and with pre-warm a source is held all the time. A camera whose
# brand limits how often it is opened (throttle_type rate_limit_per_ip_tcp)
# gets go2rtc's own ffmpeg copy source, and go2rtc's ffmpeg program is
# anycam_gate.py (GO2RTC_FFMPEG_BIN): for an address with a cooldown on
# record it waits for the camera's turn, the record AnyCam's own connections
# use, then runs the real ffmpeg. 3.8.1 sent the gate as an exec: source, and
# go2rtc's API refuses exec: sources and sources with spaces (Validate in
# internal/streams/handlers.go), so the camera lost go2rtc (B65).
_GATE_COOLDOWNS: dict[str, float] = {}      # address -> cooldown already recorded this run


def _go2rtc_gated(camera: dict | None) -> bool:
    """True when go2rtc reaches this camera through the connection gate."""
    return bool(camera) and _brand_throttle_seconds(camera) > 0


def _go2rtc_gate_record(url: str, cooldown_s: float) -> None:
    """Record the camera's cooldown where go2rtc's ffmpeg (the gate) reads it."""
    host = urlsplit(url).hostname or ""
    if host and _GATE_COOLDOWNS.get(host) != cooldown_s:
        anycam_gate.set_cooldown(host, cooldown_s)
        _GATE_COOLDOWNS[host] = cooldown_s


def _go2rtc_camera_src(camera: dict | None, url: str) -> str:
    """The go2rtc source for an authenticated RTSP address of this camera."""
    rtsp = url.lower().startswith(("rtsp://", "rtsps://"))
    gated = rtsp and _go2rtc_gated(camera)               # 3.8.1 (C26), 3.8.2 (B65)
    if gated:
        _go2rtc_gate_record(url, _brand_throttle_seconds(camera))
    if (gated or _go2rtc_ffmpeg_copy(camera)) and rtsp:
        return f"ffmpeg:{url}#video=copy#audio=copy"
    return _go2rtc_rtsp_src(url)


def _go2rtc_relay_url(camera: dict, raw: str | None,
                      codec: str, keep_mjpeg: bool = False) -> tuple[str | None, str, str]:
    """Check one RTSP URL can be relayed; return (auth url, codec, reason).

    4.7.0-rc2 (C39): keep_mjpeg lets an RTSP MJPEG stream through for pre-warm
    only, so the feed light and the feed-lost alert see its bytes. Its cards
    still play the camera's own MJPEG (anycam_mjpeg.py).
    """
    if not raw:
        return None, codec, "no stream URL for this profile"
    if not raw.lower().startswith(("rtsp://", "rtsps://")):
        return None, codec, "this profile is not RTSP"
    # Passthrough only. Browsers play H.264 and H.265 over WebRTC or MSE;
    # nothing plays MJPEG or MPEG-4 Part 2 that way, and AnyCam never has
    # go2rtc transcode (its ffmpeg copy, B47, does not decode). Unknown codecs are let through:
    # the browser negotiates, and falls back if negotiation fails.
    if codec in ("mpeg4", "mp4v") or (codec in ("mjpeg", "jpeg") and not keep_mjpeg):
        return None, codec, f"{codec.upper()} cannot play as live video"
    url = build_authenticated_url(camera, url=raw)
    if not url:
        return None, codec, "no stream URL for this profile"
    return _go2rtc_camera_src(camera, url), codec, "ok"


async def _go2rtc_register(name: str, src: str, camera_id: str, quiet: bool = False) -> bool:
    """Create or update one go2rtc stream. No-op if the source is unchanged.

    3.8.2: quiet logs a refusal at debug level; the pre-warm passes log it once.
    """
    warn = log.debug if quiet else log.warning
    if _GO2RTC_STREAMS.get(name) == src:
        return True
    from yarl import URL
    method = "PATCH" if name in _GO2RTC_STREAMS else "PUT"
    # Encode with safe="" so every reserved character is escaped.
    # build_authenticated_url leaves '&' and '+' raw in the password, since
    # both are legal in RTSP userinfo. Raw in a query string, Go's parser
    # would split the value at '&' and read '+' as a space, and go2rtc
    # would dial the camera with the wrong password.
    query = f"name={quote(name, safe='')}&src={quote(src, safe='')}"
    put_url = URL(_go2rtc_api_url(f"/api/streams?{query}"), encoded=True)
    get_url = URL(_go2rtc_api_url(f"/api/streams?src={quote(name, safe='')}"),
                  encoded=True)
    timeout = aiohttp.ClientTimeout(total=5)
    try:
        async with _go2rtc_session(timeout=timeout) as session:
            async with session.request(method, put_url) as resp:
                body = (await resp.text()).strip()
                # See CREDENTIALS above: with no config file, go2rtc has
                # already created the stream when it returns this 400.
                if resp.status != 200 and "config file disabled" not in body:
                    warn(f"go2rtc: {method} {name} failed — HTTP "
                         f"{resp.status}: {_strip_creds(body)[:160]}")
                    _GO2RTC_REFUSED[name] = _strip_creds(body)[:160]
                    return False
            # A GET naming only the stream does not dial the camera; go2rtc
            # probes the source only when media parameters are present.
            async with session.get(get_url) as resp:
                if resp.status != 200:
                    warn(f"go2rtc: {name} missing after {method} "
                         f"(HTTP {resp.status})")
                    return False
    except (aiohttp.ClientError, asyncio.TimeoutError) as ex:
        warn(f"go2rtc: {method} {name} failed: {ex}")
        return False
    _GO2RTC_STREAMS[name] = src
    _GO2RTC_STREAM_CAM[name] = camera_id
    return True


def _go2rtc_card_source(camera: dict, h265: bool = True,
                        wide: bool = False) -> tuple[str | None, str, str]:
    """Pick the stream a live card plays; return (auth url, codec, reason).

    3.0.1 (C10): h265=False skips H.265 streams, for a browser that cannot
    play them.
    3.1.0 (C19): wide=True (a computer, not a phone) plays the smallest
    stream even when it is wider than CARD_MAX_WIDTH. The Pi only passes
    the bytes; the computer decodes them.
    """
    if camera.get("display") in ("webrtc", "wsrtsp"):
        return _go2rtc_native_source(camera)
    if camera.get("display") in ("info", "appliance"):
        return None, "", "this camera is not an RTSP stream"
    best: tuple[int, str, str] | None = None     # (width, url, codec)
    skipped_h265 = False
    for prof in _go2rtc_profiles(camera):
        raw = prof.get("url") or camera.get(prof.get("_url_key", "stream_url"))
        url, codec, _ = _go2rtc_relay_url(camera, raw,
                                          (prof.get("stream_codec") or "").lower())
        if not url:
            continue
        if not h265 and codec in ("hevc", "h265"):
            skipped_h265 = True
            continue
        width = prof.get("stream_width") or 0
        if best is None or (width and (not best[0] or width < best[0])):
            best = (width, url, codec)
    if best is not None and best[0] > CARD_MAX_WIDTH:
        sub = _dahua_sub_stream(camera.get("stream_url") or "")
        if sub:
            # Codec unknown: the browser negotiates, and the card falls
            # back to snapshots if it cannot play it.
            url, codec, _ = _go2rtc_relay_url(camera, sub, "")
            if url:
                return url, codec, "ok"
        if wide:
            return best[1], best[2], "ok"
        return None, best[2], f"no stream small enough for a card ({best[0]} wide)"
    if best is None:
        if skipped_h265:
            return None, "hevc", "this browser cannot play H.265, and the camera has no other stream"
        return None, "", "no stream that can play live"
    return best[1], best[2], "ok"


# ── 3.8.1 (C26): pre-warm ─────────────────────────────────────────────────
# CrystalHeeler, 2026-10-15: cards and Enhanced View took 5-10 s to open,
# because go2rtc connected to the camera only when someone looked. go2rtc's
# own preload (PUT /api/preload) keeps a consumer on a stream that only
# counts bytes, so go2rtc stays connected and decodes nothing. AnyCam keeps
# each camera's main stream and its card stream preloaded (CrystalHeeler's
# choice: main and sub, every camera). Each pass also checks that every
# preloaded stream still receives video; one that does not for
# PREWARM_STALL_PASSES passes is dropped, so go2rtc stops redialing it, and
# tried again after PREWARM_PAUSE_S. Rate-limited cameras go through the
# connection gate; a camera AnyCam has seen resetting connections (ACD) and
# that is not gated, and a stuck camera (B6), are not preloaded at all.
# With no config file go2rtc applies a preload in memory and then answers
# "config file disabled", as for /api/streams (see _go2rtc_register).
PREWARM_FIRST_S      = 10.0     # after go2rtc is ready, before the first pass
PREWARM_CHECK_S      = 30.0     # between passes
PREWARM_STALL_PASSES = 2        # passes in a row with no new video before a stream is dropped
PREWARM_PAUSE_S      = 600.0    # a dropped camera is tried again after 10 minutes
PREWARM_STAGGER_S    = 0.5      # between new preloads, so a start does not open every camera at once
_PRELOADS: dict[str, str] = {}                  # stream name -> camera_id, this go2rtc run
_PRELOAD_SEEN: dict[str, tuple[int, int]] = {}  # stream name -> (bytes received, passes unchanged)
_PREWARM_PAUSED: dict[str, float] = {}          # camera_id -> monotonic time its pause ends
_PREWARM_FAILING: set[str] = set()             # 3.8.2: stream names whose start failed, logged once
_GO2RTC_REFUSED: dict[str, str] = {}           # 3.8.2: stream name -> go2rtc's last refusal


def _prewarm_sources(camera_id: str, camera: dict | None) -> dict[str, str]:
    """The go2rtc streams to keep connected for one camera, name -> source."""
    if not CFG_PREWARM or not camera:
        return {}
    if (camera.get("status") == "needs_credentials"
            or camera.get("display") in ("info", "appliance", "webrtc", "wsrtsp")
            or not (camera.get("stream_url") or "").lower().startswith(("rtsp://", "rtsps://"))):
        return {}
    if (_rtsp_stuck(camera_id) or _PREWARM_PAUSED.get(camera_id, 0.0) > time.monotonic()
            or (not _go2rtc_gated(camera) and _acd_active(camera.get("ip", "")))):
        return {}
    out: dict[str, str] = {}
    profiles = _go2rtc_profiles(camera)
    if profiles:                                    # the main stream: Enhanced View, snapshots, motion
        prof = profiles[0]
        raw = prof.get("url") or camera.get(prof.get("_url_key", "stream_url"))
        src, _, _ = _go2rtc_relay_url(camera, raw, (prof.get("stream_codec") or "").lower(),
                                      keep_mjpeg=True)      # 4.7.0-rc2 (C39): boards too
        if src:
            out[_go2rtc_shared_name(camera_id, src)] = src
    src, _, _ = _go2rtc_card_source(camera, h265=True, wide=True)   # the card's stream
    if src:
        out[_go2rtc_shared_name(camera_id, src)] = src
    return out


async def _preload_call(session: aiohttp.ClientSession, method: str, name: str) -> bool:
    """PUT or DELETE one go2rtc preload; True when go2rtc applied it."""
    from yarl import URL
    url = URL(_go2rtc_api_url(f"/api/preload?src={quote(name, safe='')}"), encoded=True)
    async with session.request(method, url) as resp:
        body = (await resp.text()).strip()
    if resp.status == 200 or "config file disabled" in body:
        return True
    if method == "DELETE" and "not found" in body:
        return True                                 # already gone, e.g. after a go2rtc restart
    log.warning(f"go2rtc: {method} preload {name} failed — HTTP {resp.status}: "
                f"{_strip_creds(body)[:160]}")
    return False


def _prewarm_stalled(streams: dict) -> set[str]:
    """Count passes without new video per preloaded stream; return cameras to pause."""
    stalled: set[str] = set()
    for name, camera_id in list(_PRELOADS.items()):
        info = streams.get(name) if isinstance(streams, dict) else None
        producers = (info or {}).get("producers") or []
        got = sum(int(p.get("bytes_recv") or 0) for p in producers if isinstance(p, dict))
        last, passes = _PRELOAD_SEEN.get(name, (-1, 0))
        passes = passes + 1 if got == last else 0
        _PRELOAD_SEEN[name] = (got, passes)
        if passes >= PREWARM_STALL_PASSES:
            stalled.add(camera_id)
    return stalled


async def _prewarm_pass() -> None:
    """One pass: drop stalled streams, then make go2rtc's preloads match the cameras."""
    from yarl import URL
    timeout = aiohttp.ClientTimeout(total=10)
    async with _go2rtc_session(timeout=timeout) as session:
        if _PRELOADS:
            async with session.get(URL(_go2rtc_api_url("/api/streams"), encoded=True)) as resp:
                streams = await resp.json(content_type=None) if resp.status == 200 else {}
            for camera_id in _prewarm_stalled(streams or {}):
                _PREWARM_PAUSED[camera_id] = time.monotonic() + PREWARM_PAUSE_S
                log.warning(f"go2rtc: pre-warm paused for {camera_id}: no video from the camera "
                            f"for {PREWARM_STALL_PASSES * PREWARM_CHECK_S:.0f} s, so go2rtc stops "
                            f"redialing it; trying again in {PREWARM_PAUSE_S / 60:.0f} min")
        wanted: dict[str, tuple[str, str]] = {}
        for camera_id, camera in list(CAMERAS.items()):
            for name, src in _prewarm_sources(camera_id, camera).items():
                wanted[name] = (camera_id, src)
        for name in [n for n in _PRELOADS if n not in wanted]:
            if await _preload_call(session, "DELETE", name):
                log.info(f"go2rtc: pre-warm off for {_PRELOADS[name]} ({name})")
                _PRELOADS.pop(name, None)
                _PRELOAD_SEEN.pop(name, None)
        added = 0
        for name, (camera_id, src) in wanted.items():
            if name in _PRELOADS:
                continue
            if added:
                await asyncio.sleep(PREWARM_STAGGER_S)
            if (await _go2rtc_register(name, src, camera_id, quiet=True)
                    and await _preload_call(session, "PUT", name)):
                _PRELOADS[name] = camera_id
                added += 1
                again = " (it had failed before)" if name in _PREWARM_FAILING else ""
                _PREWARM_FAILING.discard(name)
                log.info(f"go2rtc: pre-warm on for {camera_id} ({name}"
                         f"{', through the connection gate' if _go2rtc_gated(CAMERAS.get(camera_id)) else ''})"
                         f"{again}")
            elif name not in _PREWARM_FAILING:
                # 3.8.2: once, not every pass (596 lines in one 3.8.1 log).
                _PREWARM_FAILING.add(name)
                log.warning(f"go2rtc: pre-warm cannot start {camera_id} ({name}): "
                            f"{_GO2RTC_REFUSED.get(name, 'go2rtc did not accept it')}; "
                            f"AnyCam keeps trying quietly every {PREWARM_CHECK_S:.0f} s")


async def _prewarm_loop() -> None:
    """Keep the preloads up to date for as long as go2rtc runs."""
    await asyncio.sleep(PREWARM_FIRST_S)
    while True:
        if _GO2RTC_READY:
            try:
                await _prewarm_pass()
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as ex:
                # 3.9.0 (B72): a timeout has no text; name its type
                log.warning(f"go2rtc: pre-warm pass failed: {type(ex).__name__}"
                            + (f": {ex}" if str(ex) else ""))
        await asyncio.sleep(PREWARM_CHECK_S)


# ── 3.7.4 (B6, B32): a camera whose RTSP is stuck ─────────────────────────
# 2026-10-06, the Microseven: stuck, it accepted connections and answered
# nothing, or reset each one, also for VLC with AnyCam stopped; only a power
# cycle cleared it. Every live and classic try then failed in turn (about
# 50 s to a picture) and kept connecting to it. While stuck, AnyCam opens
# no RTSP to the camera: cards and Enhanced View use its HTTP snapshots if
# it has them, the card says to power-cycle it, and one quiet check every
# RTSP_STUCK_RECHECK_S ends the state when the camera answers again.
RTSP_STUCK_SIGNS = ("connection reset by peer", "broken pipe", "i/o timeout",
                    "connection refused")
# 3.7.5-rc1.0 (B50): reasons that name AnyCam's or go2rtc's own fault, never the camera's
RTSP_NOT_CAMERA = ("unsupported scheme", "exec:", "127.0.0.1:28554")
RTSP_STUCK_REPORTS = 2           # live view reports with a sign, within ...
RTSP_STUCK_WINDOW_S = 120.0
RTSP_STUCK_RECHECK_S = 300.0
RTSP_STUCK_REASON = "the camera's live stream is not answering; power-cycle the camera if this lasts"
_RTSP_STUCK: dict[str, dict] = {}            # camera_id -> {"since", "why"}
_RTSP_SIGNS_SEEN: dict[str, list[float]] = {}


def _rtsp_stuck(camera_id: str) -> bool:
    return camera_id in _RTSP_STUCK


def _rtsp_stuck_mark(camera_id: str, why: str) -> None:
    """Record that this camera's RTSP is stuck, and start its quiet check."""
    if camera_id in _RTSP_STUCK or camera_id not in CAMERAS:
        return
    # 3.7.5-rc1.0 (B50): a failure through go2rtc is AnyCam's own (2026-10-07:
    # go2rtc could not run the ffmpeg copy, and the Microseven was marked stuck).
    if _RELAY_FAILS.get(camera_id, 0):
        log.info(f"LIVE [{camera_id}]: not marked stuck: the failures came through go2rtc ({why})")
        return
    _RTSP_STUCK[camera_id] = {"since": time.monotonic(), "why": why}
    log.warning(f"LIVE [{camera_id}]: the camera's live stream (RTSP) is not answering ({why}). "
                f"AnyCam stops connecting to it and shows its HTTP snapshots if it has them; "
                f"if this lasts, cut the camera's power for 10 s. Checked again every "
                f"{RTSP_STUCK_RECHECK_S / 60:.0f} min")
    asyncio.create_task(_rtsp_stuck_recheck(camera_id))


def _rtsp_stuck_sign(camera_id: str, reason: str) -> None:
    """Count a live view failure that shows the camera dropping connections."""
    low = reason.lower()
    if not any(sign in low for sign in RTSP_STUCK_SIGNS) or any(n in low for n in RTSP_NOT_CAMERA):
        return
    now = time.monotonic()
    seen = [t for t in _RTSP_SIGNS_SEEN.get(camera_id, []) if now - t < RTSP_STUCK_WINDOW_S]
    seen.append(now)
    _RTSP_SIGNS_SEEN[camera_id] = seen
    if len(seen) >= RTSP_STUCK_REPORTS:
        _RTSP_SIGNS_SEEN.pop(camera_id, None)
        _rtsp_stuck_mark(camera_id, reason[:120])


async def _rtsp_answers(camera: dict) -> bool:
    """One RTSP request with the password, on one connection, inside the cooldown."""
    url = build_authenticated_url(camera) or ""
    plain = camera.get("stream_url") or ""
    parts = urlsplit(url)
    if not plain.lower().startswith(("rtsp://", "rtsps://")) or not parts.hostname:
        return False
    await _throttle_wait_if_needed(camera.get("ip", ""), _brand_throttle_seconds(camera),
                                   "RTSP stuck check")
    loop = asyncio.get_running_loop()
    try:
        result = await loop.run_in_executor(
            _THREAD_POOL, _validate_rtsp_urls_single_socket, parts.hostname, parts.port or 554,
            [plain], unquote(parts.username or ""), unquote(parts.password or ""), 6.0, None,
            f"{camera.get('id', '')}/stuck-check")
    except Exception as ex:
        log.debug(f"LIVE [{camera.get('id', '')}]: stuck check failed: {ex}")
        return False
    return any(result.values())


async def _rtsp_stuck_recheck(camera_id: str) -> None:
    """Check a stuck camera every RTSP_STUCK_RECHECK_S until it answers."""
    while camera_id in _RTSP_STUCK:
        await asyncio.sleep(RTSP_STUCK_RECHECK_S)
        camera = CAMERAS.get(camera_id)
        if not camera:
            _RTSP_STUCK.pop(camera_id, None)
            return
        if await _rtsp_answers(camera):
            _RTSP_STUCK.pop(camera_id, None)
            log.info(f"LIVE [{camera_id}]: the camera's live stream answers again — live view is back on")
            return
        log.info(f"LIVE [{camera_id}]: the camera's live stream still does not answer")


# 3.7.2 (B40): the page reports when a card or Enhanced View gives up on
# live view, so the add-on log shows it (before, only the browser console).
LIVE_FAIL_WHERE = ("card", "enhanced view", "enhanced view retry",   # 3.7.3 (B45): the retry
                   # 4.7.2 (B117): the tries behind the snapshots, and how they end
                   "enhanced view again", "enhanced view stop", "enhanced view back")
SMART_CODEC_HINT = ("if this camera uses H.264+, H.265+ or Smart Codec, turn it off, or set "
                    "its I-frame interval equal to its frame rate")
NETWORK_HINT = "the network between the viewer and the add-on is slow or losing data"   # 4.2.0 (B83)
CAMERA_BUSY_HINT = ("the camera did not answer go2rtc in time; it may be busy with another "
                    "connection; the card tries again in 1 minute")          # 4.3.1 (B97)


def _live_fail_line(camera_id: str, where: str, reason: str) -> str:
    """The log line for one live view fallback."""
    reason = " ".join(str(reason).split())[:200]
    if where == "enhanced view retry":
        return f"LIVE [{camera_id}]: enhanced view tries WebRTC, video only: {reason}"
    if where == "enhanced view back":          # 4.7.2 (B117)
        return f"LIVE [{camera_id}]: enhanced view is back on live video ({reason})"
    if where == "enhanced view stop":
        return f"LIVE [{camera_id}]: enhanced view stays on snapshots: {reason}"
    if where == "enhanced view again":
        return f"LIVE [{camera_id}]: enhanced view has no live video yet, and keeps trying: {reason}"
    then = "uses still pictures" if where == "card" else "shows snapshots"
    line = f"LIVE [{camera_id}]: {where} {then}: {reason}"
    if reason.startswith("no video within"):
        # 4.2.0 (B83): the page names the cause; the hint matches it
        if reason.endswith("no picture)"):
            hint = SMART_CODEC_HINT
        elif reason.endswith("packets lost)"):
            hint = NETWORK_HINT
        elif reason.endswith("did not answer)"):
            hint = CAMERA_BUSY_HINT if where == "card" else CAMERA_BUSY_HINT.rsplit(";", 1)[0]
        else:
            hint = f"{NETWORK_HINT}; or {SMART_CODEC_HINT}"
        line += f" ({hint})"
    return line


async def api_live_fail(request: web.Request) -> web.Response:
    """POST /api/live_fail  body: {"camera_id", "where": one of LIVE_FAIL_WHERE, "reason"}."""
    try:
        body = await request.json()
    except (ValueError, aiohttp.ContentTypeError):
        return web.json_response({"error": "JSON body required"}, status=400)
    camera_id = str(body.get("camera_id", ""))
    where = body.get("where")
    if camera_id not in CAMERAS or where not in LIVE_FAIL_WHERE:
        return web.json_response({"error": "unknown camera or place"}, status=400)
    log.info(_live_fail_line(camera_id, where, body.get("reason", "")))
    if where != "enhanced view back":
        _rtsp_stuck_sign(camera_id, str(body.get("reason", "")))     # 3.7.4 (B6, B32)
    return web.json_response({"status": "ok"})


# ── 3.8.2 (B62): why WebRTC did or did not connect, from the browser ──────
LIVE_DIAG_WHERE = ("card", "enhanced view")
LIVE_DIAG_MAX_ITEMS = 12


def _diag_text(value, limit: int) -> str:
    return " ".join(str(value).split())[:limit]


def _diag_mask(text: str) -> str:
    """3.9.0 (B71): "srflx/udp 203.0.113.9:4000" becomes "srflx/udp public:4000".

    The routes WebRTC offers name the home's and the viewing network's public
    addresses; a log a user posts would share them. Private, local and VPN
    addresses stay: they tell which way the video went.
    """
    import ipaddress
    out = []
    for tok in text.split(" "):
        core = tok.rstrip(",;")                 # items are joined with ", "
        addr, sep, port = core.rpartition(":")
        if sep and port.isdigit() and addr:
            try:
                if ipaddress.ip_address(addr.strip("[]")).is_global:
                    tok = f"public:{port}" + tok[len(core):]
            except ValueError:
                pass
        out.append(tok)
    return " ".join(out)


def _live_diag_line(camera_id: str, where: str, diag: dict) -> str:
    """The log line for one WebRTC report; every field is cut to size."""
    def items(key: str) -> str:
        vals = diag.get(key) if isinstance(diag.get(key), list) else []
        return ", ".join(_diag_text(v, 100) for v in vals[:LIVE_DIAG_MAX_ITEMS]) or "nothing"
    pairs = diag.get("pairs") if isinstance(diag.get("pairs"), dict) else {}
    pair_text = ", ".join(f"{_diag_text(k, 20)} {int(v) if isinstance(v, (int, float)) else 0}"
                          for k, v in list(pairs.items())[:10]) or "none"
    try:
        secs = float(diag.get("ms", 0)) / 1000
    except (TypeError, ValueError):
        secs = 0.0
    return (f"LIVE-DIAG [{camera_id}]: {where}: WebRTC {_diag_text(diag.get('outcome', '?'), 80)} "
            f"after {secs:.1f} s; this device offered: {_diag_mask(items('local'))}; go2rtc offered: "
            f"{_diag_mask(items('remote'))}; route checks: {pair_text}; route used: "
            f"{_diag_mask(_diag_text(diag.get('selected') or 'none', 200))}")


LIVE_PLAY_FIELDS = (("mode", "mode"), ("seconds", "after {} s"), ("width", "{}"), ("height", "x{}"),
                    ("fps", "{} pictures/s"), ("received", "received {}"), ("decoded", "decoded {}"),
                    ("dropped", "dropped {}"), ("freezes", "freezes {}"), ("freeze_s", "frozen {} s"),
                    ("packets", "packets {}"), ("lost", "lost {}"), ("jitter_ms", "jitter {} ms"),
                    ("kbps", "{} kbit/s"), ("behind_s", "{} s behind"))


def _live_play_line(camera_id: str, where: str, diag: dict) -> str:
    """3.9.0 (B62): the log line for one playback report; numbers only, cut to size."""
    parts = []
    for key, fmt in LIVE_PLAY_FIELDS:
        v = diag.get(key)
        if key == "mode":
            mode = v if v in ("WebRTC", "MSE") else "?"
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not (-1e9 < v < 1e12):
            continue
        num = f"{v:.1f}".rstrip("0").rstrip(".") if isinstance(v, float) else str(v)
        parts.append(fmt.format(num))
    text = ", ".join(parts).replace(", x", "x")
    return f"LIVE-PLAY [{camera_id}]: {where}: {mode} {text or 'no numbers'}"


def _live_quality_line(camera_id: str, where: str, diag: dict) -> str:
    """4.5.0 (C37): the log line for one quality change in Enhanced View."""
    how = "automatic" if diag.get("auto") is True else "chosen on this device"
    return (f"LIVE-QUALITY [{camera_id}]: {where}: {_diag_text(diag.get('from') or 'start', 40)} -> "
            f"{_diag_text(diag.get('to') or '?', 40)} ({how}: {_diag_text(diag.get('why') or '', 200)})")


async def api_live_diag(request: web.Request) -> web.Response:
    """POST /api/live_diag  body: {"camera_id", "where": card or enhanced view, "diag": {...}}."""
    try:
        body = await request.json()
    except (ValueError, aiohttp.ContentTypeError):
        return web.json_response({"error": "JSON body required"}, status=400)
    camera_id = str(body.get("camera_id", ""))
    where, diag = body.get("where"), body.get("diag")
    if camera_id not in CAMERAS or where not in LIVE_DIAG_WHERE or not isinstance(diag, dict):
        return web.json_response({"error": "unknown camera, place or report"}, status=400)
    if diag.get("kind") == "playback":                      # 3.9.0 (B62)
        log.info(_live_play_line(camera_id, where, diag))
        return web.json_response({"status": "ok"})
    if diag.get("kind") == "quality":                       # 4.5.0 (C37)
        log.info(_live_quality_line(camera_id, where, diag))
        return web.json_response({"status": "ok"})
    log.info(_live_diag_line(camera_id, where, diag))
    return web.json_response({"status": "ok"})


async def api_go2rtc_card(request: web.Request) -> web.Response:
    """GET /api/go2rtc/card/{camera_id} — prepare a live card (2.6.6, C1).

    Like api_go2rtc_focus, but picks the stream itself (_go2rtc_card_source)
    and registers it under a card name, so a card and Enhanced View on the
    same camera are two go2rtc streams. Never dials the camera.
    """
    camera_id = request.match_info["camera_id"]
    camera = CAMERAS.get(camera_id)
    # 3.1.0 (C19): an MJPEG camera plays its own MJPEG stream, through
    # anycam_mjpeg.py; it does not need go2rtc.
    mjpeg = _mjpeg_source(camera) if camera else None
    if not _GO2RTC_READY:
        if mjpeg:
            return web.json_response(_mjpeg_card(camera_id))
        # retry: go2rtc may still be starting (it starts with the web server);
        # the card uses snapshots now and tries live again later.
        return web.json_response({"ok": False, "reason": "go2rtc is not running",
                                  "retry": True})
    if not camera:
        return web.json_response({"ok": False, "reason": "camera not found"},
                                 status=404)
    if camera_id in LOGIN_CHECKS:              # 4.3.1 (B97): the page asks again
        return web.json_response({"ok": False, "reason": LOGIN_CHECK_REASON,
                                  "wait_ms": LOGIN_CHECK_WAIT_MS})
    if _rtsp_stuck(camera_id):                 # 3.7.4 (B6, B32): no RTSP to it
        return web.json_response({"ok": False, "reason": RTSP_STUCK_REASON, "retry": True})
    src, codec, reason = _go2rtc_card_source(camera, h265=request.query.get("h265") != "0",
                                             wide=request.query.get("wide") == "1")
    if not src:
        if mjpeg:
            return web.json_response(_mjpeg_card(camera_id))
        if any(r in reason for r in _REFRESH_REASONS):
            asyncio.create_task(_streams_refresh(camera_id, f"card: {reason}"))
        return web.json_response({"ok": False, "reason": reason, "codec": codec})
    name = _go2rtc_shared_name(camera_id, src)     # 3.3.0 (C4): shared with the other users
    if not await _go2rtc_register(name, src, camera_id):
        return web.json_response({"ok": False,
                                  "reason": "go2rtc rejected the stream"})
    return web.json_response({"ok": True, "stream": name, "codec": codec})


def _mjpeg_card(camera_id: str) -> dict:
    """The answer for a card that plays the camera's MJPEG stream (3.1.0, C19)."""
    return {"ok": True, "kind": "mjpeg", "codec": "mjpeg",
            "url": f"/api/mjpeg/{quote(camera_id, safe='')}/ws"}


async def handle_go2rtc_ws(request: web.Request) -> web.StreamResponse:
    """GET /go2rtc/ws?src=<name> — relay the player's WebSocket to go2rtc.

    The only way into go2rtc from a browser: its API listens on 127.0.0.1,
    and HA ingress proxies only to this addon's port. Forwards /api/ws, and
    only for names in _GO2RTC_STREAMS. MSE video and WebRTC signalling both
    ride this one socket; WebRTC media itself goes direct to the WebRTC port.
    """
    name = request.query.get("src", "")
    camera_id = _GO2RTC_STREAM_CAM.get(name)
    if not (_GO2RTC_READY and camera_id and name in _GO2RTC_STREAMS):
        return web.Response(status=404, text="Unknown live stream")
    from yarl import URL

    client_ws = web.WebSocketResponse(heartbeat=30.0)
    await client_ws.prepare(request)

    # 3.8.1 (C26): no cooldown wait here any more. go2rtc opens a rate-limited
    # camera through the connection gate (its ffmpeg program, 3.8.2), which waits
    # for the camera's turn at the moment go2rtc really opens it; with pre-warm
    # the stream is usually connected already, and waiting here only delayed
    # the picture by up to 5 s.

    upstream = URL(_go2rtc_api_url(f"/api/ws?src={quote(name, safe='')}"),
                   encoded=True)
    session = _go2rtc_session()
    try:
        try:
            # max_msg_size=0: one MSE fragment carrying a 4K HEVC keyframe can
            # exceed aiohttp's 4 MiB default, which would drop the socket.
            upstream_ws = await session.ws_connect(upstream, max_msg_size=0,
                                                   heartbeat=30.0)
        except (aiohttp.ClientError, asyncio.TimeoutError) as ex:
            log.warning(f"go2rtc: live view for {camera_id} could not reach "
                        f"go2rtc: {ex}")
            # The browser treats an error that names no mode as fatal before
            # the first frame: snapshots at once, then new tries (4.7.2, B117).
            await client_ws.send_json({"type": "error",
                                       "value": "anycam: go2rtc unreachable"})
            await client_ws.close()
            return client_ws

        seen = {"webrtc": False, "media": False}     # 3.9.0 (B72)

        async def _relay(reader: "web.WebSocketResponse | aiohttp.ClientWebSocketResponse",
                         writer: "web.WebSocketResponse | aiohttp.ClientWebSocketResponse") -> None:
            async for msg in reader:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    if '"webrtc/' in msg.data:
                        seen["webrtc"] = True
                    await writer.send_str(msg.data)
                elif msg.type == aiohttp.WSMsgType.BINARY:
                    seen["media"] = True
                    await writer.send_bytes(msg.data)
                else:   # CLOSE, CLOSING, CLOSED, ERROR
                    break

        log.info(f"go2rtc: live view opened for {camera_id} ({name})")
        up = asyncio.create_task(_relay(upstream_ws, client_ws))
        down = asyncio.create_task(_relay(client_ws, upstream_ws))
        try:
            await asyncio.wait({up, down}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (up, down):
                task.cancel()
            await asyncio.gather(up, down, return_exceptions=True)
            await upstream_ws.close()
        # 3.9.0 (B72): go2rtc's player closes this connection once WebRTC video
        # plays (video-rtc.js onpcvideo); the video goes on, so it is no "closed".
        if seen["webrtc"] and not seen["media"]:
            log.debug(f"go2rtc: live view set up for {camera_id}; WebRTC plays on")
        else:
            log.info(f"go2rtc: live view closed for {camera_id}")
    finally:
        await session.close()
        if not client_ws.closed:
            await client_ws.close()
    return client_ws


async def handle_go2rtc_player_js(request: web.Request) -> web.Response:
    """GET /go2rtc/video-rtc.js — the vendored go2rtc player module.

    Served from memory with an explicit JavaScript type: the browser loads it
    with import(), and ES modules refuse any other MIME type.
    """
    global _GO2RTC_PLAYER_BYTES
    if _GO2RTC_PLAYER_BYTES is None:
        # Read in the thread pool: file I/O would otherwise block the event
        # loop (best practices §1.4). Once per process, then served from memory.
        loop = asyncio.get_running_loop()
        try:
            _GO2RTC_PLAYER_BYTES = await loop.run_in_executor(
                _THREAD_POOL, GO2RTC_PLAYER_JS.read_bytes)
        except OSError:
            return web.Response(status=404, text="go2rtc player not installed")
    return web.Response(body=_GO2RTC_PLAYER_BYTES,
                        content_type="text/javascript",
                        headers={"Cache-Control": "no-cache"})
