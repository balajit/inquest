"""Per-destination clone lockfile. Second writer fails closed, never races.

A marker file next to the checkout names the owner and the acquisition time.
Stale markers expire by timeout so a crashed writer never blocks a dest
forever. Best-effort I/O: a lock that cannot be written fails closed too.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.runtime.git_clone import CloneError

logger = get_logger(__name__)

_LOCK_SUFFIX = ".lock"
_DEFAULT_TIMEOUT_S = 600.0
"""Stale-marker expiry. A clone holds the lock for minutes, never hours."""


class CloneBusy(CloneError):
    """Another writer holds this destination. Back off, never race."""


def _marker(dest: Path) -> Path:
    """Marker path for one checkout dir. Sibling, never inside."""
    return dest.parent / f"{dest.name}{_LOCK_SUFFIX}"


def _stale(marker: Path, timeout_s: float) -> bool:
    """True when the marker outlived its owner. Missing file is never stale."""
    try:
        return time.time() - marker.stat().st_mtime > timeout_s
    except OSError:
        return True


@traced("runtime.clone.lock")
@timed("runtime.clone.lock")
@contextmanager
def hold_clone_lock(dest: Path, timeout_s: float = _DEFAULT_TIMEOUT_S) -> Iterator[Path]:
    """Hold the lock for one checkout dir. Raises CloneBusy on contention.

    Stale markers are reclaimed; a live marker fails the second writer
    closed. The marker is removed on exit, best-effort.
    """
    logger.debug("clone lock requested dest-set=%s", bool(dest))
    marker = _marker(dest)
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(marker), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        if not _stale(marker, timeout_s):
            logger.warning("clone lock busy dest-set=%s", bool(dest), exc_info=True)
            raise CloneBusy(f"destination is being captured: {dest.name}") from None
        logger.warning("clone lock reclaimed stale marker dest-set=%s", bool(dest), exc_info=True)
        try:
            marker.unlink()
        except OSError:
            logger.warning("clone lock reclaim failed dest-set=%s", bool(dest), exc_info=True)
            raise CloneBusy(f"destination is being captured: {dest.name}") from None
        try:
            fd = os.open(str(marker), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise CloneBusy(f"destination is being captured: {dest.name}") from None
    except OSError as exc:
        raise CloneBusy(f"cannot lock destination: {dest.name}") from exc
    try:
        os.write(fd, f"{os.getpid()}:{time.time():.0f}".encode("ascii"))
    except OSError:
        pass
    finally:
        os.close(fd)
    try:
        logger.info("clone lock held dest-set=%s", bool(dest))
        yield dest
    finally:
        try:
            marker.unlink()
        except OSError:
            logger.warning("clone lock release failed dest-set=%s", bool(dest), exc_info=True)


__all__ = ["CloneBusy", "hold_clone_lock"]
