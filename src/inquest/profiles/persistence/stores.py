"""Database-backed port implementations. Sync signatures, async sessions.

Each store opens one session per method on the shared bridge loop, runs the
same validation the in-memory services enforce, commits, and returns. The
pure validators (transition rules, grant checks) are shared, not duplicated:
only the storage mechanism differs, which is exactly what the contract
tests pin down.
"""

from __future__ import annotations

from datetime import datetime

from inquest.foundation.logging import get_logger
from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.telemetry import timed, traced
from inquest.profiles.advisory import (
    AdvisoryInput,
    AdvisoryRejectedError,
    AdvisoryRejectReason,
)
from inquest.profiles.dispatch import (
    DispatchIntent,
    DispatchRejectedError,
    DispatchRejectReason,
)
from inquest.profiles.grants import Grant, GrantReason, GrantVerdict, check_grants
from inquest.profiles.model import ProfileStatus, TenantProfile, transition_profile
from inquest.profiles.persistence.bridge import run_await
from inquest.profiles.persistence.repositories import (
    AdvisoryRepository,
    DispatchIntentRepository,
    GrantRepository,
    TenantProfileRepository,
)

logger = get_logger(__name__)


class DbProfileStore:
    """ProfilePort backed by the metadata database. Enforces lifecycle on write."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("profiles.store.profile.get")
    @timed("profiles.store.profile.get")
    def get(self, tenant_id: str, name: str) -> TenantProfile | None:
        """Return the stored profile, or None when absent."""
        return run_await(self._get(tenant_id, name))

    @traced("profiles.store.profile.list")
    @timed("profiles.store.profile.list")
    def list_for_tenant(self, tenant_id: str) -> list[TenantProfile]:
        """All profiles for one tenant, in name order."""
        return run_await(self._list_for_tenant(tenant_id))

    async def _list_for_tenant(self, tenant_id: str) -> list[TenantProfile]:
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await TenantProfileRepository(session).list_for_tenant(tenant_id)

    async def _get(self, tenant_id: str, name: str) -> TenantProfile | None:
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await TenantProfileRepository(session).get(tenant_id, name)

    @traced("profiles.store.profile.put")
    @timed("profiles.store.profile.put")
    def put(self, profile: TenantProfile) -> TenantProfile:
        """Upsert with lifecycle validation. Identical rewrites pass through."""
        stored = run_await(self._put(profile))
        logger.info(
            "profile stored tenant_id=%s name=%s status=%s",
            stored.tenant_id,
            stored.name,
            stored.status.value,
        )
        return stored

    async def _put(self, profile: TenantProfile) -> TenantProfile:
        async with self._pool.session(DatabaseName.METADATA) as session:
            repo = TenantProfileRepository(session)
            existing = await repo.get(profile.tenant_id, profile.name)
            if existing is not None and existing != profile:
                if existing.status != profile.status:
                    transition_profile(existing, profile.status)
            stored = await repo.put(profile)
            await session.commit()
            return stored


class DbGrantStore:
    """GrantPort backed by the metadata database. Checks run the pure evaluator."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("profiles.store.grants.issue")
    @timed("profiles.store.grants.issue")
    def issue(self, grant: Grant) -> Grant:
        """Record one grant. Returns it as stored."""
        stored = run_await(self._issue(grant))
        logger.info(
            "grant issued tenant_id=%s capability=%s datasource_id=%s resource=%s",
            stored.tenant_id,
            stored.capability,
            stored.datasource_id,
            stored.resource,
        )
        return stored

    async def _issue(self, grant: Grant) -> Grant:
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await GrantRepository(session).issue(grant)
            await session.commit()
            return stored

    @traced("profiles.store.grants.check")
    @timed("profiles.store.grants.check")
    def check(
        self,
        tenant_id: str,
        capability: str,
        datasource_id: str,
        resource: str,
        requested_rows: int | None = None,
        at: datetime | None = None,
    ) -> GrantVerdict:
        """Check a request against stored grants. Default-deny."""
        verdict = run_await(
            self._check(tenant_id, capability, datasource_id, resource, requested_rows, at)
        )
        if not verdict.allow:
            logger.info(
                "grant check refused tenant_id=%s capability=%s resource=%s reason=%s",
                tenant_id,
                capability,
                resource,
                verdict.reason.value,
            )
        return verdict

    async def _check(
        self,
        tenant_id: str,
        capability: str,
        datasource_id: str,
        resource: str,
        requested_rows: int | None,
        at: datetime | None,
    ) -> GrantVerdict:
        async with self._pool.session(DatabaseName.METADATA) as session:
            grants = await GrantRepository(session).list_for_tenant(tenant_id)
            return check_grants(
                grants, tenant_id, capability, datasource_id, resource, requested_rows, at
            )


class DbDispatchStore:
    """DispatchPort backed by the metadata database. Validates, then records."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("profiles.store.dispatch")
    @timed("profiles.store.dispatch")
    def dispatch(self, intent: DispatchIntent, at: datetime | None = None) -> DispatchIntent:
        """Validate against stored profile and grants, then record idempotently."""
        return run_await(self._dispatch(intent, at))

    async def _dispatch(self, intent: DispatchIntent, at: datetime | None) -> DispatchIntent:
        async with self._pool.session(DatabaseName.METADATA) as session:
            intents = DispatchIntentRepository(session)
            recorded = await intents.get(intent.tenant_id, intent.dispatch_key)
            if recorded is not None:
                logger.info(
                    "dispatch intent replayed tenant_id=%s dispatch_key=%s",
                    intent.tenant_id,
                    intent.dispatch_key,
                )
                return recorded
            profile = await TenantProfileRepository(session).get(intent.tenant_id, intent.profile)
            if profile is None:
                logger.warning(
                    "dispatch rejected tenant_id=%s dispatch_key=%s reason=no_profile profile=%s",
                    intent.tenant_id,
                    intent.dispatch_key,
                    intent.profile,
                )
                raise DispatchRejectedError(
                    DispatchRejectReason.NO_PROFILE,
                    f"no profile {intent.profile!r} for tenant {intent.tenant_id!r}",
                )
            if profile.status is not ProfileStatus.ACTIVE:
                logger.warning(
                    "dispatch rejected tenant_id=%s dispatch_key=%s "
                    "reason=profile_not_active status=%s",
                    intent.tenant_id,
                    intent.dispatch_key,
                    profile.status.value,
                )
                raise DispatchRejectedError(
                    DispatchRejectReason.PROFILE_NOT_ACTIVE,
                    f"profile {intent.profile!r} is {profile.status.value}",
                )
            grants = await GrantRepository(session).list_for_tenant(intent.tenant_id)
            verdict = check_grants(
                grants,
                intent.tenant_id,
                intent.capability,
                intent.target.datasource_id,
                intent.resource,
                None,
                at,
            )
            if not verdict.allow:
                reason = (
                    DispatchRejectReason.NO_GRANT
                    if verdict.reason is GrantReason.NO_MATCH
                    else DispatchRejectReason.GRANT_INVALID
                )
                logger.warning(
                    "dispatch rejected tenant_id=%s dispatch_key=%s reason=%s grant_reason=%s",
                    intent.tenant_id,
                    intent.dispatch_key,
                    reason.value,
                    verdict.reason.value,
                )
                raise DispatchRejectedError(reason, verdict.detail)
            stored = await intents.put(intent)
            await session.commit()
            logger.info(
                "dispatch intent recorded tenant_id=%s dispatch_key=%s action=%s",
                intent.tenant_id,
                intent.dispatch_key,
                intent.action,
            )
            return stored


class DbAdvisoryStore:
    """AdvisoryPort backed by the metadata database. Attaches require a profile."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("profiles.store.advisories.attach")
    @timed("profiles.store.advisories.attach")
    def attach(self, advisory: AdvisoryInput) -> AdvisoryInput:
        """Attach one advisory. Unknown profiles refuse."""
        return run_await(self._attach(advisory))

    async def _attach(self, advisory: AdvisoryInput) -> AdvisoryInput:
        async with self._pool.session(DatabaseName.METADATA) as session:
            profile = await TenantProfileRepository(session).get(
                advisory.tenant_id, advisory.profile
            )
            if profile is None:
                logger.warning(
                    "advisory rejected tenant_id=%s profile=%s reason=no_profile",
                    advisory.tenant_id,
                    advisory.profile,
                )
                raise AdvisoryRejectedError(
                    AdvisoryRejectReason.NO_PROFILE,
                    f"no profile {advisory.profile!r} for tenant {advisory.tenant_id!r}",
                )
            stored = await AdvisoryRepository(session).attach(advisory)
            await session.commit()
            logger.info(
                "advisory attached tenant_id=%s profile=%s kind=%s",
                advisory.tenant_id,
                advisory.profile,
                advisory.kind.value,
            )
            return stored

    @traced("profiles.store.advisories.list")
    @timed("profiles.store.advisories.list")
    def list_for(self, tenant_id: str, profile: str) -> list[AdvisoryInput]:
        """Attached advisories in insertion order."""
        return run_await(self._list_for(tenant_id, profile))

    async def _list_for(self, tenant_id: str, profile: str) -> list[AdvisoryInput]:
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await AdvisoryRepository(session).list_for(tenant_id, profile)


__all__ = ["DbAdvisoryStore", "DbDispatchStore", "DbGrantStore", "DbProfileStore"]
