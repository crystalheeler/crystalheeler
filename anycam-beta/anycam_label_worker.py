#!/usr/bin/env python3
"""C45 (5.0.0): the object recognition process, YOLOv9 Small in ONNX Runtime.

anycam_labels.py starts this file as its own process, so the model never holds
up the add-on's event loop, its memory goes back when it exits, and a crash
here cannot stop a recording. It runs at the lowest priority on 2 threads: on a
Pi 4, 4 threads are faster but leave nothing for the cameras.

One JSON line in, {"path": "/media/.../file.mp4"}; one JSON line out,
{"path": ..., "pictures": 4, "found": [[class, score, x1, y1, x2, y2, picture], ...]}
with class "person", "animal" or "vehicle" and the box in shares of the picture, or
{"path": ..., "error": "..."}. No AnyCam imports.
"""
import json
import os
import subprocess
import sys

import numpy as np

MODEL_SIZE = 448                       # the picture the model takes, 448 x 448
THREADS = 2
PLACES = (0.15, 0.40, 0.60, 0.85)      # the pictures taken from a file, as shares of its length
MIN_SCORE = 0.15                       # low on purpose: anycam_labels.py needs the faint ones too
NMS_IOU = 0.6
PAD = 114                              # the grey the model was trained with around a picture
FFMPEG_TIMEOUT_S = 60
# the model's COCO classes AnyCam shows; the exact animal is not reliable, so only "animal"
CLASSES = {0: "person", 1: "vehicle", 2: "vehicle", 3: "vehicle", 5: "vehicle", 7: "vehicle",
           **{n: "animal" for n in range(14, 24)}}


def probe(path: str) -> tuple[float, int, int]:
    """Length in seconds, width and height of a recording."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height:format=duration", "-of", "json", path],
        capture_output=True, timeout=FFMPEG_TIMEOUT_S, check=True).stdout
    data = json.loads(out)
    stream = data["streams"][0]
    return float(data["format"].get("duration") or 0), int(stream["width"]), int(stream["height"])


def fit(width: int, height: int) -> tuple[int, int, int, int]:
    """The picture's size and offset inside the model's square."""
    r = min(MODEL_SIZE / width, MODEL_SIZE / height)
    w, h = max(2, round(width * r)), max(2, round(height * r))
    return w, h, (MODEL_SIZE - w) // 2, (MODEL_SIZE - h) // 2


def picture(path: str, at: float, box: tuple[int, int, int, int]) -> "np.ndarray | None":
    """One picture of the file in the model's square, or None."""
    w, h, x, y = box
    raw = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-threads", str(THREADS), "-ss", f"{at:.2f}",
         "-i", path, "-frames:v", "1", "-vf", f"scale={w}:{h}:flags=area",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True, timeout=FFMPEG_TIMEOUT_S, check=False).stdout
    if len(raw) != w * h * 3:
        return None
    square = np.full((MODEL_SIZE, MODEL_SIZE, 3), PAD, np.uint8)
    square[y:y + h, x:x + w] = np.frombuffer(raw, np.uint8).reshape(h, w, 3)
    return square


def suppress(boxes: "np.ndarray", scores: "np.ndarray", classes: "np.ndarray") -> list[int]:
    """Keep the best of boxes of one class that lie on top of each other."""
    area = np.prod(boxes[:, 2:] - boxes[:, :2], axis=1)
    order, keep = np.argsort(-scores), []
    while len(order):
        i, rest = order[0], order[1:]
        keep.append(int(i))
        size = np.clip(np.minimum(boxes[i, 2:], boxes[rest, 2:])
                       - np.maximum(boxes[i, :2], boxes[rest, :2]), 0, None)
        inter = size[:, 0] * size[:, 1]
        iou = inter / (area[i] + area[rest] - inter + 1e-9)
        order = rest[(iou < NMS_IOU) | (classes[rest] != classes[i])]
    return keep


def decode(boxes: "np.ndarray", scores: "np.ndarray", box: tuple[int, int, int, int]) -> list[list]:
    """The model's output for one picture -> [class, score, x1, y1, x2, y2] in shares."""
    classes, best = scores.argmax(1), scores.max(1)
    ok = best >= MIN_SCORE
    boxes, classes, best = boxes[ok], classes[ok], best[ok]
    w, h, x, y = box
    found = []
    for i in suppress(boxes, best, classes):
        name = CLASSES.get(int(classes[i]))
        if name:
            b = (boxes[i] - [x, y, x, y]) / [w, h, w, h]
            found.append([name, round(float(best[i]), 3), *(round(float(v), 4) for v in np.clip(b, 0, 1))])
    return found


def look(session, path: str) -> dict:
    """The people, animals and vehicles in a few pictures of one recording."""
    length, width, height = probe(path)
    box = fit(width, height)
    found, pictures = [], 0
    for place in PLACES:
        pic = picture(path, max(0.0, min(length * place, length - 0.5)), box)
        if pic is None:
            continue
        x = pic.transpose(2, 0, 1)[None].astype(np.float32) / 255
        boxes, scores = session.run(None, {"images": x})
        found += [[*f, pictures] for f in decode(boxes[0], scores[0], box)]
        pictures += 1
    return {"path": path, "pictures": pictures, "found": found}


def serve() -> None:
    os.nice(19)
    import onnxruntime as ort
    options = ort.SessionOptions()
    options.intra_op_num_threads = THREADS
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    session = ort.InferenceSession(sys.argv[1], options, providers=["CPUExecutionProvider"])
    print(json.dumps({"ready": True}), flush=True)
    for line in sys.stdin:
        path = json.loads(line)["path"]
        try:
            answer = look(session, path)
        except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as ex:
            answer = {"path": path, "error": f"{type(ex).__name__}: {ex}"[:300]}
        print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    serve()
