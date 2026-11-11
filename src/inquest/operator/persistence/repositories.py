"""Operator repositories. Sessions in, domain values out; never engines.

Every row access predicates on tenant_id except the operator singleton.
Natural-key upserts make every write replay-safe: the same content replays
the recorded row instead of duplicating it.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from inquest.foundation.logging import get_logger
from inquest.operator.applications import ApplicationProfile, RepoCandidate
from inquest.operator.auth import LocalCredential
from inquest.operator.datasources import TenantDatasource
from inquest.operator.model import (
    Membership,
    MembershipRole,
    Operator,
    OperatorUser,
    ProfileChange,
    SsoKind,
    Tenant,
)
from inquest.operator.onboarding import OperatorRecord, RecordTransitionError, transition_record
from inquest.operator.persistence.models import (
    ApplicationProfileRow,
    DatasourceSweepRunRow,
    InquestUserRow,
    MembershipRow,
    OperatorKeyRow,
    OperatorRecordRow,
    OperatorRow,
    OperatorSecretRow,
    ProfileChangeRow,
    ProfileRepoCandidateRow,
    RepoCloneRunRow,
    TenantCredentialRow,
    TenantDatasourceRow,
    TenantKeyRow,
    TenantRow,
)
from inquest.operator.run_records import CloneRunRecord, SweepRunRecord

logger = get_logger(__name__)


def _utcnow() -> datetime:
    """UTC now for revocation stamps. Naive datetimes never reach rows."""
    return datetime.now(UTC)


def _as_utc(value: datetime | None) -> datetime | None:
    """Storage contract is UTC; sqlite drops the marker, so reattach on read."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _membership_to_domain(row: MembershipRow) -> Membership:
    """Rebuild the domain row. Stored rows were validated at write time."""
    return Membership(
        tenant_id=row.tenant_id,
        user_id=row.user_id,
        is_admin=MembershipRole.ADMIN if row.is_admin else MembershipRole.MEMBER,
        is_default=row.is_default,
        granted_by=row.granted_by,
        reason=row.reason,
        revoked_at=_as_utc(row.revoked_at),
    )


class OperatorRepository:
    """The representative entity. Singleton by id; never tenant-scoped."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def _to_domain(self, row: OperatorRow) -> Operator:
        """Rebuild the domain row. SSO fields ride along; secrets never do."""
        return Operator(
            id=row.id,
            display_name=row.display_name,
            contact=row.contact,
            tenant_prefix=row.tenant_prefix,
            sso_kind=SsoKind(row.sso_kind) if row.sso_kind else None,
            sso_issuer=row.sso_issuer,
            sso_client_id=row.sso_client_id,
            sso_tenant_hint=row.sso_tenant_hint,
            external_subject=row.external_subject or "",
            external_issuer=row.external_issuer or "",
        )

    async def get(self, operator_id: str) -> Operator | None:
        """Return the operator row, or None when absent."""
        row = await self._session.get(OperatorRow, operator_id)
        if row is None:
            return None
        return self._to_domain(row)

    async def list(self) -> list[Operator]:
        """Every operator by id. Estates are small; the landing page needs the set."""
        result = await self._session.execute(select(OperatorRow).order_by(OperatorRow.id))
        return [self._to_domain(row) for row in result.scalars().all()]

    async def find_by_external(self, subject: str, issuer: str) -> Operator | None:
        """Operator bound to one IdP subject, or None. Powers SSO root signin."""
        if not subject or not issuer:
            return None
        result = await self._session.execute(
            select(OperatorRow).where(
                OperatorRow.external_subject == subject,
                OperatorRow.external_issuer == issuer,
            )
        )
        row = result.scalars().first()
        return self._to_domain(row) if row is not None else None

    async def count(self) -> int:
        """Operator row count. Zero means the estate is not bootstrapped."""
        result = await self._session.execute(select(func.count()).select_from(OperatorRow))
        return int(result.scalar() or 0)

    async def sole(self) -> Operator | None:
        """The operator when exactly one exists. None otherwise."""
        result = await self._session.execute(select(OperatorRow).limit(2))
        rows = result.scalars().all()
        if len(rows) != 1:
            return None
        return self._to_domain(rows[0])

    async def put(self, operator: Operator) -> Operator:
        """Upsert the operator row by id. Same content replays recorded."""
        row = await self._session.get(OperatorRow, operator.id)
        if row is None:
            self._session.add(
                OperatorRow(
                    id=operator.id,
                    display_name=operator.display_name,
                    contact=operator.contact,
                    tenant_prefix=operator.tenant_prefix,
                    sso_kind=operator.sso_kind.value if operator.sso_kind else None,
                    sso_issuer=operator.sso_issuer,
                    sso_client_id=operator.sso_client_id,
                    sso_tenant_hint=operator.sso_tenant_hint,
                    external_subject=operator.external_subject or None,
                    external_issuer=operator.external_issuer or None,
                )
            )
        else:
            row.display_name = operator.display_name
            row.contact = operator.contact
            row.sso_kind = operator.sso_kind.value if operator.sso_kind else None
            row.sso_issuer = operator.sso_issuer
            row.sso_client_id = operator.sso_client_id
            row.sso_tenant_hint = operator.sso_tenant_hint
            row.external_subject = operator.external_subject or None
            row.external_issuer = operator.external_issuer or None
        await self._session.flush()
        logger.debug("operator stored id=%s", operator.id)
        return operator

    def _credential_of(self, row: OperatorRow | InquestUserRow) -> LocalCredential:
        """Read credential state off any identity row. Hash stays in this layer."""
        return LocalCredential(
            salt_hex=row.password_salt,
            hash_hex=row.password_hash,
            failed_attempts=row.failed_attempts,
            locked_until=_as_utc(row.locked_until),
            local_disabled=row.local_disabled,
        )

    async def get_local_credential(self, operator_id: str) -> LocalCredential | None:
        """Root credential state. None when the operator is unknown."""
        row = await self._session.get(OperatorRow, operator_id)
        if row is None:
            return None
        return self._credential_of(row)

    async def set_local_credential(self, operator_id: str, salt_hex: str, hash_hex: str) -> bool:
        """Set the root password; resets attempts and lock. False when unknown."""
        row = await self._session.get(OperatorRow, operator_id)
        if row is None:
            return False
        row.password_salt = salt_hex
        row.password_hash = hash_hex
        row.failed_attempts = 0
        row.locked_until = None
        await self._session.flush()
        logger.debug("operator credential set id=%s", operator_id)
        return True

    async def clear_local_credential(self, operator_id: str) -> bool:
        """Remove the root password. False when unknown or already absent."""
        row = await self._session.get(OperatorRow, operator_id)
        if row is None or not row.password_hash:
            return False
        row.password_salt = ""
        row.password_hash = ""
        row.failed_attempts = 0
        row.locked_until = None
        await self._session.flush()
        logger.debug("operator credential cleared id=%s", operator_id)
        return True

    async def update_attempts(
        self, operator_id: str, attempts: int, locked_until: datetime | None
    ) -> bool:
        """Record one attempt outcome. False when unknown."""
        row = await self._session.get(OperatorRow, operator_id)
        if row is None:
            return False
        row.failed_attempts = attempts
        row.locked_until = locked_until
        await self._session.flush()
        return True

    async def set_local_disabled(self, operator_id: str, disabled: bool) -> bool:
        """Cut the root over to SSO-only or back. False when unknown."""
        row = await self._session.get(OperatorRow, operator_id)
        if row is None:
            return False
        row.local_disabled = disabled
        await self._session.flush()
        logger.debug("operator local_disabled=%s id=%s", disabled, operator_id)
        return True


class TenantRepository:
    """Tenants keyed by natural tenant_id. Immutable once created."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _row(self, tenant_id: str) -> TenantRow | None:
        result = await self._session.execute(
            select(TenantRow).where(TenantRow.tenant_id == tenant_id)
        )
        return result.scalars().first()

    async def get(self, tenant_id: str) -> Tenant | None:
        """Return one tenant, or None when never created."""
        row = await self._row(tenant_id)
        if row is None:
            return None
        return Tenant(
            tenant_id=row.tenant_id,
            operator_id=row.operator_id,
            display_name=row.display_name,
            contact=row.contact,
            status=row.status,
        )

    async def list_all(self) -> list[Tenant]:
        """Every tenant, in tenant_id order. System loops only, never a route."""

        def _domain(row: TenantRow) -> Tenant:
            return Tenant(
                tenant_id=row.tenant_id,
                operator_id=row.operator_id,
                display_name=row.display_name,
                contact=row.contact,
                status=row.status,
            )

        result = await self._session.execute(select(TenantRow).order_by(TenantRow.tenant_id))
        return [_domain(row) for row in result.scalars().all()]

    async def list_for_operator(self, operator_id: str) -> list[Tenant]:
        """All tenants of one operator, in tenant_id order."""
        result = await self._session.execute(
            select(TenantRow)
            .where(TenantRow.operator_id == operator_id)
            .order_by(TenantRow.tenant_id)
        )
        return [
            Tenant(
                tenant_id=row.tenant_id,
                operator_id=row.operator_id,
                display_name=row.display_name,
                contact=row.contact,
                status=row.status,
            )
            for row in result.scalars().all()
        ]

    async def put(self, tenant: Tenant) -> Tenant:
        """Create the tenant row. Existing ids replay; renames never happen."""
        if not tenant.operator_id:
            raise ValueError("tenant operator_id is required")
        row = await self._row(tenant.tenant_id)
        if row is None:
            self._session.add(
                TenantRow(
                    tenant_id=tenant.tenant_id,
                    operator_id=tenant.operator_id,
                    display_name=tenant.display_name,
                    contact=tenant.contact,
                    status=tenant.status,
                )
            )
            await self._session.flush()
            logger.debug("tenant created tenant_id=%s", tenant.tenant_id)
        elif row.operator_id != tenant.operator_id:
            raise ValueError(f"tenant owned by another operator: {tenant.tenant_id}")
        return tenant

    async def set_status(self, tenant_id: str, status: str) -> Tenant | None:
        """Move active to archived. Forward only; None when unknown."""
        row = await self._row(tenant_id)
        if row is None:
            return None
        if row.status != status:
            if row.status != "active" or status != "archived":
                raise ValueError(f"illegal tenant transition: {row.status} -> {status}")
            row.status = status
            await self._session.flush()
            logger.debug("tenant archived tenant_id=%s", tenant_id)
        result = await self._row(tenant_id)
        assert result is not None
        return Tenant(
            tenant_id=result.tenant_id,
            operator_id=result.operator_id,
            display_name=result.display_name,
            contact=result.contact,
            status=result.status,
        )

    async def set_profile(
        self, tenant_id: str, display_name: str | None, contact: str | None
    ) -> Tenant | None:
        """Update display name and contact. None when unknown; id never changes."""
        row = await self._row(tenant_id)
        if row is None:
            return None
        if display_name is not None:
            row.display_name = display_name
        if contact is not None:
            row.contact = contact
        await self._session.flush()
        logger.debug("tenant profile updated tenant_id=%s", tenant_id)
        result = await self._row(tenant_id)
        assert result is not None
        return Tenant(
            tenant_id=result.tenant_id,
            operator_id=result.operator_id,
            display_name=result.display_name,
            contact=result.contact,
            status=result.status,
        )


class UserRepository:
    """Users keyed by natural user_id. Standing derives from memberships."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _row(self, user_id: str) -> InquestUserRow | None:
        result = await self._session.execute(
            select(InquestUserRow).where(InquestUserRow.user_id == user_id)
        )
        return result.scalars().first()

    async def get(self, user_id: str) -> OperatorUser | None:
        """Return one user, or None when never seen."""
        row = await self._row(user_id)
        if row is None:
            return None
        return OperatorUser(
            user_id=row.user_id,
            operator_id=row.operator_id,
            display_name=row.display_name,
            contact=row.contact,
            external_subject=row.external_subject,
            external_issuer=row.external_issuer,
        )

    async def get_by_external(self, subject: str, issuer: str) -> OperatorUser | None:
        """Resolve one user by IdP attestation. None when never linked."""
        if not subject or not issuer:
            return None
        result = await self._session.execute(
            select(InquestUserRow).where(
                InquestUserRow.external_subject == subject,
                InquestUserRow.external_issuer == issuer,
            )
        )
        row = result.scalars().first()
        if row is None:
            return None
        return OperatorUser(
            user_id=row.user_id,
            operator_id=row.operator_id,
            display_name=row.display_name,
            contact=row.contact,
            external_subject=row.external_subject,
            external_issuer=row.external_issuer,
        )

    async def set_external(self, user_id: str, subject: str, issuer: str) -> OperatorUser | None:
        """Bind an IdP attestation. None when the user is unknown."""
        row = await self._row(user_id)
        if row is None:
            return None
        row.external_subject = subject
        row.external_issuer = issuer
        await self._session.flush()
        logger.debug("user sso linked user_id=%s", user_id)
        return await self.get(user_id)

    async def clear_external(self, user_id: str) -> bool:
        """Unlink one user's IdP attestation. False when unknown or already unlinked."""
        row = await self._row(user_id)
        if row is None or (not row.external_subject and not row.external_issuer):
            return False
        row.external_subject = ""
        row.external_issuer = ""
        await self._session.flush()
        logger.debug("user sso unlinked user_id=%s", user_id)
        return True

    async def set_profile(
        self, user_id: str, display_name: str | None, contact: str | None
    ) -> OperatorUser | None:
        """Update display name and contact. None when unknown; id never changes."""
        row = await self._row(user_id)
        if row is None:
            return None
        if display_name is not None:
            row.display_name = display_name
        if contact is not None:
            row.contact = contact
        await self._session.flush()
        logger.debug("user profile updated user_id=%s", user_id)
        return await self.get(user_id)

    async def list_for_operator(self, operator_id: str) -> list[OperatorUser]:
        """All users of one operator, in user_id order."""
        result = await self._session.execute(
            select(InquestUserRow)
            .where(InquestUserRow.operator_id == operator_id)
            .order_by(InquestUserRow.user_id)
        )
        return [
            OperatorUser(
                user_id=row.user_id,
                operator_id=row.operator_id,
                display_name=row.display_name,
                contact=row.contact,
                external_subject=row.external_subject,
                external_issuer=row.external_issuer,
            )
            for row in result.scalars().all()
        ]

    async def get_local_credential(self, user_id: str) -> LocalCredential | None:
        """Local-door state. None when the user is unknown."""
        row = await self._row(user_id)
        if row is None:
            return None
        return LocalCredential(
            salt_hex=row.password_salt,
            hash_hex=row.password_hash,
            failed_attempts=row.failed_attempts,
            locked_until=_as_utc(row.locked_until),
            local_disabled=row.local_disabled,
        )

    async def set_local_credential(self, user_id: str, salt_hex: str, hash_hex: str) -> bool:
        """Set a user's password; resets attempts and lock. False when unknown."""
        row = await self._row(user_id)
        if row is None:
            return False
        row.password_salt = salt_hex
        row.password_hash = hash_hex
        row.failed_attempts = 0
        row.locked_until = None
        await self._session.flush()
        logger.debug("user credential set user_id=%s", user_id)
        return True

    async def clear_local_credential(self, user_id: str) -> bool:
        """Remove a user's password. False when unknown or already absent."""
        row = await self._row(user_id)
        if row is None or not row.password_hash:
            return False
        row.password_salt = ""
        row.password_hash = ""
        row.failed_attempts = 0
        row.locked_until = None
        await self._session.flush()
        logger.debug("user credential cleared user_id=%s", user_id)
        return True

    async def update_attempts(
        self, user_id: str, attempts: int, locked_until: datetime | None
    ) -> bool:
        """Record one attempt outcome. False when unknown."""
        row = await self._row(user_id)
        if row is None:
            return False
        row.failed_attempts = attempts
        row.locked_until = locked_until
        await self._session.flush()
        return True

    async def set_local_disabled(self, user_id: str, disabled: bool) -> bool:
        """Cut a user over to SSO-only or back. False when unknown."""
        row = await self._row(user_id)
        if row is None:
            return False
        row.local_disabled = disabled
        await self._session.flush()
        logger.debug("user local_disabled=%s user_id=%s", disabled, user_id)
        return True

    async def ensure(self, user: OperatorUser) -> OperatorUser:
        """Upsert by natural key. Identity rows never cross operators."""
        if not user.operator_id:
            raise ValueError("user operator_id is required")
        row = await self._row(user.user_id)
        if row is None:
            self._session.add(
                InquestUserRow(
                    user_id=user.user_id,
                    operator_id=user.operator_id,
                    display_name=user.display_name,
                    contact=user.contact,
                    external_subject=user.external_subject,
                    external_issuer=user.external_issuer,
                )
            )
        else:
            if row.operator_id != user.operator_id:
                raise ValueError(f"user owned by another operator: {user.user_id}")
            row.display_name = user.display_name
            row.contact = user.contact
            row.external_subject = user.external_subject
            row.external_issuer = user.external_issuer
        await self._session.flush()
        logger.debug("operator user ensured user_id=%s", user.user_id)
        return user


class MembershipRepository:
    """Memberships keyed by (tenant_id, user_id). Revocation marks, never deletes."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_for_user(self, user_id: str) -> list[Membership]:
        """All rows for one user, tenant-major. Revoked included for audit."""
        result = await self._session.execute(
            select(MembershipRow)
            .where(MembershipRow.user_id == user_id)
            .order_by(MembershipRow.tenant_id)
        )
        return [_membership_to_domain(row) for row in result.scalars().all()]

    async def list_for_tenant(self, tenant_id: str) -> list[Membership]:
        """All rows for one tenant, user-major. Tenant predicate always on."""
        result = await self._session.execute(
            select(MembershipRow)
            .where(MembershipRow.tenant_id == tenant_id)
            .order_by(MembershipRow.user_id)
        )
        return [_membership_to_domain(row) for row in result.scalars().all()]

    async def grant(self, membership: Membership) -> Membership:
        """Upsert by natural key. New defaults clear the user's older default."""
        if not membership.reason.strip():
            raise ValueError("grant reason is required")
        result = await self._session.execute(
            select(MembershipRow).where(
                MembershipRow.tenant_id == membership.tenant_id,
                MembershipRow.user_id == membership.user_id,
            )
        )
        row = result.scalars().first()
        if row is None:
            row = MembershipRow(tenant_id=membership.tenant_id, user_id=membership.user_id)
            self._session.add(row)
        row.is_admin = membership.is_admin is MembershipRole.ADMIN
        row.is_default = membership.is_default
        row.granted_by = membership.granted_by
        row.reason = membership.reason
        row.revoked_at = None
        if membership.is_default:
            others = await self._session.execute(
                select(MembershipRow).where(
                    MembershipRow.user_id == membership.user_id,
                    MembershipRow.tenant_id != membership.tenant_id,
                    MembershipRow.is_default.is_(True),
                )
            )
            for other in others.scalars().all():
                other.is_default = False
            logger.debug(
                "membership default moved user_id=%s tenant_id=%s",
                membership.user_id,
                membership.tenant_id,
            )
        await self._session.flush()
        logger.debug(
            "membership granted tenant_id=%s user_id=%s admin=%s",
            membership.tenant_id,
            membership.user_id,
            membership.is_admin.value,
        )
        return membership

    async def revoke(self, tenant_id: str, user_id: str) -> bool:
        """Stamp revoked_at. True when a live row moved; False when absent."""
        result = await self._session.execute(
            select(MembershipRow).where(
                MembershipRow.tenant_id == tenant_id,
                MembershipRow.user_id == user_id,
                MembershipRow.revoked_at.is_(None),
            )
        )
        row = result.scalars().first()
        if row is None:
            return False
        row.revoked_at = _utcnow()
        await self._session.flush()
        logger.debug("membership revoked tenant_id=%s user_id=%s", tenant_id, user_id)
        return True


__all__ = [
    "ApplicationRepository",
    "ChangeRepository",
    "CredentialRepository",
    "KeyRepository",
    "MembershipRepository",
    "OperatorRecordRepository",
    "OperatorRepository",
    "TenantRepository",
    "UserRepository",
]


class ChangeRepository:
    """Append-only change log. Inserts only; updates are unrepresentable."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def append(self, change: ProfileChange) -> ProfileChange:
        """Insert one change row. No read-modify-write, no upsert."""
        self._session.add(
            ProfileChangeRow(
                tenant_id=change.tenant_id,
                profile_name=change.profile_name,
                field=change.field,
                old_digest=change.old_digest,
                new_digest=change.new_digest,
                operator_record_id=change.operator_record_id,
                actor=change.actor,
            )
        )
        await self._session.flush()
        logger.debug(
            "profile change stored tenant_id=%s profile=%s field=%s",
            change.tenant_id,
            change.profile_name,
            change.field,
        )
        return change

    async def list_for_profile(self, tenant_id: str, profile_name: str) -> list[ProfileChange]:
        """Change history for one profile, oldest first. Tenant always scoped."""
        result = await self._session.execute(
            select(ProfileChangeRow)
            .where(
                ProfileChangeRow.tenant_id == tenant_id,
                ProfileChangeRow.profile_name == profile_name,
            )
            .order_by(ProfileChangeRow.created_at)
        )
        return [
            ProfileChange(
                tenant_id=row.tenant_id,
                profile_name=row.profile_name,
                field=row.field,
                old_digest=row.old_digest,
                new_digest=row.new_digest,
                operator_record_id=row.operator_record_id,
                actor=row.actor,
            )
            for row in result.scalars().all()
        ]

    async def stuck_records(
        self, tenant_id: str, older_than: datetime
    ) -> list[tuple[str, OperatorRecord]]:
        """Open records older than the cutoff. Feeds the janitor, never auto-advances."""
        result = await self._session.execute(
            select(OperatorRecordRow).where(
                OperatorRecordRow.tenant_id == tenant_id,
                OperatorRecordRow.state.in_(("requested", "validating", "proving", "in_review")),
                OperatorRecordRow.created_at < older_than,
            )
        )
        rows = result.scalars().all()
        return [(str(row.id), _record_to_domain(row)) for row in rows]


class KeyRepository:
    """One envelope key per tenant. Minted once, never changed in place."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_or_create(self, tenant_id: str) -> bytes:
        """Return the tenant key, minting on first use. Minting is logged, never the key."""
        result = await self._session.execute(
            select(TenantKeyRow).where(TenantKeyRow.tenant_id == tenant_id)
        )
        row = result.scalars().first()
        if row is None:
            from inquest.foundation.secrets.core.crypto import new_key

            row = TenantKeyRow(tenant_id=tenant_id, key_material=new_key())
            self._session.add(row)
            await self._session.flush()
            logger.debug("tenant key minted tenant_id=%s", tenant_id)
        return bytes(row.key_material)


class CredentialRepository:
    """Encrypted credentials keyed by (tenant_id, name). Plaintext never lands here."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _row(self, tenant_id: str, name: str) -> TenantCredentialRow | None:
        result = await self._session.execute(
            select(TenantCredentialRow).where(
                TenantCredentialRow.tenant_id == tenant_id,
                TenantCredentialRow.name == name,
                TenantCredentialRow.status == "active",
            )
        )
        return result.scalars().first()

    async def put(
        self,
        tenant_id: str,
        name: str,
        provider: str,
        ciphertext: bytes,
        scopes: tuple[str, ...],
    ) -> None:
        """Upsert one active credential. Replays rotate in place, keyed by name."""
        row = await self._row(tenant_id, name)
        if row is None:
            row = TenantCredentialRow(tenant_id=tenant_id, name=name, key_ref=f"tenant:{tenant_id}")
            self._session.add(row)
        row.provider = provider
        row.ciphertext = ciphertext
        row.scopes_observed = list(scopes)
        row.status = "active"
        row.rotated_at = _utcnow()
        await self._session.flush()
        logger.debug("credential stored tenant_id=%s name=%s", tenant_id, name)

    async def get(self, tenant_id: str, name: str) -> TenantCredentialRow | None:
        """Return the active row, or None when absent or revoked."""
        return await self._row(tenant_id, name)

    async def revoke(self, tenant_id: str, name: str) -> bool:
        """Mark revoked; in-flight uses finish, new uses fail. False when absent."""
        row = await self._row(tenant_id, name)
        if row is None:
            return False
        row.status = "revoked"
        row.rotated_at = _utcnow()
        await self._session.flush()
        logger.debug("credential revoked tenant_id=%s name=%s", tenant_id, name)
        return True

    async def list_for_tenant(self, tenant_id: str) -> list[TenantCredentialRow]:
        """Active credential rows for one tenant. Tenant predicate always on."""
        result = await self._session.execute(
            select(TenantCredentialRow)
            .where(
                TenantCredentialRow.tenant_id == tenant_id,
                TenantCredentialRow.status == "active",
            )
            .order_by(TenantCredentialRow.name)
        )
        return list(result.scalars().all())


class OperatorKeyRepository:
    """One envelope key per operator. Minted once, never changed in place."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_or_create(self, operator_id: str) -> bytes:
        """Return the operator key, minting on first use. Minting is logged, never the key."""
        result = await self._session.execute(
            select(OperatorKeyRow).where(OperatorKeyRow.operator_id == operator_id)
        )
        row = result.scalars().first()
        if row is None:
            from inquest.foundation.secrets.core.crypto import new_key

            row = OperatorKeyRow(operator_id=operator_id, key_material=new_key())
            self._session.add(row)
            await self._session.flush()
            logger.debug("operator key minted operator_id=%s", operator_id)
        return bytes(row.key_material)


class OperatorSecretRepository:
    """Encrypted secrets keyed by (operator_id, name). Plaintext never lands here."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def put(self, operator_id: str, name: str, ciphertext: bytes) -> None:
        """Upsert one secret body. Same name rotates in place."""
        result = await self._session.execute(
            select(OperatorSecretRow).where(
                OperatorSecretRow.operator_id == operator_id,
                OperatorSecretRow.name == name,
            )
        )
        row = result.scalars().first()
        moment = datetime.now(UTC)
        if row is None:
            self._session.add(
                OperatorSecretRow(
                    operator_id=operator_id,
                    name=name,
                    ciphertext=ciphertext,
                    rotated_at=moment,
                )
            )
        else:
            row.ciphertext = ciphertext
            row.rotated_at = moment
        await self._session.flush()

    async def get(self, operator_id: str, name: str) -> OperatorSecretRow | None:
        """One secret row, or None when absent. Caller decrypts."""
        result = await self._session.execute(
            select(OperatorSecretRow).where(
                OperatorSecretRow.operator_id == operator_id,
                OperatorSecretRow.name == name,
            )
        )
        return result.scalars().first()


class ApplicationRepository:
    """Application profiles keyed by (tenant_id, name). Immutable names."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _row(self, tenant_id: str, name: str) -> ApplicationProfileRow | None:
        result = await self._session.execute(
            select(ApplicationProfileRow).where(
                ApplicationProfileRow.tenant_id == tenant_id,
                ApplicationProfileRow.name == name,
            )
        )
        return result.scalars().first()

    async def get(self, tenant_id: str, name: str) -> ApplicationProfile | None:
        """Return one application, or None when never onboarded."""
        row = await self._row(tenant_id, name)
        if row is None:
            return None
        return ApplicationProfile(
            tenant_id=row.tenant_id,
            name=row.name,
            repos=tuple(row.repos),
            services=tuple(row.services),
            systems=tuple(row.systems),
            owner_team=row.owner_team,
            contact=row.contact,
            credential=row.credential,
            orgs=tuple(row.orgs),
            revision=row.revision,
            status=row.status,
        )

    async def put(self, profile: ApplicationProfile) -> ApplicationProfile:
        """Upsert by natural key. Names never change; content does."""

        row = await self._row(profile.tenant_id, profile.name)
        if row is None:
            row = ApplicationProfileRow(tenant_id=profile.tenant_id, name=profile.name)
            self._session.add(row)
        row.repos = list(profile.repos)
        row.services = list(profile.services)
        row.systems = [dict(item) for item in profile.systems]
        row.owner_team = profile.owner_team
        row.contact = profile.contact
        row.credential = profile.credential
        row.orgs = list(profile.orgs)
        row.revision = profile.revision
        row.status = profile.status
        await self._session.flush()
        logger.debug(
            "application stored tenant_id=%s name=%s",
            profile.tenant_id,
            profile.name,
        )
        return profile

    async def delete(self, tenant_id: str, name: str) -> bool:
        """Remove one application row. False when absent; idempotent.

        Candidates cascade: selection dies with the profile while captured
        registry evidence stays untouched.
        """
        row = await self._row(tenant_id, name)
        if row is None:
            return False
        await CandidateRepository(self._session).delete_for_profile(tenant_id, name)
        await self._session.delete(row)
        await self._session.flush()
        logger.debug(
            "application deleted tenant_id=%s name=%s",
            tenant_id,
            name,
        )
        return True

    async def list_for_tenant(self, tenant_id: str) -> list[ApplicationProfile]:
        """All applications for one tenant, in name order."""
        result = await self._session.execute(
            select(ApplicationProfileRow)
            .where(ApplicationProfileRow.tenant_id == tenant_id)
            .order_by(ApplicationProfileRow.name)
        )
        return [
            ApplicationProfile(
                tenant_id=row.tenant_id,
                name=row.name,
                repos=tuple(row.repos),
                services=tuple(row.services),
                systems=tuple(row.systems),
                owner_team=row.owner_team,
                contact=row.contact,
                credential=row.credential,
                orgs=tuple(row.orgs),
                revision=row.revision,
                status=row.status,
            )
            for row in result.scalars().all()
        ]


_IN_FLIGHT_STAGES = ("queued", "cloning", "analyzing")
"""Stages the worker owns. Selection and enumeration never touch these rows."""


_IN_FLIGHT_STAGES = ("queued", "cloning", "analyzing")
"""Stages the worker owns. Selection and enumeration never touch these rows."""


class CandidateRepository:
    """Enumerated org repos under a profile. Snapshot plus decision state.

    Natural keys at the boundary (tenant, profile name); profile_id stays
    inside. Enumeration upserts, the admin flips selected, the worker only
    advances stage forward. Tenant predicate on every statement.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _profile_id(self, tenant_id: str, profile_name: str) -> uuid.UUID | None:
        result = await self._session.execute(
            select(ApplicationProfileRow.id).where(
                ApplicationProfileRow.tenant_id == tenant_id,
                ApplicationProfileRow.name == profile_name,
            )
        )
        return result.scalars().first()

    @staticmethod
    def _to_domain(row: ProfileRepoCandidateRow, profile_name: str) -> RepoCandidate:
        return RepoCandidate(
            tenant_id=row.tenant_id,
            profile_name=profile_name,
            repo_root=row.repo_root,
            display_root=row.display_root,
            org=row.org,
            remote_id=row.remote_id,
            selected=row.selected,
            stage=row.stage,  # type: ignore[arg-type]
            outcome=row.outcome,
            detail=row.detail,
        )

    async def upsert_known(
        self,
        tenant_id: str,
        profile_name: str,
        org: str,
        entries: tuple[tuple[str, str, str], ...],
    ) -> dict[str, int]:
        """Snapshot one org enumeration. New repos enter as known, unselected.

        Existing rows keep selected and stage; only known/stale/done rows
        whose repo vanished flip to stale. In-flight rows are never touched.
        Entries are (canonical repo_root, display_root, remote_id).
        """
        profile_id = await self._profile_id(tenant_id, profile_name)
        if profile_id is None:
            return {"known": 0, "new": 0, "stale": 0}
        result = await self._session.execute(
            select(ProfileRepoCandidateRow).where(
                ProfileRepoCandidateRow.tenant_id == tenant_id,
                ProfileRepoCandidateRow.profile_id == profile_id,
                ProfileRepoCandidateRow.org == org,
            )
        )
        stored = {row.repo_root: row for row in result.scalars().all()}
        seen = {root for root, _, _ in entries}
        new = 0
        for repo_root, display_root, remote_id in entries:
            row = stored.get(repo_root)
            if row is None:
                self._session.add(
                    ProfileRepoCandidateRow(
                        profile_id=profile_id,
                        tenant_id=tenant_id,
                        repo_root=repo_root,
                        display_root=display_root,
                        org=org,
                        remote_id=remote_id,
                    )
                )
                new += 1
                continue
            row.display_root = display_root
            row.remote_id = remote_id
            row.enumerated_at = _utcnow()
        stale = 0
        for repo_root, row in stored.items():
            if repo_root not in seen and row.stage not in _IN_FLIGHT_STAGES:
                if row.stage != "stale":
                    row.stage = "stale"
                    stale += 1
        await self._session.flush()
        logger.debug(
            "candidates enumerated tenant_id=%s profile=%s org=%s new=%d stale=%d",
            tenant_id,
            profile_name,
            org,
            new,
            stale,
        )
        return {"known": len(seen), "new": new, "stale": stale}

    async def list_for_profile(self, tenant_id: str, profile_name: str) -> list[RepoCandidate]:
        """All candidates for one profile, ordered by org then repo."""
        profile_id = await self._profile_id(tenant_id, profile_name)
        if profile_id is None:
            return []
        result = await self._session.execute(
            select(ProfileRepoCandidateRow)
            .where(
                ProfileRepoCandidateRow.tenant_id == tenant_id,
                ProfileRepoCandidateRow.profile_id == profile_id,
            )
            .order_by(ProfileRepoCandidateRow.org, ProfileRepoCandidateRow.repo_root)
        )
        return [self._to_domain(row, profile_name) for row in result.scalars().all()]

    async def set_selected(
        self,
        tenant_id: str,
        profile_name: str,
        roots: tuple[str, ...] | None,
        org: str | None,
        value: bool,
    ) -> int:
        """Flip the admin's selected flag. In-flight rows are never touched.

        Explicit roots set exactly those rows; otherwise the org's rows, or
        all rows for select-all. Select-all skips captured-done rows unless
        they are named explicitly: reprocessing stays opt-in.
        """
        profile_id = await self._profile_id(tenant_id, profile_name)
        if profile_id is None:
            return 0
        filters = [
            ProfileRepoCandidateRow.tenant_id == tenant_id,
            ProfileRepoCandidateRow.profile_id == profile_id,
            ProfileRepoCandidateRow.stage.notin_(_IN_FLIGHT_STAGES),
        ]
        if roots is not None:
            filters.append(ProfileRepoCandidateRow.repo_root.in_(roots))
        else:
            if org is not None:
                filters.append(ProfileRepoCandidateRow.org == org)
            filters.append(
                (ProfileRepoCandidateRow.stage != "done")
                | (ProfileRepoCandidateRow.outcome != "captured")
            )
        result = await self._session.execute(select(ProfileRepoCandidateRow).where(*filters))
        changed = 0
        for row in result.scalars().all():
            if row.selected != value:
                row.selected = value
                changed += 1
        await self._session.flush()
        logger.debug(
            "candidates selection set tenant_id=%s profile=%s value=%s changed=%d",
            tenant_id,
            profile_name,
            value,
            changed,
        )
        return changed

    async def claim_for_run(
        self, tenant_id: str, profile_name: str, roots: tuple[str, ...] | None
    ) -> list[RepoCandidate]:
        """Move selected rows to queued for one processing run.

        No roots means all selected rows; explicit roots must be selected
        (validated upstream) and are intersected here defensively.
        """
        profile_id = await self._profile_id(tenant_id, profile_name)
        if profile_id is None:
            return []
        filters = [
            ProfileRepoCandidateRow.tenant_id == tenant_id,
            ProfileRepoCandidateRow.profile_id == profile_id,
            ProfileRepoCandidateRow.selected.is_(True),
            ProfileRepoCandidateRow.stage.notin_(_IN_FLIGHT_STAGES),
        ]
        if roots is not None:
            filters.append(ProfileRepoCandidateRow.repo_root.in_(roots))
        result = await self._session.execute(
            select(ProfileRepoCandidateRow)
            .where(*filters)
            .order_by(ProfileRepoCandidateRow.org, ProfileRepoCandidateRow.repo_root)
        )
        claimed = []
        for row in result.scalars().all():
            row.stage = "queued"
            row.outcome = ""
            row.detail = ""
            claimed.append(self._to_domain(row, profile_name))
        await self._session.flush()
        logger.debug(
            "candidates claimed tenant_id=%s profile=%s count=%d",
            tenant_id,
            profile_name,
            len(claimed),
        )
        return claimed

    async def advance_stage(
        self,
        tenant_id: str,
        profile_name: str,
        repo_root: str,
        stage: str,
        outcome: str = "",
        detail: str = "",
    ) -> bool:
        """Move one row forward in its lifecycle. False when absent.

        Unknown stages fail fast here: an unvalidated stage must never
        reach the row, or reads would 500 exactly like a corrupt row.
        """
        if stage not in ("known", "stale", "queued", "cloning", "analyzing", "done"):
            raise ValueError(f"unknown candidate stage: {stage}")
        profile_id = await self._profile_id(tenant_id, profile_name)
        if profile_id is None:
            return False
        result = await self._session.execute(
            select(ProfileRepoCandidateRow).where(
                ProfileRepoCandidateRow.tenant_id == tenant_id,
                ProfileRepoCandidateRow.profile_id == profile_id,
                ProfileRepoCandidateRow.repo_root == repo_root,
            )
        )
        row = result.scalars().first()
        if row is None:
            return False
        row.stage = stage
        row.outcome = outcome
        row.detail = detail
        await self._session.flush()
        logger.debug(
            "candidate advanced tenant_id=%s profile=%s repo_root=%s stage=%s",
            tenant_id,
            profile_name,
            repo_root,
            stage,
        )
        return True

    async def delete_for_profile(self, tenant_id: str, profile_name: str) -> int:
        """Remove every candidate of one profile. Selection dies with it."""
        profile_id = await self._profile_id(tenant_id, profile_name)
        if profile_id is None:
            return 0
        result = await self._session.execute(
            select(ProfileRepoCandidateRow).where(
                ProfileRepoCandidateRow.tenant_id == tenant_id,
                ProfileRepoCandidateRow.profile_id == profile_id,
            )
        )
        rows = result.scalars().all()
        for row in rows:
            await self._session.delete(row)
        await self._session.flush()
        return len(rows)

    async def delete_for_org(self, tenant_id: str, profile_name: str, org: str) -> int:
        """Drop one disclaimed org's snapshots. Evidence rows stay elsewhere."""
        profile_id = await self._profile_id(tenant_id, profile_name)
        if profile_id is None:
            return 0
        result = await self._session.execute(
            select(ProfileRepoCandidateRow).where(
                ProfileRepoCandidateRow.tenant_id == tenant_id,
                ProfileRepoCandidateRow.profile_id == profile_id,
                ProfileRepoCandidateRow.org == org,
            )
        )
        rows = result.scalars().all()
        for row in rows:
            await self._session.delete(row)
        await self._session.flush()
        return len(rows)


class DatasourceCatalogRepository:
    """Tenant datasource definitions keyed by (tenant_id, datasource_id).

    Shared names repos claim; secrets live in the credential store, never
    here. Scope edits unverify: the next probe must re-prove the source.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _row(self, tenant_id: str, datasource_id: str) -> TenantDatasourceRow | None:
        result = await self._session.execute(
            select(TenantDatasourceRow).where(
                TenantDatasourceRow.tenant_id == tenant_id,
                TenantDatasourceRow.datasource_id == datasource_id,
            )
        )
        return result.scalars().first()

    @staticmethod
    def _to_domain(row: TenantDatasourceRow) -> TenantDatasource:
        return TenantDatasource(
            tenant_id=row.tenant_id,
            datasource_id=row.datasource_id,
            dialect=row.dialect,  # type: ignore[arg-type]
            credential=row.credential,
            host=getattr(row, "host", None) or "",
            port=getattr(row, "port", None) or "",
            database=getattr(row, "database", None) or "",
            tcps=bool(getattr(row, "tcps", False)),
            schemas=tuple(row.schemas),
            tables=tuple(row.tables),
            verified=row.verified,
            stats_polling_disabled=bool(row.stats_polling_disabled),
        )

    async def put(self, entry: TenantDatasource) -> TenantDatasource:
        """Upsert one definition by natural key. Scope edits unverify."""
        row = await self._row(entry.tenant_id, entry.datasource_id)
        if row is None:
            row = TenantDatasourceRow(tenant_id=entry.tenant_id, datasource_id=entry.datasource_id)
            self._session.add(row)
        row.dialect = entry.dialect
        row.credential = entry.credential
        row.host = entry.host
        row.port = entry.port
        row.database = entry.database
        row.tcps = entry.tcps
        row.schemas = list(entry.schemas)
        row.tables = list(entry.tables)
        row.verified = entry.verified
        row.stats_polling_disabled = entry.stats_polling_disabled
        await self._session.flush()
        logger.debug(
            "datasource catalog stored tenant_id=%s datasource_id=%s",
            entry.tenant_id,
            entry.datasource_id,
        )
        return self._to_domain(row)

    async def get(self, tenant_id: str, datasource_id: str) -> TenantDatasource | None:
        """Return one definition, or None when never defined."""
        row = await self._row(tenant_id, datasource_id)
        return self._to_domain(row) if row is not None else None

    async def list_for_tenant(self, tenant_id: str) -> list[TenantDatasource]:
        """All definitions for one tenant, in datasource_id order."""
        result = await self._session.execute(
            select(TenantDatasourceRow)
            .where(TenantDatasourceRow.tenant_id == tenant_id)
            .order_by(TenantDatasourceRow.datasource_id)
        )
        return [self._to_domain(row) for row in result.scalars().all()]

    async def delete(self, tenant_id: str, datasource_id: str) -> bool:
        """Remove one definition. False when absent; idempotent."""
        row = await self._row(tenant_id, datasource_id)
        if row is None:
            return False
        await self._session.delete(row)
        await self._session.flush()
        logger.debug(
            "datasource catalog deleted tenant_id=%s datasource_id=%s",
            tenant_id,
            datasource_id,
        )
        return True

    async def set_verified(
        self, tenant_id: str, datasource_id: str, verified: bool
    ) -> TenantDatasource | None:
        """Flip verified after a probe. None when never defined."""
        row = await self._row(tenant_id, datasource_id)
        if row is None:
            return None
        row.verified = verified
        await self._session.flush()
        return self._to_domain(row)


def _record_to_domain(row: OperatorRecordRow) -> OperatorRecord:
    """Rebuild the recorded row. Stored rows were validated at write time."""
    return OperatorRecord(
        tenant_id=row.tenant_id,
        kind=row.kind,
        state=row.state,
        requester=row.requester,
        reason=row.reason,
        validation_report=dict(row.validation_report),
        probe_evidence=tuple(row.probe_evidence),
        approved_revision=row.approved_revision,
        reviewer=row.reviewer,
        decision=row.decision,
    )


class OperatorRecordRepository:
    """Operator records keyed by row id. Transitions validate before writing."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, record: OperatorRecord) -> tuple[str, OperatorRecord]:
        """Insert one record. Returns the row id plus the recorded row."""
        row = OperatorRecordRow(
            tenant_id=record.tenant_id,
            kind=record.kind,
            state=record.state,
            requester=record.requester,
            reason=record.reason,
            validation_report=dict(record.validation_report),
            probe_evidence=list(record.probe_evidence),
            approved_revision=record.approved_revision,
            reviewer=record.reviewer,
            decision=record.decision,
        )
        self._session.add(row)
        await self._session.flush()
        logger.debug("operator record opened tenant_id=%s kind=%s", record.tenant_id, record.kind)
        assert row.id is not None
        return str(row.id), _record_to_domain(row)

    async def get(self, record_id: str) -> OperatorRecord | None:
        """Return one record, or None when unknown. Malformed ids fail closed."""
        try:
            key = uuid.UUID(record_id)
        except ValueError:
            return None
        row = await self._session.get(OperatorRecordRow, key)
        return _record_to_domain(row) if row is not None else None

    async def _row(self, record_id: str) -> OperatorRecordRow | None:
        key = uuid.UUID(record_id)
        return await self._session.get(OperatorRecordRow, key)

    async def transition(
        self, record_id: str, to_state: str, **updates: object
    ) -> OperatorRecord | None:
        """Move one record along a legal edge. Illegal moves fail closed."""
        try:
            row = await self._row(record_id)
        except ValueError:
            return None
        if row is None:
            return None
        current = _record_to_domain(row)
        try:
            moved = transition_record(current, to_state)
        except RecordTransitionError:
            logger.warning(
                "operator record transition rejected tenant_id=%s to_state=%s",
                row.tenant_id,
                to_state,
                exc_info=True,
            )
            raise
        row.state = moved.state
        for field, value in updates.items():
            if field == "validation_report" and isinstance(value, dict):
                row.validation_report = dict(value)
            elif field == "probe_evidence" and isinstance(value, (list, tuple)):
                row.probe_evidence = list(value)
            elif field in {
                "approved_revision",
                "reviewer",
                "decision",
                "decided_at",
                "reason",
            }:
                setattr(row, field, value)
        await self._session.flush()
        logger.debug("operator record moved tenant_id=%s state=%s", row.tenant_id, to_state)
        return _record_to_domain(row)

    async def list_for_tenant(
        self, tenant_id: str, kind: str = ""
    ) -> list[tuple[str, OperatorRecord]]:
        """Records for one tenant, newest first. Tenant predicate always on."""
        statement = (
            select(OperatorRecordRow)
            .where(OperatorRecordRow.tenant_id == tenant_id)
            .order_by(OperatorRecordRow.created_at.desc())
        )
        if kind:
            statement = statement.where(OperatorRecordRow.kind == kind)
        result = await self._session.execute(statement)
        rows = result.scalars().all()
        return [(str(row.id), _record_to_domain(row)) for row in rows]


def _sweep_to_domain(row: DatasourceSweepRunRow) -> SweepRunRecord:
    """Rebuild the sweep row. Stored rows were validated at write time."""
    return SweepRunRecord(
        tenant_id=row.tenant_id,
        datasource_id=row.datasource_id,
        run_id=row.run_id,
        configuration_key=row.configuration_key,
        state=row.state,
        detail=row.detail,
        owners_done=row.owners_done,
        owners_total=row.owners_total,
        tables_swept=row.tables_swept,
        tables_refused=row.tables_refused,
        failed_tables=row.failed_tables,
        complete=row.complete,
        truncated=row.truncated,
        idempotency_key=row.idempotency_key,
    )


def _clone_to_domain(row: RepoCloneRunRow) -> CloneRunRecord:
    """Rebuild the clone row. Stored rows were validated at write time."""
    return CloneRunRecord(
        tenant_id=row.tenant_id,
        repo_root=row.repo_root,
        branch=row.branch,
        run_id=row.run_id,
        remote_url=row.remote_url,
        state=row.state,
        revision_sha=row.revision_sha,
        detail=row.detail,
        attempt=row.attempt,
        idempotency_key=row.idempotency_key,
    )


class SweepRunRepository:
    """Durable sweep handles. Tenant predicate always on; no new RLS."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def put(self, record: SweepRunRecord) -> SweepRunRecord:
        """Upsert one sweep run by run_id. Replays return the recorded row."""
        result = await self._session.execute(
            select(DatasourceSweepRunRow).where(
                DatasourceSweepRunRow.run_id == record.run_id,
            )
        )
        row = result.scalars().first()
        if row is None:
            row = DatasourceSweepRunRow(
                tenant_id=record.tenant_id,
                datasource_id=record.datasource_id,
                run_id=record.run_id,
            )
            self._session.add(row)
        row.configuration_key = record.configuration_key
        row.state = record.state
        row.detail = record.detail
        row.owners_done = record.owners_done
        row.owners_total = record.owners_total
        row.tables_swept = record.tables_swept
        row.tables_refused = record.tables_refused
        row.failed_tables = record.failed_tables
        row.complete = record.complete
        row.truncated = record.truncated
        row.idempotency_key = record.idempotency_key
        await self._session.flush()
        logger.debug(
            "sweep run stored tenant_id=%s datasource_id=%s run_id=%s state=%s",
            record.tenant_id,
            record.datasource_id,
            record.run_id,
            record.state,
        )
        return _sweep_to_domain(row)

    async def get(self, run_id: str) -> SweepRunRecord | None:
        """Return one run by id, or None when never started."""
        result = await self._session.execute(
            select(DatasourceSweepRunRow).where(DatasourceSweepRunRow.run_id == run_id)
        )
        row = result.scalars().first()
        return _sweep_to_domain(row) if row is not None else None

    async def latest_for_datasource(
        self, tenant_id: str, datasource_id: str
    ) -> SweepRunRecord | None:
        """Latest run for one datasource, or None when never swept."""
        result = await self._session.execute(
            select(DatasourceSweepRunRow)
            .where(
                DatasourceSweepRunRow.tenant_id == tenant_id,
                DatasourceSweepRunRow.datasource_id == datasource_id,
            )
            .order_by(DatasourceSweepRunRow.created_at.desc())
        )
        row = result.scalars().first()
        return _sweep_to_domain(row) if row is not None else None

    async def find_by_idempotency(
        self, tenant_id: str, datasource_id: str, idempotency_key: str
    ) -> SweepRunRecord | None:
        """Replay key lookup. Empty keys never match, so retries stay explicit."""
        if not idempotency_key:
            return None
        result = await self._session.execute(
            select(DatasourceSweepRunRow).where(
                DatasourceSweepRunRow.tenant_id == tenant_id,
                DatasourceSweepRunRow.datasource_id == datasource_id,
                DatasourceSweepRunRow.idempotency_key == idempotency_key,
            )
        )
        row = result.scalars().first()
        return _sweep_to_domain(row) if row is not None else None

    async def mark_interrupted(self, tenant_id: str) -> int:
        """Fail running rows after a restart. Returns the marked count."""
        result = await self._session.execute(
            select(DatasourceSweepRunRow).where(
                DatasourceSweepRunRow.tenant_id == tenant_id,
                DatasourceSweepRunRow.state == "running",
            )
        )
        rows = result.scalars().all()
        for row in rows:
            row.state = "failed"
            row.detail = "interrupted by restart"
        await self._session.flush()
        return len(rows)


class CloneRunRepository:
    """Durable clone handles. Tenant predicate always on; no new RLS."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def put(self, record: CloneRunRecord) -> CloneRunRecord:
        """Upsert one clone run by run_id. Replays return the recorded row."""
        result = await self._session.execute(
            select(RepoCloneRunRow).where(RepoCloneRunRow.run_id == record.run_id)
        )
        row = result.scalars().first()
        if row is None:
            row = RepoCloneRunRow(
                tenant_id=record.tenant_id,
                repo_root=record.repo_root,
                branch=record.branch,
                run_id=record.run_id,
            )
            self._session.add(row)
        row.remote_url = record.remote_url
        row.state = record.state
        row.revision_sha = record.revision_sha
        row.detail = record.detail
        row.attempt = record.attempt
        row.idempotency_key = record.idempotency_key
        await self._session.flush()
        logger.debug(
            "clone run stored tenant_id=%s repo_root=%s run_id=%s state=%s",
            record.tenant_id,
            record.repo_root,
            record.run_id,
            record.state,
        )
        return _clone_to_domain(row)

    async def get(self, run_id: str) -> CloneRunRecord | None:
        """Return one run by id, or None when never started."""
        result = await self._session.execute(
            select(RepoCloneRunRow).where(RepoCloneRunRow.run_id == run_id)
        )
        row = result.scalars().first()
        return _clone_to_domain(row) if row is not None else None

    async def latest_for_repo(
        self, tenant_id: str, repo_root: str, branch: str = ""
    ) -> CloneRunRecord | None:
        """Latest run for one repo, or None when never captured."""
        result = await self._session.execute(
            select(RepoCloneRunRow)
            .where(
                RepoCloneRunRow.tenant_id == tenant_id,
                RepoCloneRunRow.repo_root == repo_root,
                RepoCloneRunRow.branch == branch,
            )
            .order_by(RepoCloneRunRow.created_at.desc())
        )
        row = result.scalars().first()
        return _clone_to_domain(row) if row is not None else None

    async def requeue_cloning(self, tenant_id: str) -> int:
        """Move cloning rows back to queued after a restart. Returns count."""
        result = await self._session.execute(
            select(RepoCloneRunRow).where(
                RepoCloneRunRow.tenant_id == tenant_id,
                RepoCloneRunRow.state == "cloning",
            )
        )
        rows = result.scalars().all()
        for row in rows:
            row.state = "queued"
            row.detail = "interrupted by restart"
            row.attempt = row.attempt + 1
        await self._session.flush()
        return len(rows)
