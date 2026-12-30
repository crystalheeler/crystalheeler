"""C48 (5.0.0): follows what the AI finds from one frame it looked at to the next.

Used by anycam_ai.py. A find is one box in one frame; a track is one person,
animal or vehicle over time. No AnyCam imports and no I/O, so the tests feed it
boxes directly. Boxes are [x1, y1, x2, y2] in shares of the picture, times are
seconds on any steady clock.

5.0.0-rc12 (CrystalHeeler, 2026-12-30): "the main thing is movement. ANY movement."
Something found as sure as its kind needs, where the picture changed, has moved;
then it is followed until it is gone. No distance, no size, no second look.
"""
import itertools

from PIL import Image, ImageChops, ImageStat

NEW_SCORE = 0.40          # a find this sure begins a track, unless its kind has its own number
KEEP_SCORE = 0.20         # a fainter one can only go on a track that is there ...
FAINT_S = 2.0             # ... this long after the last sure find, and then only on the place of that one
FAINT_IOU = 0.5           # ... and when the boxes overlap this much
LOST_S = 2.0              # a track that never moved and is not found for this long is over ...
REMEMBER_S = 60.0         # ... one that moved is remembered: found there again, it need not move again
SAME_IOU = 0.15           # a sure find on the place the track is expected at is the same object ...
NEAR = 1.2                # ... and so is one this many box sizes away, of about the same size,
SIZE_RATIO = 2.5          # ... within FAINT_S
OTHER_IOU = 0.4           # a car stays a car: another kind on the same place needs this overlap
SPEED_SMOOTH = 0.5
MAX_TRACKS = 30

SCENE = (320, 160)        # the pictures compared, in grey
SCENE_S = 10.0            # with those of the last so many seconds ...
SCENE_GAP_S = 0.9         # ... about one a second of them, and the one before
SCENE_DELTA = 14          # of 255: a cell this much brighter or darker has changed ...
SCENE_SHARE = 0.15        # ... and an object moved when this share of its box has ...
SCENE_MIN = 3             # ... and at least so many cells
COVER_S = 0.8             # another object covers a place this long before and after it was found there ...
COVER_ROOM = 0.03         # ... and this much around it (its shadow, a loose box)
COVER_LEFT = 0.3          # with less than this share of a box uncovered, nobody can say if it moved
# 5.0.0-rc13: a camera that adjusts its brightness changes dark and light places by different
# amounts. How much each did is measured on a sample of the picture and taken out first.
TONE_SAMPLE = (80, 40)    # every fourth cell each way
TONE_STEP = 8             # places as bright as each other within this many of 255 go together ...
TONE_MIN = 10             # ... and count from so many of the sample
TONE_UNEVEN = 3.0         # so far (of 255) from one change for all, on average, is a camera that adjusts


def _size(b: list) -> float:
    return max(1e-6, (b[2] - b[0]) * (b[3] - b[1])) ** 0.5


def _mid(b: list) -> tuple[float, float]:
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


def _far(p: tuple, q: tuple) -> float:
    return ((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2) ** 0.5


def iou(a: list, b: list) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    return w * h / (_size(a) ** 2 + _size(b) ** 2 - w * h)


def _edges(small: Image.Image) -> tuple[Image.Image, Image.Image]:
    """The darkest and the lightest of each cell and the eight around it: an edge may shift by one cell."""
    w, h = small.size
    wide = Image.new("L", (w + 2, h + 2))
    wide.paste(small.resize((w + 2, h + 2), Image.Resampling.NEAREST, (0, 0, w, h)))
    wide.paste(small, (1, 1))
    out = []
    for pick in (ImageChops.darker, ImageChops.lighter):
        row = pick(pick(wide.crop((0, 0, w, h + 2)), wide.crop((1, 0, w + 1, h + 2))), wide.crop((2, 0, w + 2, h + 2)))
        out.append(pick(pick(row.crop((0, 0, w, h)), row.crop((0, 1, w, h + 1))), row.crop((0, 2, w, h + 2))))
    return out[0], out[1]


def tone_curve(old: bytes, new: bytes, free: bytes | None = None) -> list[int]:
    """For each brightness in the old sample its usual brightness in the new one."""
    groups: list[list] = [[] for _ in range(0, 256, TONE_STEP)]
    if free is None:
        for a, b in zip(old, new):
            groups[a // TONE_STEP].append(b)
    else:
        for a, b, f in zip(old, new, free):
            if f:
                groups[a // TONE_STEP].append(b)
    points, least = [], 0
    for n, found in enumerate(groups):
        if len(found) >= TONE_MIN:
            found.sort()
            least = max(least, found[len(found) // 2])       # what was lighter stays lighter
            points.append((n * TONE_STEP + TONE_STEP // 2, least))
    if not points:
        return list(range(256))
    curve = []
    for v in range(256):
        right = next((i for i, p in enumerate(points) if p[0] >= v), len(points))
        if right in (0, len(points)):
            at, to = points[min(right, len(points) - 1)]
            y = v + to - at
        else:
            (x0, y0), (x1, y1) = points[right - 1], points[right]
            y = y0 + (y1 - y0) * (v - x0) / (x1 - x0)
        curve.append(min(255, max(0, round(y))))
    return curve


class Scene:
    """The last pictures of one camera, or those of a file: did the picture change where an object is?"""

    def __init__(self, keep: float = SCENE_S):
        self.pics: list[tuple] = []           # (time, picture, its middle brightness, darkest and lightest around each cell, sample)
        self.last: tuple | None = None        # the one before the newest, when it is not in pics
        self.keep = keep
        self.tones: dict = {}                 # the brightness curves worked out for the picture of now
        self.at = -1                          # the picture that is looked at now; a file goes through them

    def add(self, t: float, grey: Image.Image) -> None:
        small = grey.resize(SCENE, Image.Resampling.BOX)
        # keep the newest and, before it, about one a second
        if len(self.pics) >= 2 and self.pics[-1][0] - self.pics[-2][0] < SCENE_GAP_S:
            before = self.pics.pop()
            self.last = before
        else:
            self.last = None
        self.pics.append((t, small, ImageStat.Stat(small).median[0], *_edges(small),
                          small.resize(TONE_SAMPLE, Image.Resampling.NEAREST).tobytes()))
        self.pics = [p for p in self.pics if t - p[0] <= self.keep]

    def changed(self, box: list, covers=None) -> bool:
        """Is this place different in the picture of now than in another one of about the same time?

        covers(time) names the boxes of other objects then: what is behind them is not compared.
        """
        if not self.pics:
            return False
        now = self.pics[self.at]
        others = [p for p in self.pics if p is not now and abs(p[0] - now[0]) <= SCENE_S]
        if self.at == -1 and self.last is not None:
            others.append(self.last)
        here = covers(now[0]) if covers else []
        return any(self._differs(now, p, box, here + covers(p[0]) if covers else []) for p in others)

    def _differs(self, new: tuple, old: tuple, box: list, covered: list) -> bool:
        place = _cells(box)
        mask, free, shift = None, None, old[2] - new[2]
        size = (place[2] - place[0]) * (place[3] - place[1])
        if covered:
            free = Image.new("L", SCENE, 255)
            for c in covered:
                free.paste(0, _cells(c))
            mask = free.crop(place)
            if mask.histogram()[255] < COVER_LEFT * size:
                return False
            if free.histogram()[255] >= COVER_LEFT * SCENE[0] * SCENE[1]:
                shift = ImageStat.Stat(old[1], free).median[0] - ImageStat.Stat(new[1], free).median[0]
            else:
                free = None                   # too little is left to measure the brightness on
        here = new[1].crop(place)
        marks = ImageChops.subtract(here, old[1].crop(place), 1, 128 + shift).histogram(mask)
        least = max(SCENE_MIN, SCENE_SHARE * sum(marks))
        if sum(marks[:128 - SCENE_DELTA]) + sum(marks[128 + SCENE_DELTA + 1:]) < least:
            return False                      # the quick look; most of the time it is enough
        curve, uneven = self._tone(new, old, free, shift)
        if uneven < TONE_UNEVEN:
            return True                       # the light is the same: this is movement, however little
        dark = ImageChops.subtract(old[3].crop(place).point(curve), here).histogram(mask)
        light = ImageChops.subtract(here, old[4].crop(place).point(curve)).histogram(mask)
        return sum(dark[SCENE_DELTA + 1:]) + sum(light[SCENE_DELTA + 1:]) >= least

    def _tone(self, new: tuple, old: tuple, free: Image.Image | None, shift: float) -> tuple[list[int], float]:
        """How bright each brightness of the old picture is in the new one, from the places that are free, and how
        far that is from one change (shift) for all."""
        if self.tones.get("of") is not new:
            self.tones = {"of": new}
        sample = free.resize(TONE_SAMPLE, Image.Resampling.NEAREST).tobytes() if free else None
        key = (old[0], sample)
        if key not in self.tones:
            curve = tone_curve(old[5], new[5], sample)
            seen = [v for v, f in zip(old[5], sample) if f] if sample else old[5]
            self.tones[key] = curve, sum(abs(curve[v] - v + shift) for v in seen) / max(1, len(seen))
        return self.tones[key]


def _cells(box: list) -> tuple[int, int, int, int]:
    w, h = SCENE
    x, y = min(w - 1, max(0, int(box[0] * w))), min(h - 1, max(0, int(box[1] * h)))
    return x, y, max(x + 1, min(w, round(box[2] * w))), max(y + 1, min(h, round(box[3] * h)))


class Track:
    """One object. `moved_at` is when it was last seen to move; None: it never has."""

    def __init__(self, number: int, t: float, kind: str, score: float, box: list):
        self.id, self.seen, self.box = number, t, box
        self.score, self.best, self.hits = score, score, 1
        self.sure_at, self.sure_box = t, box  # the last find as sure as its kind needs
        self.shown = t                        # when `box` was true; later faint finds only say it is there
        self.votes = {kind: score}
        self.speed = (0.0, 0.0)
        self.moved_at: float | None = None
        self.trail = [(t, box)]               # where it was in the last seconds
        self.log: list[list] = []             # what the player draws: [time, score, box, it counted]

    @property
    def kind(self) -> str:
        """What it was taken for most, weighed by how sure the model was."""
        return max(self.votes, key=self.votes.get)

    def expected(self, t: float) -> list:
        """The box where the object should be at time t, going on as it went."""
        dt = min(t - self.shown, 1.0)
        dx, dy = self.speed[0] * dt, self.speed[1] * dt
        return [self.box[0] + dx, self.box[1] + dy, self.box[2] + dx, self.box[3] + dy]

    def fits(self, t: float, kind: str, sure: bool, box: list) -> float | None:
        """How well a find goes on this track, best first; None: it is something else."""
        late = t - self.sure_at > FAINT_S
        there = self.sure_box if late else self.expected(t)
        over = iou(there, box) if late else max(iou(there, box), iou(self.box, box))
        small, large = sorted((_size(there), _size(box)))
        away = _far(_mid(there), _mid(box))
        if not sure:
            return over - 0.2 * away / large if kind == self.kind and over >= FAINT_IOU else None
        if over < SAME_IOU and (late or away > NEAR * large or large > SIZE_RATIO * small):
            return None
        if kind != self.kind and over < OTHER_IOU:
            return None
        return 1.0 + over - 0.2 * away / large - 0.2 * (kind != self.kind)

    def found(self, t: float, kind: str, score: float, sure: bool, box: list) -> None:
        """One more find of it."""
        self.seen, self.score, self.hits = t, score, self.hits + 1
        if not sure and t - self.sure_at > FAINT_S:
            return                            # it is still there; where exactly is a guess
        dt = max(t - self.shown, 0.02)
        (ax, ay), (bx, by) = _mid(self.box), _mid(box)
        step = ((bx - ax) / dt, (by - ay) / dt)
        self.speed = step if len(self.trail) < 2 else tuple(
            SPEED_SMOOTH * new + (1 - SPEED_SMOOTH) * old for new, old in zip(step, self.speed))
        self.box, self.shown = box, t
        self.trail = [p for p in self.trail if t - p[0] <= SCENE_S + COVER_S] + [(t, box)]
        if sure:
            self.sure_at, self.sure_box, self.best = t, box, max(score, self.best)
            self.votes[kind] = self.votes.get(kind, 0.0) + score


class Tracker:
    """The objects of one camera. start: how sure a find of each kind must be to begin a track."""

    def __init__(self, start: dict | None = None, known: list | None = None):
        self.start = start or {}
        self.tracks: list[Track] = known or []    # objects remembered from just before
        self._numbers = itertools.count(1 + max((k.id for k in self.tracks), default=0))
        self.gap = 0.15                       # seconds between two looks, measured

    def pace(self, gap: float) -> None:
        """How far apart the looks are: with fewer looks, objects are waited for longer."""
        self.gap = gap

    def update(self, t: float, finds: list[list], scene: Scene | None = None) -> list[Track]:
        """Take one frame's finds, [kind, score, x1, y1, x2, y2]; the tracks found in it.

        scene: the pictures, this frame's among them. Without it everything found moves.
        """
        self.tracks = [k for k in self.tracks if t - k.seen <= (
            max(LOST_S, 5 * self.gap) if k.moved_at is None else REMEMBER_S)]
        finds = [(f[0], float(f[1]), f[1] >= self.start.get(f[0], NEW_SCORE), [float(v) for v in f[2:6]])
                 for f in finds if f[1] >= KEEP_SCORE]
        fits = [(track.fits(t, kind, sure, box), n, m) for n, track in enumerate(self.tracks)
                for m, (kind, _score, sure, box) in enumerate(finds)]
        used_t, used_f, out = set(), set(), []
        for _fit, n, m in sorted((f for f in fits if f[0] is not None), reverse=True):
            if n in used_t or m in used_f or not self._went(self.tracks[n], finds[m], scene):
                continue
            used_t.add(n)
            used_f.add(m)
            self.tracks[n].found(t, *finds[m])
            out.append(self.tracks[n])
        for m, (kind, score, sure, box) in enumerate(finds):
            # a second box on an object that is followed already is not another object
            if m in used_f or not sure or any(k.shown == t and iou(k.box, box) > 0.5 for k in out):
                continue
            if len(self.tracks) < MAX_TRACKS:
                track = Track(next(self._numbers), t, kind, score, box)
                self.tracks.append(track)
                out.append(track)
        # what moves already goes first, then what is new: they may cover something still
        for k in sorted(out, key=lambda k: (k.moved_at is None, k.hits)):
            if k.sure_at == t and (scene is None or scene.changed(
                    k.box, None if k.moved_at is not None else lambda when, me=k: self._covers(me, when))):
                k.moved_at = t
        return out

    def _went(self, track: Track, find: tuple, scene: Scene | None) -> bool:
        """What moves can only be at a new place when the picture changed there: else it is something still beside it."""
        return (track.moved_at is None or scene is None or not find[2] or iou(track.box, find[3]) >= FAINT_IOU
                or scene.changed(find[3]))

    def _covers(self, me: Track, when: float) -> list[list]:
        """Where other moving objects were at that time, and a little around them."""
        return [[b[0] - COVER_ROOM, b[1] - COVER_ROOM, b[2] + COVER_ROOM, b[3] + COVER_ROOM]
                for k in self.tracks if k is not me and k.moved_at is not None
                for at, b in k.trail if abs(at - when) <= COVER_S]
