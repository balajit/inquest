"""Shared bridge for blocking SDKs. One pool per process, never ad-hoc threads."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

_BRIDGE: ThreadPoolExecutor | None = None


def _bridge() -> ThreadPoolExecutor:
    global _BRIDGE
    if _BRIDGE is None:
        _BRIDGE = ThreadPoolExecutor(max_workers=4, thread_name_prefix="inquest-blocking")
    return _BRIDGE


async def run_blocking[**P, T](func: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Run a blocking callable on the shared pool without stalling the loop."""
    loop = asyncio.get_running_loop()
    # run_in_executor takes positionals only; bind keywords first.
    return await loop.run_in_executor(_bridge(), functools.partial(func, *args, **kwargs))


def shutdown_bridge() -> None:
    """Drain the shared pool. Teardown and tests only."""
    global _BRIDGE
    if _BRIDGE is not None:
        _BRIDGE.shutdown(wait=True, cancel_futures=True)
        _BRIDGE = None
