"""C48 (5.0.0): follows what the AI finds from one frame it looked at to the next.

Used by anycam_ai.py. A find is one box in one
frame; a track is one person, animal or vehicle over time. No AnyCam imports and
no I/O, so the tests feed it boxes directly. Scene keeps the last pictures and says
whether one changed in a place (CrystalHeeler, 2026-12-30): a box that wobbles
around something still is not movement. Boxes are [x1, y1, x2, y2] in shares
of the picture, times are seconds on any steady clock.
"""
import itertools

from PIL import Image, ImageChops, ImageStat

NEW_SCORE = 0.40          # a find this sure can begin a track, unless its kind has its own number
KEEP_SCORE = 0.20         # a fainter one can only continue a track that is there
CONFIRM_HITS = 3          # a track counts after this many finds ...
CONFIRM_SLOW = 2          # ... or this many, when there are fewer than 3 looks a second ...
SLOW_GAP_S = 0.35
CONFIRM_FEW = 2           # ... or after this many, when the model was SURE of each
SURE = 0.60
LOST_S = 2.0              # a track not found for this long is over
LOST_NEW_S = 1.2          # one that does not count yet, sooner
SAME_IOU = 0.15           # a find on the place the track is expected at is the same object ...
NEAR = 1.2                # ... and so is one this many box sizes away, of about the same size
SIZE_RATIO = 2.5
FAST = 0.6                # a second find may be this much of the picture a second away: a passing car.
FAST_RATIO = 1.7          # It must be about the same size, and the third must go on the same way
MOVED = 0.45              # gone this share of its own size from where it was: it moves ...
MOVED_MIN = 0.012         # ... and at least this share of the picture: a small box trembles
SPOT_FRAMES = 3           # an object's place is the middle one of its last so many boxes
SPEED_SMOOTH = 0.5
GREW = 1.35               # its size changed this much: it comes closer or goes away
MAX_TRACKS = 30

SCENE = (320, 160)        # the pictures compared, in grey
SCENE_S = 10.0            # with those of the last so many seconds ...
SCENE_GAP_S = 0.9         # ... about one a second of them, and the one before
SCENE_DELTA = 14          # of 255: a cell this much brighter or darker has changed ...
SCENE_SHARE = 0.15        # ... and an object moved when this share of its box has ...
SCENE_MIN = 3             # ... and at least so many cells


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


class Scene:
    """The last pictures of one camera, or some of a file: did the picture change where an object is?"""

    def __init__(self, keep: float = SCENE_S):
        self.pics: list[tuple] = []           # (time, picture, its middle brightness), the newest last
        self.last: tuple | None = None        # the one before the newest, when it is not in pics
        self.keep = keep

    def add(self, t: float, grey: Image.Image) -> None:
        small = grey.resize(SCENE, Image.Resampling.BOX)
        # keep the newest and, before it, about one a second
        if len(self.pics) >= 2 and self.pics[-1][0] - self.pics[-2][0] < SCENE_GAP_S:
            before = self.pics.pop()
            self.last = before
        else:
            self.last = None
        self.pics.append((t, small, ImageStat.Stat(small).median[0]))
        self.pics = [p for p in self.pics if t - p[0] <= self.keep]

    def changed(self, box: list, at: int = -1) -> bool:
        """Is this place different in the picture `at` than in another one of about the same time?"""
        if not self.pics:
            return False
        now = self.pics[at]
        others = [p for p in self.pics if p is not now and abs(p[0] - now[0]) <= SCENE_S]
        if at == -1 and self.last is not None:
            others.append(self.last)
        return any(_differs(now, p, box) for p in others)


def _differs(new: tuple, old: tuple, box: list) -> bool:
    w, h = SCENE
    x, y = min(w - 1, max(0, int(box[0] * w))), min(h - 1, max(0, int(box[1] * h)))
    place = (x, y, max(x + 1, min(w, round(box[2] * w))), max(y + 1, min(h, round(box[3] * h))))
    # the whole picture may have become brighter or darker
    marks = ImageChops.subtract(new[1].crop(place), old[1].crop(place), 1, 128 + old[2] - new[2]).histogram()
    count = sum(marks[:128 - SCENE_DELTA]) + sum(marks[128 + SCENE_DELTA + 1:])
    return count >= max(SCENE_MIN, SCENE_SHARE * sum(marks))


class Track:
    """One object. `moved_at` is when it was last seen to move; None: it never has."""

    def __init__(self, number: int, t: float, kind: str, score: float, box: list, start: float = NEW_SCORE):
        self.id, self.first, self.seen, self.box = number, t, t, box
        self.start = start                    # how sure a find of this kind must be to begin a track
        self.score, self.hits, self.sure = score, 1, int(score >= SURE)
        self.best = score
        self.votes = {kind: score}
        self.speed = (0.0, 0.0)
        self.recent = [box]
        self.begin = box
        self.need = CONFIRM_HITS              # finds until it counts
        self.pointed = False                  # it is where the movement was that woke the AI
        self.spot: tuple | None = None        # where it was when it last moved
        self.moved_at: float | None = None
        self.log: list[list] = []             # what the player draws: [time, score, box, it counted]
        self.leapt = False                    # its last find was too far away to be sure it is the same

    @property
    def kind(self) -> str:
        """What it was taken for most, weighed by how sure the model was."""
        return max(self.votes, key=self.votes.get)

    @property
    def counts(self) -> bool:
        return self.hits >= self.need or (self.sure >= CONFIRM_FEW and not self.leapt)

    @property
    def grew(self) -> bool:
        """Did it come much closer, or go far away?"""
        small, large = sorted((_size(self.begin), sum(_size(b) for b in self.recent) / len(self.recent)))
        return self.hits >= CONFIRM_HITS and large >= GREW * small

    def expected(self, t: float) -> list:
        """The box where the object should be at time t, going on as it went."""
        dt = min(t - self.seen, 1.0)
        dx, dy = self.speed[0] * dt, self.speed[1] * dt
        return [self.box[0] + dx, self.box[1] + dy, self.box[2] + dx, self.box[3] + dy]

    def place(self) -> tuple[float, float]:
        mids = [_mid(b) for b in self.recent]
        return tuple(sorted(m[i] for m in mids)[len(mids) // 2] for i in (0, 1))

    def fits(self, t: float, kind: str, score: float, box: list) -> float | None:
        """How well a find goes on this track, best first; None: it is something else."""
        there = self.expected(t)
        over = iou(there, box) if self.leapt else max(iou(there, box), iou(self.box, box))
        small, large = sorted((_size(there), _size(box)))
        away = _far(_mid(there), _mid(box))
        if over >= SAME_IOU or (away <= NEAR * large and large <= SIZE_RATIO * small):
            # a car stays a car: another kind on the same place needs a good overlap
            if kind != self.kind and over < 0.4:
                return None
            return over - 0.2 * away / large - 0.2 * (kind != self.kind)
        if (self.hits == 1 and kind == self.kind and min(score, self.score) >= self.start
                and away <= FAST * (t - self.seen) and large <= FAST_RATIO * small):
            return -1.0 - away
        return None

    def found(self, t: float, kind: str, score: float, box: list, scene: Scene | None = None) -> None:
        """One more find of it. scene: it only moved if the picture changed there."""
        fit = self.fits(t, kind, score, box)
        self.leapt = fit is not None and fit <= -1.0
        dt = max(t - self.seen, 0.02)
        (ax, ay), (bx, by) = _mid(self.box), _mid(box)
        step = ((bx - ax) / dt, (by - ay) / dt)
        self.speed = step if self.hits == 1 else tuple(
            SPEED_SMOOTH * new + (1 - SPEED_SMOOTH) * old for new, old in zip(step, self.speed))
        self.seen, self.box, self.score, self.best = t, box, score, max(score, self.best)
        self.hits += 1
        self.sure += score >= SURE
        self.votes[kind] = self.votes.get(kind, 0.0) + score
        self.recent = (self.recent + [box])[-SPOT_FRAMES:]
        # fast through the picture: the middle of 3 lags one frame, which is fine
        here = self.place()
        if self.spot is None:
            self.spot = _mid(self.recent[0])
        far = max(MOVED_MIN, MOVED * _size(box))
        if _far(here, self.spot) < far:
            here = _mid(box)
            if self.moved_at is not None or _far(here, _mid(self.begin)) < far:
                return
        if scene is None or scene.changed(box):
            self.spot, self.moved_at = here, t


class Tracker:
    """The objects of one camera. start: how sure a find of each kind must be to begin a track."""

    def __init__(self, start: dict | None = None):
        self.start = start or {}
        self.tracks: list[Track] = []
        self.ended: list[Track] = []          # those that ended at the last update
        self._numbers = itertools.count(1)
        self.gap = 0.15                       # seconds between two looks, measured

    def pace(self, gap: float) -> None:
        """How far apart the looks are: with fewer looks, objects are waited for longer."""
        self.gap = gap

    def update(self, t: float, finds: list[list], scene: Scene | None = None) -> list[Track]:
        """Take one frame's finds, [kind, score, x1, y1, x2, y2]; the tracks found in it.

        scene: the pictures, this frame's the newest. Without it every move of a box counts.
        """
        self.ended = [k for k in self.tracks if t - k.seen > (
            max(LOST_S, 5 * self.gap) if k.counts else max(LOST_NEW_S, 3.5 * self.gap))]
        self.tracks = [k for k in self.tracks if k not in self.ended]
        finds = [(f[0], float(f[1]), [float(v) for v in f[2:6]]) for f in finds if f[1] >= KEEP_SCORE]
        fits = [(track.fits(t, *find), n, m) for n, track in enumerate(self.tracks)
                for m, find in enumerate(finds)]
        used_t, used_f, out = set(), set(), []
        for _fit, n, m in sorted((f for f in fits if f[0] is not None), reverse=True):
            if n in used_t or m in used_f:
                continue
            used_t.add(n)
            used_f.add(m)
            self.tracks[n].found(t, *finds[m], scene)
            out.append(self.tracks[n])
        for m, (kind, score, box) in enumerate(finds):
            # a second box on an object that is followed already is not another object
            if m in used_f or score < self.start.get(kind, NEW_SCORE) or any(iou(k.box, box) > 0.5 for k in out):
                continue
            if len(self.tracks) < MAX_TRACKS:
                track = Track(next(self._numbers), t, kind, score, box, self.start.get(kind, NEW_SCORE))
                self.tracks.append(track)
                out.append(track)
        for k in out:
            k.need = min(k.need, CONFIRM_SLOW if self.gap >= SLOW_GAP_S else CONFIRM_HITS)
        return out
