"""Agent-side liveness reader. Planner input, never evidence.

Reads runtime-owned data only: the signals rows stamped by the poller and the
verify route, plus snapshot windows for hotness. Never touches operator
services or the metadata chain. Absent rows read as default signals.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Protocol, runtime_checkable

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.routing.model import DatasourceRouteSignals
from inquest.runtime.db import StoredCatalog
from inquest.runtime.signals import activity_from_snapshot, is_hot

logger = get_logger(__name__)


@runtime_checkable
class SignalsRowReader(Protocol):
    """Signals table reads. Implemented by the runtime signals store."""

    async def aget(self, tenant_id: str, datasource_id: str) -> tuple[bool, datetime | None]:
        """Return (verified, verified_at). Absent row reads unverified."""
        ...

    async def alist_sources(self, tenant_id: str) -> tuple[str, ...]:
        """Every datasource_id with a signals row for one tenant."""
        ...


@runtime_checkable
class SnapshotRowReader(Protocol):
    """Snapshot reads. Implemented by the runtime catalog store."""

    async def aget(self, tenant_id: str, datasource_id: str) -> StoredCatalog | None:
        """Return the stored snapshot, or None when absent."""
        ...


class DbDatasourceSignalsReader:
    """Serve tenant liveness from runtime-owned rows. Advisory only."""

    def __init__(self, signals: SignalsRowReader, snapshots: SnapshotRowReader) -> None:
        self._signals = signals
        self._snapshots = snapshots

    @traced("routing.signals.for_tenant")
    @timed("routing.signals.for_tenant")
    async def signals_for_tenant(self, tenant_id: str) -> Mapping[str, DatasourceRouteSignals]:
        """Every known signal keyed by datasource_id. Empty when none stamped."""
        logger.debug("signals requested tenant_id=%s", tenant_id)
        known: dict[str, DatasourceRouteSignals] = {}
        for datasource_id in await self._signals.alist_sources(tenant_id):
            verified, _ = await self._signals.aget(tenant_id, datasource_id)
            snapshot = await self._snapshots.aget(tenant_id, datasource_id)
            activity = activity_from_snapshot(snapshot) if snapshot is not None else {}
            known[datasource_id] = DatasourceRouteSignals(verified=verified, hot=is_hot(activity))
        logger.info("signals answered tenant_id=%s datasources=%d", tenant_id, len(known))
        return known


__all__ = ["DbDatasourceSignalsReader", "SignalsRowReader", "SnapshotRowReader"]
