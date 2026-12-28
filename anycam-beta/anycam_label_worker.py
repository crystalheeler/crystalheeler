#!/usr/bin/env python3
"""C45 (5.0.0): the object recognition process, YOLOv9 Small in ONNX Runtime.

anycam_labels.py starts this file as its own process, so the model never holds
up the add-on's event loop, its memory goes back when it exits, and a crash
here cannot stop a recording. It runs at the lowest priority on 2 threads: on a
Pi 4, 4 threads are faster but leave nothing for the cameras.

In: a JSON line, {"bytes": n, "views": [[x1, y1, x2, y2], ...]}, then n bytes of
MPEG-TS that hold one keyframe; a view is a part of the picture, in shares.
Out: a JSON line, {"found": [[class, score, x1, y1, x2, y2, view number], ...]} with
class "person", "animal" or "vehicle" and the box in shares of the whole picture,
or {"error": "..."}. No AnyCam imports.
"""
import json
import os
import subprocess
import sys

import numpy as np
from PIL import Image

MODEL_SIZE = 448                       # the picture the model takes, 448 x 448
THREADS = 2
MIN_SCORE = 0.15                       # low on purpose: anycam_labels.py needs the faint ones too
NMS_IOU = 0.6
PAD = 114                              # the grey the model was trained with around a picture
FFMPEG_TIMEOUT_S = 30
# the model's COCO classes AnyCam shows; the exact animal is not reliable, so only "animal"
CLASSES = {0: "person", 1: "vehicle", 2: "vehicle", 3: "vehicle", 5: "vehicle", 7: "vehicle",
           **{n: "animal" for n in range(14, 24)}}


def decode_picture(data: bytes) -> "np.ndarray":
    """The keyframe as a height x width x 3 picture, at the camera's full size."""
    out = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-threads", str(THREADS), "-f", "mpegts", "-i", "pipe:0",
         "-map", "0:v:0", "-frames:v", "1", "-pix_fmt", "rgb24", "-c:v", "ppm", "-f", "image2pipe", "-"],
        input=data, capture_output=True, timeout=FFMPEG_TIMEOUT_S, check=False)
    # a PPM header: P6, width and height, 255, each on its own line
    head = out.stdout.split(b"\n", 3)
    if len(head) < 4 or head[0] != b"P6":
        raise ValueError(f"no picture: {out.stderr.decode(errors='replace').strip()[-200:]}")
    width, height = map(int, head[1].split())
    return np.frombuffer(head[3], np.uint8, width * height * 3).reshape(height, width, 3)


def cut_out(pic: "np.ndarray", view: list) -> tuple["np.ndarray", tuple]:
    """A view in the model's square, and how to get back: (left, top, scale, x, y)."""
    height, width = pic.shape[:2]
    left, top = int(view[0] * width), int(view[1] * height)
    part = pic[top:max(top + 2, round(view[3] * height)), left:max(left + 2, round(view[2] * width))]
    r = min(MODEL_SIZE / part.shape[1], MODEL_SIZE / part.shape[0])
    w, h = max(2, round(part.shape[1] * r)), max(2, round(part.shape[0] * r))
    x, y = (MODEL_SIZE - w) // 2, (MODEL_SIZE - h) // 2
    square = Image.new("RGB", (MODEL_SIZE, MODEL_SIZE), (PAD, PAD, PAD))
    square.paste(Image.fromarray(part).resize((w, h), Image.Resampling.BOX if r < 1
                                              else Image.Resampling.BILINEAR), (x, y))
    return np.asarray(square), (left, top, r, x, y)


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


def finds(boxes: "np.ndarray", scores: "np.ndarray", back: tuple, size: tuple) -> list[list]:
    """The model's output for one view -> [class, score, x1, y1, x2, y2] in shares of the picture."""
    classes, best = scores.argmax(1), scores.max(1)
    ok = best >= MIN_SCORE
    boxes, classes, best = boxes[ok], classes[ok], best[ok]
    left, top, r, x, y = back
    found = []
    for i in suppress(boxes, best, classes):
        name = CLASSES.get(int(classes[i]))
        if name:
            b = ((boxes[i] - [x, y, x, y]) / r + [left, top, left, top]) / [*size, *size]
            found.append([name, round(float(best[i]), 3), *(round(float(v), 4) for v in np.clip(b, 0, 1))])
    return found


def look(session, data: bytes, views: list) -> dict:
    """The people, animals and vehicles in each view of one keyframe."""
    pic = decode_picture(data)
    found = []
    for n, view in enumerate(views):
        square, back = cut_out(pic, view)
        x = square.transpose(2, 0, 1)[None].astype(np.float32) / 255
        boxes, scores = session.run(None, {"images": x})
        found += [[*f, n] for f in finds(boxes[0], scores[0], back, (pic.shape[1], pic.shape[0]))]
    return {"found": found}


def serve() -> None:
    os.nice(19)
    import onnxruntime as ort
    options = ort.SessionOptions()
    options.intra_op_num_threads = THREADS
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    session = ort.InferenceSession(sys.argv[1], options, providers=["CPUExecutionProvider"])
    print(json.dumps({"ready": True}), flush=True)
    while line := sys.stdin.buffer.readline():
        ask = json.loads(line)
        data = sys.stdin.buffer.read(ask["bytes"])
        try:
            answer = look(session, data, ask["views"])
        except (OSError, ValueError, IndexError, subprocess.SubprocessError) as ex:
            answer = {"error": f"{type(ex).__name__}: {ex}"[:300]}
        print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    serve()
