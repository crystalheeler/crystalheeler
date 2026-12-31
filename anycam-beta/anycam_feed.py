"""4.7.0 (C39, C40, C41): feed health, feed-lost alerts and the keyframe interval.

CrystalHeeler, 2026-12-17: a red, yellow or green light on every card and in
Enhanced View; a Home Assistant notification when a feed
stays down longer than a set time (5 s to 24 h: one value in the add-on's
Configuration tab, and a choice per camera in its cog menu); and Enhanced
View shows "Detected Keyframe Interval: Every N seconds".

Pre-warm keeps each RTSP camera's main and card streams connected in go2rtc
all the time (anycam_go2rtc, C26). Once a second this file reads go2rtc's
/api/streams and compares each preloaded stream's bytes_recv with the last
read: no new bytes means no video arrived in that second. Nothing new
connects to a camera for this.

5.0.0-rc16 (C53): the light is about something else now, the connection between the
viewer's device and the camera (anycam_link). What this file finds shows as a strip on
the card: a stream that is stuck, or missing sound.

The keyframe interval is measured on request (Enhanced View asks) by
ffprobe reading go2rtc's copy of the stream that Enhanced View plays, again
without a new connection to the camera.

This file imports anycam_go2rtc and anycam_motion; neither imports it back.
anycam_ha imports it. ha_event comes through NEEDS.
"""
import asyncio
import json
import logging
import re
import time
from pathlib import Path

import aiohttp
from aiohttp import web

from anycam_host import H
import anycam_go2rtc
import anycam_link                                  # 5.0.0-rc16 (C53)
import anycam_motion
import anycam_probe                                 # 4.7.0-rc6 (C43)

log = logging.getLogger("anycam")

# Taken from camera_discovery.py at start-up (anycam_host.bind).
NEEDS = ('CAMERAS', 'CFG_FEED_ALERT', 'CFG_FEED_PUSH', 'DATA_DIR', 'decrypt_creds', 'ha_event')

# ── Is there video (C39) ──────────────────────────────────────────────────────────
CHECK_S = 1.0            # go2rtc's counters are read this often
RED_AFTER_S = 5.0        # no new video on any of the camera's streams this long: down
STUCK_S = 60.0           # 5.0.0-rc16: a stream that is down this long gets the strip on the card
FIRST_CHECK_S = 15.0     # after go2rtc is ready, before the first read
PAUSED_RECHECK_S = 60.0  # a down camera pre-warm let go is asked this often whether it answers

# ── The alert (C40) ──────────────────────────────────────────────────────────
ALERT_CHOICES = {"5s": 5, "10s": 10, "15s": 15, "30s": 30, "1min": 60, "2min": 120,
                 "5min": 300, "10min": 600, "15min": 900, "30min": 1800, "1h": 3600,
                 "2h": 7200, "6h": 21600, "12h": 43200, "24h": 86400}
ALERT_FILE = "feed_alerts.json"     # camera id -> "off" or a key of ALERT_CHOICES
ALERT_TAB_KEY = "_configuration_tab"   # ... and the Configuration tab's choice they were made under
NOTE_PREFIX = "anycam_feed_"
PUSH_RE = re.compile(r"^mobile_app_[a-z0-9_]+$")

# ── The keyframe interval (C41) ──────────────────────────────────────────────
KF_WANT = 4              # keyframes to see (3 intervals)
KF_TIMEOUT_S = 40.0      # the longest one measurement runs
KF_IDLE_S = 10.0         # 4.7.0-rc4: a live measurement stops this long after the page's last ask
KF_RUNNING_MAX = 2       # measurements at once

_FEED: dict[str, dict] = {}          # camera id -> the camera's feed state
_ALERTS: dict[str, str] = {}         # camera id -> its alert choice, as saved
_ALERTS_LOADED = {"done": False}
_KF: dict[str, dict] = {}            # go2rtc stream name -> {"state", "at", ...}
_KF_SEM = asyncio.Semaphore(KF_RUNNING_MAX)


def _alerts_path() -> Path:
    return Path(DATA_DIR) / ALERT_FILE


def _alerts_load() -> None:
    """Read the per-camera choices once. Blocking (small file).

    5.0.0-rc9 (C49, CrystalHeeler, 2026-12-29): a camera's own choice counts until
    the Configuration tab's is changed; then every camera follows the tab again,
    but one that is Off stays off (2026-12-30).
    """
    if _ALERTS_LOADED["done"]:
        return
    _ALERTS_LOADED["done"] = True
    try:
        data = json.loads(_alerts_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        data = {}
    except OSError as ex:
        log.warning(f"FEED: could not read {ALERT_FILE}: {ex}")
        return
    if not isinstance(data, dict):
        data = {}
    before, tab = data.pop(ALERT_TAB_KEY, None), global_alert()
    own = {str(k): str(v) for k, v in data.items() if v == "off" or v in ALERT_CHOICES}
    if before is not None and before != tab:
        off = {k: v for k, v in own.items() if v == "off"}
        if len(own) > len(off):
            log.info(f"FEED: the Configuration tab's alert changed from {before} to {tab}: "
                     f"{len(own) - len(off)} camera(s) with their own time follow it again")
        own = off
    _ALERTS.update(own)
    if before != tab:
        try:
            _alerts_save()
        except OSError as ex:
            log.warning(f"FEED: could not save {ALERT_FILE}: {ex}")


def _alerts_save() -> None:
    """Write the per-camera choices. Blocking (small file)."""
    path = _alerts_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({**_ALERTS, ALERT_TAB_KEY: global_alert()}, indent=1, sort_keys=True),
                   encoding="utf-8")
    tmp.replace(path)


def global_alert() -> str:
    """The Configuration tab's choice: "off" or a key of ALERT_CHOICES."""
    v = str(CFG_FEED_ALERT or "").strip().lower()
    return v if v in ALERT_CHOICES else "off"


def alert_choice(camera_id: str) -> str:
    """The camera's own choice: "global", "off" or a key of ALERT_CHOICES."""
    _alerts_load()
    return _ALERTS.get(camera_id, "global")


def alert_after_s(camera_id: str) -> int | None:
    """Seconds a feed must stay down before the alert, or None for no alert."""
    choice = alert_choice(camera_id)
    if choice == "global":
        choice = global_alert()
    return ALERT_CHOICES.get(choice)


async def push_services() -> list[str]:
    """Where the feed lost alert goes. Empty when its push is off."""
    return await phones() if CFG_FEED_PUSH else []


async def phones() -> list[str]:
    """4.7.1: the notify service of every phone and tablet with the Home
    Assistant app ("mobile_app_x"), asked at each alert so a new phone is
    included."""
    try:
        domains = await anycam_motion._ha_api("GET", "services")
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as ex:
        log.warning(f"FEED: could not list the phones for push notifications: {ex}")
        return []
    for d in domains if isinstance(domains, list) else []:
        if isinstance(d, dict) and d.get("domain") == "notify":
            return sorted(s for s in (d.get("services") or {}) if PUSH_RE.match(s))
    return []


def duration_text(seconds: float) -> str:
    """12 s, 3 min 4 s, 2 h 5 min."""
    s = int(round(max(0.0, seconds)))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min" + (f" {s % 60} s" if s % 60 else "")
    return f"{s // 3600} h" + (f" {s % 3600 // 60} min" if s % 3600 // 60 else "")


# ── Reading go2rtc ───────────────────────────────────────────────────────────
def _stream_bytes(info: dict | None) -> tuple[str, int] | None:
    """(the producers' ids, the bytes they received) for one stream, or None."""
    producers = (info or {}).get("producers") or []
    ids, got, seen = [], 0, False
    for p in producers:
        if not isinstance(p, dict) or "bytes_recv" not in p:
            continue
        seen = True
        ids.append(str(p.get("id", "")))
        try:
            got += int(p.get("bytes_recv") or 0)
        except (TypeError, ValueError):
            continue
    return (",".join(ids), got) if seen else None


def _camera_streams() -> dict[str, list[str]]:
    """camera id -> the names of its preloaded go2rtc streams."""
    out: dict[str, list[str]] = {}
    for name, camera_id in list(anycam_go2rtc._PRELOADS.items()):
        out.setdefault(camera_id, []).append(name)
    return out


def _paused_why(camera_id: str, now_mono: float) -> str:
    """Why pre-warm let a camera go, or ""."""
    if anycam_go2rtc._rtsp_stuck(camera_id):
        return "the camera's live stream does not answer (power-cycle it)"
    if anycam_go2rtc._PREWARM_PAUSED.get(camera_id, 0.0) > now_mono:
        return ("go2rtc stopped redialing it after a minute without video; AnyCam asks the "
                "camera every minute and reconnects when it answers")
    return ""


async def _paused_recheck(now_mono: float) -> None:
    """A camera pre-warm let go is not redialed for 10 minutes (anycam_go2rtc). While
    it is down, ask it every PAUSED_RECHECK_S whether its RTSP stream answers (one
    request, inside the camera's cooldown); when it does, end the pause, so the next
    pre-warm pass reconnects it and the light and the "back" message come within
    about a minute instead of up to 10."""
    for camera_id, until in list(anycam_go2rtc._PREWARM_PAUSED.items()):
        st = _FEED.get(camera_id)
        camera = CAMERAS.get(camera_id)
        if (until <= now_mono or not st or st["down_since"] is None or not camera
                or now_mono - st.get("asked", 0.0) < PAUSED_RECHECK_S
                or anycam_go2rtc._rtsp_stuck(camera_id)):
            continue
        st["asked"] = now_mono
        try:
            answers = await anycam_go2rtc._rtsp_answers(camera)
        except (OSError, RuntimeError, ValueError) as ex:
            log.debug(f"FEED [{camera_id}]: recheck failed: {ex}")
            continue
        if answers:
            anycam_go2rtc._PREWARM_PAUSED.pop(camera_id, None)
            log.info(f"FEED [{camera_id}]: the camera answers again; pre-warm reconnects it")


LIVE_WITHIN_S = 5.0                     # 4.7.0-rc3 (B114): "receiving now" for the scan


def receiving(camera_id: str, now: float | None = None) -> bool:
    """4.7.0-rc3 (B114): go2rtc got this camera's video in the last few seconds."""
    st = _FEED.get(camera_id)
    if not st or st.get("down_since") is not None:
        return False
    now = time.time() if now is None else now
    return any(ss.get("bytes", 0) > 0 and now - ss.get("last", 0) <= LIVE_WITHIN_S
               for ss in st["streams"].values())


def feed_step(streams: dict, now: float, now_mono: float | None = None) -> None:
    """One read of go2rtc's streams: update every camera's feed state."""
    now_mono = time.monotonic() if now_mono is None else now_mono
    by_cam = _camera_streams()
    for camera_id in list(_FEED):
        if camera_id not in CAMERAS:
            _FEED.pop(camera_id, None)
    for camera_id in list(CAMERAS):
        st = _FEED.setdefault(camera_id, {"streams": {},
                                          "down_since": None, "alerted": False,
                                          "watched": False, "paused": "",
                                          "rec": {"down": None, "no_sound": None}})
        _watch_recording(camera_id, st, now)
        st["paused"] = _paused_why(camera_id, now_mono)
        names = by_cam.get(camera_id, [])
        st["watched"] = bool(names)
        for name in [n for n in st["streams"] if n not in names]:
            st["streams"].pop(name, None)
        for name in names:
            got = _stream_bytes(streams.get(name) if isinstance(streams, dict) else None)
            ss = st["streams"].get(name)
            if ss is None:
                # first sight: no video counted yet; a short grace before it is judged
                st["streams"][name] = {"ids": got[0] if got else "", "bytes": got[1] if got else 0,
                                       "last": now, "gap_from": None}
                continue
            if got is None:
                continue
            ids, b = got
            if ss["ids"] and ids and ids != ss["ids"] or b < ss["bytes"]:
                ss["ids"], ss["bytes"] = ids, b         # go2rtc dialed the camera again
                continue
            ss["ids"] = ids or ss["ids"]
            if b > ss["bytes"]:
                ss["bytes"], ss["last"] = b, now
                if st["down_since"] is not None:
                    st["came_back"] = (st["down_since"], now)
                    st["down_since"] = None
        if st["streams"] and st["down_since"] is None:
            newest = max(s["last"] for s in st["streams"].values())
            if now - newest >= RED_AFTER_S:
                st["down_since"] = newest
        elif st["paused"] and st["down_since"] is None and not st["streams"]:
            st["down_since"] = now


def _watch_recording(camera_id: str, st: dict, now: float) -> None:
    """5.0.0-rc16 (C53): the full-quality stream an armed camera records from has its
    own reader, outside go2rtc. Note since when it is down, and since when its sound
    is missing."""
    ms = anycam_motion._MOTION.get(camera_id) or {}
    if not anycam_motion._motion_armed(camera_id) or not ms.get("buf_task"):
        st["rec"] = {"down": None, "no_sound": None}
        return
    rec = st["rec"]
    if not ms.get("buffer_live"):
        rec["down"] = rec["down"] or now
        return
    if ms.get("sound") == "off":
        rec["no_sound"] = rec["no_sound"] or rec["down"] or now
    else:
        rec["no_sound"] = None
    rec["down"] = None


# ── The strip on the card (5.0.0-rc16, C53) ──────────────────────────────────
def _since(t: float, now: float) -> str:
    """3:21 PM, with the date when that was not today."""
    lt = time.localtime(t)
    text = time.strftime("%I:%M %p", lt).lstrip("0")
    return text if lt[:3] == time.localtime(now)[:3] else time.strftime("%b ", lt) + f"{lt.tm_mday}, {text}"


def feed_strip(camera_id: str, now: float | None = None) -> dict | None:
    """{"text", "why"} while a stream has failed to restart for a minute, or while the
    sound of a camera that has had real sound is missing; else None."""
    now = time.time() if now is None else now
    st = _FEED.get(camera_id)
    if not st:
        return None
    rec = st["rec"]
    if st["down_since"] is not None and now - st["down_since"] >= STUCK_S:
        return {"text": f"No video since {_since(st['down_since'], now)}",
                "why": "None of the camera's live streams sends video"
                       + (f": {st['paused']}" if st["paused"] else ". AnyCam keeps trying")
                       + ". The card and Enhanced View may show no picture, and movement may be missed."}
    if rec["down"] and now - rec["down"] >= STUCK_S:
        return {"text": f"Full-quality stream stuck since {_since(rec['down'], now)}",
                "why": "The stream AnyCam records from does not start again. AnyCam keeps trying. "
                       "Until then recordings lack the seconds before the movement, and some may fail."}
    stuck = {n: s["last"] for n, s in st["streams"].items() if now - s["last"] >= STUCK_S}
    if stuck and st["down_since"] is None:
        names = list(anycam_go2rtc._prewarm_sources(camera_id, CAMERAS.get(camera_id)))
        main = bool(names) and names[0] in stuck
        return {"text": f"{'Full-quality stream' if main else 'Small stream'} stuck since "
                        f"{_since(stuck[names[0]] if main else min(stuck.values()), now)}",
                "why": "AnyCam keeps trying to start it again. Until then "
                       + ("Enhanced View may show no picture in full quality."
                          if main else "the card may show no live picture, and movement may be missed.")}
    if rec["no_sound"] and not rec["down"] and camera_id in anycam_motion.REAL_SOUND:
        return {"text": f"No sound from the camera since {_since(rec['no_sound'], now)}",
                "why": "The camera announces sound but sends none. Recordings have video without sound. "
                       "AnyCam looks for the sound every 10 minutes."}
    return None


# ── Alerts ───────────────────────────────────────────────────────────────────
def _name(camera_id: str) -> str:
    """The camera's name as its card shows it (4.7.0-rc7, B116)."""
    return anycam_motion.display_name(camera_id)


def _clock(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


async def _alert_send(camera_id: str, title: str, message: str) -> None:
    """The Home Assistant notification (replacing the camera's last one) and the phones."""
    await anycam_motion._ha_notify(title, message, NOTE_PREFIX + re.sub(r"\W", "_", camera_id))
    services = await push_services()
    if CFG_FEED_PUSH:
        log.info(f"FEED [{camera_id}]: push notification to "
                 f"{', '.join(services) or 'no one: no phone or tablet with the Home Assistant app found'}")
    for svc in services:
        try:
            await anycam_motion._ha_api("POST", f"services/notify/{svc}",
                                        {"title": title, "message": message,
                                         "data": {"tag": NOTE_PREFIX + re.sub(r"\W", "_", camera_id)}})
        except (aiohttp.ClientError, asyncio.TimeoutError) as ex:
            log.warning(f"FEED [{camera_id}]: notify.{svc} failed: {ex}")


async def feed_alerts(now: float) -> None:
    """Send the alerts the last read calls for."""
    for camera_id, st in list(_FEED.items()):
        back = st.pop("came_back", None)
        if back:
            gone = back[1] - back[0]
            if st["alerted"]:
                st["alerted"] = False
                log.info(f"FEED [{camera_id}]: video is back after {duration_text(gone)}")
                await _alert_send(camera_id, f"AnyCam: {_name(camera_id)} is back",
                            f"{_name(camera_id)} sent no video for {duration_text(gone)}, "
                            f"from {_clock(back[0])} to {_clock(back[1])}. Its video is back.")
                ha_event(camera_id, "feed_restored", {"seconds": round(gone)})
            elif gone >= RED_AFTER_S:
                log.info(f"FEED [{camera_id}]: no video for {duration_text(gone)}, now back")
        down = st["down_since"]
        if down is None or st["alerted"]:
            continue
        after = alert_after_s(camera_id)
        if after is None or now - down < after:
            continue
        st["alerted"] = True
        why = f" ({st['paused']})" if st["paused"] else ""
        log.warning(f"FEED [{camera_id}]: no video for {duration_text(now - down)} "
                    f"(alert after {duration_text(after)}){why}")
        await _alert_send(camera_id, f"AnyCam: {_name(camera_id)} lost its video",
                    f"No video from {_name(camera_id)} since {_clock(down)} "
                    f"({duration_text(now - down)}){why}. AnyCam sends another message "
                    f"when the video is back.")
        ha_event(camera_id, "feed_lost", {"seconds": round(now - down)})


async def feed_loop() -> None:
    """Read go2rtc's counters every second, for the life of the add-on."""
    from yarl import URL
    timeout = aiohttp.ClientTimeout(total=5)
    await asyncio.to_thread(_alerts_load)     # a changed Configuration tab value counts from the start
    await asyncio.sleep(FIRST_CHECK_S)
    recheck: asyncio.Task | None = None
    async with anycam_go2rtc._go2rtc_session(timeout=timeout) as session:
        while True:
            await asyncio.sleep(CHECK_S)
            if not anycam_go2rtc._GO2RTC_READY:
                continue
            try:
                async with session.get(URL(anycam_go2rtc._go2rtc_api_url("/api/streams"),
                                           encoded=True)) as resp:
                    streams = await resp.json(content_type=None) if resp.status == 200 else None
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                continue
            if not isinstance(streams, dict):
                continue
            now = time.time()
            feed_step(streams, now)
            try:
                await feed_alerts(now)
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError, RuntimeError) as ex:
                log.warning(f"FEED: alert failed: {ex}")
            if recheck is None or recheck.done():       # never holds up the next read
                recheck = asyncio.create_task(_paused_recheck(time.monotonic()))


# ── The keyframe interval (C41) ──────────────────────────────────────────────
def kf_parse(line: str) -> tuple[float | None, bool] | None:
    """One ffprobe packet line "pts_time,flags": (time or None, keyframe)."""
    parts = line.strip().split(",")
    if len(parts) < 2 or not parts[-1]:
        return None
    try:
        t = float(parts[0])
    except ValueError:
        t = None
    return t, parts[-1].startswith("K")


def kf_result(keys: list[float], frames: list[int]) -> dict | None:
    """From the keyframes' times (and pictures between them): the interval."""
    gaps = [b - a for a, b in zip(keys, keys[1:]) if b > a]
    if not gaps:
        return None
    return {"min": min(gaps), "max": max(gaps), "avg": sum(gaps) / len(gaps),
            "n": len(gaps), "frames": (sum(frames) / len(frames)) if frames else None}


def _num(v: float) -> str:
    text = f"{v:.2f}" if v < 1 else f"{v:.1f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def kf_text(res: dict | None) -> str:
    """ "Every 2 seconds", "Every 1-8 seconds" (it varies: Smart Codec), "Every 1 second"."""
    if not res:
        return ""
    lo, hi, avg = res["min"], res["max"], res["avg"]
    if hi - lo > max(0.25, 0.2 * avg):
        return f"Every {_num(lo)}\u2013{_num(hi)} seconds"
    v = _num(avg)
    return f"Every {v} second" if v == "1" else f"Every {v} seconds"


def kf_intra_parse(line: str) -> tuple[float, bool] | None:
    """One ffprobe frame line "key_frame,pts_time,pict_type" of an intra picture: (time, IDR).

    ffprobe writes a frame's fields in its own order (key_frame before pts_time),
    whatever order -show_entries names them in; a side-data field may trail.
    """
    parts = line.strip().split(",")
    if len(parts) < 3:
        return None
    try:
        return float(parts[1]), parts[0].strip() == "1"
    except ValueError:
        return None


async def _kf_intra(url: str, seconds: float) -> list[tuple[float, bool]]:
    """4.7.0-rc3: every intra picture (I-frame) for a while, keyframe (IDR) or not.

    ffprobe flags only IDR pictures as key in packets. A camera can send plain
    I-frames between them (the Microseven on test system A: "I-frame interval 25"
    but 77 pictures between flagged keyframes). -skip_frame nointra decodes the
    I-frames only, so this stays light. Logged next to the keyframe result.
    """
    found: list[tuple[float, bool]] = []
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffprobe", "-v", "error", "-rtsp_transport", "tcp", "-select_streams", "v:0",
            "-skip_frame", "nointra", "-show_entries", "frame=key_frame,pts_time,pict_type",
            "-of", "csv=p=0", url,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
    except OSError:
        return found
    started = time.monotonic()
    try:
        while True:
            left = seconds - (time.monotonic() - started)
            if left <= 0:
                break
            try:
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=left)
            except asyncio.TimeoutError:
                break
            if not line:
                break
            got = kf_intra_parse(line.decode("utf-8", "replace"))
            if got:
                found.append(got)
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.wait()
    return found


def kf_intra_text(found: list[tuple[float, bool]]) -> str:
    """ "I-frames every 1 second (1 of every 3 is a full keyframe)", or "" with too few."""
    times = [t for t, _ in found]
    gaps = [b - a for a, b in zip(times, times[1:]) if b > a]
    if not gaps:
        return ""
    avg = sum(gaps) / len(gaps)
    idr = sum(1 for _, k in found if k)
    v = _num(avg)
    text = f"I-frames every {v} second" if v == "1" else f"I-frames every {v} seconds"
    return text + f" ({idr} of {len(found)} are keyframes)"


async def _kf_intra_log(url: str, camera_id: str, name: str) -> None:
    """Log the I-frame spacing beside the keyframe result; a log line only, never fails."""
    try:
        text = kf_intra_text(await _kf_intra(url, KF_TIMEOUT_S))
    except Exception as ex:                 # noqa: BLE001 - diagnostics must not break anything
        log.debug(f"KEYFRAME [{camera_id}]: I-frame check failed: {ex}")
        return
    log.info(f"KEYFRAME [{camera_id}]: {text or 'fewer than 2 I-frames'} in "
             f"{KF_TIMEOUT_S:.0f} s ({name})")


async def _kf_measure(name: str, camera_id: str) -> None:
    """Read go2rtc's copy of one stream with ffprobe while Enhanced View asks.

    4.7.0-rc4 (CrystalHeeler): live, not a saved result. The result is the last
    KF_WANT - 1 intervals and updates at every keyframe; the measurement runs as
    long as the page keeps asking (KF_IDLE_S) and stops soon after it closes.
    """
    entry = _KF[name]
    url = (f"rtsp://{anycam_go2rtc.GO2RTC_RTSP_USER}:{anycam_go2rtc._GO2RTC_RTSP_PASS}@"
           f"{anycam_go2rtc.GO2RTC_API_HOST}:{anycam_go2rtc.GO2RTC_RTSP_PORT}/{name}")
    keys: list[float] = []
    frames: list[int] = []
    count = 0
    started = time.monotonic()
    last_key = started
    logged = ""
    async with _KF_SEM:
        asyncio.create_task(_kf_intra_log(url, camera_id, name))   # 4.7.0-rc3: logged only
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffprobe", "-v", "error", "-rtsp_transport", "tcp", "-select_streams", "v:0",
                "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", url,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL)
        except OSError as ex:
            entry.update(state="failed", at=time.monotonic())
            log.warning(f"KEYFRAME [{camera_id}]: ffprobe could not start: {ex}")
            return
        try:
            while True:
                now = time.monotonic()
                if now - entry["asked"] > KF_IDLE_S:
                    break                                   # Enhanced View closed
                if now - last_key > KF_TIMEOUT_S:
                    if not entry.get("result"):
                        entry["state"] = "failed"
                    break                                   # no keyframe for 40 s
                try:
                    line = await asyncio.wait_for(proc.stdout.readline(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                if not line:
                    break
                got = kf_parse(line.decode("utf-8", "replace"))
                if got is None:
                    continue
                t, key = got
                if t is None:
                    t = time.monotonic() - started
                if key:
                    last_key = time.monotonic()
                    if keys:
                        frames.append(count)
                    keys.append(t)
                    count = 1
                    keys, frames = keys[-KF_WANT:], frames[-(KF_WANT - 1):]
                    res = kf_result(keys, frames)
                    if res:
                        entry.update(state="live", result=res, at=time.monotonic())
                        text = kf_text(res)
                        if text != logged:                  # a log line when the reading changes
                            logged = text
                            pics = f", {res['frames']:.0f} pictures apart" if res["frames"] else ""
                            log.info(f"KEYFRAME [{camera_id}]: {text} (last {res['n']} "
                                     f"interval(s){pics}; {name})")
                elif keys:
                    count += 1
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            await proc.wait()
            entry["running"] = False
    if entry["state"] == "failed":
        log.info(f"KEYFRAME [{camera_id}]: fewer than 2 keyframes in "
                 f"{KF_TIMEOUT_S:.0f} s ({name})")


def kf_status(name: str) -> dict:
    """The live reading; starts a measurement when none runs. The page asks every 2 s."""
    camera_id = anycam_go2rtc._GO2RTC_STREAM_CAM.get(name, "")
    entry = _KF.get(name)
    now = time.monotonic()
    if entry is None or not entry.get("running"):
        old = (entry or {}).get("result")
        state = "live" if old else ("failed" if entry and entry["state"] == "failed" else "measuring")
        entry = _KF[name] = {"state": state, "at": now,
                             "result": old, "running": True, "asked": now}
        asyncio.get_running_loop().create_task(_kf_measure(name, camera_id))
    entry["asked"] = now
    out = {"state": entry["state"], "text": kf_text(entry.get("result"))}
    if entry["state"] == "failed":
        out["text"] = f"not found in {KF_TIMEOUT_S:.0f} s"
    return out


# ── The page's API ───────────────────────────────────────────────────────────
async def api_feed_all(request: web.Request) -> web.Response:
    """GET /api/feed: the strip on each camera's card, and AnyCam's connection to the camera."""
    now = time.time()
    return web.json_response({cid: {"strip": feed_strip(cid, now),
                                    "link": anycam_link.link(cam.get("ip") or "", now)}
                              for cid, cam in list(CAMERAS.items())})


def _choices() -> list[dict]:
    g = global_alert()
    return ([{"value": "global", "label": f"{'Off' if g == 'off' else g} (See App Settings Config Tab)"},
             {"value": "off", "label": "Off"}]
            + [{"value": k, "label": k} for k in ALERT_CHOICES])


async def api_feed_settings(request: web.Request) -> web.Response:
    """GET /api/cameras/{id}/feed: the camera's alert choice.
    POST with {"alert": "global" | "off" | "5s" ... "24h"}: save it."""
    camera_id = request.match_info.get("camera_id", "")
    if camera_id not in CAMERAS:
        return web.json_response({"error": "unknown camera"}, status=404)
    if request.method == "POST":
        try:
            body = await request.json()
        except (ValueError, aiohttp.ContentTypeError):
            return web.json_response({"error": "JSON body required"}, status=400)
        choice = str((body or {}).get("alert", ""))
        if choice not in ("global", "off", *ALERT_CHOICES):
            return web.json_response({"error": "unknown choice"}, status=400)
        await asyncio.to_thread(_alerts_load)
        if choice == "global":
            _ALERTS.pop(camera_id, None)
        else:
            _ALERTS[camera_id] = choice
        try:
            await asyncio.to_thread(_alerts_save)
        except OSError as ex:
            return web.json_response({"error": f"could not save: {ex}"}, status=500)
        after = alert_after_s(camera_id)
        log.info(f"FEED [{camera_id}]: alert set to {choice}"
                 f" ({'after ' + duration_text(after) if after else 'no alert'})")
    else:
        await asyncio.to_thread(_alerts_load)
    return web.json_response({"alert": alert_choice(camera_id), "global": global_alert(),
                              "choices": _choices(), "push": bool(CFG_FEED_PUSH)})


async def api_keyframes(request: web.Request) -> web.Response:
    """GET /api/keyframes?src=<go2rtc stream name>: the keyframe interval."""
    name = request.query.get("src", "")
    if name not in anycam_go2rtc._GO2RTC_STREAMS:
        return web.json_response({"error": "unknown stream"}, status=404)
    return web.json_response(kf_status(name))


async def api_encoder(request: web.Request) -> web.Response:
    """GET /api/cameras/{id}/encoder: 4.7.0-rc6 (C43). The camera's own ONVIF
    video encoder settings (I-frame interval, frame rate), read only, with the
    login AnyCam keeps for it. Nothing is changed on the camera."""
    camera_id = request.match_info.get("camera_id", "")
    camera = CAMERAS.get(camera_id)
    if not camera:
        return web.json_response({"error": "unknown camera"}, status=404)
    if not camera.get("onvif") and not camera.get("xaddrs"):
        return web.json_response({"error": "AnyCam did not find ONVIF on this camera"})
    user = pw = ""
    if camera.get("credentials"):
        try:
            user, pw = decrypt_creds(camera["credentials"])
        except Exception:                                   # noqa: BLE001 - a bad token is no login
            user = pw = ""
    url = anycam_probe._onvif_media_url(camera.get("ip", ""), camera.get("port", 80),
                                        camera.get("xaddrs", ""))
    encoders, error = await asyncio.to_thread(anycam_probe.onvif_get_encoders, url, user, pw)
    lines = [anycam_probe.onvif_encoder_text(e) for e in encoders]
    for line in lines:
        log.info(f"ONVIF ENCODER [{camera_id}]: {line}")
    if error:
        log.info(f"ONVIF ENCODER [{camera_id}]: not read: {error}")
    return web.json_response({"encoders": encoders, "text": lines, "error": error,
                              "login": bool(user)})


def add_feed_routes(app: web.Application) -> None:
    app.router.add_get("/api/feed", api_feed_all)
    app.router.add_get("/api/cameras/{camera_id}/feed", api_feed_settings)
    app.router.add_post("/api/cameras/{camera_id}/feed", api_feed_settings)
    app.router.add_get("/api/keyframes", api_keyframes)
    app.router.add_get("/api/cameras/{camera_id}/encoder", api_encoder)
