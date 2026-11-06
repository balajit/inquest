"""Database-backed operator port implementations. Async sessions, sync-free.

Each store opens one session per method on the shared pool and commits
before returning. Validation lives in the domain and repository layers;
stores only scope the session and the tenant.
"""

from __future__ import annotations

from datetime import UTC, datetime

from inquest.foundation.logging import get_logger
from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.secrets.core.crypto import seal, unseal
from inquest.foundation.secrets.core.db_store import DbSecretStore, StoredSecret
from inquest.foundation.telemetry import timed, traced
from inquest.operator.applications import ApplicationProfile
from inquest.operator.model import Membership, Operator, OperatorUser, ProfileChange, Tenant
from inquest.operator.onboarding import OperatorRecord, review_record
from inquest.operator.persistence.bridge import run_await
from inquest.operator.persistence.repositories import (
    ApplicationRepository,
    ChangeRepository,
    CredentialRepository,
    KeyRepository,
    MembershipRepository,
    OperatorRecordRepository,
    OperatorRepository,
    TenantRepository,
    UserRepository,
)

logger = get_logger(__name__)


class DbTenantStore:
    """Tenant rows over the metadata database. Creation is root-only by policy."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("operator.store.tenant.get")
    @timed("operator.store.tenant.get")
    async def get(self, tenant_id: str) -> Tenant | None:
        """Return one tenant, or None when never created."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await TenantRepository(session).get(tenant_id)

    @traced("operator.store.tenant.create")
    @timed("operator.store.tenant.create")
    async def create(self, tenant: Tenant) -> Tenant:
        """Create the tenant row. Replays return the recorded row."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await TenantRepository(session).put(tenant)
            await session.commit()
        logger.info("tenant created tenant_id=%s", tenant.tenant_id)
        return stored

    @traced("operator.store.tenant.archive")
    @timed("operator.store.tenant.archive")
    async def archive(self, tenant_id: str) -> Tenant | None:
        """Move active to archived. None when unknown; illegal moves fail."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await TenantRepository(session).set_status(tenant_id, "archived")
            await session.commit()
        if stored is not None:
            logger.info("tenant archived tenant_id=%s", tenant_id)
        return stored


class DbUserStore:
    """User rows over the metadata database. Identity only, never standing."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("operator.store.user.ensure")
    @timed("operator.store.user.ensure")
    async def ensure(self, user: OperatorUser) -> OperatorUser:
        """Upsert by natural key. Identity rows never conflict."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await UserRepository(session).ensure(user)
            await session.commit()
        logger.debug("operator user ensured user_id=%s", user.user_id)
        return stored

    @traced("operator.store.user.get")
    @timed("operator.store.user.get")
    async def get(self, user_id: str) -> OperatorUser | None:
        """Return one user, or None when never seen."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await UserRepository(session).get(user_id)


class DbMembershipStore:
    """Membership rows over the metadata database. Grants are recorded acts."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("operator.store.membership.grant")
    @timed("operator.store.membership.grant")
    async def grant(self, membership: Membership) -> Membership:
        """Record one grant. New defaults move the user's older default."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await MembershipRepository(session).grant(membership)
            await session.commit()
        logger.info(
            "membership granted tenant_id=%s user_id=%s",
            membership.tenant_id,
            membership.user_id,
        )
        return stored

    @traced("operator.store.membership.revoke")
    @timed("operator.store.membership.revoke")
    async def revoke(self, tenant_id: str, user_id: str) -> bool:
        """Stamp revocation. False when no live row existed."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            moved = await MembershipRepository(session).revoke(tenant_id, user_id)
            await session.commit()
        if moved:
            logger.info("membership revoked tenant_id=%s user_id=%s", tenant_id, user_id)
        return moved

    @traced("operator.store.membership.list")
    @timed("operator.store.membership.list")
    async def list_for_user(self, user_id: str) -> list[Membership]:
        """All rows for one user, tenant-major. Revoked included for audit."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await MembershipRepository(session).list_for_user(user_id)

    @traced("operator.store.membership.list")
    @timed("operator.store.membership.list")
    async def list_for_tenant(self, tenant_id: str) -> list[Membership]:
        """All rows for one tenant. Tenant predicate always on."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await MembershipRepository(session).list_for_tenant(tenant_id)


class DbOperatorStore:
    """The representative entity row. Singleton by id, never tenant-scoped."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("operator.store.operator.put")
    @timed("operator.store.operator.put")
    async def put(self, operator: Operator) -> Operator:
        """Upsert the operator row by id."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await OperatorRepository(session).put(operator)
            await session.commit()
        logger.info("operator stored id=%s", operator.id)
        return stored

    @traced("operator.store.operator.get")
    @timed("operator.store.operator.get")
    async def get(self, operator_id: str) -> Operator | None:
        """Return the operator row, or None when absent."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await OperatorRepository(session).get(operator_id)


__all__ = [
    "DbApplicationStore",
    "DbChangeStore",
    "DbCredentialStore",
    "DbMembershipStore",
    "DbOperatorRecordStore",
    "DbOperatorStore",
    "DbTenantStore",
    "DbUserStore",
    "build_db_secret_store",
]


class DbOperatorRecordStore:
    """Operator records over the metadata database. Transitions validate first."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("operator.store.record.open")
    @timed("operator.store.record.open")
    async def open(self, record: OperatorRecord) -> tuple[str, OperatorRecord]:
        """Insert one record. Returns the row id plus the recorded row."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await OperatorRecordRepository(session).add(record)
            await session.commit()
        logger.info("operator record opened tenant_id=%s kind=%s", record.tenant_id, record.kind)
        return stored

    @traced("operator.store.record.get")
    @timed("operator.store.record.get")
    async def get(self, record_id: str) -> OperatorRecord | None:
        """Return one record, or None when unknown."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await OperatorRecordRepository(session).get(record_id)

    @traced("operator.store.record.transition")
    @timed("operator.store.record.transition")
    async def transition(
        self, record_id: str, to_state: str, **updates: object
    ) -> OperatorRecord | None:
        """Move one record along a legal edge. Illegal moves fail closed."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await OperatorRecordRepository(session).transition(
                record_id, to_state, **updates
            )
            await session.commit()
        if stored is not None:
            logger.info("operator record moved state=%s", to_state)
        return stored

    @traced("operator.store.record.list")
    @timed("operator.store.record.list")
    async def list_for_tenant(
        self, tenant_id: str, kind: str = ""
    ) -> list[tuple[str, OperatorRecord]]:
        """Records for one tenant, newest first. Tenant predicate always on."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await OperatorRecordRepository(session).list_for_tenant(tenant_id, kind)


class DbApplicationStore:
    """Application profiles over the metadata database. Names immutable."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("operator.store.application.put")
    @timed("operator.store.application.put")
    async def put(self, profile: ApplicationProfile) -> ApplicationProfile:
        """Upsert by natural key. Names never change; content does."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await ApplicationRepository(session).put(profile)
            await session.commit()
        logger.info("application stored tenant_id=%s name=%s", profile.tenant_id, profile.name)
        return stored

    @traced("operator.store.application.get")
    @timed("operator.store.application.get")
    async def get(self, tenant_id: str, name: str) -> ApplicationProfile | None:
        """Return one application, or None when never onboarded."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await ApplicationRepository(session).get(tenant_id, name)

    @traced("operator.store.application.list")
    @timed("operator.store.application.list")
    async def list_for_tenant(self, tenant_id: str) -> list[ApplicationProfile]:
        """All applications for one tenant, in name order."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await ApplicationRepository(session).list_for_tenant(tenant_id)


class DbCredentialStore:
    """Encrypted credentials over the metadata database. Bytes stay inside."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("operator.store.credential.put")
    @timed("operator.store.credential.put")
    async def put(
        self, tenant_id: str, name: str, provider: str, plaintext: bytes, scopes: tuple[str, ...]
    ) -> None:
        """Encrypt under the tenant key and upsert. Replays rotate in place."""
        if not plaintext:
            raise ValueError("refusing to store empty credential")
        async with self._pool.session(DatabaseName.METADATA) as session:
            key = await KeyRepository(session).get_or_create(tenant_id)
            await CredentialRepository(session).put(
                tenant_id, name, provider, seal(plaintext, key), scopes
            )
            await session.commit()
        logger.info("credential stored tenant_id=%s name=%s", tenant_id, name)

    async def fetch_material(self, tenant_id: str, name: str) -> StoredSecret | None:
        """Ciphertext plus key for one credential. None on absence."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            row = await CredentialRepository(session).get(tenant_id, name)
            if row is None:
                return None
            key = await KeyRepository(session).get_or_create(tenant_id)
            return StoredSecret(ciphertext=bytes(row.ciphertext), key=key)

    async def fetch_plaintext(self, tenant_id: str, name: str) -> bytes | None:
        """Decrypt one credential for in-memory use. None on absence."""
        material = await self.fetch_material(tenant_id, name)
        if material is None:
            return None
        return unseal(material.ciphertext, material.key)

    @traced("operator.store.credential.revoke")
    @timed("operator.store.credential.revoke")
    async def revoke(self, tenant_id: str, name: str) -> bool:
        """Mark revoked; in-flight uses finish, new uses fail. False when absent."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            moved = await CredentialRepository(session).revoke(tenant_id, name)
            await session.commit()
        if moved:
            logger.info("credential revoked tenant_id=%s name=%s", tenant_id, name)
        return moved

    @traced("operator.store.credential.list")
    @timed("operator.store.credential.list")
    async def list_for_tenant(self, tenant_id: str) -> list[str]:
        """Active credential names for one tenant. Values never listed."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            rows = await CredentialRepository(session).list_for_tenant(tenant_id)
        return [row.name for row in rows]


class DbChangeStore:
    """Append-only change log. Inserts only; reads are oldest-first."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("operator.store.change.append")
    @timed("operator.store.change.append")
    async def append(self, change: ProfileChange) -> ProfileChange:
        """Insert one change row. No read-modify-write, no upsert."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await ChangeRepository(session).append(change)
            await session.commit()
        logger.debug(
            "profile change stored tenant_id=%s field=%s",
            change.tenant_id,
            change.field,
        )
        return stored

    @traced("operator.store.change.list")
    @timed("operator.store.change.list")
    async def list_for_profile(self, tenant_id: str, profile_name: str) -> list[ProfileChange]:
        """Change history for one profile, oldest first."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await ChangeRepository(session).list_for_profile(tenant_id, profile_name)

    @traced("operator.store.change.review")
    @timed("operator.store.change.review")
    async def review(
        self, record_id: str, reviewer: str, decision: str, approved_revision: str = ""
    ) -> OperatorRecord | None:
        """Decide a record in review. Unknown ids and illegal moves fail closed."""
        from inquest.operator.persistence.repositories import OperatorRecordRepository

        async with self._pool.session(DatabaseName.METADATA) as session:
            current = await OperatorRecordRepository(session).get(record_id)
            if current is None:
                return None
            moved = review_record(current, reviewer, decision, approved_revision)
            stored = await OperatorRecordRepository(session).transition(
                record_id,
                moved.state,
                reviewer=moved.reviewer,
                decision=moved.decision,
                approved_revision=moved.approved_revision,
                decided_at=datetime.now(UTC),
            )
            await session.commit()
        if stored is not None:
            logger.info("operator record decided state=%s", stored.state)
        return stored

    @traced("operator.store.change.stuck")
    @timed("operator.store.change.stuck")
    async def stuck_records(
        self, tenant_id: str, older_than: datetime
    ) -> list[tuple[str, OperatorRecord]]:
        """Open records older than the cutoff. Feeds the janitor, never advances."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await ChangeRepository(session).stuck_records(tenant_id, older_than)


def build_db_secret_store(pool: EnginePool) -> DbSecretStore:
    """Wire the foundation DbSecretStore to operator rows via the sync bridge."""
    store = DbCredentialStore(pool)

    def fetch_row(tenant_id: str, name: str) -> StoredSecret | None:
        return run_await(store.fetch_material(tenant_id, name))

    return DbSecretStore(fetch_row)
