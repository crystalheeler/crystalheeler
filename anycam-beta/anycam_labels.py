"""C45 (5.0.0): Person, Animal and Vehicle labels on finished recordings.

CrystalHeeler, 2026-12-28: YOLOv9 Small on the Pi itself, for saved recordings,
with the labels at the end of the file name, comma-separated:

    Porch-20261228-101500-person.mp4
    Porch-20261228-101500-part02-animal,person.mp4

Each finished file waits in line for one separate process
(anycam_label_worker.py), so labels never slow a recording down; after a busy
time they catch up. The recording is always kept: with nothing found, or when
anything fails, the file keeps its name. Remote Storage and Home Assistant's
recording_saved event wait until the names are final, so no upload or link
points to an old name. A finished recording waits at most MAX_WAIT_S.

This file imports anycam_motion and anycam_upload, so they must not import it
back: anycam_motion takes labels_recording_saved through NEEDS.
"""
import asyncio
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

from anycam_host import H
import anycam_motion
import anycam_upload
import anycam_zones

log = logging.getLogger("anycam")

# Taken from camera_discovery.py at start-up (anycam_host.bind).
NEEDS = ('CFG_LABELS', 'DATA_DIR', 'ha_event')

MODEL = Path("/models/yolov9s_448.onnx")
WORKER = Path(__file__).with_name("anycam_label_worker.py")
MAX_WAIT_S = 900.0        # a finished recording goes on without labels after this long
FILE_TIMEOUT_S = 180.0    # one file takes about 10 s on a Pi 4
START_TIMEOUT_S = 120.0
IDLE_S = 60.0             # the process ends, and gives its memory back, after this long without work
RETRY_S = 600.0           # after the process failed, the next try
LOOK_AHEAD_S = 10.0       # how often a recording in progress is checked for finished parts
HOT_C = 75.0              # a Pi 4 slows itself down at 80
MIN_SCORE = 0.40          # how sure the model must be for a label
PARKED_IOU = 0.5
THERMAL = Path("/sys/class/thermal/thermal_zone0/temp")

# Oldest first: {"camera_id", "base", "finished", "since", "files": {path: labels, None = not looked at}}
_LINE: list[dict] = []
_WORKER: dict = {"proc": None, "used": 0.0, "retry_at": 0.0}
_WAKE: asyncio.Event | None = None


# ── names ────────────────────────────────────────────────────────────────────
def labels_in(name: str) -> list[str]:
    """The labels at the end of a recording's file name."""
    m = anycam_zones.REC_LABELS.search(Path(name).stem)
    return m.group(1).split(",") if m else []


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
        log.warning(f"Labels: could not rename {path.name}: {ex}")
        return path
    return new


def _iou(a: list, b: list) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    return w * h / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - w * h)


def choose_labels(answer: dict) -> list[str]:
    """The labels for a file. A vehicle in the same place in every picture is parked.

    The model is a little less sure of a parked car in one picture than in the
    next, so a faint match (below MIN_SCORE) counts as the same car.
    """
    found, pictures = answer.get("found") or [], answer.get("pictures") or 0
    out = set()
    for kind, score, *box, pic in found:
        if score < MIN_SCORE:
            continue
        if kind == "vehicle" and all(
                any(o[0] == kind and o[-1] == n and _iou(o[2:6], box) > PARKED_IOU for o in found)
                for n in range(pictures) if n != pic):
            continue
        out.add(kind)
    return sorted(out)


# ── the line of files ────────────────────────────────────────────────────────
def _file() -> Path:
    return DATA_DIR / "label_queue.json"


def _save() -> None:
    """Keep the finished recordings, so that a restart does not lose an upload."""
    try:
        tmp = _file().with_suffix(".tmp")
        tmp.write_text(json.dumps([e for e in _LINE if e["finished"]]), encoding="utf-8")
        tmp.replace(_file())
    except OSError as ex:
        log.warning(f"Labels: could not save the waiting recordings: {ex}")


def labels_load() -> None:
    """Take up the recordings that waited when AnyCam stopped (start-up)."""
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
        _LINE.extend({"camera_id": str(e["camera_id"]), "base": str(e["base"]), "finished": True,
                      "since": float(e["since"]), "files": dict(e["files"])} for e in data)
    except FileNotFoundError:
        return
    except (OSError, ValueError, KeyError, TypeError) as ex:
        log.warning(f"Labels: could not read {_file()}: {ex}")
    if _LINE:
        log.info(f"Labels: {len(_LINE)} recording(s) waited for labels at the last stop")


def available() -> bool:
    return CFG_LABELS and MODEL.exists() and time.monotonic() >= _WORKER["retry_at"]


def _release(event: dict) -> None:
    """The names are final: upload the files and tell Home Assistant."""
    files = {Path(p): v or [] for p, v in event["files"].items() if Path(p).exists()}
    if not files:
        return
    anycam_upload.enqueue(event["camera_id"], list(files))
    ha_event(event["camera_id"], "recording_saved",
             {"files": list(files), "labels": sorted({x for v in files.values() for x in v})})


def labels_recording_saved(camera_id: str, base: str, parts: list[Path]) -> None:
    """A recording has ended (called by the recorder with its files, in order)."""
    event = next((e for e in _LINE if e["base"] == base and not e["finished"]), None)
    looked = event["files"] if event else {}
    if event:
        _LINE.remove(event)
    if not parts:
        return
    # a part looked at during the recording keeps its result, here or in its name
    files = {str(p): looked.get(str(p)) if looked.get(str(p)) is not None else labels_in(p.name) or None
             for p in parts}
    event = {"camera_id": camera_id, "base": base, "finished": True, "since": time.time(), "files": files}
    if not available():
        _release(event)
        return
    _LINE.append(event)
    _save()
    if _WAKE is not None:
        _WAKE.set()


def waiting_files() -> set[str]:
    """Files that Overwrite must not delete yet: they can still wait for an upload."""
    return {p for e in list(_LINE) for p in list(e["files"]) if anycam_upload.target_for(e["camera_id"])}


def _look_ahead() -> None:
    """Line up the finished parts of recordings in progress: all but the newest."""
    for camera_id, ms in list(anycam_motion._MOTION.items()):
        base, clip = ms.get("clip_base"), ms.get("clip_path")
        if not (ms.get("recording") and base and clip):
            continue
        done = sorted(Path(clip).parent.glob(f"{base}-part*.mp4"))[:-1]
        if not done:
            continue
        event = next((e for e in _LINE if e["base"] == base), None)
        if event is None:
            event = {"camera_id": camera_id, "base": base, "finished": False,
                     "since": time.time(), "files": {}}
            _LINE.append(event)
        for p in done:
            event["files"].setdefault(str(p), labels_in(p.name) or None)


def _next() -> tuple[dict, str] | None:
    """The next file to look at: ended recordings first, then the oldest."""
    for event in sorted(_LINE, key=lambda e: not e["finished"]):
        for path, labels in event["files"].items():
            if labels is None:
                return event, path
    return None


# ── the recognition process ──────────────────────────────────────────────────
async def _start() -> asyncio.subprocess.Process:
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(WORKER), str(MODEL), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    _WORKER["proc"] = proc
    began = time.monotonic()
    line = await asyncio.wait_for(proc.stdout.readline(), START_TIMEOUT_S)
    if not json.loads(line or b"{}").get("ready"):
        raise RuntimeError("the recognition process did not start; see the lines above")
    log.info(f"Labels: recognition started in {time.monotonic() - began:.1f} s (pid {proc.pid})")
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


async def _ask(path: str) -> dict:
    """What the model sees in one file; {} when it could not look."""
    try:
        proc = _WORKER["proc"]
        if proc is None or proc.returncode is not None:
            proc = await _start()
        proc.stdin.write(json.dumps({"path": path}).encode() + b"\n")
        await proc.stdin.drain()
        answer = json.loads(await asyncio.wait_for(proc.stdout.readline(), FILE_TIMEOUT_S))
        _WORKER["used"] = time.monotonic()
    except (OSError, ValueError, RuntimeError, asyncio.TimeoutError) as ex:
        await _stop()
        _WORKER["retry_at"] = time.monotonic() + RETRY_S
        log.warning(f"Labels: recognition failed on {Path(path).name}: {type(ex).__name__} {ex}; "
                    f"no labels for {RETRY_S / 60:.0f} minutes, then it tries again")
        return {}
    if answer.get("error"):
        log.warning(f"Labels: could not look at {Path(path).name}: {answer['error']}")
    return answer


def _too_hot() -> float | None:
    try:
        temp = int(THERMAL.read_text().strip()) / 1000
    except (OSError, ValueError):
        return None
    return temp if temp >= HOT_C else None


async def _label(event: dict, path: str) -> None:
    """Look at one file and put the labels in its name."""
    name, waited, hot = Path(path).name, time.time() - event["since"], _too_hot()
    labels: list[str] = []
    new = Path(path)
    if not new.exists():
        event["files"].pop(path, None)
        return
    if event["finished"] and waited > MAX_WAIT_S:
        log.warning(f"Labels: {name} waited {waited / 60:.0f} minutes, saved without labels")
    elif hot is not None:
        log.warning(f"Labels: {name} saved without labels, the processor is at {hot:.0f} °C")
    elif available():
        began = time.monotonic()
        labels = choose_labels(await _ask(path))
        new = _rename(new, labels)
        log.info(f"Labels [{event['camera_id']}]: {new.name}: {', '.join(labels) or 'nothing found'} "
                 f"({time.monotonic() - began:.1f} s, {waited:.0f} s in line)")
    # The recording can have ended meanwhile: labels_recording_saved then put a
    # new entry with this file in the line.
    for e in _LINE:
        if path in e["files"]:
            e["files"] = {(str(new) if p == path else p): (labels if p == path else v)
                          for p, v in e["files"].items()}


async def label_step() -> bool:
    """Look at one file, and let go of the recordings that are done. True when it did something."""
    if CFG_LABELS:
        await asyncio.to_thread(_look_ahead)
    job = _next()
    if job:
        await _label(*job)
    done = [e for e in _LINE if e["finished"] and None not in e["files"].values()]
    for event in done:
        _LINE.remove(event)
        _release(event)
    if job or done:
        _save()
    return bool(job or done)


async def label_loop() -> None:
    """Label the recordings, one file at a time, for as long as AnyCam runs."""
    global _WAKE
    _WAKE = asyncio.Event()
    if not CFG_LABELS:
        log.info("Labels: off (Label Recordings in the Configuration tab)")
    elif not MODEL.exists():
        log.warning(f"Labels: {MODEL} is missing, so recordings get no labels")
    else:
        log.info(f"Labels: on, YOLOv9 Small, {os.path.getsize(MODEL) / 1e6:.0f} MB")
    while True:
        _WAKE.clear()
        try:
            if await label_step():
                continue
            if _WORKER["proc"] is not None and time.monotonic() - _WORKER["used"] > IDLE_S:
                await _stop()
                log.info("Labels: nothing to do, recognition stopped")
        except asyncio.CancelledError:
            await _stop()
            raise
        except Exception as ex:       # keep the loop alive: uploads wait for it
            log.warning(f"Labels: {type(ex).__name__}: {ex}")
        try:
            await asyncio.wait_for(_WAKE.wait(), timeout=LOOK_AHEAD_S)
        except asyncio.TimeoutError:
            pass
