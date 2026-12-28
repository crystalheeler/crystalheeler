"""Late binding between camera_discovery.py and the modules split from it.

camera_discovery.py is the entry point and imports the other modules, so
they cannot import it back: a second copy of it would load, with its own
separate cameras and state. Two mechanisms connect them the other way:

  NEEDS  each module lists the camera_discovery.py names it uses. bind() sets
         those names on the module once, at start-up. Right for functions and
         for objects that are changed in place (CAMERAS, the logger).
  H      reads a camera_discovery.py value at the moment of use. Needed for
         a value that file replaces while it runs. Since 3.0.0-rc1.5 no
         module uses it: the focused camera moved to anycam_focus.py. Every
         split file still imports H, for the next value that needs it.

The release gate fails if a NEEDS name is one that is replaced at run time.

Since 5.0.0-rc2 also the safe files (write_store, read_store): the one way
AnyCam writes and reads its own settings in /data.
"""
import json
import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger("anycam")


class _Host:
    """Attribute access to camera_discovery.py's module globals, live."""

    def __init__(self) -> None:
        object.__setattr__(self, "_globals", None)

    def __getattr__(self, name: str) -> object:
        g = object.__getattribute__(self, "_globals")
        if g is None:
            raise RuntimeError("anycam_host.bind() has not run yet")
        try:
            return g[name]
        except KeyError:
            raise AttributeError(name) from None

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("H is read-only; camera_discovery.py owns these values")


H = _Host()


# ── 5.0.0-rc2: files that survive a power cut ────────────────────────────────
# Before, a settings file was written over the old one. A power cut in the
# middle left half a file; cameras.json then loaded as no cameras, and the
# next save made that permanent.
_STORE_LOCK = threading.Lock()      # some stores are saved from worker threads


def _beside(path: Path, ending: str) -> Path:
    return path.with_name(path.name + ending)


def _write_synced(path: Path, data: bytes, mode: int | None) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o666 if mode is None else mode)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def write_store(path: Path, data: str | bytes, *, mode: int | None = None,
                keep: bool = True) -> None:
    """Write a file so that a power cut leaves the old one or the new one, never half.

    keep: the version before this one stays as <name>.bak, for read_store.
    Blocking (small files).
    """
    raw = data.encode("utf-8") if isinstance(data, str) else data
    tmp = _beside(path, ".tmp")
    with _STORE_LOCK:
        _write_synced(tmp, raw, mode)
        if keep and path.exists():
            bak = _beside(path, ".bak")
            bak.unlink(missing_ok=True)
            try:
                os.link(path, bak)
            except OSError:                     # a disk without hard links
                _write_synced(bak, path.read_bytes(), mode)
        os.replace(tmp, path)


def read_store(path: Path, parse: Callable = json.loads, *, mode: int | None = None) -> object:
    """A stored file's parsed content; None when there is none that can be read.

    A damaged file is set aside as <name>.damaged, and the version before it
    (<name>.bak) takes its place. Blocking (small files).
    """
    for source in (path, _beside(path, ".bak")):
        try:
            raw = source.read_bytes()
        except FileNotFoundError:
            continue
        except OSError as ex:
            log.warning(f"Could not read {source}: {ex}")
            continue
        try:
            value = parse(raw)
        except (ValueError, KeyError, TypeError, AttributeError) as ex:
            log.warning(f"{source} is damaged ({ex}); kept as {path.name}.damaged")
            try:
                os.replace(source, _beside(path, ".damaged"))
            except OSError as err:
                log.warning(f"Could not set {source} aside: {err}")
            continue
        if source != path:
            log.warning(f"{path.name}: the version before the last save is used")
            try:
                write_store(path, raw, mode=mode, keep=False)
            except OSError as ex:
                log.warning(f"Could not write {path}: {ex}")
        return value
    return None


def bind(main_globals: dict, *modules: object) -> None:
    """Give each module the camera_discovery.py names in its NEEDS list."""
    object.__setattr__(H, "_globals", main_globals)
    for module in modules:
        for name in module.NEEDS:
            setattr(module, name, main_globals[name])
