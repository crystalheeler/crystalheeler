"""C48 (5.0.0): the AI's settings and its download.

AnyCam ships without an AI. Turning it on in the page's AI window downloads what
the chosen model needs, once, after the user has agreed; from then on it works
without the internet. Everything is kept in /data/ai:

    lib-<versions>/     the program the models run in, and numpy, unpacked from
                        their official Python packages
    <model>.param/.bin  the models

Every file comes from a fixed address and is checked against the SHA-256 written
here before it is used, so nothing else can get in. The settings are in
/data/ai.json. No model, no AI: the motion engine then does everything itself.
"""
import asyncio
import functools
import hashlib
import io
import json
import logging
import os
import platform
import shutil
import zipfile
from pathlib import Path

import aiohttp

from anycam_host import read_store, write_store

log = logging.getLogger("anycam")

# Taken from camera_discovery.py at start-up (anycam_host.bind).
NEEDS = ('DATA_DIR',)

KINDS = ("animal", "carried", "electronics", "person", "sports", "vehicle")      # as in file names
# CrystalHeeler, 2026-12-30: how sure the AI must be of each kind at least once, in percent
CONFIDENCE = {"animal": 20, "carried": 50, "electronics": 50, "person": 35, "sports": 50, "vehicle": 35}
CONFIDENCE_RANGE = (20, 90)          # the models' finds under 20% never reach AnyCam
DEFAULTS = {"enabled": False, "model": "nanodet-320", "objects": ["animal", "person", "vehicle"],
            "save_raw": True, "boxes": False, "small_motion": True, "confidence": CONFIDENCE,
            "alerts": [], "alert_push": True}
SETTINGS: dict = {**DEFAULTS}

# ── what is downloaded: (address, SHA-256, bytes) ────────────────────────────
_PY = "https://files.pythonhosted.org/packages/"
LIB_VERSION = "ncnn-1.0.20261020-numpy-2.4.6"      # privacy-checked: this ncnn makes no connections
LIBS = {
    "aarch64": [
        (_PY + "ac/9c/25c7062b7245ef15c46d9f36eff670e57b4181a06319b06b2f5cae37dbf9/"
         "ncnn-1.0.20261020-cp311-cp311-manylinux_2_24_aarch64.manylinux_2_28_aarch64.whl",
         "0503da4f3960ee2e555feef55db13adffd6c62eb59a4bd22f8083b12d1757ad8", 4893023),
        (_PY + "33/a8/6fa8c1a345a8c85dbb21932c447bee07c30a2c2a3f31e369c0a84b300147/"
         "numpy-2.4.6-cp311-cp311-manylinux_2_27_aarch64.manylinux_2_28_aarch64.whl",
         "0ab0a9c4ffb1a6d95ef519fe4247dba8eb6b18ad93999f76b7f657039acabd47", 15966692)],
    "x86_64": [
        (_PY + "72/ae/7f08f6d2f273620eb27fdb62cf5d70dc6650c8a32f3eb88c9a579f900198/"
         "ncnn-1.0.20261020-cp311-cp311-manylinux_2_24_x86_64.manylinux_2_28_x86_64.whl",
         "8107eeaa269e7b725afdd5c4492109c2682de5bf2a76670ab5f8f5fbfe9c152d", 10965221),
        (_PY + "02/03/74fe2a4cb3817d94d86402f2506554130a2f01414e299b5a843e5a8a957f/"
         "numpy-2.4.6-cp311-cp311-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl",
         "89cd468399cfd2504718f0ba50e410dca55a170b61a02ad92bb18c8a65186e93", 16918164)],
}
_NANODET = ("https://github.com/RangiLyu/nanodet/releases/download/v1.0.0-alpha-1/nanodet-plus-m_416_ncnn.zip",
            "16696bb22b77f04d2e098ec1c2ac079d10e7ea94e2c1e0228934345a1bc429e1", 2218050)
_YOLOX = ("https://github.com/crystalheeler/anycam/releases/download/model-yolox-tiny/yolox_tiny_ncnn.zip",
          "4b7c63a2ba2e20e16b9f9eb150ef2e855d4881fac1af862f254612b8486af880", 9417061)
# size: what the model works at. processes x threads: what was fastest on a Pi 4
MODELS = {
    "nanodet-320": {"name": "NanoDet 320", "note": "Fastest. Recommended.", "file": "nanodet",
                    "kind": "nanodet", "size": (320, 192), "processes": 3, "threads": 1, "get": _NANODET},
    "nanodet-416": {"name": "NanoDet 416", "note": "The same model at a higher resolution. Slower.",
                    "file": "nanodet", "kind": "nanodet", "size": (416, 224), "processes": 3, "threads": 1,
                    "get": _NANODET},
    "yolox-tiny": {"name": "YOLOX-Tiny", "note": "A larger model. Slowest.", "file": "yolox_tiny",
                   "kind": "yolox", "size": (416, 256), "processes": 1, "threads": 3, "get": _YOLOX},
}
DOWNLOAD_TIMEOUT_S = 900
# of the packages: not needed to run, and most of numpy's size
_SKIP = ("/tests/", "/f2py/", "/typing/", "/include/", ".pyi", ".a")

# state: "" | "downloading" | "error"; model: what is being fetched
DOWNLOAD: dict = {"state": "", "model": None, "done": 0, "total": 0, "error": None}
_TASK: dict = {"task": None}


def ai_dir() -> Path:
    return DATA_DIR / "ai"


def lib_dir() -> Path:
    return ai_dir() / f"lib-{LIB_VERSION}"


def _libs() -> list[tuple]:
    return LIBS.get(platform.machine(), [])


def model_path(model: str) -> Path:
    """The model's files without their ending."""
    return ai_dir() / MODELS[model]["file"]


def installed(model: str) -> bool:
    """Is everything this model needs here?"""
    return all(map(os.path.exists, _needed(ai_dir(), model)))


@functools.lru_cache(maxsize=16)
def _needed(folder: Path, model: str) -> tuple[str, ...]:
    """The files themselves are looked for every time; this only keeps their names (asked 100 times a second)."""
    path = model_path(model)
    return str(lib_dir() / "complete"), str(path.with_suffix(".param")), str(path.with_suffix(".bin"))


def _missing(model: str) -> list[tuple]:
    """(address, digest, size, what) of each file still to fetch."""
    out = []
    if not (lib_dir() / "complete").exists():
        out += [(*lib, "lib") for lib in _libs()]
    path = model_path(model)
    if not (path.with_suffix(".param").exists() and path.with_suffix(".bin").exists()):
        out.append((*MODELS[model]["get"], "model"))
    return out


def download_mb(model: str) -> int:
    """How much turning this model on would download, in MB; 0 when it is here."""
    size = sum(size for _u, _s, size, _w in _missing(model))
    return max(1, round(size / 1e6)) if size else 0


def on() -> bool:
    """Is the AI turned on, with its model here?"""
    return bool(SETTINGS["enabled"]) and installed(SETTINGS["model"])


def missing() -> bool:
    """Turned on, but its files are gone, and nobody has asked for them again yet."""
    return bool(SETTINGS["enabled"]) and not installed(SETTINGS["model"]) and DOWNLOAD["state"] != "downloading"


# ── the settings ─────────────────────────────────────────────────────────────
def _file() -> Path:
    return DATA_DIR / "ai.json"


def clean(data: dict) -> dict:
    """The settings in data that are valid; the others keep what they are."""
    out = {k: data[k] for k in ("enabled", "save_raw", "boxes", "small_motion", "alert_push")
           if isinstance(data.get(k), bool)}
    if data.get("model") in MODELS:
        out["model"] = data["model"]
    for name in ("objects", "alerts"):
        if isinstance(data.get(name), list):
            out[name] = [k for k in KINDS if k in data[name]]
    if isinstance(data.get("confidence"), dict):
        least, most = CONFIDENCE_RANGE
        out["confidence"] = {**SETTINGS["confidence"], **{
            k: v for k, v in data["confidence"].items()
            if k in KINDS and isinstance(v, int) and not isinstance(v, bool) and least <= v <= most}}
    return out


def start_scores() -> dict[str, float]:
    """How sure a find of each kind must be, as the models say it (0 to 1)."""
    return {k: v / 100 for k, v in SETTINGS["confidence"].items()}


def alert_kinds() -> list[str]:
    """The kinds that alert: only those that are recorded can."""
    return [k for k in SETTINGS["alerts"] if k in SETTINGS["objects"]]


def load() -> None:
    """Read the settings (start-up)."""
    data = read_store(_file())
    SETTINGS.clear()
    SETTINGS.update(DEFAULTS)
    SETTINGS.update(clean(data) if isinstance(data, dict) else {})


def save(change: dict) -> None:
    """Change settings and store them. Blocking (a small file)."""
    SETTINGS.update(clean(change))
    DATA_DIR.mkdir(exist_ok=True)
    write_store(_file(), json.dumps(SETTINGS))


# ── the download ─────────────────────────────────────────────────────────────
def _unpack_lib(raw: bytes, into: Path) -> None:
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        for n in z.namelist():
            if n.endswith("/") or any(s in n if s.endswith("/") else n.endswith(s) for s in _SKIP):
                continue
            z.extract(n, into)


def _unpack_model(raw: bytes, path: Path) -> None:
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        for ending in (".param", ".bin"):
            name = next(n for n in z.namelist() if n.endswith(ending))
            tmp = path.with_suffix(ending + ".tmp")
            tmp.write_bytes(z.read(name))
            os.replace(tmp, path.with_suffix(ending))


async def _fetch(session: aiohttp.ClientSession, url: str, digest: str) -> bytes:
    """One file, checked. Its progress goes into DOWNLOAD."""
    parts, before = [], DOWNLOAD["done"]
    async with session.get(url) as answer:
        answer.raise_for_status()
        async for chunk in answer.content.iter_chunked(65536):
            parts.append(chunk)
            DOWNLOAD["done"] += len(chunk)
    raw = b"".join(parts)
    if hashlib.sha256(raw).hexdigest() != digest:
        DOWNLOAD["done"] = before
        raise ValueError(f"{url.rsplit('/', 1)[-1]} is not the file AnyCam expects")
    return raw


async def install(model: str) -> bool:
    """Download what the model needs. True when it is here afterward."""
    todo = _missing(model)
    DOWNLOAD.update(state="downloading", model=model, done=0, total=sum(t[2] for t in todo), error=None)
    log.info(f"AI: downloading {MODELS[model]['name']}, about {DOWNLOAD['total'] / 1e6:.0f} MB")
    new = ai_dir() / "lib-new"
    try:
        if not _libs():
            raise ValueError(f"there is no AI for this processor ({platform.machine()})")
        await asyncio.to_thread(ai_dir().mkdir, parents=True, exist_ok=True)
        timeout = aiohttp.ClientTimeout(total=DOWNLOAD_TIMEOUT_S, sock_read=60)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
            await asyncio.to_thread(shutil.rmtree, new, True)
            for url, digest, _size, what in todo:
                raw = await _fetch(session, url, digest)
                if what == "lib":
                    await asyncio.to_thread(_unpack_lib, raw, new)
                else:
                    await asyncio.to_thread(_unpack_model, raw, model_path(model))
        if new.exists():
            await asyncio.to_thread(_lib_ready, new)
        DOWNLOAD.update(state="", model=None)
        log.info(f"AI: {MODELS[model]['name']} is ready; it needs no internet from now on")
        return True
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, StopIteration,
            zipfile.BadZipFile) as ex:
        DOWNLOAD.update(state="error", error=f"{type(ex).__name__}: {ex}"[:200])
        log.warning(f"AI: the download failed: {type(ex).__name__}: {ex}")
        await asyncio.to_thread(shutil.rmtree, new, True)
        return False


def _lib_ready(new: Path) -> None:
    """Put the unpacked programs in place of older ones. Blocking."""
    (new / "complete").write_text(LIB_VERSION, encoding="utf-8")
    for old in ai_dir().glob("lib-*"):
        if old != new:
            shutil.rmtree(old, True)
    os.replace(new, lib_dir())


async def _install_then(change: dict) -> None:
    if await install(change["model"]):
        await asyncio.to_thread(save, change)


def start_install(change: dict) -> None:
    """Download in the background, then apply the change (which model, on or off)."""
    if _TASK["task"] is None or _TASK["task"].done():
        DOWNLOAD.update(state="downloading", model=change["model"], done=0, total=0, error=None)
        _TASK["task"] = asyncio.create_task(_install_then(change))


def cleanup_old() -> None:
    """5.0.0-rc8: what the recognition program of 5.0.0-rc1 to rc5 left behind. Blocking.

    ONNX Runtime kept a device number and usage reports there. AnyCam no longer has it.
    """
    for home in {Path.home(), Path("/root"), DATA_DIR}:
        left = home / ".cache" / "Microsoft" / "DeveloperTools" / ".onnxruntime"
        if left.is_dir():
            shutil.rmtree(left, True)
            log.info(f"AI: removed {left}, left there by an earlier beta")
            for parent in (left.parent, left.parent.parent):
                try:
                    parent.rmdir()              # only when nothing else is in it
                except OSError:
                    break
