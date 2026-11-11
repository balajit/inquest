"""Datasource sweep runs. Estate-wide background reflection with visible handles.

A passing verify proves the connection; the sweep enriches it. One sweep
reads every visible owner unscoped (no namespace, no allowlist) so a single
snapshot row serves every profile binding that datasource. Runs are
in-memory records like org capture: single process, restart loses the run,
re-verify is cheap. A failed sweep never un-verifies a proven connection.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.runtime.db import DatabaseCatalogPort, DatabaseCatalogRequest, TableOutcome

logger = get_logger(__name__)

SweepRunState = Literal["running", "done", "failed"]
"""Terminal sweep states. No idle here: absence of a run is the idle signal."""


@dataclass
class DatasourceSweepRun:
    """One estate sweep. Mutated by the worker, read as snapshots by status."""

    run_id: str
    tenant_id: str
    datasource_id: str
    configuration_key: str = ""
    state: SweepRunState = "running"
    detail: str = ""
    owners_done: int = 0
    owners_total: int = 0
    tables_swept: int = 0
    tables_refused: int = 0
    failed_tables: int = 0
    complete: bool = False
    truncated: bool = False
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))


_RUNS: dict[str, DatasourceSweepRun] = {}
"""Live run records. Single process; restart loses the run, re-verify is cheap."""

_BY_DATASOURCE: dict[tuple[str, str], str] = {}
"""Latest run per (tenant, datasource). Single-flight key for triggers."""

_TASKS: dict[str, asyncio.Task[None]] = {}
"""Active workers, used to supersede a sweep when its datasource changes."""

_MAX_TERMINAL_RUNS = 256
"""Bound terminal handles while retaining the latest handle per datasource."""


def configuration_key(request: DatabaseCatalogRequest) -> str:
    """Hash the non-secret sweep inputs, including the DSN without exposing it."""
    payload = {
        "tenant_id": request.tenant_id,
        "datasource_id": request.source.datasource_id,
        "dialect": request.source.dialect.value,
        "namespace": request.source.namespace,
        "dsn": request.source.dsn.get_secret_value(),
        "table_allowlist": request.table_allowlist,
        "retry_keys": request.retry_keys,
        "include_counts": request.include_counts,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _prune_terminal_runs() -> None:
    terminal = [run for run in _RUNS.values() if run.state != "running"]
    if len(terminal) <= _MAX_TERMINAL_RUNS:
        return
    keep = {
        run.run_id
        for run in sorted(terminal, key=lambda run: run.updated_at, reverse=True)[
            :_MAX_TERMINAL_RUNS
        ]
    }
    for run in terminal:
        if run.run_id in keep:
            continue
        _RUNS.pop(run.run_id, None)
        if _BY_DATASOURCE.get((run.tenant_id, run.datasource_id)) == run.run_id:
            _BY_DATASOURCE.pop((run.tenant_id, run.datasource_id), None)


def start_sweep_record(
    tenant_id: str, datasource_id: str, configuration_key_value: str = ""
) -> tuple[DatasourceSweepRun, bool]:
    """Mint a run record, or return the running one (per-datasource single-flight).

    A second trigger while the sweep runs returns the same run with fresh
    False, so the caller reuses the handle without spawning another worker;
    a trigger after terminal state starts a fresh run with fresh True.
    """
    existing_id = _BY_DATASOURCE.get((tenant_id, datasource_id))
    if existing_id is not None:
        existing = _RUNS.get(existing_id)
        if existing is not None and existing.state == "running":
            if existing.configuration_key == configuration_key_value:
                return existing, False
            existing.state = "failed"
            existing.detail = "sweep superseded by datasource change"
            existing.updated_at = datetime.now(UTC)
            task = _TASKS.get(existing.run_id)
            if task is not None:
                task.cancel()
    run = DatasourceSweepRun(
        run_id=uuid.uuid4().hex,
        tenant_id=tenant_id,
        datasource_id=datasource_id,
        configuration_key=configuration_key_value,
    )
    _RUNS[run.run_id] = run
    _BY_DATASOURCE[(tenant_id, datasource_id)] = run.run_id
    _prune_terminal_runs()
    return run, True


def register_sweep_task(run_id: str, task: asyncio.Task[None]) -> None:
    """Associate an active worker with its handle for supersession."""
    _TASKS[run_id] = task

    def _forget(done: asyncio.Task[None]) -> None:
        if _TASKS.get(run_id) is done:
            _TASKS.pop(run_id, None)

    task.add_done_callback(_forget)


def cancel_sweep(tenant_id: str, datasource_id: str) -> None:
    """Supersede and cancel the active sweep for a changed datasource."""
    run = sweep_summary_for(tenant_id, datasource_id)
    if run is None or run.state != "running":
        return
    run.state = "failed"
    run.detail = "sweep superseded by datasource change"
    run.updated_at = datetime.now(UTC)
    task = _TASKS.get(run.run_id)
    if task is not None:
        task.cancel()


def get_sweep_run(run_id: str) -> DatasourceSweepRun | None:
    """One run record, or None when never started here."""
    return _RUNS.get(run_id)


def sweep_summary_for(tenant_id: str, datasource_id: str) -> DatasourceSweepRun | None:
    """Latest run for one datasource, or None when never swept (idle)."""
    run_id = _BY_DATASOURCE.get((tenant_id, datasource_id))
    if run_id is None:
        return None
    return _RUNS.get(run_id)


@traced("operator.sweep.run")
@timed("operator.sweep.run")
async def run_datasource_sweep(
    *,
    run: DatasourceSweepRun,
    catalog: DatabaseCatalogPort,
    request: DatabaseCatalogRequest,
) -> None:
    """Reflect the estate into the snapshot row. Records outcome, never verifies.

    Unscoped request: no namespace, no allowlist, so the snapshot serves every
    binding. Failure marks the run failed with a reason and leaves verified
    untouched: the probe proved the connection, the sweep is enrichment.
    Per-owner totals and the non-OK per-object outcome count land on the
    handle; the full per-object maps ride the snapshot row and the result.
    Cancellation marks the run failed and re-raises, so a cancelled task never
    sticks the single-flight key in running: the next trigger starts a fresh run.
    """
    logger.debug(
        "datasource sweep started tenant_id=%s datasource_id=%s run_id=%s",
        run.tenant_id,
        run.datasource_id,
        run.run_id,
    )
    try:
        result = await catalog.capture(request)
    except asyncio.CancelledError:
        if run.state == "running":
            run.state = "failed"
            run.detail = "sweep cancelled"
        run.updated_at = datetime.now(UTC)
        logger.warning(
            "datasource sweep cancelled tenant_id=%s datasource_id=%s run_id=%s",
            run.tenant_id,
            run.datasource_id,
            run.run_id,
            exc_info=True,
        )
        _prune_terminal_runs()
        raise
    except Exception:
        if run.state != "running":
            run.updated_at = datetime.now(UTC)
            logger.warning(
                "sweep late failure ignored tenant_id=%s datasource_id=%s run_id=%s state=%s",
                run.tenant_id,
                run.datasource_id,
                run.run_id,
                run.state,
                exc_info=True,
            )
            _prune_terminal_runs()
            return
        run.state = "failed"
        run.detail = "catalog capture failed"
        run.updated_at = datetime.now(UTC)
        logger.exception(
            "datasource sweep failed tenant_id=%s datasource_id=%s run_id=%s",
            run.tenant_id,
            run.datasource_id,
            run.run_id,
        )
        _prune_terminal_runs()
        return
    if run.state != "running":
        run.updated_at = datetime.now(UTC)
        logger.warning(
            "sweep late completion ignored tenant_id=%s datasource_id=%s run_id=%s state=%s",
            run.tenant_id,
            run.datasource_id,
            run.run_id,
            run.state,
        )
        _prune_terminal_runs()
        return
    run.tables_swept = len(result.tables)
    run.tables_refused = sum(
        1 for failure in result.failures if failure.outcome is TableOutcome.REFUSED
    )
    run.failed_tables = len(result.failures)
    owners = sorted({table.table_ref.schema_name or "" for table in result.tables})
    run.owners_done = len(owners)
    run.owners_total = len(owners)
    non_ok = len(result.outcomes)
    if run.failed_tables:
        run.detail = (
            f"{run.failed_tables} tables failed "
            f"({run.tables_refused} refused); retry with retry_failures=true"
        )
    else:
        run.detail = f"{non_ok} tables with non-ok outcomes" if non_ok else ""
    run.complete = not result.truncated
    run.truncated = result.truncated
    run.state = "done"
    run.updated_at = datetime.now(UTC)
    logger.info(
        "datasource sweep completed tenant_id=%s datasource_id=%s run_id=%s "
        "tables=%d owners=%d outcomes=%d failed=%d",
        run.tenant_id,
        run.datasource_id,
        run.run_id,
        len(result.tables),
        len(owners),
        non_ok,
        run.failed_tables,
    )
    _prune_terminal_runs()


__all__ = [
    "DatasourceSweepRun",
    "SweepRunState",
    "cancel_sweep",
    "configuration_key",
    "get_sweep_run",
    "register_sweep_task",
    "run_datasource_sweep",
    "start_sweep_record",
    "sweep_summary_for",
]
