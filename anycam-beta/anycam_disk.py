"""C37: the storage warning, and Overwrite or Stop when the disk fills.

CrystalHeeler, 2026-12-05: a Home Assistant notification when the disk that
holds the recordings passes the warning limit (default 50%). At the full
limit (default 75%), Overwrite (the default) deletes the oldest recordings,
and Stop makes no new ones. The limits are of the whole disk, as the Storage
tab's bar shows it. On Home Assistant OS that disk also holds Home Assistant
and its backups, so the limits protect them too.

Overwrite deletes only the files AnyCam named (<camera>[-<zone>]-<date>-<time>
[-partNN][-<labels>].mp4 or .mkv, or the older underscore names) in the camera folders
of a recordings folder, and in their "Raw detections" folders. It never deletes the settings copies, a file changed
in the last 2 minutes (it can still be open), or a file that waits for Remote
Storage. When nothing is left to delete and the disk is still at the full
limit, other files fill it, and AnyCam stops recording, as Stop does.

The checks run every minute and before each recording. This file imports
anycam_motion and anycam_upload, so they must not import it back:
anycam_motion takes disk_recording_allowed through NEEDS.
"""
import asyncio
import logging
import os
import re
import shutil
import stat
import time
from pathlib import Path

import aiohttp

from anycam_host import H
import anycam_backup
import anycam_boxes
import anycam_motion
import anycam_upload
from anycam_zones import RAW_FOLDER, REC_LABEL_TAIL

log = logging.getLogger("anycam")

# Taken from camera_discovery.py at start-up (anycam_host.bind).
NEEDS = (
    'CFG_STORAGE_ACTION', 'CFG_STORAGE_FULL', 'CFG_STORAGE_WARN', 'MEDIA_DIR',
)

CHECK_S = 60.0      # the background check
MARGIN = 5.0        # points: a warning clears this far below its limit, and
                    # Overwrite deletes down to the full limit less this
FRESH_S = 120.0     # a file changed this recently can still be open
FIRST_CHECK_S = 20.0
SWEEP_EVERY = 10    # every so many checks: box files without their recording
REC_NAME = re.compile(rf"[-_]\d{{8}}[-_]\d{{6}}([-_]part\d+)?({REC_LABEL_TAIL})?\.(mp4|mkv)$", re.IGNORECASE)

_STATE: dict = {}             # disk (st_dev) → {"warned", "stopped", "overwrote"}
_LIMIT_SAID = {"said": False}
_LOCK = asyncio.Lock()


def limits() -> tuple[int, int, str]:
    """(warning %, full %, "overwrite" or "stop"); the warning stays below the full limit."""
    warn, full = CFG_STORAGE_WARN, CFG_STORAGE_FULL
    if warn >= full:
        warn = max(1, full - int(MARGIN))
        if not _LIMIT_SAID["said"]:
            _LIMIT_SAID["said"] = True
            log.warning(f"Storage: the warning limit ({CFG_STORAGE_WARN}%) is not below the "
                        f"full limit ({full}%); the warning comes at {warn}%")
    return warn, full, CFG_STORAGE_ACTION


def recording_roots() -> list[Path]:
    """The recordings folder and each armed camera's own recording folder."""
    roots = {Path(MEDIA_DIR)}
    for camera_id, ms in list(anycam_motion._MOTION.items()):
        if ms.get("enabled"):
            try:
                roots.add(Path(anycam_motion._motion_cfg(camera_id)["path"]))
            except (KeyError, TypeError, ValueError):
                continue
    return sorted(roots)


def _existing(path: Path) -> Path | None:
    """The path, or its nearest folder that exists (a new camera folder has none yet)."""
    for p in (path, *path.parents):
        try:
            if p.exists():
                return p
        except OSError:
            return None
    return None


def _usage(path: Path) -> dict | None:
    """The disk under a path: its st_dev, % used and sizes. Blocking: use a thread."""
    p = _existing(Path(path))
    if p is None:
        return None
    try:
        du = shutil.disk_usage(str(p))
        dev = os.stat(p).st_dev
    except OSError:
        return None
    if not du.total:
        return None
    return {"dev": dev, "pct": du.used / du.total * 100.0, "total": du.total,
            "free": du.free, "path": p}


def _groups(roots: list[Path]) -> dict:
    """The recording folders, grouped by the disk they are on. Blocking."""
    out: dict = {}
    for root in roots:
        u = _usage(root)
        if u is None:
            continue
        out.setdefault(u["dev"], {"usage": u, "roots": []})["roots"].append(Path(root))
    return out


def _camera_folders(roots: list[Path]) -> list[Path]:
    """The folders with recordings, and the raw detections in them. Blocking."""
    out = []
    for root in roots:
        try:
            folders = [d for d in Path(root).iterdir()
                       if d.is_dir() and d.name != anycam_backup.COPY_FOLDER]
        except OSError:
            continue
        out += folders + [d / RAW_FOLDER for d in folders if (d / RAW_FOLDER).is_dir()]     # 5.0.0-rc8 (C48)
    return out


def _sweep_boxes(roots: list[Path]) -> None:
    """5.0.0-rc10 (C51): box files whose recording was deleted outside AnyCam. Blocking."""
    anycam_boxes.sweep(_camera_folders(roots))


def _candidates(roots: list[Path], now: float) -> list[tuple[float, int, Path]]:
    """The recordings Overwrite may delete, oldest first. Blocking."""
    queued = {str(q.get("file", "")) for q in list(anycam_upload._QUEUE)}
    out = []
    for folder in _camera_folders(roots):
        try:
            entries = list(folder.iterdir())
        except OSError:
            continue
        for f in entries:
            if not REC_NAME.search(f.name) or str(f) in queued:
                continue
            try:
                st = f.stat()
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and now - st.st_mtime >= FRESH_S:
                out.append((st.st_mtime, st.st_size, f))
    out.sort()
    return out


def _overwrite(roots: list[Path], probe: Path, target: float) -> tuple[int, int, float, float]:
    """Delete the oldest recordings until the disk is at target % or less. Blocking.

    Returns (files deleted, bytes freed, oldest time, newest time).
    """
    deleted, freed, first, last = 0, 0, 0.0, 0.0
    for mtime, size, f in _candidates(roots, time.time()):
        u = _usage(probe)
        if u is None or u["pct"] <= target:
            break
        try:
            f.unlink()
        except OSError as ex:
            log.warning(f"Storage: could not delete {f}: {ex}")
            continue
        anycam_boxes.remove(f)
        deleted, freed = deleted + 1, freed + size
        first, last = first or mtime, mtime
    return deleted, freed, first, last


def _when(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


def _note_id(kind: str, dev: int) -> str:
    return f"anycam_storage_{kind}_{dev}"


async def _notify(note_id: str, title: str, message: str) -> None:
    await anycam_motion._ha_notify(title, message, note_id)


async def _dismiss(note_id: str) -> None:
    try:
        await anycam_motion._ha_api("POST", "services/persistent_notification/dismiss",
                                    {"notification_id": note_id})
    except (aiohttp.ClientError, asyncio.TimeoutError) as ex:
        log.warning(f"Home Assistant notification could not be removed: {ex}")


async def _check_one(dev: int, group: dict, warn: int, full: int, action: str) -> bool:
    """Warn, overwrite or stop for one disk; True when a recording may start."""
    st = _STATE.setdefault(dev, {"warned": False, "stopped": False, "overwrote": False})
    u = group["usage"]
    where = ", ".join(str(r) for r in group["roots"])
    pct = u["pct"]
    then = ("deletes the oldest recordings" if action == "overwrite"
            else "stops recording")
    if pct >= warn and not st["warned"]:
        st["warned"] = True
        log.warning(f"Storage: the disk that holds {where} is {pct:.0f}% full "
                    f"(warning limit {warn}%; at {full}% AnyCam {then})")
        await _notify(_note_id("warning", dev), f"AnyCam: storage {pct:.0f}% full",
                      f"The disk that holds the AnyCam recordings ({where}) is {pct:.0f}% "
                      f"full: {u['free'] / 1e9:.1f} GB free of {u['total'] / 1e9:.1f} GB. "
                      f"The warning limit is {warn}%. At {full}% AnyCam {then}. Change the "
                      f"limits in the AnyCam add-on's Configuration tab.")
    elif st["warned"] and pct < warn - MARGIN:
        st["warned"] = False
        log.info(f"Storage: the disk that holds {where} is {pct:.0f}% full, below the "
                 f"warning limit ({warn}%)")
        await _dismiss(_note_id("warning", dev))
    if pct >= full and action == "overwrite":
        n, freed, first, last = await asyncio.to_thread(
            _overwrite, group["roots"], u["path"], full - MARGIN)
        after = await asyncio.to_thread(_usage, u["path"])
        if n:
            log.info(f"Storage: the disk was {pct:.0f}% full (limit {full}%); deleted the "
                     f"{n} oldest recording file(s), {freed / 1e9:.2f} GB, from "
                     f"{_when(first)} to {_when(last)}; now "
                     f"{(after or u)['pct']:.0f}%")
            if not st["overwrote"]:
                st["overwrote"] = True
                await _notify(_note_id("full", dev), "AnyCam: deleting the oldest recordings",
                              f"The disk that holds the AnyCam recordings ({where}) reached "
                              f"the {full}% limit. AnyCam deletes the oldest recordings to "
                              f"keep it below {full}%.")
        pct = (after or u)["pct"]
    if pct >= full:
        if not st["stopped"]:
            st["stopped"] = True
            if action == "overwrite":
                why = ("and AnyCam has no old recordings left to delete: other files "
                       "fill the disk")
            else:
                why = "and the full-limit choice is Stop"
            log.warning(f"Storage: recording stopped: the disk that holds {where} is "
                        f"{pct:.0f}% full (limit {full}%), {why}")
            await _notify(_note_id("full", dev), "AnyCam: recording stopped",
                          f"The disk that holds the AnyCam recordings ({where}) is "
                          f"{pct:.0f}% full, at the {full}% limit, {why}. AnyCam makes no "
                          f"new recordings until the use falls below {full}%. Live view "
                          f"and motion detection go on.")
        return False
    if st["stopped"]:
        st["stopped"] = False
        log.info(f"Storage: recording allowed again: the disk that holds {where} is "
                 f"{pct:.0f}% full (limit {full}%)")
        await _dismiss(_note_id("full", dev))
    if st["overwrote"] and pct < warn - MARGIN:
        st["overwrote"] = False
    return True


async def disk_check() -> dict:
    """Check every disk that holds recordings; {st_dev: recording allowed}."""
    async with _LOCK:
        warn, full, action = limits()
        groups = await asyncio.to_thread(_groups, recording_roots())
        return {dev: await _check_one(dev, g, warn, full, action) for dev, g in groups.items()}


async def disk_recording_allowed(path: Path | str) -> bool:
    """Before a recording starts: False at the full limit, after Overwrite had its turn."""
    u = await asyncio.to_thread(_usage, Path(path))
    if u is None:
        return True
    _warn, full, _action = limits()
    if u["pct"] < full and not _STATE.get(u["dev"], {}).get("stopped"):
        return True
    async with _LOCK:
        warn, full, action = limits()
        groups = await asyncio.to_thread(_groups, recording_roots() + [Path(path)])
        group = groups.get(u["dev"])
        return True if group is None else await _check_one(u["dev"], group, warn, full, action)


def disk_status() -> dict:
    """For the Storage tab: the limits, and whether recording is stopped."""
    warn, full, action = limits()
    return {"warn_pct": warn, "full_pct": full, "full_action": action,
            "recording_stopped": any(s.get("stopped") for s in _STATE.values())}


async def disk_loop() -> None:
    """Check the disks every minute, for the life of the add-on."""
    await asyncio.sleep(FIRST_CHECK_S)
    checks = 0
    while True:
        try:
            await disk_check()
            if checks % SWEEP_EVERY == 0:
                await asyncio.to_thread(_sweep_boxes, recording_roots())
            checks += 1
        except (OSError, aiohttp.ClientError, asyncio.TimeoutError, RuntimeError) as ex:
            log.warning(f"Storage: check failed: {ex}")
        await asyncio.sleep(CHECK_S)
