"""C11 repositories. Thin row mappers over checked-out sessions.

Repositories translate rows to domain types and back; lifecycle rules, grant
evaluation, and dispatch validation stay in the services. Each repository
takes its session, owns no engines, and never commits: callers own commit
or rollback. SQLite returns naive datetimes, so reads reattach UTC.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.profiles.advisory import AdvisoryInput, AdvisoryKind
from inquest.profiles.dispatch import DispatchIntent, DispatchTarget
from inquest.profiles.grants import Grant, GrantLimits
from inquest.profiles.model import (
    ProfileStatus,
    SubjectRef,
    TenantProfile,
    VocabularyTerm,
)
from inquest.profiles.persistence.models import (
    AdvisoryInputRow,
    CapabilityGrantRow,
    DispatchIntentRow,
    ProbeDefinitionRow,
    ProbeRunRow,
    TenantProfileRow,
)
from inquest.profiles.probes import ProbeDefinition, ProbeResult, ProbeStatus

logger = get_logger(__name__)


def _utc(value: datetime | None) -> datetime | None:
    """Attach UTC to naive SQLite timestamps. Postgres values pass through."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


class TenantProfileRepository:
    """Tenant profile rows keyed by (tenant_id, name)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @traced("profiles.db.profile.put")
    @timed("profiles.db.profile.put")
    async def put(self, profile: TenantProfile) -> TenantProfile:
        """Upsert by key. Returns the stored profile."""
        existing = await self.get(profile.tenant_id, profile.name)
        now = datetime.now(UTC)
        if existing is None:
            self._session.add(
                TenantProfileRow(
                    tenant_id=profile.tenant_id,
                    name=profile.name,
                    subjects=[s.model_dump() for s in profile.subjects],
                    exclusions=list(profile.exclusions),
                    vocabulary=[term.model_dump(mode="json") for term in profile.vocabulary],
                    revision=profile.revision,
                    status=profile.status.value,
                    updated_at=now,
                )
            )
            await self._session.flush()
            logger.debug(
                "profile row inserted tenant_id=%s name=%s",
                profile.tenant_id,
                profile.name,
            )
            return profile
        row = await self._row(profile.tenant_id, profile.name)
        assert row is not None
        row.subjects = [s.model_dump() for s in profile.subjects]
        row.exclusions = list(profile.exclusions)
        row.vocabulary = [term.model_dump(mode="json") for term in profile.vocabulary]
        row.revision = profile.revision
        row.status = profile.status.value
        row.updated_at = now
        await self._session.flush()
        logger.debug(
            "profile row updated tenant_id=%s name=%s status=%s",
            profile.tenant_id,
            profile.name,
            profile.status.value,
        )
        return profile

    @traced("profiles.db.profile.get")
    @timed("profiles.db.profile.get")
    async def get(self, tenant_id: str, name: str) -> TenantProfile | None:
        """Return the stored profile, or None when absent."""
        row = await self._row(tenant_id, name)
        if row is None:
            logger.debug("profile row read tenant_id=%s name=%s found=False", tenant_id, name)
            return None
        logger.debug("profile row read tenant_id=%s name=%s found=True", tenant_id, name)
        return self._to_domain(row)

    @traced("profiles.db.profile.list")
    @timed("profiles.db.profile.list")
    async def list_for_tenant(self, tenant_id: str) -> list[TenantProfile]:
        """All profiles for one tenant, in name order."""
        rows = (
            await self._session.execute(
                select(TenantProfileRow)
                .where(TenantProfileRow.tenant_id == tenant_id)
                .order_by(TenantProfileRow.name)
            )
        ).scalars()
        profiles = [self._to_domain(row) for row in rows]
        logger.debug("profile rows listed tenant_id=%s count=%d", tenant_id, len(profiles))
        return profiles

    @staticmethod
    def _to_domain(row: TenantProfileRow) -> TenantProfile:
        """Translate one row. Corrupt enums fail closed rather than guessing."""
        return TenantProfile(
            tenant_id=row.tenant_id,
            name=row.name,
            subjects=tuple(SubjectRef(**subject) for subject in row.subjects),
            exclusions=tuple(row.exclusions),
            vocabulary=tuple(
                VocabularyTerm.model_validate(entry) for entry in (row.vocabulary or ())
            ),
            revision=row.revision,
            status=ProfileStatus(row.status),
        )

    async def _row(self, tenant_id: str, name: str) -> TenantProfileRow | None:
        return (
            await self._session.execute(
                select(TenantProfileRow).where(
                    TenantProfileRow.tenant_id == tenant_id, TenantProfileRow.name == name
                )
            )
        ).scalar_one_or_none()


class GrantRepository:
    """Capability grant rows. Overlapping grants coexist; checks union them."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @traced("profiles.db.grants.issue")
    @timed("profiles.db.grants.issue")
    async def issue(self, grant: Grant) -> Grant:
        """Record one grant. Returns it as stored."""
        self._session.add(
            CapabilityGrantRow(
                tenant_id=grant.tenant_id,
                capability=grant.capability,
                datasource_id=grant.datasource_id,
                resource=grant.resource,
                max_rows=grant.limits.max_rows,
                valid_from=grant.valid_from,
                valid_until=grant.valid_until,
            )
        )
        await self._session.flush()
        logger.debug(
            "grant row issued tenant_id=%s capability=%s resource=%s",
            grant.tenant_id,
            grant.capability,
            grant.resource,
        )
        return grant

    @traced("profiles.db.grants.list")
    @timed("profiles.db.grants.list")
    async def list_for_tenant(self, tenant_id: str) -> list[Grant]:
        """All grants for one tenant, in insertion order."""
        rows = (
            await self._session.execute(
                select(CapabilityGrantRow)
                .where(CapabilityGrantRow.tenant_id == tenant_id)
                .order_by(CapabilityGrantRow.created_at)
            )
        ).scalars()
        grants = [
            Grant(
                tenant_id=row.tenant_id,
                capability=row.capability,
                datasource_id=row.datasource_id,
                resource=row.resource,
                limits=GrantLimits(max_rows=row.max_rows),
                valid_from=_utc(row.valid_from),
                valid_until=_utc(row.valid_until),
            )
            for row in rows
        ]
        logger.debug("grant rows listed tenant_id=%s count=%d", tenant_id, len(grants))
        return grants


class ProbeDefinitionRepository:
    """Probe definition rows keyed by (tenant_id, name)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @traced("profiles.db.probes.put")
    @timed("profiles.db.probes.put")
    async def put(self, definition: ProbeDefinition, tenant_id: str) -> ProbeDefinition:
        """Upsert by key. Returns the stored definition."""
        existing = (
            await self._session.execute(
                select(ProbeDefinitionRow).where(
                    ProbeDefinitionRow.tenant_id == tenant_id,
                    ProbeDefinitionRow.name == definition.name,
                )
            )
        ).scalar_one_or_none()
        if existing is None:
            self._session.add(
                ProbeDefinitionRow(
                    tenant_id=tenant_id,
                    name=definition.name,
                    datasource_id=definition.datasource_id,
                    system=definition.system,
                    kind=definition.kind,
                    timeout_ms=definition.timeout_ms,
                    parameters=dict(definition.parameters),
                )
            )
        else:
            existing.datasource_id = definition.datasource_id
            existing.system = definition.system
            existing.kind = definition.kind
            existing.timeout_ms = definition.timeout_ms
            existing.parameters = dict(definition.parameters)
        await self._session.flush()
        logger.debug(
            "probe definition row saved tenant_id=%s name=%s",
            tenant_id,
            definition.name,
        )
        return definition

    @traced("profiles.db.probes.get")
    @timed("profiles.db.probes.get")
    async def get(self, tenant_id: str, name: str) -> ProbeDefinition | None:
        """Return the stored definition, or None when absent."""
        row = (
            await self._session.execute(
                select(ProbeDefinitionRow).where(
                    ProbeDefinitionRow.tenant_id == tenant_id,
                    ProbeDefinitionRow.name == name,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            logger.debug(
                "probe definition row read tenant_id=%s name=%s found=False",
                tenant_id,
                name,
            )
            return None
        logger.debug("probe definition row read tenant_id=%s name=%s found=True", tenant_id, name)
        return ProbeDefinition(
            name=row.name,
            datasource_id=row.datasource_id,
            system=row.system,
            kind=row.kind,
            timeout_ms=row.timeout_ms,
            parameters=dict(row.parameters),
        )


class ProbeRunRepository:
    """Recorded probe outcomes, appended per tenant and probe."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @traced("profiles.db.runs.record")
    @timed("profiles.db.runs.record")
    async def record(self, tenant_id: str, result: ProbeResult) -> ProbeResult:
        """Append one outcome. Returns it as recorded."""
        self._session.add(
            ProbeRunRow(
                tenant_id=tenant_id,
                probe=result.probe,
                status=result.status.value,
                observed_at=result.observed_at,
                latency_ms=result.latency_ms,
                detail=result.detail,
            )
        )
        await self._session.flush()
        logger.debug(
            "probe run recorded tenant_id=%s probe=%s status=%s",
            tenant_id,
            result.probe,
            result.status.value,
        )
        return result

    @traced("profiles.db.runs.list")
    @timed("profiles.db.runs.list")
    async def list_for(self, tenant_id: str, probe: str) -> list[ProbeResult]:
        """Outcomes for one probe, oldest first."""
        rows = (
            await self._session.execute(
                select(ProbeRunRow)
                .where(ProbeRunRow.tenant_id == tenant_id, ProbeRunRow.probe == probe)
                .order_by(ProbeRunRow.created_at)
            )
        ).scalars()
        results = [
            ProbeResult(
                probe=row.probe,
                status=ProbeStatus(row.status),
                observed_at=_utc(row.observed_at) or row.observed_at,
                latency_ms=row.latency_ms,
                detail=row.detail,
            )
            for row in rows
        ]
        logger.debug(
            "probe runs listed tenant_id=%s probe=%s count=%d",
            tenant_id,
            probe,
            len(results),
        )
        return results


class DispatchIntentRepository:
    """Dispatch intent rows keyed by (tenant_id, dispatch_key)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @traced("profiles.db.dispatch.put")
    @timed("profiles.db.dispatch.put")
    async def put(self, intent: DispatchIntent) -> DispatchIntent:
        """Record once; replays return the recorded intent unchanged."""
        existing = await self.get(intent.tenant_id, intent.dispatch_key)
        if existing is not None:
            logger.debug(
                "dispatch intent row replayed tenant_id=%s dispatch_key=%s",
                intent.tenant_id,
                intent.dispatch_key,
            )
            return existing
        self._session.add(
            DispatchIntentRow(
                tenant_id=intent.tenant_id,
                dispatch_key=intent.dispatch_key,
                name=intent.name,
                profile=intent.profile,
                action=intent.action,
                target={
                    "datasource_id": intent.target.datasource_id,
                    "system": intent.target.system,
                },
                capability=intent.capability,
                resource=intent.resource,
                probe=intent.probe,
                not_before=intent.not_before,
                max_attempts=intent.max_attempts,
            )
        )
        await self._session.flush()
        logger.debug(
            "dispatch intent row stored tenant_id=%s dispatch_key=%s",
            intent.tenant_id,
            intent.dispatch_key,
        )
        return intent

    @traced("profiles.db.dispatch.get")
    @timed("profiles.db.dispatch.get")
    async def get(self, tenant_id: str, dispatch_key: str) -> DispatchIntent | None:
        """Return the recorded intent, or None when absent."""
        row = (
            await self._session.execute(
                select(DispatchIntentRow).where(
                    DispatchIntentRow.tenant_id == tenant_id,
                    DispatchIntentRow.dispatch_key == dispatch_key,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            logger.debug(
                "dispatch intent row read tenant_id=%s dispatch_key=%s found=False",
                tenant_id,
                dispatch_key,
            )
            return None
        logger.debug(
            "dispatch intent row read tenant_id=%s dispatch_key=%s found=True",
            tenant_id,
            dispatch_key,
        )
        return DispatchIntent(
            tenant_id=row.tenant_id,
            name=row.name,
            profile=row.profile,
            action=row.action,
            target=DispatchTarget(
                datasource_id=row.target["datasource_id"], system=row.target["system"]
            ),
            capability=row.capability,
            resource=row.resource,
            probe=row.probe,
            not_before=_utc(row.not_before),
            max_attempts=row.max_attempts,
            dispatch_key=row.dispatch_key,
        )


class AdvisoryRepository:
    """Advisory input rows, listed per tenant and profile."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @traced("profiles.db.advisories.attach")
    @timed("profiles.db.advisories.attach")
    async def attach(self, advisory: AdvisoryInput) -> AdvisoryInput:
        """Append one advisory. Returns it as stored."""
        self._session.add(
            AdvisoryInputRow(
                tenant_id=advisory.tenant_id,
                profile=advisory.profile,
                kind=advisory.kind.value,
                title=advisory.title,
                body=advisory.body,
                tags=list(advisory.tags),
            )
        )
        await self._session.flush()
        logger.debug(
            "advisory row attached tenant_id=%s profile=%s kind=%s",
            advisory.tenant_id,
            advisory.profile,
            advisory.kind.value,
        )
        return advisory

    @traced("profiles.db.advisories.list")
    @timed("profiles.db.advisories.list")
    async def list_for(self, tenant_id: str, profile: str) -> list[AdvisoryInput]:
        """Attached advisories in insertion order."""
        rows = (
            await self._session.execute(
                select(AdvisoryInputRow)
                .where(
                    AdvisoryInputRow.tenant_id == tenant_id,
                    AdvisoryInputRow.profile == profile,
                )
                .order_by(AdvisoryInputRow.created_at)
            )
        ).scalars()
        advisories = [
            AdvisoryInput(
                tenant_id=row.tenant_id,
                profile=row.profile,
                kind=AdvisoryKind(row.kind),
                title=row.title,
                body=row.body,
                tags=tuple(row.tags),
            )
            for row in rows
        ]
        logger.debug(
            "advisory rows listed tenant_id=%s profile=%s count=%d",
            tenant_id,
            profile,
            len(advisories),
        )
        return advisories


__all__ = [
    "AdvisoryRepository",
    "DispatchIntentRepository",
    "GrantRepository",
    "ProbeDefinitionRepository",
    "ProbeRunRepository",
    "TenantProfileRepository",
]
