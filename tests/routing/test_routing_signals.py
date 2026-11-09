"""Agent-side signals reader: verified from rows, hot from windows."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from inquest.routing.model import DatasourceRouteSignals
from inquest.routing.signals import DbDatasourceSignalsReader
from inquest.runtime.db import StoredCatalog, TableWindowFold
from tests.doubles.catalog_ports import PresetSnapshots
from tests.doubles.routing_ports import (
    ScriptedDatasourceSignals,
    assert_signals_port_contract,
)


def test_signals_port_contract() -> None:
    """Reader satisfies the port: tenant maps, defaults for unknown tenants."""
    assert_signals_port_contract(lambda: ScriptedDatasourceSignals())


def _snapshot(**overrides: object) -> StoredCatalog:
    now = datetime.now(UTC)
    fields: dict[str, object] = {
        "tenant_id": "t",
        "datasource_id": "shop",
        "dialect": "oracle",
        "fingerprint": "fp",
        "tables": (),
        "counts": {},
        "counts_at": None,
        "outcomes": {},
        "trend_outcomes": {},
        "missing_fk_targets": (),
        "windows": {},
        "reflected_at": now,
        "checked_at": now,
    }
    fields.update(overrides)
    return StoredCatalog(**fields)  # type: ignore[arg-type]


def _reader(
    signals: ScriptedDatasourceSignals, snapshots: list[StoredCatalog] | None = None
) -> DbDatasourceSignalsReader:
    return DbDatasourceSignalsReader(
        signals=signals,
        snapshots=PresetSnapshots(*(snapshots or [])),
    )


def test_reader_marks_verified_and_hot() -> None:
    """Verified rows plus write-hot windows read as firing signals."""
    now = datetime.now(UTC)
    fake = ScriptedDatasourceSignals()
    fake.seed("shop", DatasourceRouteSignals(verified=True))
    fake.seed("cold", DatasourceRouteSignals())
    reader = _reader(
        fake,
        [
            _snapshot(
                windows={"billing.orders": TableWindowFold(last_count=9, last_ts=now, v_24h=9.0)}
            ),
        ],
    )

    async def _check() -> None:
        known = await reader.signals_for_tenant("t")
        assert known["shop"] == DatasourceRouteSignals(verified=True, hot=True)
        assert known["cold"] == DatasourceRouteSignals(verified=False, hot=False)

    asyncio.run(_check())


def test_reader_absent_rows_and_snapshots_read_unsigned() -> None:
    """No row and no snapshot is unverified and cold, never an error."""

    async def _check() -> None:
        known = await _reader(ScriptedDatasourceSignals()).signals_for_tenant("t")
        assert known == {}

    asyncio.run(_check())
