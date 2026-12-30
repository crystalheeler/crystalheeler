"""5.0.0-rc10 (C51): where the AI saw something in a recording, for the player.

CrystalHeeler, 2026-12-30: one small file beside each video, named after it
(<recording>.boxes.json). It is renamed, moved, uploaded and deleted with the
video; one whose video was deleted outside AnyCam is removed by sweep(), which
anycam_disk calls. The video itself is never changed.

    {"anycam_boxes": 1, "objects": [{"kind": "person", "finds":
        [[seconds into the video, how sure, x1, y1, x2, y2, 1 = it counted], ...]}]}

Boxes are in shares of the picture. A recording without this file was made
before 5.0.0-rc10 or not looked at. No AnyCam imports; every function blocks for
a moment.
"""
import json
import logging
import struct
import time
from pathlib import Path

log = logging.getLogger("anycam")

TAIL = ".boxes.json"
MARK = '{"anycam_boxes":'
VIDEO = (".mp4", ".mkv")
ORPHAN_S = 120.0          # a box file this young may still wait for its video's new name


def path_of(video: Path) -> Path:
    return video.with_name(video.stem + TAIL)


def write(video: Path, objects: list[dict]) -> None:
    """Save what was seen in this video. A failure costs the boxes, never the recording."""
    try:
        path_of(video).write_text(MARK + "1," + json.dumps({"objects": objects}, separators=(",", ":"))[1:],
                                  encoding="utf-8")
    except OSError as ex:
        log.warning(f"Boxes: could not save those of {video.name}: {ex}")


def follow(old: Path, new: Path) -> None:
    """The video got another name or folder: its box file goes with it."""
    have = path_of(old)
    try:
        if have.is_file():
            if have.parent.stat().st_dev == new.parent.stat().st_dev:
                have.replace(path_of(new))
            else:
                path_of(new).write_bytes(have.read_bytes())
                have.unlink()
    except OSError as ex:
        log.warning(f"Boxes: could not take {have.name} along: {ex}")


def remove(video: Path) -> None:
    """The video was deleted."""
    try:
        path_of(video).unlink(missing_ok=True)
    except OSError as ex:
        log.warning(f"Boxes: could not delete {path_of(video).name}: {ex}")


def sweep(folders: list[Path]) -> int:
    """Delete box files whose video is gone; how many. Only files AnyCam wrote."""
    gone = 0
    for folder in folders:
        try:
            names = {f.name for f in folder.iterdir()}
            for name in names:
                stem = name[:-len(TAIL)]
                if not name.endswith(TAIL) or any(stem + v in names for v in VIDEO):
                    continue
                f = folder / name
                with open(f, encoding="utf-8", errors="replace") as fh:
                    ours = fh.read(len(MARK)) == MARK
                # its video may have been renamed since the folder was read
                if ours and time.time() - f.stat().st_mtime >= ORPHAN_S \
                        and not any((folder / (stem + v)).exists() for v in VIDEO):
                    f.unlink()
                    gone += 1
        except OSError as ex:
            log.debug(f"Boxes: {folder}: {ex}")
    if gone:
        log.info(f"Storage: {gone} box file(s) deleted, their recordings are gone")
    return gone


def video_seconds(video: Path) -> float | None:
    """The length of an MP4, from its header."""
    try:
        with open(video, "rb") as fh:
            end = video.stat().st_size
            while fh.tell() + 8 <= end:
                at = fh.tell()
                size, kind = struct.unpack(">I4s", fh.read(8))
                if size == 1:
                    size = struct.unpack(">Q", fh.read(8))[0]
                if kind == b"moov":
                    continue                  # look inside it
                if kind == b"mvhd":
                    if fh.read(4)[0] == 1:
                        fh.seek(16, 1)
                        scale, length = struct.unpack(">IQ", fh.read(12))
                    else:
                        fh.seek(8, 1)
                        scale, length = struct.unpack(">II", fh.read(8))
                    return length / scale if scale else None
                if size < 8:
                    return None
                fh.seek(at + size)
    except (OSError, struct.error, IndexError):
        pass
    return None


def objects_in(tracks: list[tuple], start: float, end: float) -> list[dict]:
    """The part of what was seen that lies in one file. tracks: (kind, [[t, score, box, counted], ...])."""
    out = []
    for kind, finds in tracks:
        here = [[round(t - start, 2), round(score, 2), *(round(v, 4) for v in box), int(counted)]
                for t, score, box, counted in finds if start - 0.2 <= t <= end + 0.2]
        if here:
            out.append({"kind": kind, "finds": here})
    return out
