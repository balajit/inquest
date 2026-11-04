"""Shared test isolation. The logging registry restores after each test."""

from __future__ import annotations

from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def _isolate_log_registry() -> Iterator[None]:
    """Snapshot logger state; remove added handlers/filters and restore levels after."""
    import logging as _stdlib_logging

    manager = _stdlib_logging.Logger.manager
    before: dict[str, tuple[int, set[int], set[int]]] = {}
    for name, logger in manager.loggerDict.items():
        if isinstance(logger, _stdlib_logging.Logger):
            before[name] = (
                logger.level,
                {id(handler) for handler in logger.handlers},
                {id(filter_) for filter_ in logger.filters},
            )
    yield
    for name, logger in list(manager.loggerDict.items()):
        if not isinstance(logger, _stdlib_logging.Logger):
            continue
        if name in before:
            level, handler_ids, filter_ids = before[name]
            logger.setLevel(level)
            for handler in [h for h in logger.handlers if id(h) not in handler_ids]:
                logger.removeHandler(handler)
            for filter_ in [f for f in logger.filters if id(f) not in filter_ids]:
                logger.removeFilter(filter_)
        else:
            logger.handlers.clear()
            logger.filters.clear()
            logger.setLevel(_stdlib_logging.NOTSET)
            logger.propagate = True
            if hasattr(logger, "_inquest_configured"):
                delattr(logger, "_inquest_configured")
