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
from inquest.operator.applications import ApplicationProfile, RepoCandidate
from inquest.operator.auth import LocalCredential
from inquest.operator.credentials import CredentialSummary
from inquest.operator.datasources import TenantDatasource
from inquest.operator.model import Membership, Operator, OperatorUser, ProfileChange, Tenant
from inquest.operator.onboarding import OperatorRecord, review_record
from inquest.operator.persistence.bridge import run_await
from inquest.operator.persistence.models import OperatorRow
from inquest.operator.persistence.repositories import (
    ApplicationRepository,
    CandidateRepository,
    ChangeRepository,
    CloneRunRepository,
    CredentialRepository,
    DatasourceCatalogRepository,
    KeyRepository,
    MembershipRepository,
    OperatorKeyRepository,
    OperatorRecordRepository,
    OperatorRepository,
    OperatorSecretRepository,
    SweepRunRepository,
    TenantRepository,
    UserRepository,
)
from inquest.operator.run_records import CloneRunRecord, SweepRunRecord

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

    @traced("operator.store.tenant.list")
    @timed("operator.store.tenant.list")
    async def list_for_operator(self, operator_id: str) -> list[Tenant]:
        """All tenants of one operator. Operator predicate always on."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await TenantRepository(session).list_for_operator(operator_id)

    @traced("operator.store.tenant.list_all")
    @timed("operator.store.tenant.list_all")
    async def list_all(self) -> list[Tenant]:
        """Every tenant. System loops only, never a route."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await TenantRepository(session).list_all()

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

    @traced("operator.store.tenant.profile")
    @timed("operator.store.tenant.profile")
    async def set_profile(
        self, tenant_id: str, display_name: str | None, contact: str | None
    ) -> Tenant | None:
        """Update display name and contact. None when unknown."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await TenantRepository(session).set_profile(tenant_id, display_name, contact)
            await session.commit()
        if stored is not None:
            logger.info("tenant profile updated tenant_id=%s", tenant_id)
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

    async def get_local_credential(self, user_id: str) -> LocalCredential | None:
        """Local-door state. Hash never leaves the store layer."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await UserRepository(session).get_local_credential(user_id)

    @traced("operator.store.user.credential")
    @timed("operator.store.user.credential")
    async def set_local_credential(self, user_id: str, salt_hex: str, hash_hex: str) -> bool:
        """Set a user's password. False when unknown."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await UserRepository(session).set_local_credential(user_id, salt_hex, hash_hex)
            await session.commit()
        return stored

    @traced("operator.store.user.credential")
    @timed("operator.store.user.credential")
    async def clear_local_credential(self, user_id: str) -> bool:
        """Remove a user's password. False when unknown or absent."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await UserRepository(session).clear_local_credential(user_id)
            await session.commit()
        return stored

    async def update_attempts(
        self, user_id: str, attempts: int, locked_until: datetime | None
    ) -> bool:
        """Record one attempt outcome. False when unknown."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await UserRepository(session).update_attempts(user_id, attempts, locked_until)
            await session.commit()
        return stored

    @traced("operator.store.user.credential")
    @timed("operator.store.user.credential")
    async def set_local_disabled(self, user_id: str, disabled: bool) -> bool:
        """Cut a user over to SSO-only or back. False when unknown."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await UserRepository(session).set_local_disabled(user_id, disabled)
            await session.commit()
        return stored

    @traced("operator.store.user.profile")
    @timed("operator.store.user.profile")
    async def set_profile(
        self, user_id: str, display_name: str | None, contact: str | None
    ) -> OperatorUser | None:
        """Update display name and contact. None when unknown."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await UserRepository(session).set_profile(user_id, display_name, contact)
            await session.commit()
        if stored is not None:
            logger.info("user profile updated user_id=%s", user_id)
        return stored

    @traced("operator.store.user.list")
    @timed("operator.store.user.list")
    async def list_for_operator(self, operator_id: str) -> list[OperatorUser]:
        """All users of one operator. Operator predicate always on."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await UserRepository(session).list_for_operator(operator_id)

    async def get_by_external(self, subject: str, issuer: str) -> OperatorUser | None:
        """Resolve one user by IdP attestation. None when never linked."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await UserRepository(session).get_by_external(subject, issuer)

    @traced("operator.store.user.sso")
    @timed("operator.store.user.sso")
    async def set_external(self, user_id: str, subject: str, issuer: str) -> OperatorUser | None:
        """Bind an IdP attestation. None when the user is unknown."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await UserRepository(session).set_external(user_id, subject, issuer)
            await session.commit()
        return stored

    async def clear_external(self, user_id: str) -> bool:
        """Unlink one user's IdP attestation. False when unknown or already unlinked."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            cleared = await UserRepository(session).clear_external(user_id)
            await session.commit()
        return cleared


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

    async def count(self) -> int:
        """Operator row count. Zero means the estate is not bootstrapped."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await OperatorRepository(session).count()

    async def sole(self) -> Operator | None:
        """The operator when exactly one exists. None otherwise."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await OperatorRepository(session).sole()

    async def list(self) -> list[Operator]:
        """Every operator by id. Estates are small; the landing page needs the set."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await OperatorRepository(session).list()

    async def find_by_external(self, subject: str, issuer: str) -> Operator | None:
        """Operator bound to one IdP subject, or None. Powers SSO root signin."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await OperatorRepository(session).find_by_external(subject, issuer)

    async def get_local_credential(self, operator_id: str) -> LocalCredential | None:
        """Root credential state. Hash never leaves the store layer."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await OperatorRepository(session).get_local_credential(operator_id)

    @traced("operator.store.operator.credential")
    @timed("operator.store.operator.credential")
    async def set_local_credential(self, operator_id: str, salt_hex: str, hash_hex: str) -> bool:
        """Set the root password. False when unknown."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await OperatorRepository(session).set_local_credential(
                operator_id, salt_hex, hash_hex
            )
            await session.commit()
        return stored

    @traced("operator.store.operator.credential")
    @timed("operator.store.operator.credential")
    async def clear_local_credential(self, operator_id: str) -> bool:
        """Remove the root password. False when unknown or absent."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await OperatorRepository(session).clear_local_credential(operator_id)
            await session.commit()
        return stored

    async def update_attempts(
        self, operator_id: str, attempts: int, locked_until: datetime | None
    ) -> bool:
        """Record one attempt outcome. False when unknown."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await OperatorRepository(session).update_attempts(
                operator_id, attempts, locked_until
            )
            await session.commit()
        return stored

    @traced("operator.store.operator.credential")
    @timed("operator.store.operator.credential")
    async def set_local_disabled(self, operator_id: str, disabled: bool) -> bool:
        """Cut the root over to SSO-only or back. False when unknown."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await OperatorRepository(session).set_local_disabled(operator_id, disabled)
            await session.commit()
        return stored


__all__ = [
    "DbApplicationStore",
    "DbCandidateStore",
    "DbChangeStore",
    "DbCredentialStore",
    "DbDatasourceCatalogStore",
    "DbMembershipStore",
    "DbOperatorRecordStore",
    "DbOperatorSecretStore",
    "DbOperatorStore",
    "DbSignupStore",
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

    @traced("operator.store.application.delete")
    @timed("operator.store.application.delete")
    async def delete(self, tenant_id: str, name: str) -> bool:
        """Remove one application row. False when absent; idempotent."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            removed = await ApplicationRepository(session).delete(tenant_id, name)
            await session.commit()
        logger.info("application deleted tenant_id=%s name=%s", tenant_id, name)
        return removed


class DbCandidateStore:
    """Enumerated org repos under a profile. Snapshot plus decision state."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("operator.store.candidate.upsert")
    @timed("operator.store.candidate.upsert")
    async def upsert_known(
        self,
        tenant_id: str,
        profile_name: str,
        org: str,
        entries: tuple[tuple[str, str, str], ...],
    ) -> dict[str, int]:
        """Snapshot one org enumeration. Entries are (root, display, remote_id)."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            counts = await CandidateRepository(session).upsert_known(
                tenant_id, profile_name, org, entries
            )
            await session.commit()
        logger.info(
            "candidates enumerated tenant_id=%s profile=%s org=%s new=%d stale=%d",
            tenant_id,
            profile_name,
            org,
            counts["new"],
            counts["stale"],
        )
        return counts

    @traced("operator.store.candidate.list")
    @timed("operator.store.candidate.list")
    async def list_for_profile(self, tenant_id: str, profile_name: str) -> list[RepoCandidate]:
        """All candidates for one profile, ordered by org then repo."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await CandidateRepository(session).list_for_profile(tenant_id, profile_name)

    @traced("operator.store.candidate.select")
    @timed("operator.store.candidate.select")
    async def set_selected(
        self,
        tenant_id: str,
        profile_name: str,
        roots: tuple[str, ...] | None,
        org: str | None,
        value: bool,
    ) -> int:
        """Flip the admin's selected flag. Returns the changed count."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            changed = await CandidateRepository(session).set_selected(
                tenant_id, profile_name, roots, org, value
            )
            await session.commit()
        logger.info(
            "candidates selection set tenant_id=%s profile=%s value=%s changed=%d",
            tenant_id,
            profile_name,
            value,
            changed,
        )
        return changed

    @traced("operator.store.candidate.claim")
    @timed("operator.store.candidate.claim")
    async def claim_for_run(
        self, tenant_id: str, profile_name: str, roots: tuple[str, ...] | None
    ) -> list[RepoCandidate]:
        """Move selected rows to queued for one processing run."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            claimed = await CandidateRepository(session).claim_for_run(
                tenant_id, profile_name, roots
            )
            await session.commit()
        logger.info(
            "candidates claimed tenant_id=%s profile=%s count=%d",
            tenant_id,
            profile_name,
            len(claimed),
        )
        return claimed

    @traced("operator.store.candidate.advance")
    @timed("operator.store.candidate.advance")
    async def advance_stage(
        self,
        tenant_id: str,
        profile_name: str,
        repo_root: str,
        stage: str,
        outcome: str = "",
        detail: str = "",
    ) -> bool:
        """Move one row forward in its lifecycle. False when absent."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            moved = await CandidateRepository(session).advance_stage(
                tenant_id, profile_name, repo_root, stage, outcome, detail
            )
            await session.commit()
        logger.debug(
            "candidate advanced tenant_id=%s profile=%s repo_root=%s stage=%s",
            tenant_id,
            profile_name,
            repo_root,
            stage,
        )
        return moved

    @traced("operator.store.candidate.delete_profile")
    @timed("operator.store.candidate.delete_profile")
    async def delete_for_profile(self, tenant_id: str, profile_name: str) -> int:
        """Remove every candidate of one profile. Selection dies with it."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            removed = await CandidateRepository(session).delete_for_profile(tenant_id, profile_name)
            await session.commit()
        logger.info(
            "candidates deleted tenant_id=%s profile=%s removed=%d",
            tenant_id,
            profile_name,
            removed,
        )
        return removed

    @traced("operator.store.candidate.delete_org")
    @timed("operator.store.candidate.delete_org")
    async def delete_for_org(self, tenant_id: str, profile_name: str, org: str) -> int:
        """Drop one disclaimed org's snapshots."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            removed = await CandidateRepository(session).delete_for_org(
                tenant_id, profile_name, org
            )
            await session.commit()
        logger.info(
            "candidates org deleted tenant_id=%s profile=%s org=%s removed=%d",
            tenant_id,
            profile_name,
            org,
            removed,
        )
        return removed


class DbDatasourceCatalogStore:
    """Tenant datasource definitions over the metadata database. Names only."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("operator.store.datasource.put")
    @timed("operator.store.datasource.put")
    async def put(self, entry: TenantDatasource) -> TenantDatasource:
        """Upsert one definition by natural key. Scope edits unverify."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await DatasourceCatalogRepository(session).put(entry)
            await session.commit()
        logger.info(
            "datasource catalog stored tenant_id=%s datasource_id=%s",
            entry.tenant_id,
            entry.datasource_id,
        )
        return stored

    @traced("operator.store.datasource.get")
    @timed("operator.store.datasource.get")
    async def get(self, tenant_id: str, datasource_id: str) -> TenantDatasource | None:
        """Return one definition, or None when never defined."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await DatasourceCatalogRepository(session).get(tenant_id, datasource_id)

    @traced("operator.store.datasource.list")
    @timed("operator.store.datasource.list")
    async def list_for_tenant(self, tenant_id: str) -> list[TenantDatasource]:
        """All definitions for one tenant, in datasource_id order."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await DatasourceCatalogRepository(session).list_for_tenant(tenant_id)

    @traced("operator.store.datasource.delete")
    @timed("operator.store.datasource.delete")
    async def delete(self, tenant_id: str, datasource_id: str) -> bool:
        """Remove one definition. False when absent; idempotent."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            removed = await DatasourceCatalogRepository(session).delete(tenant_id, datasource_id)
            await session.commit()
        logger.info(
            "datasource catalog deleted tenant_id=%s datasource_id=%s",
            tenant_id,
            datasource_id,
        )
        return removed

    @traced("operator.store.datasource.verify")
    @timed("operator.store.datasource.verify")
    async def set_verified(
        self, tenant_id: str, datasource_id: str, verified: bool
    ) -> TenantDatasource | None:
        """Flip verified after a probe. None when never defined."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await DatasourceCatalogRepository(session).set_verified(
                tenant_id, datasource_id, verified
            )
            await session.commit()
        logger.info(
            "datasource catalog verified tenant_id=%s datasource_id=%s verified=%s",
            tenant_id,
            datasource_id,
            verified,
        )
        return stored


class DbCredentialStore:
    """Encrypted credentials over the metadata database. Bytes stay inside."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("operator.store.credential.put")
    @timed("operator.store.credential.put")
    async def put(
        self, tenant_id: str, name: str, provider: str, plaintext: bytes, scopes: tuple[str, ...]
    ) -> None:
        """Encrypt under the tenant key and upsert. Replays rotate in place.

        Db provider rows are sealed KV path pointers written by the Bao
        router after the DSN lands in Bao; the fail-closed signal for direct
        db submits is supports_provider, enforced before any put.
        """
        if not plaintext:
            raise ValueError("refusing to store empty credential")
        async with self._pool.session(DatabaseName.METADATA) as session:
            key = await KeyRepository(session).get_or_create(tenant_id)
            await CredentialRepository(session).put(
                tenant_id, name, provider, seal(plaintext, key), scopes
            )
            await session.commit()
        logger.info("credential stored tenant_id=%s name=%s", tenant_id, name)

    def supports_provider(self, provider: str) -> bool:
        """Envelope takes github tokens; db secrets fail closed to the Bao router."""
        return provider != "db"

    async def fetch_material(self, tenant_id: str, name: str) -> StoredSecret | None:
        """Ciphertext plus key for one credential. None on absence."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            row = await CredentialRepository(session).get(tenant_id, name)
            if row is None:
                return None
            key = await KeyRepository(session).get_or_create(tenant_id)
            return StoredSecret(ciphertext=bytes(row.ciphertext), key=key)

    @traced("operator.store.credential.provider")
    @timed("operator.store.credential.provider")
    async def provider_of(self, tenant_id: str, name: str) -> str | None:
        """Provider tag for one active credential. None on absence or revocation."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            row = await CredentialRepository(session).get(tenant_id, name)
            if row is None:
                return None
            logger.debug("credential provider read tenant_id=%s name=%s", tenant_id, name)
            return row.provider

    async def fetch_plaintext(self, tenant_id: str, name: str) -> bytes | None:
        """Decrypt one credential for in-memory use. None on absence."""
        material = await self.fetch_material(tenant_id, name)
        if material is None:
            return None
        return unseal(material.ciphertext, material.key)

    @traced("operator.store.credential.summaries")
    @timed("operator.store.credential.summaries")
    async def list_summaries(self, tenant_id: str) -> list[CredentialSummary]:
        """Active credential descriptors. Values never leave the store."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            rows = await CredentialRepository(session).list_for_tenant(tenant_id)
        return [
            CredentialSummary(
                name=row.name, provider=row.provider, scopes=tuple(row.scopes_observed)
            )
            for row in rows
        ]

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


class DbOperatorSecretStore:
    """Operator-scoped secrets (OIDC client secret). Bytes stay inside."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("operator.store.operator_secret.put")
    @timed("operator.store.operator_secret.put")
    async def put(self, operator_id: str, name: str, plaintext: bytes) -> None:
        """Encrypt under the operator key and upsert. Replays rotate in place."""
        if not plaintext:
            raise ValueError("refusing to store empty secret")
        async with self._pool.session(DatabaseName.METADATA) as session:
            key = await OperatorKeyRepository(session).get_or_create(operator_id)
            await OperatorSecretRepository(session).put(operator_id, name, seal(plaintext, key))
            await session.commit()
        logger.info("operator secret stored operator_id=%s name=%s", operator_id, name)

    async def fetch_plaintext(self, operator_id: str, name: str) -> bytes | None:
        """Decrypt one secret for in-memory use. None on absence."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            row = await OperatorSecretRepository(session).get(operator_id, name)
            if row is None:
                return None
            key = await OperatorKeyRepository(session).get_or_create(operator_id)
            return unseal(bytes(row.ciphertext), key)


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


class DbSignupStore:
    """Empty-state bootstrap. Operator plus root credential, nothing else."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("operator.store.signup")
    @timed("operator.store.signup")
    async def signup(
        self,
        operator: Operator,
        root_salt_hex: str,
        root_hash_hex: str,
    ) -> None:
        """Create the operator row and its root credential together."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            await OperatorRepository(session).put(operator)
            operator_row = await session.get(OperatorRow, operator.id)
            assert operator_row is not None
            operator_row.password_salt = root_salt_hex
            operator_row.password_hash = root_hash_hex
            await session.commit()
        logger.info("estate bootstrapped operator_id=%s", operator.id)


class DbSweepRunStore:
    """Durable sweep handles. Tenant predicate always on; no new RLS."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("operator.store.sweep_run.put")
    @timed("operator.store.sweep_run.put")
    async def put(self, record: SweepRunRecord) -> SweepRunRecord:
        """Upsert one sweep run by run_id. Replays return the recorded row."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await SweepRunRepository(session).put(record)
            await session.commit()
        logger.debug(
            "sweep run stored tenant_id=%s run_id=%s state=%s",
            record.tenant_id,
            record.run_id,
            record.state,
        )
        return stored

    @traced("operator.store.sweep_run.get")
    @timed("operator.store.sweep_run.get")
    async def get(self, run_id: str) -> SweepRunRecord | None:
        """Return one run by id, or None when never started."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await SweepRunRepository(session).get(run_id)

    @traced("operator.store.sweep_run.latest")
    @timed("operator.store.sweep_run.latest")
    async def latest_for_datasource(
        self, tenant_id: str, datasource_id: str
    ) -> SweepRunRecord | None:
        """Latest run for one datasource, or None when never swept."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await SweepRunRepository(session).latest_for_datasource(tenant_id, datasource_id)

    @traced("operator.store.sweep_run.replay")
    @timed("operator.store.sweep_run.replay")
    async def find_by_idempotency(
        self, tenant_id: str, datasource_id: str, idempotency_key: str
    ) -> SweepRunRecord | None:
        """Replay key lookup. Empty keys never match."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await SweepRunRepository(session).find_by_idempotency(
                tenant_id, datasource_id, idempotency_key
            )

    @traced("operator.store.sweep_run.reconcile")
    @timed("operator.store.sweep_run.reconcile")
    async def mark_interrupted(self, tenant_id: str) -> int:
        """Fail running rows after a restart. Returns the marked count."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            marked = await SweepRunRepository(session).mark_interrupted(tenant_id)
            await session.commit()
        if marked:
            logger.warning("sweep runs interrupted tenant_id=%s marked=%d", tenant_id, marked)
        return marked


class DbCloneRunStore:
    """Durable clone handles. Tenant predicate always on; no new RLS."""

    def __init__(self, pool: EnginePool) -> None:
        self._pool = pool

    @traced("operator.store.clone_run.put")
    @timed("operator.store.clone_run.put")
    async def put(self, record: CloneRunRecord) -> CloneRunRecord:
        """Upsert one clone run by run_id. Replays return the recorded row."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            stored = await CloneRunRepository(session).put(record)
            await session.commit()
        logger.debug(
            "clone run stored tenant_id=%s run_id=%s state=%s",
            record.tenant_id,
            record.run_id,
            record.state,
        )
        return stored

    @traced("operator.store.clone_run.get")
    @timed("operator.store.clone_run.get")
    async def get(self, run_id: str) -> CloneRunRecord | None:
        """Return one run by id, or None when never started."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await CloneRunRepository(session).get(run_id)

    @traced("operator.store.clone_run.latest")
    @timed("operator.store.clone_run.latest")
    async def latest_for_repo(
        self, tenant_id: str, repo_root: str, branch: str = ""
    ) -> CloneRunRecord | None:
        """Latest run for one repo, or None when never captured."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            return await CloneRunRepository(session).latest_for_repo(tenant_id, repo_root, branch)

    @traced("operator.store.clone_run.reconcile")
    @timed("operator.store.clone_run.reconcile")
    async def requeue_cloning(self, tenant_id: str) -> int:
        """Move cloning rows back to queued after a restart. Returns count."""
        async with self._pool.session(DatabaseName.METADATA) as session:
            marked = await CloneRunRepository(session).requeue_cloning(tenant_id)
            await session.commit()
        if marked:
            logger.warning("clone runs requeued tenant_id=%s marked=%d", tenant_id, marked)
        return marked


def build_db_secret_store(pool: EnginePool) -> DbSecretStore:
    """Wire the foundation DbSecretStore to operator rows via the sync bridge."""
    store = DbCredentialStore(pool)

    def fetch_row(tenant_id: str, name: str) -> StoredSecret | None:
        return run_await(store.fetch_material(tenant_id, name))

    return DbSecretStore(fetch_row)
