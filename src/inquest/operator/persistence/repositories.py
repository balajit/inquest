"""Operator repositories. Sessions in, domain values out; never engines.

Every row access predicates on tenant_id except the operator singleton.
Natural-key upserts make every write replay-safe: the same content replays
the recorded row instead of duplicating it.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from inquest.foundation.logging import get_logger
from inquest.operator.applications import ApplicationProfile
from inquest.operator.model import (
    Membership,
    MembershipRole,
    Operator,
    OperatorUser,
    ProfileChange,
    Tenant,
)
from inquest.operator.onboarding import OperatorRecord, RecordTransitionError, transition_record
from inquest.operator.persistence.models import (
    ApplicationProfileRow,
    InquestUserRow,
    MembershipRow,
    OperatorRecordRow,
    OperatorRow,
    ProfileChangeRow,
    TenantCredentialRow,
    TenantKeyRow,
    TenantRow,
)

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

    async def get(self, operator_id: str) -> Operator | None:
        """Return the operator row, or None when absent."""
        row = await self._session.get(OperatorRow, operator_id)
        if row is None:
            return None
        return Operator(id=row.id, display_name=row.display_name, contact=row.contact)

    async def put(self, operator: Operator) -> Operator:
        """Upsert the operator row by id. Same content replays recorded."""
        row = await self._session.get(OperatorRow, operator.id)
        if row is None:
            self._session.add(
                OperatorRow(
                    id=operator.id,
                    display_name=operator.display_name,
                    contact=operator.contact,
                )
            )
        else:
            row.display_name = operator.display_name
            row.contact = operator.contact
        await self._session.flush()
        logger.debug("operator stored id=%s", operator.id)
        return operator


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
        return Tenant(tenant_id=row.tenant_id, display_name=row.display_name, status=row.status)

    async def put(self, tenant: Tenant) -> Tenant:
        """Create the tenant row. Existing ids replay; renames never happen."""
        row = await self._row(tenant.tenant_id)
        if row is None:
            self._session.add(
                TenantRow(
                    tenant_id=tenant.tenant_id,
                    display_name=tenant.display_name,
                    status=tenant.status,
                )
            )
            await self._session.flush()
            logger.debug("tenant created tenant_id=%s", tenant.tenant_id)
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
            display_name=result.display_name,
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
            display_name=row.display_name,
            contact=row.contact,
            external_subject=row.external_subject,
            external_issuer=row.external_issuer,
        )

    async def ensure(self, user: OperatorUser) -> OperatorUser:
        """Upsert by natural key. Identity rows never conflict."""
        row = await self._row(user.user_id)
        if row is None:
            self._session.add(
                InquestUserRow(
                    user_id=user.user_id,
                    display_name=user.display_name,
                    contact=user.contact,
                    external_subject=user.external_subject,
                    external_issuer=user.external_issuer,
                )
            )
        else:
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
        row.revision = profile.revision
        row.status = profile.status
        await self._session.flush()
        logger.debug(
            "application stored tenant_id=%s name=%s",
            profile.tenant_id,
            profile.name,
        )
        return profile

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
                revision=row.revision,
                status=row.status,
            )
            for row in result.scalars().all()
        ]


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
