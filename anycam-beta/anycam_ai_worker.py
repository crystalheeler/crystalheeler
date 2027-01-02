#!/usr/bin/env python3
"""C48 (5.0.0): the AI's own process: a frame and a view in, what is seen there out.

anycam_ai.py starts this file, so the model never holds up the add-on's event
loop and a crash here cannot stop a recording. It runs at the lowest priority:
recording and live view get the processor first.

    python3 anycam_ai_worker.py KIND MODEL WIDTH HEIGHT THREADS

KIND is "nanodet", "libreyolo" or "yolox"; MODEL.param and MODEL.bin are its files; width and
height, multiples of 32, are the size the model works at. Out first: {"ready":
true}. In, for each look: a JSON line {"w", "h", "view": [x1, y1, x2, y2]} and the
whole frame as raw yuv420p, w and h even, the view in shares of it. Out: a JSON
line {"found": [[class, score, x1, y1, x2, y2], ...], "ms": n}, the boxes in shares
of the VIEW, or {"error": "..."}. No AnyCam imports.

All models know the 80 COCO classes. NanoDet-Plus, LibreYOLO26 and YOLOX: Apache-2.0.
"""
import json
import os
import sys
import time

import numpy as np
from PIL import Image

MIN_SCORE = 0.20                       # anycam_tracker.KEEP_SCORE: faint finds continue a track
NMS_IOU = 0.6
# COCO's numbers in CrystalHeeler's categories of 2026-12-29. The exact animal is not
# reliable, so only "animal".
CLASSES = {0: "person",
           **{n: "vehicle" for n in (1, 2, 3, 4, 5, 7, 8)},      # bicycle, car, motorcycle, airplane, bus, truck, boat
           **{n: "animal" for n in range(14, 24)},
           **{n: "carried" for n in (24, 25, 26, 27, 28, 73)},   # backpack, umbrella, handbag, tie, suitcase, book
           **{n: "sports" for n in (29, 32, 33, 34, 35, 38)},    # frisbee, ball, kite, bat, glove, racket
           **{n: "electronics" for n in (63, 67)}}               # laptop, cell phone
WANTED = np.array(sorted(CLASSES))

BINS = 8                               # NanoDet: a side's distance is spread over 8 bins
MEAN = [103.53, 116.28, 123.675]       # blue, green, red
SCALE = [1 / 57.375, 1 / 57.12, 1 / 58.395]
PAD = 114                              # YOLOX: the grey above and below a 16:9 picture


def places(width: int, height: int, strides: tuple) -> tuple["np.ndarray", "np.ndarray"]:
    """Each place's position in the model's picture, and its grid's stride."""
    spots, steps = [], []
    for s in strides:
        ys, xs = np.mgrid[0:-(-height // s), 0:-(-width // s)]
        spots.append(np.stack([xs.ravel() * s, ys.ravel() * s], 1))
        steps.append(np.full(xs.size, s))
    return np.concatenate(spots).astype(np.float32), np.concatenate(steps).astype(np.float32)[:, None]


def suppress(boxes: "np.ndarray", scores: "np.ndarray", names: "np.ndarray") -> list[int]:
    """The best box of each object: drop those that overlap a better one of the same class."""
    order, keep = np.argsort(-scores), []
    area = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
    while len(order):
        i, rest = order[0], order[1:]
        keep.append(int(i))
        w = np.minimum(boxes[i, 2], boxes[rest, 2]) - np.maximum(boxes[i, 0], boxes[rest, 0])
        h = np.minimum(boxes[i, 3], boxes[rest, 3]) - np.maximum(boxes[i, 1], boxes[rest, 1])
        inter = np.clip(w, 0, None) * np.clip(h, 0, None)
        over = inter / np.maximum(area[i] + area[rest] - inter, 1e-6)
        order = rest[(over <= NMS_IOU) | (names[rest] != names[i])]
    return keep


def pick(boxes_of, scores: "np.ndarray", size: tuple, top: int) -> list[list]:
    """The finds, [class, score, x1, y1, x2, y2] in shares of the view.

    boxes_of(ok) gives the boxes of the places that are sure enough; size is the
    view's size in the model's picture, top where it begins.
    """
    scores = scores[:, WANTED]
    best = scores.max(1)
    ok = best >= MIN_SCORE
    if not ok.any():
        return []
    # cars and trucks in one place are one vehicle: compare by AnyCam's own classes
    names = np.array([CLASSES[int(c)] for c in WANTED[scores[ok].argmax(1)]])
    best, boxes = best[ok], boxes_of(ok)
    shares = np.clip((boxes - [0, top, 0, top]) / [*size, *size], 0, 1)
    return [[str(names[i]), round(float(best[i]), 3), *(round(float(v), 4) for v in shares[i])]
            for i in suppress(boxes, best, names)]


def cut_out(frame: bytes, w: int, h: int, view: list, size: tuple) -> "np.ndarray":
    """The view of a yuv420p frame as a bgr picture of the given (width, height)."""
    x1, x2 = (int(round(view[i] * w / 2)) * 2 for i in (0, 2))
    y1, y2 = (int(round(view[i] * h / 2)) * 2 for i in (1, 3))
    raw, luma, part = np.frombuffer(frame, np.uint8), w * h, w * h // 4
    planes = ((raw[:luma].reshape(h, w)[y1:y2, x1:x2]),
              (raw[luma:luma + part].reshape(h // 2, w // 2)[y1 // 2:y2 // 2, x1 // 2:x2 // 2]),
              (raw[luma + part:].reshape(h // 2, w // 2)[y1 // 2:y2 // 2, x1 // 2:x2 // 2]))
    way = Image.Resampling.BOX if x2 - x1 >= size[0] else Image.Resampling.BILINEAR
    y, cb, cr = (np.asarray(Image.fromarray(p).resize(size, way), np.float32) for p in planes)
    y, cb, cr = (y - 16) * 1.164, cb - 128, cr - 128          # video range, BT.601
    return np.stack([y + 2.017 * cb, y - 0.392 * cb - 0.813 * cr, y + 1.596 * cr], -1).clip(0, 255).astype(np.uint8)


class Model:
    """One model, loaded once; look() is one picture."""

    def __init__(self, kind: str, path: str, width: int, height: int, threads: int):
        import ncnn
        self.lib, self.kind, self.w, self.h = ncnn, kind, width, height
        self.net = ncnn.Net()
        self.net.opt.num_threads = threads
        self.net.opt.use_vulkan_compute = False
        if self.net.load_param(f"{path}.param") or self.net.load_model(f"{path}.bin"):
            raise SystemExit(f"could not load {path}.param and .bin")
        yolox = kind == "yolox"
        self.spots, self.steps = places(width, height, (8, 16, 32) if yolox else (8, 16, 32, 64))
        # YOLOX's height is a little more than 16:9, so the picture gets a grey edge
        self.inner = (width, round(width * 9 / 16 / 2) * 2 if yolox else height)
        self.top = (height - self.inner[1]) // 2

    def _run(self, name: str, mat: object, out: str) -> "np.ndarray":
        run = self.net.create_extractor()
        run.input(name, mat)
        failed, answer = run.extract(out)
        if failed:
            raise RuntimeError(f"the model answered {failed}")
        return np.array(answer)

    def nanodet(self, picture: "np.ndarray") -> list[list]:
        mat = self.lib.Mat.from_pixels(picture.tobytes(), self.lib.Mat.PixelType.PIXEL_BGR, self.w, self.h)
        mat.substract_mean_normalize(MEAN, SCALE)
        out = self._run("data", mat, "output")

        def boxes(ok: "np.ndarray") -> "np.ndarray":
            sides = out[ok, 80:].reshape(-1, 4, BINS)
            sides = np.exp(sides - sides.max(-1, keepdims=True))
            sides = (sides / sides.sum(-1, keepdims=True) * np.arange(BINS)).sum(-1) * self.steps[ok]
            return np.concatenate([self.spots[ok] - sides[:, :2], self.spots[ok] + sides[:, 2:]], 1)
        return pick(boxes, out[:, :80], self.inner, self.top)

    def libreyolo(self, picture: "np.ndarray") -> list[list]:
        """5.0.0-rc18: red, green, blue from 0 to 1 in; a box in pixels and 80 scores for each place out."""
        x = np.ascontiguousarray(picture[:, :, ::-1].transpose(2, 0, 1), np.float32) / 255
        # clone: ncnn does not keep numpy's memory alive until the answer is read
        out = self._run("data", self.lib.Mat(x).clone(), "output")
        return pick(lambda ok: out[ok, :4], out[:, 4:], self.inner, self.top)

    def yolox(self, picture: "np.ndarray") -> list[list]:
        whole = np.full((self.h, self.w, 3), PAD, np.uint8)
        whole[self.top:self.top + self.inner[1]] = picture
        c = whole.transpose(2, 0, 1).astype(np.float32)
        # the model's first step takes every other pixel, as 4 pictures of half the size
        mat = self.lib.Mat(np.concatenate([c[:, 0::2, 0::2], c[:, 1::2, 0::2],
                                           c[:, 0::2, 1::2], c[:, 1::2, 1::2]]).copy())
        out = self._run("in0", mat, "out0")

        def boxes(ok: "np.ndarray") -> "np.ndarray":
            mid = out[ok, :2] * self.steps[ok] + self.spots[ok]
            half = np.exp(np.minimum(out[ok, 2:4], 10)) * self.steps[ok] / 2
            return np.concatenate([mid - half, mid + half], 1)
        return pick(boxes, out[:, 5:] * out[:, 4:5], self.inner, self.top)

    def look(self, frame: bytes, w: int, h: int, view: list) -> list[list]:
        return getattr(self, self.kind)(cut_out(frame, w, h, view, self.inner))


def serve(kind: str, path: str, width: int, height: int, threads: int) -> None:
    os.nice(19)
    model = Model(kind, path, width, height, threads)
    model.look(bytes(64 * 64 * 3 // 2), 64, 64, [0, 0, 1, 1])       # the first one is slow
    print(json.dumps({"ready": True}), flush=True)
    while line := sys.stdin.buffer.readline():
        job = json.loads(line)
        w, h = job["w"], job["h"]
        frame = sys.stdin.buffer.read(w * h * 3 // 2)
        began = time.monotonic()
        try:
            answer = {"found": model.look(frame, w, h, job["view"]),
                      "ms": round((time.monotonic() - began) * 1000)}
        except (ValueError, IndexError, RuntimeError) as ex:
            answer = {"error": f"{type(ex).__name__}: {ex}"[:300]}
        print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    serve(sys.argv[1], sys.argv[2], *map(int, sys.argv[3:6]))
