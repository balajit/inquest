"""Sync bridge for async sessions. One loop thread per process, never ad-hoc.

Sync port implementations cannot await, and scattering asyncio.run through
services is banned. This module owns the single permitted crossing: one
background thread runs one event loop for the life of the process, and sync
callers block on futures submitted to it. Sessions are always created and
consumed inside the loop thread; sync code never touches async objects.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Coroutine
from typing import Any

from inquest.foundation.logging import get_logger

_loop: asyncio.AbstractEventLoop | None = None
_thread: threading.Thread | None = None

logger = get_logger(__name__)

_lock = threading.Lock()


def _ensure_loop() -> asyncio.AbstractEventLoop:
    """Start the loop thread once. Idempotent and thread-safe."""
    global _loop, _thread
    with _lock:
        if _loop is None or _loop.is_closed():
            _loop = asyncio.new_event_loop()
            _thread = threading.Thread(
                target=_loop.run_forever, daemon=True, name="inquest-db-bridge"
            )
            _thread.start()
            logger.info("db bridge started thread=%s", _thread.name)
        assert _loop is not None
        return _loop


def run_await[T](coro: Coroutine[Any, Any, T]) -> T:
    """Block the caller until the coroutine finishes on the loop thread."""
    future = asyncio.run_coroutine_threadsafe(coro, _ensure_loop())
    return future.result()


def shutdown_bridge() -> None:
    """Stop the loop thread. Teardown and tests only."""
    global _loop, _thread
    with _lock:
        loop, _loop = _loop, None
        thread, _thread = _thread, None
    if loop is not None:
        loop.call_soon_threadsafe(loop.stop)
    if thread is not None:
        thread.join(timeout=10)
    logger.info("db bridge stopped")


__all__ = ["run_await", "shutdown_bridge"]
