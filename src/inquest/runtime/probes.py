"""Connectivity probes. SELECT 1 and info ping, typed to ProbeStatus.

Probes are connectivity-only: they prove the system answers, never credentials
or quota. Failures map to statuses, never raise: PASS answers, TIMEOUT exhausts
its budget, FAIL is definitively unhealthy, UNKNOWN cannot even attempt.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from datetime import UTC, datetime

from elasticsearch import AsyncElasticsearch
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from inquest.foundation.http.core.blocking import run_blocking
from inquest.foundation.logging import get_logger
from inquest.foundation.resiliency import FailureKind, ResiliencyError
from inquest.foundation.secrets.core.refs import SecretRef
from inquest.foundation.telemetry import timed, traced
from inquest.profiles.model import ProfilePort
from inquest.profiles.persistence.bridge import run_await
from inquest.profiles.probes import ProbeDefinition, ProbePort, ProbeResult, ProbeStatus
from inquest.runtime.config import RuntimeConfig
from inquest.runtime.db import (
    DatabaseDialect,
    DatasourceError,
    DatasourceRef,
    DatasourceRefusedError,
    map_db_error,
    resolve_datasource_ref,
)
from inquest.runtime.elastic import map_search_error

logger = get_logger(__name__)


async def _select_postgres(source: DatasourceRef, timeout_s: float) -> None:
    """Run SELECT 1 over an async engine. Raises on any failure."""
    engine = create_async_engine(
        source.dsn.get_secret_value(),
        poolclass=NullPool,
        connect_args={"timeout": timeout_s},
    )
    try:
        async with engine.connect() as conn:
            value = await conn.scalar(text("SELECT 1"))
            if value != 1:
                raise ResiliencyError(FailureKind.UNAVAILABLE, "unexpected probe row")
    finally:
        await engine.dispose()


def _select_oracle_sync(source: DatasourceRef) -> None:
    """Run SELECT 1 FROM DUAL over a sync engine. Blocking; runs on the bridge."""
    from inquest.runtime.db import create_oracle_engine

    engine = create_oracle_engine(source.dsn.get_secret_value())
    try:
        with engine.connect() as conn:
            value = conn.scalar(text("SELECT 1 FROM DUAL"))
            if value != 1:
                raise ResiliencyError(FailureKind.UNAVAILABLE, "unexpected probe row")
    finally:
        engine.dispose()


def _db_status(exc: BaseException, datasource_id: str) -> tuple[ProbeStatus, str]:
    """Map a database failure onto status plus closed-vocab detail."""
    mapped = map_db_error(exc, datasource_id)
    if isinstance(mapped, ResiliencyError):
        if mapped.kind is FailureKind.TIMEOUT:
            return ProbeStatus.TIMEOUT, "timeout"
        if mapped.kind is FailureKind.NOT_CONFIGURED:
            return ProbeStatus.UNKNOWN, "not_configured"
        return ProbeStatus.FAIL, mapped.kind.value
    if isinstance(mapped, DatasourceError):
        return ProbeStatus.UNKNOWN, "unconfigured"
    if isinstance(mapped, DatasourceRefusedError):
        return ProbeStatus.FAIL, "refused"
    return ProbeStatus.UNKNOWN, "unavailable"


@traced("runtime.probe.database")
@timed("runtime.probe.database")
async def run_database_probe(probe: str, source: DatasourceRef, timeout_s: float) -> ProbeResult:
    """Prove one database answers SELECT 1 within budget. Never raises."""
    logger.debug(
        "database probe requested probe=%s datasource_id=%s dialect=%s",
        probe,
        source.datasource_id,
        source.dialect.value,
    )
    started = time.monotonic()
    try:
        if source.dialect is DatabaseDialect.ORACLE:
            await asyncio.wait_for(run_blocking(_select_oracle_sync, source), timeout_s)
        else:
            await asyncio.wait_for(_select_postgres(source, timeout_s), timeout_s)
    except Exception as exc:
        status, detail = _db_status(exc, source.datasource_id)
        latency_ms = max(0, int((time.monotonic() - started) * 1000))
        if status is ProbeStatus.TIMEOUT:
            logger.warning(
                "database probe timed out probe=%s datasource_id=%s latency_ms=%d",
                probe,
                source.datasource_id,
                latency_ms,
                exc_info=True,
            )
        else:
            logger.warning(
                "database probe finished probe=%s datasource_id=%s status=%s latency_ms=%d",
                probe,
                source.datasource_id,
                status.value,
                latency_ms,
                exc_info=True,
            )
        return ProbeResult(
            probe=probe,
            status=status,
            observed_at=datetime.now(UTC),
            latency_ms=latency_ms,
            detail=detail,
        )
    latency_ms = max(0, int((time.monotonic() - started) * 1000))
    logger.info(
        "database probe passed probe=%s datasource_id=%s latency_ms=%d",
        probe,
        source.datasource_id,
        latency_ms,
    )
    return ProbeResult(
        probe=probe,
        status=ProbeStatus.PASS,
        observed_at=datetime.now(UTC),
        latency_ms=latency_ms,
        detail="ok",
    )


@traced("runtime.probe.search")
@timed("runtime.probe.search")
async def run_search_probe(probe: str, client: AsyncElasticsearch, timeout_s: float) -> ProbeResult:
    """Prove one search cluster answers info within budget. Never raises."""
    logger.debug("search probe requested probe=%s", probe)
    started = time.monotonic()
    try:
        await asyncio.wait_for(client.info(), timeout_s)
    except Exception as exc:
        mapped = map_search_error(exc)
        if isinstance(mapped, ResiliencyError) and mapped.kind is FailureKind.TIMEOUT:
            status, detail = ProbeStatus.TIMEOUT, "timeout"
        elif isinstance(mapped, ResiliencyError):
            status, detail = ProbeStatus.FAIL, mapped.kind.value
        else:
            status, detail = ProbeStatus.UNKNOWN, "unconfigured"
        latency_ms = max(0, int((time.monotonic() - started) * 1000))
        logger.warning(
            "search probe finished probe=%s status=%s latency_ms=%d",
            probe,
            status.value,
            latency_ms,
            exc_info=True,
        )
        return ProbeResult(
            probe=probe,
            status=status,
            observed_at=datetime.now(UTC),
            latency_ms=latency_ms,
            detail=detail,
        )
    latency_ms = max(0, int((time.monotonic() - started) * 1000))
    logger.info("search probe passed probe=%s latency_ms=%d", probe, latency_ms)
    return ProbeResult(
        probe=probe,
        status=ProbeStatus.PASS,
        observed_at=datetime.now(UTC),
        latency_ms=latency_ms,
        detail="ok",
    )


class DatabaseProbeRunner:
    """ProbePort over tenant databases. Resolves the ref, then SELECT 1s it."""

    def __init__(
        self,
        profiles: ProfilePort,
        resolve_secret: Callable[[SecretRef], SecretStr | None],
        tenant_id: str,
        profile_name: str,
        config: RuntimeConfig | None = None,
    ) -> None:
        self._profiles = profiles
        self._resolve_secret = resolve_secret
        self._tenant_id = tenant_id
        self._profile_name = profile_name
        self._config = config or RuntimeConfig()

    @traced("runtime.probe.run")
    @timed("runtime.probe.run")
    def run(self, definition: ProbeDefinition) -> ProbeResult:
        """Run one database probe. Outcomes return; only bugs raise."""
        logger.debug(
            "probe run requested probe=%s datasource_id=%s system=%s",
            definition.name,
            definition.datasource_id,
            definition.system,
        )
        _ = self._config
        try:
            source = resolve_datasource_ref(
                self._profiles,
                self._resolve_secret,
                self._tenant_id,
                self._profile_name,
                definition.datasource_id,
            )
        except DatasourceError:
            logger.warning(
                "probe run unconfigured probe=%s datasource_id=%s",
                definition.name,
                definition.datasource_id,
                exc_info=True,
            )
            return ProbeResult(
                probe=definition.name,
                status=ProbeStatus.UNKNOWN,
                observed_at=datetime.now(UTC),
                detail="unconfigured",
            )
        except Exception:
            logger.exception(
                "probe run failed probe=%s datasource_id=%s",
                definition.name,
                definition.datasource_id,
            )
            raise
        timeout_s = definition.timeout_ms / 1000.0
        try:
            result = run_await(run_database_probe(definition.name, source, timeout_s))
        except Exception:
            logger.exception(
                "probe run failed probe=%s datasource_id=%s",
                definition.name,
                definition.datasource_id,
            )
            raise
        if result.status is ProbeStatus.PASS:
            logger.info(
                "probe run completed probe=%s status=%s latency_ms=%s",
                result.probe,
                result.status.value,
                result.latency_ms,
            )
        else:
            logger.warning(
                "probe run completed probe=%s status=%s latency_ms=%s",
                result.probe,
                result.status.value,
                result.latency_ms,
            )
        return result


class SearchProbeRunner:
    """ProbePort over one search cluster. Cluster-level; datasource names the fleet."""

    def __init__(self, client: AsyncElasticsearch) -> None:
        self._client = client

    @traced("runtime.probe.run")
    @timed("runtime.probe.run")
    def run(self, definition: ProbeDefinition) -> ProbeResult:
        """Ping the cluster info endpoint. Outcomes return; only bugs raise."""
        logger.debug(
            "probe run requested probe=%s datasource_id=%s system=%s",
            definition.name,
            definition.datasource_id,
            definition.system,
        )
        timeout_s = definition.timeout_ms / 1000.0
        try:
            result = run_await(run_search_probe(definition.name, self._client, timeout_s))
        except Exception:
            logger.exception(
                "probe run failed probe=%s datasource_id=%s",
                definition.name,
                definition.datasource_id,
            )
            raise
        if result.status is ProbeStatus.PASS:
            logger.info(
                "probe run completed probe=%s status=%s latency_ms=%s",
                result.probe,
                result.status.value,
                result.latency_ms,
            )
        else:
            logger.warning(
                "probe run completed probe=%s status=%s latency_ms=%s",
                result.probe,
                result.status.value,
                result.latency_ms,
            )
        return result


def build_database_probe_runner(
    profiles: ProfilePort,
    resolve_secret: Callable[[SecretRef], SecretStr | None],
    tenant_id: str,
    profile_name: str,
    config: RuntimeConfig | None = None,
) -> DatabaseProbeRunner:
    """Build the database probe runner. Resolution stays with the caller."""
    logger.info("database probe runner built tenant_id=%s profile=%s", tenant_id, profile_name)
    return DatabaseProbeRunner(profiles, resolve_secret, tenant_id, profile_name, config)


def build_search_probe_runner(client: AsyncElasticsearch) -> SearchProbeRunner:
    """Build the search probe runner over one pooled client."""
    logger.info("search probe runner built")
    return SearchProbeRunner(client)


__all__ = [
    "DatabaseProbeRunner",
    "ProbePort",
    "SearchProbeRunner",
    "build_database_probe_runner",
    "build_search_probe_runner",
    "run_database_probe",
    "run_search_probe",
]
